"""A review screen for the queue, in the browser, on localhost only.

    python scripts/review_server.py            # serves http://127.0.0.1:8766
    python scripts/review_server.py --models   # with the maker and checker on

Every page needs a sign-in (agent/auth.py; `python -m agent.cli user add NAME`).
The name on a decision is the signed-in user, never something typed into a form,
which is what makes "a different person" on an escalated item mean something.

It shows the same queue as `make review` and makes the same decisions as the
`review approve` / `review reject` commands: the buttons call those commands'
own functions in agent/cli.py, so there is one implementation of an approval,
not two. Nothing is installed for it (standard library only).

WRITES data/work.db when a button is pressed. Stop it with Ctrl-C.

It speaks plain HTTP and answers on 127.0.0.1 only. To reach it from another
machine, put it behind a reverse proxy that adds TLS; do not change the bind
address, because passwords and the session cookie would cross the network in
clear text.
"""
from __future__ import annotations

import argparse
import contextlib
import html
import io
import json
import logging
import re
import secrets
import sys
import threading
import time
from http.cookies import SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from agent import (  # noqa: E402
    auth,
    cli,
    config,  # noqa: E402
)
from agent.config import CLIENT_TYPES  # noqa: E402
from agent.db import connect  # noqa: E402

PORT = 8766
# The only addresses this page answers to. A request that names another host,
# or a form posted from another site, is refused.
HOSTS = ("127.0.0.1:%d" % PORT, "localhost:%d" % PORT)
SESSION_HOURS = 8
MAX_FORM_BYTES = 64 * 1024
log = logging.getLogger("review")

REASONS = {
    "id_conflict": "Identifiers point to different clients",
    "name_differs_from_master": "An identifier matched, but the name is another client's",
    "identifier_disagrees": "The client matches, but an identifier on the document is clearly another value",
    "client_closed_in_master": "Only a closed client matches. Re-opening a client is a person's call",
    "client_merged_in_master": "The client was merged into another one. Following a merger is a person's call",
    "master_name_ambiguous": "Two active clients have this exact name",
    "individual_name_only": "The name is an individual client's, and a name alone does not identify a person",
    "name_shared_in_registry": "The name is a client's, but another business in the registry has the same name",
    "no_registry_match": "Not a client, and the registry has nothing close to the name",
    "no_exact_registry_match": "Not a client, and the registry has close names but no exact one",
    "registry_name_ambiguous": "Two businesses share the exact name and the document has no identifier",
    "registry_identifier_differs": "The registry has the name, but not with the document's identifier",
    "registry_identifiers_disagree": "The document's identifiers point to different registry records",
    "registry_name_differs": "An identifier matches a registry record with another name (a reused ticker?)",
    "registry_entity_not_active": "The business is struck off in the registry",
    "registry_record_matches_several_clients": "The registry record's identifiers belong to more than one active client",
    "new_client_name_only": "A new client found by name only. An identifier is needed to add it without a person",
    "new_client_not_listed": "A new client that is not a listed company. Only newly listed ones are added without a person",
    "document_codes_disagree": "A new client would be added, but the body code and file-name code differ",
    "no_name_on_document": "No name on the document to confirm a match with",
    "name_match_only": "One active client has this exact name, and no identifier confirms it. A name is not proof",
    "registry_match_unconfirmed": "The identifiers match one public-registry record, but the maker and checker have not both confirmed it",
    "rung_match": "The rungs point to one active client and the name agrees",
    "master_name_match": "Exactly one active company has this exact name, and nothing speaks against it",
    "registry_match_existing_client": "The registry identifies a business that is already an active client",
    "new_listed_identifier_match": "A newly listed company, proven by an identifier and its name in the registry",
}
CANDIDATE_BUTTON = {
    "master_active": "Link to this client",
    "master_closed": "Re-onboard this client and link",
    "registry": "Use this registry record",
}
CANDIDATE_KIND = {
    "master_active": "active client",
    "master_closed": "closed client",
    "registry": "registry record",
}

CSS = """
:root { color-scheme: light dark; --line: #8884; --soft: #8882; --accent: #2f6fd0; --bad: #c0392b; --good: #1e8e4e; }
body { font: 15px/1.45 system-ui, sans-serif; max-width: 1100px; margin: 24px auto; padding: 0 16px; }
h1 { font-size: 20px; margin: 0 0 4px; } h2 { font-size: 16px; margin: 24px 0 8px; }
a { color: var(--accent); text-decoration: none; } a:hover { text-decoration: underline; }
table { border-collapse: collapse; width: 100%; }
th, td { text-align: left; padding: 6px 10px; border-bottom: 1px solid var(--line); vertical-align: top; }
th { font-size: 12px; text-transform: uppercase; letter-spacing: .04em; opacity: .7; }
tbody tr:hover { background: var(--soft); }
.muted { opacity: .7; } .small { font-size: 13px; }
.badge { display: inline-block; padding: 1px 8px; border-radius: 10px; font-size: 12px; border: 1px solid var(--line); white-space: nowrap; }
.badge.open { border-color: var(--accent); color: var(--accent); }
.badge.approved, .badge.auto_approved, .badge.agree { border-color: var(--good); color: var(--good); }
.badge.rejected, .badge.disagree { border-color: var(--bad); color: var(--bad); }
.badge.unsure, .badge.unavailable, .badge.escalated, .badge.not_checked { border-color: #b7791f; color: #b7791f; }
.flash { padding: 10px 14px; border-radius: 6px; margin: 14px 0; white-space: pre-wrap; border: 1px solid var(--good); }
.flash.error { border-color: var(--bad); }
.bar { display: flex; gap: 16px; align-items: center; flex-wrap: wrap; margin: 12px 0; }
.tabs a { padding: 4px 10px; border-radius: 6px; } .tabs a.on { background: var(--soft); font-weight: 600; }
.card { border: 1px solid var(--line); border-radius: 8px; padding: 12px 14px; margin: 10px 0; }
.card .row { display: flex; justify-content: space-between; gap: 12px; align-items: flex-start; flex-wrap: wrap; }
dl { display: grid; grid-template-columns: max-content 1fr; gap: 4px 16px; margin: 8px 0; } dt { opacity: .7; } dd { margin: 0; }
input[type=text], select { font: inherit; padding: 5px 8px; border: 1px solid var(--line); border-radius: 6px; background: transparent; color: inherit; }
button { font: inherit; padding: 5px 12px; border-radius: 6px; border: 1px solid var(--accent); background: var(--accent); color: #fff; cursor: pointer; }
button.plain { background: transparent; color: var(--accent); }
button.reject { border-color: var(--bad); background: transparent; color: var(--bad); }
label { display: inline-flex; flex-direction: column; gap: 2px; font-size: 13px; }
ul { margin: 6px 0; padding-left: 20px; } code { font-size: 13px; }
"""


