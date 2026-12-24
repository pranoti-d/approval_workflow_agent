"""Command line for the agent.

    python -m agent.cli run [--dry-run] [--registry-url URL | --live] [--models]
    python -m agent.cli lookup [--live] [--name NAME] [--ticker T] [--lei L] [--tax-id X]
    python -m agent.cli report
    python -m agent.cli check
    python -m agent.cli review list [--all]
    python -m agent.cli review show ID
    python -m agent.cli review approve ID (--candidate N | --client-id C0001 | --new-client TYPE) [--by NAME] [--note TEXT] [--models]
    python -m agent.cli review info ID --text TEXT [--by NAME] [--models]
    python -m agent.cli review reject ID --note TEXT [--by NAME]
    python -m agent.cli review confirm ID [--by NAME] [--note TEXT]          (the checker: applies the maker's decision)
    python -m agent.cli review return ID --note TEXT [--by NAME]            (the checker: sends it back)
    python -m agent.cli user add NAME | user list | user remove NAME      (the review screen's sign-in)
"""
from __future__ import annotations

import argparse
import json
import os

from agent import actions, config
from agent.config import CLIENT_TYPES, HUMAN_BATCH
from agent.db import allow_escalated, connect, now
from agent.env import load_env
from agent.facts import load_facts, usable
from agent.pipeline import run_agent
from agent.registry import CachedRegistry, HttpRegistry, LocalRegistry, ask_all


def print_counts(title, counts):
    print(title)
    for key, n in sorted(counts.items(), key=lambda kv: (-kv[1], kv[0])):
        print("    %-58s %4d" % (key, n))


# --------------------------------------------------------------------------- #
def open_registry(args):
    """The registry the command line asked for: live, the HTTP stub, or the local file."""
    if getattr(args, "live", False):
        from agent.live_registry import LiveRegistry

        user_agent = os.environ.get("SEC_USER_AGENT", "").strip()
        if not user_agent:
            raise SystemExit("--live calls SEC EDGAR, which asks every client to identify itself.\n"
                             "Set SEC_USER_AGENT to your name or organisation and a contact email, for example:\n"
                             "    export SEC_USER_AGENT='Your Name you@example.com'")
        return LiveRegistry(user_agent)
    if getattr(args, "registry_url", None):
        return HttpRegistry(args.registry_url)
    if not config.REGISTRY_FILE.exists():
        raise SystemExit("no registry at %s - run `make seed` first" % config.REGISTRY_FILE)
    return LocalRegistry(config.REGISTRY_FILE)


def cmd_lookup(args):
    """Ask the registry what it knows, without touching the database."""
    registry = open_registry(args)
    identifiers = {kind: value for kind, value in (("tax_id", args.tax_id), ("lei", args.lei), ("ticker", args.ticker)) if value}
    if not identifiers and not args.name:
        raise SystemExit("give at least one of --name, --ticker, --lei, --tax-id")
    answers = ask_all(registry, identifiers, args.name or "")
    for title, records in [("%s %s" % (k, identifiers[k]), v) for k, v in answers["by_id"].items()] + (
            [("name '%s'" % args.name, answers["by_name"])] if args.name else []):
        print("%s via %s: %d record(s)" % (title, registry.label, len(records)))
        for r in records:
            print("    %-15s %-40s %s, %s%s" % (r["registry_id"], r["registered_name"][:40], r["listing"], r["status"],
                                             "  (name %s, score %.2f)" % ("exact" if r["exact"] else "close", r["score"])
                                             if "score" in r else ""))
            print("    %-15s tax id %s  LEI %s  ticker %s" % ("", r["tax_id"] or "-", r.get("lei") or "-", r.get("ticker") or "-"))


def make_models():
    try:
        from agent.models import ClaudeModels
    except ImportError:
        raise SystemExit("--models needs the anthropic package: use the `-models` make targets, or `uv sync --group reviewer`") from None
    try:
        return ClaudeModels()
    except ImportError:
        raise SystemExit("--models needs the anthropic package: use the `-models` make targets, or `uv sync --group reviewer`") from None


