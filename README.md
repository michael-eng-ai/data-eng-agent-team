# data-eng-agent-team

> 🇧🇷 Português · [🇺🇸 English](README.en.md)

Um time de agentes de IA para **engenharia de dados** em que **todo trabalho é revisado por um modelo de outro provedor** antes de ser aceito, como num code review. Roda em qualquer PC: `git clone`, coloque suas chaves no `.env` e rode um comando.

- **LangGraph** controla o fluxo (líder → especialista → checagens → revisor → retrabalho → aprovação humana).
- **LiteLLM** permite usar Anthropic, OpenAI, Gemini, OpenRouter e Ollama (local), trocando só o `agents.yaml` ou o `.env`.
- **Revisão cruzada obrigatória**: o programa **não inicia** se o revisor de um agente for do mesmo provedor do autor (inclusive `openrouter/anthropic/...` conta como Anthropic).
- **Segundo portão de qualidade**: o **Gemini Decision 1** (grátis no free tier da chave Gemini) responde perguntas de sim/não depois que o revisor aprova. O **Jev (TypeSafe)** continua opcional.
- **Log de custo**: cada chamada de modelo e de portão vai para `workspace/runs/costs.jsonl`.

## Como funciona

```mermaid
flowchart TD
  U[Você: CLI ou Web] --> L[Líder: divide o pedido]
  L --> N{Próxima tarefa}
  N --> A[Especialista autor]
  A --> C[Checagens determinísticas: sintaxe Python/SQL/YAML, segredos, ações destrutivas]
  C -- falhou --> RW[Retrabalho com feedback]
  C -- ok --> R[Revisor de OUTRO provedor + Gemini Decision 1 / Jev]
  R -- pediu mudanças --> RW
  RW -- até 2x --> A
  RW -. estourou limite .-> X[Rejeitado, nada é gravado]
  R -- aprovado --> H{Destrutivo?}
  H -- sim --> HA[Aprovação humana]
  H -- não --> AP[Grava no workspace + commit em agents/RUN_ID]
  HA -- sim --> AP
  HA -- não --> D[Recusado]
  AP --> N
  X --> N
  D --> N
  N -- acabou --> F[Relatório]
```

## Time e pares padrão (autor → revisor)

| Agente | Função | Autor | Revisor |
|---|---|---|---|
| lead | divide o pedido e roteia | `anthropic/claude-sonnet-5-5` | — |
| etl | pipelines de ingestão/ETL em Python | `openai/gpt-6.2-sol` | `anthropic/claude-opus-5-5` |
| sql_dbt | SQL e modelos dbt | `openai/gpt-6.2-sol` | `anthropic/claude-opus-5-5` |
| data_quality | testes e qualidade de dados | `gemini/gemini-4-hydrogen` | `anthropic/claude-opus-5-5` |
| orchestration | DAGs Airflow / assets Dagster | `gemini/gemini-4-hydrogen` | `anthropic/claude-opus-5-5` |
| cloud_infra | Terraform, Docker, cloud | `anthropic/claude-sonnet-5-5` | `openai/gpt-6.2-sol` |
| docs | README, dicionário de dados, runbooks | `gemini/gemini-4-hydrogen` | `anthropic/claude-sonnet-5-5` |

