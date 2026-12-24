"""The two models: a maker that proposes and a checker that decides blind.

Code resolves a document when an identifier on it matches one client in the
master (agent/steps.py, the rung ladder). Everything else comes here.

    maker     reads the document, looks things up with the tools, and proposes:
              link to a client, re-open a closed client, add a new client, or
              "cannot tell". Its proposal goes to a person.
    checker   is asked the same question about the same document and is never
              shown the proposal or the person's choice. Plain code compares
              the two answers (`compare`, below).

Both get the same three read-only tools and the same guide to how the firm
decides. Both are also given any information a person added on the item ("this
company was acquired by Y"), as a lead to verify with the tools, not as a fact.

The answer is a JSON object the API holds the model to (SCHEMA). Every lookup a
model makes is kept with its answer. The loop is capped at MAX_ROUNDS requests.
"""
from __future__ import annotations

import json
import logging
import threading
from concurrent.futures import ThreadPoolExecutor
from difflib import SequenceMatcher

from agent.config import CLIENT_TYPES
from agent.db import now
from agent.facts import normalize_name, read_pdf_text, usable
from agent.registry import LOOKUP_KINDS

log = logging.getLogger("models")
MODEL = "claude-opus-5-6"
MAX_ROUNDS = 6       # requests per document: lookups, then the answer
DECISIONS = ("link_existing_client", "reopen_closed_client", "add_new_client", "cannot_tell")
MASTER_KINDS = ("client_id", "tax_id", "lei", "ticker", "client_code", "alias")
MASTER_COLUMNS = ("client_id", "client_name", "client_type", "status", "client_code", "alias", "tax_id", "lei", "ticker",
                  "successor_client_id")

GUIDE = """You are given the document's text and the client master rows that share an identifier or a similar name \
with the document. Everything else you look up yourself with the tools: the public registry, which knows \
companies and never individuals, and the client master by exact identifier. Ask only what you need, and ask \
independent questions together.

The case may include information a person added, for example that a company was acquired or renamed. Treat \
it as a lead: confirm it in the client master or the public registry before you rely on it, and say in your \
summary whether the records bear it out.

How the firm's reviewers decide:

- The document belongs to an ACTIVE client when its identifiers (tax id, LEI, ticker, client code, alias) \
and name point to that client. Answer "link_existing_client" with that client_id. Small typing slips in a \
code or alias are common; an identifier that is plainly another client's is not a slip.
- A MERGED client has a successor_client_id. The document then belongs to the successor, when that row is \
active: answer "link_existing_client" with the successor's client_id.
- A CLOSED client that the document clearly names (same identifiers and name) is re-opened: answer \
"reopen_closed_client" with the closed row's client_id. If an active row has the same tax id, link to \
that active row instead.
- A business that is not in the master in any status is added as a new client: answer "add_new_client". \
When one public-registry record matches the document by identifier and name, give its registry_id, and \
client_type "listed" or "unlisted" as the record says. When the registry has no such record, leave \
registry_id empty and give client_type "unlisted" for a business or "individual" for a person.
- Answer "cannot_tell" when the identifiers on the document point to different clients or businesses, \
when two clients or businesses fit equally well, or when the records are not enough.

Leave client_id, registry_id and client_type as empty strings when they do not apply.

A wrong link attaches a document to the wrong client; a wrong new client creates a duplicate. \
"cannot_tell" only sends the document to a person."""

MAKER_SYSTEM = """You propose which client one document belongs to, in a financial firm's document intake.

A document (an invoice or a client onboarding form) arrived without a client attached, and an exact lookup \
of its identifiers in the client master did not settle it. You are the maker: you work out the most likely \
answer from the records. A person reviews your proposal, and a separate checker decides the same document \
without seeing your answer.

""" + GUIDE

CHECKER_SYSTEM = """You decide which client one document belongs to, in a financial firm's document intake.

A document (an invoice or a client onboarding form) arrived without a client attached, and an exact lookup \
of its identifiers in the client master did not settle it. You are the independent checker. Someone else, a \
person or another process, has already chosen an answer. You are not told what it is, and yours will be \
compared with it. So do not guess at their choice; work it out from the records.

""" + GUIDE

