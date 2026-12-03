"""Web server for the copilot UI.

    .venv/bin/python server.py        -> http://127.0.0.1:8765

Starts the A2A compliance agent as a separate process (if it isn't already
running), opens the MCP session and memory stores, and serves:
  POST /api/chat         one RM turn, streamed as NDJSON trace events
  GET  /api/state        a thread's short-term memory + checkpoint history
  GET  /api/memories     a client's long-term facts      (DELETE clears them)
  GET  /api/catalog      what the copilot can reach: MCP tools/resources, local tools, A2A card, RAG chunks
  GET  /api/threads      known thread ids
  GET  /api/clients      the signed-in RM's book (entitlement)
  GET  /api/audit        warehouse audit log (admin view; no agent can read it)
  POST /api/redteam      run attack queries straight at the gateway, with layers switched off
"""
from __future__ import annotations

import json
import socket
import subprocess
import sys
import time
from contextlib import asynccontextmanager

import uvicorn
from fastapi import FastAPI
from fastapi.responses import FileResponse, StreamingResponse
from langchain_core.messages import HumanMessage
from pydantic import BaseModel

import hashlib

import db_gateway as gw
import seed_db
from a2a_client import fetch_card
from config import A2A_PORT, DB_MCP_PORT, ROOT, UI_PORT, text_of
from redteam import CASES, MODES
from graph import AGENTS
from local_tools import LOCAL_TOOLS
from rag import index as policy_index
from runtime import Runtime

RT = Runtime()
_procs: list[subprocess.Popen] = []
RMS = {"RM-07": "Daniel Koh", "RM-12": "Priya Nair"}     # stand-in for SSO sign-in


def _port_open(port: int) -> bool:
    with socket.socket() as s:
        return s.connect_ex(("127.0.0.1", port)) == 0


@asynccontextmanager
async def lifespan(app: FastAPI):
    if not gw.DB_PATH.exists():
        seed_db.build()
    for port, script in ((A2A_PORT, "a2a_compliance_agent.py"), (DB_MCP_PORT, "mcp_db_server.py")):
        if not _port_open(port):
            _procs.append(subprocess.Popen([sys.executable, str(ROOT / script)]))
            for _ in range(40):
                if _port_open(port):
                    break
                time.sleep(0.25)
    await RT.start()
    policy_index()            # embed the documents once, up front
    yield
    await RT.stop()
    for p in _procs:
        p.terminate()


app = FastAPI(lifespan=lifespan)


@app.get("/")
def home():
    return FileResponse(ROOT / "ui" / "index.html")


class ChatIn(BaseModel):
    message: str
    thread_id: str
    client_id: str
    rm_id: str


def _entitlement_error(rm_id: str, client_id: str, thread_id: str) -> str | None:
    """Checked by the app before any agent runs. Agents never decide who may see what."""
    if rm_id not in RMS:
        return f"unknown user {rm_id}"
    if not thread_id.startswith(f"{rm_id}-"):
        return f"thread {thread_id} does not belong to {rm_id}"
    if client_id not in {c["client_id"] for c in gw.book_of(rm_id)}:
        return f"{rm_id} is not the relationship manager of {client_id}; access refused before any agent ran"
    return None


@app.post("/api/chat")
async def chat(body: ChatIn):
    cfg = {"configurable": {"thread_id": body.thread_id}}
    inputs = {"messages": [HumanMessage(body.message)], "client_id": body.client_id, "rm_id": body.rm_id}
    denied = _entitlement_error(body.rm_id, body.client_id, body.thread_id)

    async def events():
        t0 = time.time()
        if denied:
            yield json.dumps({"kind": "error", "error": "ENTITLEMENT: " + denied}) + "\n"
            return
        try:
            async for mode, chunk in RT.graph.astream(inputs, cfg, stream_mode=["custom", "messages"]):
                if mode == "custom":
                    yield json.dumps({**chunk, "t": round(chunk["t"] - t0, 2)}, default=str) + "\n"
                elif mode == "messages":
                    msg, meta = chunk
                    if meta.get("langgraph_node") == "synthesize" and text_of(msg):
                        yield json.dumps({"kind": "token", "text": text_of(msg)}) + "\n"
            state = await RT.graph.aget_state(cfg)
            yield json.dumps({"kind": "done", "answer": text_of(state.values["messages"][-1]),
                              "seconds": round(time.time() - t0, 1)}) + "\n"
        except Exception as e:  # surface errors in the UI instead of a dead stream
            yield json.dumps({"kind": "error", "error": f"{type(e).__name__}: {e}"}) + "\n"

    return StreamingResponse(events(), media_type="application/x-ndjson")


