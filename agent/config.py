"""Paths and constants. Nothing here opens a file."""
from __future__ import annotations

import os
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DATA = ROOT / "data"

# The agent's own database. Every write the agent makes goes here and nowhere
# else. Its client_master table stands in for the internal client portal: the
# one place a client id comes from. `make seed` builds it from agent/sample.py.
WORK_DB = DATA / "work.db"
# The simulated PUBLIC registry of companies (the stand-in for EDGAR and GLEIF).
REGISTRY_FILE = DATA / "registry.json"
# The documents themselves, one PDF each, under invoices/ and onboarding/.
PDFS = DATA / "pdfs"
# The review screen's users (agent/auth.py). Kept OUT of data/, which `make reset` and `make clean` rebuild.
USERS_DB = Path(os.environ.get("REVIEW_USERS_DB", ROOT / "users.db")).resolve()

SAMPLE_MARKER = "quarantine-agent-sample"         # meta.dataset: the data came from agent/sample.py
WORK_MARKER = "quarantine-auto-approval-agent"    # meta.workcopy: this is the agent's database

# Values people type when they do not know the identifier.
PLACEHOLDERS = ("000000", "NA", "N/A", "TBD", "UNKNOWN")
CLIENT_TYPES = ("listed", "unlisted", "individual")

# How the agent signs its changes.
AGENT_BATCH = "auto_approval"     # master_change_log.batch for the agent's own changes
HUMAN_BATCH = "human_review"      # ... and for changes a reviewer approved
MAX_PASSES = 5