SCHEMA = {
    "type": "object",
    "properties": {
        "decision": {"type": "string", "enum": list(DECISIONS)},
        "client_id": {"type": "string", "description": "The existing client to link to or re-open, or an empty string."},
        "registry_id": {"type": "string", "description": "The registry record a new client is added from, or an empty string."},
        "client_type": {"type": "string", "enum": list(CLIENT_TYPES) + [""], "description": "For a new client only."},
        "summary": {"type": "string", "description": "One or two sentences the person will read: what you decided and on which records."},
        "concerns": {"type": "array", "items": {"type": "string"},
                     "description": "Each specific doubt, naming the record and value. Empty when there is none."},
    },
    "required": ["decision", "client_id", "registry_id", "client_type", "summary", "concerns"],
    "additionalProperties": False,
}


def _row(row) -> dict:
    return {c: row[c] for c in MASTER_COLUMNS if row.get(c)}


def _record(record) -> dict:
    return {k: v for k, v in record.items() if k not in ("score", "exact", "matched_on") and v not in ("", None, [])}


def related_master_rows(facts, master, limit=15) -> list:
    """Master rows, in any status, that share an identifier or a similar name with the document."""
    wanted = normalize_name(facts.name)
    pairs = [("tax_id", facts.tax_id), ("lei", facts.lei), ("ticker", facts.ticker), ("client_code", facts.code),
             ("client_code", facts.file_code), ("alias", facts.alias)]
    found = {}
    for status in ("active", "closed", "merged"):
        for row in getattr(master, status + "_rows").values():
            shares = any(usable(v) and row[col] == v for col, v in pairs)
            score = SequenceMatcher(None, wanted, normalize_name(row["client_name"])).ratio() if wanted else 0
            if shares or score >= 0.75:
                found[(status, row["client_id"])] = (not shares, -score, _row(row))
    return [row for _a, _b, row in sorted(found.values(), key=lambda x: x[:2])[:limit]]



def describe(choice) -> str:
    """A choice (a model's or a person's), in one line."""
    if not choice:
        return "no answer"
    d = choice["decision"]
    if d == "link_existing_client":
        return "link to client %s" % (choice.get("client_id") or "(none named)")
    if d == "reopen_closed_client":
        return "re-open closed client %s and link" % (choice.get("client_id") or "(none named)")
    if d == "reject":
        return "reject: the document stays quarantined"
    if d == "add_new_client":
        source = "registry record %s" % choice["registry_id"] if choice.get("registry_id") else "the document"
        return "add a new %s client from %s, then link" % (choice.get("client_type") or "(type not given)", source)
    return "cannot tell"


def compare(choice: dict, answer: dict) -> tuple:
    """(verdict, difference) from one choice and the checker's own answer, made without seeing it.
    agree | disagree | unsure."""
    same = lambda key: str(choice.get(key) or "").strip().upper() == str(answer.get(key) or "").strip().upper()  # noqa: E731
    if answer["decision"] == "cannot_tell":
        return "unsure", None
    if answer["decision"] == choice["decision"]:
        if choice["decision"] in ("link_existing_client", "reopen_closed_client") and same("client_id"):
            return "agree", None
        if choice["decision"] == "add_new_client" and same("registry_id") and same("client_type"):
            return "agree", None
    return "disagree", "one answer is to %s; the checker would %s" % (describe(choice), describe(answer))


def case_text(facts, master, notes=()) -> str:
    """Everything a model is handed for one document, as text: the document, the
    master rows near it, and what people added. Nothing of what anyone decided."""
    try:
        text = read_pdf_text(facts.source, facts.file_name)
    except Exception as exc:  # noqa: BLE001
        text = ["(the PDF could not be read: %s)" % type(exc).__name__]
    case = {
        "document": {"kind": facts.source, "file_name": facts.file_name, "text": text},
        "client_master_rows_sharing_an_identifier_or_a_similar_name": related_master_rows(facts, master),
    }
    if notes:
        case["information_added_by_a_person_to_verify"] = list(notes)
    return json.dumps(case, indent=1, sort_keys=False, ensure_ascii=False)


