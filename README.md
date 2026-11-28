# data-eng-agent-team

> 🇧🇷 Português · [🇺🇸 English](README.en.md)

Um time de agentes de IA para **engenharia de dados** em que **todo trabalho é revisado por um modelo de outro provedor** antes de ser aceito, como num code review. Roda em qualquer PC: `git clone`, coloque suas chaves no `.env` e rode um comando.

- **LangGraph** controla o fluxo (líder → especialista → checagens → revisor → retrabalho → aprovação humana).
- **LiteLLM** permite usar Anthropic, OpenAI, Gemini, OpenRouter e Ollama (local), trocando só o `agents.yaml` ou o `.env`.
- **Revisão cruzada obrigatória**: o programa **não inicia** se o revisor de um agente for do mesmo provedor do autor (inclusive `openrouter/anthropic/...` conta como Anthropic).
- **Jev (TypeSafe)** opcional como segundo portão de qualidade, ativado só se houver `TYPESAFE_API_KEY`.

## Como funciona

```mermaid
flowchart TD
  U[Você: CLI ou Web] --> L[Líder: divide o pedido]
  L --> N{Próxima tarefa}
  N --> A[Especialista autor]
  A --> C[Checagens determinísticas: sintaxe Python/SQL/YAML, segredos, ações destrutivas]
  C -- falhou --> RW[Retrabalho com feedback]
  C -- ok --> R[Revisor de OUTRO provedor + Jev opcional]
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
| data_quality | testes e qualidade de dados | `gemini/gemini-pro-latest` | `anthropic/claude-opus-5-5` |
| orchestration | DAGs Airflow / assets Dagster | `gemini/gemini-pro-latest` | `anthropic/claude-opus-5-5` |
| cloud_infra | Terraform, Docker, cloud | `anthropic/claude-sonnet-5-5` | `openai/gpt-6.2-sol` |
| docs | README, dicionário de dados, runbooks | `gemini/gemini-pro-latest` | `anthropic/claude-sonnet-5-5` |

Por que Claude revisa a maioria: no estudo [arXiv 2607.21656](https://arxiv.org/html/2607.21656), Claude revisando rascunhos do GPT subiu a taxa de acerto de 71,6% para 89,7%, enquanto GPT revisando Claude caiu de 91,4% para 82,8%. É um estudo pequeno (116 tarefas), então meça nas suas tarefas e ajuste. Qualquer modelo pode ser trocado por variável de ambiente (ex.: `ETL_MODEL=openrouter/deepseek/deepseek-v4-pro`).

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

## Jev (opcional)

Se `TYPESAFE_API_KEY` estiver no `.env`, depois que o revisor aprova, o Jev responde duas perguntas sim/não (`completes_task`, `safe_to_apply`). Se alguma ficar abaixo de `JEV_MIN_PASS` (padrão 0,7), o trabalho volta para retrabalho. A integração segue a documentação oficial (`POST https://api.typesafe.ai/v1/systemone`, perguntas do tipo `noul`). O Jev não escreve nem planeja, só decide. Se a API dele cair, o trabalho segue com a aprovação do revisor e o erro fica registrado.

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
- Os nomes de modelos padrão existem no catálogo do LiteLLM em nov/2026, mas mudam rápido: ajuste no `.env`.

Licença MIT.

## CI

O workflow do GitHub Actions está em `ci/github-actions-ci.yml` (testes em Python 3.11–3.13, ruff, teste rápido da CLI e build do Docker). Para ativar: `mkdir -p .github/workflows && git mv ci/github-actions-ci.yml .github/workflows/ci.yml && git commit -m "ci: enable" && git push`. Ele não veio ativado porque a chave usada para criar o repo não tinha permissão `workflow`.
