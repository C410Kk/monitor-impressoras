# Monitor de impressoras — documentação técnica

Painel local, somente leitura, que consulta impressoras por SNMP e atualiza
`dados/estado.json` e `dados/historico.csv`. Não envia avisos nem altera os
equipamentos. A coleta ocorre a cada 60 s e a tela em `http://localhost:8110`
relê o estado a cada 15 s.

A aba **Impressoras** lista o parque cadastrado, com filtros, ordenação e visão
por modelo. A aba **Estoque de toners** controla o material do TI e sugere baixa
quando detecta troca pelo nível SNMP. A visão **Entradas** gera relatórios por
ciclo de faturamento, com CSV e impressão/PDF. A partir de 10%, o painel estima
a vida útil restante de cada toner em páginas e dias.

## Requisitos

- Python 3.10 ou superior (testado no 3.13).
- Apenas biblioteca padrão; nenhum pacote externo.
- UDP 161 liberado entre o computador do monitor e as impressoras.
- Acesso HTTP de leitura às impressoras que publicam LEDM.

## Como rodar

```bat
cd app
iniciar.bat
```

Ou:

```bash
python app/monitor.py
```

Para uma única coleta:

```bash
python app/monitor.py --uma-vez
```

A lista de impressoras pode ser cadastrada pelas abas da tela ou por
`mapear_rede.bat`.

## Arquivos

| Arquivo | Função |
|---|---|
| `monitor.py` | Coletor, API local e servidor. |
| `index.html` | Tela do painel. |
| `snmp_coletor_referencia.py` | Coleta HP LEDM e Printer-MIB. |
| `brother_mib.py` | MIB privada da Brother, quando compatível. |
| `estoque_toners.py` | Estoque, ledger de entradas, relatório por ciclo e detecção de trocas. |
| `previsao_toners.py` | Ciclos e previsão de vida útil. |
| `descobrir_snmp.py` | Varredura de faixas de IP. |
| `mapear.py` | Cadastro de impressoras encontradas. |
| `testar_snmp.py` | Diagnóstico de uma impressora. |
| `iniciar.bat`, `quiosque.bat`, `parar.bat` | Operação no Windows. |
| `instalar_tarefa.ps1` | Instalação como tarefa do Windows. |
| `dados/` | Estado, histórico, estoque, ledger de entradas, ciclos e log de toner. |

`dados/` é criada automaticamente na primeira coleta. Os arquivos gerados não
entram no Git.

## Avisos e criticidade

| Origem | Atenção (1) | Crítico (2) |
|---|---|---|
| Toner com percentual | até 15% | até 10% |
| Peça com percentual | até 20% | até 10% |
| Alertas SNMP | toner baixo, manutenção, tampa/porta aberta, alerta desconhecido | atolamento, toner no fim |
| Conexão | sem resposta | — |

As regras ficam em `classificar_alerta()` e `situacao()` no coletor. A ordem da
tela é crítico > atenção > sem resposta > normal e, dentro de cada nível,
atolamento > toner > tambor/cilindro > demais avisos.

Avisos de papel (`sem papel` e `papel acabando`) não são exibidos; a bandeja
continua mostrando "vazia" nos detalhes. O número de série nunca é lido.

## Filtros e marcações

O painel separa **Coloridas** e **Preto e branco** por botões e cruza esse filtro
com busca, faixa de IP e situação. Quando `tipo_impressao` não está definido em
`impressoras.json`, a tela detecta pelo toner C/M/Y, pelo nome/modelo e pelos
contadores. O botão **Editar** permite fixar o tipo e criar **tags** livres (até
8, 24 caracteres) para filtrar e identificar as impressoras.

## Cards e detalhes

Cada card mostra tipo e marcações, os toners em colunas verticais
(Preto/Ciano/Magenta/Amarelo), um resumo de peças e outros consumíveis, até dois
avisos, páginas e bandejas. Quando um toner está em 10% ou menos, o card ganha
uma linha compacta de **previsão** com as páginas e os dias restantes.