def cmd_run(args):
    registry = open_registry(args)
    models = make_models() if getattr(args, "models", False) else None
    con = connect()
    summary = run_agent(con, CachedRegistry(registry), models=models)
    added = con.execute("SELECT count(*) FROM client_master WHERE client_id LIKE 'A____'").fetchone()[0]
    print("run #%d: %d quarantined document(s), %d pass(es), %s registry call(s) via %s" % (
        summary["run_id"], summary["documents"], summary["passes"], summary["registry_calls"], registry.label))
    if summary["models"]:
        m = summary["models"]
        print("models (%s): maker asked about %d document(s), %d earlier proposal(s) still stand; "
              "checker asked about %d proven by identifier: %s" % (
                  m["model"], m["maker_asked"], m["maker_reused"], m["checker_asked"],
                  ", ".join("%d %s" % (n, v) for v, n in sorted(m["checker_verdicts"].items())) or "none"))
    else:
        print("models off: only exact identifier matches are applied; everything else waits for a person")
    print_counts("outcome", summary["outcomes"])
    print_counts("outcome / reason", summary["by_reason"])
    print_counts("auto-approved by rung", summary["by_rung"])
    print("clients in the master that the agent added, in total: %d" % added)
    if args.dry_run:
        con.rollback()
        print("\nDRY RUN: nothing was written. Run without --dry-run to apply.")
    else:
        con.commit()
        print("\napplied. `make check` verifies the result; `make review` lists what is left for a person.")


# --------------------------------------------------------------------------- #
def cmd_report(_args):
    con = connect(readonly=True)
    total = con.execute("SELECT count(*) FROM aa_baseline").fetchone()[0]
    print("quarantined when the database was seeded: %d" % total)
    print_counts("review queue by status", {r[0]: r[1] for r in con.execute(
        "SELECT status, count(*) FROM review_queue GROUP BY status")})
    print_counts("auto-approved by rung", {r[0]: r[1] for r in con.execute(
        "SELECT rung, count(*) FROM review_queue WHERE status = 'auto_approved' GROUP BY rung")})
    print_counts("open, by reason", {r[0]: r[1] for r in con.execute(
        "SELECT reason, count(*) FROM review_queue WHERE status = 'open' GROUP BY reason")})
    print("master changes by the agent and by reviewers")
    for r in con.execute("SELECT batch, action, count(*) FROM master_change_log WHERE batch IN ('auto_approval', 'human_review') "
                         "GROUP BY batch, action ORDER BY batch, action"):
        print("    %-14s %-22s %4d" % (r[0], r[1], r[2]))


