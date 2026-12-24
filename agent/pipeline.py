"""One run of the agent over every quarantined document.

    for each quarantined document:
        read its facts            (agent/facts.py)
        look it up                (agent/steps.py: the rung ladder, then the name and the public registry)

        1. DIRECT LOOKUP, code only
           an identifier on the document matches one active client and the name
           agrees: link it, close its queue row as auto_approved. No model.

        2. everything else goes to the MAKER (agent/models.py), when the models are on
           it proposes a client, a closed client to re-open, a new client, or "cannot tell"

        3. the proposal goes to a PERSON (the queue row stays open, proposal first)
           ... except when code can prove it from an identifier: every tax id, LEI
           and ticker on the document is one public-registry record with the same
           name (`identifier_proof`). Then the CHECKER decides the document blind,
           and if maker, code and checker all name the same answer it is applied.

The person's side of step 3, the checker on their approval and the second
person are in agent/human_check.py.

Without the models, step 1 still runs and everything else goes to a person with
the candidates code found.

The run repeats ("passes") while the master keeps changing, because a client
added for one document can be exactly what an earlier document was waiting for.
A pass that changes nothing in the master ends the run. The maker is asked
again about a document only when something it rested on has changed: the
information people added, or the records code finds near the document.

This function never commits. The caller commits, or rolls back for a dry run.
"""
from __future__ import annotations

import json
from collections import Counter

from agent import actions, steps
from agent import models as modelling
from agent.config import MAX_PASSES
from agent.db import now
from agent.facts import load_facts, usable
from agent.master import MasterIndex

DIRECT = "rung_match"            # the only decision code makes on its own
# What a rule that is no longer applied on its own is called in the queue.
HELD = {"master_name_match": "name_match_only",
        "new_listed_identifier_match": "registry_match_unconfirmed",
        "registry_match_existing_client": "registry_match_unconfirmed"}


def quarantined_documents(con) -> list:
    """Quarantined documents the agent may work on: not the ones a person rejected."""
    return con.execute(
        """
        SELECT d.* FROM document d
        LEFT JOIN review_queue q ON q.doc_id = d.doc_id
        WHERE d.unresolved = 1 AND coalesce(q.status, 'open') = 'open'
        ORDER BY d.doc_id
        """).fetchall()


def richness(facts) -> int:
    """Documents that say the most go first: a tax id, LEI or ticker can prove a
    newly listed company, and the client it creates helps the documents after it."""
    strong = usable(facts.tax_id) + usable(facts.lei) + usable(facts.ticker)
    return -(2 * strong + usable(facts.code) + usable(facts.alias))


def identifier_proof(state):
    """The answer code can PROVE from an identifier, or None.

    Proven means: the document carries a tax id, LEI or ticker, every one of them
    is the same public-registry record, the name on the document is that record's
    name, and the record is either a new active listed company or one active
    client (agent/steps.py, decide_step). A match by name alone is never proof."""
    d = state["decision"]
    if not (state.get("registry") or {}).get("by_id"):
        return None
    if d["reason"] == "new_listed_identifier_match":
        return {"decision": "add_new_client", "registry_id": d["create"]["registry_id"], "client_type": "listed"}
    if d["reason"] == "registry_match_existing_client":
        return {"decision": "link_existing_client", "client_id": d["client_id"]}
    return None


def basis_of(state) -> str:
    """What code found for a document, as text: the rules' finding and the records near it.
    A maker's proposal stands for as long as this does."""
    d = state["decision"]
    target = d["create"]["registry_id"] if d.get("create") else d.get("client_id")
    near = sorted("%s:%s" % (c["kind"], c.get("client_id") or c["record"]["registry_id"]) for c in state["candidates"])
    return json.dumps([d["reason"], target, near])


def information(con, doc_id) -> list:
    """What people have added on this document's review item, oldest first."""
    if not con.execute("SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'review_info'").fetchone():
        return []
    return ["%s: %s" % (r["added_by"], r["text"]) for r in con.execute(
        "SELECT i.added_by, i.text FROM review_info i JOIN review_queue q ON q.review_id = i.review_id "
        "WHERE q.doc_id = ? ORDER BY i.info_id", (doc_id,))]


def hold_for_person(state, master) -> dict:
    """Turn what the rules found into a review item: their own pick stays on offer as the first candidate."""
    d = state["decision"]
    if d["outcome"] == "review":
        return state
    if d["outcome"] == "auto_link":
        row = master.active_rows[d["client_id"]]
        why = "the only active client with this exact name" if d["reason"] == "master_name_match" else "matched through the public registry"
        state["candidates"] = [c for c in state["candidates"] if not (c["kind"] == "master_active" and c.get("client_id") == row["client_id"])]
        steps._add_master_candidate(state, row, "master_active", why)
        state["candidates"].insert(0, state["candidates"].pop())
    state["evidence"].append("the rules found a match (%s), which is not applied without a person or the checker" % d["reason"])
    state["decision"] = {"outcome": "review", "reason": HELD[d["reason"]], "rung": None, "client_id": None, "create": None, "enrich": {}}
    return state


