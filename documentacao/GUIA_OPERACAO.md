# Guia de operação do monitor de impressoras

Passo a passo do dia a dia: **baixar e rodar de qualquer pasta**, **mapear e
adicionar impressoras**, **deixar sempre ligado**, **ajustar**, **atualizar** e
**resolver problemas**. Tudo é **somente leitura**: nada é enviado ou alterado
nas impressoras.

## 0. Resumo: quais arquivos usar

| Para quê | Dê duplo clique ou rode | O que faz |
|---|---|---|
| Ver o painel | `iniciar.bat` | inicia o monitor e abre `http://localhost:8110` |
| Deixar na TV/monitor | `quiosque.bat` | inicia o monitor se preciso e abre o painel em tela cheia no Edge |
| Achar e cadastrar impressoras | `mapear_rede.bat` (ou `python mapear.py ...`) | varre uma faixa de IPs por SNMP e cadastra as novas em `impressoras.json` |
| Cadastrar uma impressora pelo IP | `python mapear.py --ip 10.0.0.50 --nome "Impressora 01" --local "Setor A"` | confere que responde e cadastra |
| Deixar sempre ligado | `instalar_inicio_automatico.bat` | cria a tarefa do Windows que inicia o monitor com o computador |
| Desligar o início automático | `desinstalar_inicio_automatico.bat` | remove a tarefa e para o monitor |
| Parar o monitor | `parar.bat` | para o que estiver na porta 8110 |
| Baixar o estado em planilha | botão **Baixar CSV** no painel | CSV com todas as impressoras, incluindo a coluna `previsao_toners` |
| Controlar o estoque de toners | aba **Estoque de toners** | cadastro, entradas/saídas e confirmação das trocas detectadas |
| Gerar relatório de entradas | aba **Estoque de toners** > **Entradas** | ciclo de faturamento (26 a 25), resumos, CSV e impressão/PDF |
| Consultar o parque e os modelos | aba **Impressoras** | lista somente leitura com filtros, ordenação e visão por modelo |
| Ver a previsão de toner | card ou **Ver detalhes** | páginas e dias restantes a partir de 10% |
| Testar uma impressora | `python testar_snmp.py <ip>` | mostra o que ela informa por SNMP |

## 1. Baixar e rodar (de qualquer pasta)

1. **Python 3.10 ou superior**, de <https://www.python.org/downloads/>, marcando
   **"Add python.exe to PATH"**. Não precisa instalar nenhum pacote.
2. **Extraia o zip** em qualquer pasta. Não rode de dentro do zip.
3. Dê duplo clique em **`iniciar.bat`**. O painel abre no navegador
   (`http://localhost:8110`); a primeira coleta leva alguns segundos e depois
   acontece a cada 60 s. Deixe a janela preta aberta.
4. A máquina precisa **alcançar as impressoras** e ter a porta **UDP 161**
   liberada até elas.
5. Outra porta: `python monitor.py --porta 8120 --abrir`. Só uma coleta:
   `python monitor.py --uma-vez`.
6. O painel escuta só em `127.0.0.1`. Abrir para a rede interna é decisão de
   infraestrutura; **não expor na internet**.

**Se mover a pasta depois:** o `iniciar.bat` continua funcionando. Se usava o
início automático, rode `instalar_inicio_automatico.bat` de novo na pasta nova.

## 2. Mapear e adicionar impressoras

O jeito simples: **`mapear_rede.bat`** (duplo clique) e informe a faixa de IPs
quando pedir, por exemplo `10.0.0.0/24` (várias faixas separadas por espaço).
O script:

1. consulta cada endereço da faixa por SNMP (leva de 10 a 60 s);
2. lista o que respondeu e marca cada impressora como **NOVA** ou **já
   cadastrada** (pelo IP); equipamentos que respondem SNMP mas não são
   impressora são ignorados;
3. pergunta se cadastra as novas e, para cada uma, o **nome** e o **local**
   (Enter aceita o sugerido);
4. grava em `impressoras.json` (com cópia `impressoras.json.bak` antes) e salva
   tudo que respondeu em um CSV com data e hora no nome, na pasta `dados`.

**Não precisa reiniciar o monitor:** ele relê `impressoras.json` a cada coleta
(até 1 minuto).

Variações, na linha de comando (dentro da pasta `app`):