O botão **Ver detalhes** abre a situação por categoria, todos os avisos, a
previsão de vida útil do toner, a saúde das peças, mensagens, bandejas,
rede/sistema e o bloco Brother, quando houver. O estado aberto é mantido durante
as atualizações de 15 s.

## Lista de impressoras

A aba **Impressoras**, entre **Monitor** e **Estoque de toners**, é uma lista
somente leitura do parque. O topo resume total, coloridas, P&B, sem resposta e
modelos distintos. A busca livre cobre nome, local, modelo, IP e marcação, e os
filtros de situação, modelo, local e tipo podem ser combinados.

A tabela mostra nome, local, modelo, IP, tipo, situação, os quatro toners,
páginas e a última coleta. Clique em um cabeçalho para ordenar e use a paginação
de 12/24/48/96. A visão **Por modelo** agrupa as impressoras por modelo e mostra
quantidade, tipos, sem resposta, menor toner e páginas totais.

A lista não altera cadastro, coleta, saldos, baseline, pendências, histórico nem
quiosque, e fica oculta no modo quiosque.

## Previsão de vida útil do toner

Quando um toner chega a **10%**, o monitor abre um ciclo e passa a estimar
quantas páginas e quantos dias ainda restam.

- **Unidade:** páginas e dias.
- **Método:** média dos ciclos completos (de 10% até a troca), agrupada por
  **modelo + cor**. Se não houver ciclos do modelo, usa a média da própria
  impressora + cor; se ainda não houver, usa o ritmo atual.
- **Início:** em 10%, interpolado entre a última leitura acima e a primeira
  abaixo. Se o histórico começar abaixo de 10%, o ciclo fica fora da média.
- **Fim:** troca detectada (salto para 99%/100%, reset do contador ou remoção da
  impressora). Sem troca registrada, a referência vai até 0%.
- **Confiança:** alta com 3 ou mais ciclos completos; média com 1 ou 2; baixa
  quando só há ritmo atual; "sem dados" quando ainda não houve queda observada.
- **Log:** `dados/toner_historico.csv` registra início em 10%, cada mudança de
  1%, resumo diário e troca. `dados/toner_ciclos.json` guarda os ciclos e os
  contadores diários.

É uma estimativa pelo histórico de nível e de páginas, não uma medição física do
cartucho.

## Modo quiosque (TV/monitor)

O botão **Quiosque** entra no modo compacto e pede tela cheia. `quiosque.bat`
faz o mesmo abrindo o Edge em modo kiosk, sem barra de endereço, e inicia o
monitor se ele ainda não estiver rodando. A URL
`http://localhost:8110/?quiosque=1` também ativa o modo.

No quiosque, os cards mostram nome, situação, local/modelo/IP, tipo/marcações,
mini-colunas de toner e um aviso principal. Não há páginas, bandejas, peças,
detalhes, filtros, edição, remoção, CSV nem troca de tema. Todas as impressoras
são exibidas na ordem crítico > atenção > sem resposta > normal, ignorando os
filtros ativos; ao sair, os filtros anteriores voltam. A quantidade por tela é
calculada pelo tamanho do monitor e, se não couber tudo, as páginas trocam
automaticamente a cada 20 s (ajustável com `?quiosque=1&rotacao=30`).

Para sair: **ESC**, botão **Sair** ou, no Edge em modo kiosk, **Alt+F4**. O
monitor continua rodando. O modo quiosque não abre o servidor para a rede.

## Estoque de toners

A aba **Estoque de toners** guarda o que o TI tem em mãos. Cada item tem cor
(Preto/Ciano/Magenta/Amarelo), código, **modelo do toner**, descrição, modelos
de impressora compatíveis, quantidade e estoque mínimo. O modelo do toner é o
nome exibido no relatório; se ficar vazio, o relatório usa o código. A tela abre
em **Cartões**, com um card por conjunto de modelos e uma linha por cor;
**Tabela** e **Entradas** continuam disponíveis. **+ Entrada**, **- Saída** e o
ajuste de inventário mantêm o saldo; as últimas 500 movimentações ficam no
histórico da própria aba.

