"""The client master, read into memory once and re-read after every change.

In this project the master table plays the internal client portal: it is the
only authority on which clients exist and what their client ids are.
"""
from __future__ import annotations

import sqlite3

from agent.facts import normalize_name

COLUMNS = ("client_code", "alias", "tax_id", "lei", "ticker")
STATUSES = ("active", "closed", "merged")


class MasterIndex:
    """Look up client ids by any identifier, one index per row status.

    A client that left and came back has a closed row and an active row with
    the same code. `active` then answers, and `closed` / `merged` are only
    consulted when no active row matched.

    A merged row names the client it became part of in `successor_client_id`.
    """

    def __init__(self, con: sqlite3.Connection):
        self.active, self.closed, self.merged = ({c: {} for c in COLUMNS} for _ in STATUSES)
        self.active_rows, self.closed_rows, self.merged_rows = {}, {}, {}
        self.active_names = {}                    # normalized name -> active client ids
        for row in con.execute("SELECT * FROM client_master ORDER BY row_id"):
            row = dict(row)
            status = row["status"]
            getattr(self, status + "_rows")[row["client_id"]] = row
            index = getattr(self, status)
            for col in COLUMNS:
                if row[col]:                      # '' means "not assigned yet"
                    index[col].setdefault(row[col], set()).add(row["client_id"])
            if status == "active":
                self.active_names.setdefault(normalize_name(row["client_name"]), set()).add(row["client_id"])