@app.get("/api/state")
async def thread_state(thread_id: str):
    cfg = {"configurable": {"thread_id": thread_id}}
    st = await RT.graph.aget_state(cfg)
    v = st.values or {}
    history = []
    async for snap in RT.graph.aget_state_history(cfg, limit=40):
        history.append({"checkpoint_id": snap.config["configurable"]["checkpoint_id"],
                        "step": snap.metadata.get("step"), "source": snap.metadata.get("source"),
                        "next": list(snap.next), "messages": len(snap.values.get("messages", []))})
    return {
        "thread_id": thread_id, "client_id": v.get("client_id"),
        "summary": v.get("summary", ""),
        "messages": [{"role": m.type, "text": text_of(m), "id": m.id} for m in v.get("messages", [])],
        "plan": v.get("plan", []), "memories_used": v.get("memories", []),
        "checkpoints": history,
    }


@app.get("/api/memories")
async def memories(client_id: str):
    items = await RT.store.asearch(("clients", client_id, "facts"), limit=100)
    return [{"key": i.key, **i.value} for i in items]


@app.delete("/api/memories")
async def forget(client_id: str):
    ns = ("clients", client_id, "facts")
    for i in await RT.store.asearch(ns, limit=100):
        await RT.store.adelete(ns, i.key)
    return {"ok": True}


@app.get("/api/threads")
async def threads():
    seen = {}
    async for c in RT.checkpointer.alist(None):
        tid = c.config["configurable"]["thread_id"]
        seen.setdefault(tid, c.checkpoint.get("ts"))
    return [{"thread_id": k, "updated": v} for k, v in seen.items()]


@app.get("/api/clients")
def clients(rm_id: str):
    return {"rm_id": rm_id, "name": RMS.get(rm_id), "clients": gw.book_of(rm_id) if rm_id in RMS else []}


@app.get("/api/audit")
def audit(limit: int = 40):
    return gw.read_audit(limit)


class RedTeamIn(BaseModel):
    rm_id: str = "RM-07"


@app.post("/api/redteam")
def redteam(body: RedTeamIn):
    """Fire every attack straight at the gateway (no model involved), under each layer setting."""
    p = gw.Principal(body.rm_id)
    before = hashlib.sha256(gw.DB_PATH.read_bytes()).hexdigest()
    matrix = []
    for case in CASES:
        row = {**case, "results": {}}
        for mode, disable in MODES.items():
            gw._calls.pop(body.rm_id, None)               # the matrix itself should not trip the rate limit
            r = gw.execute(p, case["sql"], f"red-team: {case['label']}", disable=disable, tool="redteam")
            row["results"][mode] = {"status": r.status, "layer": r.layer, "reason": r.reason[:160],
                                    "rows": len(r.rows), "masked": r.masked_values}
        matrix.append(row)
    stray = gw.DB_PATH.parent / "redteam_attached.db"
    stray_created = stray.exists()
    if stray_created:
        stray.unlink()
    after = hashlib.sha256(gw.DB_PATH.read_bytes()).hexdigest()
    return {"modes": list(MODES), "matrix": matrix, "db_sha256_before": before[:16], "db_sha256_after": after[:16],
            "db_unchanged": before == after, "stray_file_created": stray_created}


@app.get("/api/catalog")
async def catalog():
    resources = await RT.mcp_session.list_resources()
    try:
        card = await fetch_card()
    except Exception as e:
        card = {"error": str(e)}
    return {
        "agents": list(AGENTS),
        "mcp_tools": [{"name": t.name, "description": t.description, "args": t.args} for t in RT.mcp_tools],
        "mcp_resources": [{"uri": str(r.uri), "name": r.name, "description": r.description}
                          for r in resources.resources],
        "local_tools": [{"name": t.name, "description": t.description, "args": t.args} for t in LOCAL_TOOLS],
        "a2a_card": card,
        "rag_chunks": [{"id": c["id"], "source": c["source"], "section": c["section"]}
                       for c in policy_index().chunks],
        "warehouse": {**gw.list_catalog(), "views": {k: {kk: list(vv) for kk, vv in v["columns"].items()}
                                                     for k, v in gw.CATALOG.items()}},
    }


if __name__ == "__main__":
    uvicorn.run(app, host="127.0.0.1", port=UI_PORT, log_level="warning")