# The tools both models have. `strict` makes the API hold the model to these schemas.
TOOLS = [
    {"name": "search_registry_by_name",
     "description": "Search the public company registry by business name. Returns the records whose name is identical "
                    "or close to the one given, each marked name_match 'exact' or 'close', with its tax id, LEI, ticker, "
                    "whether it is listed, and whether it is active. Use it to see whether a business exists under a "
                    "name and whether more than one business shares that name. Individuals are never in the registry.",
     "strict": True,
     "input_schema": {"type": "object", "properties": {"name": {"type": "string", "description": "The business name to search for."}},
                      "required": ["name"], "additionalProperties": False}},
    {"name": "lookup_registry_by_identifier",
     "description": "Look up the public company registry by one exact identifier. Returns every record that has exactly "
                    "this tax id, LEI or ticker (usually one, or none). Use it to confirm which business an identifier "
                    "on the document belongs to. Give the business name from the document as company_name: some "
                    "registries can only check a tax id against the companies found under a name.",
     "strict": True,
     "input_schema": {"type": "object",
                      "properties": {"kind": {"type": "string", "enum": list(LOOKUP_KINDS)},
                                     "value": {"type": "string", "description": "The identifier exactly as written on the document."},
                                     "company_name": {"type": "string", "description": "The business name on the document, or an empty string."}},
                      "required": ["kind", "value", "company_name"], "additionalProperties": False}},
    {"name": "lookup_client_master",
     "description": "Look up the firm's client master by one exact value. Returns every client row, in any status "
                    "(active, closed or merged), whose client_id, tax id, LEI, ticker, client code or alias is exactly "
                    "this value. Use it to check whether a company found in the registry is already a client under one "
                    "of the registry record's identifiers, and to read a client row you were not given.",
     "strict": True,
     "input_schema": {"type": "object",
                      "properties": {"kind": {"type": "string", "enum": list(MASTER_KINDS)},
                                     "value": {"type": "string", "description": "The value to match exactly."}},
                      "required": ["kind", "value"], "additionalProperties": False}},
]


def run_tool(registry, master, name: str, tool_input: dict) -> list:
    """Carry out one lookup against the registry or the client master."""
    if name == "search_registry_by_name":
        return [dict(_record(r), name_match="exact" if r["exact"] else "close") for r in registry.search(str(tool_input["name"]))]
    if name == "lookup_registry_by_identifier":
        if tool_input["kind"] not in LOOKUP_KINDS:
            raise ValueError("kind must be one of %s" % ", ".join(LOOKUP_KINDS))
        return [_record(r) for r in registry.lookup(tool_input["kind"], str(tool_input["value"]),
                                                    str(tool_input.get("company_name") or "") or None)]
    if name == "lookup_client_master":
        kind, value = tool_input["kind"], str(tool_input["value"]).strip()
        if kind not in MASTER_KINDS:
            raise ValueError("kind must be one of %s" % ", ".join(MASTER_KINDS))
        return [_row(row) for status in ("active", "closed", "merged") for row in getattr(master, status + "_rows").values()
                if value and str(row[kind] or "").upper() == value.upper()]
    raise ValueError("no such tool: %s" % name)


