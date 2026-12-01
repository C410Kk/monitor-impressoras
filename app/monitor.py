r"""Monitor de impressoras (protótipo do TI): coleta SNMP periódica de todas as impressoras da lista + página web local.

EXECUÇÃO:    python monitor.py [--porta 8110] [--intervalo 60] [--uma-vez] [--abrir]   (ou clique duas vezes em iniciar.bat)
DEPENDÊNCIAS: só biblioteca padrão (Python 3.10+) e os arquivos `snmp_coletor_referencia.py` e `descobrir_snmp.py` desta pasta. Somente leitura nas impressoras (SNMP v2c, UDP 161).
OUTPUT:      dados/estado.json (último estado: contrato com o index.html), dados/historico.csv (uma linha por coleta, impressora e suprimento),
             dados/estoque_toners.json (estoque do TI, baseline de toner e trocas pendentes; ver estoque_toners.py).
USO:         abre http://localhost:8110 ; a página relê estado.json a cada 15 s. A lista fica em impressoras.json (id, nome, local, ip, tipo).
             A própria tela varre faixas de IP e cadastra impressoras (por faixa ou por IP conhecido), edita e remove: não precisa editar o arquivo.
LIMITES:     impressora com SNMP desligado ou fora da rede aparece como "Offline"; a Brother não informa toner em % pela MIB padrão (ver LEIAME_TI.md).
             A API de cadastro só atende 127.0.0.1, exige JSON e só varre faixas de rede interna (privadas), no máximo 4096 endereços por vez.
"""
import argparse
import csv
import ipaddress
import json
import os
import re
import tempfile
import threading
import time
import webbrowser
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import descobrir_snmp as D
import estoque_toners as ES
import previsao_toners as PV
import snmp_coletor_referencia as R

AQUI = Path(__file__).parent
DADOS = AQUI / "dados"
LIMITES = {"toner_pct": {"atencao": 15, "critico": 10},   # toner: até 15% atenção, até 10% crítico
           "peca_pct": {"atencao": 20, "critico": 10}}   # peças de desgaste: mantidos 20% atenção e 10% crítico
MAX_ENDERECOS = 4096
ARQUIVOS_PUBLICOS = {"/", "/index.html", "/dados/estado.json", "/dados/historico.csv",
                     "/dados/toner_historico.csv"}  # tudo o que o navegador pode ler da pasta
MAX_TAGS = 8  # marcações livres por impressora
MAX_TAG_LEN = 24
TIPOS_IMPRESSAO = {"cor", "pb"}
TRAVA_LISTA = threading.RLock()  # protege impressoras.json (cadastro pela tela x coleta)
TRAVA_ESTADO = threading.Lock()  # serializa as gravações de dados/estado.json (coleta x edição pela tela)
TRAVA_CICLO = threading.Lock()
VARREDURA = {"rodando": False}  # estado da varredura em andamento (a tela consulta a cada segundo)


def expandir_faixa(txt: str) -> list:
    """Aceita: 10.0.0.0/24 | 10.0.0.10-50 | 10.0.0.10-10.0.0.50 | 10.0.0 | 10.0.0.20. Só redes privadas."""
    txt = txt.strip()
    if "*" in txt:
        partes = txt.rstrip(".").split(".")
        if partes and partes[-1] == "*":
            partes.pop()
        if not partes or len(partes) > 3 or any(not x.isdigit() or int(x) > 255 for x in partes):
            raise ValueError("curinga de IP inválido")
        txt = ".".join(partes + ["0"] * (4 - len(partes))) + f"/{len(partes) * 8}"
    if re.fullmatch(r"\d{1,3}(\.\d{1,3}){2}\.?", txt):  # 10.0.0 -> /24
        txt = txt.rstrip(".") + ".0/24"
    if "-" in txt:
        a, b = (x.strip() for x in txt.split("-", 1))
        ini = ipaddress.ip_address(a)
        fim = ipaddress.ip_address(b) if "." in b else ipaddress.ip_address(a.rsplit(".", 1)[0] + "." + b)
        if int(fim) < int(ini):
            raise ValueError("faixa invertida")
        if int(fim) - int(ini) + 1 > MAX_ENDERECOS:
            raise ValueError(f"faixa com mais de {MAX_ENDERECOS} endereços; divida em faixas menores")
        ips = [ipaddress.ip_address(n) for n in range(int(ini), int(fim) + 1)]
    elif "/" in txt:
        rede = ipaddress.ip_network(txt, strict=False)
        if rede.num_addresses > MAX_ENDERECOS + 2:
            raise ValueError(f"faixa com mais de {MAX_ENDERECOS} endereços; divida em faixas menores")
        ips = list(rede.hosts())
    else:
        ips = [ipaddress.ip_address(txt)]
    for ip in ips:
        if ip.version != 4 or not ip.is_private or ip.is_loopback:
            raise ValueError(f"{ip} não é endereço de rede interna: só varremos faixas privadas")
    return [str(i) for i in ips]


