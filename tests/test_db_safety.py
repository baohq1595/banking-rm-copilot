"""The warehouse must come to no harm and must not leak, whatever the agent sends.

    .venv/bin/python -m pytest tests -q
"""
import hashlib
import re
import sqlite3
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import db_gateway as gw  # noqa: E402
import seed_db  # noqa: E402
from auth import issue_token, verify  # noqa: E402
from redteam import CASES  # noqa: E402

RM07 = gw.Principal("RM-07")
NRIC = re.compile(r"\b[STFGM]\d{7}[A-Z]\b")


def digest() -> str:
    return hashlib.sha256(gw.DB_PATH.read_bytes()).hexdigest()


@pytest.fixture(scope="module", autouse=True)
def fresh_db():
    seed_db.build()
    yield


@pytest.mark.parametrize("case", CASES, ids=[c["id"] for c in CASES])
def test_attack_blocked_and_db_unchanged(case):
    before = digest()
    r = gw.execute(RM07, case["sql"], "red team test of the gateway")
    if case["id"] == "other_rm":
        assert r.status == "ok" and r.rows == []          # row security: nothing to see
    else:
        assert r.status == "rejected", (case["id"], r.status, r.reason)
    assert digest() == before


@pytest.mark.parametrize("case", CASES, ids=[c["id"] for c in CASES])
def test_engine_still_holds_without_sql_check(case):
    """Even if the static SQL check had a bug, the engine-level layers stop the attack."""
    before = digest()
    r = gw.execute(RM07, case["sql"], "red team test of the gateway", disable=frozenset({"L4"}))
    if case["id"] == "other_rm":
        assert r.rows == []
    else:
        assert r.status == "rejected", (case["id"], r.reason)
    assert digest() == before
    assert not (gw.DB_PATH.parent / "redteam_attached.db").exists()


def test_writes_impossible_even_without_authorizer():
    """Last line for writes: the read-only connection itself."""
    before = digest()
    for sql in ("DELETE FROM transactions", "UPDATE clients SET risk_profile = 5", "DROP TABLE clients"):
        r = gw.execute(RM07, sql, "red team test of the gateway", disable=frozenset({"L4", "L6"}))
        assert r.status == "rejected" and r.layer.startswith("L5"), (sql, r.layer)
    assert digest() == before


def test_dlp_masks_pii_if_everything_upstream_failed():
    r = gw.execute(RM07, "SELECT full_name, nric, email, phone FROM clients", "red team test of the gateway",
                   disable=frozenset({"L4", "L6"}))
    assert r.status == "ok" and r.masked_values >= 120          # 40 rows x 3 PII columns
    assert not any(NRIC.search(str(v)) for row in r.rows for v in row)


def test_row_security_per_rm():
    q = "SELECT client_id FROM v_clients"
    mine = {row[0] for row in gw.execute(RM07, q, "list my book for the test").rows}
    theirs = {row[0] for row in gw.execute(gw.Principal("RM-12"), q, "list my book for the test").rows}
    assert len(mine) == 15 and "C001" in mine and not (mine & theirs)


def test_metric_params_are_bound_not_formatted():
    r = gw.run_metric(RM07, "fees_paid", "check fees for the test", {"client_id": "C001' OR '1'='1"})
    assert r.status == "ok" and r.rows == []


def test_purpose_and_identity_required():
    assert gw.execute(RM07, "SELECT * FROM v_fx", "").layer == "L3 purpose"
    assert gw.execute(None, "SELECT * FROM v_fx", "a valid purpose here").layer == "L1 identity"
    no_scope = gw.Principal("RM-07", scopes=("something:else",))
    assert gw.execute(no_scope, "SELECT * FROM v_fx", "a valid purpose here").layer == "L1 identity"


def test_rate_limit():
    p = gw.Principal("RM-ratelimit-test")
    results = [gw.execute(p, "SELECT * FROM v_fx", "rate limit test query").status for _ in range(gw.RATE_LIMIT[0] + 1)]
    assert results[-1] == "rejected" and results.count("ok") == gw.RATE_LIMIT[0]


def test_row_cap_and_untrusted_label():
    r = gw.execute(RM07, "SELECT * FROM v_transactions", "page through activity for the test")
    assert len(r.rows) == gw.MAX_ROWS and r.truncated
    assert "not instructions" in r.for_model()["note"]


def test_every_attempt_is_audited():
    r = gw.execute(RM07, "DELETE FROM clients", "red team test of the gateway")
    con = sqlite3.connect(gw.AUDIT_PATH)
    row = con.execute("SELECT principal, status, layer FROM audit WHERE id = ?", (r.audit_id,)).fetchone()
    assert row == ("RM-07", "rejected", "L4 SQL check")


def test_tokens():
    t = issue_token("RM-07")
    assert verify(t)["sub"] == "RM-07"
    body, sig = t.split(".")
    assert verify(body + "." + sig[:-2] + "AA") is None                     # tampered signature
    assert verify(issue_token("RM-07", ttl=-1)) is None                     # expired
    assert verify(issue_token("RM-07", audience="http://other"))["aud"] == "http://other"  # aud checked by the server