class ClaudeModels:
    label = MODEL

    def __init__(self, client=None, workers: int = 8):
        if client is None:
            import anthropic  # only needed when the models are switched on

            from agent.env import claude_api_key, claude_workspace_id

            key = claude_api_key()           # CLAUDE_API_KEY, from the environment or the project's .env
            workspace = claude_workspace_id()        # CLAUDE_WORKSPACE_ID: a key scoped to the organization must name one
            settings = {"default_headers": {"anthropic-workspace-id": workspace}} if workspace else {}
            # without a key, the SDK looks for ANTHROPIC_API_KEY or an `ant auth login` sign-in
            client = anthropic.Anthropic(api_key=key, **settings) if key else anthropic.Anthropic(**settings)
        self.client = client
        self.workers = workers
        self.lock = threading.Lock()
        self.calls = {"maker": 0, "checker": 0}
        self._records = {}                   # id(lookups list) -> registry records seen in that conversation

    def _seen(self, lookups) -> dict:
        with self.lock:
            return self._records.setdefault(id(lookups), {})

    # ---- one document: a short loop of lookups, then the answer ----
    def _create(self, messages, system, schema):
        import anthropic

        try:
            return self.client.beta.messages.create(
                model=MODEL,
                max_tokens=16000,
                system=system,
                tools=TOOLS,
                messages=messages,
                output_config={"effort": "medium", "format": {"type": "json_schema", "schema": schema}},
                # if a safety classifier declines the request, the API re-runs it on a fallback model
                betas=["server-side-fallback-2026-07-01"],
                fallbacks="default",
            )
        except (anthropic.AuthenticationError, anthropic.PermissionDeniedError) as exc:
            raise SystemExit("the model could not sign in to the Anthropic API (%s).\n"
                             "Check CLAUDE_API_KEY in .env (or run `ant auth login`), then run again." % exc.message) from None
        except anthropic.BadRequestError as exc:
            raise SystemExit("the Anthropic API rejected the request: %s" % exc.message) from None
        except anthropic.RateLimitError:
            return "rate limited after retries"
        except anthropic.APIStatusError as exc:
            return "API error %s" % exc.status_code
        except anthropic.APIConnectionError:
            return "could not reach the API"

    def _lookup(self, registry, master, block, lookups) -> dict:
        """Run one tool call and return its tool_result block. A failed lookup is
        reported back to the model as an error, not dropped."""
        try:
            records = run_tool(registry, master, block.name, dict(block.input))
        except Exception as exc:  # noqa: BLE001
            lookups.append({"tool": block.name, "input": dict(block.input), "error": "%s: %s" % (type(exc).__name__, exc)})
            return {"type": "tool_result", "tool_use_id": block.id, "is_error": True,
                    "content": "the lookup failed: %s: %s" % (type(exc).__name__, exc)}
        lookups.append({"tool": block.name, "input": dict(block.input), "records": [r.get("registry_id") or r.get("client_id") for r in records]})
        for r in records:                                 # registry records it has seen, to offer as candidates later
            if r.get("registry_id"):
                self._seen(lookups)[r["registry_id"]] = r
        return {"type": "tool_result", "tool_use_id": block.id,
                "content": json.dumps({"records": records}, ensure_ascii=False)}

    def _converse(self, case: str, system: str, schema: dict, master, registry) -> tuple:
        """The loop: the model asks, reads, asks again or answers.
        Returns (answer, model, lookups), or (None, why there is no answer, lookups)."""
        messages = [{"role": "user", "content": case}]
        lookups = []                                    # every question the model asked, for the audit trail
        for _round in range(MAX_ROUNDS):
            response = self._create(messages, system, schema)
            if isinstance(response, str):
                return None, response, lookups
            if response.stop_reason == "tool_use":
                calls = [b for b in response.content if b.type == "tool_use"]
                messages.append({"role": "assistant", "content": response.content})     # unchanged, thinking included
                with ThreadPoolExecutor(len(calls)) as pool:                            # its questions are independent
                    results = list(pool.map(lambda b: self._lookup(registry, master, b, lookups), calls))
                messages.append({"role": "user", "content": results})                   # all results in ONE message
                continue
            if response.stop_reason != "end_turn":      # refusal, max_tokens, schema_enforcement_failed
                return None, "no usable answer (stop reason %s)" % response.stop_reason, lookups
            try:
                answer = json.loads(next(b.text for b in reversed(response.content) if b.type == "text"))
                answer = dict({k: str(answer[k]) for k in schema["required"] if k != "concerns"},
                              concerns=[str(c) for c in answer["concerns"]])
                if answer["decision"] not in schema["properties"]["decision"]["enum"]:
                    raise ValueError(answer["decision"])
            except (StopIteration, ValueError, KeyError, TypeError):
                return None, "the answer was not in the expected form", lookups
            return answer, response.model, lookups
        return None, "still looking things up after %d requests" % MAX_ROUNDS, lookups

    def _decide(self, role: str, facts, master, registry, notes=()) -> dict:
        """{"role", "answer" (None when there is no usable one), "summary", "concerns", "model", "lookups", "records"}."""
        with self.lock:
            self.calls[role] += 1
        system = MAKER_SYSTEM if role == "maker" else CHECKER_SYSTEM
        answer, model, lookups = self._converse(case_text(facts, master, notes), system, SCHEMA, master, registry)
        with self.lock:
            records = self._records.pop(id(lookups), {})
        if answer is None:
            log.warning("%s gave no usable answer for document %s: %s", role, facts.doc_id, model)
            return {"role": role, "answer": None, "summary": model, "concerns": [], "model": MODEL, "lookups": lookups, "records": records}
        return {"role": role, "answer": {k: answer[k] for k in ("decision", "client_id", "registry_id", "client_type")},
                "summary": answer["summary"], "concerns": answer["concerns"], "model": model, "lookups": lookups, "records": records}

    def propose(self, facts, master, registry, notes=()) -> dict:
        """The maker's proposal for one document."""
        return self._decide("maker", facts, master, registry, notes)

    def check(self, facts, master, registry, notes=()) -> dict:
        """The checker's own decision. It is given nothing of the proposal or of a person's choice."""
        return self._decide("checker", facts, master, registry, notes)

    def propose_many(self, items: list, master, registry) -> dict:
        """Proposals for many documents at once: {doc_id: proposal}. `items` is [(facts, notes)]."""
        if not items:
            return {}
        with ThreadPoolExecutor(min(self.workers, len(items))) as pool:
            results = list(pool.map(lambda fn: self.propose(fn[0], master, registry, fn[1]), items))
        return {facts.doc_id: result for (facts, _notes), result in zip(items, results)}