def ler_lista() -> list:
    try:
        return json.loads((AQUI / "impressoras.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []


def gravar_lista(lista: list):
    with TRAVA_LISTA:
        arq = AQUI / "impressoras.json"
        tmp = None
        bak_tmp = None
        try:
            if arq.exists():
                with tempfile.NamedTemporaryFile("wb", dir=AQUI, prefix="impressoras.json.bak.", delete=False) as f:
                    f.write(arq.read_bytes())
                    bak_tmp = Path(f.name)
                bak_tmp.replace(AQUI / "impressoras.json.bak")
            with tempfile.NamedTemporaryFile("w", encoding="utf-8", newline="", dir=AQUI,
                                             prefix="impressoras.json.", suffix=".tmp", delete=False) as f:
                f.write(json.dumps(lista, ensure_ascii=False, indent=2) + "\n")
                f.flush()
                os.fsync(f.fileno())
                tmp = Path(f.name)
            tmp.replace(arq)
        finally:
            for p in (tmp, bak_tmp):
                if p and p.exists():
                    p.unlink()


def novo_id(ip: str, existentes: set) -> str:
    cand = "ip" + ip.split(".")[-1].zfill(3)
    return cand if cand not in existentes else "ip" + ip.replace(".", "_")


def normalizar_tipo_impressao(valor):
    """'cor' | 'pb' | None (automático). A tela envia vazio para voltar à detecção automática."""
    if valor in (None, "", "auto"):
        return None
    if not isinstance(valor, str):
        raise ValueError("tipo_impressao deve ser 'cor', 'pb' ou vazio")
    v = valor.strip().lower()
    if v not in TIPOS_IMPRESSAO:
        raise ValueError("tipo_impressao deve ser 'cor', 'pb' ou vazio")
    return v


def normalizar_tags(valor) -> list:
    """Marcações curtas, sem duplicatas (sem diferenciar maiúsculas), no máximo MAX_TAGS."""
    if valor is None:
        return []
    if not isinstance(valor, list):
        raise ValueError("tags deve ser uma lista")
    saida, vistos = [], set()
    for bruto in valor:
        if not isinstance(bruto, str):
            raise ValueError("cada tag deve ser texto")
        t = " ".join(bruto.split())[:MAX_TAG_LEN].strip()
        if not t:
            continue
        chave = t.casefold()
        if chave in vistos:
            continue
        vistos.add(chave)
        saida.append(t)
        if len(saida) > MAX_TAGS:
            raise ValueError(f"no máximo {MAX_TAGS} marcações por impressora")
    return saida


def _aplicar_meta(saida: dict) -> dict:
    """Aplica ao estado os metadados editáveis (nome, local, tipo e tags) lidos agora de impressoras.json.
    Assim, uma edição na tela não é desfeita por uma coleta que já estava em andamento, e impressoras
    removidas durante a coleta não voltam para o estado."""
    meta = {i["id"]: i for i in ler_lista()}
    itens = []
    for it in saida.get("impressoras", []):
        m = meta.get(it.get("id"))
        if not m:
            continue
        it["nome"] = m.get("nome", it.get("nome"))
        it["local"] = m.get("local", "")
        it["tags"] = m.get("tags", [])
        if m.get("tipo_impressao"):
            it["tipo_impressao"] = m["tipo_impressao"]
        else:
            it.pop("tipo_impressao", None)
        itens.append(it)
    saida["impressoras"] = itens
    return saida


def _gravar_estado_travado(saida: dict) -> dict:
    """Gravação atômica; o chamador já segura TRAVA_ESTADO."""
    saida = _aplicar_meta(saida)
    DADOS.mkdir(exist_ok=True)
    estado = DADOS / "estado.json"
    with tempfile.NamedTemporaryFile("w", encoding="utf-8", newline="", dir=DADOS,
                                     prefix="estado.json.", suffix=".tmp", delete=False) as f:
        f.write(json.dumps(saida, ensure_ascii=False, indent=2))
        f.flush()
        os.fsync(f.fileno())
        estado_tmp = Path(f.name)
    try:
        estado_tmp.replace(estado)
    finally:
        if estado_tmp.exists():
            estado_tmp.unlink()
    return saida


def _gravar_estado(saida: dict) -> dict:
    """Grava dados/estado.json de forma atômica, sempre com os metadados mais recentes do cadastro."""
    with TRAVA_ESTADO:
        return _gravar_estado_travado(saida)


def atualizar_estado_meta():
    """Atualiza só os metadados no estado já coletado (edição/remoção pela tela não espera o próximo SNMP)."""
    estado = DADOS / "estado.json"
    with TRAVA_ESTADO:
        try:
            atual = json.loads(estado.read_text(encoding="utf-8"))
            if isinstance(atual, dict):
                _gravar_estado_travado(atual)
        except (OSError, ValueError):
            pass


def cadastrar(itens: list) -> dict:
    """itens: [{ip, nome, local}]. Pula IP já cadastrado. Devolve quantas entraram."""
    if not isinstance(itens, list):
        raise ValueError("itens deve ser uma lista")
    with TRAVA_LISTA:
        lista = ler_lista()
        ips = {i["ip"] for i in lista}
        ids = {i["id"] for i in lista}
        novos, pulados = 0, []
        for it in itens:
            if not isinstance(it, dict):
                raise ValueError("cada item deve ser um objeto")
            ip_obj = ipaddress.ip_address(str(it["ip"]).strip())
            if ip_obj.version != 4 or not ip_obj.is_private or ip_obj.is_loopback:
                raise ValueError(f"{ip_obj} não é endereço de rede interna")
            ip = str(ip_obj)
            if ip in ips:
                pulados.append(ip)
                continue
            i = novo_id(ip, ids)
            ids.add(i)
            ips.add(ip)
            nome = str(it.get("nome") or "").strip()[:80] or ip
            local = str(it.get("local") or "").strip()[:80] or "a definir"
            registro = {"id": i, "nome": nome, "local": local, "ip": ip, "tipo": "snmp"}
            tipo_impressao = normalizar_tipo_impressao(it.get("tipo_impressao"))
            if tipo_impressao:
                registro["tipo_impressao"] = tipo_impressao
            tags = normalizar_tags(it.get("tags"))
            if tags:
                registro["tags"] = tags
            lista.append(registro)
            novos += 1
        if novos:
            gravar_lista(lista)
    if novos:
        threading.Thread(target=_ciclo_seguro, daemon=True).start()
    return {"cadastradas": novos, "ja_cadastradas": pulados}


def varrer(faixa: str, comunidade: str):
    try:
        ips = expandir_faixa(faixa)
        cadastrados = {i["ip"] for i in ler_lista()}
        with ThreadPoolExecutor(max_workers=32) as ex:
            futs = [ex.submit(D.sondar, ip, comunidade) for ip in ips]
            for f in as_completed(futs):
                VARREDURA["feitos"] += 1
                r = f.result()
                if not r:
                    continue
                if r["impressora"] == "sim":
                    r["cadastrada"] = r["ip"] in cadastrados
                    VARREDURA["achados"].append(r)
                else:
                    VARREDURA["outros"] += 1
        VARREDURA["achados"].sort(key=lambda r: tuple(int(x) for x in r["ip"].split(".")))
    except Exception as ex:
        VARREDURA["erro"] = str(ex)
    finally:
        VARREDURA["rodando"] = False


class Handler(SimpleHTTPRequestHandler):
    """Arquivos da pasta + API local. POST exige JSON e Host local: uma página de outro site não consegue acioná-la."""

    def _json(self, codigo, obj):
        corpo = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(codigo)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(corpo)))
        self.end_headers()
        self.wfile.write(corpo)

    def _liberado(self) -> bool:
        """Só serve a página e os dados do painel, e só para Host local (barra DNS rebinding). Nada mais da pasta (*.py, listas, configurações) sai por HTTP."""
        host = (self.headers.get("Host") or "").split(":")[0]
        if host not in ("localhost", "127.0.0.1") or self.path.split("?")[0] not in ARQUIVOS_PUBLICOS:
            self._json(404, {"erro": "não encontrado"})
            return False
        return True

    def do_HEAD(self):
        if self._liberado():
            super().do_HEAD()

    def do_GET(self):
        host = (self.headers.get("Host") or "").split(":")[0]
        if self.path.startswith("/api/varredura"):
            return self._json(200, VARREDURA) if host in ("localhost", "127.0.0.1") else self._json(403, {"erro": "requisição recusada"})
        rota = self.path.split("?")[0]
        if rota == "/api/estoque/relatorio":
            if host not in ("localhost", "127.0.0.1"):
                return self._json(403, {"erro": "requisição recusada"})
            consulta = parse_qs(urlparse(self.path).query)
            um = lambda nome: (consulta.get(nome) or [""])[0]
            try:
                return self._json(200, ES.relatorio(inicio=um("inicio"), fim=um("fim"), ciclo=um("ciclo")))
            except ES.EstoqueErro as ex:
                return self._json(400, {"erro": str(ex)})
            except Exception as ex:
                return self._json(500, {"erro": f"falha ao gerar o relatório: {ex}"})
        if self.path.startswith("/api/estoque"):
            if host not in ("localhost", "127.0.0.1"):
                return self._json(403, {"erro": "requisição recusada"})
            try:
                return self._json(200, ES.ler_api())
            except Exception as ex:
                return self._json(500, {"erro": f"falha ao ler o estoque: {ex}"})
        if self._liberado():
            super().do_GET()

    def do_POST(self):
        host = (self.headers.get("Host") or "").split(":")[0]
        if host not in ("localhost", "127.0.0.1") or "application/json" not in (self.headers.get("Content-Type") or ""):
            return self._json(403, {"erro": "requisição recusada"})
        try:
            bruto = self.headers.get("Content-Length")
            n = int(bruto) if bruto is not None else -1
            if n < 0:
                return self._json(400, {"erro": "Content-Length inválido"})
            if n > 200_000:
                return self._json(413, {"erro": "corpo grande demais"})
            d = json.loads(self.rfile.read(n) or b"{}")
            if not isinstance(d, dict):
                raise TypeError("o JSON deve ser um objeto")
            return self._api(d)
        except (ValueError, KeyError, TypeError, json.JSONDecodeError) as ex:
            return self._json(400, {"erro": f"dados inválidos: {ex}"})

    def _api(self, d):
        rota = self.path.split("?")[0]
        com = str(d.get("comunidade") or "public").strip()[:64]
        if rota == "/api/varrer":
            if VARREDURA.get("rodando"):
                return self._json(409, {"erro": "já existe uma varredura em andamento"})
            faixa = str(d.get("faixa", "")).strip()
            try:
                total = len(expandir_faixa(faixa))
            except ValueError as ex:
                return self._json(400, {"erro": str(ex)})
            VARREDURA.clear()
            VARREDURA.update(rodando=True, faixa=faixa, total=total, feitos=0, achados=[], outros=0)
            threading.Thread(target=varrer, args=(faixa, com), daemon=True).start()
            return self._json(200, {"ok": True, "total": total})
        if rota == "/api/cadastrar":  # itens marcados na varredura
            return self._json(200, cadastrar(d["itens"]))
        if rota == "/api/cadastrar_ip":  # endereço já conhecido
            ip_obj = ipaddress.ip_address(str(d["ip"]).strip())
            if ip_obj.version != 4 or not ip_obj.is_private or ip_obj.is_loopback:
                return self._json(400, {"erro": "só endereços de rede interna"})
            ip = str(ip_obj)
            if any(i["ip"] == ip for i in ler_lista()):
                return self._json(409, {"erro": f"{ip} já está cadastrado"})
            r = D.sondar(ip, com)
            if not d.get("forcar"):
                if not r:
                    return self._json(422, {"erro": f"Sem resposta SNMP de {ip} (desligada, IP errado, SNMP desligado ou outra comunidade).", "pode_forcar": True})
                if r["impressora"] != "sim":
                    return self._json(422, {"erro": f"{ip} respondeu como \"{r['equipamento']}\", que não é impressora.", "pode_forcar": True})
            nome = (d.get("nome") or "").strip() or (r["equipamento"] if r else ip)
            novo = {"ip": ip, "nome": nome, "local": d.get("local"),
                    "tipo_impressao": d.get("tipo_impressao"), "tags": d.get("tags")}
            return self._json(200, {**cadastrar([novo]), "equipamento": r["equipamento"] if r else None})
        if rota in ("/api/editar", "/api/remover"):
            with TRAVA_LISTA:
                lista = ler_lista()
                alvo = next((i for i in lista if i["id"] == d["id"]), None)
                if not alvo:
                    return self._json(404, {"erro": "impressora não encontrada"})
                if rota == "/api/remover":
                    lista.remove(alvo)
                    resposta = {"ok": True}
                else:
                    alvo["nome"] = str(d.get("nome") or alvo["nome"]).strip()[:80]
                    alvo["local"] = str(d.get("local") or "a definir").strip()[:80]
                    if "tipo_impressao" in d:
                        tipo = normalizar_tipo_impressao(d.get("tipo_impressao"))
                        if tipo:
                            alvo["tipo_impressao"] = tipo
                        else:
                            alvo.pop("tipo_impressao", None)
                    if "tags" in d:
                        tags = normalizar_tags(d.get("tags"))
                        if tags:
                            alvo["tags"] = tags
                        else:
                            alvo.pop("tags", None)
                    resposta = {"ok": True, "nome": alvo["nome"], "local": alvo["local"],
                                "tags": alvo.get("tags", []), "tipo_impressao": alvo.get("tipo_impressao")}
                gravar_lista(lista)
            if rota == "/api/remover":
                try:
                    ES.esquecer_impressora(alvo["id"])
                except Exception as ex:
                    print("erro ao limpar o estoque da impressora removida:", ex)
            atualizar_estado_meta()  # a tela vê a edição/remoção na hora, sem esperar a coleta SNMP
            return self._json(200, resposta)
        if rota.startswith("/api/estoque/"):
            acoes = {
                "/api/estoque/item": lambda: ES.salvar_item(d),
                "/api/estoque/remover": lambda: ES.remover_item(str(d.get("id") or "")),
                "/api/estoque/movimentar": lambda: ES.movimentar(d),
                "/api/estoque/confirmar": lambda: ES.confirmar(d),
                "/api/estoque/ignorar": lambda: ES.ignorar(d),
                "/api/estoque/gerar": ES.gerar_iniciais,
                "/api/estoque/grupo": lambda: ES.salvar_titulo_grupo(d),
            }
            acao = acoes.get(rota)
            if not acao:
                return self._json(404, {"erro": "rota desconhecida"})
            try:
                return self._json(200, acao())
            except ES.SemEstoque as ex:
                return self._json(409, {"erro": str(ex), "sem_estoque": True})
            except ES.NaoEncontrado as ex:
                return self._json(404, {"erro": str(ex)})
        return self._json(404, {"erro": "rota desconhecida"})

    def log_message(self, *a):
        pass