```bat
python mapear.py 10.0.0.0/24 10.0.1.0/24      # várias faixas
python mapear.py 10.0.0.0/24 --so-listar      # só mostra, não grava
python mapear.py 10.0.0.0/24 --sim            # cadastra as novas sem perguntar
python mapear.py --ip 10.0.0.50 --nome "Impressora 01" --local "Setor A"
python mapear.py ... --comunidade OUTRA       # se a comunidade SNMP não for public
```

- **Varredura de rede:** rode só em faixas que o TI autoriza. Faixa com mais de
  4096 endereços é recusada: divida.
- **IP fixo:** peça ao TI **IP fixo ou reserva de DHCP** para cada impressora;
  se o IP mudar, ela some do painel.
- **Uma impressora que não aparece:** confira se está ligada, se tem **SNMP v2c
  ligado**, se a **comunidade** é `public`, se não há **firewall/VLAN** no
  caminho. `python mapear.py --ip <ip>` mostra as causas quando não responde.

**Editar na mão:** abra `impressoras.json` em um editor de texto. Campos:

| Campo | Obrigatório | Para quê |
|---|---|---|
| `id` | sim | identificador único, sem espaço (o `mapear.py` gera) |
| `nome` | sim | como aparece no painel |
| `local` | recomendado | onde fica; `a definir` esconde o local |
| `ip` | sim | endereço fixo |
| `tipo` | sim | `snmp` |
| `tipo_impressao` | não | `"cor"` ou `"pb"`; se faltar, o painel detecta |
| `tags` | não | marcações livres (até 8, 24 caracteres cada) |
| `ignorar_suprimentos` | não | nomes de suprimentos a ignorar |
| `comunidade_env` | não | nome de uma variável de ambiente com a comunidade SNMP |

**Editar e marcar na tela:** o botão **Editar** de cada card abre uma janela
para trocar nome, local, tipo de impressão e marcações.

**Remover** uma impressora: apague a entrada do `impressoras.json` (a cópia
`.bak` está ao lado, se errar). O histórico dela em `dados/historico.csv` fica.

## 3. Deixar sempre ligado

`instalar_inicio_automatico.bat` (duplo clique; pede permissão de
Administrador). Cria a tarefa **MonitorImpressoras**: inicia com o computador,
roda como SYSTEM, reinicia sozinha se falhar, e já inicia agora. Usa a pasta
onde o arquivo está. Para remover: `desinstalar_inicio_automatico.bat`.

Se preferir serviço (NSSM) ou outra ferramenta do TI, o comando é
`python monitor.py --porta 8110` com a pasta `app` como diretório de trabalho.

### 3.1 Deixar o painel na TV/monitor (modo quiosque)

1. Conecte a TV/monitor por **HDMI** na mesma máquina do monitor. Se a TV for a
   segunda tela, deixe-a como **tela principal** do Windows.
2. Dê duplo clique em **`quiosque.bat`**. Ele confere se o monitor está em
   `http://localhost:8110`; se não estiver, inicia o `monitor.py` minimizado,
   espera responder e abre o **Microsoft Edge** em modo kiosk.
3. Também é possível abrir `http://localhost:8110/?quiosque=1` no navegador e
   clicar em **Quiosque**.
4. O quiosque mostra **todas** as impressoras, ignorando busca, faixa, situação,
   tipo e marcação. Os filtros anteriores voltam quando você sai.
5. Se todas não couberem, o painel calcula quantas cabem na tela e **troca de
   página a cada 20 s**, com o indicador `Página 1/2`. Para mudar o tempo, use
   `?quiosque=1&rotacao=30`.
6. Para sair: **ESC**, **Sair** ou, no Edge em modo kiosk, **Alt+F4**. O monitor
   continua rodando; use `parar.bat` para encerrar.
7. O navegador pede **Wake Lock** para a tela não apagar. Ainda assim, revise em
   **Configurações do Windows > Sistema > Energia** o tempo de desligar a tela e
   a suspensão.

**Segurança:** o modo quiosque não libera o servidor para a rede. Para uma TV
acessar por Wi-Fi/rede, seria preciso rever firewall, autenticação e exposição
do serviço.

### 3.2 Controlar o estoque de toners

1. Abra a aba **Estoque de toners**. Na primeira coleta, o monitor cria com
   quantidade **0** os itens que ainda faltam. Itens equivalentes são agrupados
   automaticamente: as quantidades são somadas, o maior mínimo é mantido e os
   modelos/código são unidos; baseline, pendências e histórico não mudam.
