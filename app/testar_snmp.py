"""Teste SNMP v2c somente leitura (GETNEXT) só com biblioteca padrão."""
import socket, sys

def enc_len(n):
    return bytes([n]) if n < 128 else bytes([0x81, n]) if n < 256 else bytes([0x82, n >> 8, n & 255])

def tlv(t, v):
    return bytes([t]) + enc_len(len(v)) + v

def enc_int(n):
    b = n.to_bytes(max(1, (n.bit_length() + 8) // 8), "big", signed=True)
    return tlv(2, b)

def enc_oid(o):
    p = [int(x) for x in o.split(".")]
    b = bytearray([p[0] * 40 + p[1]])
    for x in p[2:]:
        s = [x & 127]
        x >>= 7
        while x:
            s.append((x & 127) | 128)
            x >>= 7
        b += bytes(reversed(s))
    return tlv(6, bytes(b))

def pedido(comm, oid, rid=1):
    vb = tlv(48, enc_oid(oid) + tlv(5, b""))
    pdu = tlv(0xA1, enc_int(rid) + enc_int(0) + enc_int(0) + tlv(48, vb))  # GetNext
    return tlv(48, enc_int(1) + tlv(4, comm.encode()) + pdu)

def rd(b, i):
    t = b[i]; l = b[i + 1]; i += 2
    if l & 128:
        n = l & 127; l = int.from_bytes(b[i:i + n], "big"); i += n
    return t, b[i:i + l], i + l

def dec_oid(v):
    o = [v[0] // 40, v[0] % 40]; x = 0
    for c in v[1:]:
        x = (x << 7) | (c & 127)
        if not c & 128:
            o.append(x); x = 0
    return ".".join(map(str, o))

def val(t, v):
    if t == 2: return int.from_bytes(v, "big", signed=True)
    if t in (0x41, 0x42, 0x43, 0x46): return int.from_bytes(v, "big")
    if t == 4: return v.decode("latin-1", "replace")
    if t == 6: return dec_oid(v)
    return None

def getnext(ip, comm, oid, timeout=3):
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM); s.settimeout(timeout)
    s.sendto(pedido(comm, oid), (ip, 161))
    d, _ = s.recvfrom(65000); s.close()
    _, m, _ = rd(d, 0); _, _, i = rd(m, 0); _, _, i = rd(m, i)      # versão, comunidade
    _, pdu, _ = rd(m, i)
    _, _, i = rd(pdu, 0); err, _, i = rd(pdu, i); _, _, i = rd(pdu, i)
    _, vbs, _ = rd(pdu, i); _, vb, _ = rd(vbs, 0)
    _, o, i = rd(vb, 0); t, v, _ = rd(vb, i)
    return dec_oid(o), val(t, v), t

def walk(ip, comm, base, maxn=60):
    cur, out = base, []
    for _ in range(maxn):
        o, v, t = getnext(ip, comm, cur)
        if not o.startswith(base + ".") or t in (0x80, 0x81, 0x82):
            break
        out.append((o, v)); cur = o
    return out

ARV = {
    "sistema(descr)": "1.3.6.1.2.1.1.1",
    "status(hrPrinterStatus)": "1.3.6.1.2.1.25.3.5.1.1",
    "suprimento descricao": "1.3.6.1.2.1.43.11.1.1.6",
    "suprimento capacidade": "1.3.6.1.2.1.43.11.1.1.8",
    "suprimento nivel": "1.3.6.1.2.1.43.11.1.1.9",
    "bandeja nome": "1.3.6.1.2.1.43.8.2.1.13",
    "bandeja capacidade": "1.3.6.1.2.1.43.8.2.1.9",
    "bandeja nivel": "1.3.6.1.2.1.43.8.2.1.10",
    "alertas": "1.3.6.1.2.1.43.18.1.1.8",
    "contador paginas": "1.3.6.1.2.1.43.10.2.1.4",
}

if __name__ == "__main__":
    ip, comm = sys.argv[1], (sys.argv[2] if len(sys.argv) > 2 else "public")
    print(f"=== {ip} comunidade='{comm}'")
    for nome, base in ARV.items():
        try:
            r = walk(ip, comm, base)
            print(f"-- {nome}: {[v for _, v in r] if r else 'sem dados'}")
        except socket.timeout:
            print(f"-- {nome}: TIMEOUT (sem resposta SNMP)"); break
        except Exception as e:
            print(f"-- {nome}: erro {e!r}")