### Relatório de entradas

A visão **Entradas** usa o ciclo de faturamento do fornecedor: do dia **26** ao
dia **25 do mês seguinte**, rotulado pelo mês de fechamento (26/11 a 25/12 =
Dezembro). Também é possível informar um período personalizado.

Há três estilos:

- **detalhado:** uma linha por entrada, com modelo, cor, quantidade, data, hora,
  código, descrição, impressoras compatíveis, fornecedor, nota, valores e
  observação;
- **resumo por modelo:** quantidade e entradas por modelo/cor;
- **resumo por fornecedor/nota:** quantidade, entradas e itens recebidos.

A busca filtra o resultado. Fornecedor, nota e valores são opcionais e as
colunas podem ser ocultadas. **Baixar CSV** gera o arquivo com o período no
nome, pronto para o Excel pt-BR; **Imprimir / PDF** usa A4 paisagem no detalhado
e retrato nos resumos.

### Grupos compartilhados

Modelos que usam o mesmo cartucho podem compartilhar um único saldo por cor. O
agrupamento usa, nesta ordem:

1. grupo explícito em `grupos_toners.json`;
2. código do cartucho;
3. série HP;
4. conjunto de modelos.

O arquivo é opcional. Sem ele, o sistema continua agrupando por código, série e
modelos. Exemplo:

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

- `modelos` e `series` aceitam trechos do modelo.
- `codigos` aceita códigos de cartucho; sufixos equivalentes são reconhecidos.
- `titulo` é opcional e vira o nome inicial do card.

O arquivo real `grupos_toners.json` não entra no Git. Use
`app/grupos_toners.exemplo.json` como ponto de partida.

### Detecção de troca

A detecção usa o nível SNMP: quando um toner estava **abaixo de 95%** e a leitura
nova chega a **99% ou 100%**, o painel cria uma pendência e pergunta se houve
troca. A primeira leitura de cada toner apenas grava a referência, e a oscilação
99↔100 não pergunta de novo. Se a impressora ficar offline, a referência é
mantida; se for removida do cadastro, é descartada.

No diálogo, **Sim, foi trocado** dá baixa de 1 unidade no item sugerido e você
pode escolher outro item. **Sim, sem baixa** registra a troca quando o item não
existe ou está zerado. **Não foi trocado** encerra o evento sem baixa.
**Depois** fecha o diálogo e mantém a pendência.

O estoque fica em `dados/estoque_toners.json`, com gravação atômica e cópia
`.bak`; o histórico completo de entradas fica em `dados/entradas_toners.csv`,
em modo append-only. O JSON mantém as últimas 500 movimentações para a tela e o
CSV guarda todas as entradas para o relatório, inclusive de itens já removidos.
Nenhum dos dois é servido como arquivo público: a tela acessa apenas pela API
local. Na primeira abertura da v1.1.0, as entradas antigas do histórico são
copiadas uma única vez para o CSV, sem alterar saldos. A aba e o diálogo não
aparecem no modo quiosque.

## Segurança e privacidade

- O servidor escuta somente em `127.0.0.1`.
- Apenas a página, `estado.json`, `historico.csv` e `toner_historico.csv` são
  servidos por HTTP.
- As APIs de cadastro exigem Host local e JSON.
- O estado e o histórico contêm IPs, modelos, locais e contadores. Aplique ACL
  NTFS e não publique esses arquivos.
- SNMP v2c não cifra a comunidade. Prefira rede interna segmentada.
- Nunca exponha o painel na internet.

Consulte também `SECURITY.md` na raiz do repositório.

## Licença

MIT. Consulte `LICENSE`.
