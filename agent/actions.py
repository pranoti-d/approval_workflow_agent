"""Every write the agent makes. Nothing here decides anything.

The caller owns the transaction: these functions never commit, so a dry run is
the same code followed by a rollback.
"""
from __future__ import annotations

import json

from agent.config import AGENT_BATCH, CLIENT_TYPES
from agent.db import now
from agent.facts import usable


def _log(con, batch, action, client_id):
    con.execute("INSERT INTO master_change_log (batch, action, client_id, applied_at) VALUES (?, ?, ?, ?)",
                (batch, action, client_id, now()))


def create_client(con, facts, batch=AGENT_BATCH, record=None, client_type=None) -> str:
    """Add a new active client. Returns the new client id.

    From a registry `record`: the name, tax id, ticker and LEI are the
    registry's. Without one (a reviewer adding an unlisted company or a person
    the registry cannot know): they are what the document says, and the
    reviewer states the `client_type`.

    The code and alias come from the document when it has them; otherwise they
    stay '' ("not assigned yet") and a later document for the same client fills
    them in. Ids start with A when the agent adds the client, H when a person does.
    """
    def said(value):
        return value if usable(value) else ""

    if record is not None:
        name, tax_id, ticker, lei = record["registered_name"], record["tax_id"], record.get("ticker", ""), record.get("lei", "")
        client_type = "listed" if record["listing"] == "listed" else "unlisted"
    else:
        name, tax_id, ticker, lei = facts.name, said(facts.tax_id) or None, said(facts.ticker), said(facts.lei)
    assert client_type in CLIENT_TYPES and name
    prefix = "A" if batch == AGENT_BATCH else "H"
    n = con.execute("SELECT count(*) FROM client_master WHERE client_id LIKE ?", (prefix + "____",)).fetchone()[0]
    client_id = "%s%04d" % (prefix, n + 1)
    con.execute(
        "INSERT INTO client_master (client_id, client_code, alias, tax_id, client_name, status, updated_at, "
        "client_type, ticker, lei) VALUES (?, ?, ?, ?, ?, 'active', ?, ?, ?, ?)",
        (client_id, said(facts.code), said(facts.alias), tax_id, name, now(), client_type, ticker or "", lei or ""))
    _log(con, batch, "added", client_id)
    return client_id


ENRICHABLE = ("client_code", "alias", "tax_id", "lei", "ticker")


def enrich_client(con, client_id, column, value, batch=AGENT_BATCH):
    """Fill in an identifier the master row did not have yet."""
    assert column in ENRICHABLE
    con.execute("UPDATE client_master SET %s = ?, updated_at = ? WHERE client_id = ? AND status = 'active' "
                "AND coalesce(%s, '') = ''" % (column, column), (value, now(), client_id))
    _log(con, batch, "enriched %s" % column, client_id)


def reonboard_client(con, closed_row, batch) -> str:
    """A closed client comes back: a NEW active row and a new client id (the
    convention here). The closed row stays as history."""
    client_id = closed_row["client_id"] + "R"
    con.execute(
        "INSERT INTO client_master (client_id, client_code, alias, tax_id, client_name, status, updated_at, "
        "client_type, ticker, lei) VALUES (?, ?, ?, ?, ?, 'active', ?, ?, ?, ?)",
        (client_id, closed_row["client_code"], closed_row["alias"], closed_row["tax_id"], closed_row["client_name"],
         now(), closed_row["client_type"], closed_row["ticker"], closed_row["lei"]))
    _log(con, batch, "re-onboarded", client_id)
    return client_id


def link_document(con, doc_id, client_id):
    """Attach the document to an ACTIVE client: it leaves quarantine."""
    row = con.execute("SELECT client_name FROM client_master WHERE client_id = ? AND status = 'active'",
                      (client_id,)).fetchone()
    if row is None:
        raise SystemExit("client %s is not an active client in the master" % client_id)
    con.execute("UPDATE document SET client_id = ?, client_name = ?, unresolved = 0 WHERE doc_id = ? AND unresolved = 1",
                (client_id, row["client_name"], doc_id))


def apply_decision(con, state) -> tuple:
    """Carry out an auto decision. Returns (client id, did the master change)."""
    decision, facts = state["decision"], state["facts"]
    master_changed = False
    client_id = decision["client_id"]
    if decision["outcome"] == "auto_create":
        client_id = create_client(con, facts, record=decision["create"])
        master_changed = True
    for column, value in decision["enrich"].items():
        enrich_client(con, client_id, column, value)
        master_changed = True
    link_document(con, facts.doc_id, client_id)
    return client_id, master_changed


def save_review_item(con, run_id, state, status, client_id=None):
    """Create or refresh the queue row for this document.

    A row a person has already decided (approved / rejected) is never touched:
    triage has to survive the agent seeing the document again.
    """
    facts, decision, stamp = state["facts"], state["decision"], now()
    con.execute(
        """
        INSERT INTO review_queue (doc_id, source, file_name, doc_name, status, rung, reason, resolved_client_id,
                                  candidates_json, evidence_json, first_run_id, last_run_id, created_at,
                                  updated_at, resolved_by)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT (doc_id) DO UPDATE SET
            status = excluded.status, rung = excluded.rung, reason = excluded.reason,
            resolved_client_id = excluded.resolved_client_id, candidates_json = excluded.candidates_json,
            evidence_json = excluded.evidence_json, last_run_id = excluded.last_run_id,
            updated_at = excluded.updated_at, resolved_by = excluded.resolved_by
        WHERE review_queue.status = 'open'
        """,
        (facts.doc_id, facts.source, facts.file_name, facts.name or None, status, decision["rung"],
         decision["reason"], client_id, json.dumps(state["candidates"]), json.dumps(state["evidence"]),
         run_id, run_id, stamp, stamp, "agent" if status == "auto_approved" else None))
