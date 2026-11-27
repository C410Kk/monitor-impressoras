# Segurança

## Escopo

O Monitor de Impressoras foi feito para uso **local**, em uma rede interna
autorizada. Ele consulta impressoras por SNMP v2c e HTTP de leitura, sem alterar
configurações dos equipamentos.

Não exponha o painel na internet. O servidor escuta em `127.0.0.1` e as APIs de
cadastro exigem Host local.

## Dados operacionais

Os arquivos em `app/dados/`, `app/impressoras.json` e `app/grupos_toners.json`
podem conter IPs, modelos, locais, níveis de toner e histórico de uso. Eles são
ignorados pelo Git e não devem ser publicados.

Antes de compartilhar logs, capturas de tela ou backups, remova ou substitua
esses dados por exemplos fictícios.

## Comunidade SNMP

O padrão é `public`. Se a rede usar outra comunidade, prefira uma variável de
ambiente por impressora (`comunidade_env`) em vez de gravar o valor no JSON.
SNMP v2c não cifra a comunidade; use uma VLAN interna e uma comunidade definida
pela equipe de rede.

## Relatar uma vulnerabilidade

Abra um relatório privado em **Security > Advisories** no repositório do GitHub.
Se essa opção não estiver disponível, entre em contato pelo canal indicado no
README do projeto.

Inclua:

- versão e sistema operacional;
- passos para reproduzir;
- impacto observado;
- trechos de log sem dados reais.

Não publique detalhes exploráveis em uma issue pública antes da correção.