def ciclo():
    lista = ler_lista()
    agora = datetime.now().isoformat(timespec="seconds")
    for imp in lista:  # comunidade SNMP diferente de `public`: guardada numa variável de ambiente, nunca no arquivo (ex.: "comunidade_env": "SNMP_COMUNIDADE_ANDAR2")
        if imp.get("comunidade_env") and os.environ.get(imp["comunidade_env"]):
            imp["comunidade"] = os.environ[imp["comunidade_env"]]
    itens = R.coletar(lista)  # em paralelo: uma impressora offline não atrasa as outras
    for it in itens:
        it["coletado_em"] = agora
        it["situacao"] = R.situacao(it, LIMITES)  # 0 ok, 1 atenção, 2 crítico, por categoria
        it["avisos"] = [{"nivel": n, "texto": t} for n, t, _ in R.alertas_de([it], LIMITES)]
    saida = {"atualizado_em": agora, "impressoras": itens}
    try:  # previsão de toner a partir de 10%: nunca derruba a coleta
        PV.atualizar(saida, agora=agora, dados_dir=DADOS, fechar_ausentes=True)
    except Exception as ex:
        print("erro na previsão de toners:", ex)
    saida = _gravar_estado(saida)  # aplica nome/local/tipo/tags atuais do cadastro antes de gravar
    itens = saida["impressoras"]
    try:  # detecta trocas de toner (nível anterior <95% -> novo >=99%) sem nunca derrubar a coleta
        ES.detectar(saida, [i["id"] for i in ler_lista()])
    except Exception as ex:
        print("erro na detecção de trocas de toner:", ex)
    historico = DADOS / "historico.csv"
    if historico.exists() and historico.stat().st_size > 5 * 1024 * 1024:
        historico.replace(DADOS / f"historico_{datetime.now():%Y-%m-%d_%H%M%S}.csv")  # nome único: uma segunda rotação no mesmo mês não pode sobrescrever a anterior
    novo = not historico.exists()
    with open(historico, "a", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        if novo:
            w.writerow(["coletado_em", "impressora", "online", "suprimento", "nivel_pct", "paginas"])
        for i in itens:
            if not i["online"]:
                w.writerow([agora, i["id"], 0, "", "", ""])
            for s in i.get("suprimentos", []):
                w.writerow([agora, i["id"], 1, s["cor"], s["nivel_pct"], (i.get("contadores") or {}).get("paginas", "")])
    return saida


def _ciclo_seguro():
    """Uma coleta por vez (cadastro pela tela dispara coleta imediata sem colidir com a periódica)."""
    if TRAVA_CICLO.acquire(blocking=False):
        try:
            ciclo()
        except Exception as ex:
            print("erro no ciclo:", ex)
        finally:
            TRAVA_CICLO.release()


def laco(intervalo):
    while True:
        time.sleep(intervalo)
        _ciclo_seguro()


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--porta", type=int, default=8110)
    ap.add_argument("--intervalo", type=int, default=60)
    ap.add_argument("--uma-vez", action="store_true")
    ap.add_argument("--abrir", action="store_true", help="abre o painel no navegador ao iniciar")
    a = ap.parse_args()
    try:  # cria o ledger e migra as entradas já existentes sem tocar no estoque
        ES.sincronizar_ledger()
    except Exception as ex:
        print("erro ao preparar o histórico de entradas:", ex)
    if a.uma_vez:
        print(json.dumps(ciclo(), ensure_ascii=False, indent=2))
        raise SystemExit(0)
    h = partial(Handler, directory=str(AQUI))
    try:
        servidor = ThreadingHTTPServer(("127.0.0.1", a.porta), h)
    except OSError:
        print(f"A porta {a.porta} já está em uso: provavelmente o monitor já está rodando (abra http://localhost:{a.porta}) ou use --porta com outro número. Para parar o outro: parar.bat.")
        raise SystemExit(1)
    ciclo()
    threading.Thread(target=laco, args=(a.intervalo,), daemon=True).start()
    print(f"Monitor em http://localhost:{a.porta}  (coleta a cada {a.intervalo}s; Ctrl+C para parar)")
    if a.abrir:
        threading.Timer(1.0, webbrowser.open, args=(f"http://localhost:{a.porta}",)).start()
    servidor.serve_forever()