def e(value) -> str:
    """Text for the page: everything from the database is escaped."""
    return html.escape("" if value is None else str(value))


STATUS_WORDS = {"open": "pending maker review", "escalated": "pending checker review"}
OUTCOME_WORDS = {"escalated": "sent to checker review"}


def badge(status) -> str:
    return '<span class="badge %s">%s</span>' % (e(status), e(STATUS_WORDS.get(status, status)).replace("_", " "))


def call_cli(func, **kwargs) -> tuple:
    """Run one of the CLI's command functions and return (ok, what it printed).

    The commands stop with SystemExit on a bad request ("already approved",
    "not an active client"). Here that becomes a message on the page.
    """
    out = io.StringIO()
    try:
        with contextlib.redirect_stdout(out):
            func(argparse.Namespace(**kwargs))
    except SystemExit as exc:
        return False, str(exc)
    except Exception as exc:  # noqa: BLE001 - show it to the reviewer, keep the server up
        return False, "%s: %s" % (type(exc).__name__, exc)
    return True, out.getvalue().strip()


def pdf_path(item):
    """The document's PDF under data/pdfs, or None. Never a path outside it."""
    root = config.PDFS.resolve()
    path = (root / item["source"] / item["file_name"]).resolve()
    return path if path.is_relative_to(root) and path.is_file() else None


# --------------------------------------------------------------------------- #
# pages
# --------------------------------------------------------------------------- #
def page(title, body, flash=None) -> bytes:
    note = ""
    if flash:
        ok, text = flash
        note = '<div class="flash%s">%s</div>' % ("" if ok else " error", e(text))
    return ("<!doctype html><html lang='en'><head><meta charset='utf-8'>"
            "<meta name='viewport' content='width=device-width, initial-scale=1'>"
            "<title>%s</title><style>%s</style></head><body>%s%s</body></html>" % (e(title), CSS, note, body)).encode()


def model_rows(con, doc_id=None) -> list:
    """What the maker and checker answered (agent/models.py), oldest first. Empty when the models never ran."""
    if not con.execute("SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'aa_model_decision'").fetchone():
        return []
    if doc_id is None:
        return con.execute("SELECT * FROM aa_model_decision ORDER BY decision_id").fetchall()
    return con.execute("SELECT * FROM aa_model_decision WHERE doc_id = ? ORDER BY decision_id", (doc_id,)).fetchall()


def models_box(con, doc_id) -> str:
    """The maker's latest proposal and every answer of the checker, each with the lookups it made."""
    from agent.models import describe

    rows = model_rows(con, doc_id)
    if not rows:
        return ""
    makers = [r for r in rows if r["role"] == "maker"]
    shown = makers[-1:] + [r for r in rows if r["role"] == "checker"]
    out = ["<h2>What the models said</h2>"]
    for v in shown:
        answer = json.loads(v["answer_json"]) if v["answer_json"] else None
        concerns, notes = json.loads(v["concerns_json"]), json.loads(v["notes_json"])
        looked = "".join("<li><code>%s</code> &rarr; %s</li>" % (
            e(", ".join("%s %s" % kv for kv in q["input"].items() if kv[1])),
            e(q["error"]) if "error" in q else e(", ".join(q["records"]) or "no record")) for q in json.loads(v["lookups_json"]))
        maker = v["role"] == "maker"
        out.append('<div class="card"><div><strong>%s</strong> %s <span class="muted small">%s &middot; %s%s</span></div><dl>'
                   '<dt>%s</dt><dd>%s</dd>%s<dt>Its reasons</dt><dd>%s</dd>%s%s%s</dl><div class="muted small">%s</div></div>' % (
                       "Maker model" if maker else "Checker model", "" if maker else badge(v["verdict"] or "unavailable"), e(v["model"]), e(v["decided_at"]),
                       " &middot; proposal %d of %d" % (len(makers), len(makers)) if maker and len(makers) > 1 else "",
                       "It proposes" if maker else "It chose, on its own", e(describe(answer)),
                       "" if maker else "<dt>Compared with</dt><dd>%s</dd>" % e(describe(json.loads(v["compared_with"])) if v["compared_with"] else "-"),
                       e(v["summary"]),
                       "<dt>Doubts</dt><dd><ul>%s</ul></dd>" % "".join("<li>%s</li>" % e(c) for c in concerns) if concerns else "",
                       "<dt>It looked up</dt><dd><ul>%s</ul></dd>" % looked if looked else "",
                       "<dt>It was given</dt><dd><ul>%s</ul></dd>" % "".join("<li>%s</li>" % e(n) for n in notes) if notes else "",
                       "A proposal for a person to decide. It is applied without a person only when code can prove it "
                       "from an identifier and the checker model agrees."
                       if maker else "It was never shown the answer it is compared with. Code compares the two."))
    return "".join(out)


