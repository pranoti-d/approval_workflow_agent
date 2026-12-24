"""Read settings from a `.env` file at the project root, if there is one.

    CLAUDE_API_KEY=sk-ant-...                      the reviewer's Anthropic API key
    CLAUDE_WORKSPACE_ID=wrkspc_...                 only for a key scoped to the organization, not to one workspace
    SEC_USER_AGENT=Your Name you@example.com       for --live

One NAME=value per line. Blank lines and lines starting with # are skipped, an
`export ` prefix and quotes around the value are removed. A variable already
set in the real environment wins over the file. `.env` is not committed.
"""
from __future__ import annotations

import os

from agent.config import ROOT

ENV_FILE = ROOT / ".env"


def load_env(path=ENV_FILE) -> list:
    """Copy the file's settings into os.environ. Returns the names it set."""
    if not path.is_file():
        return []
    names = []
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        name, value = line.split("=", 1)
        name, value = name.strip().removeprefix("export ").strip(), value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "'\"":
            value = value[1:-1]
        if name and name not in os.environ:
            os.environ[name] = value
            names.append(name)
    return names


def claude_api_key() -> str | None:
    """The reviewer's key: CLAUDE_API_KEY, from the environment or `.env`."""
    load_env()
    return os.environ.get("CLAUDE_API_KEY", "").strip() or None


def claude_workspace_id() -> str | None:
    """The workspace the requests run in: CLAUDE_WORKSPACE_ID, from the environment or `.env`.

    Needed only when the API key is scoped to the organization: such a key works
    in several workspaces, so every request has to name one."""
    load_env()
    return os.environ.get("CLAUDE_WORKSPACE_ID", "").strip() or None
