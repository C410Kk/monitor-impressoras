r"""Estoque de toners do TI: cadastro, movimentações e detecção automática de troca pelo nível SNMP.

EXECUÇÃO:    não roda sozinho: usado por monitor.py. Avulso: python estoque_toners.py (mostra o resumo).
ARQUIVO:     dados/estoque_toners.json (itens, baseline por impressora+cor, trocas pendentes e histórico).
LEDGER:      dados/entradas_toners.csv (append-only, uma linha por entrada de toner; base do relatório e do
             histórico grande). O histórico do JSON continua com as últimas MAX_HISTORICO movimentações para a tela;
             entradas antigas são copiadas para o ledger uma vez (backfill idempotente).
RELATÓRIO:   lê o ledger e agrupa por ciclo de faturamento (dia 26 ao dia 25 do mês seguinte), usando a data em que a
             entrada foi registrada no painel. Fornecedor, nota e valores são opcionais em cada entrada.
DETECÇÃO:    quando o nível anterior de um toner (K/C/M/Y) está abaixo de 95% e a leitura nova chega a 99% ou 100%,
             cria uma troca pendente. A primeira leitura de cada toner só grava a referência; offline não altera o baseline.
             O contador de trocas da Brother é guardado apenas como evidência, nunca dispara o evento.
GRUPOS:      um item pode reunir vários modelos que usam o mesmo toner; o saldo é único por item/cor.
             HP é agrupado pelo código do cartucho; grupos explícitos vêm de grupos_toners.json.
             Sem esse arquivo, o agrupamento segue por código, série e conjunto de modelos.
             A primeira coleta após a atualização agrupa itens equivalentes antigos (migração idempotente).
             A tela agrupa as cores de um mesmo conjunto de modelos em um card; o título do card pode ser
             renomeado pelo TI e fica em titulos_grupos (sem alterar saldos, baseline ou histórico).
SEGURANÇA:   gravação atômica com cópia .bak, como o estado.json. Os arquivos não são servidos por HTTP direto:
             só a API local lê (o CSV do relatório é montado pela tela a partir da API).
"""
import csv
import hashlib
import json
import math
import os
import re
import tempfile
import threading
from datetime import date, datetime
from pathlib import Path

AQUI = Path(__file__).parent
DADOS = AQUI / "dados"
ARQUIVO = DADOS / "estoque_toners.json"
LEDGER = DADOS / "entradas_toners.csv"

TRAVA = threading.RLock()  # serializa leitura/gravação entre a coleta e as requisições da tela

CORES = ("K", "C", "M", "Y")
COR_NOME = {"K": "Preto", "C": "Ciano", "M": "Magenta", "Y": "Amarelo"}
MESES = ("Janeiro", "Fevereiro", "Março", "Abril", "Maio", "Junho",
         "Julho", "Agosto", "Setembro", "Outubro", "Novembro", "Dezembro")
LIMIAR_ANTERIOR = 95  # abaixo disso o cartucho é considerado em uso
LIMIAR_NOVO = 99      # 99% ou 100% indicam cartucho novo
MAX_HISTORICO = 500
MAX_MODELOS = 12
MAX_CODIGO = 40
MAX_DESCRICAO = 120
MAX_MODELO_TONER = 80
MAX_FORNECEDOR = 80
MAX_NOTA = 60
MAX_TITULO_GRUPO = 60
MAX_OBS = 160
CAMPOS_LEDGER = ("id", "em", "tipo", "item_id", "modelo_toner", "modelo_auto", "codigo", "descricao",
                 "cor", "quantidade", "saldo", "modelos", "fornecedor", "nota", "valor_unitario",
                 "valor_total", "obs", "impressora_id", "impressora_nome")
GRUPOS_VERSAO = 1  # sobe quando a regra de agrupamento mudar; força uma nova migração
ARQUIVO_GRUPOS = AQUI / "grupos_toners.json"
_GRUPOS_CACHE = {"assinatura": None, "grupos": {}}


class EstoqueErro(ValueError):
    """Erro de validação ou de operação do estoque (a tela mostra a mensagem)."""


class NaoEncontrado(EstoqueErro):
    """Item, troca ou impressora que não existe mais."""


class SemEstoque(EstoqueErro):
    """Tentativa de baixa sem unidade disponível; a tela oferece confirmar sem baixa."""


def _agora() -> str:
    return datetime.now().isoformat(timespec="seconds")


def _novo_id(prefixo: str) -> str:
    return f"{prefixo}_{datetime.now():%Y%m%d%H%M%S}_{os.urandom(3).hex()}"


def _int_seguro(valor, padrao=0) -> int:
    try:
        return int(valor)
    except (TypeError, ValueError):
        return padrao


def _vazio() -> dict:
    return {"versao": 1, "grupos_versao": 0, "semeado": False, "itens": [], "baseline": {},
            "titulos_grupos": {}, "pendentes": [], "historico": [], "atualizado_em": None}


def _normalizar(bruto) -> dict:
    """Aceita o arquivo como estiver e devolve uma estrutura conhecida (nunca quebra a tela)."""
    d = _vazio()
    if not isinstance(bruto, dict):
        return d
    d["semeado"] = bool(bruto.get("semeado"))
    d["grupos_versao"] = max(0, _int_seguro(bruto.get("grupos_versao")))

    itens = []
    for i in bruto.get("itens") or []:
        if not isinstance(i, dict) or not i.get("id"):
            continue
        cor = str(i.get("cor") or "").upper()[:1]
        modelos = i.get("modelos")
        itens.append({
            "id": str(i["id"])[:40],
            "codigo": str(i.get("codigo") or "")[:MAX_CODIGO],
            "descricao": str(i.get("descricao") or "")[:MAX_DESCRICAO],
            "modelo_toner": str(i.get("modelo_toner") or "")[:MAX_MODELO_TONER],
            "cor": cor if cor in CORES else "K",
            "modelos": [str(m)[:80] for m in modelos if str(m).strip()][:MAX_MODELOS] if isinstance(modelos, list) else [],
            "quantidade": max(0, _int_seguro(i.get("quantidade"))),
            "minimo": max(0, _int_seguro(i.get("minimo"))),
            "criado_em": i.get("criado_em"),
            "atualizado_em": i.get("atualizado_em"),
        })
    d["itens"] = itens

    base = {}
    for chave, valor in (bruto.get("baseline") or {}).items():
        if isinstance(chave, str) and isinstance(valor, dict) and isinstance(valor.get("nivel"), (int, float)):
            base[chave] = {
                "nivel": int(valor["nivel"]),
                "visto_em": valor.get("visto_em"),
                "trocas": valor.get("trocas") if isinstance(valor.get("trocas"), (int, float)) else None,
            }
    d["baseline"] = base

    titulos = {}
    for chave, valor in (bruto.get("titulos_grupos") or {}).items():
        if not isinstance(chave, str) or not isinstance(valor, str):
            continue
        titulo = " ".join(valor.split())[:MAX_TITULO_GRUPO].strip()
        if chave and titulo:
            titulos[chave[:1000]] = titulo
    d["titulos_grupos"] = titulos

    pendentes = []
    for e in bruto.get("pendentes") or []:
        if not isinstance(e, dict) or not e.get("id"):
            continue
        cor = str(e.get("cor") or "").upper()[:1]
        pendentes.append({
            "id": str(e["id"])[:40],
            "impressora_id": str(e.get("impressora_id") or "")[:40],
            "impressora_nome": str(e.get("impressora_nome") or "")[:80],
            "local": str(e.get("local") or "")[:80],
            "modelo": str(e.get("modelo") or "")[:80],
            "cor": cor if cor in CORES else "K",
            "nome_suprimento": str(e.get("nome_suprimento") or "")[:80],
            "nivel_anterior": _int_seguro(e.get("nivel_anterior")),
            "nivel_novo": _int_seguro(e.get("nivel_novo")),
            "criado_em": e.get("criado_em"),
            "brother_trocas_antes": e.get("brother_trocas_antes") if isinstance(e.get("brother_trocas_antes"), (int, float)) else None,
            "brother_trocas_depois": e.get("brother_trocas_depois") if isinstance(e.get("brother_trocas_depois"), (int, float)) else None,
        })
    d["pendentes"] = pendentes[:50]

    d["historico"] = [h for h in (bruto.get("historico") or []) if isinstance(h, dict)][:MAX_HISTORICO]
    d["atualizado_em"] = bruto.get("atualizado_em")
    return d


