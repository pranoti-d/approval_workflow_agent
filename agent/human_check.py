"""The human gate: a maker decides, and a different person, the checker, confirms.

    the maker model       (agent/pipeline.py puts its proposal first among the candidates)
    a person, the MAKER   picks a client, a closed client to re-open or a new client,
                          or proposes to reject the document, or ADDS INFORMATION
    information added     ("acquired by Y") is kept on the item, and the maker model is
                          asked again with it. Nothing is decided.
    a decision            is NOT applied. The item waits for checker review.
                          With the models on, the checker model decides the same
                          document blind and its verdict is shown to the checker as
                          advice. It no longer applies or blocks anything by itself.
    another person,       CONFIRMS the maker's decision, which applies it, or SENDS IT
    the CHECKER           BACK with a note, which re-opens the item for a maker.

Nothing a person decides reaches the client master on one person's say. The
checker cannot change the decision, only confirm it or return it, so every
applied decision has been made by one person and agreed by another.

There are no fixed roles. Whoever decides an item first is its maker, and anyone
else can be its checker. On the review screen that is a different signed-in user
(agent/auth.py); in the terminal it is a different typed --by name.

In the database an item waiting for its checker has status 'escalated'. Every
decision, confirmation and return is kept in aa_human_check, and every piece of
information in review_info.
"""
from __future__ import annotations

import json

from agent import models as modelling
from agent.db import now
from agent.models import describe  # noqa: F401  (the review screen imports it from here)

TABLE = """
CREATE TABLE IF NOT EXISTS aa_human_check (
    check_id      INTEGER PRIMARY KEY,
    review_id     INTEGER NOT NULL,
    doc_id        INTEGER NOT NULL,
    decided_by    TEXT,
    choice_json   TEXT NOT NULL,      -- what the person chose (never shown to the checker)
    answer_json   TEXT,               -- what the checker chose on its own
    verdict       TEXT NOT NULL,      -- agree | disagree | unsure | unavailable | not_checked
    summary       TEXT,
    concerns_json TEXT NOT NULL,
    lookups_json  TEXT NOT NULL,
    model         TEXT,
    checked_at    TEXT NOT NULL,
    outcome       TEXT NOT NULL,      -- escalated (waiting for the checker) | confirmed_by_checker | returned_to_maker | same_as_item
                                      -- (applied and decided_by_second_person are from earlier versions)
    note          TEXT
)"""


def same_person(a, b) -> bool:
    return " ".join(str(a or "").split()).casefold() == " ".join(str(b or "").split()).casefold()


def escalation(con, review_id):
    """The check that escalated this item (who chose what, and what the checker chose), or None."""
    if not con.execute("SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'aa_human_check'").fetchone():
        return None
    return con.execute("SELECT * FROM aa_human_check WHERE review_id = ? AND outcome = 'escalated' ORDER BY check_id DESC LIMIT 1",
                       (review_id,)).fetchone()


def propose(con, models, registry, master, facts, item, choice: dict, pick: dict, by: str, note) -> str:
    """Record a maker's decision and send the item to checker review. Nothing is applied.

    `choice` is the decision in plain terms; `pick` is what was pressed (a
    candidate number, a client id or a new-client type), kept so that the
    checker's confirmation carries out exactly that. With `models`, the checker
    model decides the document blind and its verdict is stored as advice.
    Returns what to tell the maker. COMMITS."""
    con.execute(TABLE)
    verdict, result = "not_checked", None
    if models and choice["decision"] != "reject":
        notes = notes_for(con, item["review_id"])
        result = models.check(facts, master, registry, notes)
        verdict, difference = modelling.check_verdict(choice, result)
        modelling.record(con, item["doc_id"], result, notes, compared_with=choice, verdict=verdict)
        result["concerns"] = ([difference] if difference else []) + result["concerns"]
    con.execute("INSERT INTO aa_human_check (review_id, doc_id, decided_by, choice_json, answer_json, verdict, summary, concerns_json, "
                "lookups_json, model, checked_at, outcome, note) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'escalated', ?)",
                (item["review_id"], item["doc_id"], by, json.dumps(dict(choice, pick=pick), sort_keys=True),
                 json.dumps(result["answer"]) if result and result["answer"] else None, verdict,
                 result["summary"] if result else "The checker model was not asked.",
                 json.dumps(result["concerns"] if result else []), json.dumps(result["lookups"] if result else []),
                 result["model"] if result else None, now(), note))
    con.execute("UPDATE review_queue SET status = 'escalated', updated_at = ? WHERE review_id = ? AND status = 'open'",
                (now(), item["review_id"]))
    con.commit()
    advice = {"not_checked": "", "agree": " The checker model reached the same answer.",
              "disagree": " The checker model reached a different answer: %s." % describe(result["answer"]) if result else "",
              "unsure": " The checker model could not tell.", "unavailable": " The checker model gave no usable answer."}[verdict]
    return ("review item %d: %s proposes to %s. Nothing is applied yet: it is now pending checker review, and a different "
            "person has to confirm it.%s" % (item["review_id"], by, describe(choice), advice))


def record_outcome(con, item, first, by, outcome: str, note) -> None:
    """The checker's confirmation or return, for the audit trail."""
    con.execute("INSERT INTO aa_human_check (review_id, doc_id, decided_by, choice_json, answer_json, verdict, summary, concerns_json, "
                "lookups_json, model, checked_at, outcome, note) VALUES (?, ?, ?, ?, NULL, 'not_checked', ?, '[]', '[]', NULL, ?, ?, ?)",
                (item["review_id"], item["doc_id"], by, first["choice_json"],
                 "%s by %s, on the decision of %s." % ("Confirmed" if outcome == "confirmed_by_checker" else "Sent back", by, first["decided_by"]),
                 now(), outcome, note))