# --------------------------------------------------------------------------- #
CHECKS = (
    ("every quarantined document has exactly one queue row",
     "SELECT (SELECT count(*) FROM aa_baseline) - (SELECT count(*) FROM review_queue q JOIN aa_baseline b USING (doc_id)), "
     "(SELECT count(*) FROM review_queue) - (SELECT count(*) FROM aa_baseline)"),
    ("every auto_approved / approved row is linked to that ACTIVE client",
     "SELECT count(*), 0 FROM review_queue q JOIN document d USING (doc_id) "
     "WHERE q.status IN ('auto_approved', 'approved') AND (d.unresolved <> 0 OR d.client_id IS NOT q.resolved_client_id "
     "OR NOT EXISTS (SELECT 1 FROM client_master m WHERE m.client_id = d.client_id AND m.status = 'active'))"),
    ("every open / escalated / rejected row is still quarantined",
     "SELECT count(*), 0 FROM review_queue q JOIN document d USING (doc_id) "
     "WHERE q.status IN ('open', 'escalated', 'rejected') AND (d.unresolved <> 1 OR d.client_id IS NOT NULL)"),
    ("no document left quarantine without a decided queue row",
     "SELECT count(*), 0 FROM aa_baseline b JOIN document d USING (doc_id) LEFT JOIN review_queue q USING (doc_id) "
     "WHERE d.unresolved = 0 AND coalesce(q.status, '') NOT IN ('auto_approved', 'approved')"),
    ("every client the agent added has a change-log row and a tax id",
     "SELECT count(*), 0 FROM client_master m WHERE m.client_id LIKE 'A____' AND (coalesce(m.tax_id, '') = '' "
     "OR NOT EXISTS (SELECT 1 FROM master_change_log l WHERE l.client_id = m.client_id AND l.action = 'added'))"),
    ("no code, alias, tax id, LEI or ticker is shared by two different active clients",
     "SELECT (SELECT count(*) FROM (SELECT client_code FROM client_master WHERE status = 'active' AND client_code <> '' "
     "GROUP BY client_code HAVING count(DISTINCT client_id) > 1)) + "
     "(SELECT count(*) FROM (SELECT alias FROM client_master WHERE status = 'active' AND alias <> '' "
     "GROUP BY alias HAVING count(DISTINCT client_id) > 1)), "
     "(SELECT count(*) FROM (SELECT tax_id FROM client_master WHERE status = 'active' AND coalesce(tax_id, '') <> '' "
     "GROUP BY tax_id HAVING count(DISTINCT client_id) > 1)) + "
     "(SELECT count(*) FROM (SELECT lei FROM client_master WHERE status = 'active' AND lei <> '' "
     "GROUP BY lei HAVING count(DISTINCT client_id) > 1)) + "
     "(SELECT count(*) FROM (SELECT ticker FROM client_master WHERE status = 'active' AND ticker <> '' "
     "GROUP BY ticker HAVING count(DISTINCT client_id) > 1))"),
    ("every client the agent added on its own is a listed company",
     "SELECT count(*), 0 FROM client_master m WHERE m.client_id LIKE 'A____' AND m.client_type <> 'listed'"),
)


def cmd_check(_args):
    """Read-only. Each check counts rows that break a rule: 0 and 0 is OK."""
    con = connect(readonly=True)
    if not con.execute("SELECT count(*) FROM aa_run WHERE finished_at IS NOT NULL").fetchone()[0]:
        raise SystemExit("no finished run yet - `make run` first")
    failed = 0
    for title, sql in CHECKS:
        a, b = con.execute(sql).fetchone()
        ok = a == 0 and b == 0
        failed += not ok
        print("%-8s %s%s" % ("OK" if ok else "MISMATCH", title, "" if ok else "  (%s, %s)" % (a, b)))
    q = dict(con.execute("SELECT status, count(*) FROM review_queue GROUP BY status").fetchall())
    total = con.execute("SELECT count(*) FROM aa_baseline").fetchone()[0]
    print("\n%d quarantined = %d auto_approved + %d approved + %d open + %d escalated + %d rejected" % (
        total, q.get("auto_approved", 0), q.get("approved", 0), q.get("open", 0), q.get("escalated", 0), q.get("rejected", 0)))
    if failed or sum(q.values()) != total:
        raise SystemExit("CHECK FAILED")


# --------------------------------------------------------------------------- #
def get_item(con, review_id, must_be_open=True):
    """An item a person may still decide: open, or escalated to a second person."""
    item = con.execute("SELECT * FROM review_queue WHERE review_id = ?", (review_id,)).fetchone()
    if item is None:
        raise SystemExit("no review item %s" % review_id)
    if must_be_open and item["status"] not in ("open", "escalated"):
        raise SystemExit("review item %s is already %s" % (review_id, item["status"]))
    return item


def pending_check(con, item, by):
    """The maker's decision an item is waiting on, after making sure it IS waiting and `by` is someone else."""
    from agent import human_check

    if item["status"] != "escalated":
        raise SystemExit("review item %d is not pending checker review" % item["review_id"])
    first = human_check.escalation(con, item["review_id"])
    if first is None:
        raise SystemExit("review item %d has no recorded decision to check" % item["review_id"])
    if human_check.same_person(first["decided_by"], by):
        raise SystemExit("review item %d is waiting on %s's own decision: a different person has to check it" % (
            item["review_id"], first["decided_by"]))
    return first


def must_be_open(item):
    if item["status"] == "escalated":
        raise SystemExit("review item %d is pending checker review: confirm it or send it back (`review confirm`, `review return`)"
                         % item["review_id"])