def _ler_travado() -> dict:
    try:
        bruto = json.loads(ARQUIVO.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return _vazio()
    return _normalizar(bruto)


def ler() -> dict:
    with TRAVA:
        return _ler_travado()


def _gravar_travado(dados: dict):
    """Gravação atômica com cópia .bak do arquivo anterior; o chamador já segura TRAVA."""
    DADOS.mkdir(exist_ok=True)
    dados["versao"] = 1
    dados["atualizado_em"] = _agora()
    if ARQUIVO.exists():
        bak = None
        try:
            with tempfile.NamedTemporaryFile("wb", dir=DADOS, prefix="estoque_toners.json.bak.",
                                             delete=False) as f:
                f.write(ARQUIVO.read_bytes())
                f.flush()
                os.fsync(f.fileno())
                bak = Path(f.name)
            bak.replace(DADOS / "estoque_toners.json.bak")
        finally:
            if bak and bak.exists():
                bak.unlink()
    tmp = None
    try:
        with tempfile.NamedTemporaryFile("w", encoding="utf-8", newline="", dir=DADOS,
                                         prefix="estoque_toners.json.", suffix=".tmp", delete=False) as f:
            f.write(json.dumps(dados, ensure_ascii=False, indent=2) + "\n")
            f.flush()
            os.fsync(f.fileno())
            tmp = Path(f.name)
        tmp.replace(ARQUIVO)
    finally:
        if tmp and tmp.exists():
            tmp.unlink()


# ---------------------------- ledger append-only de entradas ----------------------------

def _assinatura_entrada(registro: dict) -> str:
    """Impressão digital usada para o backfill não duplicar a mesma linha do histórico."""
    partes = []
    for campo in ("em", "item_id", "cor", "quantidade", "saldo", "obs"):
        valor = registro.get(campo)
        if campo == "quantidade" or campo == "saldo":
            valor = "" if valor is None else str(_int_seguro(valor))
        partes.append(" ".join(str(valor or "").split()))
    return "|".join(partes)


def _id_de_entrada(registro: dict) -> str:
    if registro.get("id"):
        return str(registro["id"])
    return "hist_" + hashlib.sha1(_assinatura_entrada(registro).encode("utf-8")).hexdigest()[:16]


def _modelo_do_item(item: dict | None, historico: dict | None = None) -> tuple:
    """Devolve (modelo exibido, veio de campo próprio?). Fallback: código e depois descrição."""
    item = item or {}
    historico = historico or {}
    explicito = str(item.get("modelo_toner") or "").strip()
    if explicito:
        return explicito[:MAX_MODELO_TONER], True
    modelo = (str(historico.get("modelo_toner") or "").strip()
              or str(historico.get("codigo") or "").strip()
              or str(historico.get("descricao") or "").strip()
              or str(item.get("codigo") or "").strip()
              or str(item.get("descricao") or "").strip()
              or "Sem modelo")
    return modelo[:MAX_MODELO_TONER], False


def _registro_ledger(historico: dict, item: dict | None) -> dict:
    modelo, explicito = _modelo_do_item(item, historico)
    if item is not None:
        modelos = list(item.get("modelos") or [])
        auto = 0 if explicito else 1
    else:
        modelos = historico.get("modelos")
        if not isinstance(modelos, list):
            modelos = []
        auto = 0 if historico.get("modelo_auto") in (0, "0", False) else 1
    return {
        "id": _id_de_entrada(historico),
        "em": str(historico.get("em") or ""),
        "tipo": "entrada",
        "item_id": str(historico.get("item_id") or ""),
        "modelo_toner": modelo,
        "modelo_auto": auto,
        "codigo": str(historico.get("codigo") or ""),
        "descricao": str(historico.get("descricao") or ""),
        "cor": str(historico.get("cor") or ""),
        "quantidade": _int_seguro(historico.get("quantidade")),
        "saldo": historico.get("saldo"),
        "modelos": modelos,
        "fornecedor": str(historico.get("fornecedor") or ""),
        "nota": str(historico.get("nota") or ""),
        "valor_unitario": historico.get("valor_unitario"),
        "valor_total": historico.get("valor_total"),
        "obs": str(historico.get("obs") or ""),
        "impressora_id": str(historico.get("impressora_id") or ""),
        "impressora_nome": str(historico.get("impressora_nome") or ""),
    }


def _criar_ledger_vazio():
    DADOS.mkdir(exist_ok=True)
    with open(LEDGER, "w", encoding="utf-8", newline="") as f:
        csv.DictWriter(f, fieldnames=CAMPOS_LEDGER).writeheader()


def _numero_ou_none(valor):
    try:
        numero = float(valor)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(numero):
        return None
    return round(numero, 2)


def _ler_ledger_travado() -> list:
    if not LEDGER.exists():
        return []
    linhas = []
    try:
        with open(LEDGER, "r", encoding="utf-8-sig", newline="") as f:
            for bruto in csv.DictReader(f):
                if not isinstance(bruto, dict) or not (bruto.get("em") or "").strip():
                    continue
                modelos = bruto.get("modelos") or ""
                if isinstance(modelos, str):
                    modelos = [m.strip() for m in modelos.split("|") if m.strip()]
                linhas.append({
                    "id": str(bruto.get("id") or ""),
                    "em": str(bruto.get("em") or ""),
                    "tipo": "entrada",
                    "item_id": str(bruto.get("item_id") or ""),
                    "modelo_toner": str(bruto.get("modelo_toner") or ""),
                    "modelo_auto": str(bruto.get("modelo_auto") or "1") not in ("0", "false", "False"),
                    "codigo": str(bruto.get("codigo") or ""),
                    "descricao": str(bruto.get("descricao") or ""),
                    "cor": str(bruto.get("cor") or ""),
                    "quantidade": _int_seguro(bruto.get("quantidade")),
                    "saldo": _int_seguro(bruto.get("saldo")) if str(bruto.get("saldo") or "").strip() else None,
                    "modelos": modelos,
                    "fornecedor": str(bruto.get("fornecedor") or ""),
                    "nota": str(bruto.get("nota") or ""),
                    "valor_unitario": _numero_ou_none(bruto.get("valor_unitario")),
                    "valor_total": _numero_ou_none(bruto.get("valor_total")),
                    "obs": str(bruto.get("obs") or ""),
                    "impressora_id": str(bruto.get("impressora_id") or ""),
                    "impressora_nome": str(bruto.get("impressora_nome") or ""),
                })
    except (OSError, csv.Error):
        return []
    return linhas


def _append_ledger_travado(registros: list):
    if not registros:
        return
    DADOS.mkdir(exist_ok=True)
    novo = not LEDGER.exists() or LEDGER.stat().st_size == 0
    with open(LEDGER, "a", encoding="utf-8", newline="") as f:
        escritor = csv.DictWriter(f, fieldnames=CAMPOS_LEDGER, extrasaction="ignore")
        if novo:
            escritor.writeheader()
        for registro in registros:
            linha = dict(registro)
            if isinstance(linha.get("modelos"), list):
                linha["modelos"] = " | ".join(str(m) for m in linha["modelos"])
            linha["modelo_auto"] = 1 if linha.get("modelo_auto") else 0
            for campo in ("valor_unitario", "valor_total"):
                if isinstance(linha.get(campo), (int, float)):
                    linha[campo] = f"{float(linha[campo]):.2f}"
            escritor.writerow(linha)
        f.flush()
        os.fsync(f.fileno())


def _garantir_ledger_travado(dados: dict) -> int:
    """Cria o CSV e copia para ele todas as entradas do histórico do JSON que ainda não existem.

    A deduplicação usa a assinatura do evento (data, item, cor, quantidade, saldo e observação), então a migração
    pode rodar em toda abertura do relatório sem duplicar linhas. O chamador precisa segurar TRAVA."""
    if not LEDGER.exists():
        _criar_ledger_vazio()
    existentes = _ler_ledger_travado()
    vistos = {_assinatura_entrada(linha) for linha in existentes}
    ids_existentes = {str(linha.get("id") or "") for linha in existentes if linha.get("id")}
    itens = {i.get("id"): i for i in dados.get("itens") or [] if i.get("id")}
    historico = [h for h in dados.get("historico") or [] if isinstance(h, dict) and h.get("tipo") == "entrada"]
    faltantes = []
    for evento in sorted(historico, key=lambda h: str(h.get("em") or "")):
        entrada_id = str(evento.get("id") or "")
        if entrada_id:  # entradas novas têm ID único: a deduplicação não depende do conteúdo
            if entrada_id in ids_existentes:
                continue
            ids_existentes.add(entrada_id)
        else:  # histórico antigo, sem ID: compara a assinatura do evento
            assinatura = _assinatura_entrada(evento)
            if assinatura in vistos:
                continue
            vistos.add(assinatura)
        faltantes.append(_registro_ledger(evento, itens.get(evento.get("item_id"))))
    _append_ledger_travado(faltantes)
    return len(faltantes)


def sincronizar_ledger() -> dict:
    """Força a criação/backfill do ledger sem alterar saldos (chamado na abertura do monitor e do relatório)."""
    with TRAVA:
        dados = _ler_travado()
        linhas = _garantir_ledger_travado(dados)
        return {"ok": True, "linhas_novas": linhas, "total": len(_ler_ledger_travado())}


# ---------------------------- validação ----------------------------

def _texto(valor, campo: str, maximo: int, obrigatorio=False) -> str:
    t = " ".join(str(valor or "").split())[:maximo].strip()
    if obrigatorio and not t:
        raise EstoqueErro(f"{campo} é obrigatório")
    return t


def _inteiro(valor, campo: str, minimo=0, maximo=99999) -> int:
    try:
        n = int(valor)
    except (TypeError, ValueError):
        raise EstoqueErro(f"{campo} deve ser um número inteiro") from None
    if n < minimo or n > maximo:
        raise EstoqueErro(f"{campo} deve ficar entre {minimo} e {maximo}")
    return n


def _dinheiro(valor, campo: str):
    """Valor monetário opcional: aceita 1234.56, 1.234,56, R$ 1.234,56 ou vazio."""
    if valor is None:
        return None
    texto = str(valor).strip()
    if not texto:
        return None
    texto = texto.replace("R$", "").replace("r$", "").replace(" ", "")
    negativo = texto.startswith("-")
    texto = texto.lstrip("+-")
    if not texto:
        raise EstoqueErro(f"{campo} deve ser um número")
    if "," in texto and "." in texto:
        if texto.rfind(",") > texto.rfind("."):  # 1.234,56
            texto = texto.replace(".", "").replace(",", ".")
        else:  # 1,234.56
            texto = texto.replace(",", "")
    elif "," in texto:  # 1234,56
        texto = texto.replace(".", "").replace(",", ".")
    elif re.fullmatch(r"\d{1,3}(\.\d{3})+", texto):  # 1.234.567 (separador de milhar)
        texto = texto.replace(".", "")
    try:
        numero = float(texto)
    except ValueError:
        raise EstoqueErro(f"{campo} deve ser um número") from None
    if not math.isfinite(numero) or numero > 99_999_999:
        raise EstoqueErro(f"{campo} está fora do limite")
    numero = round(numero, 2)
    if negativo or numero < 0:
        raise EstoqueErro(f"{campo} não pode ser negativo")
    return numero


def _modelos(valor) -> list:
    if valor is None:
        return []
    if isinstance(valor, str):
        partes = re.split(r"[;,]", valor)
    elif isinstance(valor, list):
        partes = valor
    else:
        raise EstoqueErro("modelos deve ser uma lista ou um texto separado por vírgula")
    saida, vistos = [], set()
    for bruto in partes:
        t = " ".join(str(bruto).split())[:80].strip()
        if not t:
            continue
        chave = t.casefold()
        if chave in vistos:
            continue
        vistos.add(chave)
        saida.append(t)
        if len(saida) > MAX_MODELOS:
            raise EstoqueErro(f"no máximo {MAX_MODELOS} modelos por item")
    return saida


def _norm_modelo(modelo) -> str:
    """Chave tolerante do modelo: maiúsculas e só letras/números (Modelo A-100 -> MODELOA100)."""
    return re.sub(r"[^A-Z0-9]", "", str(modelo or "").upper())


def _norm_codigo(codigo) -> str:
    return re.sub(r"[^A-Z0-9]", "", str(codigo or "").upper())


def _codigos_equivalentes(a, b) -> bool:
    """Códigos do mesmo cartucho quando um é o sufixo do outro (ex.: A123 x CDA123)."""
    codigo_a, codigo_b = _norm_codigo(a), _norm_codigo(b)
    if not codigo_a or not codigo_b:
        return False
    if codigo_a == codigo_b:
        return True
    menor, maior = sorted((codigo_a, codigo_b), key=len)
    return len(menor) >= 4 and maior.endswith(menor)


def _lista_textos(valor, limite=20) -> list:
    """Aceita lista ou texto separado por vírgula/ponto e vírgula, sem duplicatas."""
    if isinstance(valor, str):
        partes = re.split(r"[;,]", valor)
    elif isinstance(valor, list):
        partes = valor
    else:
        return []
    saida = []
    vistos = set()
    for bruto in partes:
        texto = " ".join(str(bruto).split())[:80].strip()
        chave = texto.casefold()
        if not texto or chave in vistos:
            continue
        vistos.add(chave)
        saida.append(texto)
        if len(saida) >= limite:
            break
    return saida


def _carregar_grupos() -> dict:
    """Lê grupos_toners.json ao lado do script.

    Formato: {"grupos": [{"id": "...", "titulo": "...", "modelos": [...],
    "codigos": [...], "series": [...]}]}. Sem o arquivo, devolve {} e o
    agrupamento continua por código, série e conjunto de modelos.
    """
    try:
        st = ARQUIVO_GRUPOS.stat()
    except OSError:
        return {}
    assinatura = (st.st_mtime_ns, st.st_size)
    if _GRUPOS_CACHE["assinatura"] == assinatura:
        return _GRUPOS_CACHE["grupos"]
    try:
        bruto = json.loads(ARQUIVO_GRUPOS.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    lista = bruto.get("grupos") if isinstance(bruto, dict) else bruto
    grupos = {}
    for n, g in enumerate(lista if isinstance(lista, list) else []):
        if not isinstance(g, dict):
            continue
        gid = re.sub(r"[^a-z0-9_-]", "", str(g.get("id") or f"grupo-{n + 1}").lower())[:40]
        if not gid or gid in grupos:
            continue
        grupos[gid] = {
            "titulo": " ".join(str(g.get("titulo") or "").split())[:MAX_TITULO_GRUPO],
            "modelos": [_norm_modelo(m) for m in _lista_textos(g.get("modelos")) if _norm_modelo(m)],
            "codigos": [_norm_codigo(c) for c in _lista_textos(g.get("codigos")) if _norm_codigo(c)],
            "series": [_norm_modelo(s) for s in _lista_textos(g.get("series")) if _norm_modelo(s)],
        }
    _GRUPOS_CACHE["assinatura"] = assinatura
    _GRUPOS_CACHE["grupos"] = grupos
    return grupos


def _grupo_do_item(item: dict) -> str | None:
    """Grupo explícito configurado para o item (None quando não há)."""
    grupos = _carregar_grupos()
    if not grupos:
        return None
    modelos = [_norm_modelo(m) for m in item.get("modelos") or [] if _norm_modelo(m)]
    codigo = _norm_codigo(item.get("codigo"))
    series_hp = {_base_modelo_hp(m) for m in item.get("modelos") or [] if _base_modelo_hp(m)}
    for gid, grupo in grupos.items():
        if any(ident in modelo for ident in grupo["modelos"] for modelo in modelos):
            return "config:" + gid
        if any(serie in modelo for serie in grupo["series"] for modelo in modelos):
            return "config:" + gid
        if series_hp and series_hp & set(grupo["series"]):
            return "config:" + gid
        if codigo and any(_codigos_equivalentes(codigo, c) for c in grupo["codigos"]):
            return "config:" + gid
    return None


def _base_modelo_hp(modelo) -> str | None:
    """Série base de um modelo HP (ex.: M123fnw/M123fdw -> M123; OfficeJet 1234 -> 1234)."""
    texto = " ".join(str(modelo or "").upper().split())
    if not texto.startswith("HP"):
        return None
    achado = re.search(r"\bM(\d{3,4})[A-Z]*\b", texto)
    if achado:
        return "M" + achado.group(1)
    numeros = re.findall(r"\b\d{3,4}\b", texto)
    if numeros:
        return numeros[-1]
    resto = re.sub(r"\b(HP|COLOR|LASERJET|MFP|PRO|OFFICEJET|SERIES)\b", " ", texto)
    resto = re.sub(r"[^A-Z0-9]", "", resto)
    return resto or None


def _base_hp_dos_modelos(modelos) -> str | None:
    for modelo in modelos or []:
        base = _base_modelo_hp(modelo)
        if base:
            return base
    return None


def _chave_agrupamento(item: dict) -> tuple:
    """Chave de equivalência: grupo configurado > código do cartucho > série HP > modelos; cor sempre separada."""
    cor = item.get("cor") if item.get("cor") in CORES else "K"
    grupo = _grupo_do_item(item)
    if grupo:
        return (cor, grupo)
    codigo = _norm_codigo(item.get("codigo"))
    if codigo:
        return (cor, "cod:" + codigo)
    base = _base_hp_dos_modelos(item.get("modelos"))
    if base:
        return (cor, "hp:" + base)
    modelos = tuple(sorted({_norm_modelo(m) for m in item.get("modelos") or [] if _norm_modelo(m)}))
    if modelos:
        return (cor, "mod:" + "|".join(modelos))
    return (cor, "id:" + str(item.get("id") or ""))


def _grupo_card(item: dict) -> str:
    """Agrupa as cores do mesmo conjunto de modelos no card da tela.

    Diferente de _chave_agrupamento (que inclui a cor e serve para impedir duplicatas), aqui todas as
    cores de um grupo de modelos ficam juntas: grupo configurado > base HP > conjunto de modelos > código > id."""
    grupo = _grupo_do_item(item)
    if grupo:
        return "grupo:" + grupo
    base_hp = _base_hp_dos_modelos(item.get("modelos"))
    if base_hp:
        return "hp:" + base_hp
    modelos = tuple(sorted({_norm_modelo(m) for m in item.get("modelos") or [] if _norm_modelo(m)}))
    if modelos:
        return "modelos:" + "|".join(modelos)
    codigo = _norm_codigo(item.get("codigo"))
    if codigo:
        return "codigo:" + codigo
    return "item:" + str(item.get("id") or "")


def _unir_modelos(itens) -> list:
    saida, vistos = [], set()
    for item in itens:
        for modelo in item.get("modelos") or []:
            texto = " ".join(str(modelo).split())[:80].strip()
            chave = _norm_modelo(texto)
            if not texto or not chave or chave in vistos:
                continue
            vistos.add(chave)
            saida.append(texto)
            if len(saida) >= MAX_MODELOS:
                return saida
    return saida


def _descricao_para(cor: str, codigo, modelos) -> str:
    nome = COR_NOME.get(cor, cor)
    modelos = [" ".join(str(m).split()).strip() for m in modelos or [] if str(m).strip()]
    codigo = " ".join(str(codigo or "").split()).strip()
    if len(modelos) > 1:
        if codigo:
            texto = f"{nome} — {codigo} ({', '.join(modelos)})"
        else:
            texto = f"{nome} — {', '.join(modelos)}"
    elif modelos:
        texto = f"{nome} — {modelos[0]}"
    elif codigo:
        texto = f"{nome} — {codigo}"
    else:
        texto = nome
    return texto[:MAX_DESCRICAO].strip()


def _descricao_eh_auto(item: dict) -> bool:
    """Diz se a descrição foi gerada pelo sistema (pode ser atualizada) ou editada pelo TI (deve ser mantida)."""
    descricao = " ".join(str(item.get("descricao") or "").split())
    if not descricao:
        return True
    cor = COR_NOME.get(item.get("cor"), item.get("cor"))
    resto = None
    for separador in (" — ", " – ", " - "):
        prefixo = f"{cor}{separador}"
        if descricao.startswith(prefixo):
            resto = descricao[len(prefixo):].strip()
            break
    if resto is None:
        return False
    if not resto:
        return True
    modelos = [" ".join(str(m).split()).strip() for m in item.get("modelos") or [] if str(m).strip()]
    codigo = " ".join(str(item.get("codigo") or "").split()).strip()
    candidatos = set(modelos)
    if codigo:
        candidatos.add(codigo)
        candidatos.update(f"{codigo} ({m})" for m in modelos)
        if modelos:
            candidatos.add(f"{codigo} ({', '.join(modelos)})")
    if modelos:
        candidatos.add(", ".join(modelos))
    return resto in candidatos


def _equivalente(a: dict, b: dict) -> bool:
    """Dois cadastros que representam o mesmo toner/cor e não podem coexistir."""
    if (a.get("cor") or "").upper()[:1] != (b.get("cor") or "").upper()[:1]:
        return False
    grupo_a, grupo_b = _grupo_do_item(a), _grupo_do_item(b)
    if grupo_a or grupo_b:  # grupo explícito manda, mesmo que só um lado tenha código preenchido
        return bool(grupo_a and grupo_b and grupo_a == grupo_b)
    codigo_a, codigo_b = _norm_codigo(a.get("codigo")), _norm_codigo(b.get("codigo"))
    if codigo_a and codigo_b:  # códigos diferentes são cartuchos diferentes
        return _codigos_equivalentes(codigo_a, codigo_b)
    base_a, base_b = _base_hp_dos_modelos(a.get("modelos")), _base_hp_dos_modelos(b.get("modelos"))
    if base_a and base_b and base_a == base_b:
        return True
    modelos_a = {_norm_modelo(m) for m in a.get("modelos") or [] if _norm_modelo(m)}
    modelos_b = {_norm_modelo(m) for m in b.get("modelos") or [] if _norm_modelo(m)}
    return bool(modelos_a & modelos_b)


def _agrupar_itens(dados: dict) -> int:
    """Migração idempotente: junta itens equivalentes somando saldos e unindo modelos.

    Mantém o id e a posição do primeiro item do grupo. Baseline, pendências e histórico não são tocados.
    Devolve quantos itens foram removidos por fusão."""
    if _int_seguro(dados.get("grupos_versao")) >= GRUPOS_VERSAO:
        return 0
    grupos = {}
    for item in dados["itens"]:
        grupos.setdefault(_chave_agrupamento(item), []).append(item)
    saida, fundidos, removidos = [], set(), 0
    for item in dados["itens"]:
        chave = _chave_agrupamento(item)
        grupo = grupos.get(chave) or [item]
        if len(grupo) == 1:
            saida.append(item)
            continue
        if chave in fundidos:
            continue
        fundidos.add(chave)
        base = grupo[0]
        codigo = next((str(i.get("codigo") or "").strip() for i in grupo
                       if str(i.get("codigo") or "").strip()), "")
        modelos = _unir_modelos(grupo)
        quantidade = sum(max(0, _int_seguro(i.get("quantidade"))) for i in grupo)
        minimo = max(max(0, _int_seguro(i.get("minimo"))) for i in grupo)
        manual = next((str(i.get("descricao") or "").strip() for i in grupo
                       if not _descricao_eh_auto(i)), "")
        modelo_toner = next((str(i.get("modelo_toner") or "").strip() for i in grupo
                             if str(i.get("modelo_toner") or "").strip()), "")
        base.update(
            codigo=codigo[:MAX_CODIGO],
            descricao=(manual or _descricao_para(base.get("cor"), codigo, modelos))[:MAX_DESCRICAO],
            modelo_toner=modelo_toner[:MAX_MODELO_TONER],
            modelos=modelos,
            quantidade=quantidade,
            minimo=minimo,
            atualizado_em=_agora(),
        )
        saida.append(base)
        removidos += len(grupo) - 1
    dados["itens"] = saida
    dados["grupos_versao"] = GRUPOS_VERSAO
    return removidos


def codigo_do_nome(nome, modelo=None) -> str | None:
    """Extrai o código de um suprimento HP (ex.: 'Cyan Cartridge HP ABC123' -> 'ABC123').

    Tokens do modelo (ex.: MODELO123) e palavras do nome do suprimento são ignorados."""
    ignorar = set(re.findall(r"\b[A-Z0-9]{2,8}\b", str(modelo or "").upper()))
    for token in re.findall(r"\b[A-Z0-9]{4,7}\b", str(nome or "").upper()):
        if token in ignorar:
            continue
        if token in {"BLACK", "CYAN", "MAGENTA", "YELLOW", "TONER", "CARTRIDGE", "LASERJET",
                     "OFFICEJET", "COLOR", "DRUM", "IMAGING", "ORIGINAL", "GENUINE"}:
            continue
        if re.search(r"[A-Z]", token) and re.search(r"\d", token):
            return token
    return None


def _rotulo(item: dict) -> str:
    partes = [f"{COR_NOME.get(item.get('cor'), item.get('cor'))}"]
    if item.get("codigo"):
        partes.append(item["codigo"])
    if item.get("descricao"):
        partes.append(item["descricao"])
    return " · ".join(partes)


# ---------------------------- leitura para a tela ----------------------------

def _resumo(dados: dict) -> dict:
    itens = dados["itens"]
    return {
        "itens": len(itens),
        "unidades": sum(i["quantidade"] for i in itens),
        "abaixo_minimo": sum(1 for i in itens if i["quantidade"] < i["minimo"]),
        "pendentes": len(dados["pendentes"]),
    }


def _ordem_item(item: dict):
    cor = item.get("cor") if item.get("cor") in CORES else "K"
    return (CORES.index(cor), (item.get("codigo") or item.get("descricao") or "").casefold(), item.get("id"))


def _sugerir(evento: dict, itens: list) -> dict | None:
    """Melhor item para a troca: código do suprimento > grupo compartilhado > série HP > modelo exato > parecido.

    Em empate, prefere item com saldo e, depois, o de menor quantidade (para espalhar o consumo)."""
    cor = evento.get("cor")
    candidatos = [i for i in itens if i.get("cor") == cor]
    if not candidatos:
        return None
    codigo = _norm_codigo(codigo_do_nome(evento.get("nome_suprimento"), evento.get("modelo")))
    modelo = str(evento.get("modelo") or "")
    alvo = _norm_modelo(modelo)
    grupo_evento = _grupo_do_item({"modelos": [modelo], "codigo": codigo})
    base_evento = _base_modelo_hp(modelo)

    def pontos(item):
        p = 0
        if codigo and _codigos_equivalentes(item.get("codigo"), codigo):
            p += 1000
        if grupo_evento and _grupo_do_item(item) == grupo_evento:
            p += 180
        if base_evento and _base_hp_dos_modelos(item.get("modelos")) == base_evento:
            p += 150
        for m in item.get("modelos") or []:
            alvo_item = _norm_modelo(m)
            if not alvo_item or not alvo:
                continue
            if alvo_item == alvo:
                p += 200
            elif alvo_item in alvo or alvo in alvo_item:
                p += 60
        return p

    return max(candidatos, key=lambda i: (pontos(i), i.get("quantidade", 0) > 0, -i.get("quantidade", 0)))


# ---------------------------- ciclos e relatório de entradas ----------------------------

def _data_iso(valor, campo: str) -> date:
    try:
        return datetime.strptime(str(valor), "%Y-%m-%d").date()
    except (TypeError, ValueError):
        raise EstoqueErro(f"{campo} deve estar no formato AAAA-MM-DD") from None


def _periodo_ciclo(chave: str) -> tuple:
    """Ciclo de faturamento: do dia 26 do mês anterior ao dia 25 do mês de fechamento (AAAA-MM)."""
    achado = re.fullmatch(r"(\d{4})-(\d{2})", str(chave or "").strip())
    if not achado:
        raise EstoqueErro("ciclo deve estar no formato AAAA-MM")
    ano, mes = int(achado.group(1)), int(achado.group(2))
    if not 1 <= mes <= 12:
        raise EstoqueErro("mês do ciclo inválido")
    fim = date(ano, mes, 25)
    if mes == 1:
        inicio = date(ano - 1, 12, 26)
    else:
        inicio = date(ano, mes - 1, 26)
    return inicio, fim, f"{MESES[mes - 1]}/{ano}"


def ciclo_atual(hoje=None) -> dict:
    """Ciclo em aberto na data de hoje, rotulado pelo mês de fechamento."""
    hoje = hoje or date.today()
    if hoje.day >= 26:  # a partir do dia 26 já começou o ciclo que fecha no mês seguinte
        ano, mes = (hoje.year + 1, 1) if hoje.month == 12 else (hoje.year, hoje.month + 1)
    else:
        ano, mes = hoje.year, hoje.month
    inicio, fim, rotulo = _periodo_ciclo(f"{ano:04d}-{mes:02d}")
    return {"chave": f"{ano:04d}-{mes:02d}", "inicio": inicio.isoformat(), "fim": fim.isoformat(),
            "rotulo": rotulo, "inicio_br": inicio.strftime("%d/%m/%Y"), "fim_br": fim.strftime("%d/%m/%Y")}


def ciclos_recentes(quantidade=24) -> list:
    atual = ciclo_atual()
    ano, mes = int(atual["chave"][:4]), int(atual["chave"][5:])
    saida = []
    for _ in range(max(1, min(120, int(quantidade)))):
        inicio, fim, rotulo = _periodo_ciclo(f"{ano:04d}-{mes:02d}")
        saida.append({"chave": f"{ano:04d}-{mes:02d}", "inicio": inicio.isoformat(), "fim": fim.isoformat(),
                      "rotulo": rotulo, "inicio_br": inicio.strftime("%d/%m/%Y"),
                      "fim_br": fim.strftime("%d/%m/%Y")})
        mes -= 1
        if mes == 0:
            mes = 12
            ano -= 1
    return saida


def relatorio(inicio=None, fim=None, ciclo=None) -> dict:
    """Relatório de entradas no período, lendo o ledger append-only.

    A data considerada é ``em``: o instante em que a entrada foi registrada no painel. O período é inclusivo."""
    if ciclo:
        data_inicio, data_fim, rotulo = _periodo_ciclo(ciclo)
        personalizado = False
    elif inicio or fim:
        if not (inicio and fim):
            raise EstoqueErro("informe as duas datas do período ou um ciclo")
        data_inicio, data_fim = _data_iso(inicio, "data inicial"), _data_iso(fim, "data final")
        rotulo = "Período personalizado"
        personalizado = True
    else:
        data_inicio, data_fim, rotulo = _periodo_ciclo(ciclo_atual()["chave"])
        personalizado = False
    if data_inicio > data_fim:
        raise EstoqueErro("a data inicial não pode ser posterior à data final")
    if (data_fim - data_inicio).days > 3660:
        raise EstoqueErro("o período máximo do relatório é de 10 anos")

    with TRAVA:
        dados = _ler_travado()
        _garantir_ledger_travado(dados)
        linhas = _ler_ledger_travado()
        itens = {i.get("id"): i for i in dados.get("itens") or [] if i.get("id")}

    entradas = []
    for linha in linhas:
        em = str(linha.get("em") or "")
        if len(em) < 10:
            continue
        try:
            dia = datetime.strptime(em[:10], "%Y-%m-%d").date()
        except ValueError:
            continue
        if dia < data_inicio or dia > data_fim:
            continue
        item = itens.get(linha.get("item_id"))
        modelo = str(linha.get("modelo_toner") or "").strip()
        if linha.get("modelo_auto") and item and str(item.get("modelo_toner") or "").strip():
            modelo = str(item["modelo_toner"]).strip()  # item antigo ganhou modelo próprio depois do backfill
        if not modelo:
            modelo = (str(linha.get("codigo") or "").strip()
                      or str(linha.get("descricao") or "").strip() or "Sem modelo")
        modelos = linha.get("modelos") or []
        if not modelos and item:
            modelos = item.get("modelos") or []
        cor = str(linha.get("cor") or "").upper()[:1]
        entradas.append({
            "id": linha.get("id"),
            "em": em,
            "data": em[:10],
            "hora": em[11:16] if len(em) >= 16 else "",
            "modelo": modelo[:MAX_MODELO_TONER],
            "modelo_toner": modelo[:MAX_MODELO_TONER],
            "modelo_automatico": bool(linha.get("modelo_auto")),
            "cor": cor,
            "cor_nome": COR_NOME.get(cor, cor or "—"),
            "quantidade": _int_seguro(linha.get("quantidade")),
            "codigo": str(linha.get("codigo") or ""),
            "descricao": str(linha.get("descricao") or ""),
            "modelos": [str(m) for m in modelos],
            "fornecedor": str(linha.get("fornecedor") or ""),
            "nota": str(linha.get("nota") or ""),
            "valor_unitario": linha.get("valor_unitario"),
            "valor_total": linha.get("valor_total"),
            "obs": str(linha.get("obs") or ""),
            "item_id": str(linha.get("item_id") or ""),
        })
    entradas.sort(key=lambda e: (e["em"], str(e["modelo"]).casefold(), CORES.index(e["cor"]) if e["cor"] in CORES else 9))

    por_cor = {cor: {"quantidade": 0, "entradas": 0} for cor in CORES}
    valor_total = 0.0
    fornecedores, notas = set(), set()
    for e in entradas:
        if e["cor"] in por_cor:
            por_cor[e["cor"]]["quantidade"] += e["quantidade"]
            por_cor[e["cor"]]["entradas"] += 1
        if e["valor_total"] is not None:
            valor_total += float(e["valor_total"])
        if e["fornecedor"]:
            fornecedores.add(e["fornecedor"].casefold())
        if e["fornecedor"] or e["nota"]:
            notas.add((e["fornecedor"].casefold(), e["nota"].casefold()))
    return {
        "ok": True,
        "periodo": {
            "inicio": data_inicio.isoformat(),
            "fim": data_fim.isoformat(),
            "inicio_br": data_inicio.strftime("%d/%m/%Y"),
            "fim_br": data_fim.strftime("%d/%m/%Y"),
            "rotulo": rotulo,
            "personalizado": personalizado,
        },
        "entradas": entradas,
        "totais": {
            "entradas": len(entradas),
            "quantidade": sum(e["quantidade"] for e in entradas),
            "valor_total": round(valor_total, 2) if valor_total else None,
            "fornecedores": len(fornecedores),
            "notas": len(notas),
            "por_cor": por_cor,
        },
        "gerado_em": _agora(),
    }


def ler_api() -> dict:
    with TRAVA:
        dados = _ler_travado()
        itens = []
        for item in sorted(dados["itens"], key=_ordem_item):
            copia = dict(item)
            copia["grupo"] = _grupo_card(item)
            itens.append(copia)
        titulos = dict(dados["titulos_grupos"])
        for item in itens:
            grupo = item.get("grupo") or ""
            if grupo.startswith("grupo:config:") and grupo not in titulos:
                gid = grupo[len("grupo:config:"):]
                titulo = _carregar_grupos().get(gid, {}).get("titulo")
                if titulo:
                    titulos[grupo] = titulo
        pendentes = []
        for evento in dados["pendentes"]:
            e = dict(evento)
            sugestao = _sugerir(e, itens)
            e["sugestao"] = sugestao["id"] if sugestao else None
            pendentes.append(e)
        return {
            "ok": True,
            "itens": itens,
            "titulos_grupos": titulos,
            "pendentes": pendentes,
            "historico": dados["historico"][:100],
            "resumo": _resumo(dados),
            "cores": COR_NOME,
            "ciclo_atual": ciclo_atual(),
            "ciclos": ciclos_recentes(24),
            "atualizado_em": dados.get("atualizado_em"),
        }


# ---------------------------- cadastro e movimentação ----------------------------

def _achar_item(dados: dict, item_id: str) -> dict | None:
    return next((i for i in dados["itens"] if i["id"] == item_id), None)


def salvar_item(d: dict) -> dict:
    codigo = _texto(d.get("codigo"), "código", MAX_CODIGO)
    descricao = _texto(d.get("descricao"), "descrição", MAX_DESCRICAO, obrigatorio=True)
    modelo_toner = _texto(d.get("modelo_toner"), "modelo do toner", MAX_MODELO_TONER)
    cor = str(d.get("cor") or "").strip().upper()[:1]
    if cor not in CORES:
        raise EstoqueErro("cor deve ser K (preto), C (ciano), M (magenta) ou Y (amarelo)")
    modelos = _modelos(d.get("modelos"))
    quantidade = _inteiro(d.get("quantidade", 0), "quantidade")
    minimo = _inteiro(d.get("minimo", 0), "mínimo")
    item_id = _texto(d.get("id"), "id", 40)
    agora = _agora()
    with TRAVA:
        dados = _ler_travado()
        if item_id:
            item = _achar_item(dados, item_id)
            if not item:
                raise NaoEncontrado("item de estoque não encontrado")
        else:
            item = None
        alvo = {"cor": cor, "codigo": codigo, "modelos": modelos}
        duplicado = next((i for i in dados["itens"] if i["id"] != item_id and _equivalente(i, alvo)), None)
        if duplicado:
            raise EstoqueErro(f'já existe um item equivalente: "{duplicado.get("descricao")}"')
        if item is None:
            item = {"id": _novo_id("it"), "criado_em": agora}
            dados["itens"].append(item)
        item.update(codigo=codigo, descricao=descricao, modelo_toner=modelo_toner, cor=cor, modelos=modelos,
                    quantidade=quantidade, minimo=minimo, atualizado_em=agora)
        _gravar_travado(dados)
        return {"ok": True, "item": item, "resumo": _resumo(dados)}


def remover_item(item_id: str) -> dict:
    with TRAVA:
        dados = _ler_travado()
        item = _achar_item(dados, item_id)
        if not item:
            raise NaoEncontrado("item de estoque não encontrado")
        grupo = _grupo_card(item)
        dados["itens"].remove(item)
        if grupo not in {_grupo_card(i) for i in dados["itens"]}:
            dados["titulos_grupos"].pop(grupo, None)
        _gravar_travado(dados)
        return {"ok": True, "resumo": _resumo(dados)}


def salvar_titulo_grupo(d: dict) -> dict:
    """Renomeia o card de um grupo; título vazio volta ao nome automático."""
    grupo = _texto(d.get("grupo"), "grupo", 1000, obrigatorio=True)
    titulo = _texto(d.get("titulo"), "título", MAX_TITULO_GRUPO)
    with TRAVA:
        dados = _ler_travado()
        if not any(_grupo_card(i) == grupo for i in dados["itens"]):
            raise NaoEncontrado("grupo de estoque não encontrado")
        if titulo:
            dados["titulos_grupos"][grupo] = titulo
        else:
            dados["titulos_grupos"].pop(grupo, None)
        _gravar_travado(dados)
        return {"ok": True, "grupo": grupo, "titulo": titulo,
                "titulos_grupos": dict(dados["titulos_grupos"])}


def _novo_historico(dados: dict, tipo: str, item: dict | None, quantidade: int, saldo,
                    impressora_id=None, impressora_nome=None, obs="", extras: dict | None = None) -> dict:
    modelo, explicito = _modelo_do_item(item)
    registro = {
        "id": _novo_id("mv"),
        "em": _agora(),
        "tipo": tipo,
        "item_id": item.get("id") if item else None,
        "modelo_toner": modelo if item else "",
        "modelo_auto": 0 if (item and explicito) else 1,
        "codigo": item.get("codigo") if item else "",
        "descricao": item.get("descricao") if item else "",
        "cor": item.get("cor") if item else None,
        "quantidade": quantidade,
        "saldo": saldo,
        "modelos": list(item.get("modelos") or []) if item else [],
        "impressora_id": impressora_id,
        "impressora_nome": impressora_nome or "",
        "obs": obs[:MAX_OBS],
    }
    if extras:
        registro.update(extras)
    dados["historico"].insert(0, registro)
    del dados["historico"][MAX_HISTORICO:]
    return registro


def movimentar(d: dict) -> dict:
    item_id = _texto(d.get("item_id") or d.get("id"), "item", 40)
    tipo = str(d.get("tipo") or "").strip().lower()
    if tipo not in ("entrada", "saida", "ajuste"):
        raise EstoqueErro("tipo deve ser entrada, saida ou ajuste")
    quantidade = _inteiro(d.get("quantidade", 1), "quantidade", 0 if tipo == "ajuste" else 1)
    obs = _texto(d.get("obs"), "observação", MAX_OBS)
    fornecedor = nota = ""
    valor_unitario = valor_total = None
    if tipo == "entrada":
        fornecedor = _texto(d.get("fornecedor"), "fornecedor", MAX_FORNECEDOR)
        nota = _texto(d.get("nota"), "nota fiscal", MAX_NOTA)
        valor_unitario = _dinheiro(d.get("valor_unitario"), "valor unitário")
        valor_total = _dinheiro(d.get("valor_total"), "valor total")
        if valor_total is None and valor_unitario is not None:
            valor_total = round(valor_unitario * quantidade, 2)
    with TRAVA:
        dados = _ler_travado()
        item = _achar_item(dados, item_id)
        if not item:
            raise NaoEncontrado("item de estoque não encontrado")
        anterior = item["quantidade"]
        if tipo == "entrada":
            novo = anterior + quantidade
            delta = quantidade
        elif tipo == "saida":
            if quantidade > anterior:
                raise SemEstoque(f"saída de {quantidade} maior que o saldo de {anterior} unidade(s)")
            novo = anterior - quantidade
            delta = -quantidade
        else:
            novo = quantidade
            delta = 0
        item["quantidade"] = novo
        item["atualizado_em"] = _agora()
        if tipo == "ajuste":
            obs = obs or f"ajuste de {anterior} para {novo}"
        extras = {"fornecedor": fornecedor, "nota": nota,
                  "valor_unitario": valor_unitario, "valor_total": valor_total}
        _novo_historico(dados, tipo, item, delta, novo, obs=obs, extras=extras)
        _garantir_ledger_travado(dados)  # a entrada nova é copiada para o CSV junto com o histórico
        _gravar_travado(dados)
        return {"ok": True, "item": item, "resumo": _resumo(dados)}


# ---------------------------- trocas detectadas ----------------------------

def _evento_pendente(dados: dict, evento_id: str) -> dict:
    evento = next((e for e in dados["pendentes"] if e["id"] == evento_id), None)
    if not evento:
        raise NaoEncontrado("troca não encontrada: ela já foi confirmada ou ignorada")
    return evento


def confirmar(d: dict) -> dict:
    evento_id = _texto(d.get("id"), "id da troca", 40)
    com_baixa = d.get("baixa") is not False
    item_id = _texto(d.get("item_id"), "item", 40)
    obs = _texto(d.get("obs"), "observação", MAX_OBS)
    with TRAVA:
        dados = _ler_travado()
        evento = _evento_pendente(dados, evento_id)
        item = _achar_item(dados, item_id) if item_id else None
        if item_id and not item:
            raise NaoEncontrado("item de estoque não encontrado")
        if com_baixa:
            item = item or _sugerir(evento, dados["itens"])
            if not item:
                raise SemEstoque("não há item de estoque para este toner; cadastre o item ou confirme sem baixa")
            if item["quantidade"] < 1:
                raise SemEstoque(f'"{_rotulo(item)}" está com quantidade {item["quantidade"]}; '
                                 "reponha o estoque ou confirme sem baixa")
            item["quantidade"] -= 1
            item["atualizado_em"] = _agora()
        dados["pendentes"].remove(evento)
        _novo_historico(
            dados, "troca", item, -1 if com_baixa else 0,
            item["quantidade"] if item else None,
            evento.get("impressora_id"), evento.get("impressora_nome"),
            obs or ("baixa de 1 unidade" if com_baixa else "sem baixa no estoque (confirmado pelo TI)"),
        )
        _gravar_travado(dados)
        return {"ok": True, "sem_baixa": not com_baixa, "item": item, "evento": evento,
                "resumo": _resumo(dados)}


def ignorar(d: dict) -> dict:
    evento_id = _texto(d.get("id"), "id da troca", 40)
    with TRAVA:
        dados = _ler_travado()
        evento = _evento_pendente(dados, evento_id)
        dados["pendentes"].remove(evento)
        _novo_historico(dados, "ignorado", None, 0, None,
                        evento.get("impressora_id"), evento.get("impressora_nome"),
                        "marcada como não trocada")
        _gravar_travado(dados)
        return {"ok": True, "resumo": _resumo(dados)}


def _criar_itens(dados: dict, estado: dict) -> tuple:
    """Cria os itens que faltam e completa modelos de itens compartilhados, sem mexer em saldos."""
    criados = ja_existentes = 0
    for imp in estado.get("impressoras") or []:
        if not isinstance(imp, dict) or not imp.get("online"):
            continue
        modelo = " ".join(str(imp.get("modelo") or "").split())[:80]
        if not modelo:
            continue
        for s in imp.get("suprimentos") or []:
            if not isinstance(s, dict):
                continue
            cor = str(s.get("cor") or "").upper()
            if cor not in CORES:
                continue
            codigo = ""
            if _base_modelo_hp(modelo):
                codigo = codigo_do_nome(s.get("nome"), modelo) or ""
            rascunho = {"cor": cor, "codigo": codigo, "modelos": [modelo]}
            chave = _chave_agrupamento(rascunho)
            item = next((i for i in dados["itens"]
                         if i.get("cor") == cor and _chave_agrupamento(i) == chave), None)
            if item is None:
                item = next((i for i in dados["itens"] if _equivalente(i, rascunho)), None)
            if item:
                ja_existentes += 1
                auto = _descricao_eh_auto(item)
                mudou_item = False
                if codigo and not str(item.get("codigo") or "").strip():
                    item["codigo"] = codigo[:MAX_CODIGO]
                    mudou_item = True
                atuais = item.get("modelos") or []
                vistos = {_norm_modelo(m) for m in atuais}
                if _norm_modelo(modelo) not in vistos and len(atuais) < MAX_MODELOS:
                    atuais = atuais + [modelo]
                    item["modelos"] = atuais
                    mudou_item = True
                if mudou_item:
                    if auto:
                        item["descricao"] = _descricao_para(cor, item.get("codigo"), item.get("modelos"))
                    item["atualizado_em"] = _agora()
                continue
            agora = _agora()
            dados["itens"].append({
                "id": _novo_id("it"),
                "codigo": codigo[:MAX_CODIGO],
                "descricao": _descricao_para(cor, codigo, [modelo]),
                "modelo_toner": "",
                "cor": cor,
                "modelos": [modelo],
                "quantidade": 0,
                "minimo": 1,
                "criado_em": agora,
                "atualizado_em": agora,
            })
            criados += 1
    return criados, ja_existentes


def gerar_iniciais() -> dict:
    """Agrupa equivalências e cria itens para todo o parque (não sobrescreve saldos)."""
    try:
        estado = json.loads((DADOS / "estado.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        raise EstoqueErro("estado.json ainda não existe: rode uma coleta e tente de novo") from None
    if not isinstance(estado, dict) or not estado.get("impressoras"):
        raise EstoqueErro("nenhuma impressora no estado: rode uma coleta e tente de novo")
    with TRAVA:
        dados = _ler_travado()
        agrupados = _agrupar_itens(dados)
        criados, ja_existentes = _criar_itens(dados, estado)
        dados["semeado"] = True
        _gravar_travado(dados)
        return {"ok": True, "criados": criados, "ja_existentes": ja_existentes,
                "agrupados": agrupados, "itens": len(dados["itens"]), "resumo": _resumo(dados)}


def detectar(estado: dict, ids_validos=None) -> list:
    """Compara a leitura atual com o baseline e devolve as trocas pendentes criadas."""
    if not isinstance(estado, dict):
        return []
    impressoras = [i for i in estado.get("impressoras") or [] if isinstance(i, dict)]
    ids = {str(i) for i in ids_validos} if ids_validos is not None else {str(i.get("id")) for i in impressoras}
    agora = _agora()
    criadas = []
    with TRAVA:
        dados = _ler_travado()
        mudou = False
        if _int_seguro(dados.get("grupos_versao")) < GRUPOS_VERSAO:
            _agrupar_itens(dados)
            mudou = True
        if not dados["semeado"]:
            tem_modelo = any(i.get("online") and str(i.get("modelo") or "").strip() for i in impressoras)
            if tem_modelo or dados["itens"]:
                _criar_itens(dados, estado)
                dados["semeado"] = True
                mudou = True
        base = dados["baseline"]
        if ids:  # lista vazia (JSON inválido, por exemplo) não pode apagar as referências
            for chave in list(base):
                if chave.rsplit("|", 1)[0] not in ids:
                    del base[chave]
                    mudou = True
            antes = len(dados["pendentes"])
            dados["pendentes"] = [p for p in dados["pendentes"] if p.get("impressora_id") in ids]
            if len(dados["pendentes"]) != antes:
                mudou = True
        for imp in impressoras:
            pid = str(imp.get("id") or "")
            if not pid or pid not in ids or not imp.get("online"):
                continue
            trocas = (imp.get("brother") or {}).get("trocas")
            if not isinstance(trocas, dict):
                trocas = {}
            for s in imp.get("suprimentos") or []:
                if not isinstance(s, dict):
                    continue
                cor = str(s.get("cor") or "").upper()
                nivel = s.get("nivel_pct")
                if cor not in CORES or not isinstance(nivel, (int, float)) or nivel < 0:
                    continue
                nivel = int(nivel)
                chave = f"{pid}|{cor}"
                atual_trocas = trocas.get("toner_" + cor)
                if not isinstance(atual_trocas, (int, float)):
                    atual_trocas = None
                anterior = base.get(chave)
                if anterior is None:
                    base[chave] = {"nivel": nivel, "visto_em": agora, "trocas": atual_trocas}
                    mudou = True
                    continue
                nivel_anterior = anterior.get("nivel")
                ja_pendente = next((p for p in dados["pendentes"]
                                    if p.get("impressora_id") == pid and p.get("cor") == cor), None)
                if (isinstance(nivel_anterior, (int, float))
                        and nivel_anterior < LIMIAR_ANTERIOR and nivel >= LIMIAR_NOVO and not ja_pendente):
                    evento = {
                        "id": _novo_id("ev"),
                        "impressora_id": pid,
                        "impressora_nome": str(imp.get("nome") or pid)[:80],
                        "local": str(imp.get("local") or "")[:80],
                        "modelo": str(imp.get("modelo") or "")[:80],
                        "cor": cor,
                        "nome_suprimento": str(s.get("nome") or "")[:80],
                        "nivel_anterior": int(nivel_anterior),
                        "nivel_novo": nivel,
                        "criado_em": agora,
                        "brother_trocas_antes": int(anterior["trocas"]) if anterior.get("trocas") is not None else None,
                        "brother_trocas_depois": int(atual_trocas) if atual_trocas is not None else None,
                    }
                    dados["pendentes"].append(evento)
                    criadas.append(evento)
                    mudou = True
                if anterior.get("nivel") != nivel or anterior.get("trocas") != atual_trocas:
                    base[chave] = {"nivel": nivel, "visto_em": agora, "trocas": atual_trocas}
                    mudou = True
        if mudou:
            _gravar_travado(dados)
    return criadas


def esquecer_impressora(impressora_id: str):
    """Descarta baseline e pendências de uma impressora removida do cadastro (o histórico fica)."""
    pid = str(impressora_id or "")
    if not pid:
        return
    with TRAVA:
        dados = _ler_travado()
        mudou = False
        for chave in list(dados["baseline"]):
            if chave.rsplit("|", 1)[0] == pid:
                del dados["baseline"][chave]
                mudou = True
        antes = len(dados["pendentes"])
        dados["pendentes"] = [p for p in dados["pendentes"] if p.get("impressora_id") != pid]
        if len(dados["pendentes"]) != antes:
            mudou = True
        if mudou:
            _gravar_travado(dados)


if __name__ == "__main__":
    print(json.dumps(ler_api(), ensure_ascii=False, indent=2))