INFO_TABLE = """
CREATE TABLE IF NOT EXISTS review_info (
    info_id    INTEGER PRIMARY KEY,
    review_id  INTEGER NOT NULL,
    added_by   TEXT NOT NULL,
    text       TEXT NOT NULL,
    added_at   TEXT NOT NULL
)"""


def details(facts) -> tuple:
    """What a document says about who its client is, for comparing two documents:
    the name and every identifier typed on it. None when it has no name."""
    from agent.facts import normalize_name, usable

    if not facts.name:
        return None
    return (normalize_name(facts.name),) + tuple(
        (getattr(facts, a) or "").strip().upper() if usable(getattr(facts, a)) else "" for a in ("tax_id", "lei", "ticker", "code", "alias"))


def apply_to_same(con, item, facts, client_id: str, by: str, how: str) -> list:
    """Give the other OPEN documents that say exactly the same thing the same answer.

    "The same" is strict: the same name and the same tax id, LEI, ticker, client
    code and alias, including the same ones missing. The decision a maker made and
    a checker confirmed for one of them rests on nothing else, so asking both again
    for each copy would only repeat it. `how` says who did, for the audit note. Escalated
    items are left alone: each of those is waiting for its own checker.

    Returns [(review_id, file name)]. Does not commit."""
    from agent import actions
    from agent.facts import load_facts

    mine = details(facts)
    if mine is None:
        return []
    con.execute(TABLE)
    done = []
    for other in con.execute("SELECT q.*, q.review_id AS rid FROM review_queue q WHERE q.status = 'open' AND q.review_id <> ?",
                             (item["review_id"],)).fetchall():
        doc = con.execute("SELECT * FROM document WHERE doc_id = ?", (other["doc_id"],)).fetchone()
        if details(load_facts(doc)) != mine:
            continue
        actions.link_document(con, other["doc_id"], client_id)
        why = "same name and identifiers as review item %d, which %s for client %s" % (item["review_id"], how, client_id)
        con.execute("UPDATE review_queue SET status = 'approved', resolved_client_id = ?, resolved_by = ?, notes = ?, evidence_json = ?, "
                    "updated_at = ? WHERE review_id = ?",
                    (client_id, by, why, json.dumps(json.loads(other["evidence_json"]) + [why]), now(), other["review_id"]))
        con.execute("INSERT INTO aa_human_check (review_id, doc_id, decided_by, choice_json, answer_json, verdict, summary, concerns_json, "
                    "lookups_json, model, checked_at, outcome, note) VALUES (?, ?, ?, ?, NULL, 'not_checked', ?, '[]', '[]', NULL, ?, "
                    "'same_as_item', ?)",
                    (other["review_id"], other["doc_id"], by, json.dumps({"decision": "link_existing_client", "client_id": client_id}, sort_keys=True),
                     "Not decided separately: " + why + ".", now(), "same as review item %d" % item["review_id"]))
        done.append((other["review_id"], other["file_name"]))
    return done


def notes_for(con, review_id) -> list:
    """What people have added on this item, oldest first, as the models are given it."""
    if not con.execute("SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'review_info'").fetchone():
        return []
    return ["%s: %s" % (r["added_by"], r["text"]) for r in con.execute(
        "SELECT added_by, text FROM review_info WHERE review_id = ? ORDER BY info_id", (review_id,))]


def add_information(con, models, registry, master, facts, item, by: str, text: str) -> str:
    """Keep what a person knows on the item and, with the models on, ask the maker again with it.

    The information is a lead for the maker to verify, never an instruction to
    link. The item's candidates and evidence are updated with the new proposal.
    Returns what to tell the person. COMMITS."""
    from agent import steps
    from agent.pipeline import basis_of, offer_proposal

    con.execute(INFO_TABLE)
    con.execute("INSERT INTO review_info (review_id, added_by, text, added_at) VALUES (?, ?, ?, ?)", (item["review_id"], by, text, now()))
    state = {"candidates": json.loads(item["candidates_json"]),
             "evidence": [e for e in json.loads(item["evidence_json"]) if not e.startswith(("maker (", "maker's doubt"))]
                         + ["information from %s: %s" % (by, text)]}
    message = "information kept on review item %d" % item["review_id"]
    if models:
        notes = notes_for(con, item["review_id"])
        proposal = models.propose(facts, master, registry, notes)
        modelling.record(con, item["doc_id"], proposal, notes, basis=basis_of(steps.evaluate(facts, master, registry)))
        for c in state["candidates"]:                    # an earlier proposal is no longer the maker's
            c["why"] = c["why"].replace("the maker model's proposal; ", "").replace("the maker model's proposal", "an earlier proposal of the maker model")
        offer_proposal(state, master, proposal)
        message += ". The maker, asked again with it: %s. %s" % (
            describe(proposal["answer"]) if proposal["answer"] else "no usable answer", proposal["summary"])
    else:
        message += ". The models are off, so the maker was not asked again."
    con.execute("UPDATE review_queue SET candidates_json = ?, evidence_json = ?, updated_at = ? WHERE review_id = ?",
                (json.dumps(state["candidates"]), json.dumps(state["evidence"]), now(), item["review_id"]))
    con.commit()
    return message
