"""The sample data this project runs on: a client master, a public registry and
quarantined documents, built here and not copied from anywhere.

WHAT IS REAL AND WHAT IS NOT

    real      the companies, their names and former names, their tickers, and
              the events: renames, acquisitions, spin-offs, failures
    invented  every client code, alias, tax id and LEI; every invoice, form,
              date and amount; the three individuals; and the idea that any of
              these companies is a client of anyone

The tax ids are written TIN-######## and the LEIs start with 9999 so that
neither can be mistaken for a real one. Tickers are real, so a ticker here
finds the same company on a real exchange; a tax id or an LEI finds nothing.

Everything is deterministic: the same call gives the same data every time.

    seed_into(con)        fill an EMPTY database: tables, master, documents, baseline
    registry_records()    the simulated public registry, as a list of records
    write_pdfs(folder)    one PDF per document, under folder/invoices and folder/onboarding
"""
from __future__ import annotations

import hashlib
import random
from pathlib import Path

from agent.config import SAMPLE_MARKER, WORK_MARKER

SEED = 20261223
CREATED = "2026-12-01T09:00:00+00:00"

# name, ticker ('' = not listed), alias
LISTED = [
    ("Apple Inc.", "AAPL", "APPLEI"), ("Microsoft Corporation", "MSFT", "MSFTCO"), ("Alphabet Inc.", "GOOGL", "ALPHAB"),
    ("Amazon.com, Inc.", "AMZN", "AMAZON"), ("Meta Platforms, Inc.", "META", "METAPL"), ("NVIDIA Corporation", "NVDA", "NVIDIA"),
    ("Tesla, Inc.", "TSLA", "TESLAI"), ("JPMorgan Chase & Co.", "JPM", "JPMORG"), ("Johnson & Johnson", "JNJ", "JNJCOR"),
    ("Exxon Mobil Corporation", "XOM", "EXXONM"), ("Walmart Inc.", "WMT", "WALMAR"), ("The Coca-Cola Company", "KO", "COCACO"),
    ("PepsiCo, Inc.", "PEP", "PEPSIC"), ("Pfizer Inc.", "PFE", "PFIZER"), ("Cisco Systems, Inc.", "CSCO", "CISCOS"),
    ("Intel Corporation", "INTC", "INTELC"), ("Oracle Corporation", "ORCL", "ORACLE"),
    ("International Business Machines Corporation", "IBM", "IBMCOR"), ("The Walt Disney Company", "DIS", "DISNEY"),
    ("Netflix, Inc.", "NFLX", "NETFLX"), ("Salesforce, Inc.", "CRM", "SALESF"), ("Chevron Corporation", "CVX", "CHEVRO"),
    ("The Boeing Company", "BA", "BOEING"), ("3M Company", "MMM", "MMMCOM"), ("General Electric Company", "GE", "GENELE"),
    ("Broadcom Inc.", "AVGO", "BROADC"), ("Block, Inc.", "XYZ", "BLOCKI"), ("Elevance Health, Inc.", "ELV", "ELEVAN"),
    ("Booking Holdings Inc.", "BKNG", "BOOKIN"), ("RTX Corporation", "RTX", "RTXCOR"), ("Visa Inc.", "V", "VISAIN"),
    ("The Procter & Gamble Company", "PG", "PROCTE"), ("Bristol-Myers Squibb Company", "BMY", "BRISTO"),
    ("Adobe Inc.", "ADBE", "ADOBEI"), ("Caterpillar Inc.", "CAT", "CATERP"),
]
UNLISTED = [("Cargill, Incorporated", "CARGIL"), ("Publix Super Markets, Inc.", "PUBLIX"), ("Stripe, Inc.", "STRIPE"),
            ("Space Exploration Technologies Corp.", "SPACEX")]
INDIVIDUALS = [("Meera Kulkarni", "MKULKA"), ("Daniel Okafor", "DOKAFO")]       # invented people
NEW_INDIVIDUAL = "Lucia Fernandez"                                             # invented, not a client