def human_checks_box(con, review_id) -> str:
    """The independent checks made on people's approvals of this item (agent/human_check.py)."""
    if not con.execute("SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'aa_human_check'").fetchone():
        return ""
    rows = con.execute("SELECT * FROM aa_human_check WHERE review_id = ? ORDER BY check_id", (review_id,)).fetchall()
    if not rows:
        return ""
    from agent.human_check import describe

    out = ["<h2>Check on the human decision</h2>"]
    for v in rows:
        concerns = json.loads(v["concerns_json"])
        looked = "".join("<li><code>%s</code> &rarr; %s</li>" % (
            e(", ".join("%s %s" % kv for kv in q["input"].items() if kv[1])),
            e(q["error"]) if "error" in q else e(", ".join(q["records"]) or "no record")) for q in json.loads(v["lookups_json"]))
        out.append('<div class="card"><div>%s <span class="badge">%s</span> <span class="muted small">%s &middot; %s &middot; decided by %s</span></div>'
                   '<dl><dt>The maker chose</dt><dd>%s</dd><dt>The checker model chose</dt><dd>%s</dd><dt>Its reasons</dt><dd>%s</dd>%s%s%s</dl></div>' % (
                       badge(v["verdict"]), e(OUTCOME_WORDS.get(v["outcome"], v["outcome"].replace("_", " "))),
                       e(v["model"]), e(v["checked_at"]), e(v["decided_by"]),
                       e(describe(json.loads(v["choice_json"]))), e(describe(json.loads(v["answer_json"])) if v["answer_json"]
                         else "not asked" if v["verdict"] == "not_checked" else "no answer"),
                       e(v["summary"]),
                       "<dt>Concerns</dt><dd><ul>%s</ul></dd>" % "".join("<li>%s</li>" % e(c) for c in concerns) if concerns else "",
                       "<dt>It looked up</dt><dd><ul>%s</ul></dd>" % looked if looked else "",
                       "<dt>Note</dt><dd>%s</dd>" % e(v["note"]) if v["note"] else ""))
    return "".join(out)


def decisions_by_item(con) -> dict:
    """{review_id: [rows of aa_human_check, oldest first]}: what people decided and what the checker said to it."""
    if not con.execute("SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'aa_human_check'").fetchone():
        return {}
    found = {}
    for row in con.execute("SELECT * FROM aa_human_check ORDER BY check_id"):
        found.setdefault(row["review_id"], []).append(row)
    return found


def first_decision(item, decisions):
    """The decision an escalated item is waiting on: the row that escalated it, or None."""
    escalated = [d for d in decisions if d["outcome"] == "escalated"]
    return escalated[-1] if item["status"] == "escalated" and escalated else None


MODEL_ADVICE = {"agree": "checker model agrees", "disagree": "checker model disagrees",
                "unsure": "checker model could not tell", "unavailable": "checker model gave no answer"}


def review_status(item, decisions) -> tuple:
    """(what stage the item is at, in words; a badge class). One line a reviewer can act on."""
    status, last = item["status"], decisions[-1] if decisions else None
    if status == "open":
        if last is not None and last["outcome"] == "returned_to_maker":
            return "Rejected by checker: back with maker", "rejected"
        return "Pending maker review", "open"
    if status == "escalated":
        first = first_decision(item, decisions)
        if first is None:
            return "Pending checker review", "escalated"
        if json.loads(first["choice_json"]).get("decision") == "reject":
            return "Pending checker review: maker proposes to reject", "escalated"
        advice = MODEL_ADVICE.get(first["verdict"])
        return "Pending checker review" + (" (%s)" % advice if advice else ""), "escalated"
    if status == "approved":
        outcome = last["outcome"] if last is not None else None
        return {"confirmed_by_checker": "Approved by checker", "same_as_item": "Approved with an identical document",
                "decided_by_second_person": "Approved by second reviewer",
                "applied": "Approved, confirmed by checker model"}.get(outcome, "Approved, before the checker queue"), "approved"
    if status == "rejected":
        outcome = last["outcome"] if last is not None else None
        return {"confirmed_by_checker": "Rejected, confirmed by checker",
                "decided_by_second_person": "Rejected by second reviewer"}.get(outcome, "Rejected"), "rejected"
    if item["reason"] == "rung_match":
        return "Auto-approved by direct lookup", "auto_approved"
    return "Auto-approved, proven by identifier", "auto_approved"


def list_page(con, view, user, flash) -> bytes:
    """`view`: mine (what this user can decide), waiting (escalated on this user's decision), or all."""
    from agent.models import describe

    counts = dict(con.execute("SELECT status, count(*) FROM review_queue GROUP BY status").fetchall())
    total = con.execute("SELECT count(*) FROM aa_baseline").fetchone()[0]
    decisions = decisions_by_item(con)
    everything = con.execute("SELECT * FROM review_queue ORDER BY status = 'escalated' DESC, status = 'open' DESC, status, reason, review_id").fetchall()

    def group(item) -> str:
        if item["status"] not in ("open", "escalated"):
            return "done"
        first = first_decision(item, decisions.get(item["review_id"], []))
        return "waiting" if first is not None and auth.same_user(first["decided_by"], user) else "mine"

    groups = {r["review_id"]: group(r) for r in everything}
    rows = [r for r in everything if view == "all" or groups[r["review_id"]] == view]
    size = {g: sum(1 for v in groups.values() if v == g) for g in ("mine", "waiting")}
    tab = lambda key, href, label, n: '<a href="%s" class="%s">%s (%d)</a>' % (href, "on" if view == key else "", label, n)
    body = ["<h1>Review queue</h1>",
            '<p class="muted small">Every decision takes two people: a maker decides, and a different person, the checker, confirms '
            'or sends it back. Items waiting on your own decision are under their own tab. <a href="/help">How to work the queue</a></p>',
            '<div class="muted">%d quarantined = %d auto-approved + %d approved + %d pending maker review + %d pending checker review + %d rejected</div>' % (
                total, counts.get("auto_approved", 0), counts.get("approved", 0), counts.get("open", 0),
                counts.get("escalated", 0), counts.get("rejected", 0)),
            '<div class="bar"><span class="tabs">%s %s %s</span>'
            '<form method="post" action="/run"><button class="plain" title="Same as `make run`: one approval can let other '
            'documents for the same client resolve on their own">Run the agent again</button></form></div>' % (
                tab("mine", "/", "For me to decide", size["mine"]),
                tab("waiting", "/?show=waiting", "Waiting for a checker", size["waiting"]),
                tab("all", "/?show=all", "All", len(everything)))]
    proposals = {r["doc_id"]: r for r in model_rows(con) if r["role"] == "maker"}        # the last one wins
    if not rows:
        body.append("<p>%s</p>" % {"mine": "Nothing is waiting for you.", "waiting": "Nothing you decided is waiting for a checker.",
                                   "all": "The queue is empty."}[view])
    else:
        # the Maker column appears once the maker has run
        body.append("<table><thead><tr><th>Id</th><th>Document</th><th>Name on document</th><th>Review status</th>"
                    "<th>Decided by (maker)</th><th>For you?</th><th>Reason</th>%s<th>Candidates</th></tr></thead><tbody>" % (
                        "<th>Maker model proposes</th>" if proposals else ""))
        for r in rows:
            mine = decisions.get(r["review_id"], [])
            stage, kind = review_status(r, mine)
            made = [d for d in mine if d["outcome"] == "escalated"]
            who = e(made[-1]["decided_by"]) if made else '<span class="muted">-</span>'
            for_you = {"mine": "<strong>Yes</strong>", "waiting": "No: needs a checker",
                       "done": '<span class="muted">Done</span>'}[groups[r["review_id"]]]
            v = proposals.get(r["doc_id"])
            cell = "<td>%s</td>" % (e(describe(json.loads(v["answer_json"])) if v["answer_json"] else "no usable answer") if v
                                    else '<span class="muted">-</span>') if proposals else ""
            body.append(
                '<tr><td><a href="/item/%d">%d</a></td><td><a href="/item/%d">%s</a><div class="muted small">%s</div></td>'
                '<td>%s</td><td><span class="badge %s">%s</span></td><td>%s</td><td>%s</td>'
                '<td><code>%s</code><div class="muted small">%s</div></td>%s<td>%d</td></tr>' % (
                    r["review_id"], r["review_id"], r["review_id"], e(r["file_name"]), e(r["source"]),
                    e(r["doc_name"] or "-"), kind, e(stage), who, for_you, e(r["reason"]), e(REASONS.get(r["reason"], "")), cell,
                    len(json.loads(r["candidates_json"]))))
        body.append("</tbody></table>")
    return page("Review queue", "".join(body), flash)


