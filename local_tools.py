"""Plain local tools: Python functions the model may ask us to run.

No protocol, no extra process. The model sees the name, the docstring and
the argument types; it replies with "please call X with these args"; our code
runs the function and hands the result back. This is "tool calling" in its
simplest form. Use it for logic that belongs to *this* agent only.
"""
from __future__ import annotations

from langchain_core.tools import tool


@tool
def plan_rebalance(holdings_sgd: dict[str, float], target_weights_pct: dict[str, float]) -> dict:
    """Work out the trades needed to move a portfolio to target weights.

    holdings_sgd: current value in SGD per product code, e.g. {"HGBF": 553000, "ATGF": 172000}.
    target_weights_pct: target percentage per product code; must add up to 100.
    Returns the SGD amount to buy (+) or sell (-) per product.
    """
    total = sum(holdings_sgd.values())
    s = sum(target_weights_pct.values())
    if abs(s - 100) > 0.5:
        return {"error": f"target weights add up to {s}, not 100"}
    codes = sorted(set(holdings_sgd) | set(target_weights_pct))
    trades = {}
    for c in codes:
        target = total * target_weights_pct.get(c, 0) / 100
        delta = round(target - holdings_sgd.get(c, 0), 2)
        if abs(delta) >= 1:
            trades[c] = delta
    return {"total_sgd": round(total, 2), "trades_sgd": trades,
            "turnover_sgd": round(sum(abs(v) for v in trades.values()) / 2, 2)}


@tool
def fx_cost(amount_sgd: float, spread_pct: float = 0.30) -> dict:
    """Estimate the FX cost in SGD of converting amount_sgd at the given spread (%)."""
    return {"amount_sgd": amount_sgd, "spread_pct": spread_pct,
            "cost_sgd": round(amount_sgd * spread_pct / 100, 2)}


LOCAL_TOOLS = [plan_rebalance, fx_cost]