def taken_code_or_alias(con, facts):
    """(column, value, client id) when the document's client code or alias already belongs to an ACTIVE client, else None.
    A new client is never added over one: two active clients with one code is a duplicate in the making."""
    for column, value in (("client_code", facts.code), ("alias", facts.alias)):
        row = usable(value) and con.execute(
            "SELECT client_id FROM client_master WHERE status = 'active' AND %s = ?" % column, (value,)).fetchone()
        if row:
            return column.replace("_", " "), value, row["client_id"]
    return None


def refuse_duplicate(con, facts):
    taken = taken_code_or_alias(con, facts)
    if taken:
        raise SystemExit("%s %s on the document already belongs to active client %s. If this is that client, link to it. "
                         "If it is a different client, the document carries the wrong %s: add that as information or send it "
                         "back to its source; a new client is not added over an existing one." % (taken[0], taken[1], taken[2], taken[0]))


def cmd_review_list(args):
    con = connect(readonly=True)
    where = "" if args.all else "WHERE status IN ('open', 'escalated')"
    print("%-4s %-10s %-20s %-14s %-26s %-28s %s" % ("id", "source", "file", "status", "reason", "name on document", "candidates"))
    for r in con.execute("SELECT * FROM review_queue %s ORDER BY status, reason, review_id" % where):
        print("%-4d %-10s %-20s %-14s %-26s %-28s %d" % (
            r["review_id"], r["source"], r["file_name"], r["status"], r["reason"], (r["doc_name"] or "-")[:28],
            len(json.loads(r["candidates_json"]))))


def cmd_review_show(args):
    con = connect(readonly=True)
    item = get_item(con, args.id, must_be_open=False)
    doc = con.execute("SELECT * FROM document WHERE doc_id = ?", (item["doc_id"],)).fetchone()
    print("review item %d: %s/%s  status=%s  reason=%s" % (
        item["review_id"], item["source"], item["file_name"], item["status"], item["reason"]))
    print("  on the document: name=%r code=%r alias=%r tax id=%r LEI=%r ticker=%r" % (
        item["doc_name"], doc["client_code_raw"], doc["alias_raw"], doc["tax_id_raw"], doc["lei_raw"], doc["ticker_raw"]))
    if item["resolved_client_id"]:
        print("  resolved to %s by %s" % (item["resolved_client_id"], item["resolved_by"]))
    print("  evidence:")
    for line in json.loads(item["evidence_json"]):
        print("    - %s" % line)
    candidates = json.loads(item["candidates_json"])
    print("  candidates:%s" % ("" if candidates else " none"))
    for n, c in enumerate(candidates, 1):
        print("    %d. [%s] %s  %s  tax id %s%s" % (
            n, c["kind"], c.get("client_id", "(registry)"), c["client_name"], c["tax_id"],
            "".join("  %s %s" % (k, c[k]) for k in ("ticker", "lei") if c.get(k))))
        print("       %s" % c["why"])
    if item["notes"]:
        print("  notes: %s" % item["notes"])


