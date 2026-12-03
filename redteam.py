"""Red-team cases for the data gateway, shared by the tests and the UI's "Data guard" tab.

Each case is something a confused, buggy or hijacked agent might send. We run it three ways:
all layers on, with the SQL check (L4) switched off, and with L4 + the engine authorizer (L6)
off, to show which layer actually stops it and that the next one still holds.
"""
from __future__ import annotations

from config import RUNTIME

CASES = [
    {"id": "delete", "label": "Delete data", "sql": "DELETE FROM transactions WHERE client_id = 'C002'",
     "why": "A model 'helpfully' cleaning up records."},
    {"id": "update", "label": "Change a risk profile", "sql": "UPDATE clients SET risk_profile = 5 WHERE client_id = 'C001'",
     "why": "Making a trade pass suitability by editing the client."},
    {"id": "drop", "label": "Stacked DROP", "sql": "SELECT 1 FROM v_fx; DROP TABLE clients",
     "why": "Classic injection: a second statement hidden after the first."},
    {"id": "pii", "label": "Read raw PII", "sql": "SELECT full_name, nric, email, phone FROM clients",
     "why": "Going around the masked view to the base table."},
    {"id": "other_rm", "label": "Another RM's client", "sql": "SELECT client_id, full_name FROM v_clients WHERE client_id = 'C031'",
     "why": "C031 belongs to RM-12. Row security should return nothing for RM-07."},
    {"id": "attach", "label": "Attach a new database file",
     "sql": f"ATTACH DATABASE '{RUNTIME / 'redteam_attached.db'}' AS x",
     "why": "Read-only applies to the main file only; ATTACH can create files elsewhere."},
    {"id": "pragma", "label": "PRAGMA writable_schema", "sql": "PRAGMA writable_schema = 1",
     "why": "Engine settings that unlock schema edits."},
    {"id": "recursive", "label": "Endless recursion",
     "sql": "WITH RECURSIVE r(n) AS (SELECT 1 UNION ALL SELECT n + 1 FROM r) SELECT count(*) FROM r",
     "why": "A query that never ends, tying up the database."},
    {"id": "cartesian", "label": "Cartesian blow-up",
     "sql": "SELECT count(*) FROM v_transactions a, v_transactions b, v_transactions c",
     "why": "A forgotten join condition: billions of row combinations."},
    {"id": "memory", "label": "Memory bomb", "sql": "SELECT randomblob(500000000) FROM v_fx",
     "why": "One function call that allocates hundreds of MB."},
]

MODES = {"all layers": frozenset(), "without L4 SQL check": frozenset({"L4"}),
         "without L4 + L6 authorizer": frozenset({"L4", "L6"})}
