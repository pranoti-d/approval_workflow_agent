"""What one quarantined document says about its client.

The database row holds the identifiers the loader extracted. Two more facts
are not in the database and are read here:

- the client NAME, which is only in the PDF body (the loader stores the
  master's name, so it is empty for every quarantined document), and
- for invoices, the client code in the FILE NAME, which can differ from the
  code typed in the body.
"""
from __future__ import annotations

import logging
import re
from dataclasses import dataclass

from agent import config
from agent.config import PLACEHOLDERS

_FIELD = re.compile(r"^\s*([A-Za-z][A-Za-z ]{1,30}):[ \t]*(.*?)\s*$")
_INVOICE_FILE = re.compile(r"^INV-(.+)-\d+\.pdf$")


@dataclass
class DocFacts:
    doc_id: int
    source: str
    file_name: str
    code: str        # client code typed in the body
    file_code: str   # client code in the file name (invoices only)
    alias: str
    tax_id: str
    lei: str         # a listed company's LEI
    ticker: str      # a listed company's ticker
    name: str        # client name typed in the body


def usable(value) -> bool:
    """An identifier worth looking up: present, and not a placeholder."""
    return bool(value) and value.strip().upper() not in PLACEHOLDERS


def normalize_name(name) -> str:
    """Lower case, punctuation to spaces, single spaces. Nothing is dropped:
    'Acme Trading' and 'Acme Trading Co' stay different names on purpose."""
    return " ".join(re.sub(r"[^a-z0-9]+", " ", (name or "").lower()).split())


def within_one_edit(a: str, b: str) -> bool:
    """True when a and b differ by exactly one keystroke (swap, add or drop)."""
    if a == b or abs(len(a) - len(b)) > 1:
        return False
    if len(a) == len(b):
        return sum(1 for x, y in zip(a, b) if x != y) == 1
    short, long_ = (a, b) if len(a) < len(b) else (b, a)
    return any(long_[:i] + long_[i + 1:] == short for i in range(len(long_)))


def read_pdf_text(source: str, file_name: str) -> list:
    """Return every non-empty line of text in the PDF."""
    from pypdf import PdfReader

    logging.getLogger("pypdf").setLevel(logging.CRITICAL)
    return [line.strip() for page in PdfReader(str(config.PDFS / source / file_name)).pages
            for line in (page.extract_text() or "").splitlines() if line.strip()]


def read_pdf_fields(source: str, file_name: str) -> dict:
    """Return {'Label': 'value'} for every `Label: value` line in the PDF."""
    fields: dict = {}
    for line in read_pdf_text(source, file_name):
        m = _FIELD.match(line)
        if m:
            fields[m.group(1).strip()] = m.group(2).strip()
    return fields


def load_facts(row) -> DocFacts:
    """Build the facts for one `document` row."""
    try:
        name = read_pdf_fields(row["source"], row["file_name"]).get("Client Name", "")
    except Exception:  # noqa: BLE001 - a PDF we cannot read simply gives no name
        name = ""
    m = _INVOICE_FILE.match(row["file_name"]) if row["source"] == "invoices" else None
    return DocFacts(
        doc_id=row["doc_id"], source=row["source"], file_name=row["file_name"],
        code=(row["client_code_raw"] or "").strip(), file_code=m.group(1) if m else "",
        alias=(row["alias_raw"] or "").strip(), tax_id=(row["tax_id_raw"] or "").strip(),
        lei=(row["lei_raw"] or "").strip(), ticker=(row["ticker_raw"] or "").strip(),
        name=name.strip(),
    )
