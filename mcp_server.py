"""Core-banking MCP server (stdio).

Think of this as the bank's "portfolio system" team publishing a few fixed, safe operations once,
in a standard shape, so any agent can use them without custom glue code. It runs as its own
process and talks MCP over stdio. The agent never imports this file; it only sees the tool list
the server advertises.

Contrast with mcp_db_server.py: these are narrow, fixed operations (no free-form query), so the
risk is small. Who may ask about which client is enforced by the harness (graph.py guardrail and
the server's entitlement check).

Run alone to poke at it:  .venv/bin/python mcp_server.py   (waits on stdin)
"""
from __future__ import annotations

import json
import sqlite3
from pathlib import Path

from mcp.server.fastmcp import FastMCP

ROOT = Path(__file__).parent
BANK = json.loads((ROOT / "data" / "bank.json").read_text())
DB = ROOT / "runtime" / "warehouse.sqlite"
RISK_LABEL = {1: "Very conservative", 2: "Conservative", 3: "Balanced", 4: "Growth", 5: "Aggressive"}

mcp = FastMCP("harbour-core-banking", log_level="WARNING")


def _db():
    con = sqlite3.connect(f"file:{DB}?mode=ro", uri=True)     # this service only reads, too
    con.row_factory = sqlite3.Row
    return con


@mcp.tool()
def get_client_profile(client_id: str) -> dict:
    """Return the KYC profile of a client: name, age, risk profile (1-5),
    accredited-investor status and base currency."""
    with _db() as con:
        c = con.execute("SELECT client_id, full_name, date_of_birth, risk_profile, accredited_investor, segment, rm_id "
                        "FROM clients WHERE client_id = ?", (client_id,)).fetchone()
    if not c:
        return {"error": f"unknown client {client_id}"}
    extra = BANK["clients"].get(client_id, {})
    age = 2026 - int(c["date_of_birth"][:4]) - (1 if c["date_of_birth"][5:] > "12-01" else 0)
    return {"client_id": client_id, "name": c["full_name"], "age": age, "risk_profile": c["risk_profile"],
            "risk_label": RISK_LABEL[c["risk_profile"]], "accredited_investor": bool(c["accredited_investor"]),
            "segment": c["segment"], "rm": c["rm_id"], "base_currency": extra.get("base_currency", "SGD"),
            "kyc_review_due": extra.get("kyc_review_due", "2027-06-30")}


@mcp.tool()
def get_holdings(client_id: str) -> dict:
    """Return a client's current holdings, each valued in its own currency
    and in SGD, plus the share of the total portfolio."""
    with _db() as con:
        rows = con.execute(
            "SELECT h.product, p.name, h.units, pr.price, p.currency, p.risk AS product_risk, p.asset_class, "
            "round(h.units * pr.price, 2) AS value, round(h.units * pr.price * fx.to_sgd, 2) AS value_sgd "
            "FROM holdings h JOIN products p USING (product) JOIN prices pr USING (product) "
            "JOIN fx ON fx.currency = p.currency WHERE h.client_id = ? ORDER BY value_sgd DESC",
            (client_id,)).fetchall()
    rows = [dict(r) for r in rows]
    total = sum(r["value_sgd"] for r in rows)
    for r in rows:
        r["weight_pct"] = round(100 * r["value_sgd"] / total, 1) if total else 0
    return {"client_id": client_id, "total_value_sgd": round(total, 2), "holdings": rows}


@mcp.tool()
def get_product_prices(products: list[str]) -> dict:
    """Latest unit prices for product codes such as HGBF or ATGF."""
    return {p: {"price": BANK["prices"].get(p),
                "currency": BANK["products"].get(p, {}).get("currency")}
            for p in products}


@mcp.resource("bank://products")
def product_catalog() -> str:
    """The shelf of products an RM may recommend, with risk ratings."""
    return json.dumps(BANK["products"], indent=2)


if __name__ == "__main__":
    mcp.run(transport="stdio")
