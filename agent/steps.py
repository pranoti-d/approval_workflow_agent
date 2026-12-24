"""The decision, as four small steps that pass one `state` dict along.

    ladder_step     climb the rungs: look each identifier up in the client master
    name_step       no identifier matched: is the NAME an active client's?
    registry_step   still nothing: ask the public registry, by identifier and by name
    decide_step     turn the registry answer into a decision

Each step reads the state, adds to it and returns it. A step does nothing once
`state["decision"]` is set. None of them writes to the database: the decision
is applied afterwards, in agent/actions.py. Keeping "decide" and "write" apart
is what makes a dry run and the audit trail cheap.

The client master is the authority on who is a client. The public registry is
only evidence, and it knows companies, not people.

A decision is one of:

    auto_link     the document belongs to a client that is already in the master
    auto_create   a NEWLY LISTED company the master does not have: an identifier
                  on the document (tax id, LEI or ticker) and its name both match
                  one active listed company in the registry. Add it, then link.
    review        anything else: a person decides, with candidates to pick from.
                  Every other new client is added by a person, never by the agent.
"""
from __future__ import annotations

from agent.facts import normalize_name, usable, within_one_edit
from agent.registry import ask_all

# The ladder. Strongest identifier first; the first rung that matches names the
# decision, but every rung is climbed so that a disagreement is noticed.
#         rung name            master column   attribute of DocFacts
RUNGS = (("R1_tax_id",         "tax_id",       "tax_id"),
         ("R2_lei",            "lei",          "lei"),
         ("R3_ticker",         "ticker",       "ticker"),
         ("R4_body_code",      "client_code",  "code"),
         ("R5_file_name_code", "client_code",  "file_code"),
         ("R6_alias",          "alias",        "alias"))
NAME_RUNG = "R7_master_name"
REGISTRY_RUNG = "R8_registry"

# Identifiers that exist outside this firm, so the public registry can check them.
STRONG = ("tax_id", "lei", "ticker")


def new_state(facts) -> dict:
    return {"facts": facts, "hits": [], "closed_ids": [], "merged_ids": [], "candidates": [], "evidence": [],
            "registry": None, "decision": None}


def _decide(state, outcome, reason, rung=None, client_id=None, create=None, enrich=None):
    state["decision"] = {"outcome": outcome, "reason": reason, "rung": rung, "client_id": client_id,
                         "create": create, "enrich": enrich or {}}
    return state


def _review(state, reason):
    return _decide(state, "review", reason)


def _add_master_candidate(state, row, kind, why):
    if any(c["kind"] == kind and c.get("client_id") == row["client_id"] for c in state["candidates"]):
        return
    state["candidates"].append({
        "kind": kind, "client_id": row["client_id"], "client_name": row["client_name"],
        "client_type": row["client_type"], "client_code": row["client_code"], "alias": row["alias"],
        "tax_id": row["tax_id"], "lei": row["lei"], "ticker": row["ticker"], "why": why})


def _add_registry_candidate(state, record, master):
    if any(c["kind"] == "registry" and c["record"]["registry_id"] == record["registry_id"] for c in state["candidates"]):
        return
    active = sorted(master.active["tax_id"].get(record["tax_id"], ()))
    closed = sorted(master.closed["tax_id"].get(record["tax_id"], ()))
    merged = sorted(master.merged["tax_id"].get(record["tax_id"], ()))
    in_master = (("active client %s" % active[0]) if active else ("closed client %s" % closed[0]) if closed
                 else ("merged client %s" % merged[0]) if merged else "not in the master")
    if "matched_on" in record:
        how = "registry %s equals the document's" % record["matched_on"].replace("_", " ")
    elif record.get("matched_former_name"):
        how = "the registry lists '%s' as a FORMER name of this company" % record["matched_former_name"]
    else:
        how = "registry name %s (score %.2f)" % ("is an exact match" if record["exact"] else "is close", record["score"])
    state["candidates"].append({
        "kind": "registry", "client_name": record["registered_name"], "tax_id": record["tax_id"],
        "lei": record.get("lei", ""), "ticker": record.get("ticker", ""),
        "why": "%s, %s company, registry status %s, %s%s" % (
            how, record["listing"], record["status"], in_master, ". Registry note: %s" % record["note"] if record.get("note") else ""),
        "record": record})