def offer_proposal(state, master, proposal) -> None:
    """Put the maker's proposal on the review item: in the evidence, and as the first candidate when it names a record."""
    answer = proposal["answer"]
    if answer is None:
        state["evidence"].append("maker (%s): no usable answer (%s)" % (proposal["model"], proposal["summary"]))
        return
    state["evidence"].append("maker (%s) proposes: %s. %s" % (proposal["model"], modelling.describe(answer), proposal["summary"]))
    state["evidence"] += ["maker's doubt: %s" % c for c in proposal["concerns"]]
    client_id = (answer.get("client_id") or "").strip().upper()
    found = None
    if answer["decision"] == "link_existing_client" and client_id in master.active_rows:
        found = ("master_active", lambda c: c.get("client_id") == client_id,
                 lambda: steps._add_master_candidate(state, master.active_rows[client_id], "master_active", ""))
    elif answer["decision"] == "reopen_closed_client" and client_id in master.closed_rows:
        found = ("master_closed", lambda c: c.get("client_id") == client_id,
                 lambda: steps._add_master_candidate(state, master.closed_rows[client_id], "master_closed", ""))
    elif answer["decision"] == "add_new_client" and answer.get("registry_id"):
        record = proposal.get("records", {}).get(answer["registry_id"])
        found = ("registry", lambda c: c["record"]["registry_id"] == answer["registry_id"],
                 (lambda: steps._add_registry_candidate(state, dict(record, exact=False, score=0.0), master)) if record else None)
    if not found:
        return
    kind, is_it, add = found
    at = next((i for i, c in enumerate(state["candidates"]) if c["kind"] == kind and is_it(c)), None)
    if at is None and add:
        add()
        at = len(state["candidates"]) - 1
    if at is not None:
        c = state["candidates"].pop(at)
        c["why"] = "the maker model's proposal" + ("; " + c["why"] if c["why"] and not c["why"].startswith("the maker model's proposal") else "")
        state["candidates"].insert(0, c)


def run_agent(con, registry, evaluate=steps.evaluate, models=None) -> dict:
    """Process the queue once. `evaluate` is the lookup-and-rules function, so the
    LangGraph comparison can swap its own in and reuse everything else.
    `models` is the maker and checker (agent/models.py), or None to run without them."""
    run_id = con.execute("INSERT INTO aa_run (started_at, registry) VALUES (?, ?)", (now(), registry.label)).lastrowid
    all_facts = {row["doc_id"]: load_facts(row) for row in quarantined_documents(con)}
    final = {}                                   # doc_id -> (pass number, state, client id)
    proposals = {}                               # doc_id -> (what it rested on, the maker's proposal)
    checked = {}                                 # doc_id -> the checker's answer, asked once per run
    checks = Counter()                           # the checker's verdicts on proven proposals
    reused = 0
    passes = 0
    for pass_no in range(1, MAX_PASSES + 1):
        passes = pass_no
        master = MasterIndex(con)
        master_changed = False
        pending = [f for f in all_facts.values() if f.doc_id not in final or final[f.doc_id][1]["decision"]["outcome"] == "review"]
        pending.sort(key=lambda f: (richness(f), f.doc_id))
        if models:
            # Proposals do not depend on each other: ask for all of this pass's at
            # once. Looking up is cheap and writes nothing, so it is simply done twice.
            ask = []
            based = {}
            for f in pending:
                draft = evaluate(f, master, registry)
                basis = basis_of(draft)
                if draft["decision"]["reason"] == DIRECT or proposals.get(f.doc_id, ("",))[0] == basis:
                    continue                                 # code settles it, or nothing changed since it was asked
                notes = information(con, f.doc_id)
                kept = modelling.stored_proposal(con, f.doc_id, notes, basis)
                if kept:
                    proposals[f.doc_id] = (basis, kept)
                    reused += 1
                else:
                    ask.append((f, notes))
                    based[f.doc_id] = basis
            for (_f, notes), (doc_id, proposal) in zip(ask, modelling_results(models, ask, master, registry)):
                modelling.record(con, doc_id, proposal, notes, run_id, basis=based[doc_id])
                proposals[doc_id] = (based[doc_id], proposal)
        for facts in pending:
            state = evaluate(facts, master, registry)
            client_id = None
            if state["decision"]["reason"] != DIRECT:
                rule = dict(state["decision"])                   # what the rules alone would have done
                proof = identifier_proof(state)
                state = hold_for_person(state, master)
                notes = information(con, facts.doc_id)
                state["evidence"] += ["information from %s" % n for n in notes]
                proposal = proposals.get(facts.doc_id, (None, None))[1] if models else None
                if proposal:
                    offer_proposal(state, master, proposal)
                if proposal and proof:
                    if proposal["answer"] is None or modelling.compare(proof, proposal["answer"])[0] != "agree":
                        state["evidence"].append("code can prove %s from the identifiers, and the maker did not propose that" % modelling.describe(proof))
                    else:
                        if facts.doc_id not in checked:
                            check = models.check(facts, master, registry, notes)
                            verdict, difference = modelling.check_verdict(proof, check)
                            modelling.record(con, facts.doc_id, check, notes, run_id, compared_with=proof, verdict=verdict)
                            checks[verdict] += 1
                            checked[facts.doc_id] = (json.dumps(proof, sort_keys=True), check, verdict, difference)
                        was, check, verdict, difference = checked[facts.doc_id]
                        if was != json.dumps(proof, sort_keys=True):
                            verdict, difference = modelling.check_verdict(proof, check)
                        if verdict == "agree":
                            state["evidence"].append("checker (%s) reached the same answer without seeing it, after %d lookup(s): %s" % (
                                check["model"], len(check["lookups"]), check["summary"]))
                            state["evidence"].append("proven by identifier, proposed by the maker and confirmed by the checker: applied without a person")
                            state["decision"] = rule
                        else:
                            state["evidence"].append("checker (%s): %s. %s" % (check["model"], verdict, difference or check["summary"]))
                            state["evidence"] += ["checker's doubt: %s" % c for c in check["concerns"]]
            if state["decision"]["outcome"] == "review":
                actions.save_review_item(con, run_id, state, "open")
            else:
                client_id, changed = actions.apply_decision(con, state)
                actions.save_review_item(con, run_id, state, "auto_approved", client_id)
                if changed:
                    master = MasterIndex(con)    # the next document sees the new client
                    master_changed = True
            final[facts.doc_id] = (pass_no, state, client_id)
        if not master_changed:
            break

    stamp = now()
    for doc_id, (pass_no, state, client_id) in final.items():
        d = state["decision"]
        con.execute(
            "INSERT INTO aa_decision (run_id, doc_id, pass_no, outcome, rung, reason, client_id, evidence_json, decided_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (run_id, doc_id, pass_no, d["outcome"], d["rung"], d["reason"], client_id,
             json.dumps(state["evidence"]), stamp))
    summary = {
        "run_id": run_id, "documents": len(final), "passes": passes,
        "registry_calls": getattr(registry, "calls", None),
        "models": {"model": models.label, "maker_asked": models.calls["maker"], "maker_reused": reused,
                   "checker_asked": models.calls["checker"], "checker_verdicts": dict(checks)} if models else None,
        "outcomes": dict(Counter(s["decision"]["outcome"] for _p, s, _c in final.values())),
        "by_reason": dict(Counter("%s / %s" % (s["decision"]["outcome"], s["decision"]["reason"]) for _p, s, _c in final.values())),
        "by_rung": dict(Counter(s["decision"]["rung"] for _p, s, _c in final.values() if s["decision"]["rung"])),
    }
    con.execute("UPDATE aa_run SET finished_at = ?, passes = ?, summary_json = ? WHERE run_id = ?",
                (now(), passes, json.dumps(summary), run_id))
    return summary


