# ContaCerta

Aplicação web para controlar contas, assinaturas e vencimentos pessoais.
**Projeto acadêmico, local e de usuário único.** Marcar uma conta como paga apenas registra a informação no aplicativo: o sistema não acessa bancos nem movimenta dinheiro.

- **Backend:** Python 3.11+, FastAPI, Pydantic, SQLite (`sqlite3` da biblioteca padrão)
- **Frontend:** HTML, CSS e JavaScript puros (servidos pelo próprio FastAPI, em uma única URL)
- **Testes:** `unittest`/`pytest`

## Contexto acadêmico: projeto Simula & Simplifica

Este projeto foi desenvolvido para o **Simula & Simplifica**, um projeto interno da **Faculdade Anhanguera**, que também reúne alunos de outras faculdades de todo o Brasil.

**Resultados nas etapas (com esta versão do app):**

| Etapa | Foco | Colocação |
|---|---|---|
| 1ª etapa | Inicialização do projeto e apresentação da ideia do app | **1º lugar** |
| 2ª etapa | Início da conclusão do projeto | **4º lugar** |

## Desenvolvido com o auxílio de Inteligência Artificial

O ContaCerta foi **realizado com o auxílio de IA**. Isso é intencional: a proposta do Simula & Simplifica é aperfeiçoar o uso da IA no mercado de trabalho e ajudar na evolução dos alunos na utilização **correta e consciente** da IA para automações e aplicativos.

Na prática, a IA foi usada como assistente de programação. Ela gerou código a partir de requisitos definidos por mim (tecnologias, regras de negócio, segurança e testes). Eu revisei o resultado, rodei o projeto, corrigi problemas e validei com testes automatizados.

## Instalação e execução

Windows (PowerShell):

```powershell
python -m venv .venv
.venv\Scripts\Activate.ps1
pip install -r requirements.txt
python -m app
```

Linux/macOS:

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
python -m app
```

Abra <http://127.0.0.1:8000>. (Equivalente: `uvicorn app.main:app --host 127.0.0.1 --port 8000`.)
O banco é criado automaticamente em `data/contacerta.db` na primeira execução.

## Publicar no GitHub com segurança

Veja **[SEGURANCA_GIT.md](SEGURANCA_GIT.md)**. Resumo: `.gitignore` e `.env.example` prontos, verificador de segredos
(`scripts/check_secrets.py`) e hook de pre-commit (`python scripts/install_git_hooks.py`).

## Testes

```bash
pip install -r requirements-dev.txt
pytest                                                           # tudo: regras, segurança estática e API
python -m unittest discover -s tests -v                          # sem FastAPI: regras + segurança estática
node tests/frontend_dom_check.js                                 # opcional (Node): XSS com dados hostis, sem navegador
```

- `tests/test_services.py`: regras de negócio, transações, restrições do banco, injeção de SQL.
- `tests/test_frontend_security.py`: falha se alguém reintroduzir `innerHTML`, `eval`, estilo/script inline, recurso externo, SQL montado por texto ou segredo no código.
- `tests/test_api.py`: endpoints, validação, cabeçalhos, limites, erros sem vazamento (exige FastAPI e httpx).

## Estrutura

```text
contacerta/
├── app/
│   ├── main.py        # endpoints, tratamento de erros, montagem da aplicação
│   ├── schemas.py     # validação (Pydantic) e formato das respostas
│   ├── services.py    # regras de negócio: dinheiro, recorrência, pagamento, dashboard, CSV, backup
│   ├── database.py    # esquema SQLite, consultas parametrizadas, transações
│   ├── security.py    # limite de requisições, tamanho de corpo, origem, cabeçalhos
│   ├── config.py, constants.py, errors.py
│   └── static/        # index.html, styles.css, app.js
├── tests/             # test_services.py (unittest) e test_api.py (pytest)
├── requirements.txt, requirements-dev.txt, pytest.ini, .gitignore
```

## API

Erros seguem sempre o formato `{"error": {"code", "message", "details"?}}`. Valores monetários trafegam em reais (`109.90`) e são gravados como centavos inteiros.

| Método e rota | Descrição |
|---|---|
| `GET /api/health` | Verifica aplicação e banco |
| `GET /api/contas?mes=AAAA-MM&status=&categoria=&q=&limit=&offset=` | Lista contas (`status`: `pending` = a vencer, `overdue`, `paid`) |
| `POST /api/contas` | Cadastra (201) |
| `GET/PUT/DELETE /api/contas/{id}` | Consulta, edita, exclui |
| `POST /api/contas/{id}/pagar` | Registra pagamento no app e gera a próxima ocorrência (409 se já paga) |
| `GET /api/dashboard/resumo?mes=AAAA-MM` | Totais, contagens, métricas, categorias, 6 meses, próximos vencimentos |
| `GET /api/relatorios/csv?mes=AAAA-MM` | CSV (UTF-8 com BOM, separador `;`, decimal com vírgula) |
| `GET /api/backup` / `POST /api/backup` | Exporta / importa JSON (importar exige `"confirm_replace": true`) |

Exemplo:

```bash
curl -X POST http://127.0.0.1:8000/api/contas -H "Content-Type: application/json" \
  -d '{"name":"Internet","amount":109.90,"category":"Serviços","due_date":"2026-11-10","recurrence":"monthly"}'
