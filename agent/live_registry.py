"""The real public registry: SEC EDGAR and GLEIF, asked over the internet.

    EDGAR  US companies that file with the SEC: name, ticker, exchange, EIN (tax id)
    GLEIF  legal entities worldwide that hold an LEI: name, LEI, status

Neither knows individuals, and neither knows a private company that has no SEC
filings and no LEI. `LiveRegistry` answers the same two questions as the
simulated registry in agent/registry.py (`search` and `lookup`), so the rest of
the agent does not change.

What each source can and cannot answer:

    ticker   EDGAR, directly.
    LEI      GLEIF, directly. EDGAR's own LEI field is usually empty.
    tax id   EDGAR has no search by EIN. A tax id is CHECKED, not searched: the
             companies EDGAR finds for the document's name are fetched, and the
             ones whose EIN equals the document's are returned. No name, no answer.
    name     both, then merged.

One business is one record. An EDGAR company and a GLEIF entity are treated as
the same business only when their names are identical after normalizing and
exactly one active GLEIF entity has that name. Otherwise they stay two records,
and the agent sends the document to a person instead of guessing.

Requests run in parallel (they are independent and spend their time waiting),
under each source's rate limit. The SEC asks every automated client to identify
itself: set SEC_USER_AGENT to your name or organisation and a contact email.
"""
from __future__ import annotations

import json
import re
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from collections import deque
from concurrent.futures import ThreadPoolExecutor

from agent.config import DATA
from agent.facts import normalize_name
from agent.registry import MAX_RESULTS, search_records

SEC_FILES = "https://www.sec.gov/files"
SEC_DATA = "https://data.sec.gov"
GLEIF_API = "https://api.gleif.org/api/v1"
TICKER_FILE_MAX_AGE = 24 * 3600      # the SEC rebuilds the company list daily
HYDRATE_LIMIT = 5                    # most company records fetched for one name


class RateLimiter:
    """At most `calls` requests in any `period` seconds, across all threads."""

    def __init__(self, calls: int, period: float):
        self.calls, self.period = calls, period
        self.sent = deque()
        self.lock = threading.Lock()

    def wait(self):
        while True:
            with self.lock:
                now = time.monotonic()
                while self.sent and now - self.sent[0] >= self.period:
                    self.sent.popleft()
                if len(self.sent) < self.calls:
                    self.sent.append(now)
                    return
                pause = self.period - (now - self.sent[0])
            time.sleep(max(pause, 0.01))


def get_json(url: str, headers: dict, limiter: RateLimiter, attempts: int = 3):
    """GET a JSON document. Returns None for 404. Retries a busy or failing server."""
    for attempt in range(1, attempts + 1):
        limiter.wait()
        try:
            # every url this module builds is a fixed https address of the SEC or GLEIF
            with urllib.request.urlopen(urllib.request.Request(url, headers=headers), timeout=10) as response:  # noqa: S310
                return json.loads(response.read())
        except urllib.error.HTTPError as exc:
            if exc.code == 404:
                return None
            if exc.code == 403 and "sec.gov" in url:
                raise SystemExit("the SEC refused the request (403). It wants SEC_USER_AGENT to name you and a "
                                 "contact email, for example: export SEC_USER_AGENT='Your Name you@example.com'") from None
            if exc.code not in (429, 500, 502, 503, 504) or attempt == attempts:
                raise
        except (urllib.error.URLError, TimeoutError):
            if attempt == attempts:
                raise
        time.sleep(2 ** attempt)          # 2s, then 4s


class Memo:
    """Remember answers by key. Safe to share between threads."""

    def __init__(self):
        self.values, self.lock = {}, threading.Lock()

    def get(self, key, make):
        with self.lock:
            if key in self.values:
                return self.values[key]
        value = make()
        with self.lock:
            return self.values.setdefault(key, value)


def digits(value) -> str:
    return re.sub(r"\D", "", value or "")


def format_ein(ein) -> str:
    """EDGAR gives an EIN as nine digits. The usual written form is NN-NNNNNNN."""
    d = digits(ein)
    return "%s-%s" % (d[:2], d[2:]) if len(d) == 9 else d