2. A visualização padrão é **Cartões**: um card por conjunto de modelos, com uma
   linha por cor. Clique em **Renomear** para editar o cabeçalho; o nome fica salvo em
   `titulos_grupos` e volta ao automático se ficar vazio. Use **Cor** e
   **Situação** para filtrar e alterne **Cartões | Tabela | Entradas**.
3. Preencha o saldo em **Editar** ou use **+ Entrada** para cada unidade que
   chegar. O **estoque mínimo** só serve para destacar itens em falta. No
   cadastro, o **Modelo do toner** é o nome que aparece na primeira coluna do
   relatório; os **modelos compatíveis** são as impressoras que usam aquele
   cartucho e podem compartilhar o mesmo saldo. Se o modelo do toner ficar vazio,
   o relatório usa o código.
4. **- Saída** registra retirada manual; **ajuste de inventário** define o saldo
   contado. Tudo aparece no histórico da aba (últimas 500 movimentações).
5. Quando um toner passa de **menos de 95%** para **99% ou 100%**, o painel
   normal abre **Troca de toner detectada** e o badge da aba mostra a pendência.
6. **Sim, foi trocado** dá baixa de **1 unidade** no item sugerido; se a sugestão
   estiver errada, escolha outro item no seletor antes de confirmar. Itens
   compartilhados têm um saldo único para todos os modelos do grupo.
   **Sim, sem baixa** registra a troca quando não há item ou saldo.
   **Não foi trocado** encerra o evento sem baixa; **Depois** mantém a pendência.
7. Se o item sugerido não existir, cadastre-o em **+ Novo item** e depois resolva
   a pendência. **Gerar itens das impressoras** completa os modelos de um grupo e
   cria itens para modelos novos sem mexer nos saldos.
8. **Grupos compartilhados:** modelos que usam o mesmo cartucho podem compartilhar
   um saldo. O agrupamento usa, nesta ordem: grupo explícito em
   `grupos_toners.json`, código do cartucho, série HP e conjunto de modelos. O
   arquivo é opcional; sem ele, o sistema continua agrupando por código, série e
   modelos. Use `grupos_toners.exemplo.json` como ponto de partida.
9. O contador de trocas da Brother aparece no diálogo apenas como evidência;
   quem decide a baixa é você. A primeira leitura de cada toner só grava a
   referência, então não espere pergunta na primeira execução.
10. O estoque fica em `dados/estoque_toners.json`, com cópia
    `estoque_toners.json.bak`; as entradas ficam em
    `dados/entradas_toners.csv`. Os arquivos não são servidos pelo navegador; a
    tela usa a API local. O modo quiosque não mostra a aba nem o diálogo de troca.

### 3.2.1 Relatório de entradas e ciclo de faturamento

1. Na aba **Estoque de toners**, escolha **Entradas** na chave
   **Cartões | Tabela | Entradas**. A tela abre no ciclo de faturamento atual: do
   dia **26** ao dia **25 do mês seguinte**, rotulado pelo mês de fechamento.
   Exemplo: **26/11/2026 a 25/12/2026 = Dezembro/2026**.
2. Escolha um ciclo na lista ou marque **Período personalizado** e informe **De**
   e **Até**. Clique em **Gerar relatório**. O período é inclusivo e limitado a
   10 anos.
3. Escolha o **estilo**:
   - **Detalhado:** uma linha por entrada, na ordem **Modelo, Cor, Qtd, Data,
     Hora, Código, Descrição, Impressoras compatíveis, Fornecedor, Nota, Valor
     unit., Total, Obs.**
   - **Resumo por modelo:** soma por modelo e cor, com quantidade, última data,
     número de entradas, código e impressoras compatíveis.
   - **Resumo por fornecedor/nota:** agrupa por fornecedor e nota, com
     quantidade, última data, entradas e itens recebidos.
4. A busca filtra o relatório por modelo, código, descrição, fornecedor, nota ou
   observação. As opções **Fornecedor e nota** e **Valores** escondem ou mostram
   essas colunas; elas também ficam ocultas automaticamente quando o período não
   tem esses dados.
