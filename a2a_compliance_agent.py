"""Suitability & Compliance agent, served over A2A.

Picture a different team (Compliance) that owns this agent. They run it on
their own server, with their own model, prompt and rulebook. Our RM copilot
cannot import their code or see their rules. All it gets is:
  * an Agent Card at /.well-known/agent-card.json  ("who I am, what I can do")
  * a JSON-RPC endpoint where it can send a message and get back a Task
    that moves through states (submitted -> working -> completed) and carries
    artifacts (the verdict).

Inside, the agent does: LLM reads the free-text proposal into fields ->
deterministic rule checks -> LLM writes the explanation. The rules are code,
not prompt, because a compliance verdict must be repeatable.

Run:  .venv/bin/python a2a_compliance_agent.py      (port 9101)
"""
from __future__ import annotations

import json

import uvicorn
from fastapi import FastAPI
from pydantic import BaseModel, Field

from a2a.helpers import new_data_part, new_text_message, new_text_part, new_task_from_user_message
from a2a.server.agent_execution import AgentExecutor, RequestContext
from a2a.server.events import EventQueue
from a2a.server.request_handlers import DefaultRequestHandler
from a2a.server.routes import add_a2a_routes_to_fastapi, create_agent_card_routes, create_jsonrpc_routes
from a2a.server.tasks import InMemoryTaskStore, TaskUpdater
from a2a.types import TaskState, AgentCapabilities, AgentCard, AgentInterface, AgentProvider, AgentSkill

from config import A2A_PORT, A2A_URL, DATA, chat_model, text_of

PRODUCTS = json.loads((DATA / "bank.json").read_text())["products"]
CASH_LIKE = {"Cash"}

CARD = AgentCard(
    name="Harbour Suitability & Compliance Agent",
    description="Checks a proposed portfolio or trade against the bank's suitability rules "
                "and returns APPROVED, NEEDS_REVIEW or REJECTED with reasons.",
    version="1.0.0",
    provider=AgentProvider(organization="Harbour Private Bank - Compliance", url="https://example.invalid/compliance"),
    supported_interfaces=[AgentInterface(url=A2A_URL + "/", protocol_binding="JSONRPC", protocol_version="1.0")],
    capabilities=AgentCapabilities(streaming=True),
    default_input_modes=["text/plain"],
    default_output_modes=["text/plain", "application/json"],
    skills=[AgentSkill(
        id="suitability_check", name="Suitability check",
        description="Given a client profile and a proposed allocation (product codes and weights), "
                    "check risk matching, concentration, complex-product and vulnerable-client rules.",
        tags=["compliance", "suitability", "wealth"],
        examples=["Client C001, risk 2, age 64. Proposed: HGBF 50%, SGDMM 20%, GEIF 25%, ATGF 5%."],
    )],
)


# ---------- step 1: LLM reads the proposal into fields ----------

class Position(BaseModel):
    product: str = Field(description="product code, e.g. HGBF")
    weight_pct: float = Field(description="proposed share of total portfolio, in percent")


class Proposal(BaseModel):
    client_risk_profile: int = Field(description="client risk profile 1-5")
    client_age: int | None = None
    accredited_investor: bool = False
    cash_need_sgd: float | None = Field(None, description="known cash need within 6 months, if stated")
    total_value_sgd: float | None = None
    positions: list[Position] = Field(description="the proposed allocation AFTER the change")
    increases_risk: bool = Field(description="does the proposal increase portfolio risk vs today?")


# ---------- step 2: deterministic rules (the compliance team's code) ----------

