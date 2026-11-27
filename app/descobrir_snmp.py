r"""Descobre impressoras numa faixa de IPs por SNMP (somente leitura) e lista o que cada uma informa.

EXECUÇÃO:    python descobrir_snmp.py 10.0.0.0/24 [outra_faixa ...] [--comunidade public] [--csv saida.csv] [--so-impressoras] [--lista-json novas.json]
DEPENDÊNCIAS: só biblioteca padrão do Python 3.10+. Nada é instalado, escrito ou alterado nos equipamentos.
OUTPUT:      tabela no terminal (IP, equipamento, é impressora?, nº de suprimentos, toner mais baixo, páginas) e, com --csv, o mesmo em arquivo.
USO:         rodar de uma máquina que alcance a faixa e com a porta UDP 161 liberada. Cada IP recebe poucas consultas SNMP GETNEXT (v2c) e
             só os que respondem aparecem. É uma varredura de rede: rode só em faixas que a empresa autoriza (o TI sabe quais são).
LIMITES:     só enxerga o que tiver SNMP ligado e aceitar a comunidade informada (padrão `public`). Equipamento com SNMP desligado, com outra
             comunidade ou em outra VLAN sem rota não aparece: isso não prova que ele não existe. O número de série NÃO é lido nem mostrado.
"""
import argparse
import csv
import ipaddress
import json
import socket
import sys
from concurrent.futures import ThreadPoolExecutor

TIMEOUT_S = 1.5
_RID = 0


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
    t, n = b[i], b[i + 1]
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
        return v.decode("latin-1")
    return None


def getnext(sock, ip, oid, comunidade, tentativas=2):
    global _RID
    for _ in range(tentativas):
        _RID = (_RID % 2000000000) + 1
        rid = _RID
        pdu = _tlv(0xA1, _int(rid) + _int(0) + _int(0) + _tlv(0x30, _tlv(0x30, _oid(oid) + _tlv(5, b""))))
        sock.sendto(_tlv(0x30, _int(1) + _tlv(4, comunidade.encode()) + pdu), (ip, 161))
        try:
            while True:
                dados, _ = sock.recvfrom(65535)
                _, m, _ = _ler(dados)
                _, _, i = _ler(m, 0)
                _, _, i = _ler(m, i)
                _, p, _ = _ler(m, i)
                _, rb, j = _ler(p, 0)
                if int.from_bytes(rb, "big", signed=True) != rid:
                    continue
                _, _, j = _ler(p, j)
                _, _, j = _ler(p, j)
                _, vb, _ = _ler(p, j)
                _, vb1, _ = _ler(vb, 0)
                _, o, i = _ler(vb1, 0)
                tv, v, _ = _ler(vb1, i)
                return _oid_txt(o), tv, _valor(tv, v)
        except socket.timeout:
            pass
    raise socket.timeout()


def coluna(sock, ip, base, comunidade, maximo=12):
    saida, atual = [], base
    for _ in range(maximo):
        o, t, v = getnext(sock, ip, atual, comunidade)
        if not o.startswith(base + ".") or t in (0x80, 0x81, 0x82):
            break
        saida.append(v)
        atual = o
    return saida


def sondar(ip, comunidade):
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    s.settimeout(TIMEOUT_S)
    try:
        dev = coluna(s, ip, "1.3.6.1.2.1.25.3.2.1.3", comunidade, 1)  # hrDeviceDescr
        if not dev:
            dev = coluna(s, ip, "1.3.6.1.2.1.1.5", comunidade, 1)  # sysName (nome configurado), se não houver descrição
        nomes = coluna(s, ip, "1.3.6.1.2.1.43.11.1.1.6", comunidade, 12)  # prtMarkerSuppliesDescription: só impressora tem
        maxc = coluna(s, ip, "1.3.6.1.2.1.43.11.1.1.8", comunidade, 12) if nomes else []
        niv = coluna(s, ip, "1.3.6.1.2.1.43.11.1.1.9", comunidade, 12) if nomes else []
        pct = [round(100 * n / m) if isinstance(n, int) and isinstance(m, int) and n >= 0 and m > 0 else None for n, m in zip(niv, maxc)]
        toner = [p for d, p in zip(nomes, pct) if p is not None and "toner" in d.lower() or p is not None and "cartridge" in d.lower()]
        pag = coluna(s, ip, "1.3.6.1.2.1.43.10.2.1.4", comunidade, 1) if nomes else []
        return {"ip": ip, "equipamento": (dev[0] if dev else "")[:50], "impressora": "sim" if nomes else "não",
                "suprimentos": len(nomes), "toner_mais_baixo_pct": min(toner) if toner else "", "paginas": pag[0] if pag and isinstance(pag[0], int) and pag[0] >= 0 else ""}
    except (socket.timeout, OSError):
        return None
    finally:
        s.close()


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("faixas", nargs="+", help="ex.: 10.0.0.0/24")
    ap.add_argument("--comunidade", default="public")
    ap.add_argument("--csv", help="grava o resultado neste arquivo")
    ap.add_argument("--so-impressoras", action="store_true")
    ap.add_argument("--paralelo", type=int, default=32)
    ap.add_argument("--lista-json", help="grava as impressoras achadas no formato de impressoras.json (para copiar para o monitor)")
    a = ap.parse_args()
    ips = [str(h) for f in a.faixas for h in ipaddress.ip_network(f, strict=False).hosts()]
    if len(ips) > 4096:
        sys.exit(f"{len(ips)} endereços: faixa grande demais para uma varredura de uma vez (limite 4096). Divida em faixas menores.")
    print(f"Consultando {len(ips)} endereços por SNMP v2c (leitura), comunidade '{a.comunidade}'...", file=sys.stderr)
    with ThreadPoolExecutor(max_workers=a.paralelo) as ex:
        achados = [r for r in ex.map(lambda ip: sondar(ip, a.comunidade), ips) if r]
    if a.so_impressoras:
        achados = [r for r in achados if r["impressora"] == "sim"]
    cols = ["ip", "equipamento", "impressora", "suprimentos", "toner_mais_baixo_pct", "paginas"]
    print(" | ".join(f"{c:<22}" if c == "equipamento" else f"{c:<12}" for c in cols))
    for r in achados:
        print(" | ".join(f"{str(r[c]):<22}" if c == "equipamento" else f"{str(r[c]):<12}" for c in cols))
    print(f"\n{len(achados)} equipamento(s) responderam" + (" (só impressoras)" if a.so_impressoras else "") + f" de {len(ips)} endereços.", file=sys.stderr)
    if a.lista_json:
        novas = [{"id": "ip" + r["ip"].split(".")[-1].zfill(3), "nome": r["equipamento"], "local": "a definir", "ip": r["ip"], "tipo": "snmp"} for r in achados if r["impressora"] == "sim"]
        with open(a.lista_json, "w", encoding="utf-8") as f:
            json.dump(novas, f, ensure_ascii=False, indent=2)
        print(f"{len(novas)} impressora(s) gravada(s) em {a.lista_json}: revise `local` e `nome` e copie para impressoras.json", file=sys.stderr)
    if a.csv:
        with open(a.csv, "w", newline="", encoding="utf-8") as f:
            w = csv.DictWriter(f, fieldnames=cols)
            w.writeheader()
            w.writerows(achados)


if __name__ == "__main__":
    main()
