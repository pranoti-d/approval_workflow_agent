"""The public company registry: look a business up by name or by identifier.

THE REGISTRY IS SIMULATED, and its records are invented. It stands in for the
public sources a real version would call: EDGAR for US listed companies (name,
ticker, tax id) and GLEIF for LEIs. It knows companies only. No public source
identifies an individual, so a person is never found here.

The agent depends on two calls, so a real client can replace these classes
without touching the rest:

    search(name)                businesses whose name is close to `name`
    lookup(kind, value, name)   businesses whose tax_id / lei / ticker is exactly `value`.
                                `name` is the name on the document: a hint for a source
                                that cannot search by that identifier (EDGAR and tax ids)

Three clients, same behaviour:

    LocalRegistry  reads data/registry.json directly (the default)
    HttpRegistry   asks scripts/registry_server.py over HTTP, like a real service
    LiveRegistry   the real thing, EDGAR and GLEIF: agent/live_registry.py
"""
from __future__ import annotations

import json
import threading
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from difflib import SequenceMatcher

from agent.facts import normalize_name

MIN_SCORE = 0.75   # below this a name is not worth showing to a reviewer
MAX_RESULTS = 5
LOOKUP_KINDS = ("tax_id", "lei", "ticker")


def search_records(records: list, name: str) -> list:
    """Return the registry records whose name is close to `name`, best first.

    Each result is the record plus:
        score  0..1 similarity of the normalized names
        exact  True only when the normalized names are identical
        matched_former_name  set when the record was found under a name it used to have
    """
    wanted = normalize_name(name)
    if not wanted:
        return []
    results = []
    for record in records:
        have = normalize_name(record["registered_name"])
        score = SequenceMatcher(None, wanted, have).ratio()
        if score >= MIN_SCORE:
            results.append(dict(record, score=round(score, 3), exact=(wanted == have)))
            continue
        # A company is also found under a name it used to have. That is a lead for
        # a person, never an exact match: the name on the document is out of date.
        for old in record.get("former_names") or ():
            score = SequenceMatcher(None, wanted, normalize_name(old)).ratio()
            if score >= MIN_SCORE:
                results.append(dict(record, score=round(score, 3), exact=False, matched_former_name=old))
                break
    results.sort(key=lambda r: (-r["score"], r["registry_id"]))
    exact = [r for r in results if r["exact"]]
    # never cut an exact match off: two exact matches is an ambiguity the agent must see
    return exact + [r for r in results if not r["exact"]][:max(0, MAX_RESULTS - len(exact))]


def lookup_records(records: list, kind: str, value: str) -> list:
    """Return the records whose `kind` identifier is exactly `value`."""
    if kind not in LOOKUP_KINDS or not value:
        return []
    return [dict(r, matched_on=kind) for r in records if r.get(kind) == value]


def ask_all(registry, identifiers: dict, name: str) -> dict:
    """Ask every question one document has: {'by_id': {kind: records}, 'by_name': records}.

    The questions do not depend on each other. A registry that answers over the
    internet (`parallel = True`) gets them all at once, so a document waits for
    the slowest answer instead of the sum of them. A local file gains nothing
    from threads and is asked in order.
    """
    jobs = {kind: (lambda k=kind, v=value: registry.lookup(k, v, name)) for kind, value in identifiers.items()}
    if name:
        jobs["name"] = lambda: registry.search(name)
    if getattr(registry, "parallel", False) and len(jobs) > 1:
        with ThreadPoolExecutor(len(jobs)) as pool:
            futures = {key: pool.submit(job) for key, job in jobs.items()}
            answers = {key: future.result() for key, future in futures.items()}
    else:
        answers = {key: job() for key, job in jobs.items()}
    return {"by_id": {kind: answers[kind] for kind in identifiers}, "by_name": answers.get("name", [])}


class LocalRegistry:
    label = "local file"

    def __init__(self, path):
        self.records = json.loads(path.read_text())

    def search(self, name: str) -> list:
        return search_records(self.records, name)

    def lookup(self, kind: str, value: str, name=None) -> list:
        return lookup_records(self.records, kind, value)


class HttpRegistry:
    def __init__(self, base_url: str):
        if urllib.parse.urlparse(base_url).scheme not in ("http", "https"):
            raise SystemExit("--registry-url must be an http or https address, not %r" % base_url)
        self.base_url = base_url.rstrip("/")
        self.label = self.base_url

    def _get(self, path: str, **params) -> list:
        url = "%s/%s?%s" % (self.base_url, path, urllib.parse.urlencode(params))
        with urllib.request.urlopen(url, timeout=10) as response:  # noqa: S310 - the scheme is checked in __init__
            return json.loads(response.read())

    def search(self, name: str) -> list:
        return self._get("search", name=name)

    def lookup(self, kind: str, value: str, name=None) -> list:
        return self._get("lookup", kind=kind, value=value)


class CachedRegistry:
    """Ask the registry once per distinct question in a run, and count the calls."""

    def __init__(self, registry):
        self.registry = registry
        self.label = registry.label
        self.parallel = getattr(registry, "parallel", False)
        self.cache = {}
        self.calls = 0
        self.lock = threading.Lock()

    def _ask(self, key, ask):
        with self.lock:
            if key in self.cache:
                return self.cache[key]
            self.calls += 1
        answer = ask()                    # outside the lock: this is the slow part
        with self.lock:
            return self.cache.setdefault(key, answer)

    def search(self, name: str) -> list:
        return self._ask(("name", normalize_name(name)), lambda: self.registry.search(name))

    def lookup(self, kind: str, value: str, name=None) -> list:
        return self._ask((kind, value, normalize_name(name)), lambda: self.registry.lookup(kind, value, name))