def _code_and_alias(state, f, row):
    """Compare the document's code and alias with one master row.

    Returns what the document can fill in on the master row ({} when nothing),
    or None when a code or alias is clearly a different value.
    """
    enrich = {}
    for column, value in (("client_code", f.code), ("alias", f.alias)):
        if not usable(value) or value == row[column]:
            continue
        if not row[column]:
            enrich[column] = value                          # the master row has no value yet
        elif within_one_edit(value, row[column]):
            state["evidence"].append("%s on document %s is one keystroke from the master's %s" % (
                column, value, row[column]))
        else:
            state["evidence"].append("%s on document %s is not the master's %s" % (column, value, row[column]))
            return None
    return enrich


# --------------------------------------------------------------------------- #
# step 1: the rung ladder
# --------------------------------------------------------------------------- #
def ladder_step(state, master):
    f = state["facts"]
    pointing = {}                       # active client id -> the rungs that point to it
    closed_ids, merged_ids = set(), set()
    for rung, column, attr in RUNGS:
        value = getattr(f, attr)
        if not usable(value):
            continue
        if attr == "file_code" and value == f.code:
            continue                    # the same code twice is one piece of evidence, not two
        active = master.active[column].get(value, set())
        closed = set() if active else master.closed[column].get(value, set())
        merged = set() if active else master.merged[column].get(value, set())
        state["hits"].append({"rung": rung, "value": value, "active": sorted(active), "closed": sorted(closed),
                              "merged": sorted(merged)})
        for client_id in active:
            pointing.setdefault(client_id, []).append(rung)
        closed_ids |= closed
        merged_ids |= merged
        found = ", ".join(sorted(active)) if active else " and ".join(
            "%s row only (%s)" % (label, ", ".join(sorted(ids))) for label, ids in (("closed", closed), ("merged", merged))
            if ids) or "not in the master"
        state["evidence"].append("%s: %s -> %s" % (rung, value, found))

    if len(pointing) > 1:
        # the identifiers disagree (code says A, tax id says B): never guess
        for client_id, rungs in pointing.items():
            _add_master_candidate(state, master.active_rows[client_id], "master_active", "matched by " + ", ".join(rungs))
        return _review(state, "id_conflict")

    if len(pointing) == 1:
        client_id, rungs = next(iter(pointing.items()))
        row = master.active_rows[client_id]
        # name guard: a code can be mistyped into another client's code, and a ticker gets reused
        if f.name and normalize_name(f.name) != normalize_name(row["client_name"]):
            state["evidence"].append("name on document '%s' is not the master name '%s'" % (f.name, row["client_name"]))
            _add_master_candidate(state, row, "master_active", "matched by " + ", ".join(rungs))
            return _review(state, "name_differs_from_master")
        if f.name:
            state["evidence"].append("name on document equals the master name")
        # A tax id, LEI or ticker that found nobody must not contradict the client
        # the other rungs found: the master's own value for it has to be empty.
        for attr in STRONG:
            value = getattr(f, attr)
            if usable(value) and row[attr] and row[attr] != value:
                state["evidence"].append("%s on document %s is not the master's %s" % (attr, value, row[attr]))
                _add_master_candidate(state, row, "master_active", "matched by " + ", ".join(rungs))
                return _review(state, "identifier_disagrees")
        return _decide(state, "auto_link", "rung_match", rung=rungs[0], client_id=client_id)

    # No active client. Collect what a reviewer would want to see, then go on.
    state["closed_ids"], state["merged_ids"] = sorted(closed_ids), sorted(merged_ids)
    for client_id in state["merged_ids"]:
        old = master.merged_rows[client_id]
        successor = master.active_rows.get(old["successor_client_id"])
        state["evidence"].append("client %s (%s) was merged into %s" % (
            client_id, old["client_name"], old["successor_client_id"] or "an unknown client"))
        if successor:
            _add_master_candidate(state, successor, "master_active",
                                  "successor of MERGED client %s (%s)" % (client_id, old["client_name"]))
    for client_id in state["closed_ids"]:
        _add_master_candidate(state, master.closed_rows[client_id], "master_closed", "identifier matches this CLOSED client")
    if usable(f.alias):
        for alias, ids in sorted(master.active["alias"].items()):
            if within_one_edit(f.alias, alias):
                for client_id in sorted(ids):
                    _add_master_candidate(state, master.active_rows[client_id], "master_active",
                                          "alias %s is one keystroke from %s" % (f.alias, alias))
    return state


