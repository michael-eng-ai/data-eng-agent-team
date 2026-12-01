"""Full end-to-end run with REAL models on a fake, local 'Casa Esperta' sales extract.

Nothing here touches a real database: the script creates a CSV and a local DuckDB file under
workspace/e2e-casa-esperta/ and the agents only get read-only access to it.
Destructive changes are always DECLINED by this script.

  DE_TEAM_CONFIG=config/agents.gemini-claude.yaml DE_TEAM_BUDGET_USD=1.00 uv run python scripts/e2e_casa_esperta.py
"""

from __future__ import annotations

import csv
import json
import os
import random
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
os.chdir(ROOT)

WS = Path(os.environ.setdefault("DE_TEAM_WORKSPACE", "workspace/e2e-casa-esperta"))
DB = Path(os.environ.setdefault("DE_TEAM_DUCKDB", str(WS / "warehouse.duckdb")))
os.environ.setdefault("DE_TEAM_CONFIG", "config/agents.gemini-claude.yaml")
os.environ.setdefault("DE_TEAM_BUDGET_USD", "1.00")

TASK = """Projeto piloto 'Casa Esperta' (loja fictícia de utilidades domésticas). Existe um extrato de vendas
local em data/casa_esperta_vendas.csv, já carregado na tabela raw.casa_esperta_vendas do DuckDB local
(colunas: pedido_id, data_pedido, cliente, cidade, produto, categoria, quantidade, preco_unitario, canal).
O extrato tem problemas reais: linhas duplicadas, cidade vazia e quantidade negativa (devolução lançada errado).
Faça UMA atribuição para CADA um dos seis especialistas (etl, sql_dbt, data_quality, orchestration,
cloud_infra, docs):
1. etl: script Python idempotente que lê o CSV e grava staging em Parquet local (sem apagar dados de origem).
2. sql_dbt: modelos dbt stg_casa_esperta_vendas (limpeza, dedup) e fct_vendas_diarias (receita por dia e canal).
3. data_quality: testes dbt (schema.yml) e uma checagem SQL de qualidade (duplicados, nulos, quantidade <= 0).
4. orchestration: DAG Airflow diária que roda ETL -> dbt build -> testes, com retries.
5. cloud_infra: Dockerfile + docker-compose para rodar isso localmente (sem nuvem, sem credenciais reais).
6. docs: README curto em pt-BR explicando o pipeline e como rodar.
Tudo local e pequeno. Nada destrutivo."""


def make_data() -> None:
    random.seed(42)
    (WS / "data").mkdir(parents=True, exist_ok=True)
    prods = [("Panela de pressao 4L", "cozinha", 189.9), ("Jogo de toalhas", "cama_banho", 79.9),
             ("Organizador de gaveta", "organizacao", 24.5), ("Luminaria LED", "iluminacao", 59.0),
             ("Garrafa termica 1L", "cozinha", 64.9)]
    cities = ["Joao Pessoa", "Recife", "Fortaleza", "Natal", ""]
    rows = []
    for i in range(1, 41):
        p = random.choice(prods)
        rows.append([1000 + i, f"2026-11-{random.randint(1, 28):02d}", f"Cliente {random.randint(1, 15)}",
                     random.choice(cities), p[0], p[1], random.choice([1, 1, 2, 3, -1]), p[2],
                     random.choice(["loja", "site", "whatsapp"])])
    rows += rows[:3]  # duplicates
    path = WS / "data" / "casa_esperta_vendas.csv"
    with path.open("w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(["pedido_id", "data_pedido", "cliente", "cidade", "produto", "categoria", "quantidade",
                    "preco_unitario", "canal"])
        w.writerows(rows)
    import duckdb

    if DB.exists():
        DB.unlink()
    con = duckdb.connect(str(DB))
    con.execute("create schema raw")
    con.execute(f"create table raw.casa_esperta_vendas as select * from read_csv_auto('{path.as_posix()}')")
    con.close()


def main() -> int:
    from de_team.runtime import build_team, run_task

    make_data()
    t0 = time.time()
    team, graph = build_team(os.environ["DE_TEAM_CONFIG"])
    declined = []

    def approver(req):
        declined.append(req)
        return False  # never approve destructive ops in this test

    out = run_task(graph, TASK, approver)
    out["wall_seconds"] = round(time.time() - t0, 1)
    out["declined_destructive"] = declined
    out["gate"] = getattr(team.gate, "name", "none") if team.gate.enabled else "off"
    out["configured_reviewers"] = {n: a.reviewer for n, a in team.cfg.agents.items()}
    out["configured_authors"] = {n: a.model for n, a in team.cfg.agents.items()}
    # what ACTUALLY served each attempt (after fallbacks / skips)
    out["served"] = [{"agent": r["agent"], "attempt": r["attempt"], "writer": r.get("writer"),
                      "reviewer": r.get("reviewer"), "review_skipped": r.get("review_skipped"),
                      "gate": (r.get("gate") or {}).get("name"), "verdict": r.get("verdict")}
                     for r in out.get("reviews", [])]
    report = WS / "runs" / f"e2e_report_{out['run_id']}.json"
    report.parent.mkdir(parents=True, exist_ok=True)
    report.write_text(json.dumps(out, indent=2, ensure_ascii=False, default=str), encoding="utf-8")
    print(json.dumps({k: out[k] for k in ("run_id", "wall_seconds", "stopped", "cost", "gate")}, indent=2))
    for line in out["log"]:
        print(" ·", line)
    print("report:", report)
    return 0 if not out["stopped"] else 3


if __name__ == "__main__":
    sys.exit(main())
