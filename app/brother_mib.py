r"""Leitura (somente SNMP GET/GETNEXT) da MIB privada da Brother: contadores, toner em %, vida das peças, atolamentos, trocas e cobertura.

EXECUÇÃO:    não roda sozinho: usado por snmp_coletor_referencia.py (impressoras cujo modelo contém "Brother"). Avulso: python brother_mib.py 10.0.0.10
DEPENDÊNCIAS: só biblioteca padrão. Recebe a função de leitura SNMP por parâmetro (sem importar o coletor: evita import circular).
OUTPUT:      dicionário com `contadores`, `toner_pct`, `pecas_pct`, `pecas_paginas`, `atolamentos`, `trocas`, `cobertura_pct`, `contagem_tambor`; None se o
             modelo não responder nesses OIDs ou vier em formato desconhecido (o painel então segue só com a MIB padrão).
FORMATO:     BROTHER-MIB, base 1.3.6.1.4.1.2435.2.3.9.4.2.1.5.5.<tabela>. Duas famílias de registro, ambas terminadas por 0xFF:
               * contadores (10), manutenção (8, % em centésimos), próxima manutenção (11, páginas): [id][01][04][valor em 4 bytes]
               * trocas (20) e atolamentos (21): [id][tamanho][valor]
               * cobertura (18): [00][02][parte inteira][centésimos]  (ex.: 07 39 = 7,57 %)
             IDs conforme a biblioteca de código aberto "brother" do Home Assistant e CONFERIDOS em impressoras de teste contra a página de manutenção do
             próprio equipamento (contador, tambor, trocas, atolamentos, cobertura). Atolamento "00" e "26" aparecem em alguns modelos sem rótulo conhecido:
             entram em `outros`. Impressoras antigas (registro de 5 bytes) não são suportadas: devolvem None.
LIMITES:     o número de série (tabela 1) NÃO é lido. As trocas de toner C/M/Y (a1-a3) são inferidas da ordem de a0 (preto, conferido); não geram alerta.
"""
import socket

BASE = "1.3.6.1.4.1.2435.2.3.9.4.2.1.5.5."
TABELAS = {"contadores": "10", "manutencao": "8", "proxima": "11", "trocas": "20", "atolamentos": "21", "cobertura": "18"}

CONTADORES = {0x00: "paginas", 0x01: "pb", 0x02: "colorido", 0x06: "duplex", 0x12: "preto", 0x13: "ciano", 0x14: "magenta", 0x15: "amarelo", 0x16: "imagens"}
TONER = {0x6F: "K", 0x70: "C", 0x71: "M", 0x72: "Y"}
TONER_ALT = {0xA1: "K", 0xA2: "C", 0xA3: "M", 0xA4: "Y"}  # alguns modelos informam o toner nestes ids
PECAS_PCT = {0x41: "tambor", 0x69: "correia", 0x6A: "fusor", 0x6B: "laser", 0x6C: "bandeja_mp", 0x6D: "bandeja1",
             0x80: "tambor_K", 0x79: "tambor_C", 0x7A: "tambor_M", 0x7B: "tambor_Y"}
PECAS_PAGINAS = {0x82: "tambor", 0x88: "correia", 0x89: "fusor", 0x73: "laser", 0x86: "bandeja_mp", 0x77: "bandeja1",
                 0xA4: "tambor_K", 0xA5: "tambor_C", 0xA6: "tambor_M", 0xA7: "tambor_Y"}
TROCAS = {0xA0: "toner_K", 0xA1: "toner_C", 0xA2: "toner_M", 0xA3: "toner_Y", 0x82: "tambor", 0x88: "correia", 0x89: "fusor", 0x73: "laser", 0x86: "bandeja_mp", 0x77: "bandeja1"}
ATOLAMENTOS = {0x01: "bandeja1", 0x21: "interno", 0x22: "traseiro", 0x23: "duplex", 0x25: "adf", 0xA1: "total"}


def _bytes(v) -> bytes:
    return v.encode("latin-1") if isinstance(v, str) else bytes(v or b"")


