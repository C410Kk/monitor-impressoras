# Exemplos fictícios

Esta pasta contém dados de demonstração. Nenhum nome, IP, modelo, setor ou
contador pertence a uma empresa real.

| Arquivo | Para que serve |
|---|---|
| `estado.exemplo.json` | Estado sintético de seis impressoras, usado para pré-visualizar cards, detalhes, previsão de toner e a aba **Impressoras**. |
| `estoque.exemplo.json` | Estoque sintético com cinco itens, modelo do toner e um histórico de entradas por ciclo, com fornecedor/nota/valores opcionais. |

Os modelos de impressora e os grupos de toner também têm exemplos:

- `app/impressoras.exemplo.json`
- `app/grupos_toners.exemplo.json`

## Como usar

1. Copie `app/impressoras.exemplo.json` para `app/impressoras.json`.
2. Copie `app/grupos_toners.exemplo.json` para `app/grupos_toners.json`.
3. Rode `app/iniciar.bat` ou `python app/monitor.py`.

O monitor vai criar a pasta `app/dados/` e coletar os IPs fictícios. Como eles
não existem na sua rede, as impressoras aparecerão como **sem resposta**. Isso é
esperado: os exemplos servem para conhecer a interface e o formato dos arquivos.

Para ver a interface com dados preenchidos, use as capturas em `docs/img/` ou
siga o roteiro abaixo em um ambiente de teste:

1. pare o monitor;
2. copie `exemplos/estado.exemplo.json` para `app/dados/estado.json`;
3. abra `app/index.html` por um servidor estático local (por exemplo,
   `python -m http.server 8111` dentro de `app/`);
4. acesse `http://127.0.0.1:8111/`.

Nesse modo de pré-visualização, a aba **Estoque de toners** não tem API e fica
vazia; para testá-la, use o monitor normal com `exemplos/estoque.exemplo.json`
copiado para `app/dados/estoque_toners.json`.

Nunca copie estes exemplos para um ambiente de produção esperando dados reais.
