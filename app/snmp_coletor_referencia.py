"""Coletor de referência (somente leitura) para impressoras HP via LEDM e Printer-MIB.

EXECUÇÃO: importado por monitor.py; teste manual: python -c "import snmp_coletor_referencia as R; print(R.coletar(R.carregar_config()))"
DEPENDÊNCIAS: só biblioteca padrão; lista de impressoras em impressoras.json nesta pasta.
OUTPUT: lista de dicts por impressora (modelo, status, toner por cor, alertas, contadores) e, em `alertas_de()`, tuplas (nivel, texto, chave).
USO: somente leitura: HTTP GET em http://<ip>/DevMgmt/*.xml. Nenhuma escrita na impressora.
PROPÓSITO: toner por cor, atolamento, tampa aberta e offline entram no painel e nos avisos como qualquer outro bloco.
Marcas: alertas HP conhecidos (ex.: `cartridgeVeryLow`) e padrões inferidos (jam, empty, door...) são classificados;
qualquer alerta desconhecido vira ATENÇÃO com o código visível, nunca silêncio.
"""
import json
import re
import urllib.request
import xml.etree.ElementTree as ET
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import brother_mib  # MIB privada da Brother (toner em %, peças, atolamentos, trocas); só para modelos "Brother"

AQUI = Path(__file__).resolve().parent
CONFIG = AQUI / "impressoras.json"
TIMEOUT_S = 2  # por tentativa (SNMP tenta 3 vezes); a coleta roda em segundo plano