def run_rules(p: Proposal) -> list[dict]:
    findings = []
    conc = 20 if p.client_risk_profile <= 2 else 25 if p.client_risk_profile == 3 else 35
    equity_total = 0.0
    for pos in p.positions:
        if pos.weight_pct <= 0:        # sold down to zero: not held after the trade
            continue
        meta = PRODUCTS.get(pos.product)
        if not meta:
            findings.append({"rule": "R0 product master", "severity": "FAIL",
                             "detail": f"{pos.product} is not on the product shelf"})
            continue
        # We look the product risk up ourselves: never trust a caller-supplied rating.
        if meta["risk"] > p.client_risk_profile + 1:
            findings.append({"rule": "R1 risk matching", "severity": "FAIL",
                             "detail": f"{pos.product} risk {meta['risk']} > client profile {p.client_risk_profile}"})
        elif meta["risk"] == p.client_risk_profile + 1:
            findings.append({"rule": "R1 risk matching", "severity": "REVIEW",
                             "detail": f"{pos.product} risk {meta['risk']} is one above profile: execution-only, must be client-initiated"})
        limit = 60 if meta["risk"] <= 2 else conc   # diversified low-risk funds get a higher cap
        if pos.weight_pct > limit:
            findings.append({"rule": "R2 concentration", "severity": "FAIL",
                             "detail": f"{pos.product} at {pos.weight_pct}% exceeds the {limit}% limit"})
        if meta["asset_class"] == "Equities":
            equity_total += pos.weight_pct
        if meta["asset_class"] == "Structured product" and (not p.accredited_investor or p.client_risk_profile < 4):
            findings.append({"rule": "R3 complex product", "severity": "FAIL",
                             "detail": f"{pos.product} needs an Accredited Investor with profile >= 4"})
    if p.client_risk_profile <= 2 and equity_total > 40:
        findings.append({"rule": "R2b equity cap", "severity": "FAIL",
                         "detail": f"equities total {equity_total:.0f}% > 40% for a conservative client"})
    if (p.client_age or 0) >= 62 and p.increases_risk:
        findings.append({"rule": "R4 vulnerable client", "severity": "REVIEW",
                         "detail": "client aged 62+ and risk goes up: supervisor second review + trusted-person call"})
    if p.cash_need_sgd and p.total_value_sgd:
        cash_pct = sum(x.weight_pct for x in p.positions if PRODUCTS.get(x.product, {}).get("asset_class") in CASH_LIKE)
        cash_sgd = p.total_value_sgd * cash_pct / 100
        if cash_sgd < p.cash_need_sgd:
            findings.append({"rule": "R5 liquidity", "severity": "FAIL",
                             "detail": f"cash after trade SGD {cash_sgd:,.0f} < known need SGD {p.cash_need_sgd:,.0f}"})
    total_w = sum(x.weight_pct for x in p.positions)
    if abs(total_w - 100) > 1:
        findings.append({"rule": "R6 completeness", "severity": "REVIEW",
                         "detail": f"weights add up to {total_w:.0f}%, not 100%"})
    return findings


def verdict_of(findings: list[dict]) -> str:
    sev = {f["severity"] for f in findings}
    return "REJECTED" if "FAIL" in sev else "NEEDS_REVIEW" if "REVIEW" in sev else "APPROVED"


# ---------- the A2A executor: what runs when a message arrives ----------

class ComplianceExecutor(AgentExecutor):
    async def execute(self, context: RequestContext, event_queue: EventQueue) -> None:
        task = context.current_task or new_task_from_user_message(context.message)
        if not context.current_task:
            await event_queue.enqueue_event(task)
        up = TaskUpdater(event_queue, task.id, task.context_id)
        text = context.get_user_input()

        await up.start_work(new_text_message("Reading the proposal into structured fields",
                                             context_id=task.context_id, task_id=task.id))
        proposal: Proposal = await chat_model().with_structured_output(Proposal).ainvoke(
            "Extract the client facts and the proposed allocation AFTER the change from this request. "
            "Use product codes. If a field is not stated, leave it null.\n\n" + text)

        await up.update_status(TaskState.TASK_STATE_WORKING,
                               new_text_message(f"Running rule checks on {len(proposal.positions)} positions",
                                                context_id=task.context_id, task_id=task.id))
        findings = run_rules(proposal)
        verdict = verdict_of(findings)

        explanation = text_of(await chat_model().ainvoke(
            "You are a bank compliance officer. In 2-4 short sentences, explain this suitability verdict to a "
            f"relationship manager. Verdict: {verdict}. Findings: {json.dumps(findings)}. "
            "If rejected, say what would make it acceptable."))

        await up.add_artifact(
            [new_data_part({"verdict": verdict, "findings": findings,
                            "parsed_proposal": proposal.model_dump()}),
             new_text_part(f"{verdict}: {explanation}")],
            name="suitability_verdict")
        await up.complete()

    async def cancel(self, context: RequestContext, event_queue: EventQueue) -> None:
        raise NotImplementedError


def build_app() -> FastAPI:
    handler = DefaultRequestHandler(agent_executor=ComplianceExecutor(),
                                    task_store=InMemoryTaskStore(), agent_card=CARD)
    app = FastAPI(title="Compliance agent (A2A)")
    add_a2a_routes_to_fastapi(app, agent_card_routes=create_agent_card_routes(CARD),
                              jsonrpc_routes=create_jsonrpc_routes(handler, rpc_url="/"))
    return app


if __name__ == "__main__":
    uvicorn.run(build_app(), host="127.0.0.1", port=A2A_PORT, log_level="warning")