# A company that was acquired: the master keeps its row as 'merged' and names the acquirer.
#          old name, old ticker, alias, acquirer, what happened
MERGED = [
    ("Activision Blizzard, Inc.", "ATVI", "ACTIVI", "Microsoft Corporation", "Acquired by Microsoft Corporation in October 2023"),
    ("VMware, Inc.", "VMW", "VMWARE", "Broadcom Inc.", "Acquired by Broadcom Inc. in November 2023"),
    ("Splunk Inc.", "SPLK", "SPLUNK", "Cisco Systems, Inc.", "Acquired by Cisco Systems, Inc. in March 2024"),
    ("Pioneer Natural Resources Company", "PXD", "PIONEE", "Exxon Mobil Corporation", "Acquired by Exxon Mobil Corporation in May 2024"),
    ("Hess Corporation", "HES", "HESSCO", "Chevron Corporation", "Acquired by Chevron Corporation in July 2025"),
    ("Slack Technologies, Inc.", "WORK", "SLACKT", "Salesforce, Inc.", "Acquired by Salesforce, Inc. in July 2021"),
    ("Celgene Corporation", "CELG", "CELGEN", "Bristol-Myers Squibb Company", "Acquired by Bristol-Myers Squibb Company in November 2019"),
    ("First Republic Bank", "FRC", "FIRSTR", "JPMorgan Chase & Co.",
     "Failed in May 2023; its deposits and most of its assets were sold to JPMorgan Chase"),
]
# A company that stopped trading: the master keeps its row as 'closed'.
CLOSED = [
    ("Bed Bath & Beyond Inc.", "BBBY", "BEDBAT", "listed", "Filed for bankruptcy in April 2023 and closed its stores"),
    ("SVB Financial Group", "SIVB", "SVBFIN", "listed", "Filed for bankruptcy in March 2023 after Silicon Valley Bank failed"),
    ("Sears Holdings Corporation", "SHLD", "SEARSH", "listed", "Filed for bankruptcy in October 2018"),
    ("Signature Bank", "SBNY", "SIGNAT", "listed", "Closed by its regulator in March 2023"),
    ("Lehman Brothers Holdings Inc.", "LEH", "LEHMAN", "listed", "Filed for bankruptcy in September 2008"),
    ('Toys "R" Us, Inc.', "", "TOYSRU", "unlisted", "Liquidated its United States business in 2018"),
]
# A company that changed its name. The master and the registry hold the new name.
#          former name, current name, when
RENAMED = [
    ("Facebook, Inc.", "Meta Platforms, Inc.", "October 2021"),
    ("Square, Inc.", "Block, Inc.", "December 2021"),
    ("Anthem, Inc.", "Elevance Health, Inc.", "June 2022"),
    ("The Priceline Group Inc.", "Booking Holdings Inc.", "February 2018"),
    ("Raytheon Technologies Corporation", "RTX Corporation", "July 2023"),
    ("Google Inc.", "Alphabet Inc.", "October 2015, when Alphabet became the holding company"),
]
OLD_TICKER = {"Block, Inc.": "SQ", "Meta Platforms, Inc.": "FB"}                # replaced when the ticker changed
# A company split off from a client. Listed in the registry; the master does not have it.
#          new company, ticker, parent, when
SPUN_OFF = [
    ("GE Vernova Inc.", "GEV", "General Electric Company", "April 2024"),
    ("GE HealthCare Technologies Inc.", "GEHC", "General Electric Company", "January 2023"),
    ("Kenvue Inc.", "KVUE", "Johnson & Johnson", "2023"),
    ("Solventum Corporation", "SOLV", "3M Company", "April 2024"),
]
NEWLY_LISTED = [("Arm Holdings plc", "ARM", "Listed in September 2023"), ("Reddit, Inc.", "RDDT", "Listed in March 2024")]
# In the registry only: real companies that are not clients.
OTHER_LISTED = [("Intuit Inc.", "INTU"), ("Apple Hospitality REIT, Inc.", "APLE"), ("General Motors Company", "GM"),
                ("General Mills, Inc.", "GIS"), ("General Dynamics Corporation", "GD")]