def item_page(con, item, reviewer, flash) -> bytes:
    doc = con.execute("SELECT * FROM document WHERE doc_id = ?", (item["doc_id"],)).fetchone()
    candidates = json.loads(item["candidates_json"])
    rid = item["review_id"]
    decisions = decisions_by_item(con).get(rid, [])
    stage, kind = review_status(item, decisions)
    first = first_decision(item, decisions)
    own = first is not None and auth.same_user(first["decided_by"], reviewer)     # escalated on this user's own decision
    is_open = item["status"] == "open"
    checking = first is not None and not own                                      # this user may confirm it or send it back
    returned = decisions[-1] if is_open and decisions and decisions[-1]["outcome"] == "returned_to_maker" else None
    pdf = ' &middot; <a href="/pdf/%d" target="_blank">open the PDF</a>' % rid if pdf_path(item) else ""
    body = ['<p class="small"><a href="/">&larr; Review queue</a></p>',
            "<h1>Review item %d: %s %s</h1>" % (rid, e(item["file_name"]), badge(item["status"])),
            '<div class="muted">%s%s</div>' % (e(item["source"]), pdf),
            '<dl><dt>Review status</dt><dd><span class="badge %s">%s</span>%s</dd>' % (
                kind, e(stage), " &middot; decided by %s" % e(first["decided_by"]) if first is not None else ""),
            "<dt>Reason</dt><dd><code>%s</code> %s</dd>" % (e(item["reason"]), e(REASONS.get(item["reason"], ""))),
            "<dt>Name on document</dt><dd>%s</dd>" % e(item["doc_name"] or "-"),
            "<dt>Client code</dt><dd>%s</dd><dt>Alias</dt><dd>%s</dd><dt>Tax id</dt><dd>%s</dd>"
            "<dt>LEI</dt><dd>%s</dd><dt>Ticker</dt><dd>%s</dd>" % (
                e(doc["client_code_raw"] or "-"), e(doc["alias_raw"] or "-"), e(doc["tax_id_raw"] or "-"),
                e(doc["lei_raw"] or "-"), e(doc["ticker_raw"] or "-"))]
    if item["resolved_client_id"]:
        body.append("<dt>Resolved to</dt><dd>%s, by %s</dd>" % (e(item["resolved_client_id"]), e(item["resolved_by"])))
    elif item["resolved_by"]:
        body.append("<dt>Decided by</dt><dd>%s</dd>" % e(item["resolved_by"]))
    if item["notes"]:
        body.append("<dt>Note</dt><dd>%s</dd>" % e(item["notes"]))
    body.append("</dl>")
    evidence = json.loads(item["evidence_json"])
    box = models_box(con, item["doc_id"])
    if box:
        # shown in their own box, so their lines are left out of the evidence list below
        evidence = [line for line in evidence if not line.startswith(("maker (", "maker's doubt", "checker (", "checker's doubt"))]
    body.append(box)
    body.append(human_checks_box(con, rid))
    body.append("<h2>Evidence</h2><ul>%s</ul>" % ("".join("<li>%s</li>" % e(line) for line in evidence) or "<li>none</li>"))

    from agent.models import describe

    if returned is not None:
        body.append('<div class="bar small"><strong>Sent back by %s.</strong> %s The earlier decision was not applied. Decide it again.</div>' % (
            e(returned["decided_by"]), e(returned["note"] or "")))
    if own:
        body.append('<div class="bar small"><strong>Waiting for a checker.</strong> You decided this item: %s. A different person has to '
                    'confirm it or send it back, so you cannot act on it now.</div>' % e(describe(json.loads(first["choice_json"]))))
    if checking:
        proposed = json.loads(first["choice_json"])
        advice = MODEL_ADVICE.get(first["verdict"])
        body.append('<h2>Check this decision</h2><form method="post" action="/item/%d/decide" class="card">'
                    '<button name="action" value="none" hidden></button>'
                    '<dl><dt>Decided by</dt><dd>%s</dd><dt>The decision</dt><dd><strong>%s</strong></dd>%s%s</dl>'
                    '<div class="bar"><span>Checking as <strong>%s</strong></span>'
                    '<label>Note (required to send back) <input type="text" name="note" size="50"></label></div>'
                    '<div class="bar"><button name="action" value="confirm">Confirm: %s</button>'
                    '<button name="action" value="return" class="reject">Send back to be decided again</button></div>'
                    '<div class="muted small">You cannot change the decision here. Confirm it if you agree after looking at the document, '
                    'the evidence and the candidates. Send it back with the reason if you do not.</div></form>' % (
                        rid, e(first["decided_by"]), e(describe(proposed)),
                        "<dt>Their note</dt><dd>%s</dd>" % e(first["note"]) if first["note"] else "",
                        "<dt>Checker model</dt><dd>%s (details under Check on the human decision)</dd>" % e(advice) if advice else "",
                        e(reviewer), "apply it" if proposed["decision"] != "reject" else "reject the document"))
    if is_open:
        # One form for every decision. The hidden first button is what the Enter
        # key presses, so Enter in a text box can never approve by accident.
        body.append('<form method="post" action="/item/%d/decide"><button name="action" value="none" hidden></button>'
                    '<div class="bar"><span>Deciding as <strong>%s</strong></span>'
                    '<label>Note (required to reject) <input type="text" name="note" size="50"></label></div>%s' % (
                        rid, e(reviewer),
                        '<div class="bar small muted">Your decision is not applied straight away. It goes to checker review, and a '
                        'different person confirms it or sends it back.%s</div>' % (
                            " The checker model also decides the document, without seeing your choice, and its answer is shown to the checker."
                            if Handler.checked else "")
                        + '<div class="bar"><label>Something the records do not show <input type="text" name="info" size="60" '
                          'placeholder="for example: this company was acquired by Orchard Gate Holdings in 2025"></label>'
                          '<button name="action" value="info" class="plain" title="Kept on the item. The maker treats it as a lead '
                          'and verifies it with its lookups">%s</button></div>' % (
                              "Add information and ask the maker model again" if Handler.checked else "Add information")))
    body.append("<h2>Candidates</h2>")
    if not candidates:
        body.append('<p class="muted">The agent found none.</p>')
    for n, c in enumerate(candidates, 1):
        extra = " &middot; ".join("%s %s" % (label, e(c[key])) for label, key in (
            ("type", "client_type"), ("code", "client_code"), ("alias", "alias"), ("ticker", "ticker"), ("LEI", "lei"))
                                  if c.get(key))
        button = ('<button name="candidate" value="%d">%s</button>' % (n, CANDIDATE_BUTTON.get(c["kind"], "Approve"))
                  if is_open else "")
        body.append('<div class="card"><div class="row"><div><strong>%d. %s</strong> <span class="badge">%s</span>'
                    '<div class="small">%s &middot; tax id %s%s</div><div class="muted small">%s</div></div>%s</div></div>' % (
                        n, e(c["client_name"]), e(CANDIDATE_KIND.get(c["kind"], c["kind"])),
                        e(c.get("client_id", "not in the master as this record")), e(c["tax_id"] or "-"),
                        (" &middot; " + extra) if extra else "", e(c["why"]), button))
    if is_open:
        clients = con.execute("SELECT client_id, client_name FROM client_master WHERE status = 'active' ORDER BY client_id")
        body.append('<h2>Or decide another way</h2><div class="bar">'
                    '<label>Any active client id <input type="text" name="client_id" list="clients" placeholder="C0020"></label>'
                    '<button name="action" value="client" class="plain">Link to this client id</button>'
                    '</div><div class="bar"><label>New client: type <select name="new_client">%s</select></label>'
                    '<button name="action" value="new" class="plain" title="For a client no candidate covers: the name '
                    'and identifiers are taken from the document">Add as a new client and link</button>'
                    '<button name="action" value="reject" class="reject">%s</button></div>'
                    '<datalist id="clients">%s</datalist></form>' % (
                        "".join('<option%s>%s</option>' % (" selected" if t == "unlisted" else "", t) for t in CLIENT_TYPES),
                        "Propose to reject",
                        "".join('<option value="%s">%s</option>' % (e(r["client_id"]), e(r["client_name"])) for r in clients)))
    return page("Review item %d" % rid, "".join(body), flash)