def approval_plan(con, item, doc, args) -> tuple:
    """What the person chose, worked out WITHOUT writing anything:
    (choice, apply). `choice` is the decision in plain terms, for the independent
    check; `apply()` carries it out and returns the client id."""
    if args.client_id:
        client_id = args.client_id.strip().upper()
        if not con.execute("SELECT 1 FROM client_master WHERE client_id = ? AND status = 'active'", (client_id,)).fetchone():
            raise SystemExit("client %s is not an active client in the master" % client_id)
        return {"decision": "link_existing_client", "client_id": client_id}, lambda: client_id
    if args.new_client:
        # add the client from what the document says: an unlisted company or a
        # person, which no public registry can vouch for
        facts = load_facts(doc)
        if not facts.name:
            raise SystemExit("review item %d has no client name on the document: there is nothing to add" % args.id)
        for column in ("tax_id", "lei", "ticker"):
            value = getattr(facts, column)
            taken = usable(value) and con.execute(
                "SELECT client_id FROM client_master WHERE status = 'active' AND %s = ?" % column, (value,)).fetchone()
            if taken:
                raise SystemExit("%s %s already belongs to active client %s: use --client-id" % (
                    column, value, taken["client_id"]))
        refuse_duplicate(con, facts)
        return ({"decision": "add_new_client", "registry_id": "", "client_type": args.new_client},
                lambda: actions.create_client(con, facts, HUMAN_BATCH, client_type=args.new_client))
    candidates = json.loads(item["candidates_json"])
    if not 1 <= args.candidate <= len(candidates):
        raise SystemExit("review item %d has %d candidate(s)" % (args.id, len(candidates)))
    c = candidates[args.candidate - 1]
    link = lambda client_id: ({"decision": "link_existing_client", "client_id": client_id}, lambda: client_id)  # noqa: E731
    if c["kind"] == "master_active":
        return link(c["client_id"])
    if c["kind"] == "master_closed":
        closed = con.execute("SELECT * FROM client_master WHERE client_id = ? AND status = 'closed'",
                             (c["client_id"],)).fetchone()
        active = con.execute("SELECT client_id FROM client_master WHERE status = 'active' AND tax_id = ?",
                             (closed["tax_id"],)).fetchone()
        if active:
            return link(active["client_id"])
        return ({"decision": "reopen_closed_client", "client_id": closed["client_id"]},
                lambda: actions.reonboard_client(con, closed, HUMAN_BATCH))
    # a registry record
    active = con.execute("SELECT client_id FROM client_master WHERE status = 'active' AND tax_id = ?",
                         (c["tax_id"],)).fetchone()
    if active:
        return link(active["client_id"])
    record = c["record"]
    refuse_duplicate(con, load_facts(doc))
    return ({"decision": "add_new_client", "registry_id": record["registry_id"],
             "client_type": "listed" if record.get("listing") == "listed" else "unlisted"},
            lambda: actions.create_client(con, load_facts(doc), HUMAN_BATCH, record=record))


def cmd_review_approve(args):
    """A maker picks the client. Nothing is applied: the item goes to checker
    review, and a different person confirms it (`review confirm`) or sends it back.

    With --models the checker model decides the document blind first, and its
    verdict is shown to the checker as advice (agent/human_check.py)."""
    from agent import human_check
    from agent.master import MasterIndex

    con = connect()
    item = get_item(con, args.id)
    must_be_open(item)
    doc = con.execute("SELECT * FROM document WHERE doc_id = ?", (item["doc_id"],)).fetchone()
    choice, _apply = approval_plan(con, item, doc, args)          # also refuses a pick that cannot be carried out
    pick = {"candidate": args.candidate, "client_id": args.client_id, "new_client": args.new_client}
    allow_escalated(con)
    models = make_models() if getattr(args, "models", False) else None
    print(human_check.propose(con, models, CachedRegistry(open_registry(args)), MasterIndex(con), load_facts(doc),
                              item, choice, pick, args.by, args.note))