def carregar_config() -> list:
    try:
        return json.loads(CONFIG.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []


def _baixar(ip: str, nome: str):
    with urllib.request.urlopen(f"http://{ip}/DevMgmt/{nome}", timeout=TIMEOUT_S) as r:
        return ET.fromstring(r.read())


def _txt(no, tag):
    for e in no.iter():
        if e.tag.split("}")[-1] == tag:
            return (e.text or "").strip()
    return None


def _int(v, padrao=-1):
    try:
        return int(v)
    except (TypeError, ValueError):
        return padrao


def coletar_hp(imp: dict) -> dict:
    ip = imp["ip"]
    cfg, st, cons = (_baixar(ip, n) for n in ("ProductConfigDyn.xml", "ProductStatusDyn.xml", "ConsumableConfigDyn.xml"))
    d = {"modelo": _txt(cfg, "MakeAndModel"), "status": _txt(st, "StatusCategory"),
         "mensagens": [e.text for e in st.iter() if e.tag.endswith("LocString") and e.text],
         "alertas": [a for a in (_txt(x, "ProductStatusAlertID") for x in st.iter() if x.tag.endswith("}Alert")) if a],
         "suprimentos": []}
    for c in cons.iter():
        if c.tag.endswith("}ConsumableInfo"):
            d["suprimentos"].append({"cor": _txt(c, "ConsumableLabelCode"), "nome": _txt(c, "ConsumableFamilyName"),
                                     "nivel_pct": _int(_txt(c, "ConsumablePercentageLevelRemaining"))})
    try:
        u = _baixar(ip, "ProductUsageDyn.xml")
        d["contadores"] = {k: _int(_txt(u, k), None) for k in ("MonochromeImpressions", "ColorImpressions", "JamEvents", "MispickEvents")}
    except Exception:
        d["contadores"] = {}
    return d


# ───────────────────────── SNMP (Printer-MIB, RFC 3805) ─────────────────────────
# Cliente SNMP v2c mínimo (só GETNEXT, só leitura, biblioteca padrão). Serve a qualquer marca que publique a Printer-MIB
# (testado com impressoras HP e Brother, comunidade "public"). Níveis: -1 outro, -2 desconhecido, -3 "há pelo menos uma unidade"
# (sem número): só 0..100 viram porcentagem.
import socket


def _len(n):
    return bytes([n]) if n < 128 else bytes([0x81, n]) if n < 256 else bytes([0x82, n >> 8, n & 255])


def _tlv(t, v):
    return bytes([t]) + _len(len(v)) + v


def _int(n):
    return _tlv(2, n.to_bytes((n.bit_length() + 8) // 8, "big", signed=True))


def _oid(o):
    p = [int(x) for x in o.split(".")]
    b = bytes([p[0] * 40 + p[1]])
    for x in p[2:]:
        s = [x & 127]
        x >>= 7
        while x:
            s.append((x & 127) | 128)
            x >>= 7
        b += bytes(reversed(s))
    return _tlv(6, b)


def _ler(b, i=0):
    t = b[i]
    n = b[i + 1]
    i += 2
    if n & 128:
        k = n & 127
        n = int.from_bytes(b[i:i + k], "big")
        i += k
    return t, b[i:i + n], i + n


def _oid_txt(v):
    o = [v[0] // 40, v[0] % 40]
    x = 0
    for c in v[1:]:
        x = (x << 7) | (c & 127)
        if not c & 128:
            o.append(x)
            x = 0
    return ".".join(map(str, o))


def _valor(t, v):
    if t == 2:
        return int.from_bytes(v, "big", signed=True)
    if t in (0x41, 0x42, 0x43, 0x46):
        return int.from_bytes(v, "big")
    if t == 4:
        return v if not all(32 <= c < 127 for c in v) else v.decode("latin-1")
    return None


def _getnext(sock, ip: str, oid: str, comunidade: bytes, tentativas: int = 3):
    """GETNEXT com número de requisição, repetição em caso de pacote UDP perdido e descarte de respostas atrasadas de outra requisição."""
    global _RID
    ultimo = None
    for _ in range(tentativas):
        _RID = (_RID % 2000000000) + 1
        rid = _RID
        pdu = _tlv(0xA1, _int(rid) + _int(0) + _int(0) + _tlv(0x30, _tlv(0x30, _oid(oid) + _tlv(5, b""))))
        sock.sendto(_tlv(0x30, _int(1) + _tlv(4, comunidade) + pdu), (ip, 161))
        try:
            while True:
                dados, _ = sock.recvfrom(65535)
                _, m, _ = _ler(dados)
                _, _, i = _ler(m, 0)
                _, _, i = _ler(m, i)
                _, pdu_r, _ = _ler(m, i)
                _, rid_b, j = _ler(pdu_r, 0)
                if int.from_bytes(rid_b, "big", signed=True) != rid:
                    continue  # resposta atrasada de uma tentativa anterior
                _, _, j = _ler(pdu_r, j)
                _, _, j = _ler(pdu_r, j)
                _, vb, _ = _ler(pdu_r, j)
                _, vb1, _ = _ler(vb, 0)
                t0, o, i = _ler(vb1, 0)
                tv, v, _ = _ler(vb1, i)
                return _oid_txt(o), tv, _valor(tv, v)
        except socket.timeout as e:
            ultimo = e
    raise ultimo or socket.timeout()


_RID = 0


def snmp_tabela(sock, ip: str, base: str, comunidade: bytes = b"public", maximo: int = 40) -> list:
    """Valores da coluna `base` (walk por GETNEXT), na ordem da tabela."""
    saida, atual = [], base
    for _ in range(maximo):
        oid, tipo, v = _getnext(sock, ip, atual, comunidade)
        if not oid.startswith(base + ".") or tipo in (0x80, 0x81, 0x82):
            break
        saida.append(v)
        atual = oid
    return saida


ESTADOS_ERRO = [(0x80, "lowPaper"), (0x40, "noPaper"), (0x20, "lowToner"), (0x10, "noToner"), (0x08, "doorOpen"), (0x04, "jam"), (0x02, "offline"), (0x01, "serviceRequested")]
_COR = [("black", "K"), ("preto", "K"), ("cyan", "C"), ("ciano", "C"), ("magenta", "M"), ("yellow", "Y"), ("amarelo", "Y")]
_NAO_COR = ("drum", "tambor", "belt", "correia", "waste", "residuo", "resíduo", "unit", "ribbon", "fita", "fuser", "transfer")  # peças e consumíveis que não são toner/tinta


def decodificar_erros(valor) -> list:
    """hrPrinterDetectedErrorState (1º byte): lowPaper 0x80, noPaper 0x40, lowToner 0x20, noToner 0x10, doorOpen 0x08, jammed 0x04, offline 0x02, serviceRequested 0x01."""
    if isinstance(valor, str):
        valor = valor.encode("latin-1")
    if not valor:
        return []
    b0 = valor[0]
    return [nome for bit, nome in ESTADOS_ERRO if b0 & bit]


def montar_suprimentos(descricoes: list, maximos: list, niveis: list, unidades: list = ()) -> list:
    """Suprimentos: toner por cor (K/C/M/Y) e as peças (tambor, correia, caixa de resíduo). Nível -1/-2/-3 = sem número (nivel_pct = -1).
    Quando a unidade do suprimento é impressões/folhas (7/8, RFC 3805), também devolve `restante` e `capacidade` em páginas (ex.: tambor Brother 48.399 de 50.000)."""
    saida = []
    for k, desc in enumerate(descricoes):
        nivel = niveis[k] if k < len(niveis) else -2
        maximo = maximos[k] if k < len(maximos) else -2
        pct = -1
        if isinstance(nivel, int) and nivel >= 0:
            pct = nivel if maximo == 100 else round(100 * nivel / maximo) if isinstance(maximo, int) and maximo > 0 else -1
        d = str(desc).lower()
        cor = None if any(w in d for w in _NAO_COR) else next((c for nome, c in _COR if nome in d), None)
        item = {"cor": cor or str(desc)[:18], "nome": str(desc), "nivel_pct": min(pct, 100)}
        un = unidades[k] if k < len(unidades) else None
        if un in (7, 8) and isinstance(maximo, int) and maximo > 1 and isinstance(nivel, int) and nivel >= 0:
            item["restante"], item["capacidade"] = nivel, maximo
        saida.append(item)
    return saida


def _mac(b) -> str:
    return ":".join(f"{x:02x}" for x in b) if isinstance(b, (bytes, bytearray)) and len(b) == 6 else ""


def _papel_mm(a, b, un):
    """Dimensões da bandeja (unidade 4 = micrômetros, 3 = décimos de milésimo de polegada) -> (rótulo, mm). 0/-1/-2 = não informado."""
    if not all(isinstance(x, int) and x > 0 for x in (a, b)) or un not in (3, 4):
        return None
    mm = sorted((x / 1000 if un == 4 else x * 0.00254) for x in (a, b))
    padroes = {"A4": (210, 297), "A5": (148, 210), "A3": (297, 420), "Carta": (216, 279), "Ofício": (216, 356), "Ofício 2": (216, 330), "Executivo": (184, 267)}
    nome = next((n for n, (x, y) in padroes.items() if abs(mm[0] - x) <= 4 and abs(mm[1] - y) <= 4), None)
    return {"formato": nome or f"{mm[0]:.0f}×{mm[1]:.0f} mm", "mm": [round(mm[0]), round(mm[1])]}


def coletar_snmp(imp: dict) -> dict:
    ip, com = imp["ip"], imp.get("comunidade", "public").encode()
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sock.settimeout(TIMEOUT_S)
    try:
        def t(base, n=40, obrigatoria=False):
            try:
                return snmp_tabela(sock, ip, base, com, n)
            except (socket.timeout, OSError):
                if obrigatoria:
                    raise  # sem o estado de erro não há leitura: a impressora conta como sem resposta
                return []  # tabela opcional que falhou: segue com o que veio (a próxima coleta completa)

        erros = t("1.3.6.1.2.1.25.3.5.1.2", 4, obrigatoria=True)  # hrPrinterDetectedErrorState
        modelo = t("1.3.6.1.2.1.25.3.2.1.3", 1)  # hrDeviceDescr (o sysDescr da HP traz até o número de série: não usar)
        desc = t("1.3.6.1.2.1.43.11.1.1.6")
        suprimentos = montar_suprimentos(desc, t("1.3.6.1.2.1.43.11.1.1.8"), t("1.3.6.1.2.1.43.11.1.1.9"), t("1.3.6.1.2.1.43.11.1.1.7"))
        nomes_b, niveis_b = t("1.3.6.1.2.1.43.8.2.1.13", 12), t("1.3.6.1.2.1.43.8.2.1.10", 12)
        caps_b, d1, d2, un_b, tipos_b = (t("1.3.6.1.2.1.43.8.2.1." + c, 12) for c in ("9", "4", "5", "3", "12"))
        bandejas = []
        for k, (n, v) in enumerate(zip(nomes_b, niveis_b)):
            g = lambda L: L[k] if k < len(L) else None
            b = {"nome": str(n), "nivel": v, "capacidade": g(caps_b) if isinstance(g(caps_b), int) and g(caps_b) > 0 else None,
                 "papel": _papel_mm(g(d1), g(d2), g(un_b)), "tipo_papel": str(g(tipos_b)) if isinstance(g(tipos_b), str) and g(tipos_b).strip() else None}
            bandejas.append(b)
        textos = [str(x) for x in t("1.3.6.1.2.1.43.18.1.1.8", 12)]
        paginas = t("1.3.6.1.2.1.43.10.2.1.4", 1)  # prtMarkerLifeCount: páginas impressas na vida do equipamento
        # ---- indicadores extras (MIBs padrão: funcionam em qualquer marca; o que o modelo não informa simplesmente não aparece) ----
        # O número de série NÃO é lido (decisão do projeto).
        uptime, nome_rede, local_snmp = t("1.3.6.1.2.1.1.3", 1), t("1.3.6.1.2.1.1.5", 1), t("1.3.6.1.2.1.1.6", 1)
        dev_erros = t("1.3.6.1.2.1.25.3.2.1.6", 1)  # hrDeviceErrors: erros acumulados desde que ligou
        desc_mem, un_mem, tam_mem = t("1.3.6.1.2.1.25.2.3.1.3", 6), t("1.3.6.1.2.1.25.2.3.1.4", 6), t("1.3.6.1.2.1.25.2.3.1.5", 6)
        ram = next((u * s for d, u, s in zip(desc_mem, un_mem, tam_mem)
                    if isinstance(u, int) and isinstance(s, int) and ("random access" in str(d).lower() or str(d).strip().lower() == "ram")), None)
        ev_crit, ev_todos = t("1.3.6.1.2.1.43.5.1.1.18", 1), t("1.3.6.1.2.1.43.5.1.1.19", 1)  # alertas críticos / totais desde a instalação (nem todo modelo informa)
        ligada = t("1.3.6.1.2.1.43.10.2.1.5", 1)  # prtMarkerPowerOnCount: páginas desde que ligou
        resx, resy = t("1.3.6.1.2.1.43.10.2.1.9", 1), t("1.3.6.1.2.1.43.10.2.1.10", 1)
        linguagens = [str(x).strip() for x in t("1.3.6.1.2.1.43.15.1.1.5", 12) if isinstance(x, str) and x.strip()]
        if_tipo, if_vel, if_mac, if_st, if_ei, if_eo = (t("1.3.6.1.2.1.2.2.1." + c, 8) for c in ("3", "5", "6", "8", "14", "20"))
        cabo = [k for k in range(len(if_tipo)) if k < len(if_st) and if_tipo[k] in (6, 7, 62, 69) and if_st[k] == 1 and isinstance(if_vel[k], int) and if_vel[k] > 0]
        rede = None
        if cabo:
            k = max(cabo, key=lambda i: if_vel[i])
            rede = {"mbps": round(if_vel[k] / 1e6), "mac": _mac(if_mac[k] if k < len(if_mac) else None),
                    "erros": sum(x for x in (if_ei[k] if k < len(if_ei) else 0, if_eo[k] if k < len(if_eo) else 0) if isinstance(x, int))}
        sistema = {"ligada_ha_s": uptime[0] // 100 if uptime and isinstance(uptime[0], int) else None,
                   "nome_rede": str(nome_rede[0]).strip() or None if nome_rede and isinstance(nome_rede[0], str) else None,
                   "local_snmp": str(local_snmp[0]).strip() or None if local_snmp and isinstance(local_snmp[0], str) else None,
                   "ram_mb": round(ram / 1048576) if ram else None,
                   "erros_acumulados": dev_erros[0] if dev_erros and isinstance(dev_erros[0], int) else None,
                   "alertas_criticos_total": ev_crit[0] if ev_crit and isinstance(ev_crit[0], int) else None,
                   "alertas_total": ev_todos[0] if ev_todos and isinstance(ev_todos[0], int) else None,
                   "paginas_desde_ligar": ligada[0] if ligada and isinstance(ligada[0], int) and ligada[0] >= 0 else None,
                   "resolucao_dpi": f"{resx[0]}×{resy[0]}" if resx and resy and isinstance(resx[0], int) and isinstance(resy[0], int) and resx[0] > 0 else None,
                   "linguagens": linguagens[:8]}
    finally:
        sock.close()
    alertas = decodificar_erros(erros[0]) if erros else []
    for b in bandejas:  # bandeja vazia só vira alerta nas bandejas listadas em "bandejas_monitoradas" (a de uso eventual, como a multiuso, é vazia por natureza)
        if b["nivel"] == 0 and b["nome"] in imp.get("bandejas_monitoradas", []):
            alertas.append("bandejaVazia " + b["nome"])
    return {"modelo": str(modelo[0])[:60] if modelo else None, "status": "offline" if "offline" in alertas else "ready",
            "mensagens": textos[:3], "alertas": alertas, "suprimentos": suprimentos, "bandejas": bandejas, "sistema": sistema, "rede": rede,
            "contadores": {"paginas": paginas[0] if paginas and isinstance(paginas[0], int) and paginas[0] >= 0 else None}}


def _completar_brother(item: dict, imp: dict) -> None:
    """Brother não informa toner em % pela MIB padrão (vem -1). A MIB privada informa: preenche os níveis que faltam, para que os limites de toner
    (até 15% atenção, até 10% crítico) valham para elas, e guarda o restante em item["brother"] (contadores, peças, atolamentos, trocas, cobertura).
    Falha aqui nunca derruba a coleta: a impressora segue com a leitura padrão. O número de série NÃO é lido."""
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sock.settimeout(TIMEOUT_S)
    try:
        b = brother_mib.ler(sock, imp["ip"], imp.get("comunidade", "public").encode(), snmp_tabela)
    except (socket.timeout, OSError):
        return
    finally:
        sock.close()
    if not b:
        return
    item["brother"] = b
    for s in item.get("suprimentos", []):
        pct = b["toner_pct"].get(s.get("cor"))
        if pct is not None and s.get("nivel_pct", -1) < 0:
            s["nivel_pct"] = min(pct, 100)
            s["fonte"] = "brother_mib"
    fusor = b["pecas_pct"].get("fusor")
    if fusor is not None and not any("fuser" in str(s.get("nome", "")).lower() for s in item.get("suprimentos", [])):
        item.setdefault("suprimentos", []).append({"cor": "Fuser Unit", "nome": "Fuser Unit", "nivel_pct": fusor, "fonte": "brother_mib"})


def _uma(imp: dict) -> dict:
    item = {"id": imp["id"], "nome": imp["nome"], "ip": imp["ip"], "ignorar_suprimentos": imp.get("ignorar_suprimentos", [])}
    try:
        tipo = imp.get("tipo", "snmp")
        if tipo not in ("snmp", "hp_ledm"):
            raise RuntimeError(f"tipo {tipo} sem coletor")
        item.update(coletar_hp(imp) if tipo == "hp_ledm" else coletar_snmp(imp), online=True)
        if tipo == "snmp" and "brother" in str(item.get("modelo") or "").lower():
            _completar_brother(item, imp)
    except Exception as e:
        item.update(online=False, erro=type(e).__name__)
    return item


def coletar(lista: list) -> list:
    """Uma coleta de todas as impressoras em paralelo (uma offline não atrasa as outras)."""
    if not lista:
        return []
    with ThreadPoolExecutor(max_workers=min(8, len(lista))) as ex:
        return list(ex.map(_uma, lista))


# ───────────────────────── avaliação ─────────────────────────
def classificar_alerta(codigo: str) -> tuple:
    """(nivel, texto) de um código de alerta da impressora. 2 = crítico, 1 = atenção. Atolamento e toner no fim são críticos.
    Os códigos de papel continuam reconhecidos aqui, mas os chamadores os ignoram desde a v3.8.3."""
    c = codigo.lower()
    if c.startswith("bandejavazia"):
        return 2, "bandeja sem papel (" + codigo.split(" ", 1)[-1] + ")"
    if c == "nopaper":
        return 2, "sem papel em alguma bandeja"
    if c == "lowpaper":
        return 1, "papel acabando"
    if c == "lowtoner":
        return 1, "toner baixo"
    if c == "notoner":
        return 2, "toner no fim"
    if c == "servicerequested":
        return 1, "impressora pede manutenção"
    if c == "offline":
        return 1, "impressora offline (parada)"
    if "cartridge" in c or "toner" in c or "supply" in c:
        if "verylow" in c or "out" in c or "empty" in c or "depleted" in c:
            return 2, "toner no fim"
        if "low" in c:
            return 1, "toner baixo"
        return 1, f"suprimento ({codigo})"
    if "jam" in c:
        return 2, "atolamento de papel"
    if "empty" in c or "outofpaper" in c or "paperout" in c or "mediaempty" in c:
        return 2, "sem papel na bandeja"
    if "door" in c or "cover" in c or "open" in c:
        return 1, "tampa ou porta aberta"
    return 1, f"alerta da impressora ({codigo})"


def categoria(codigo: str) -> str:
    """papel | atolamento | tampa | toner | servico | offline | outro (agrupa os códigos nos indicadores do painel)."""
    c = codigo.lower()
    if "paper" in c or c.startswith("bandeja") or "empty" in c and "cartridge" not in c and "toner" not in c:
        return "papel"
    if "jam" in c:
        return "atolamento"
    if "door" in c or "cover" in c or "open" in c:
        return "tampa"
    if "cartridge" in c or "toner" in c or "supply" in c:
        return "toner"
    if c == "servicerequested":
        return "servico"
    if c == "offline":
        return "offline"
    return "outro"


PECAS = [("residuo", "Caixa de resíduo", ("waste", "resíduo", "residuo")), ("correia", "Correia de transferência", ("belt", "correia", "transfer")),
         ("tambor", "Tambor (cilindro)", ("drum", "tambor")), ("fusor", "Fusor", ("fuser", "fusor")), ("kit", "Kit de manutenção", ("maintenance", "manuten", "kit"))]


def tipo_peca(s: dict):
    """(chave, rótulo em português) se o suprimento é uma peça de desgaste (tambor, correia, caixa de resíduo, fusor, kit); None se for toner/tinta ou outro."""
    if str(s.get("cor")) in ("K", "C", "M", "Y"):
        return None
    d = str(s.get("nome", "")).lower()
    return next(((k, r) for k, r, ws in PECAS if any(w in d for w in ws)), None)


def _suprimentos_validos(p: dict) -> list:
    """Suprimentos da impressora sem os que a configuração manda ignorar (`ignorar_suprimentos`: nome ou cor, ex.: a fita da etiquetadora)."""
    ign = {str(x).lower() for x in p.get("ignorar_suprimentos", [])}
    return [s for s in p.get("suprimentos", []) if str(s.get("nome", "")).lower() not in ign and str(s.get("cor", "")).lower() not in ign]


def _limites(L: dict, peca: bool = False) -> dict:
    """Limites de percentual por tipo: toner 15/10 e peças 20/10. Aceita configuração antiga só com toner_pct."""
    padrao = {"atencao": 20, "critico": 10} if peca else {"atencao": 15, "critico": 10}
    cfg = (L or {}).get("peca_pct" if peca else "toner_pct")
    if not isinstance(cfg, dict):
        return dict(padrao)
    return {"atencao": cfg.get("atencao", padrao["atencao"]),
            "critico": cfg.get("critico", padrao["critico"])}


def _cor_toner(s: dict) -> bool:
    """Toner/tinta de cor K/C/M/Y; peças de desgaste não entram, mesmo com cor vazia."""
    return tipo_peca(s) is None and str(s.get("cor")) in ("K", "C", "M", "Y")


def _tons_conhecidos(p: dict) -> list:
    """Percentuais conhecidos de toner/tinta, usados para validar o código genérico 'toner baixo'."""
    return [s["nivel_pct"] for s in _suprimentos_validos(p)
            if _cor_toner(s) and isinstance(s.get("nivel_pct"), (int, float)) and s["nivel_pct"] >= 0]


def _alerta_de_papel_ignorado(codigo: str) -> bool:
    """Sem papel e papel acabando foram retirados dos avisos na v3.8.3."""
    c = str(codigo or "").lower()
    if c.startswith("bandejavazia") or c in ("nopaper", "lowpaper"):
        return True
    if any(x in c for x in ("outofpaper", "paperout", "mediaempty")):
        return True
    return "empty" in c and not any(x in c for x in ("cartridge", "toner", "supply"))


def _suprimir_toner_baixo(codigo: str, p: dict, L: dict) -> bool:
    """O código genérico 'toner baixo' só vale quando o menor percentual conhecido já está em atenção."""
    if str(codigo or "").lower() != "lowtoner":
        return False
    tons = _tons_conhecidos(p)
    return bool(tons) and min(tons) > _limites(L)["atencao"]


def situacao(p: dict, L: dict) -> dict:
    """Estado de uma impressora por categoria, 0 = ok, 1 = atenção, 2 = crítico (alimenta os indicadores, o cartão do painel e, junto com os alertas, os avisos)."""
    est = {"conexao": 0 if p.get("online") else 1, "papel": 0, "atolamento": 0, "tampa": 0, "toner": 0, "servico": 0, "pecas": 0}
    if not p.get("online"):
        return est
    for cod in p.get("alertas", []):
        if _alerta_de_papel_ignorado(cod) or _suprimir_toner_baixo(cod, p, L):
            continue
        cat = categoria(cod)
        if cat in est:
            est[cat] = max(est[cat], classificar_alerta(cod)[0])
    lim_t = _limites(L)
    lim_p = _limites(L, peca=True)
    for s in _suprimentos_validos(p):
        n = s.get("nivel_pct", -1)
        peca = tipo_peca(s)
        if n >= 0 and _cor_toner(s):
            est["toner"] = max(est["toner"], 2 if n <= lim_t["critico"] else 1 if n <= lim_t["atencao"] else 0)
        elif n >= 0 and peca:  # peças: limite próprio (<=20% atenção, <=10% crítico)
            est["pecas"] = max(est["pecas"], 2 if n <= lim_p["critico"] else 1 if n <= lim_p["atencao"] else 0)
    return est


def _texto_sem_impressora(texto: str) -> str:
    """Remove o prefixo 'Impressora <nome>: ' para classificar só o conteúdo do aviso."""
    t = str(texto or "").strip()
    if t.lower().startswith("impressora ") and ": " in t:
        return t.split(": ", 1)[1]
    return t


def prioridade_aviso(texto: str) -> int:
    """Ordem de exibição dentro do mesmo nível: atolamento > toner > tambor/cilindro > demais."""
    t = _texto_sem_impressora(texto).lower()
    if "atolamento" in t:
        return 0
    if "toner" in t:
        return 1
    if "tambor" in t or "cilindro" in t or "drum" in t:
        return 2
    return 3


def alertas_de(dados: list, L: dict) -> list:
    """Lista de (nivel, texto, chave) a partir da coleta. Função pura.

    A ordem é: crítico antes de atenção; dentro do mesmo nível, atolamento > toner >
    tambor/cilindro > demais. A ordem original é preservada em caso de empate.
    Avisos de papel (sem papel e papel acabando) não entram desde a v3.8.3."""
    saida = []
    for p in dados or []:
        nome = p["nome"]
        bloco = []
        if not p.get("online"):
            bloco.append((1, f"Impressora {nome} sem resposta ({p.get('erro', '?')})", "impressora_offline"))
        else:
            for s in _suprimentos_validos(p):
                n = s.get("nivel_pct", -1)
                if n < 0:
                    continue  # nível desconhecido não é alerta
                cor = s.get("cor") or s.get("nome") or "?"
                peca = tipo_peca(s)
                lim = _limites(L, peca=bool(peca))
                rot = f"{peca[1].lower()} em {n}%" if peca else f"{'toner ' if cor in 'KCMY' else ''}{cor} em {n}%"
                if n <= lim["critico"]:
                    bloco.append((2, f"Impressora {nome}: {rot}", "peca_pct" if peca else "toner_pct"))
                elif n <= lim["atencao"]:
                    bloco.append((1, f"Impressora {nome}: {rot}", "peca_pct" if peca else "toner_pct"))
            ja = {t for _, t, _ in bloco}
            for cod in p.get("alertas", []):
                if _alerta_de_papel_ignorado(cod) or _suprimir_toner_baixo(cod, p, L):
                    continue
                nivel, texto = classificar_alerta(cod)
                if texto in ("toner no fim", "toner baixo") and any(x.startswith(f"Impressora {nome}: toner") for x in ja):
                    continue  # o toner por cor já foi avisado (com a cor); não repete pelo código genérico
                bloco.append((nivel, f"Impressora {nome}: {texto}", "impressora_alerta"))
        bloco.sort(key=lambda x: (-x[0], prioridade_aviso(x[1])))
        saida.extend(bloco)
    return saida


NOMES_ESTADO = {"conexao": "Conexão", "papel": "Papel", "atolamento": "Atolamento", "tampa": "Tampa", "toner": "Toner (pior cor)", "servico": "Manutenção pedida", "pecas": "Peças (tambor, correia, resíduo)"}


def indicadores_de(dados: list, L: dict) -> list:
    """Indicadores para a tabela do painel: (nome, valor, unidade, chave, minimo). Estados valem 0 ok, 1 atenção, 2 crítico; toner e peças em %."""
    saida = []
    for p in dados or []:
        est = situacao(p, L)
        for k, rot in NOMES_ESTADO.items():
            saida.append((f"{p['nome']}: {rot}", est[k], "nível 0-2", "impressora_estado", False))
        for s in _suprimentos_validos(p) if p.get("online") else []:
            if s.get("nivel_pct", -1) >= 0:
                cor = s.get("cor") or s.get("nome")
                saida.append((f"{p['nome']}: {'toner ' if cor in 'KCMY' else ''}{cor}", s["nivel_pct"], "%", "toner_pct", True))
    return saida
