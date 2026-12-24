"""The agent's database: opening it safely, and the tables the agent adds."""
from __future__ import annotations

import sqlite3
from datetime import datetime, timezone

from agent.config import WORK_DB, WORK_MARKER

# Tables the agent adds for itself. The loader's tables are in agent/sample.py;
# of those the agent changes two: document and client_master.
AGENT_SCHEMA = """
-- Which documents were quarantined when the database was seeded. The checks use it.
CREATE TABLE aa_baseline (doc_id INTEGER PRIMARY KEY);

CREATE TABLE aa_run (
    run_id       INTEGER PRIMARY KEY AUTOINCREMENT,
    started_at   TEXT NOT NULL,
    finished_at  TEXT,
    passes       INTEGER,
    registry     TEXT,
    summary_json TEXT
);

-- Audit trail: the final decision for each document in each run.
CREATE TABLE aa_decision (
    decision_id   INTEGER PRIMARY KEY,
    run_id        INTEGER NOT NULL REFERENCES aa_run (run_id),
    doc_id        INTEGER NOT NULL,
    pass_no       INTEGER NOT NULL,
    outcome       TEXT NOT NULL CHECK (outcome IN ('auto_link', 'auto_create', 'review')),
    rung          TEXT,
    reason        TEXT NOT NULL,
    client_id     TEXT,
    evidence_json TEXT NOT NULL,
    decided_at    TEXT NOT NULL
);

-- One row per quarantined document. The agent closes the ones it can prove
-- (auto_approved) and leaves the rest open, with candidates, for a person.
CREATE TABLE review_queue (
    review_id          INTEGER PRIMARY KEY,
    doc_id             INTEGER NOT NULL UNIQUE,
    source             TEXT NOT NULL,
    file_name          TEXT NOT NULL,
    doc_name           TEXT,
    status             TEXT NOT NULL CHECK (status IN ('open', 'escalated', 'auto_approved', 'approved', 'rejected')),
    rung               TEXT,
    reason             TEXT NOT NULL,
    resolved_client_id TEXT,
    candidates_json    TEXT NOT NULL DEFAULT '[]',
    evidence_json      TEXT NOT NULL DEFAULT '[]',
    first_run_id       INTEGER,
    last_run_id        INTEGER,
    created_at         TEXT NOT NULL,
    updated_at         TEXT NOT NULL,
    resolved_by        TEXT,
    notes              TEXT
);
CREATE INDEX review_queue_open ON review_queue (status, reason);
"""


def now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def connect(readonly: bool = False) -> sqlite3.Connection:
    """Open the agent's copy, and refuse anything that is not the agent's copy.

    The marker check is the guard against pointing the agent at some other
    database by mistake: only `make seed` writes the marker.
    """
    if not WORK_DB.exists():
        raise SystemExit("no database at %s - run `make seed` first" % WORK_DB)
    uri = "file:%s%s" % (WORK_DB, "?mode=ro" if readonly else "")
    con = sqlite3.connect(uri, uri=True, timeout=30)      # wait for another writer: the screen and a run can overlap
    con.row_factory = sqlite3.Row
    try:
        row = con.execute("SELECT value FROM meta WHERE key = 'workcopy'").fetchone()
    except sqlite3.Error as exc:
        raise SystemExit("%s is not readable as the agent's copy: %s" % (WORK_DB, exc)) from None
    if row is None or row["value"] != WORK_MARKER:
        raise SystemExit("%s is not the agent's copy (no workcopy marker) - refusing to touch it" % WORK_DB)
    return con


def allow_escalated(con) -> None:
    """Let review_queue.status hold 'escalated' in a copy seeded before that status
    existed. SQLite cannot change a CHECK in place, so the table is rebuilt, in
    one transaction, with every row kept."""
    sql = con.execute("SELECT sql FROM sqlite_master WHERE type = 'table' AND name = 'review_queue'").fetchone()[0]
    if "'escalated'" in sql:
        return
    new = sql.replace("('open', 'auto_approved'", "('open', 'escalated', 'auto_approved'")
    if new == sql:
        raise SystemExit("review_queue has an unexpected definition: run `make reset` to rebuild the copy")
    if not con.in_transaction:
        con.execute("BEGIN")
    con.execute("ALTER TABLE review_queue RENAME TO review_queue_before_escalation")
    con.execute(new)
    con.execute("INSERT INTO review_queue SELECT * FROM review_queue_before_escalation")
    con.execute("DROP TABLE review_queue_before_escalation")
    con.execute("CREATE INDEX review_queue_open ON review_queue (status, reason)")
    con.commit()