# --------------------------------------------------------------------------- #
# step 2: the client master, by name
# --------------------------------------------------------------------------- #
def name_step(state, master, registry):
    """No identifier matched. An exact name can still be enough for a COMPANY,
    as long as nothing on the document or in the registry speaks against it.
    It is never enough for a person: two people can share a name."""
    f = state["facts"]
    if state["decision"] is not None or state["closed_ids"] or state["merged_ids"] or not f.name:
        return state
    ids = sorted(master.active_names.get(normalize_name(f.name), ()))
    state["evidence"].append("%s: '%s' -> %s" % (NAME_RUNG, f.name, ", ".join(ids) or "no active client has this exact name"))
    if not ids:
        return state
    for client_id in ids:
        _add_master_candidate(state, master.active_rows[client_id], "master_active",
                              "name on document equals this client's name")
    if len(ids) > 1:
        return _review(state, "master_name_ambiguous")
    row = master.active_rows[ids[0]]
    if row["client_type"] == "individual":
        state["evidence"].append("%s is an individual: a name alone does not identify a person" % row["client_id"])
        return _review(state, "individual_name_only")
    for attr in STRONG:
        if usable(getattr(f, attr)):                        # it did not match on the ladder, so it is not this client's
            state["evidence"].append("%s on document %s is not the master's %s" % (
                attr, getattr(f, attr), row[attr] or "(none recorded)"))
            return _review(state, "identifier_disagrees")
    enrich = _code_and_alias(state, f, row)
    if enrich is None:
        return _review(state, "identifier_disagrees")
    # another business = an exact-name record that shares no tax id, LEI or ticker with this client
    others = [r for r in registry.search(f.name) if r["exact"]
              and not any(r.get(column) and r[column] == row[column] for column in STRONG)]
    if others:
        for record in others:
            _add_registry_candidate(state, record, master)
        state["evidence"].append("the registry has %d other business(es) with this exact name" % len(others))
        return _review(state, "name_shared_in_registry")
    state["evidence"].append("no other business in the registry has this exact name")
    return _decide(state, "auto_link", "master_name_match", rung=NAME_RUNG, client_id=row["client_id"], enrich=enrich)


# --------------------------------------------------------------------------- #
# step 3: the public registry, by identifier and by name
# --------------------------------------------------------------------------- #
def registry_step(state, registry):
    if state["decision"] is not None:
        return state
    f = state["facts"]
    identifiers = {attr: getattr(f, attr) for attr in STRONG if usable(getattr(f, attr))}
    state["registry"] = ask_all(registry, identifiers, f.name)       # all of them at once when the registry is remote
    for attr, records in state["registry"]["by_id"].items():
        state["evidence"].append("%s: registry lookup of %s %s -> %d record(s)" % (
            REGISTRY_RUNG, attr, identifiers[attr], len(records)))
    if f.name:
        by_name = state["registry"]["by_name"]
        state["evidence"].append("%s: registry search for '%s' -> %d result(s), %d exact" % (
            REGISTRY_RUNG, f.name, len(by_name), sum(1 for r in by_name if r["exact"])))
    return state