# --------------------------------------------------------------------------- #
# the server
# --------------------------------------------------------------------------- #
PASSWORD_FIELDS = ('<p><label>Password (at least %d characters)<br><input type="password" name="password" autocomplete="new-password" '
                   'minlength="%d" required></label></p>'
                   '<p><label>The same password again<br><input type="password" name="again" autocomplete="new-password" required></label></p>'
                   % (auth.MIN_PASSWORD, auth.MIN_PASSWORD))


def login_page(flash, any_users: bool) -> bytes:
    if not any_users:
        # first use: nobody can sign in yet, so the first account is made here
        return page("Create the first account", (
            '<h1>Review queue</h1><p>Nobody has an account yet. Create the first one. More reviewers are added later, on the Users page.</p>'
            '<form method="post" action="/setup" class="card" style="max-width: 26rem">'
            '<p><label>Your name, as it will appear on decisions<br><input type="text" name="username" autocomplete="username" required autofocus></label></p>'
            '%s<button>Create the account and sign in</button></form>' % PASSWORD_FIELDS), flash)
    return page("Sign in", (
        '<h1>Review queue</h1><form method="post" action="/login" class="card" style="max-width: 24rem">'
        '<p><label>User<br><input type="text" name="username" autocomplete="username" required autofocus></label></p>'
        '<p><label>Password<br><input type="password" name="password" autocomplete="current-password" required></label></p>'
        '<button>Sign in</button></form>'), flash)


