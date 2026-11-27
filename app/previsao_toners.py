r"""Previsão de vida útil de toner a partir de 10%.

LÊ:      dados/estado.json (estado atual) e dados/historico*.csv (séries de nível e páginas).
GRAVA:   dados/toner_ciclos.json (ciclos abertos, concluídos e contadores diários) e
         dados/toner_historico.csv (log de eventos).
ADICIONA: "previsao" em cada toner K/C/M/Y do estado, antes de estado.json ser gravado.

REGRAS:  o ciclo começa na primeira leitura <=10% e termina na troca detectada (salto para
         >=99%), em reset de contador ou na remoção da impressora. Sem troca registrada, a
         estimativa usa 0% como referência. A média é por modelo+cor; se não houver, por
         impressora+cor; se não houver, pelo ritmo atual. Nada é enviado à impressora.
"""
from __future__ import annotations

import argparse
import csv
import json
import math
import os
import re
import tempfile
import threading
from collections import defaultdict
from datetime import datetime
from pathlib import Path
from statistics import mean

AQUI = Path(__file__).parent
DADOS = AQUI / "dados"
ARQUIVO_CICLOS = "toner_ciclos.json"
ARQUIVO_LOG = "toner_historico.csv"
CORES = ("K", "C", "M", "Y")
LIMITE_PCT = 10
LIMIAR_TROCA = 99
LIMIAR_ANTERIOR = 95
MAX_PAGINAS = 100_000_000
MAX_DIAS_CONTADOR = 31
JANELA_RITMO = 7
TAMANHO_LOG = 2 * 1024 * 1024
VERSAO = 1
TRAVA = threading.RLock()

CABECALHO = [
    "registrado_em", "evento", "impressora_id", "impressora_nome", "modelo", "cor",
    "nivel_pct", "paginas", "ciclo_id", "inicio_em", "inicio_nivel", "inicio_paginas",
    "inicio_10_em", "inicio_paginas_10", "paginas_ciclo", "paginas_10", "dias_ciclo",
    "dias_10", "paginas_por_pct", "paginas_por_dia", "paginas_restantes", "dias_restantes",
    "fonte", "confianca", "observacao",
]


# ───────────────────────── utilidades ─────────────────────────
def _agora(valor=None) -> datetime:
    if isinstance(valor, datetime):
        return valor.replace(microsecond=0)
    if isinstance(valor, str) and valor:
        try:
            return datetime.fromisoformat(valor).replace(microsecond=0)
        except ValueError:
            pass
    return datetime.now().replace(microsecond=0)


def _iso(dt: datetime) -> str:
    return dt.isoformat(timespec="seconds")


def _parse_data(valor):
    if isinstance(valor, datetime):
        return valor.replace(microsecond=0)
    if not valor:
        return None
    try:
        return datetime.fromisoformat(str(valor)).replace(microsecond=0)
    except ValueError:
        return None


def _num(valor):
    if isinstance(valor, bool):
        return None
    if isinstance(valor, (int, float)):
        return float(valor) if math.isfinite(valor) else None
    try:
        texto = str(valor).strip().replace(",", ".")
        if not texto:
            return None
        numero = float(texto)
        return numero if math.isfinite(numero) else None
    except (TypeError, ValueError):
        return None


def _nivel(valor):
    numero = _num(valor)
    if numero is None:
        return None
    numero = int(round(numero))
    return numero if 0 <= numero <= 100 else None


def _paginas(valor):
    numero = _num(valor)
    if numero is None:
        return None
    numero = int(round(numero))
    return numero if 0 <= numero < MAX_PAGINAS else None


def _chave(pid, cor) -> str:
    return f"{pid}|{str(cor).upper()}"


def _campo(previsao, chave, alternativa=None):
    """Valor da previsão, caindo para o dado do ciclo quando a previsão não tem o campo."""
    valor = (previsao or {}).get(chave)
    if valor is not None:
        return valor
    return alternativa if alternativa is not None else ""


def _modelo_norm(modelo) -> str:
    texto = " ".join(str(modelo or "").strip().upper().split())
    texto = re.sub(r"\s+(SERIES|SÉRIE|SERIE)$", "", texto)
    return texto


def _novo_id(pid, cor, inicio) -> str:
    base = re.sub(r"[^A-Za-z0-9]+", "_", f"{pid}_{cor}_{inicio}").strip("_")
    return "tc_" + base[:90]


def _vazio() -> dict:
    return {
        "versao": VERSAO,
        "inicializado": False,
        "atualizado_em": None,
        "abertos": {},
        "concluidos": [],
        "contadores_diarios": {},
    }