```

Códigos: `201` criação, `404` inexistente, `409` conflito, `413` corpo grande, `422` dados inválidos, `429` limite excedido, `500` falha inesperada (mensagem genérica).

## Regras de negócio

- **Status:** só `pending` e `paid` são gravados. `overdue` (vencida) é calculado: pendente com vencimento anterior a hoje.
- **Dashboard:** contas agrupadas pelo mês de vencimento. *Em aberto* = não pagas (inclui vencidas); *vencido* = parte do aberto com data passada; *taxa de pagas* = pagas ÷ contas do mês; *valor médio* = total do mês ÷ nº de contas.
- **Recorrência:** a próxima data parte do vencimento original e do `recurrence_day` (dia-âncora), limitada ao último dia do mês: 31/jan → 28 ou 29/fev → 31/mar, sem “deriva”. Anual de 29/fev cai em 28/fev nos anos comuns.
- **Pagamento atrasado:** os ciclos já passados são pulados; a próxima ocorrência é a primeira com data **≥ hoje** (ex.: mensal vencida em 10/06, paga em 15/10 → próxima em 10/11).
- **Sem duplicação:** `UPDATE ... WHERE status='pending'` + índice único em `origin_id`; pagar de novo retorna 409. Pagamento e criação da próxima ocorrência ocorrem na mesma transação (tudo ou nada). Contas pagas nunca são apagadas.
- **IDs:** UUID v4.

## Segurança

### As seis medidas e onde estão

| # | Medida | Implementação | Prova (teste) |
|---|---|---|---|
| 1 | **Validação rigorosa no backend** | `schemas.py`: `Decimal` > 0 com 2 casas e teto, enums de categoria/recorrência, datas reais (31/02 é rejeitado) entre 2000 e 2100, tamanhos máximos, `extra="forbid"`, sem caracteres de controle. O valor vira **centavos inteiros** (`decimal_to_cents`, com guarda `0 < c ≤ máx.`) e o banco repete a regra com `CHECK`. Entrada inválida → 422 antes de qualquer regra de negócio | `test_api` (valores/categorias/datas inválidos), `test_services` (centavos, CHECK) |
| 2 | **Sem injeção de SQL** | `database.py`: só consultas parametrizadas (`:nome`), fragmentos de SQL fixos, `LIKE` com escape de `%`/`_`. **Defesa extra:** as conexões das requisições têm um *authorizer* do SQLite que só permite SELECT/INSERT/UPDATE/DELETE e transações — `DROP`, `CREATE`, `ALTER`, `ATTACH` e `PRAGMA` são negados | `test_sql_injection...`, `test_conexao_restrita...`, `test_sql_nunca_e_montado...` |
| 3 | **Sem XSS** | `app.js` **não usa `innerHTML`** em lugar nenhum: todo elemento é criado com `createElement` e todo texto entra por `textContent`/`createTextNode`; atributos têm nomes fixos; classes de status e cores vêm de listas fixas. CSP `script-src 'self'; style-src 'self'` (sem `unsafe-inline` nem `unsafe-eval`), sem script/estilo/evento inline no HTML | `test_frontend_security` (varredura estática), `frontend_dom_check.js` (payload `<img onerror>` vira texto) |
| 4 | **Transações ACID** | `BEGIN IMMEDIATE … COMMIT`; qualquer exceção faz `ROLLBACK`. Pagar + gerar a próxima ocorrência ocorrem na mesma transação; `UPDATE … WHERE status='pending'` e índice único em `origin_id` impedem duplicação e corridas | `test_transacao_tudo_ou_nada`, `test_pagar_duas_vezes...`, `test_indice_unico...` |
| 5 | **Privacidade e `.gitignore`** | Ignora `.venv/`, `__pycache__/`, `data/`, `*.db` (+ `-wal`/`-shm`), `.env*`, backups e CSVs exportados. O app nunca pede credenciais bancárias nem usa chaves de API | `test_gitignore_cobre...`, `test_nenhum_segredo...` |
| 6 | **Erros seguros** | Tratadores em `main.py` devolvem JSON limpo `{"error": {...}}`; 500 sempre genérico (detalhes só no log do servidor); erros de validação não repetem o valor enviado; códigos 200/201/404/409/413/422/429/500 | `test_erro_inesperado...`, `test_erro_de_banco...`, `test_erro_de_validacao_nao_ecoa_entrada` |

### Camadas adicionais

| Risco | Proteção |
|---|---|
| Abuso/DoS | Limite por IP (janela de 60 s): leitura 240, escrita 60, backup/CSV 10 → 429 com `Retry-After`; corpo ≤ 3 MB; máx. 5000 contas; `limit` ≤ 1000 |
| CSRF / DNS rebinding | Verificação de `Origin`/`Sec-Fetch-Site` em escritas; `TrustedHost` (só `localhost` e `127.0.0.1`); sem CORS |
| Mass assignment | Status e IDs não são aceitos no cadastro/edição; pagamento só por `/pagar` |
| Planilhas | Células do CSV iniciadas por `=`, `+`, `-`, `@` recebem `'` (anti-injeção de fórmulas) |
| Cabeçalhos | CSP estrita, `X-Frame-Options: DENY`, `nosniff`, `Referrer-Policy: no-referrer`, `Cache-Control: no-store` na API |
| Backup | Importação valida cada conta, exige `confirm_replace: true` e roda em uma única transação (tudo ou nada) |