def users_page(users, me: str, flash) -> bytes:
    rows = "".join(
        '<tr><td>%s%s</td><td class="muted">%s</td><td>%s</td><td>%s</td></tr>' % (
            e(r["display_name"]), " (you)" if auth.same_user(r["display_name"], me) else "", e(r["created_at"]),
            "locked until %s" % e(r["locked_until"]) if r["locked_until"] else "",
            "" if auth.same_user(r["display_name"], me) else
            '<form method="post" action="/users/remove"><input type="hidden" name="username" value="%s">'
            '<button class="reject">Remove</button></form>' % e(r["display_name"]))
        for r in auth.list_users(users))
    return page("Users", (
        '<h1>Users</h1><p class="muted">Each reviewer signs in as themselves. Every decision is made by one user and confirmed by a '
        'different one, so a review team needs at least two.</p>'
        '<table><thead><tr><th>Name</th><th>Added</th><th></th><th></th></tr></thead><tbody>%s</tbody></table>'
        '<h2>Add a reviewer</h2><form method="post" action="/users/add" class="card" style="max-width: 26rem">'
        '<p><label>Name, as it will appear on decisions<br><input type="text" name="username" autocomplete="off" required></label></p>'
        '%s<button>Add this reviewer</button></form>'
        '<p class="muted small">Adding a name that already exists replaces that reviewer\'s password.</p>' % (rows, PASSWORD_FIELDS)), flash)


def status_page(flash) -> bytes:
    """What `make report` and `make check` print, as a page."""
    _ok, report = call_cli(cli.cmd_report)
    checks_ok, checks = call_cli(cli.cmd_check)
    return page("Status", (
        '<h1>Status</h1><h2>Checks %s</h2><p class="muted">Rules that must hold after every run and every decision, for example that '
        'each approved document is linked to an active client. Every line should say OK.</p><pre>%s</pre>'
        '<h2>Counts</h2><pre>%s</pre>' % (badge("approved" if checks_ok else "rejected").replace(">approved<", ">all pass<").replace(
            ">rejected<", ">a check failed<"), e(checks), e(report))), flash)


def help_page(models_on: bool) -> bytes:
    step = '<li><strong>%s</strong> %s</li>'
    return page("How to work the queue", "".join([
        "<h1>How to work the queue</h1>",
        '<p>Everything a reviewer does is on these pages. %s</p>' % (
            "The models are <strong>on</strong>: the maker proposes a client for each document, and a checker confirms your approvals."
            if models_on else
            "The models are <strong>off</strong>: you decide from the candidates the lookups found, and approvals are applied as you give them. "
            "Whoever starts the screen can start it with the models on."),
        "<h2>The usual round</h2><ol>",
        step % ("Run the agent.", "On the Queue page, press <em>Run the agent again</em>. It links every document whose identifier matches one client, "
                                  "and leaves the rest in the queue. Do this after new documents arrive and after a batch of approvals."),
        step % ("Open an item.", "Click its id. You see what the document says, the PDF, the evidence, and the candidates"
                                 + (", with the maker model's proposal first." if models_on else ".")),
        step % ("Decide it, as the maker.", "Press the button on the right candidate, or link to any client id, or add a new client. "
                                            "If none is right and the document should not be here, propose to reject it with a note. "
                                            "Nothing is applied yet: the item moves to <em>Waiting for a checker</em>."),
        step % ("Or add what you know.", "If the records do not show something, such as an acquisition or a new name, type it in "
                                         "<em>Something the records do not show</em>"
                                         + (". The maker model checks it and proposes again." if models_on
                                            else ". It is kept on the item for whoever decides.")),
        step % ("Check other people's decisions, as the checker.",
                "Items that someone else decided are at the top of <em>For me to decide</em>, with the status <em>Pending checker review</em>. "
                "Open one, look at the document and the evidence, then <em>Confirm</em> it, which applies it, or <em>Send back</em> with a note, "
                "which re-opens it. You cannot check your own decision."),
        step % ("One decision per client.", "When a checker confirms an approval, every other open document that the decision settles is closed "
                                            "with it: documents whose identifier now matches the client, and documents that say exactly the same "
                                            "(same name and identifiers). The message after the confirmation lists them."),
        step % ("Check the result.", "The Status page shows the counts and whether every check passes."),
        "</ol><h2>Who is the maker and who is the checker</h2><ul>",
        "<li>There are no fixed roles. Whoever decides an item first is its <strong>maker</strong>. Any other signed-in user can be its "
        "<strong>checker</strong>.</li>",
        "<li>Nothing a person decides is applied until a different person confirms it. That holds for approvals and for rejections.</li>",
        "<li>The checker cannot change the decision. An item that is sent back is open again, and anyone can decide it again, "
        "including the person who sent it back.</li>",
        ("<li>The <strong>checker model</strong> also decides each approved document, without seeing the maker's choice. Its answer is shown "
         "to the checker as advice. It does not apply or block anything.</li>" if models_on else
         "<li>The models are off, so no model answer is shown to the checker.</li>"),
        "</ul><h2>The Review status column</h2><dl>",
        "<dt>Pending maker review</dt><dd>Nobody has decided it yet.</dd>",
        "<dt>Pending checker review</dt><dd>A maker has decided it and a different person has to confirm. When the models are on, the "
        "checker model's answer follows in brackets. <em>Maker proposes to reject</em> marks a proposed rejection.</dd>",
        "<dt>Rejected by checker: back with maker</dt><dd>The checker sent it back. It is open again, with the checker's reason on the item.</dd>",
        "<dt>Approved by checker</dt><dd>A maker decided it, a checker confirmed it, and it was applied.</dd>",
        "<dt>Approved with an identical document</dt><dd>It says exactly the same as an item that was decided and confirmed, and was closed with it.</dd>",
        "<dt>Rejected, confirmed by checker</dt><dd>A maker proposed to reject it and a checker confirmed. It stays quarantined.</dd>",
        "<dt>Auto-approved</dt><dd>Applied without a person: by direct lookup, or proven by identifier with the maker and checker models agreeing.</dd>",
        "<dt>Approved, before the checker queue</dt><dd>Approved under an earlier version, by one person.</dd>",
        "</dl><h2>Words on these pages</h2><dl>",
        "<dt>Candidate</dt><dd>A client, or a public-registry record, that the document might belong to.</dd>",
        "<dt>Reason</dt><dd>Why the lookups could not settle the document on their own.</dd>",
        "<dt>Maker, checker</dt><dd>The person who decides an item, and the different person who confirms it.</dd>",
        "<dt>Maker model, checker model</dt><dd>The model that proposes a client for a document, and the model that decides the same "
        "document independently. Both only advise the people.</dd></dl>",
    ]))


