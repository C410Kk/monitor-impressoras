# Monitor de impressoras — guia de implantação

## O que é

Pacote local, somente leitura, para consultar impressoras por SNMP v2c e exibir
o estado em `http://localhost:8110`. O painel não envia avisos nem altera
impressoras. A aba **Impressoras** lista o parque cadastrado com filtros,
ordenação e visão por modelo. A aba **Estoque de toners** complementa o painel
com o saldo do TI, a baixa sugerida nas trocas detectadas e o relatório de
entradas por ciclo de faturamento (dia 26 ao dia 25 do mês seguinte), com CSV e
impressão/PDF; o controle é local e não conversa com fornecedor. O painel estima
a vida útil restante dos toners que chegam a 10%, em páginas e dias. O número de
série nunca é lido.

## Instalação e decisões do TI

- Usar Python 3.10+; o projeto usa somente biblioteca padrão.
- Definir a máquina que ficará ligada, o diretório do pacote, a lista oficial de
  impressoras e os locais de cada equipamento.
- Liberar somente UDP 161 do computador do monitor até as impressoras, conforme
  a política de rede.
- Manter o painel local em `127.0.0.1`; qualquer abertura para a rede exige
  decisão de firewall, autenticação e risco. Nunca expor na internet.
- Para exibir em uma TV/monitor por HDMI, usar o modo quiosque
  (`quiosque.bat` ou `?quiosque=1`): ele continua local, abre o Edge em tela
  cheia e não libera a porta 8110 para a rede. Definir a política de energia do
  Windows para a tela não suspender; o navegador solicita Wake Lock enquanto
  está visível.
- Instalar como tarefa/serviço com diretório de trabalho igual à pasta `app` e
  reinício automático. Validar a conta usada, permissões de leitura/escrita em
  `impressoras.json` e `dados/`, e o acesso à rede.
- Definir quem atualiza o estoque de toners e com que frequência. O arquivo
  `dados/estoque_toners.json` guarda saldos, referências de nível e histórico de
  movimentações; o ledger `dados/entradas_toners.csv` guarda todas as entradas
  para o relatório. Incluir os dois no backup e na ACL de `dados/`.
- Incluir no backup de `dados/` os arquivos da previsão: `toner_ciclos.json`
  (ciclos e contadores diários) e `toner_historico.csv` (log de níveis, páginas,
  resumos e trocas).
- Decidir se a comunidade SNMP continuará `public`. Comunidades diferentes
  podem ficar em variável de ambiente apontada por `comunidade_env`; nunca no
  JSON nem em e-mail.

## O que o pacote lê

O coletor usa Printer-MIB e, quando o modelo Brother é compatível, a MIB privada
Brother. Pode ler modelo, status, alertas, toner, peças, bandejas, rede,
contadores e mensagens que o equipamento publica. Campos ausentes permanecem
ausentes ou "não informado". Brother compatível também fornece toner por cor,
páginas P&B/coloridas, cobertura média e atolamentos. Nenhum número de série é
consultado.

Regras fixas: toner até 15% gera atenção e até 10% crítico; peças até 20%
atenção e até 10% crítico; atolamento e toner no fim são críticos; toner baixo,
manutenção, tampa/porta aberta, alerta desconhecido e sem resposta são atenção.
Avisos de papel não são exibidos. A tela ordena crítico > atenção > sem resposta
> normal e, dentro de cada nível, atolamento > toner > tambor/cilindro > demais.

## Arquivos principais

`monitor.py` coleta, grava estado de forma atômica, gira `historico.csv` acima de
5 MB para `historico_AAAA-MM.csv` e serve apenas os arquivos públicos;
`index.html` é a tela; `impressoras.json` é a lista; `snmp_coletor_referencia.py`
e `brother_mib.py` são os coletores; `estoque_toners.py` controla o estoque, o
ledger de entradas, o relatório por ciclo e a detecção de troca;
`previsao_toners.py` calcula a vida útil dos toners; `mapear.py`/`mapear_rede.bat`
cadastram; `testar_snmp.py` diagnostica uma impressora; `quiosque.bat` abre a
tela cheia para TV/monitor; `GUIA_OPERACAO.md` contém o procedimento diário.

A previsão de toner fica em `dados/toner_ciclos.json` (ciclos abertos/concluídos
e contadores diários) e `dados/toner_historico.csv` (log de eventos). O CSV é
servido pela lista pública para o link de download em **Ver detalhes**; o JSON
não é público. A previsão é uma estimativa pelo histórico de nível e de páginas,
não uma medição física do cartucho.

O estoque fica em `dados/estoque_toners.json`, com gravação atômica e cópia
`.bak`. Ele não está na lista de arquivos públicos: a tela lê e grava somente
pela API local, que exige Host local e JSON. Itens que usam o mesmo cartucho
compartilham um único saldo por cor; os grupos explícitos ficam em
`grupos_toners.json`, ao lado do script, e são opcionais. O campo **modelo do
toner** é próprio do item e aparece no relatório; se estiver vazio, o relatório
usa o código. Os títulos editados dos cards ficam em `titulos_grupos` no mesmo
JSON e podem ser apagados sem afetar saldos, baseline ou histórico.

