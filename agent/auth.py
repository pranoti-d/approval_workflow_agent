"""Who is deciding: the review screen's users and their passwords.

The second-person rule ("an escalated item is decided by someone else") is only
as good as the name on a decision. On the review screen that name is the
signed-in user, taken from here. It is never typed into a form.

    python -m agent.cli user add asha       # asks for the password twice, without echo
    python -m agent.cli user list
    python -m agent.cli user remove asha

Users live in their own small database (USERS_DB, `users.db` beside the
project, or REVIEW_USERS_DB), not in data/work.db: `make reset` throws the
working copy away and must not throw the accounts away with it.

Passwords are stored as scrypt hashes with a per-user salt, never as text.
Five wrong passwords in a row lock the account for five minutes.

The `review` commands in the terminal still take `--by NAME`. Anyone who can
run them can also edit the database file, so the login protects the screen, not
the machine.
"""
from __future__ import annotations

import hashlib
import hmac
import secrets
import sqlite3
from datetime import datetime, timedelta, timezone

from agent.config import USERS_DB

MIN_PASSWORD = 10
MAX_FAILURES = 5
LOCK_MINUTES = 5
SCRYPT = {"n": 2 ** 14, "r": 8, "p": 1, "dklen": 32}

SCHEMA = """
CREATE TABLE IF NOT EXISTS review_user (
    username      TEXT PRIMARY KEY,      -- lower case; how the user signs in
    display_name  TEXT NOT NULL,         -- as recorded on decisions
    salt          BLOB NOT NULL,
    password_hash BLOB NOT NULL,
    created_at    TEXT NOT NULL,
    failures      INTEGER NOT NULL DEFAULT 0,
    locked_until  TEXT
)"""


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _key(name: str) -> str:
    return " ".join(str(name or "").split()).casefold()


def same_user(a: str, b: str) -> bool:
    return _key(a) == _key(b)


def _hash(password: str, salt: bytes) -> bytes:
    return hashlib.scrypt(password.encode("utf-8"), salt=salt, **SCRYPT)


def connect(path=None) -> sqlite3.Connection:
    con = sqlite3.connect(path or USERS_DB, timeout=30)
    con.row_factory = sqlite3.Row
    con.execute(SCHEMA)
    return con


def add_user(con, name: str, password: str) -> str:
    """Create a user, or replace the password of an existing one. Returns the display name."""
    display = " ".join(str(name or "").split())
    if not display:
        raise ValueError("a user needs a name")
    if len(password) < MIN_PASSWORD:
        raise ValueError("the password needs at least %d characters" % MIN_PASSWORD)
    salt = secrets.token_bytes(16)
    con.execute(
        "INSERT INTO review_user (username, display_name, salt, password_hash, created_at) VALUES (?, ?, ?, ?, ?) "
        "ON CONFLICT (username) DO UPDATE SET display_name = excluded.display_name, salt = excluded.salt, "
        "password_hash = excluded.password_hash, failures = 0, locked_until = NULL",
        (_key(display), display, salt, _hash(password, salt), _now().isoformat(timespec="seconds")))
    con.commit()
    return display


def remove_user(con, name: str) -> bool:
    removed = con.execute("DELETE FROM review_user WHERE username = ?", (_key(name),)).rowcount
    con.commit()
    return bool(removed)


def list_users(con) -> list:
    return con.execute("SELECT username, display_name, created_at, locked_until FROM review_user ORDER BY username").fetchall()


def has_users(con) -> bool:
    return con.execute("SELECT 1 FROM review_user LIMIT 1").fetchone() is not None


def verify(con, name: str, password: str):
    """The display name when the password is right, else None.

    An unknown user costs the same time as a wrong password, so the answer
    does not reveal which names exist."""
    row = con.execute("SELECT * FROM review_user WHERE username = ?", (_key(name),)).fetchone()
    if row is None:
        _hash(password, b"\0" * 16)
        return None
    if row["locked_until"] and datetime.fromisoformat(row["locked_until"]) > _now():
        return None
    if hmac.compare_digest(_hash(password, row["salt"]), row["password_hash"]):
        con.execute("UPDATE review_user SET failures = 0, locked_until = NULL WHERE username = ?", (row["username"],))
        con.commit()
        return row["display_name"]
    failures = row["failures"] + 1
    locked = (_now() + timedelta(minutes=LOCK_MINUTES)).isoformat(timespec="seconds") if failures >= MAX_FAILURES else None
    con.execute("UPDATE review_user SET failures = ?, locked_until = ? WHERE username = ?",
                (0 if locked else failures, locked, row["username"]))
    con.commit()
    return None