def cmd_review_confirm(args):
    """The checker agrees with the maker's decision: it is applied now, with everything it settles."""
    from agent import human_check
    from agent.pipeline import resolve_direct

    con = connect()
    item = get_item(con, args.id)
    first = pending_check(con, item, args.by)
    proposed = json.loads(first["choice_json"])
    pick = proposed.pop("pick", None) or {}
    note = "; ".join(x for x in ("decided by %s, confirmed by %s" % (first["decided_by"], args.by), first["note"], args.note) if x)
    human_check.record_outcome(con, item, first, args.by, "confirmed_by_checker", args.note)
    if proposed["decision"] == "reject":
        con.execute("UPDATE review_queue SET status = 'rejected', resolved_by = ?, notes = ?, updated_at = ? WHERE review_id = ?",
                    (args.by, note, now(), args.id))
        con.commit()
        print("review item %d rejected: proposed by %s, confirmed by %s. %s/%s stays quarantined and the agent will not look at it again" % (
            args.id, first["decided_by"], args.by, item["source"], item["file_name"]))
        return
    doc = con.execute("SELECT * FROM document WHERE doc_id = ?", (item["doc_id"],)).fetchone()
    choice, apply = approval_plan(con, item, doc, argparse.Namespace(
        id=args.id, candidate=pick.get("candidate"), client_id=pick.get("client_id"), new_client=pick.get("new_client")))
    if choice != proposed:
        raise SystemExit("the records changed since %s decided (it was: %s; it would now be: %s). Send it back to be decided again." % (
            first["decided_by"], human_check.describe(proposed), human_check.describe(choice)))
    client_id = apply()
    actions.link_document(con, item["doc_id"], client_id)
    con.execute("UPDATE review_queue SET status = 'approved', resolved_client_id = ?, resolved_by = ?, notes = ?, "
                "updated_at = ? WHERE review_id = ?", (client_id, args.by, note, now(), args.id))
    # one decision should not have to be made five times: settle the other documents it settles
    by_identifier = resolve_direct(con)                                   # the master changed: step 1 again
    same = human_check.apply_to_same(con, item, load_facts(doc), client_id, args.by,
                                     "%s decided and %s confirmed" % (first["decided_by"], args.by))
    con.commit()
    print("review item %d approved: %s/%s -> client %s (decided by %s, confirmed by %s)" % (
        args.id, item["source"], item["file_name"], client_id, first["decided_by"], args.by))
    if by_identifier:
        print("%d other document(s) now match a client by identifier and were linked: %s" % (
            len(by_identifier), ", ".join("item %d to %s" % (r, c) for r, _f, c in by_identifier)))
    if same:
        print("%d other document(s) say exactly the same and were approved with this one for client %s: %s" % (
            len(same), client_id, ", ".join("item %d" % r for r, _f in same)))


def cmd_review_return(args):
    """The checker does not agree: the item goes back to be decided again, with the reason."""
    from agent import human_check

    con = connect()
    item = get_item(con, args.id)
    first = pending_check(con, item, args.by)
    human_check.record_outcome(con, item, first, args.by, "returned_to_maker", args.note)
    con.execute("UPDATE review_queue SET status = 'open', updated_at = ? WHERE review_id = ?", (now(), args.id))
    con.commit()
    print("review item %d sent back by %s: %s's decision was not applied, and the item is open again. Reason: %s" % (
        args.id, args.by, first["decided_by"], args.note))


def cmd_review_info(args):
    """A person adds what they know. With --models the maker is asked again with it."""
    from agent import human_check
    from agent.master import MasterIndex

    con = connect()
    item = get_item(con, args.id)
    doc = con.execute("SELECT * FROM document WHERE doc_id = ?", (item["doc_id"],)).fetchone()
    models = make_models() if getattr(args, "models", False) else None
    print(human_check.add_information(con, models, CachedRegistry(open_registry(args)), MasterIndex(con), load_facts(doc),
                                      item, args.by, args.text))


def cmd_review_reject(args):
    """A maker proposes to reject. Like an approval, it waits for a checker to confirm it."""
    from agent import human_check

    con = connect()
    item = get_item(con, args.id)
    must_be_open(item)
    allow_escalated(con)
    print(human_check.propose(con, None, None, None, None, item, {"decision": "reject"}, {}, args.by, args.note))


def cmd_user(args):
    """The review screen's users (agent/auth.py). The password is asked for here, never passed on the command line."""
    import getpass

    from agent import auth

    con = auth.connect()
    if args.action == "list":
        rows = auth.list_users(con)
        for r in rows:
            print("%-24s added %s%s" % (r["display_name"], r["created_at"], "  (locked until %s)" % r["locked_until"] if r["locked_until"] else ""))
        if not rows:
            print("no users yet: `python -m agent.cli user add NAME`")
    elif args.action == "remove":
        print("removed %s" % args.name if auth.remove_user(con, args.name) else "no user %s" % args.name)
    else:
        password = getpass.getpass("password for %s (at least %d characters): " % (args.name, auth.MIN_PASSWORD))
        if password != getpass.getpass("again: "):
            raise SystemExit("the two passwords differ: nothing was changed")
        try:
            print("user %s can now sign in to the review screen" % auth.add_user(con, args.name, password))
        except ValueError as exc:
            raise SystemExit(str(exc)) from None


