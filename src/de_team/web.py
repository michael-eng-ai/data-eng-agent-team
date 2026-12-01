"""Minimal web UI. No auth: bind to localhost (docker-compose maps 127.0.0.1 only)."""

from __future__ import annotations

from functools import lru_cache

from fastapi import FastAPI, HTTPException
from fastapi.responses import HTMLResponse
from langgraph.types import Command
from pydantic import BaseModel

from .graph import new_run
from .runtime import build_team, pending_interrupt

app = FastAPI(title="de-team")


@lru_cache(maxsize=1)
def _graph():
    import os

    return build_team(os.environ.get("DE_TEAM_CONFIG", "config/agents.yaml"))[1]


class RunIn(BaseModel):
    task: str


class ApproveIn(BaseModel):
    thread_id: str
    approve: bool


def _view(graph, config):
    req = pending_interrupt(graph, config)
    v = graph.get_state(config).values
    return {"thread_id": config["configurable"]["thread_id"], "pending_approval": req,
            "plan": v.get("plan"), "results": v.get("results", []), "log": v.get("log", [])}


@app.get("/healthz")
def healthz():
    return {"ok": True}


@app.post("/api/run")
def api_run(body: RunIn):
    graph = _graph()
    state, config = new_run(body.task)
    graph.invoke(state, config)
    return _view(graph, config)


@app.post("/api/approve")
def api_approve(body: ApproveIn):
    graph = _graph()
    config = {"configurable": {"thread_id": body.thread_id}, "recursion_limit": 200}
    if pending_interrupt(graph, config) is None:
        raise HTTPException(404, "nothing pending for this thread")
    graph.invoke(Command(resume={"approve": body.approve}), config)
    return _view(graph, config)


PAGE = """<!doctype html><html><head><meta charset=utf-8><title>de-team</title>
<style>body{font-family:system-ui;max-width:900px;margin:2rem auto;padding:0 1rem}
textarea{width:100%;height:6rem}pre{background:#f4f4f4;padding:1rem;white-space:pre-wrap}
button{padding:.5rem 1rem;margin:.3rem}</style></head><body>
<h1>Data-eng agent team</h1>
<p>Each specialist's work is checked deterministically, then reviewed by a model from a different provider.</p>
<textarea id=t placeholder="Ex.: crie um modelo dbt de receita por cliente a partir de raw.orders"></textarea>
<button onclick=run()>Run</button><div id=ap></div><pre id=out></pre>
<script>
let tid=null;
function show(d){tid=d.thread_id;document.getElementById('out').textContent=JSON.stringify(d,null,2);
 const ap=document.getElementById('ap');ap.innerHTML='';
 if(d.pending_approval){ap.innerHTML='<b>Destructive change needs approval:</b> '+
  JSON.stringify(d.pending_approval.destructive)+
  '<br><button onclick="approve(true)">Approve</button><button onclick="approve(false)">Reject</button>';}}
async function run(){document.getElementById('out').textContent='running...';
 const r=await fetch('/api/run',{method:'POST',headers:{'Content-Type':'application/json'},
 body:JSON.stringify({task:document.getElementById('t').value})});show(await r.json());}
async function approve(a){const r=await fetch('/api/approve',{method:'POST',
 headers:{'Content-Type':'application/json'},body:JSON.stringify({thread_id:tid,approve:a})});show(await r.json());}
</script></body></html>"""


@app.get("/", response_class=HTMLResponse)
def index():
    return PAGE