OTHER_UNLISTED = [("Mars, Incorporated", ""), ("Bechtel Corporation", "")]
X_CORP = ("X Corp.", "Twitter, Inc.", "Twitter, Inc. was taken private in October 2022 and merged into X Corp. in 2023")


def _number(text: str, salt: str) -> int:
    return int(hashlib.sha256(("%s|%s|%d" % (salt, text, SEED)).encode()).hexdigest(), 16)


def tax_id_of(name: str) -> str:
    return "TIN-%08d" % (_number(name, "tax") % 100000000)


def lei_of(name: str) -> str:
    n, digits = _number(name, "lei"), "0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZ"
    out = ""
    for _ in range(16):
        n, r = divmod(n, 36)
        out += digits[r]
    return "9999" + out


def code_of(name: str) -> str:
    return "%06d" % (_number(name, "code") % 900000 + 100000)


class World:
    """Every client row, registry record and document, worked out once."""

    def __init__(self):
        self.clients = []                 # client_master rows, as dicts
        self.by_name = {}
        n = 0

        def add(name, client_type, ticker, alias, status="active", successor=None):
            nonlocal n
            n += 1
            row = {"client_id": "C%04d" % n, "client_code": code_of(name), "alias": alias, "tax_id": tax_id_of(name),
                   "client_name": name, "status": status, "client_type": client_type, "ticker": ticker,
                   "lei": lei_of(name) if client_type == "listed" else "", "successor_client_id": successor}
            self.clients.append(row)
            self.by_name[name] = row
            return row

        for name, ticker, alias in LISTED:
            add(name, "listed", ticker, alias)
        for name, alias in UNLISTED:
            add(name, "unlisted", "", alias)
        for name, alias in INDIVIDUALS:
            add(name, "individual", "", alias)
        for name, ticker, alias, acquirer, _what in MERGED:
            add(name, "listed", ticker, alias, "merged", self.by_name[acquirer]["client_id"])
        for name, ticker, alias, client_type, _what in CLOSED:
            add(name, client_type, ticker, alias, "closed")
        # two clients whose codes differ by two swapped digits: the classic mistyped code
        self.by_name["Pfizer Inc."]["client_code"] = "482931"
        self.by_name["Tesla, Inc."]["client_code"] = "482913"
        codes = [c["client_code"] for c in self.clients]
        assert len(set(codes)) == len(codes), "two clients were given the same code"
        self.documents = self._documents()

    # ------------------------------------------------------------------ #
    def registry_records(self) -> list:
        records = []

        def add(name, listing, ticker="", status="active", former=(), note="", tax_id=None, lei=None):
            records.append({"registry_id": "REG-%05d" % (len(records) + 1), "registered_name": name,
                            "tax_id": tax_id or tax_id_of(name), "lei": lei if lei is not None else (lei_of(name) if ticker else ""),
                            "ticker": ticker if listing == "listed" else "", "listing": listing, "status": status,
                            "former_names": list(former), "note": note})

        former = {}
        for old, new, when in RENAMED:
            former.setdefault(new, []).append((old, when))
        for c in self.clients:
            if c["client_type"] == "individual":
                continue                                            # no public registry lists a person
            name, listed = c["client_name"], c["client_type"] == "listed"
            if c["status"] == "active":
                was = former.get(name, [])
                add(name, c["client_type"], c["ticker"], former=[o for o, _w in was],
                    note="; ".join("Renamed from %s in %s" % ow for ow in was), tax_id=c["tax_id"], lei=c["lei"])
            elif c["status"] == "merged":
                what = next(m[4] for m in MERGED if m[0] == name)
                add(name, "delisted", c["ticker"], "merged", note=what, tax_id=c["tax_id"], lei=c["lei"])
            else:
                what = next(m[4] for m in CLOSED if m[0] == name)
                add(name, "delisted" if listed else "unlisted", c["ticker"], "struck_off", note=what, tax_id=c["tax_id"], lei=c["lei"])
        for name, ticker, parent, when in SPUN_OFF:
            add(name, "listed", ticker, note="Spun off from %s in %s" % (parent, when))
        for name, ticker, what in NEWLY_LISTED:
            add(name, "listed", ticker, note=what)
        for name, ticker in OTHER_LISTED:
            add(name, "listed", ticker)
        for name, _ticker in OTHER_UNLISTED:
            add(name, "unlisted")
        add(X_CORP[0], "unlisted", former=[X_CORP[1]], note=X_CORP[2])
        random.Random(SEED).shuffle(records)  # noqa: S311 - sample data, seeded so the order is the same every time
        return records

    # ------------------------------------------------------------------ #
    def _documents(self) -> list:
        """Every quarantined document: what it says, which case it is, and whether
        the direct lookup is expected to settle it."""
        c = self.by_name
        docs = []

        def invoice(case, expect, name, body_code, file_code, copies=1):
            for _ in range(copies):
                docs.append({"source": "invoices", "case": case, "expect": expect, "name": name, "code": body_code,
                             "file_code": file_code, "alias": "", "tax_id": "", "lei": "", "ticker": ""})

        def form(case, expect, name, copies=1, **ids):
            for _ in range(copies):
                docs.append(dict({"source": "onboarding", "case": case, "expect": expect, "name": name, "code": "",
                                  "file_code": "", "alias": "", "tax_id": "", "lei": "", "ticker": ""}, **ids))

        def swap(text, i):                       # two neighbouring characters the wrong way round
            return text[:i] + text[i + 1] + text[i] + text[i + 2:]

        def not_a_code(code):                    # a mistyped code that is nobody's
            taken = {row["client_code"] for row in self.clients}
            for i in range(len(code) - 1):
                wrong = swap(code, i)
                if wrong != code and wrong not in taken:
                    return wrong
            raise AssertionError(code)

        # ---- settled by the direct lookup: one identifier, one active client, the same name ----
        for name in ("Apple Inc.", "Walmart Inc.", "The Coca-Cola Company", "Oracle Corporation", "Adobe Inc.", "Caterpillar Inc."):
            invoice("code_placeholder_in_body", "auto", name, "000000" if len(name) % 2 else "NA", c[name]["client_code"])
        for name in ("Microsoft Corporation", "Chevron Corporation", "The Boeing Company", "Visa Inc.", "Cargill, Incorporated"):
            invoice("typo_code_in_body_file_name_right", "auto", name, not_a_code(c[name]["client_code"]), c[name]["client_code"])
        for name in ("Amazon.com, Inc.", "PepsiCo, Inc.", "Stripe, Inc.", "Netflix, Inc."):
            invoice("code_missing_from_file_name", "auto", name, c[name]["client_code"], "NA")
        invoice("same_client_several_invoices", "auto", "Intel Corporation", "TBD", c["Intel Corporation"]["client_code"], copies=3)
        invoice("same_client_several_invoices", "auto", "Walmart Inc.", "NA", c["Walmart Inc."]["client_code"], copies=3)
        for name in ("NVIDIA Corporation", "JPMorgan Chase & Co.", "Exxon Mobil Corporation", "Publix Super Markets, Inc.",
                     "Space Exploration Technologies Corp.", "The Procter & Gamble Company", "Bristol-Myers Squibb Company",
                     "Adobe Inc.", "Caterpillar Inc.", "Visa Inc."):
            form("tax_id_only", "auto", name, tax_id=c[name]["tax_id"])
        for name in ("Tesla, Inc.", "Cisco Systems, Inc.", "The Walt Disney Company", "Salesforce, Inc.", "Broadcom Inc.", "3M Company",
                     "Intel Corporation", "Netflix, Inc."):
            form("ticker_only", "auto", name, ticker=c[name]["ticker"])
        for name in ("Alphabet Inc.", "Pfizer Inc.", "International Business Machines Corporation", "General Electric Company",
                     "Johnson & Johnson", "Exxon Mobil Corporation", "Chevron Corporation"):
            form("lei_only", "auto", name, lei=c[name]["lei"])
        for name in ("Meta Platforms, Inc.", "Elevance Health, Inc.", "Booking Holdings Inc.", "RTX Corporation", "Block, Inc."):
            form("alias_placeholder_code_right", "auto", name, alias="TBD", code=c[name]["client_code"])
        form("individual_with_tax_id", "auto", "Meera Kulkarni", tax_id=c["Meera Kulkarni"]["tax_id"])

        # ---- a renamed company: the document still carries the old name ----
        invoice("renamed_old_name", "review", "Facebook, Inc.", c["Meta Platforms, Inc."]["client_code"],
                c["Meta Platforms, Inc."]["client_code"], copies=2)
        form("renamed_old_name_old_ticker", "review", "Square, Inc.", tax_id=c["Block, Inc."]["tax_id"], ticker=OLD_TICKER["Block, Inc."])
        form("renamed_old_name", "review", "Anthem, Inc.", tax_id=c["Elevance Health, Inc."]["tax_id"])
        invoice("renamed_old_name", "review", "The Priceline Group Inc.", c["Booking Holdings Inc."]["client_code"],
                c["Booking Holdings Inc."]["client_code"])
        form("renamed_old_name", "review", "Raytheon Technologies Corporation", lei=c["RTX Corporation"]["lei"])
        form("renamed_old_name", "review", "Google Inc.", alias=c["Alphabet Inc."]["alias"])
        form("renamed_old_name_only", "review", "Twitter, Inc.")

        # ---- an acquired company: the master row is 'merged' and names the acquirer ----
        a = c["Activision Blizzard, Inc."]
        invoice("merged_into_client", "review", a["client_name"], a["client_code"], a["client_code"], copies=3)
        form("merged_into_client", "review", "VMware, Inc.", tax_id=c["VMware, Inc."]["tax_id"])
        form("merged_into_client", "review", "Splunk Inc.", ticker="SPLK")
        invoice("merged_into_client", "review", "Pioneer Natural Resources Company", c["Pioneer Natural Resources Company"]["client_code"],
                c["Pioneer Natural Resources Company"]["client_code"])
        form("merged_into_client", "review", "Hess Corporation", lei=c["Hess Corporation"]["lei"])
        form("merged_into_client", "review", "Slack Technologies, Inc.", alias="SLACKT")
        form("failed_and_sold_to_client", "review", "First Republic Bank", tax_id=c["First Republic Bank"]["tax_id"])

        # ---- a company split off from a client ----
        form("spun_off_new_listed", "review", "GE Vernova Inc.", ticker="GEV", tax_id=tax_id_of("GE Vernova Inc."))
        invoice("spun_off_using_parent_code", "review", "GE HealthCare Technologies Inc.", c["General Electric Company"]["client_code"],
                c["General Electric Company"]["client_code"])
        form("spun_off_new_listed", "review", "Kenvue Inc.", ticker="KVUE")
        invoice("spun_off_using_parent_code", "review", "Kenvue Inc.", c["Johnson & Johnson"]["client_code"],
                c["Johnson & Johnson"]["client_code"])
        form("spun_off_name_only", "review", "Solventum Corporation")
        form("spun_off_new_listed", "review", "Solventum Corporation", lei=lei_of("Solventum Corporation"))

        # ---- a newly listed company the master does not have ----
        form("newly_listed", "review", "Arm Holdings plc", ticker="ARM")
        form("newly_listed", "review", "Reddit, Inc.", ticker="RDDT", tax_id=tax_id_of("Reddit, Inc."), copies=2)

        # ---- a company that closed ----
        b = c["Bed Bath & Beyond Inc."]
        invoice("closed_client", "review", b["client_name"], b["client_code"], b["client_code"], copies=3)
        form("closed_client", "review", "SVB Financial Group", tax_id=c["SVB Financial Group"]["tax_id"])
        form("closed_client", "review", "Sears Holdings Corporation", alias="SEARSH")
        invoice("closed_client", "review", "Signature Bank", c["Signature Bank"]["client_code"], c["Signature Bank"]["client_code"])
        form("closed_client", "review", "Lehman Brothers Holdings Inc.", ticker="LEH")
        form("closed_client", "review", 'Toys "R" Us, Inc.', tax_id=c['Toys "R" Us, Inc.']["tax_id"])

        # ---- fat fingers ----
        apple, nvidia = c["Apple Inc."], c["NVIDIA Corporation"]
        form("typo_tax_id_digits_swapped", "review", "Apple Inc.", tax_id=swap(apple["tax_id"], 6))
        form("typo_ticker_letters_swapped", "review", "Microsoft Corporation", ticker="MSTF")
        lei = nvidia["lei"]
        wrong_lei = lei.replace("0", "O", 1) if "0" in lei[4:] else lei.replace("O", "0", 1) if "O" in lei else swap(lei, 10)
        form("typo_lei_zero_for_letter_o", "review", "NVIDIA Corporation", lei=wrong_lei)
        invoice("typo_in_name", "review", "Microsft Corporation", c["Microsoft Corporation"]["client_code"],
                c["Microsoft Corporation"]["client_code"])
        form("typo_in_name", "review", "Appple Inc.", tax_id=apple["tax_id"])
        invoice("typo_code_is_another_clients", "review", "Tesla, Inc.", c["Pfizer Inc."]["client_code"], c["Pfizer Inc."]["client_code"])
        form("typo_alias_one_letter", "review", "Netflix, Inc.", alias="NETFLZ")
        form("code_and_tax_id_of_two_clients", "review", "The Coca-Cola Company", code=c["The Coca-Cola Company"]["client_code"],
             tax_id=c["PepsiCo, Inc."]["tax_id"])
        walmart = c["Walmart Inc."]["client_code"]
        invoice("typo_code_in_body_and_file_name", "review", "Walmart Inc.", not_a_code(walmart), swap(walmart, 4))
        invoice("name_written_differently", "review", "Tesla Incorporated", c["Tesla, Inc."]["client_code"], c["Tesla, Inc."]["client_code"])
        form("ticker_of_another_company", "review", "Intel Corporation", ticker="INTU")
        form("old_ticker", "review", "Meta Platforms, Inc.", ticker=OLD_TICKER["Meta Platforms, Inc."])

        # ---- only a name, or nobody the registry knows ----
        form("name_only", "review", "Cargill, Incorporated", copies=2)
        form("name_only", "review", "Oracle Corporation")
        form("individual_name_only", "review", "Daniel Okafor")
        form("new_unlisted_company", "review", "Mars, Incorporated", tax_id=tax_id_of("Mars, Incorporated"))
        form("new_unlisted_company_name_only", "review", "Bechtel Corporation")
        form("new_individual", "review", NEW_INDIVIDUAL, tax_id=tax_id_of(NEW_INDIVIDUAL))
        invoice("no_client_named", "review", "Walk-in customer", "000000", "000000")

        rng = random.Random(SEED)  # noqa: S311 - sample data, seeded so the order is the same every time
        rng.shuffle(docs)
        seq = {"invoices": 0, "onboarding": 0}
        for d in docs:
            seq[d["source"]] += 1
            n = seq[d["source"]]
            d["doc_ref"] = ("INV-%04d" if d["source"] == "invoices" else "ONB-%04d") % n
            d["file_name"] = "INV-%s-%04d.pdf" % (d["file_code"], n) if d["source"] == "invoices" else "ONB-%04d.pdf" % n
            d["doc_date"] = "2026-11-%02d" % rng.randint(3, 28)
            d["amount"] = round(rng.uniform(450, 98000), 2) if d["source"] == "invoices" else None
        return docs