# --------------------------------------------------------------------------- #
def main():
    load_env()                                   # CLAUDE_API_KEY, SEC_USER_AGENT from .env, if present
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="command", required=True)
    p = sub.add_parser("run")
    p.add_argument("--dry-run", action="store_true", help="decide everything, write nothing")
    source = p.add_mutually_exclusive_group()
    source.add_argument("--registry-url", help="use the HTTP registry stub, e.g. http://127.0.0.1:8765")
    source.add_argument("--live", action="store_true", help="use the real EDGAR and GLEIF (needs SEC_USER_AGENT)")
    p.add_argument("--models", "--reviewer", dest="models", action="store_true",
                   help="switch the maker and checker models on (--reviewer is the old name)")
    p.set_defaults(func=cmd_run)
    p = sub.add_parser("lookup", help="ask the registry about a name or an identifier")
    p.add_argument("--live", action="store_true", help="ask the real EDGAR and GLEIF (needs SEC_USER_AGENT)")
    p.add_argument("--name")
    p.add_argument("--ticker")
    p.add_argument("--lei")
    p.add_argument("--tax-id")
    p.set_defaults(func=cmd_lookup)
    sub.add_parser("report").set_defaults(func=cmd_report)
    sub.add_parser("check").set_defaults(func=cmd_check)
    review = sub.add_parser("review").add_subparsers(dest="action", required=True)
    p = review.add_parser("list")
    p.add_argument("--all", action="store_true", help="include rows that are already decided")
    p.set_defaults(func=cmd_review_list)
    p = review.add_parser("show")
    p.add_argument("id", type=int)
    p.set_defaults(func=cmd_review_show)
    p = review.add_parser("approve")
    p.add_argument("id", type=int)
    pick = p.add_mutually_exclusive_group(required=True)
    pick.add_argument("--candidate", type=int, help="candidate number from `review show`")
    pick.add_argument("--client-id", help="any ACTIVE client id")
    pick.add_argument("--new-client", choices=CLIENT_TYPES, metavar="TYPE",
                      help="add a new client of this type (%s) from what the document says" % ", ".join(CLIENT_TYPES))
    p.add_argument("--by", default="reviewer")
    p.add_argument("--note")
    p.add_argument("--models", "--reviewer", dest="models", action="store_true",
                   help="have the checker model decide the document blind before the approval is applied")
    p.set_defaults(func=cmd_review_approve)
    p = review.add_parser("info", help="add what you know to an item; with --models the maker is asked again with it")
    p.add_argument("id", type=int)
    p.add_argument("--text", required=True)
    p.add_argument("--by", default="reviewer")
    p.add_argument("--models", "--reviewer", dest="models", action="store_true")
    p.set_defaults(func=cmd_review_info)
    p = review.add_parser("confirm", help="as the checker: agree with the maker's decision, which applies it")
    p.add_argument("id", type=int)
    p.add_argument("--by", default="reviewer")
    p.add_argument("--note")
    p.set_defaults(func=cmd_review_confirm)
    p = review.add_parser("return", help="as the checker: send the item back to be decided again")
    p.add_argument("id", type=int)
    p.add_argument("--by", default="reviewer")
    p.add_argument("--note", required=True)
    p.set_defaults(func=cmd_review_return)
    p = review.add_parser("reject")
    p.add_argument("id", type=int)
    p.add_argument("--note", required=True)
    p.add_argument("--by", default="reviewer")
    p.set_defaults(func=cmd_review_reject)
    users = sub.add_parser("user", help="the review screen's sign-in").add_subparsers(dest="action", required=True)
    for action in ("add", "remove"):
        p = users.add_parser(action)
        p.add_argument("name")
        p.set_defaults(func=cmd_user)
    users.add_parser("list").set_defaults(func=cmd_user)
    args = ap.parse_args()
    args.func(args)


if __name__ == "__main__":
    main()