O histórico completo de entradas fica em `dados/entradas_toners.csv`, em modo
append-only, e é a base do relatório por ciclo de faturamento. Ele também não é
público. O JSON mantém as últimas 500 movimentações para a tela; na primeira
abertura da v1.1.0, as entradas antigas são copiadas uma única vez para o CSV,
sem alterar saldos. Fornecedor, nota fiscal, valor unitário e total são
opcionais; a data do relatório é o instante do registro da entrada no painel.

## Segurança residual para registrar na instalação

- A porta 8110 fica aberta localmente enquanto o processo está ativo; confirmar
  que o firewall não a publica.
- O histórico e o estado contêm IPs, modelos, locais e contadores. Aplicar ACL
  NTFS para a conta do serviço e aos usuários autorizados.
- O estoque contém saldos, referências de nível por impressora e histórico de
  quem confirmou trocas; tratar como informação interna e incluir no backup.
- O ledger de entradas contém modelos, quantidades, datas e, se preenchidos,
  fornecedor, nota fiscal e valores; tratar como informação interna, incluir no
  backup e não publicar fora da empresa.
- O log de toner contém níveis, páginas e datas de troca; tratar como informação
  interna e incluir no backup. O CSV é baixável pela própria página local, então
  a ACL da pasta `dados/` deve limitar quem acessa o computador do monitor.
- O cadastro e os históricos são gravados em disco; prever backup controlado de
  `impressoras.json`, `dados/estoque_toners.json`, `dados/entradas_toners.csv`,
  `dados/toner_ciclos.json` e retenção dos CSVs.
- SNMP v2c não cifra a comunidade. Preferir rede interna segmentada e comunidade
  definida pelo TI.

## Perguntas ao TI

- Qual máquina e qual conta devem executar a tarefa/serviço?
- Qual inventário completo, IP fixo/reserva DHCP e local de cada impressora?
- A comunidade SNMP será `public` ou uma variável por grupo de impressoras?
- Qual política de ACL, backup e retenção para `dados/` (incluindo
  `estoque_toners.json` e `entradas_toners.csv`)?
- Quem no TI será responsável por manter o estoque de toners e confirmar as
  trocas detectadas?
- Quem confere o relatório de entradas e em qual dia o ciclo de faturamento é
  fechado (o padrão é 26 a 25)?
- O painel será apenas local ou haverá necessidade formal de acesso por outros
  computadores?

## Critérios de aceite

- Todas as impressoras do inventário aparecem no painel, com marca e modelo
  certos.
- Impressora desligada aparece como **sem resposta**, sem derrubar o painel nem
  as outras.
- O toner mostrado bate com o visor da própria impressora (conferir em pelo
  menos 3 modelos).
- O que o modelo não informa aparece como "não informado", nunca como 0.
- O coletor é somente leitura: nada é enviado ou alterado na impressora.
- O modo quiosque exibe todas as impressoras sem rolagem, mantém a ordem de
  criticidade, auto-rotaciona quando necessário e devolve os filtros ao sair.
- O estoque cria itens iniciais com quantidade 0, agrupa modelos que usam o mesmo
  toner em um único saldo por cor, não sobrescreve saldos e não aparece no
  quiosque.
- A tela de estoque abre em cards, um por conjunto de modelos, com uma linha por
  cor; a tabela e a visão **Entradas** continuam disponíveis como visualização
  opcional e a escolha fica guardada no navegador.
- O relatório de entradas abre no ciclo de faturamento atual (26 a 25, mês de
  fechamento), aceita ciclo anterior ou período personalizado e mostra o
  detalhado na ordem Modelo, Cor, Qtd, Data, Hora, Código, Descrição,
  Impressoras compatíveis, Fornecedor, Nota, Valor unit., Total, Obs.
- Os resumos por modelo e por fornecedor/nota somam quantidades e entradas;
  fornecedor, nota e valores são opcionais e as colunas só aparecem quando há
  dados ou quando marcadas.
- A impressão/PDF usa A4 paisagem no detalhado e retrato nos resumos, com pontos
  de cor e cabeçalho repetido; o CSV baixa com o período no nome, BOM UTF-8 e
  separador `;`.
- O histórico completo de entradas fica em `dados/entradas_toners.csv`, é
  append-only, não é público e inclui entradas de itens removidos; a migração das
  entradas antigas é idempotente e não altera saldos.
- O cabeçalho do card é editável pelo botão **Renomear**, o nome persiste em `titulos_grupos` e o
  subtítulo com os modelos continua automático; título vazio volta ao nome
  automático.
- A troca é detectada quando o nível anterior está abaixo de 95% e o novo chega
  a 99%/100%; a confirmação dá baixa de 1 unidade ou registra a troca sem baixa
  quando não há saldo.
- A previsão aparece a partir de 10%, com fonte e confiança, e não altera
  avisos, criticidade, saldos, baseline, pendências, cadastro ou quiosque.
- Está documentado como adicionar impressora, ajustar limites, atualizar e
  reiniciar (`GUIA_OPERACAO.md`).

## Contato

Dúvidas, sugestões e relatos de problema: abra uma issue no repositório do
GitHub. Para vulnerabilidades, siga `SECURITY.md`.