5. **Baixar CSV** gera um arquivo com o período e o estilo no nome, BOM UTF-8,
   separador `;` e vírgula decimal para abrir direto no Excel em português.
   **Imprimir / PDF** abre a impressão do navegador em A4: paisagem no detalhado
   e retrato nos resumos; em **Destino**, escolha **Salvar como PDF**.
6. A data considerada é o instante em que a entrada foi registrada no painel. O
   relatório lê o histórico completo de entradas, inclusive de itens que já
   foram removidos do estoque.
7. **Fornecedor, nota fiscal, valor unitário e valor total são opcionais.** Se
   informar só o valor unitário, o total é calculado pela quantidade. Valores
   negativos são recusados.
8. O histórico completo fica em `dados/entradas_toners.csv`, em modo append-only
   (só acrescenta linhas). O JSON do estoque mantém as últimas 500 movimentações
   para a tela; na primeira abertura da v1.1.0, as entradas antigas são copiadas
   uma única vez para o CSV, sem alterar saldos.

### 3.3 Acompanhar a previsão de toner

1. A previsão começa quando um toner chega a **10%**. O card ganha uma linha
   compacta, por exemplo `Preto ≈ 120 páginas · 15 dias`, e **Ver detalhes**
   mostra a mesma informação com a fonte e a confiança.
2. **Unidade:** páginas e dias restantes até 0%. "≈" indica estimativa;
   `<1 dia` aparece quando falta menos de um dia.
3. **Método:** a estimativa principal é a média dos ciclos completos (de 10% até
   a troca), agrupada por **modelo + cor**. Se ainda não há ciclo do modelo, usa
   a média da própria impressora + cor; se também não há, usa o **ritmo atual**.
4. **Confiança:** alta com 3 ou mais ciclos completos; média com 1 ou 2; baixa
   quando só há ritmo atual. "Sem dados" significa que o toner ainda não
   apresentou queda desde o início do ciclo ou que a impressora não informa
   contador de páginas.
5. **Início e fim:** o início é interpolado em 10% entre a última leitura acima
   e a primeira abaixo. O ciclo fecha quando o nível salta para 99%/100%, quando
   o contador de páginas reinicia ou quando a impressora é removida.
6. **Log:** `dados/toner_historico.csv` registra o início em 10%, cada mudança de
   1%, um resumo por dia e a troca. O link **Baixar log de páginas e toner
   (CSV)** fica em **Ver detalhes**.
7. **Retenção:** o log gira automaticamente ao passar de 2 MB, gerando
   `toner_historico_AAAA-MM-DD_HHMMSS.csv`. O `toner_ciclos.json` guarda os
   ciclos abertos/concluídos e os contadores diários; os dois arquivos entram no
   backup de `dados/`.
8. **Limite:** é uma estimativa pelo histórico de nível e de páginas, não uma
   medição física do cartucho.

### 3.4 Consultar a lista de impressoras

1. A aba **Impressoras** fica entre **Monitor** e **Estoque de toners**. Mostra o
   parque em uma tabela somente leitura: nome, local, modelo, IP, tipo, situação,
   toners, páginas e última coleta.
2. Use a busca e os filtros de **Situação**, **Modelo**, **Local** e **Tipo de
   impressão** para achar um equipamento. Clique no cabeçalho de uma coluna para
   ordenar; a seta indica o sentido. **Limpar filtros** volta à lista completa.
3. **Por modelo** agrupa as impressoras do mesmo modelo e mostra quantidade,
   tipos, sem resposta, menor toner e páginas totais.
4. O modelo é o que a impressora informou na última coleta. Se ela estiver sem
   resposta, a lista mostra **—**; o modelo volta quando a coleta funcionar.
   Para editar nome, local, tipo ou marcações, use o card na aba **Monitor**.
5. A lista não altera nada nas impressoras nem no cadastro. Ela fica oculta no
   modo quiosque; ao sair, a aba anterior volta.

## 4. Ajustar limites e comportamento

- **Limites de toner** (até 15% atenção, até 10% crítico) e de peças (até 20%
  atenção, até 10% crítico): no começo de `monitor.py`, a constante `LIMITES`.
  Reinicie o monitor depois de mudar.
- **Intervalo de coleta:** `python monitor.py --intervalo 120` (segundos).
  Impressora não avisa mudanças; menos de 30 s não adianta.
- **Filtros do painel:** os botões **Tipo de impressão**
  (Todas/Coloridas/Preto e branco) e o seletor **Marcação** combinam com busca,
  faixa de IP e situação.