def _ler_ciclos(dados_dir: Path) -> dict:
    arquivo = Path(dados_dir) / ARQUIVO_CICLOS
    try:
        bruto = json.loads(arquivo.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return _vazio()
    if not isinstance(bruto, dict):
        return _vazio()
    dados = _vazio()
    dados["versao"] = int(bruto.get("versao") or VERSAO)
    dados["inicializado"] = bool(bruto.get("inicializado"))
    dados["atualizado_em"] = bruto.get("atualizado_em")
    for chave, valor in (bruto.get("abertos") or {}).items():
        if isinstance(chave, str) and isinstance(valor, dict):
            dados["abertos"][chave] = valor
    for valor in bruto.get("concluidos") or []:
        if isinstance(valor, dict):
            dados["concluidos"].append(valor)
    for pid, dias in (bruto.get("contadores_diarios") or {}).items():
        if isinstance(pid, str) and isinstance(dias, dict):
            limpos = {}
            for dia, paginas in dias.items():
                paginas = _paginas(paginas)
                if paginas is not None:
                    limpos[str(dia)] = paginas
            dados["contadores_diarios"][pid] = limpos
    return dados


def _gravar_ciclos(dados: dict, dados_dir: Path) -> None:
    dados_dir = Path(dados_dir)
    dados_dir.mkdir(exist_ok=True)
    arquivo = dados_dir / ARQUIVO_CICLOS
    with tempfile.NamedTemporaryFile("w", encoding="utf-8", newline="", dir=dados_dir,
                                     prefix=ARQUIVO_CICLOS + ".", suffix=".tmp", delete=False) as f:
        f.write(json.dumps(dados, ensure_ascii=False, indent=2))
        f.flush()
        os.fsync(f.fileno())
        temporario = Path(f.name)
    try:
        temporario.replace(arquivo)
    finally:
        if temporario.exists():
            temporario.unlink()


def _ler_historico(dados_dir: Path):
    """Lê historico*.csv e devolve (séries por impressora+cor, contadores diários por impressora)."""
    series = defaultdict(list)
    diarios = defaultdict(dict)
    for arquivo in sorted(Path(dados_dir).glob("historico*.csv")):
        if arquivo.name == ARQUIVO_LOG:
            continue
        try:
            f = arquivo.open("r", encoding="utf-8", newline="")
        except OSError:
            continue
        with f:
            for linha in csv.DictReader(f):
                if str(linha.get("online") or "") not in ("1", "true", "True"):
                    continue
                cor = str(linha.get("suprimento") or "").upper()
                if cor not in CORES:
                    continue
                pid = str(linha.get("impressora") or "")
                if not pid:
                    continue
                quando = _parse_data(linha.get("coletado_em"))
                nivel = _nivel(linha.get("nivel_pct"))
                if not quando or nivel is None:
                    continue
                paginas = _paginas(linha.get("paginas"))
                series[_chave(pid, cor)].append((quando, nivel, paginas))
                if paginas is not None:
                    diarios[pid][quando.date().isoformat()] = paginas
    for chave in list(series):
        ordenada = sorted(series[chave], key=lambda item: item[0])
        limpa = []
        for item in ordenada:
            if limpa and limpa[-1][0] == item[0]:
                limpa[-1] = item
            else:
                limpa.append(item)
        series[chave] = limpa
    for pid in list(diarios):
        diarios[pid] = dict(sorted(diarios[pid].items())[-MAX_DIAS_CONTADOR:])
    return dict(series), {pid: dict(dias) for pid, dias in diarios.items()}


# ───────────────────────── ciclo ─────────────────────────
def _inicio_no_indice(serie, idx):
    """Começo da sequência de leituras <=10% que termina em idx e a leitura anterior (se houver)."""
    if not serie or idx < 0 or idx >= len(serie):
        return 0, None
    i = idx
    while i > 0:
        quando, nivel, paginas = serie[i]
        antes, nivel_antes, paginas_antes = serie[i - 1]
        if nivel_antes > LIMITE_PCT:
            return i, i - 1
        if nivel_antes >= 50 and nivel_antes - nivel >= 20:
            return i, i - 1  # troca anterior sem passar por 99%
        if paginas is not None and paginas_antes is not None and paginas < paginas_antes:
            return i, i - 1  # contador reiniciado
        if (quando - antes).total_seconds() > 30 * 86400:
            return i, i - 1  # intervalo grande: não mistura ciclos
        i -= 1
    return i, None


def _run_inicio(serie):
    if not serie or serie[-1][1] > LIMITE_PCT:
        return None
    return _inicio_no_indice(serie, len(serie) - 1)


def _dados_inicio(serie, idx):
    """Dados do começo observado e a estimativa do ponto exato de 10%."""
    i, idx_anterior = _inicio_no_indice(serie, idx)
    quando, nivel, paginas = serie[i]
    anterior = serie[idx_anterior] if idx_anterior is not None and 0 <= idx_anterior < len(serie) else None
    quando_10, paginas_10 = quando, paginas
    origem = "historico"
    normalizado = nivel != LIMITE_PCT
    if anterior:
        antes, nivel_antes, paginas_antes = anterior
        if (nivel_antes > LIMITE_PCT and nivel < nivel_antes
                and paginas is not None and paginas_antes is not None):
            fracao = (nivel_antes - LIMITE_PCT) / (nivel_antes - nivel)
            fracao = max(0.0, min(1.0, fracao))
            quando_10 = antes + (quando - antes) * fracao
            paginas_10 = paginas_antes + (paginas - paginas_antes) * fracao
            paginas_10 = max(paginas_antes, min(paginas, paginas_10))
            if quando_10 < antes:
                quando_10 = antes
            if quando_10 > quando:
                quando_10 = quando
            origem = "interpolado"
    elif nivel == LIMITE_PCT:
        origem = "cruzamento"
    return {
        "inicio_em": _iso(quando),
        "inicio_nivel": nivel,
        "inicio_paginas": paginas,
        "inicio_10_em": _iso(quando_10),
        "inicio_paginas_10": int(round(paginas_10)) if paginas_10 is not None else None,
        "origem_inicio": origem,
        "normalizado": normalizado,
    }


def _criar_ciclo(serie, idx, imp, cor, suprimento, agora, nivel, paginas, capacidade=None):
    """Monta o registro do ciclo aberto. O chamador grava o evento inicio_10."""
    info = _dados_inicio(serie, idx)
    i, _ = _inicio_no_indice(serie, idx)
    trecho = serie[i:idx + 1]
    niveis = [n for _, n, _ in trecho if n is not None]
    minimo = min(niveis) if niveis else nivel
    paginas_minimo = None
    for _, n, p in trecho:
        if n == minimo:
            paginas_minimo = p
            break
    if paginas_minimo is None:
        paginas_minimo = paginas
    trocas = ((imp.get("brother") or {}).get("trocas") or {})
    trocas_agora = _num(trocas.get("toner_" + cor))
    return {
        "id": _novo_id(str(imp.get("id") or ""), cor, info["inicio_em"]),
        "impressora_id": str(imp.get("id") or ""),
        "impressora_nome": str(imp.get("nome") or imp.get("id") or ""),
        "modelo": str(imp.get("modelo") or ""),
        "cor": cor,
        "nome_suprimento": str(suprimento.get("nome") or ""),
        "inicio_em": info["inicio_em"],
        "inicio_nivel": info["inicio_nivel"],
        "inicio_paginas": info["inicio_paginas"],
        "inicio_10_em": info["inicio_10_em"],
        "inicio_paginas_10": info["inicio_paginas_10"],
        "origem_inicio": info["origem_inicio"],
        "normalizado": info["normalizado"],
        "ultima_em": _iso(agora),
        "ultimo_nivel": nivel,
        "ultimo_paginas": paginas,
        "nivel_minimo": minimo,
        "paginas_nivel_minimo": paginas_minimo,
        "nivel_ultimo_log": info["inicio_nivel"],
        "ultimo_resumo": agora.date().isoformat(),
        "capacidade": _paginas(capacidade),
        "trocas_inicio": trocas_agora,
        "log_inicio": False,
    }


def _normalizar_concluido(ciclo: dict) -> dict:
    """Calcula páginas e dias desde 10% para o ciclo concluído.

    Só normaliza quando o início em 10% foi observado (cruzamento) ou
    interpolado entre uma leitura acima e outra abaixo. Ciclo que começou
    abaixo de 10%, sem leitura anterior, não tem ponto de 10% e fica fora da
    média (paginas_10/dias_10 nulos).
    """
    origem = str(ciclo.get("origem_inicio") or "")
    inicio_nivel = _nivel(ciclo.get("inicio_nivel"))
    if origem not in ("interpolado", "cruzamento") and inicio_nivel != LIMITE_PCT:
        ciclo["paginas_10"] = None
        ciclo["dias_10"] = None
        return ciclo
    inicio = _paginas(ciclo.get("inicio_paginas_10"))
    fim = _paginas(ciclo.get("fim_paginas"))
    paginas_ciclo = _paginas(ciclo.get("paginas_ciclo"))
    inicio_em = _parse_data(ciclo.get("inicio_10_em")) or _parse_data(ciclo.get("inicio_em"))
    fim_em = _parse_data(ciclo.get("fim_em"))
    dias_ciclo = _num(ciclo.get("dias_ciclo"))
    paginas_10 = None
    dias_10 = None
    if inicio is not None and fim is not None and fim >= inicio:
        paginas_10 = fim - inicio
    elif paginas_ciclo is not None and inicio_nivel and inicio_nivel > 0:
        paginas_10 = paginas_ciclo * LIMITE_PCT / inicio_nivel
    if inicio_em and fim_em and fim_em >= inicio_em:
        dias_10 = (fim_em - inicio_em).total_seconds() / 86400
    elif dias_ciclo is not None and inicio_nivel and inicio_nivel > 0:
        dias_10 = dias_ciclo * LIMITE_PCT / inicio_nivel
    ciclo["paginas_10"] = round(paginas_10, 2) if paginas_10 is not None else None
    ciclo["dias_10"] = round(dias_10, 3) if dias_10 is not None else None
    return ciclo


def _fechar(aberto, nivel, paginas, agora, motivo, confirmado, dados, dados_dir):
    """Fecha um ciclo, registra no JSON e grava o evento no log."""
    fim_paginas = paginas if paginas is not None else _paginas(aberto.get("ultimo_paginas"))
    fim_nivel = nivel if nivel is not None else _nivel(aberto.get("ultimo_nivel"))
    ciclo = dict(aberto)
    for campo in ("previsao", "log_inicio", "nivel_ultimo_log", "ultimo_resumo"):
        ciclo.pop(campo, None)
    ciclo["fim_em"] = _iso(agora)
    ciclo["fim_nivel"] = fim_nivel
    ciclo["fim_paginas"] = fim_paginas
    inicio_paginas = _paginas(aberto.get("inicio_paginas"))
    ciclo["paginas_ciclo"] = (fim_paginas - inicio_paginas) if (
        fim_paginas is not None and inicio_paginas is not None and fim_paginas >= inicio_paginas) else None
    inicio_em = _parse_data(aberto.get("inicio_em"))
    ciclo["dias_ciclo"] = ((agora - inicio_em).total_seconds() / 86400) if (
        inicio_em and agora >= inicio_em) else None
    ciclo["motivo"] = motivo
    ciclo["confirmado"] = bool(confirmado)
    _normalizar_concluido(ciclo)
    dados["concluidos"].append(ciclo)
    _log(motivo, ciclo, fim_nivel, fim_paginas, None, f"fim: {motivo}", dados_dir)
    return ciclo


def _ritmo_dia(pid, paginas, agora, diarios):
    """Média de páginas por dia, usando o contador mais próximo de 7 dias atrás."""
    if paginas is None:
        return None
    hoje = agora.date()
    snaps = {}
    for dia, valor in (diarios.get(pid) or {}).items():
        data = _parse_data(dia)
        valor = _paginas(valor)
        if data and valor is not None:
            snaps[data.date()] = valor
    if hoje not in snaps or paginas >= snaps[hoje]:
        snaps[hoje] = paginas
    if len(snaps) < 2:
        return 0.0
    candidatos = []
    for data, valor in snaps.items():
        delta = (hoje - data).days
        if 1 <= delta <= MAX_DIAS_CONTADOR:
            candidatos.append((abs(delta - JANELA_RITMO), -delta, data, valor, delta))
    if not candidatos:
        return 0.0
    candidatos.sort(key=lambda item: (item[0], item[1]))
    _, _, _, valor, delta = candidatos[0]
    diferenca = paginas - valor
    return diferenca / delta if diferenca >= 0 else 0.0


def _media(concluidos, pid, cor, modelo):
    """Média de ciclos completos: modelo+cor, depois impressora+cor."""
    validos = []
    for ciclo in concluidos or []:
        if not isinstance(ciclo, dict):
            continue
        if str(ciclo.get("motivo")) != "troca" or not ciclo.get("confirmado"):
            continue
        if str(ciclo.get("cor") or "").upper() != cor:
            continue
        paginas = _num(ciclo.get("paginas_10"))
        dias = _num(ciclo.get("dias_10"))
        if paginas is None and dias is None:
            continue
        validos.append(ciclo)

    def calcular(lista):
        paginas = [x for x in (_num(c.get("paginas_10")) for c in lista) if x is not None and x > 0]
        dias = [x for x in (_num(c.get("dias_10")) for c in lista) if x is not None and x > 0]
        return (mean(paginas) if paginas else None,
                mean(dias) if dias else None,
                len(lista))

    modelo_norm = _modelo_norm(modelo)
    if modelo_norm:
        mesmo_modelo = [c for c in validos if _modelo_norm(c.get("modelo")) == modelo_norm]
        if mesmo_modelo:
            paginas, dias, total = calcular(mesmo_modelo)
            if paginas is not None or dias is not None:
                return paginas, dias, total, "media_modelo"
    mesma_impressora = [c for c in validos if str(c.get("impressora_id")) == str(pid)]
    if mesma_impressora:
        paginas, dias, total = calcular(mesma_impressora)
        if paginas is not None or dias is not None:
            return paginas, dias, total, "media_impressora"
    return None, None, 0, None


def _estimar(ciclo, nivel, paginas, agora, concluidos, diarios, pid, modelo):
    """Estimativa do ciclo aberto: média histórica quando existe; senão, ritmo atual."""
    inicio_em = _parse_data(ciclo.get("inicio_em"))
    inicio_nivel = _nivel(ciclo.get("inicio_nivel"))
    inicio_paginas = _paginas(ciclo.get("inicio_paginas"))
    inicio_paginas_10 = _paginas(ciclo.get("inicio_paginas_10"))
    paginas_ciclo = (paginas - inicio_paginas) if (
        paginas is not None and inicio_paginas is not None and paginas >= inicio_paginas) else None
    paginas_10 = (paginas - inicio_paginas_10) if (
        paginas is not None and inicio_paginas_10 is not None and paginas >= inicio_paginas_10) else None
    dias_ciclo = ((agora - inicio_em).total_seconds() / 86400) if (
        inicio_em and agora >= inicio_em) else None
    inicio_10_em = _parse_data(ciclo.get("inicio_10_em"))
    dias_10 = ((agora - inicio_10_em).total_seconds() / 86400) if (
        inicio_10_em and agora >= inicio_10_em) else None

    ritmo_pct = None
    if inicio_nivel and inicio_paginas is not None:
        if paginas is not None and nivel < inicio_nivel and paginas > inicio_paginas:
            ritmo_pct = (paginas - inicio_paginas) / (inicio_nivel - nivel)
        else:
            minimo = _nivel(ciclo.get("nivel_minimo"))
            paginas_minimo = _paginas(ciclo.get("paginas_nivel_minimo"))
            if (minimo is not None and minimo < inicio_nivel
                    and paginas_minimo is not None and paginas_minimo > inicio_paginas):
                ritmo_pct = (paginas_minimo - inicio_paginas) / (inicio_nivel - minimo)
    if ritmo_pct is not None and ritmo_pct <= 0:
        ritmo_pct = None

    ritmo_dia = _ritmo_dia(pid, paginas, agora, diarios)
    if ritmo_dia is not None and ritmo_dia < 0.5:
        ritmo_dia = 0.0

    media_paginas, media_dias, ciclos_base, fonte_media = _media(
        concluidos, pid, str(ciclo.get("cor") or "").upper(), modelo)
    nivel_base = max(0, min(LIMITE_PCT, nivel))
    media_paginas_restantes = (media_paginas * nivel_base / LIMITE_PCT) if media_paginas is not None else None
    media_dias_restantes = (media_dias * nivel_base / LIMITE_PCT) if media_dias is not None else None

    paginas_restantes = (ritmo_pct * nivel) if (ritmo_pct is not None and nivel is not None) else None
    dias_restantes = (paginas_restantes / ritmo_dia) if (
        paginas_restantes is not None and ritmo_dia and ritmo_dia > 0) else None

    capacidade = _paginas(ciclo.get("capacidade"))
    paginas_capacidade = (capacidade / 100 * nivel) if (capacidade and nivel is not None) else None

    if media_paginas_restantes is not None or media_dias_restantes is not None:
        fonte = fonte_media or "media"
        paginas_estimadas = media_paginas_restantes
        dias_estimados = media_dias_restantes
    elif paginas_restantes is not None or dias_restantes is not None:
        fonte = "ritmo_atual"
        paginas_estimadas = paginas_restantes
        dias_estimados = dias_restantes
    elif paginas_capacidade is not None:
        fonte = "capacidade"
        paginas_estimadas = paginas_capacidade
        dias_estimados = None
    else:
        fonte = "sem_dados"
        paginas_estimadas = None
        dias_estimados = None

    confianca = "sem_dados"
    if fonte_media and ciclos_base >= 3:
        confianca = "alta"
    elif fonte_media and ciclos_base >= 1:
        confianca = "media"
    elif ritmo_pct is not None and paginas_ciclo is not None and paginas_ciclo >= 30 and (dias_ciclo or 0) >= 1:
        confianca = "media"
    elif ritmo_pct is not None:
        confianca = "baixa"
    if ciclo.get("origem_inicio") in ("historico", "primeira_leitura") and confianca == "alta":
        confianca = "media"

    observacoes = []
    if ciclo.get("origem_inicio") == "historico":
        observacoes.append(f"início recuperado do histórico ({inicio_nivel}%)")
    elif ciclo.get("normalizado"):
        observacoes.append(f"início estimado em 10% a partir de {inicio_nivel}%")
    if fonte_media:
        observacoes.append(f"média de {ciclos_base} troca{'s' if ciclos_base != 1 else ''} "
                           + ("do modelo" if fonte_media == "media_modelo" else "da impressora"))
    if ritmo_pct is None and not fonte_media:
        observacoes.append("sem queda observada desde o início")
    if ritmo_dia == 0:
        observacoes.append("sem uso relevante no período")
    if nivel == 0:
        observacoes.append("toner em 0%; a troca pode ocorrer a qualquer momento")

    return {
        "nivel": nivel,
        "inicio_em": ciclo.get("inicio_em"),
        "inicio_nivel": inicio_nivel,
        "inicio_10_em": ciclo.get("inicio_10_em"),
        "paginas_no_ciclo": paginas_ciclo,
        "paginas_10": paginas_10,
        "dias_no_ciclo": round(dias_ciclo, 2) if dias_ciclo is not None else None,
        "dias_10": round(dias_10, 2) if dias_10 is not None else None,
        "paginas_por_pct": round(ritmo_pct, 2) if ritmo_pct is not None else None,
        "paginas_por_dia": round(ritmo_dia, 2) if ritmo_dia is not None else None,
        "paginas_restantes": round(paginas_restantes) if paginas_restantes is not None else None,
        "dias_restantes": round(dias_restantes, 1) if dias_restantes is not None else None,
        "media_paginas": round(media_paginas) if media_paginas is not None else None,
        "media_dias": round(media_dias, 1) if media_dias is not None else None,
        "media_paginas_restantes": round(media_paginas_restantes) if media_paginas_restantes is not None else None,
        "media_dias_restantes": round(media_dias_restantes, 1) if media_dias_restantes is not None else None,
        "ciclos_base": ciclos_base,
        "fonte": fonte,
        "paginas_estimadas": round(paginas_estimadas) if paginas_estimadas is not None else None,
        "dias_estimados": round(dias_estimados, 1) if dias_estimados is not None else None,
        "confianca": confianca,
        "observacao": "; ".join(observacoes),
    }


def _evento_ja_logado(arquivo: Path, evento: str, ciclo_id: str) -> bool:
    if not arquivo.exists() or not ciclo_id:
        return False
    try:
        with arquivo.open("r", encoding="utf-8-sig", newline="") as f:
            for linha in csv.DictReader(f, delimiter=";"):
                if linha.get("evento") == evento and linha.get("ciclo_id") == ciclo_id:
                    return True
    except OSError:
        pass
    return False


def _log(evento, ciclo, nivel, paginas, previsao, observacao, dados_dir):
    dados_dir = Path(dados_dir)
    dados_dir.mkdir(exist_ok=True)
    arquivo = dados_dir / ARQUIVO_LOG
    if evento in ("inicio_10", "troca") and _evento_ja_logado(arquivo, evento, ciclo.get("id")):
        return
    novo = not arquivo.exists()
    if arquivo.exists() and arquivo.stat().st_size > TAMANHO_LOG:
        arquivo.replace(dados_dir / f"toner_historico_{datetime.now():%Y-%m-%d_%H%M%S_%f}.csv")
        novo = True
    previsao = previsao or {}
    linha = [
        _iso(datetime.now()),
        evento,
        ciclo.get("impressora_id", ""),
        ciclo.get("impressora_nome", ""),
        ciclo.get("modelo", ""),
        ciclo.get("cor", ""),
        nivel if nivel is not None else "",
        paginas if paginas is not None else "",
        ciclo.get("id", ""),
        ciclo.get("inicio_em", ""),
        ciclo.get("inicio_nivel", ""),
        ciclo.get("inicio_paginas", ""),
        ciclo.get("inicio_10_em", ""),
        ciclo.get("inicio_paginas_10", ""),
        previsao.get("paginas_no_ciclo", ciclo.get("paginas_ciclo", "")),
        _campo(previsao, "paginas_10", ciclo.get("paginas_10")),
        _campo(previsao, "dias_no_ciclo", ciclo.get("dias_ciclo")),
        _campo(previsao, "dias_10", ciclo.get("dias_10")),
        previsao.get("paginas_por_pct", ""),
        previsao.get("paginas_por_dia", ""),
        _campo(previsao, "paginas_estimadas", previsao.get("paginas_restantes")),
        _campo(previsao, "dias_estimados", previsao.get("dias_restantes")),
        previsao.get("fonte", ""),
        previsao.get("confianca", ""),
        observacao or "",
    ]
    with arquivo.open("a", newline="", encoding="utf-8-sig" if novo else "utf-8") as f:
        escritor = csv.writer(f, delimiter=";")
        if novo:
            escritor.writerow(CABECALHO)
        escritor.writerow(linha)


def _fechar_reconstruido(ciclo, fim_em, fim_nivel, fim_paginas, motivo, confirmado, dados):
    registro = dict(ciclo)
    registro.pop("_acima", None)
    registro.pop("previsao", None)
    registro["fim_em"] = _iso(fim_em)
    registro["fim_nivel"] = fim_nivel
    registro["fim_paginas"] = fim_paginas
    inicio_paginas = _paginas(registro.get("inicio_paginas"))
    registro["paginas_ciclo"] = (fim_paginas - inicio_paginas) if (
        fim_paginas is not None and inicio_paginas is not None and fim_paginas >= inicio_paginas) else None
    inicio_em = _parse_data(registro.get("inicio_em"))
    registro["dias_ciclo"] = ((fim_em - inicio_em).total_seconds() / 86400) if (
        inicio_em and fim_em >= inicio_em) else None
    registro["motivo"] = motivo
    registro["confirmado"] = bool(confirmado)
    _normalizar_concluido(registro)
    dados["concluidos"].append(registro)
    return registro


def reconstruir(estado=None, dados_dir=None, agora=None, gravar=True):
    """Reconstrói ciclos e contadores diários a partir de historico*.csv."""
    dados_dir = Path(dados_dir or DADOS)
    series, diarios = _ler_historico(dados_dir)
    if agora is None:  # reconstrução avulsa: estima a partir da última leitura, não do relógio de hoje
        ultimas = [serie[-1][0] for serie in series.values() if serie]
        agora = max(ultimas) if ultimas else datetime.now()
    agora = _agora(agora)
    imp_map = {}
    if isinstance(estado, dict):
        for imp in estado.get("impressoras") or []:
            if isinstance(imp, dict) and imp.get("id"):
                imp_map[str(imp["id"])] = imp
    dados = _vazio()
    dados["inicializado"] = True
    dados["contadores_diarios"] = {
        pid: dict(sorted(dias.items())[-MAX_DIAS_CONTADOR:]) for pid, dias in diarios.items()
    }
    for chave, serie in series.items():
        if not serie:
            continue
        pid, cor = chave.split("|", 1)
        imp = imp_map.get(pid) or {"id": pid, "nome": pid, "modelo": ""}
        aberto = None
        for idx, (quando, nivel, paginas) in enumerate(serie):
            if aberto:
                anterior = aberto.get("ultimo_nivel")
                troca = ((nivel >= LIMIAR_TROCA and anterior is not None and anterior < LIMIAR_ANTERIOR)
                         or (nivel >= 90 and anterior is not None and anterior <= 20
                             and nivel - anterior >= 50))
                if troca:
                    _fechar_reconstruido(aberto, quando, nivel, paginas, "troca", True, dados)
                    aberto = None
                    continue
                paginas_antes = _paginas(aberto.get("ultimo_paginas"))
                if paginas is not None and paginas_antes is not None and paginas < paginas_antes:
                    _fechar_reconstruido(aberto, quando, nivel, paginas, "reset_contador", False, dados)
                    aberto = None
                    continue
                aberto["ultima_em"] = _iso(quando)
                aberto["ultimo_nivel"] = nivel
                if paginas is not None:
                    aberto["ultimo_paginas"] = paginas
                if nivel < (aberto.get("nivel_minimo") or 101):
                    aberto["nivel_minimo"] = nivel
                    aberto["paginas_nivel_minimo"] = paginas
                if nivel > LIMITE_PCT:
                    aberto["_acima"] = int(aberto.get("_acima") or 0) + 1
                    if aberto["_acima"] >= 3:
                        _fechar_reconstruido(aberto, quando, nivel, paginas, "saiu_da_faixa", False, dados)
                        aberto = None
                else:
                    aberto["_acima"] = 0
            elif nivel <= LIMITE_PCT:
                aberto = _criar_ciclo(serie, idx, imp, cor, {"nome": ""}, quando, nivel, paginas)
                aberto["_acima"] = 0
        if aberto:
            aberto.pop("_acima", None)
            aberto["nivel_ultimo_log"] = aberto.get("ultimo_nivel")
            aberto["ultimo_resumo"] = serie[-1][0].date().isoformat()
            aberto["previsao"] = _estimar(
                aberto,
                _nivel(aberto.get("ultimo_nivel")),
                _paginas(aberto.get("ultimo_paginas")),
                agora,
                dados["concluidos"],
                dados["contadores_diarios"],
                pid,
                imp.get("modelo", ""),
            )
            dados["abertos"][chave] = aberto
    dados["atualizado_em"] = _iso(agora)
    if gravar:
        _gravar_ciclos(dados, dados_dir)
    return dados


def atualizar(estado, agora=None, dados_dir=None, fechar_ausentes=False):
    """Atualiza ciclos/log e adiciona estado[...]["suprimentos"][j]["previsao"].

    Nunca levanta exceção por dados ruins: o chamador (monitor.ciclo) ainda protege com try/except.
    """
    if not isinstance(estado, dict):
        return {"ok": False, "erro": "estado inválido"}
    dados_dir = Path(dados_dir or DADOS)
    agora = _agora(agora)
    with TRAVA:
        dados = _ler_ciclos(dados_dir)
        if not dados.get("inicializado"):
            dados = reconstruir(estado, dados_dir, agora, gravar=False)
        impressoras = [i for i in estado.get("impressoras") or [] if isinstance(i, dict)]
        ids = {str(i.get("id")) for i in impressoras if i.get("id")}
        series_cache = None
        diarios_cache = None

        def carregar():
            nonlocal series_cache, diarios_cache
            if series_cache is None:
                series_cache, diarios_cache = _ler_historico(dados_dir)
            return series_cache, diarios_cache

        faltando = [pid for pid in ids if pid not in dados["contadores_diarios"]]
        if faltando:
            _, diarios_hist = carregar()
            for pid in faltando:
                dados["contadores_diarios"][pid] = dict(diarios_hist.get(pid) or {})

        for imp in impressoras:
            pid = str(imp.get("id") or "")
            if not pid:
                continue
            paginas = _paginas((imp.get("contadores") or {}).get("paginas"))
            if paginas is None:
                continue
            dias = dados["contadores_diarios"].setdefault(pid, {})
            hoje = agora.date().isoformat()
            anterior = _paginas(dias.get(hoje))
            if anterior is None or paginas >= anterior:
                dias[hoje] = paginas
            for dia in sorted(dias)[:-MAX_DIAS_CONTADOR]:
                del dias[dia]

        abertos = dados["abertos"]
        for imp in impressoras:
            pid = str(imp.get("id") or "")
            if not pid or not imp.get("online"):
                continue
            modelo = str(imp.get("modelo") or "")
            paginas = _paginas((imp.get("contadores") or {}).get("paginas"))
            trocas = ((imp.get("brother") or {}).get("trocas") or {})
            ignorar = {str(x).lower() for x in (imp.get("ignorar_suprimentos") or [])}
            for suprimento in imp.get("suprimentos") or []:
                if not isinstance(suprimento, dict):
                    continue
                cor = str(suprimento.get("cor") or "").upper()
                if cor not in CORES:
                    continue
                if str(suprimento.get("nome") or "").lower() in ignorar:
                    continue
                nivel = _nivel(suprimento.get("nivel_pct"))
                if nivel is None:
                    continue
                chave = _chave(pid, cor)
                aberto = abertos.get(chave)

                if aberto:
                    if not aberto.get("log_inicio"):
                        _log("inicio_10", aberto, _nivel(aberto.get("inicio_nivel")),
                             _paginas(aberto.get("inicio_paginas")), None,
                             "início recuperado do histórico", dados_dir)
                        aberto["log_inicio"] = True
                    anterior_nivel = _nivel(aberto.get("ultimo_nivel"))
                    trocas_antes = _num(aberto.get("trocas_inicio"))
                    trocas_agora = _num(trocas.get("toner_" + cor))
                    trocas_subiu = (trocas_antes is not None and trocas_agora is not None
                                    and trocas_agora > trocas_antes)
                    troca = False
                    if anterior_nivel is not None:
                        if nivel >= LIMIAR_TROCA and anterior_nivel < LIMIAR_ANTERIOR:
                            troca = True
                        elif nivel >= 90 and anterior_nivel <= 20 and nivel - anterior_nivel >= 50:
                            troca = True
                        elif trocas_subiu and nivel > anterior_nivel + 20:
                            troca = True
                    if troca:
                        _fechar(aberto, nivel, paginas, agora, "troca", True, dados, dados_dir)
                        del abertos[chave]
                        continue
                    paginas_antes = _paginas(aberto.get("ultimo_paginas"))
                    if (paginas is not None and paginas_antes is not None
                            and paginas < paginas_antes):
                        _fechar(aberto, nivel, paginas, agora, "reset_contador", False, dados, dados_dir)
                        del abertos[chave]
                        continue
                    aberto["ultima_em"] = _iso(agora)
                    aberto["ultimo_nivel"] = nivel
                    if paginas is not None:
                        aberto["ultimo_paginas"] = paginas
                    if nivel < (_nivel(aberto.get("nivel_minimo")) or 101):
                        aberto["nivel_minimo"] = nivel
                        aberto["paginas_nivel_minimo"] = paginas
                    previsao = _estimar(aberto, nivel, paginas, agora, dados["concluidos"],
                                        dados["contadores_diarios"], pid, modelo)
                    aberto["previsao"] = previsao
                    nivel_log = _nivel(aberto.get("nivel_ultimo_log"))
                    if nivel_log is None or nivel != nivel_log:
                        evento = "nivel" if (nivel_log is None or nivel < nivel_log) else "oscilacao"
                        _log(evento, aberto, nivel, paginas, previsao, "", dados_dir)
                        aberto["nivel_ultimo_log"] = nivel
                    hoje = agora.date().isoformat()
                    if aberto.get("ultimo_resumo") != hoje:
                        _log("resumo_diario", aberto, nivel, paginas, previsao, "", dados_dir)
                        aberto["ultimo_resumo"] = hoje
                    suprimento["previsao"] = previsao
                else:
                    if nivel <= LIMITE_PCT:
                        serie, _ = carregar()
                        lista = serie.get(chave, [])
                        if lista and lista[-1][0] == agora:
                            lista = lista[:-1] + [(agora, nivel, paginas)]
                        elif not lista or lista[-1][0] < agora:
                            lista = lista + [(agora, nivel, paginas)]
                        else:
                            lista = sorted(lista + [(agora, nivel, paginas)], key=lambda item: item[0])
                        serie[chave] = lista
                        idx = len(lista) - 1
                        for posicao, item in enumerate(lista):
                            if item[0] == agora:
                                idx = posicao
                                break
                        ciclo = _criar_ciclo(lista, idx, imp, cor, suprimento, agora, nivel, paginas,
                                             capacidade=suprimento.get("capacidade"))
                        abertos[chave] = ciclo
                        previsao = _estimar(ciclo, nivel, paginas, agora, dados["concluidos"],
                                            dados["contadores_diarios"], pid, modelo)
                        ciclo["previsao"] = previsao
                        _log("inicio_10", ciclo, nivel, paginas, previsao,
                             f"início {ciclo.get('origem_inicio')}; nível {nivel}%", dados_dir)
                        ciclo["log_inicio"] = True
                        suprimento["previsao"] = previsao
                    else:
                        suprimento.pop("previsao", None)

        if fechar_ausentes and ids:
            for chave in list(abertos):
                pid = chave.split("|", 1)[0]
                if pid not in ids:
                    aberto = abertos[chave]
                    _fechar(aberto, _nivel(aberto.get("ultimo_nivel")),
                            _paginas(aberto.get("ultimo_paginas")), agora, "remocao", False,
                            dados, dados_dir)
                    del abertos[chave]

        dados["atualizado_em"] = _iso(agora)
        dados["inicializado"] = True
        _gravar_ciclos(dados, dados_dir)
        return {"ok": True, "abertos": len(abertos), "concluidos": len(dados["concluidos"]),
                "log": str(dados_dir / ARQUIVO_LOG)}


def _mostrar(dados):
    for chave, ciclo in sorted((dados.get("abertos") or {}).items()):
        previsao = ciclo.get("previsao") or {}
        print(f"{chave}: {ciclo.get('inicio_em')} {ciclo.get('inicio_nivel')}% -> "
              f"{ciclo.get('ultimo_nivel')}% | {previsao.get('paginas_estimadas')} pág / "
              f"{previsao.get('dias_estimados')} d | {previsao.get('fonte')} | "
              f"{previsao.get('confianca')}")


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description="Previsão de vida útil de toner")
    ap.add_argument("--dados", default=str(DADOS), help="pasta de dados")
    ap.add_argument("--reconstruir", action="store_true", help="reconstrói ciclos a partir de historico*.csv")
    ap.add_argument("--mostrar", action="store_true", help="mostra os ciclos abertos")
    args = ap.parse_args()
    pasta = Path(args.dados)
    if args.reconstruir:
        estado = None
        try:
            estado = json.loads((pasta / "estado.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            pass
        dados = reconstruir(estado, pasta)
        print(f"Reconstruído: {len(dados['abertos'])} ciclo(s) aberto(s), "
              f"{len(dados['concluidos'])} concluído(s).")
    if args.mostrar:
        _mostrar(_ler_ciclos(pasta))