# --------------------------------------------------------------------------- #
# EDGAR
# --------------------------------------------------------------------------- #
class EdgarClient:
    def __init__(self, user_agent: str, files_url=SEC_FILES, data_url=SEC_DATA, cache_dir=DATA):
        self.headers = {"User-Agent": user_agent, "Accept-Encoding": "identity"}
        self.files_url, self.data_url = files_url.rstrip("/"), data_url.rstrip("/")
        self.cache_file = cache_dir / "edgar_company_tickers_exchange.json" if cache_dir else None
        self.limiter = RateLimiter(8, 1.0)             # the SEC allows 10 a second
        self.memo = Memo()
        self.lock = threading.Lock()
        self._companies = None

    def companies(self) -> list:
        """Every company with a ticker: [{'cik', 'name', 'ticker', 'exchange'}]. One download a day."""
        with self.lock:
            if self._companies is None:
                fresh = (self.cache_file and self.cache_file.exists()
                         and time.time() - self.cache_file.stat().st_mtime < TICKER_FILE_MAX_AGE)
                if fresh:
                    raw = json.loads(self.cache_file.read_text())
                else:
                    raw = get_json(self.files_url + "/company_tickers_exchange.json", self.headers, self.limiter)
                    if self.cache_file and self.cache_file.parent.exists():
                        self.cache_file.write_text(json.dumps(raw))
                self._companies = [dict(zip(raw["fields"], row)) for row in raw["data"]]
            return self._companies

    def record(self, cik: int, ticker: str = ""):
        """One company as a registry record, from its EDGAR submissions file."""
        d = self.memo.get(cik, lambda: get_json("%s/submissions/CIK%010d.json" % (self.data_url, cik),
                                                self.headers, self.limiter))
        if d is None:
            return None
        tickers = d.get("tickers") or []
        listed = bool(tickers) and any(d.get("exchanges") or [])
        business = (d.get("addresses") or {}).get("business") or {}
        return {"registry_id": "CIK-%010d" % cik, "registered_name": d["name"], "tax_id": format_ein(d.get("ein")),
                "lei": d.get("lei") or "", "ticker": ticker if ticker in tickers else (tickers[0] if tickers else ""),
                "tickers": tickers, "listing": "listed" if listed else "unlisted",
                "status": "active",                    # EDGAR has no "struck off" flag: see the README
                "city": business.get("city") or "", "source": "edgar"}

    def records(self, ciks: list, ticker: str = "") -> list:
        ciks = list(dict.fromkeys(ciks))
        if not ciks:
            return []
        with ThreadPoolExecutor(len(ciks)) as pool:
            return [r for r in pool.map(lambda cik: self.record(cik, ticker), ciks) if r]

    def by_ticker(self, ticker: str) -> list:
        wanted = ticker.strip().upper()
        return self.records([c["cik"] for c in self.companies() if (c["ticker"] or "").upper() == wanted], wanted)

    def ciks_named(self, name: str) -> list:
        """CIKs of the companies whose name is exactly `name` after normalizing."""
        wanted = normalize_name(name)
        return list(dict.fromkeys(c["cik"] for c in self.companies() if normalize_name(c["name"]) == wanted))

    def search(self, name: str) -> list:
        light = {c["cik"]: {"registry_id": c["cik"], "registered_name": c["name"]} for c in self.companies()}
        scored = {r["registry_id"]: r for r in search_records(list(light.values()), name)}
        keep = [cik for cik, r in scored.items() if r["exact"]] + [cik for cik, r in scored.items() if not r["exact"]]
        results = []
        for record in self.records(keep[:max(HYDRATE_LIMIT, sum(r["exact"] for r in scored.values()))]):
            cik = int(record["registry_id"][4:])
            results.append(dict(record, score=scored[cik]["score"], exact=scored[cik]["exact"]))
        return results

    def by_tax_id(self, tax_id: str, name) -> list:
        if not name or not digits(tax_id):
            return []
        return [r for r in self.search(name) if digits(r["tax_id"]) == digits(tax_id)]