def registros_fixos(b: bytes):
    """[id][01][04][4 bytes]... até 0xFF -> [(id, valor)]. None se a estrutura não for essa (formato desconhecido)."""
    saida, i = [], 0
    while i < len(b):
        if b[i] == 0xFF:
            return saida
        if i + 7 > len(b) or b[i + 1:i + 3] != b"\x01\x04":
            return None
        saida.append((b[i], int.from_bytes(b[i + 3:i + 7], "big")))
        i += 7
    return saida


def registros_curtos(b: bytes):
    """[id][tamanho][valor]... até 0xFF -> [(id, valor)]. None se a estrutura estourar o tamanho."""
    saida, i = [], 0
    while i < len(b):
        if b[i] == 0xFF:
            return saida
        if i + 2 > len(b) or i + 2 + b[i + 1] > len(b) or b[i + 1] == 0:
            return None
        saida.append((b[i], int.from_bytes(b[i + 2:i + 2 + b[i + 1]], "big")))
        i += 2 + b[i + 1]
    return saida


def cobertura(b: bytes):
    """[00][02][inteiro][centésimos] -> 7.57; None se não houver."""
    return round(b[2] + b[3] / 100, 2) if len(b) >= 5 and b[0] == 0 and b[1] == 2 and b[4] == 0xFF else None


def _pct(v):
    return round(v / 100) if 0 <= v <= 10000 else None  # 0,01 % por unidade; acima de 100 % é lixo


def interpretar(dados: dict):
    """`dados` = {tabela: bytes}. Devolve o dicionário do módulo ou None se nada reconhecível."""
    cont, manut, prox = registros_fixos(dados.get("contadores", b"")), registros_fixos(dados.get("manutencao", b"")), registros_fixos(dados.get("proxima", b""))
    if not cont and not manut:  # None (formato desconhecido) ou vazio (o modelo não tem esses OIDs)
        return None
    out = {"contadores": {CONTADORES[i]: v for i, v in cont or [] if i in CONTADORES}, "toner_pct": {}, "pecas_pct": {}, "pecas_paginas": {}}
    mp = dict(manut or [])
    for mapa in (TONER, TONER_ALT):
        for i, cor in mapa.items():
            if i in mp and cor not in out["toner_pct"] and _pct(mp[i]) is not None:
                out["toner_pct"][cor] = _pct(mp[i])
        if out["toner_pct"]:
            break
    for i, nome in PECAS_PCT.items():
        if i in mp and _pct(mp[i]) is not None:
            out["pecas_pct"][nome] = _pct(mp[i])
    if 0x11 in mp:
        out["contagem_tambor"] = mp[0x11]
    for i, v in prox or []:
        if i in PECAS_PAGINAS:
            out["pecas_paginas"][PECAS_PAGINAS[i]] = v
    tr = registros_curtos(dados.get("trocas", b""))
    out["trocas"] = {TROCAS[i]: v for i, v in tr or [] if i in TROCAS}
    at = registros_curtos(dados.get("atolamentos", b""))
    if at:
        a = {ATOLAMENTOS[i]: v for i, v in at if i in ATOLAMENTOS}
        a["outros"] = sum(v for i, v in at if i not in ATOLAMENTOS)  # ids sem rótulo conhecido (já somados no total pelo equipamento)
        out["atolamentos"] = a
    cb = cobertura(dados.get("cobertura", b""))
    if cb is not None:
        out["cobertura_pct"] = cb
    return out


def ler(sock, ip: str, comunidade: bytes, tabela) -> dict:
    """Lê as 6 tabelas. `tabela(sock, ip, oid, comunidade, maximo)` é a função de leitura do coletor (retorna a lista de valores da coluna).
    Levanta socket.timeout/OSError se o equipamento não responde; devolve None se for Brother sem esses OIDs ou formato desconhecido."""
    dados = {}
    for nome, suf in TABELAS.items():
        v = tabela(sock, ip, BASE + suf, comunidade, 1)
        dados[nome] = _bytes(v[0]) if v else b""
    return interpretar(dados)


if __name__ == "__main__":
    import json
    import sys

    import snmp_coletor_referencia as R
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    s.settimeout(2)
    print(json.dumps(ler(s, sys.argv[1], b"public", R.snmp_tabela), ensure_ascii=False, indent=2))
