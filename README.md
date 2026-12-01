# Monitor de Impressoras

Painel local e **somente leitura** para acompanhar impressoras por SNMP. Mostra
níveis de toner, peças, bandejas, contadores e alertas; organiza o parque em
cards e listas; controla o estoque de toners; gera relatórios de entradas por
ciclo de faturamento; e estima a vida útil restante dos cartuchos a partir de
10%.

![Painel do Monitor de Impressoras](docs/img/painel-desktop.png)

## Recursos

- Coleta SNMP v2c a cada 60 s, sem alterar as impressoras.
- Suporte à Printer-MIB e à MIB privada de impressoras Brother compatíveis.
- Cards com toner por cor, peças, bandejas, páginas e avisos.
- Filtros por situação, tipo, faixa de IP, modelo, local e marcações.
- Aba **Impressoras** com lista somente leitura, ordenação e visão por modelo.
- Aba **Estoque de toners** com entradas, saídas, inventário e histórico.
- Relatório de entradas por ciclo de faturamento (26 a 25), com resumo por
  modelo ou fornecedor, CSV e impressão/PDF em A4.
- Detecção de troca de toner pelo salto de nível (de <95% para 99%/100%).
- Grupos de toner compartilhados configuráveis em `grupos_toners.json`.
- Previsão de páginas e dias restantes para toners em 10% ou menos.
- Modo quiosque para TV/monitor, com rotação automática de páginas.
- Exportação CSV do estado atual.
- Tema claro/escuro e layout adaptável para celular.

![Estoque de toners](docs/img/estoque.png)

## Requisitos

- Python 3.10 ou superior.
- Windows para os atalhos `.bat` (o monitor em si roda em qualquer sistema com
  Python).
- UDP 161 liberado entre o computador do monitor e as impressoras.
- Nenhuma dependência externa: só a biblioteca padrão.

## Começar rápido

1. Baixe ou clone o repositório.
2. Copie os exemplos de configuração:

   ```bat
   copy app\impressoras.exemplo.json app\impressoras.json
   copy app\grupos_toners.exemplo.json app\grupos_toners.json
   ```

3. Rode:

   ```bat
   cd app
   iniciar.bat
   ```

   Ou:

   ```bash
   python app/monitor.py
   ```

4. Abra <http://localhost:8110>.

Os IPs de exemplo (`10.0.0.10` a `10.0.0.15`) não existem na sua rede. Para
cadastrar as suas impressoras, use as abas **Buscar por faixa de IP** e
**Cadastrar por IP**, ou:

```bat
python app\mapear.py 10.0.0.0/24
```

## Configuração

### Impressoras

O cadastro fica em `app/impressoras.json`. O arquivo real é ignorado pelo Git.
Use `app/impressoras.exemplo.json` como modelo:

```json
[
  {
    "id": "imp-01",
    "nome": "Impressora 01",
    "local": "Térreo",
    "ip": "10.0.0.10",
    "tipo": "snmp",
    "tipo_impressao": "cor",
    "tags": ["recepcao"]
  }
]
```

Campos opcionais incluem `tipo_impressao` (`cor` ou `pb`), `tags`,
`ignorar_suprimentos` e `comunidade_env`.

### Grupos de toner

Modelos que usam o mesmo cartucho podem compartilhar um saldo. O arquivo
`app/grupos_toners.json` é opcional; sem ele, o agrupamento usa código do
cartucho, série e conjunto de modelos.

```json
{
  "grupos": [
    {
      "id": "colorido-a",
      "titulo": "Modelo Colorido A",
      "modelos": ["Modelo Colorido A"],
      "codigos": ["COLOR-001", "COLOR-002", "COLOR-003", "COLOR-004"],
      "series": ["Colorido A"]
    }
  ]
}
```

Use `app/grupos_toners.exemplo.json` como ponto de partida.

### Limites

No começo de `app/monitor.py`, a constante `LIMITES` define:

- toner: atenção até 15%, crítico até 10%;
- peças: atenção até 20%, crítico até 10%.

Reinicie o monitor depois de alterar.

## Dados e privacidade

- O servidor escuta somente em `127.0.0.1`.
- Apenas a página e os arquivos públicos do painel são servidos por HTTP.
- `impressoras.json`, `grupos_toners.json` e `dados/` podem conter IPs, modelos,
  locais, histórico e, no ledger de entradas, fornecedor/nota/valores. Eles são
  ignorados pelo Git.
- SNMP v2c não cifra a comunidade. Use uma rede interna e uma comunidade
  definida pela equipe de rede.
- Não exponha o painel na internet.

Leia também [SECURITY.md](SECURITY.md).

## Estrutura

```text
.
├── app/                  # código, tela e atalhos
│   ├── dados/            # gerado em tempo de execução (ignorado)
│   ├── impressoras.exemplo.json
│   └── grupos_toners.exemplo.json
├── documentacao/         # guias técnico e operacional
├── docs/img/             # capturas de tela
├── exemplos/             # estado e estoque fictícios
├── README.md
├── LICENSE
└── SECURITY.md
```

## Documentação

- [Documentação técnica](documentacao/README.md)
- [Guia de operação](documentacao/GUIA_OPERACAO.md)
- [Guia de implantação](documentacao/LEIAME_TI.md)
- [Histórico de versões](documentacao/VERSAO.txt)
- [Exemplos fictícios](exemplos/README.md)

## Desenvolvimento

O projeto não usa dependências externas. Para validar o código:

```bash
python -m compileall app
```

Para testar a interface sem impressoras reais, use os dados de
`exemplos/estado.exemplo.json` e siga as instruções em
[exemplos/README.md](exemplos/README.md).

## Contribuindo

Sugestões e correções são bem-vindas. Abra uma issue descrevendo o problema ou o
cenário de uso, sem incluir IPs, nomes, modelos internos ou outros dados da sua
empresa. Para mudanças de código, envie um pull request com uma descrição curta
e o teste realizado.

## Licença

MIT. Consulte [LICENSE](LICENSE).