# --------------------------------------------------------------------------- #
# step 4: decide
# --------------------------------------------------------------------------- #
def decide_step(state, master):
    if state["decision"] is not None:
        return state
    f = state["facts"]
    by_id, by_name = state["registry"]["by_id"], state["registry"]["by_name"]
    for record in [r for records in by_id.values() for r in records] + by_name:
        _add_registry_candidate(state, record, master)

    if state["closed_ids"]:
        return _review(state, "client_closed_in_master")       # re-opening a client is a person's call
    if state["merged_ids"]:
        return _review(state, "client_merged_in_master")       # so is following a merger
    if not f.name:
        return _review(state, "no_name_on_document")

    # Which registry record is this document about?
    exact = [r for r in by_name if r["exact"]]
    if by_id:
        found = {r["registry_id"]: r for records in by_id.values() for r in records}
        if not found:
            # the document has an identifier and the registry does not know it
            return _review(state, "registry_identifier_differs" if exact
                           else "no_exact_registry_match" if by_name else "no_registry_match")
        if len(found) > 1 or not all(by_id.values()):
            return _review(state, "registry_identifiers_disagree")
        record = next(iter(found.values()))
        if normalize_name(record["registered_name"]) != normalize_name(f.name):
            state["evidence"].append("name on document '%s' is not the registry name '%s'" % (
                f.name, record["registered_name"]))
            return _review(state, "registry_name_differs")     # a reused ticker, or a mistyped identifier
        state["evidence"].append("%s and the name on the document equal registry record %s" % (
            " and ".join(by_id), record["registry_id"]))
    else:
        if not by_name:
            return _review(state, "no_registry_match")
        if not exact:
            return _review(state, "no_exact_registry_match")
        if len(exact) > 1:
            return _review(state, "registry_name_ambiguous")
        record = exact[0]
    if record["status"] != "active":
        return _review(state, "registry_entity_not_active")

    # Is that business already in the master under an identifier the document did not carry?
    known = {status: set() for status in ("active", "closed", "merged")}
    for column in STRONG:
        if record.get(column):
            for status in known:
                known[status] |= getattr(master, status)[column].get(record[column], set())
    if len(known["active"]) > 1:
        return _review(state, "registry_record_matches_several_clients")
    if len(known["active"]) == 1:
        row = master.active_rows[next(iter(known["active"]))]
        _add_master_candidate(state, row, "master_active", "has an identifier of registry record %s" % record["registry_id"])
        if normalize_name(row["client_name"]) != normalize_name(f.name):
            return _review(state, "name_differs_from_master")
        enrich = _code_and_alias(state, f, row)
        if enrich is None:
            return _review(state, "identifier_disagrees")
        for column in STRONG:
            if record.get(column) and row[column] and record[column] != row[column]:
                state["evidence"].append("registry %s %s is not the master's %s" % (column, record[column], row[column]))
                return _review(state, "identifier_disagrees")
            if record.get(column) and not row[column]:
                enrich[column] = record[column]             # the registry knows what the master row lacks
        state["evidence"].append("registry record %s is active client %s" % (record["registry_id"], row["client_id"]))
        return _decide(state, "auto_link", "registry_match_existing_client", rung=REGISTRY_RUNG,
                       client_id=row["client_id"], enrich=enrich)
    if known["closed"]:
        for client_id in sorted(known["closed"]):
            _add_master_candidate(state, master.closed_rows[client_id], "master_closed",
                                  "has an identifier of registry record %s" % record["registry_id"])
        return _review(state, "client_closed_in_master")
    if known["merged"]:
        return _review(state, "client_merged_in_master")

    # A business the master does not have. Only one kind is added without a person.
    state["evidence"].append("registry record %s is not in the master: a new client" % record["registry_id"])
    if not by_id:
        return _review(state, "new_client_name_only")           # a name is not proof for a new client
    if record["listing"] != "listed":
        return _review(state, "new_client_not_listed")
    if usable(f.code) and usable(f.file_code) and f.code != f.file_code:
        return _review(state, "document_codes_disagree")        # which code would the new client get?
    return _decide(state, "auto_create", "new_listed_identifier_match", rung=REGISTRY_RUNG, create=record)


def evaluate(facts, master, registry) -> dict:
    """Run the four steps for one document and return the finished state."""
    state = ladder_step(new_state(facts), master)
    state = name_step(state, master, registry)
    state = registry_step(state, registry)
    return decide_step(state, master)