_WORLD = None


def world() -> World:
    global _WORLD
    if _WORLD is None:
        _WORLD = World()
    return _WORLD


def registry_records() -> list:
    return world().registry_records()


# --------------------------------------------------------------------------- #
# the database
# --------------------------------------------------------------------------- #
# The tables the agent works on. They are what an upstream document loader would
# leave behind: its client master, its documents, and its own bookkeeping.
BASE_SCHEMA = """
CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE client_master (
    row_id      INTEGER PRIMARY KEY,
    client_id   TEXT NOT NULL,
    client_code TEXT NOT NULL,
    alias       TEXT NOT NULL,
    tax_id      TEXT,
    client_name TEXT NOT NULL,
    status      TEXT NOT NULL CHECK (status IN ('active', 'closed', 'merged')),
    updated_at  TEXT NOT NULL,
    client_type TEXT NOT NULL DEFAULT 'unlisted' CHECK (client_type IN ('listed', 'unlisted', 'individual')),
    ticker      TEXT NOT NULL DEFAULT '',   -- listed companies only
    lei         TEXT NOT NULL DEFAULT '',   -- listed companies only
    successor_client_id TEXT                -- on a 'merged' row: the client it became part of
);
CREATE INDEX client_master_code  ON client_master (client_code);
CREATE INDEX client_master_alias ON client_master (alias);
CREATE INDEX client_master_tax   ON client_master (tax_id);
CREATE TABLE master_change_log (
    change_id  INTEGER PRIMARY KEY,
    batch      TEXT NOT NULL,
    action     TEXT NOT NULL,
    client_id  TEXT NOT NULL,
    applied_at TEXT NOT NULL
);
CREATE TABLE load_run (
    run_id          INTEGER PRIMARY KEY AUTOINCREMENT,
    kind            TEXT NOT NULL CHECK (kind IN ('full', 'reload')),
    started_at      TEXT NOT NULL,
    finished_at     TEXT,
    files_attempted INTEGER,
    note            TEXT
);
CREATE TABLE document (
    doc_id          INTEGER PRIMARY KEY,
    source          TEXT NOT NULL,
    file_name       TEXT NOT NULL,
    doc_ref         TEXT,
    client_code_raw TEXT,
    alias_raw       TEXT,
    tax_id_raw      TEXT,
    doc_date        TEXT,
    amount          REAL,
    client_id       TEXT,
    client_name     TEXT,
    unresolved      INTEGER NOT NULL,
    loaded_run_id   INTEGER NOT NULL REFERENCES load_run (run_id),
    last_run_id     INTEGER NOT NULL REFERENCES load_run (run_id),
    ticker_raw      TEXT,
    lei_raw         TEXT,
    UNIQUE (source, file_name)
);
"""