# --------------------------------------------------------------------------- #
# GLEIF
# --------------------------------------------------------------------------- #
class GleifClient:
    def __init__(self, api_url=GLEIF_API):
        self.api_url = api_url.rstrip("/")
        self.headers = {"Accept": "application/vnd.api+json"}
        self.limiter = RateLimiter(50, 60.0)           # GLEIF allows 60 a minute
        self.memo = Memo()

    @staticmethod
    def _record(item) -> dict:
        entity, registration = item["attributes"]["entity"], item["attributes"]["registration"]
        successor = (entity.get("successorEntity") or {}).get("lei")
        return {"registry_id": "LEI-" + item["id"], "registered_name": entity["legalName"]["name"], "tax_id": "",
                "lei": item["id"], "ticker": "", "listing": "unlisted",
                "status": "active" if entity.get("status") == "ACTIVE" else "inactive",
                "lei_status": registration.get("status") or "", "successor_lei": successor or "",
                "city": (entity.get("legalAddress") or {}).get("city") or "", "source": "gleif"}

    def by_lei(self, lei: str):
        lei = lei.strip().upper()
        if not re.fullmatch(r"[A-Z0-9]{20}", lei):
            return None
        d = self.memo.get(("lei", lei), lambda: get_json("%s/lei-records/%s" % (self.api_url, lei),
                                                         self.headers, self.limiter))
        return self._record(d["data"]) if d else None

    def search(self, name: str) -> list:
        query = urllib.parse.urlencode({"filter[entity.legalName]": name, "page[size]": 10})
        d = self.memo.get(("name", normalize_name(name)), lambda: get_json(
            "%s/lei-records?%s" % (self.api_url, query), self.headers, self.limiter))
        return search_records([self._record(item) for item in (d or {}).get("data", [])], name)


# --------------------------------------------------------------------------- #
# both, as one registry
# --------------------------------------------------------------------------- #
class LiveRegistry:
    label = "EDGAR + GLEIF (live)"
    parallel = True          # agent.registry.ask_all sends one document's questions together

    def __init__(self, user_agent: str, edgar=None, gleif=None):
        self.edgar = edgar or EdgarClient(user_agent)
        self.gleif = gleif or GleifClient()

    def _both(self, ask_edgar, ask_gleif) -> tuple:
        with ThreadPoolExecutor(2) as pool:
            a, b = pool.submit(ask_edgar), pool.submit(ask_gleif)
            return a.result(), b.result()

    def _merge(self, edgar_records: list, gleif_records: list) -> list:
        """One record per business: give an EDGAR company its LEI when exactly
        one active GLEIF entity has the same name, and drop that duplicate."""
        merged, used = [], set()
        for record in edgar_records:
            same = [g for g in gleif_records if g["status"] == "active"
                    and normalize_name(g["registered_name"]) == normalize_name(record["registered_name"])]
            if len(same) == 1 and record["lei"] in ("", same[0]["lei"]):
                record = dict(record, lei=same[0]["lei"], source="edgar+gleif")
                used.add(same[0]["registry_id"])
            merged.append(record)
        return merged + [g for g in gleif_records if g["registry_id"] not in used]

    def search(self, name: str) -> list:
        results = self._merge(*self._both(lambda: self.edgar.search(name), lambda: self.gleif.search(name)))
        results.sort(key=lambda r: (-r["score"], r["registry_id"]))
        exact = [r for r in results if r["exact"]]
        return exact + [r for r in results if not r["exact"]][:max(0, MAX_RESULTS - len(exact))]

    def _with_lei(self, edgar_records: list) -> list:
        """EDGAR records, each with its LEI looked up in GLEIF by name."""
        if not edgar_records:
            return []
        with ThreadPoolExecutor(len(edgar_records)) as pool:
            found = list(pool.map(lambda r: self.gleif.search(r["registered_name"]), edgar_records))
        return [self._merge([record], gleif_records)[0] for record, gleif_records in zip(edgar_records, found)]

    def lookup(self, kind: str, value: str, name=None) -> list:
        if kind == "ticker":
            results = self._with_lei(self.edgar.by_ticker(value))
        elif kind == "tax_id":
            results = self._with_lei(self.edgar.by_tax_id(value, name))
        elif kind == "lei":
            entity = self.gleif.by_lei(value)
            if entity is None:
                return []
            # the same business in EDGAR, if exactly one company there has this name
            ciks = self.edgar.ciks_named(entity["registered_name"])
            company = self.edgar.records(ciks) if len(ciks) == 1 and entity["status"] == "active" else []
            results = ([dict(company[0], lei=entity["lei"], source="edgar+gleif")]
                       if company and company[0]["lei"] in ("", entity["lei"]) else [entity])
        else:
            return []
        return [dict(r, matched_on=kind) for r in results]