- **Cards:** cada card mostra os toners em colunas, um resumo de peças e
  consumíveis, até dois avisos e o total de páginas/bandejas. **Ver detalhes**
  abre todas as informações; **Expandir todos** abre os detalhes das impressoras
  filtradas.
- **Quiosque/TV:** o botão **Quiosque** usa cards compactos, sem filtros e sem
  páginas/bandejas, e auto-rotaciona as páginas a cada 20 s quando não couber
  tudo. Ajuste com `?quiosque=1&rotacao=30`. ESC ou **Sair** restaura o painel e
  os filtros.
- **Estoque de toners:** a pergunta de troca dispara quando o nível anterior está
  **abaixo de 95%** e o novo chega a **99% ou 100%**. Para mudar, ajuste
  `LIMIAR_ANTERIOR` e `LIMIAR_NOVO` em `estoque_toners.py` e reinicie o monitor.
  Os grupos explícitos ficam em `grupos_toners.json`; ao mudar a regra de
  agrupamento, suba `GRUPOS_VERSAO` para forçar a migração novamente. O histórico
  guarda as últimas 500 movimentações (`MAX_HISTORICO`); o ledger
  `dados/entradas_toners.csv` não tem limite e é a base do relatório. Os campos
  têm limite de 80 caracteres para modelo/fornecedor, 60 para nota e 160 para
  observação.
- **Ciclo do relatório:** o intervalo é fixo do dia 26 ao dia 25 do mês seguinte;
  o rótulo é o mês de fechamento. Para outro intervalo, use **Período
  personalizado** na própria tela. A data considerada é a do registro da entrada
  (`em`), não a data da nota fiscal.
- **Previsão de toner:** começa em `LIMITE_PCT = 10` e considera troca quando o
  nível chega a `LIMIAR_TROCA = 99` ou salta 50 pontos a partir de 20%. O ritmo
  diário usa a janela de `JANELA_RITMO = 7` dias. O log gira em
  `TAMANHO_LOG = 2 MB`. Apagar `toner_ciclos.json` força uma reconstrução a
  partir de `historico*.csv` na próxima coleta; o log existente não é apagado.
- **O que vira "crítico" ou "atenção":** em `snmp_coletor_referencia.py`,
  funções `classificar_alerta` e `situacao`. A ordem dentro do mesmo nível fica
  em `prioridade_aviso`.
- **Aparência:** `index.html` (tema claro e escuro automáticos; o botão **Tema**
  alterna).

## 5. Atualizar para uma versão nova

O número da versão está em `VERSAO.txt`. Para atualizar **sem perder o seu
trabalho**:

1. Pare o monitor (`parar.bat`).
2. **Guarde** o seu `impressoras.json`, o seu `grupos_toners.json` e a pasta
   `dados/` (lista, histórico, estoque, ciclos e log de toner).
3. Extraia o pacote novo **por cima** da pasta, substituindo os arquivos.
4. Devolva os seus `impressoras.json` e `grupos_toners.json`.
5. Rode `iniciar.bat` de novo (ou `instalar_inicio_automatico.bat` se usa o
   início automático). Na primeira abertura da v1.1.0, o monitor cria
   `dados/entradas_toners.csv` e copia as entradas antigas do histórico uma única
   vez; saldos, baseline e pendências não mudam.

Antes de atualizar, faça uma cópia da pasta `dados/`. Ela permite voltar atrás
se algo não sair como esperado.

## 6. Problemas comuns