def seed_into(con) -> None:
    """Fill an EMPTY database with the sample data, mark it as the agent's, add
    the agent's tables and record which documents are quarantined (the baseline
    for `make check`). Every document starts quarantined: this project begins
    where a loader gave up."""
    from agent.db import AGENT_SCHEMA, now

    w = world()
    con.executescript(BASE_SCHEMA)
    con.executemany("INSERT INTO meta VALUES (?, ?)", [("dataset", SAMPLE_MARKER), ("created_at", CREATED)])
    for c in w.clients:
        con.execute(
            "INSERT INTO client_master (client_id, client_code, alias, tax_id, client_name, status, updated_at, client_type, "
            "ticker, lei, successor_client_id) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (c["client_id"], c["client_code"], c["alias"], c["tax_id"], c["client_name"], c["status"], CREATED,
             c["client_type"], c["ticker"], c["lei"], c["successor_client_id"]))
    con.execute("INSERT INTO load_run (kind, started_at, finished_at, files_attempted, note) VALUES ('full', ?, ?, ?, ?)",
                (CREATED, CREATED, len(w.documents), "sample data: every document here is one the loader could not resolve"))
    for d in w.documents:
        con.execute(
            "INSERT INTO document (source, file_name, doc_ref, client_code_raw, alias_raw, tax_id_raw, doc_date, amount, "
            "unresolved, loaded_run_id, last_run_id, ticker_raw, lei_raw) VALUES (?, ?, ?, ?, ?, ?, ?, ?, 1, 1, 1, ?, ?)",
            (d["source"], d["file_name"], d["doc_ref"], d["code"] or None, d["alias"] or None, d["tax_id"] or None,
             d["doc_date"], d["amount"], d["ticker"] or None, d["lei"] or None))
    con.executescript(AGENT_SCHEMA)
    con.execute("INSERT INTO meta VALUES ('workcopy', ?)", (WORK_MARKER,))
    con.execute("INSERT INTO meta VALUES ('workcopy_seeded_at', ?)", (now(),))
    con.execute("INSERT INTO aa_baseline SELECT doc_id FROM document WHERE unresolved = 1")
    con.commit()


