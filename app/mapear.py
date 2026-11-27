r"""Mapeia impressoras na rede por SNMP (somente leitura) e CADASTRA as novas em impressoras.json, sem edição manual.

EXECUÇÃO:    python mapear.py                         (pergunta a faixa de IPs)
             python mapear.py 10.0.0.0/24 [outra]  (varre as faixas informadas)
             python mapear.py --ip 10.0.0.50 --nome "Impressora 01" --local "Setor A"   (cadastra UMA impressora pelo IP)
OPÇÕES:      --comunidade public  --lista impressoras.json  --sim (não pergunta: cadastra as novas)  --so-listar (mostra e não grava)
DEPENDÊNCIAS: só biblioteca padrão (Python 3.10+) e descobrir_snmp.py (mesma pasta). Nada é alterado nas impressoras.
OUTPUT:      impressoras.json atualizado (com cópia de segurança `impressoras.json.bak-AAAAMMDD-HHMMSS`) e dados/mapeamento_AAAAMMDD-HHMMSS.csv com tudo que respondeu.
USO:         rodar de uma máquina que alcance as impressoras (UDP 161 liberado). Varredura de rede: só em faixas que o TI autoriza.
             Impressoras já cadastradas (mesmo IP) são puladas. O monitor em execução passa a ler a nova lista em até 1 minuto, sem reiniciar.
"""
import argparse
import csv
import ipaddress
import json
import shutil
import sys
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from pathlib import Path

import descobrir_snmp as D

AQUI = Path(__file__).parent


def novo_id(ip: str, existentes: set) -> str:
    cand = "ip" + ip.split(".")[-1].zfill(3)
    return cand if cand not in existentes else "ip" + ip.replace(".", "_")


def perguntar(texto: str, padrao: str = "") -> str:
    try:
        r = input(texto).strip()
    except EOFError:
        r = ""
    return r or padrao


def main() -> int:
    ap = argparse.ArgumentParser(description="Mapeia impressoras por SNMP e cadastra as novas em impressoras.json")
    ap.add_argument("faixas", nargs="*", help="ex.: 10.0.0.0/24")
    ap.add_argument("--ip", help="cadastra uma impressora só, pelo IP")
    ap.add_argument("--nome")
    ap.add_argument("--local")
    ap.add_argument("--comunidade", default="public")
    ap.add_argument("--lista", default=str(AQUI / "impressoras.json"))
    ap.add_argument("--sim", action="store_true", help="não pergunta: cadastra as novas")
    ap.add_argument("--so-listar", action="store_true", help="só mostra o que achou; não grava")
    a = ap.parse_args()

    lista_arq = Path(a.lista)
    lista = json.loads(lista_arq.read_text(encoding="utf-8")) if lista_arq.exists() else []
    ips_cadastrados = {i["ip"] for i in lista}
    ids = {i["id"] for i in lista}

    if a.ip:
        r = D.sondar(a.ip, a.comunidade)
        if not r:
            print(f"Sem resposta SNMP de {a.ip}. Confira: ligada? IP certo? SNMP v2c ligado? comunidade '{a.comunidade}'? UDP 161 liberado?")
            return 1
        achados = [r]
    else:
        faixas = a.faixas or [perguntar("Faixa de IPs a varrer (ex.: 10.0.0.0/24; várias separadas por espaço): ")]
        faixas = [f for x in faixas for f in x.split() if f]
        if not faixas:
            print("Nenhuma faixa informada.")
            return 1
        ips = [str(h) for f in faixas for h in ipaddress.ip_network(f, strict=False).hosts()]
        if len(ips) > 4096:
            print(f"{len(ips)} endereços: faixa grande demais para uma varredura (limite 4096). Divida em faixas menores.")
            return 1
        print(f"Consultando {len(ips)} endereços por SNMP v2c (somente leitura)... isso leva de 10 a 60 segundos.")
        with ThreadPoolExecutor(max_workers=32) as ex:
            achados = [r for r in ex.map(lambda ip: D.sondar(ip, a.comunidade), ips) if r]

    impressoras = [r for r in achados if r["impressora"] == "sim"]
    outros = [r for r in achados if r["impressora"] != "sim"]
    ts = datetime.now().strftime("%Y%m%d-%H%M%S")
    (AQUI / "dados").mkdir(exist_ok=True)
    arq_csv = AQUI / "dados" / f"mapeamento_{ts}.csv"
    cols = ["ip", "equipamento", "impressora", "suprimentos", "toner_mais_baixo_pct", "paginas"]
    with open(arq_csv, "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=cols)
        w.writeheader()
        w.writerows(achados)

    print(f"\nResponderam {len(achados)} equipamento(s): {len(impressoras)} impressora(s) e {len(outros)} que não são impressora.")
    for r in impressoras:
        marca = "já cadastrada" if r["ip"] in ips_cadastrados else "NOVA"
        print(f"  {r['ip']:<16} {r['equipamento']:<40} [{marca}]")
    for r in outros:
        print(f"  {r['ip']:<16} {r['equipamento']:<40} (não é impressora; ignorada)")
    print(f"Resultado completo em {arq_csv.name}")

    novas = [r for r in impressoras if r["ip"] not in ips_cadastrados]
    if not novas:
        print("\nNenhuma impressora nova para cadastrar.")
        return 0
    if a.so_listar:
        print(f"\n--so-listar: {len(novas)} nova(s) NÃO foram gravadas.")
        return 0
    if not a.sim and not a.ip:
        if perguntar(f"\nCadastrar as {len(novas)} impressora(s) NOVA(s) em {lista_arq.name}? [s/N] ").lower() not in ("s", "sim", "y"):
            print("Nada foi gravado.")
            return 0

    copiou = lista_arq.exists()
    if copiou:
        shutil.copy2(lista_arq, lista_arq.with_name(f"{lista_arq.name}.bak-{ts}"))
    for r in novas:
        if a.ip:
            nome, local = a.nome or r["equipamento"], a.local or "a definir"
        elif a.sim:
            nome, local = r["equipamento"], "a definir"
        else:
            nome = perguntar(f"  {r['ip']} ({r['equipamento']}): nome no painel [Enter = {r['equipamento']}]: ", r["equipamento"])
            local = perguntar("  onde fica (andar, sala, setor) [Enter = a definir]: ", "a definir")
        i = novo_id(r["ip"], ids)
        ids.add(i)
        lista.append({"id": i, "nome": nome, "local": local, "ip": r["ip"], "tipo": "snmp"})
    lista_arq.write_text(json.dumps(lista, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"\n{len(novas)} impressora(s) cadastrada(s) em {lista_arq.name}." + (f" Cópia de segurança antes: {lista_arq.name}.bak-{ts}." if copiou else ""))
    print("O monitor em execução passa a coletar a nova lista em até 1 minuto. Para ajustar `local`/`nome` depois, edite impressoras.json.")
    return 0


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    raise SystemExit(main())