| Sintoma | Causa provável | O que fazer |
|---|---|---|
| `iniciar.bat` diz que não achou Python | Python não instalado ou fora do PATH | instalar de python.org com "Add python.exe to PATH" |
| "A porta 8110 já está em uso" | o monitor já está rodando | abrir `http://localhost:8110`, ou `parar.bat`, ou usar `--porta` |
| "Sem resposta por SNMP" na impressora | desligada; IP mudou; SNMP desligado; comunidade diferente; firewall UDP 161; outra VLAN sem rota | `python mapear.py --ip <ip>` e `python testar_snmp.py <ip>`; ver a página web da impressora |
| "% de toner não informado por este modelo" | o modelo não publica o nível pela MIB padrão ou privada | normal; o painel mostra apenas o que o equipamento informa |
| Previsão de toner não aparece | o toner ainda está acima de 10% ou o modelo não informa percentual | normal; a previsão começa em 10% e precisa de histórico de queda |
| Previsão mostra "sem dados" | ainda não houve queda de 1% desde o início do ciclo ou a impressora não informa contador de páginas | aguarde novas coletas; confira o contador e o histórico |
| Previsão muito diferente do uso real | média de poucos ciclos ou mudança recente de volume | confira a confiança e o ritmo atual; a média melhora com trocas completas |
| Download do log de toner falha | o monitor ainda não criou o arquivo ou está parado | o log nasce na primeira coleta com toner em 10%; confira `dados/toner_historico.csv` |
| Total de páginas absurdo (ex.: 400000000) | o equipamento informa um valor fixo | o painel mostra "—" acima de 100 milhões; ignore |
| Bandeja vazia sem aviso | comportamento esperado: avisos de papel foram retirados | a bandeja continua mostrando "vazia" nos detalhes |
| Painel mostra "Sem dados" | monitor parado ou `dados/estado.json` ausente | `python monitor.py --uma-vez` e ver o erro |
| Não apareceu a pergunta de troca | o nível não passou de <95% para ≥99% entre duas coletas; é a primeira leitura daquele toner; ou já existe pendência | veja o baseline em `dados/estoque_toners.json` |
| Confirmei a troca mas o saldo não baixou | não havia item compatível ou o saldo era zero | o histórico mostra "sem baixa no estoque"; cadastre ou reponha o item |
| Aba Estoque vazia | a primeira coleta ainda não rodou ou o modelo/cor não veio no estado | use **Gerar itens das impressoras**; confira `dados/estoque_toners.json` |
| Relatório de entradas vazio | o período não tem entradas registradas ou o ledger ainda não foi criado | abra **Entradas** (o backfill roda sozinho) e confira `dados/entradas_toners.csv`; entradas antigas do histórico são migradas na primeira abertura |
| `quiosque.bat` diz que não achou o Edge | Edge não instalado ou em caminho diferente | abra `http://localhost:8110/?quiosque=1` no navegador, use F11 e o botão **Quiosque** |
| A TV apaga ou entra em suspensão | configuração de energia/protetor de tela do Windows | em **Configurações > Sistema > Energia**, desative suspensão e desligar a tela |
| O kiosk abriu no monitor errado | o Edge kiosk abre na tela principal do Windows | defina a TV como tela principal antes de abrir |
| No quiosque os filtros não fazem efeito | é o comportamento esperado: ele mostra todas as impressoras | saia com **ESC** ou **Sair**; os filtros anteriores voltam |
| `ModuleNotFoundError: snmp_coletor_referencia` | rodou de fora da pasta ou com `python -I` | entre na pasta `app` e rode `python monitor.py` (sem `-I`) |
| Impressora nova não aparece | JSON inválido (vírgula faltando) ou `id` repetido | use `mapear.py` (não erra o formato) ou valide o JSON; o erro aparece no terminal |
| O mapeamento achou equipamento que não é impressora | a rede tem outros dispositivos | cadastre só as impressoras; apague as outras do `impressoras.json` |

## 7. Empacotar para outra equipe

Pare o monitor, copie a pasta para uma área temporária e compacte somente o
código, os `.bat`, `.ps1`, `.md`, `VERSAO.txt`, os arquivos `*.exemplo.json` e a
documentação. Não inclua `impressoras.json`, `grupos_toners.json`,
`dados/estado.json`, `dados/historico.csv`, `dados/estoque_toners.json`,
`dados/entradas_toners.csv`, `dados/toner_ciclos.json`,
`dados/toner_historico.csv`, arquivos `varredura_*`, `.pytest_cache` ou
`__pycache__`.

Quem receber deve cadastrar a própria lista e criar uma pasta `dados` vazia (o
monitor também cria automaticamente).

## 8. O que o monitor NÃO faz

Não envia e-mail nem WhatsApp, não guarda histórico em banco (CSV e o JSON do
estoque), não faz pedido de compra nem controle fiscal: fornecedor, nota e
valores são apenas opcionais no relatório de entradas. A detecção de troca
depende do nível que a impressora publica e de alguém confirmar o diálogo;
modelo que não informa toner em % não gera pergunta. A previsão de vida útil é
uma estimativa pelo histórico de nível e de páginas, não uma leitura física do
cartucho; ela não substitui a conferência visual nem o aviso da própria
impressora.