class Sessions:
    """Who is signed in. Kept in memory: a restart signs everyone out."""

    def __init__(self):
        self.lock, self.by_token = threading.Lock(), {}

    def start(self, user: str) -> str:
        token = secrets.token_urlsafe(32)
        with self.lock:
            self.by_token[token] = {"user": user, "csrf": secrets.token_urlsafe(32), "flash": None,
                                    "expires": time.time() + SESSION_HOURS * 3600}
        return token

    def get(self, token):
        with self.lock:
            session = self.by_token.get(token or "")
            if session and session["expires"] < time.time():
                del self.by_token[token]
                return None
            return session

    def end(self, token) -> None:
        with self.lock:
            self.by_token.pop(token or "", None)


class Handler(BaseHTTPRequestHandler):
    checked = False     # --models: the maker proposes, and every approval is checked by the checker first
    sessions = Sessions()
    login_flash = None  # shown once on the sign-in page; carries no user data

    # ---- who is asking -----------------------------------------------------
    def token(self):
        cookie = SimpleCookie(self.headers.get("Cookie", ""))
        return cookie["session"].value if "session" in cookie else None

    def session(self):
        return Handler.sessions.get(self.token())

    @staticmethod
    def take_flash(session):
        flash, session["flash"] = session["flash"], None
        return flash

    # ---- answering ---------------------------------------------------------
    def send_page(self, body: bytes, status=200, content_type="text/html; charset=utf-8", session=None):
        if session is not None and content_type.startswith("text/html"):
            # every form carries this session's token, and every page says who is signed in
            field = '<input type="hidden" name="csrf" value="%s">' % session["csrf"]
            text = re.sub(r'(<form method="post"[^>]*>)', lambda m: m.group(1) + field, body.decode())
            who = ('<form method="post" action="/logout" class="bar small">%s<span class="tabs"><a href="/">Queue</a> '
                   '<a href="/status">Status</a> <a href="/users">Users</a> <a href="/help">How to work the queue</a></span>'
                   '<span class="muted" style="margin-left: auto">Signed in as <strong>%s</strong></span>'
                   '<button class="plain">Sign out</button></form>' % (field, e(session["user"])))
            body = text.replace("<body>", "<body>" + who, 1).encode()
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("X-Content-Type-Options", "nosniff")
        # same-origin, not no-referrer: with no-referrer a browser posts our own forms with "Origin: null",
        # which `allowed` rightly refuses as a form from another site
        self.send_header("Referrer-Policy", "same-origin")
        self.send_header("Cache-Control", "no-store")
        if content_type.startswith("text/html"):
            self.send_header("Content-Security-Policy",
                             "default-src 'none'; style-src 'unsafe-inline'; form-action 'self'; "
                             "frame-ancestors 'none'; base-uri 'none'")
        self.end_headers()
        self.wfile.write(body)

    def redirect(self, where, cookie=None):
        self.send_response(303)
        self.send_header("Location", where)
        if cookie is not None:
            self.send_header("Set-Cookie", "session=%s; Path=/; HttpOnly; SameSite=Strict%s" % (
                cookie, "" if cookie else "; Max-Age=0"))
        self.end_headers()

    def allowed(self) -> bool:
        if self.headers.get("Host") not in HOSTS:
            self.send_error(403, "this page only answers on %s" % HOSTS[0])
            return False
        origin = self.headers.get("Origin")
        if self.command == "POST" and origin and origin not in tuple("http://" + h for h in HOSTS):
            self.send_error(403, "forms from another site are refused")
            return False
        return True

    def read_form(self):
        """The posted form, or None (after answering) when it is too large to be one of ours."""
        length = int(self.headers.get("Content-Length") or 0)
        if length > MAX_FORM_BYTES:
            self.send_error(413, "form too large")
            return None
        return {k: v[0].strip() for k, v in parse_qs(self.rfile.read(length).decode("utf-8", "replace")).items()}

    # ---- pages -------------------------------------------------------------
    def do_GET(self):
        if not self.allowed():
            return
        url = urlparse(self.path)
        parts = [p for p in url.path.split("/") if p]
        session = self.session()
        if parts == ["login"]:
            users = auth.connect()
            try:
                flash, Handler.login_flash = Handler.login_flash, None
                self.send_page(login_page(flash, auth.has_users(users)))
            finally:
                users.close()
            return
        if session is None:
            self.redirect("/login")
            return
        con = connect(readonly=True)
        try:
            if parts == ["status"]:
                self.send_page(status_page(self.take_flash(session)), session=session)
            elif parts == ["help"]:
                self.send_page(help_page(Handler.checked), session=session)
            elif parts == ["users"]:
                users = auth.connect()
                try:
                    self.send_page(users_page(users, session["user"], self.take_flash(session)), session=session)
                finally:
                    users.close()
            elif not parts:
                view = parse_qs(url.query).get("show", ["mine"])[0]
                view = view if view in ("mine", "waiting", "all") else "mine"
                self.send_page(list_page(con, view, session["user"], self.take_flash(session)), session=session)
            elif len(parts) == 2 and parts[0] in ("item", "pdf") and parts[1].isdigit():
                item = con.execute("SELECT * FROM review_queue WHERE review_id = ?", (int(parts[1]),)).fetchone()
                if item is None:
                    self.send_error(404, "no review item %s" % parts[1])
                elif parts[0] == "item":
                    self.send_page(item_page(con, item, session["user"], self.take_flash(session)), session=session)
                else:
                    path = pdf_path(item)
                    if path is None:
                        self.send_error(404, "no PDF for review item %s" % parts[1])
                    else:
                        self.send_page(path.read_bytes(), content_type="application/pdf")
            else:
                self.send_error(404)
        finally:
            con.close()

    def do_POST(self):
        if not self.allowed():
            return
        parts = [p for p in urlparse(self.path).path.split("/") if p]
        form = self.read_form()
        if form is None:
            return
        if parts == ["login"]:
            users = auth.connect()
            try:
                user = auth.verify(users, form.get("username", ""), form.get("password", ""))
            finally:
                users.close()
            if user is None:
                log.warning("sign-in refused for %r from %s", form.get("username", "")[:40], self.client_address[0])
                Handler.login_flash = (False, "That user and password do not match, or the account is locked for a few minutes.")
                self.redirect("/login")
            else:
                log.info("%s signed in", user)
                self.redirect("/", cookie=Handler.sessions.start(user))
            return
        if parts == ["setup"]:
            # the first account, and only the first: once anyone exists, accounts are added by a signed-in user
            users = auth.connect()
            try:
                if auth.has_users(users):
                    self.send_error(403, "an account already exists: sign in, then add reviewers on the Users page")
                    return
                problem = None if form.get("password", "") == form.get("again", "") else "The two passwords differ."
                if problem is None:
                    try:
                        user = auth.add_user(users, form.get("username", ""), form.get("password", ""))
                    except ValueError as exc:
                        problem = str(exc).capitalize() + "."
            finally:
                users.close()
            if problem:
                Handler.login_flash = (False, problem)
                self.redirect("/login")
            else:
                log.info("first account created: %s", user)
                self.redirect("/", cookie=Handler.sessions.start(user))
            return
        session = self.session()
        if session is None:
            self.redirect("/login")
            return
        if not secrets.compare_digest(form.get("csrf", ""), session["csrf"]):
            self.send_error(403, "this form did not come from your signed-in page: reload and try again")
            return
        by = session["user"]                        # the name on every decision: who is signed in, never a form field
        if parts == ["logout"]:
            Handler.sessions.end(self.token())
            log.info("%s signed out", by)
            self.redirect("/login", cookie="")
        elif parts in (["users", "add"], ["users", "remove"]):
            users = auth.connect()
            try:
                name = form.get("username", "")
                if parts[1] == "remove":
                    if auth.same_user(name, by):
                        session["flash"] = (False, "You cannot remove your own account.")
                    else:
                        removed = auth.remove_user(users, name)
                        session["flash"] = (removed, "Removed %s." % name if removed else "No user %s." % name)
                elif form.get("password", "") != form.get("again", ""):
                    session["flash"] = (False, "The two passwords differ. Nothing was added.")
                else:
                    try:
                        session["flash"] = (True, "%s can now sign in." % auth.add_user(users, name, form.get("password", "")))
                    except ValueError as exc:
                        session["flash"] = (False, str(exc).capitalize() + ".")
            finally:
                users.close()
            log.info("%s: users %s %r -> %s", by, parts[1], name[:40], session["flash"][1])
            self.redirect("/users")
        elif parts == ["run"]:
            session["flash"] = call_cli(cli.cmd_run, dry_run=False, registry_url=None, models=Handler.checked)
            log.info("%s ran the agent: %s", by, "ok" if session["flash"][0] else "failed")
            self.redirect("/")
        elif len(parts) == 3 and parts[0] == "item" and parts[1].isdigit() and parts[2] == "decide":
            review_id, note = int(parts[1]), form.get("note") or None
            action, back = form.get("action"), "/item/%d" % review_id
            check = {"models": Handler.checked}
            approve = lambda **choice: call_cli(cli.cmd_review_approve, id=review_id, by=by, note=note, **dict(  # noqa: E731
                {"candidate": None, "client_id": None, "new_client": None}, **choice), **check)
            if action == "info" and form.get("info"):
                flash = call_cli(cli.cmd_review_info, id=review_id, text=form["info"], by=by, **check)
                flash = (False, flash[1]) if flash[0] else flash          # stay on the item
            elif action == "info":
                flash = (False, "Type the information first.")
            elif form.get("candidate", "").isdigit():
                flash = approve(candidate=int(form["candidate"]))
            elif action == "client" and form.get("client_id"):
                flash = approve(client_id=form["client_id"])
            elif action == "new" and form.get("new_client") in CLIENT_TYPES:
                flash = approve(new_client=form["new_client"])
            elif action == "client":
                flash = (False, "Type a client id first.")
            elif action == "confirm":
                flash = call_cli(cli.cmd_review_confirm, id=review_id, by=by, note=note)
            elif action == "return" and note:
                flash = call_cli(cli.cmd_review_return, id=review_id, by=by, note=note)
            elif action == "return":
                flash = (False, "A note is required to send an item back: say what is wrong with the decision.")
            elif action == "reject" and note:
                flash = call_cli(cli.cmd_review_reject, id=review_id, by=by, note=note)
            elif action == "reject":
                flash = (False, "A note is required to reject.")
            else:
                flash = (False, "Nothing was decided: press one of the buttons.")
            log.info("%s on item %d: %s -> %s", by, review_id,
                     "candidate %s" % form["candidate"] if form.get("candidate") else action, flash[1].splitlines()[0][:160] if flash[1] else "")
            session["flash"] = flash
            self.redirect("/" if flash[0] else back)
        else:
            self.send_error(404)

    def log_message(self, fmt, *args):   # one short line per request
        log.debug("%s %s", self.address_string(), fmt % args)


def main():
    from agent.env import load_env

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s", datefmt="%Y-%m-%dT%H:%M:%S")
    load_env()                           # CLAUDE_API_KEY from .env, if present
    connect(readonly=True).close()       # stops here, with the reason, if there is no seeded copy
    Handler.checked = bool({"--models", "--reviewer"} & set(sys.argv[1:]))
    users = auth.connect()
    count = len(auth.list_users(users))
    users.close()
    print("review screen on http://%s  (Ctrl-C to stop)" % HOSTS[0])
    print("models on: the maker model proposes, and the checker model's answer is shown to the human checker" if Handler.checked
          else "models off: no model proposals or advice (start with --models to switch the maker and checker models on)")
    print("every decision needs two signed-in users: one decides, a different one confirms")
    print("%d user(s) can sign in" % count if count else
          "NO USERS YET: nobody can sign in. Create one with `uv run python -m agent.cli user add YOUR-NAME`")
    ThreadingHTTPServer(("127.0.0.1", PORT), Handler).serve_forever()


if __name__ == "__main__":
    main()