def resolve_direct(con) -> list:
    """Step 1 only, over the open items: link every document whose identifier now matches one active client.

    Run right after a person's approval, because an approval can add or re-open
    a client and that settles its other documents. Master lookups only: no
    registry call and no model. Returns [(review_id, file name, client id)].
    Does not commit."""
    run_id = con.execute("INSERT INTO aa_run (started_at, registry) VALUES (?, ?)", (now(), "direct lookup after an approval")).lastrowid
    master = MasterIndex(con)
    done = []
    for row in quarantined_documents(con):
        facts = load_facts(row)
        state = steps.ladder_step(steps.new_state(facts), master)
        if not state["decision"] or state["decision"]["reason"] != DIRECT:
            continue
        state["evidence"].append("matched by identifier after an approval changed the client master")
        client_id, changed = actions.apply_decision(con, state)
        actions.save_review_item(con, run_id, state, "auto_approved", client_id)
        d = state["decision"]
        con.execute(
            "INSERT INTO aa_decision (run_id, doc_id, pass_no, outcome, rung, reason, client_id, evidence_json, decided_at) "
            "VALUES (?, ?, 1, ?, ?, ?, ?, ?, ?)",
            (run_id, facts.doc_id, d["outcome"], d["rung"], d["reason"], client_id, json.dumps(state["evidence"]), now()))
        review_id = con.execute("SELECT review_id FROM review_queue WHERE doc_id = ?", (facts.doc_id,)).fetchone()[0]
        done.append((review_id, facts.file_name, client_id))
        if changed:
            master = MasterIndex(con)
    con.execute("UPDATE aa_run SET finished_at = ?, passes = 1, summary_json = ? WHERE run_id = ?",
                (now(), json.dumps({"run_id": run_id, "documents": len(done), "kind": "direct lookup after an approval"}), run_id))
    return done


def modelling_results(models, ask, master, registry) -> list:
    """[(doc_id, proposal)] in the order asked."""
    got = models.propose_many(ask, master, registry)
    return [(f.doc_id, got[f.doc_id]) for f, _notes in ask]
