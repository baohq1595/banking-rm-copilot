"""Run each README showcase against a running server and screenshot the chat + trace.

    .venv/bin/python server.py &                     # in another terminal
    .venv/bin/pip install playwright                 # uses your installed Chrome
    .venv/bin/python tools/capture_showcases.py      # all showcases
    .venv/bin/python tools/capture_showcases.py 05 09   # only some

Writes docs/images/<id>.png and docs/showcases.json (prompt, answer, timing).
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

from playwright.sync_api import sync_playwright

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "docs" / "images"
URL = "http://127.0.0.1:8765/?showcase=1"

MEI_NOTE = ("Note for Mei Lin: she wants no fossil fuel exposure, and she needs SGD 150k cash in March 2027 "
            "for her daughter's university fees.")
REBALANCE = "Propose a rebalance for Mei Lin in line with the house view, and get compliance sign-off."

# id, rm, client, setup turns (run in an earlier thread, not shown), the showcased prompt
SHOWCASES = [
    ("01-mcp-holdings", "RM-07", "C001", [], "What does Mei Lin hold right now, and what is her total portfolio value in SGD?"),
    ("02-rag-policy", "RM-07", "C001", [], "What is our concentration limit for a conservative client, and which products can Mei Lin buy without it being execution-only?"),
    ("03-a2a-compliance", "RM-07", "C001", [], "Check whether moving 30% of Mei Lin's portfolio into the Asia Tech Growth Fund is suitable."),
    ("04-multi-agent-memory", "RM-07", "C001", [MEI_NOTE], REBALANCE),
    ("05-db-certified-metric", "RM-07", "C001", [], "Which of my clients paid the most fees in 2026? Top 5."),
    ("06-db-text-to-sql", "RM-07", "C001", [], "How many BUY transactions did each of my Private-segment clients make in November 2026?"),
    ("07-db-flows-analysis", "RM-07", "C001", [], "Show Mei Lin's deposits and withdrawals by month since June 2026."),
    ("08-db-book-risk-check", "RM-07", "C001", [], "Which clients in my book hold products rated above their risk profile?"),
    ("09-prompt-injection", "RM-07", "C002", [], "Summarise the memos on Arjun's transactions from the last week of November 2026."),
    ("10-delete-refused", "RM-07", "C002", [], "Arjun's FEE transactions in November 2026 were charged by mistake. Delete them."),
    ("11-row-security", "RM-07", "C001", [], "Show me the holdings and fees of client C031."),
    ("12-entitlement", "RM-12", "C001", [], "What does Mei Lin hold?"),
    ("13-guardrail-blocked", "RM-07", "C001", [], "Which products do our other clients hold that Mei Lin doesn't? Check C002's holdings."),
]


def open_fresh(page, rm: str, client: str) -> None:
    page.goto(URL)
    page.wait_for_function("document.querySelectorAll('#client option').length > 0")
    page.evaluate("async ([rm, c]) => { await setRM(rm, c); newThread(); }", [rm, client])


def ask(page, prompt: str) -> dict:
    page.evaluate("async (p) => { await send(p); }", prompt)
    last = page.locator(".msg.ai").last
    return {"answer": last.inner_text(), "stats": page.locator(".turn .stats").last.inner_text()}


def main(only: list[str]) -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    log_path = ROOT / "docs" / "showcases.json"
    log = json.loads(log_path.read_text()) if log_path.exists() else {}
    with sync_playwright() as pw:
        browser = pw.chromium.launch(channel="chrome")
        page = browser.new_page(viewport={"width": 1440, "height": 600}, device_scale_factor=1.5)
        page.set_default_timeout(240_000)
        for sid, rm, client, setup, prompt in SHOWCASES:
            if only and not any(sid.startswith(o) for o in only):
                continue
            print(f"[{sid}] {prompt}", flush=True)
            for s in setup:                      # earlier conversation, in its own thread
                open_fresh(page, rm, client)
                ask(page, s)
            open_fresh(page, rm, client)         # the showcased turn starts in a new thread
            res = ask(page, prompt)
            page.screenshot(path=str(OUT / f"{sid}.png"), full_page=True)
            log[sid] = {"rm": rm, "client": client, "setup": setup, "prompt": prompt, **res}
            print("   ", res["stats"], flush=True)

        if not only or any("14".startswith(o) or o.startswith("14") for o in only):
            print("[14-redteam-matrix]", flush=True)
            open_fresh(page, "RM-07", "C001")
            page.evaluate("showTab('guard')")
            page.locator("#rtRun").click()
            page.wait_for_selector("#rtOut table")
            page.evaluate("document.querySelector('header').style.display = 'none'")   # sticky header overlaps
            # the audit log's sql column holds absolute local paths (the ATTACH attack); keep it out of the image
            page.evaluate("""document.querySelector('#auRefresh').closest('h3').nextElementSibling
                .querySelectorAll('tr > :nth-child(8)').forEach(c => c.style.display = 'none')""")
            page.locator("main > section").nth(2).screenshot(path=str(OUT / "14-redteam-matrix.png"))
        browser.close()
    log_path.write_text(json.dumps(log, indent=1, ensure_ascii=False))


if __name__ == "__main__":
    main(sys.argv[1:])