# --------------------------------------------------------------------------- #
# the PDFs
# --------------------------------------------------------------------------- #
def _pdf_bytes(title: str, lines: list) -> bytes:
    """A one-page PDF with a title and plain lines of text, written by hand so
    that the project needs no PDF-writing library."""
    def text(s):
        return s.encode("latin-1", "replace").decode("latin-1").replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")

    body = ["BT /F2 16 Tf 56 780 Td (%s) Tj ET" % text(title)]
    y = 748
    for line in lines:
        body.append("BT /F1 11 Tf 56 %d Td (%s) Tj ET" % (y, text(line)))
        y -= 20
    stream = "\n".join(body).encode("latin-1")
    objects = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 595 842] /Contents 4 0 R "
        b"/Resources << /Font << /F1 5 0 R /F2 6 0 R >> >> >>",
        b"<< /Length %d >>\nstream\n" % len(stream) + stream + b"\nendstream",
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica /Encoding /WinAnsiEncoding >>",
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica-Bold /Encoding /WinAnsiEncoding >>",
    ]
    out, offsets = b"%PDF-1.4\n", []
    for n, obj in enumerate(objects, 1):
        offsets.append(len(out))
        out += b"%d 0 obj\n" % n + obj + b"\nendobj\n"
    xref = len(out)
    out += b"xref\n0 %d\n0000000000 65535 f \n" % (len(objects) + 1)
    out += b"".join(b"%010d 00000 n \n" % o for o in offsets)
    out += b"trailer\n<< /Size %d /Root 1 0 R >>\nstartxref\n%d\n%%%%EOF\n" % (len(objects) + 1, xref)
    return out


