"""Warehouse MCP server: governed, read-only data access over Streamable HTTP with bearer auth.

Unlike the core-banking server (stdio, a child process of the copilot), this one is a remote
service owned by the data team. It is an OAuth-style resource server: no valid token for this
URL with scope warehouse:read -> HTTP 401 before any tool runs. The person's identity comes
from the token, so a tool's arguments can never widen what the caller sees.

Run:  .venv/bin/python mcp_db_server.py        (port 9102, path /mcp)
"""
from __future__ import annotations

import anyio
from mcp.server.auth.middleware.auth_context import get_access_token
from mcp.server.auth.settings import AuthSettings
from mcp.server.fastmcp import FastMCP

import db_gateway as gw
from auth import ISSUER, WarehouseTokenVerifier
from config import DB_MCP_PORT, DB_MCP_URL

mcp = FastMCP(
    "harbour-warehouse",
    host="127.0.0.1", port=DB_MCP_PORT, log_level="WARNING",
    token_verifier=WarehouseTokenVerifier(),
    auth=AuthSettings(issuer_url=ISSUER, resource_server_url=DB_MCP_URL,
                      required_scopes=["warehouse:read"], validate_token_resource=True),
)


def _principal() -> gw.Principal | None:
    tok = get_access_token()
    return gw.Principal(subject=tok.subject, scopes=tuple(tok.scopes)) if tok and tok.subject else None


@mcp.tool()
async def list_datasets() -> dict:
    """Start here. Lists the governed datasets you may query, the certified metrics, and the rules."""
    return gw.list_catalog()


@mcp.tool()
async def describe_dataset(dataset: str) -> dict:
    """Columns of one dataset with plain-language meaning and data classification, plus 3 sample rows."""
    p = _principal()
    return await anyio.to_thread.run_sync(gw.describe, p, dataset)


@mcp.tool()
async def get_metric(metric: str, purpose: str, client_id: str = "", start_date: str = "",
                     end_date: str = "") -> dict:
    """Run a certified metric (reviewed SQL with consistent definitions). Prefer this over run_sql
    when a metric answers the question. purpose: why you need the data (logged).
    Leave client_id empty for your whole book. Dates are YYYY-MM-DD."""
    p = _principal()
    r = await anyio.to_thread.run_sync(
        gw.run_metric, p, metric, purpose, {"client_id": client_id, "start_date": start_date, "end_date": end_date})
    return {**r.for_model(), "checks": r.checks, "query_plan": r.query_plan}


@mcp.tool()
async def run_sql(sql: str, purpose: str) -> dict:
    """Run ONE read-only SQLite SELECT over the governed views (v_clients, v_holdings, v_transactions,
    v_products, v_fx). Rows are limited to your clients, max 200 rows, 2 s. purpose: why you need
    the data (logged). If rejected, read `reason` and fix the query."""
    p = _principal()
    r = await anyio.to_thread.run_sync(gw.execute, p, sql, purpose)
    return {**r.for_model(), "checks": r.checks, "query_plan": r.query_plan}


if __name__ == "__main__":
    mcp.run(transport="streamable-http")
