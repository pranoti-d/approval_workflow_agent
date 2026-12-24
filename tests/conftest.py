"""Shared setup: every test runs against scratch files, never data/work.db or users.db."""
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
for path in (ROOT, ROOT / "scripts"):
    if str(path) not in sys.path:
        sys.path.insert(0, str(path))


@pytest.fixture()
def users(tmp_path, monkeypatch):
    """An empty users database, and agent.auth pointed at it."""
    from agent import auth

    monkeypatch.setattr(auth, "USERS_DB", tmp_path / "users.db")
    con = auth.connect()
    yield con
    con.close()