NOTICE = "Sample data: the identifiers, dates and amounts on this page are invented."


def write_pdfs(folder) -> int:
    """Write one PDF per document. Returns how many. Existing files are replaced."""
    folder = Path(folder)
    for source in ("invoices", "onboarding"):
        (folder / source).mkdir(parents=True, exist_ok=True)
        for old in (folder / source).glob("*.pdf"):
            old.unlink()
    for d in world().documents:
        if d["source"] == "invoices":
            title = "INVOICE"
            lines = ["Invoice No: %s" % d["doc_ref"], "Client Code: %s" % d["code"], "Client Name: %s" % d["name"],
                     "Invoice Date: %s" % d["doc_date"], "Amount: %.2f" % d["amount"]]
        else:
            title = "CLIENT ONBOARDING FORM"
            lines = ["Form No: %s" % d["doc_ref"], "Client Name: %s" % d["name"], "Client Alias: %s" % d["alias"],
                     "Client Code: %s" % d["code"], "Tax ID: %s" % d["tax_id"], "Ticker: %s" % d["ticker"], "LEI: %s" % d["lei"],
                     "Form Date: %s" % d["doc_date"]]
        (folder / d["source"] / d["file_name"]).write_bytes(_pdf_bytes(title, lines + ["", NOTICE]))
    return len(world().documents)