Nota: não se “bloqueiam comandos” com lista de palavras proibidas (é contornável e quebraria dados legítimos). A proteção vem de parametrização, validação por lista permitida, escape/`textContent`, permissões mínimas no banco e limites. O app não executa comandos do sistema.

Variáveis opcionais: `CONTACERTA_DB`, `CONTACERTA_RATE_READ/WRITE/HEAVY`, `CONTACERTA_MAX_BODY`, `CONTACERTA_MAX_ACCOUNTS`, `CONTACERTA_ALLOWED_HOSTS`, `CONTACERTA_ENABLE_DOCS=1` (habilita `/docs`; desligado por padrão).

## Limitações

- Protótipo local de usuário único: **sem autenticação** e **não pronto para a internet**. Para publicar seriam necessários HTTPS, login, proxy reverso configurado e limite de taxa por usuário.
- O limitador usa o IP da conexão e fica em memória (zera ao reiniciar); atrás de proxy todos pareceriam o mesmo IP.
- Alertas só aparecem com o app aberto; e-mail e notificações do sistema são recursos futuros.
- Não é possível reabrir uma conta paga por engano (edite/exclua a conta ou a ocorrência gerada).
- Fontes (DM Sans/Manrope) não são carregadas da internet; sem elas, usa-se a fonte do sistema. Para usá-las, hospede-as em `app/static/`.
- Backup JSON e dados: guarde `data/contacerta.db` e os backups em local seguro; ambos contêm seus dados financeiros.

## Melhorias futuras

- Sistema de login com e-mail.
- Notificações por e-mail e WhatsApp.
- Aperfeiçoamento do dashboard e do front-end.