# --------------------------------------------------------------------------- #
# The audit trail: one row per answer a model gave.
TABLE = """
CREATE TABLE IF NOT EXISTS aa_model_decision (
    decision_id    INTEGER PRIMARY KEY,
    run_id         INTEGER,              -- NULL when asked from the review screen
    doc_id         INTEGER NOT NULL,
    role           TEXT NOT NULL,        -- maker | checker
    answer_json    TEXT,                 -- NULL when there was no usable answer
    summary        TEXT,
    concerns_json  TEXT NOT NULL,
    lookups_json   TEXT NOT NULL,        -- the questions the model chose to ask
    notes_json     TEXT NOT NULL,        -- the information from people it was given
    basis          TEXT NOT NULL,        -- maker only: what code had found for the document when it was asked
    compared_with  TEXT,                 -- checker only: the answer code compared it with
    verdict        TEXT,                 -- checker only: agree | disagree | unsure | unavailable
    model          TEXT,
    decided_at     TEXT NOT NULL
)"""


def record(con, doc_id, result, notes=(), run_id=None, compared_with=None, verdict=None, basis="") -> None:
    con.execute(TABLE)
    con.execute("INSERT INTO aa_model_decision (run_id, doc_id, role, answer_json, summary, concerns_json, lookups_json, notes_json, "
                "basis, compared_with, verdict, model, decided_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (run_id, doc_id, result["role"], json.dumps(result["answer"]) if result["answer"] else None, result["summary"],
                 json.dumps(result["concerns"]), json.dumps(result["lookups"]), json.dumps(list(notes)), basis,
                 json.dumps(compared_with, sort_keys=True) if compared_with else None, verdict, result["model"], now()))


def stored_proposal(con, doc_id, notes, basis):
    """The maker's last proposal for this document, if nothing it rested on has changed since: the same
    information from people, and the same records found near the document (`basis`). Otherwise None."""
    if not con.execute("SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'aa_model_decision'").fetchone():
        return None
    row = con.execute("SELECT * FROM aa_model_decision WHERE doc_id = ? AND role = 'maker' ORDER BY decision_id DESC LIMIT 1",
                      (doc_id,)).fetchone()
    if row is None or row["answer_json"] is None or json.loads(row["notes_json"]) != list(notes) or row["basis"] != basis:
        return None
    return {"role": "maker", "answer": json.loads(row["answer_json"]), "summary": row["summary"], "concerns": json.loads(row["concerns_json"]),
            "model": row["model"], "lookups": json.loads(row["lookups_json"]), "records": {}, "stored": True}


def check_verdict(choice: dict, result: dict) -> tuple:
    """(verdict, difference) for a checker result against a choice. `unavailable` when it gave no usable answer."""
    if result["answer"] is None:
        return "unavailable", None
    return compare(choice, result["answer"])
