"""Command line: de-team run "task" | de-team check-config | de-team sql "select ..." | de-team web"""

from __future__ import annotations

import json
import os

import typer

app = typer.Typer(add_completion=False, help="Data-engineering agent team (cross-provider review).")


@app.command("check-config")
def check_config(config: str = "config/agents.yaml", mock: bool = typer.Option(False, "--mock")):
    """Validate agents.yaml (cross-provider rule) and API keys."""
    from dotenv import load_dotenv

    from .config import ConfigError, load_config, provider_family

    load_dotenv(override=False)
    try:
        cfg = load_config(config, check_keys=not mock)
    except ConfigError as e:
        typer.secho(f"CONFIG ERROR: {e}", fg="red", err=True)
        raise typer.Exit(2) from None
    typer.echo(f"lead: {cfg.lead_model}")
    for a in cfg.agents.values():
        typer.echo(f"{a.name:14} author={a.model} [{provider_family(a.model)}]  "
                   f"reviewer={a.reviewer} [{provider_family(a.reviewer)}]")
    gate = "on" if (os.environ.get("TYPESAFE_API_KEY") or os.environ.get("JEV_API_KEY")) else "off"
    typer.secho(f"OK - cross-provider rule satisfied. Jev gate: {gate}", fg="green")


@app.command()
def run(task: str, config: str = "config/agents.yaml", mock: bool = typer.Option(False, "--mock"),
        yes: bool = typer.Option(False, "--yes", help="auto-approve destructive changes (careful)"),
        as_json: bool = typer.Option(False, "--json")):
    """Run the team on a task."""
    from .runtime import build_team, run_task

    _, graph = build_team(config, mock=True if mock else None)

    def approver(req: dict) -> bool:
        typer.secho(f"\n[{req.get('agent')}] wants to apply changes flagged as destructive:", fg="yellow")
        for d in req.get("destructive", []):
            typer.echo(f"  - {d}")
        return True if yes else typer.confirm("Approve?", default=False)

    out = run_task(graph, task, approver)
    if as_json:
        typer.echo(json.dumps(out, indent=2, ensure_ascii=False, default=str))
        return
    typer.secho(f"run {out['run_id']}  plan: {out['plan']}", bold=True)
    for line in out["log"]:
        typer.echo(f"  · {line}")
    for r in out["results"]:
        color = "green" if r["status"] == "accepted" else "red"
        typer.secho(f"{r['agent']}: {r['status']}", fg=color)
        for f in r.get("files", []) or []:
            typer.echo(f"    {f}")


@app.command()
def sql(query: str):
    """Run a read-only query against the configured DuckDB warehouse."""
    from .tools.sql import ReadOnlySQL

    db = os.environ.get("DE_TEAM_DUCKDB", "workspace/warehouse.duckdb")
    for row in ReadOnlySQL(db).query(query):
        typer.echo(row)


@app.command()
def web(host: str = "127.0.0.1", port: int = 8000):
    """Start the minimal web UI."""
    import uvicorn

    uvicorn.run("de_team.web:app", host=host, port=port)


if __name__ == "__main__":
    app()