Por que Claude revisa a maioria: no estudo [arXiv 2607.21656](https://arxiv.org/html/2607.21656), Claude revisando rascunhos do GPT subiu a taxa de acerto de 71,6% para 89,7%, enquanto GPT revisando Claude caiu de 91,4% para 82,8%. É um estudo pequeno (116 tarefas), então meça nas suas tarefas e ajuste. Qualquer modelo pode ser trocado por variável de ambiente (ex.: `ETL_MODEL=openrouter/deepseek/deepseek-v4-pro`).

Os escritores Gemini começam pelo modelo mais novo com free tier, o `gemini-4-hydrogen`. Se ele falhar (429/503/timeout), o time passa na hora para o `gemini-3.8-flash`, e se esse também falhar, para o **Claude `claude-haiku-5-5`** (`GEMINI_FALLBACKS`). Não há fallback para os modelos flash-lite. Não use argon/neon/carbon: não têm free tier.

**Revisão continua cruzada mesmo no fallback:** se um trabalho acabou escrito pelo Claude e o revisor configurado também é Claude, o revisor vira o `gemini-4-hydrogen` (que cai para o `gemini-3.8-flash`). Se os dois Gemini falharem, a revisão é **pulada** (nunca revisão pelo mesmo fabricante), o motivo fica registrado e só o portão Decision 1 pode aprovar. Sem revisor e sem portão, o trabalho não é aceito.

`GEMINI_FREE_TIER=1` (chave sem faturamento): as chamadas Gemini contam US$ 0 no log e no teto de gasto, e o preço de tabela fica guardado em `list_cost_usd`. Os modelos Pro precisam de faturamento ativo. Regra do projeto: mesmo entre os modelos baratos, use sempre o **mais novo** de cada fabricante; No Claude, o fallback barato é o `claude-haiku-5-5` (`ANTHROPIC_FALLBACKS`).

**Fallback do portão (nunca some em silêncio):** o Decision 1 roda primeiro. Se ele falhar (timeout, 5xx, 429, autenticação ou resposta ilegível), o time tenta o Jev (se houver `TYPESAFE_API_KEY`) e depois o Claude `claude-haiku-5-5` (`GATE_FALLBACK_MODEL`), com as MESMAS perguntas, resposta só em JSON (`{id: {"p": 0-1}}`) e o mesmo `GATE_MIN_PASS`. Essa chamada aparece no log como `gate=claude_fallback`, com tokens e custo reais e `calibrated=false` (a probabilidade de um LLM não é calibrada como a de um modelo de decisão). Se o escritor também acabou no Claude, o portão roda mesmo assim, marcado `independent=false`. Um portão que falhou nunca conta como aprovação: se todos falharem, o trabalho volta para retrabalho. As tentativas que falharam ficam no `costs.jsonl` com custo US$ 0 e o erro.

**Teto de gasto:** `DE_TEAM_BUDGET_USD` (padrão no `.env.example`: 1,00). Antes de cada chamada, o time projeta o pior caso (prompt + máximo de tokens de saída) e para se o total passar do teto. O resultado diz `stopped: budget`.

**Só tem chave Gemini + Anthropic (sem OpenAI)?** Use o perfil `config/agents.gemini-claude.yaml`: todos os escritores são Gemini (do mais novo para o mais antigo) e todos os revisores são Claude.

```bash
DE_TEAM_CONFIG=config/agents.gemini-claude.yaml uv run de-team run "tarefa"
```

## Início rápido

### Opção 1: Docker (qualquer PC com Docker)

```bash
git clone https://github.com/michael-eng-ai/data-eng-agent-team.git
cd data-eng-agent-team
cp .env.example .env        # coloque suas chaves
docker compose up --build   # abre http://localhost:8000
```

### Opção 2: uv (sem Docker)

```bash
git clone https://github.com/michael-eng-ai/data-eng-agent-team.git
cd data-eng-agent-team
cp .env.example .env
uv sync                     # ou: uv sync --extra dbt   (instala dbt-core + dbt-duckdb)
uv run de-team check-config
uv run de-team run "crie um modelo dbt de receita por cliente a partir de raw.orders"
uv run de-team web          # http://127.0.0.1:8000
```

### Sem nenhuma chave (demonstração)

```bash
uv run de-team run --mock "crie uma DAG Airflow diária"
```

## Comandos

| Comando | O que faz |
|---|---|
| `de-team check-config` | valida o `agents.yaml`, a regra de provedores diferentes e as chaves |
| `de-team run "tarefa"` | roda o time; pergunta antes de aplicar algo destrutivo (`--yes` aprova automaticamente, `--json` para saída em JSON) |
| `de-team sql "select ..."` | consulta só de leitura no DuckDB do workspace |
| `de-team web` | interface web mínima |

## Ferramentas e segurança

- **SQL só de leitura**: o sqlglot só aceita SELECT/DESCRIBE, e o DuckDB é aberto em `read_only`.
- **dbt**: `parse`, `compile`, `ls` e `docs` são livres. `run`, `build`, `seed`, `snapshot` e `test` exigem aprovação.
- **Python sandbox**: subprocesso com timeout, limites de CPU, memória e arquivo, e **sem as chaves de API no ambiente**. O isolamento de verdade vem do container (usuário sem root).
- **Arquivos**: os agentes só escrevem dentro de `workspace/`. Caminhos absolutos, `..` e `.git` são bloqueados.
- **Git**: commits só em branches `agents/<run_id>`, nunca na `main`, e nunca há push.
- **Ações destrutivas** (DROP/DELETE/TRUNCATE, `terraform apply`, `dbt run`...): exigem aprovação humana. Comandos propostos **não são executados**; vão para um `RUNBOOK_*.md` para você rodar.
- **Segredos**: chaves no código gerado são reprovadas. O `.env` está no `.gitignore`.
- A interface web não tem login: o compose só expõe em `127.0.0.1`.

## Segundo portão de qualidade (Gemini Decision 1 / Jev)

Depois que o revisor de outro provedor aprova, um modelo de decisão responde perguntas tipadas sobre o trabalho, cada uma com uma probabilidade de 0 a 1:

- `completes_task`: o trabalho cumpre a tarefa?
- `safe_to_apply`: é seguro aplicar (sem apagar dados por engano e sem segredos no código)?
- `schema_ok`: as tabelas e colunas usadas existem no schema do warehouse?
- `no_destructive_unapproved`: nenhuma operação destrutiva roda sem aprovação humana?

Se alguma ficar abaixo de `GATE_MIN_PASS` (padrão 0,7; `JEV_MIN_PASS` também é aceito), o trabalho volta para retrabalho.

| `QUALITY_GATE` | Comportamento |
|---|---|
| `auto` (padrão) | Gemini Decision 1 se houver `GEMINI_API_KEY`; senão Jev se houver `TYPESAFE_API_KEY`; senão nenhum |
| `gemini_decision` | só Gemini Decision 1 |
| `jev` | só Jev |
| `both` | os dois precisam passar |
| `none` | desligado |

- **Gemini Decision 1**: `POST https://generativelanguage.googleapis.com/v1beta/decisions` (API em beta), modelo `gemini-decision-1`, com a chave no header `x-goog-api-key` para ela nunca aparecer em URL ou log. O free tier é gratuito, mas o Google pode usar os dados do free tier para melhorar produtos. No tier pago custa US$ 0,10 por 1M tokens de entrada, e a saída é sempre 0 token. Ajuste `GEMINI_DECISION_PRICE_PER_M=0.10` se usar o tier pago.
- **Jev (TypeSafe)**: opcional, `POST https://api.typesafe.ai/v1/systemone` com perguntas `noul`.
- Modelos de decisão **não escrevem nem extraem texto**: só decidem. Se a API do portão falhar, vale a aprovação do revisor e o erro fica registrado.
- **Futuro, não implementado**: modelos como Liquid d1.2 / d1.2-ultra conseguem *ler* valores do texto (com trechos), o que o Decision 1 não faz. Poderiam entrar como extrator.

## Custo

Cada chamada (escritores, revisores, líder e portão) é gravada em `workspace/runs/costs.jsonl`, com modelo, tokens e custo estimado pelo preço de tabela do LiteLLM. No free tier o custo real é zero. Para o Decision 1, o custo usa `GEMINI_DECISION_PRICE_PER_M`. O `de-team run` mostra o total no final.

Teste real rápido (gasta poucos tokens, só usa as chaves que existirem e nunca imprime as chaves):

```bash
uv run python scripts/smoke.py
```

## Configuração

- `config/agents.yaml`: papéis, modelos e `max_rework` (padrão 2). `${VAR:-padrão}` lê do `.env`.
- Ollama: use `model: ollama/llama3.1` e `OLLAMA_BASE_URL` (no Docker: `http://host.docker.internal:11434`).
- Um provedor só? A checagem vai falhar de propósito. Use o OpenRouter para ter outro fornecedor com uma única chave (ex.: revisor `openrouter/deepseek/deepseek-v4-pro`).

## Testes

```bash
uv run pytest -q      # LLMs simulados, não gasta tokens
uv run ruff check src tests
```

## Limitações honestas

- Revisão por outro modelo é um sinal útil, não uma prova. Testes e checagens determinísticas valem mais.
- Os especialistas geram arquivos; eles não têm um loop de ferramentas livre (de propósito, por segurança).
- Os nomes de modelos padrão existem no catálogo do LiteLLM em dez/2026, mas mudam rápido: ajuste no `.env`.
- Parâmetros que um modelo não aceita (ex.: `temperature` no Gemini 3.5 e no Claude 5.5) são descartados automaticamente.

Licença MIT.

## CI

O workflow do GitHub Actions está em `ci/github-actions-ci.yml` (testes em Python 3.11–3.13, ruff, teste rápido da CLI e build do Docker). Para ativar: `mkdir -p .github/workflows && git mv ci/github-actions-ci.yml .github/workflows/ci.yml && git commit -m "ci: enable" && git push`. Ele não veio ativado porque a chave usada para criar o repo não tinha permissão `workflow`.
