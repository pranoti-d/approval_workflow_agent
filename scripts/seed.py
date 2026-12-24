"""Build the agent's working data from scratch. Writes ONLY inside this project's data/.

1. data/work.db: the client master and the quarantined documents, from
   agent/sample.py, plus the agent's own tables and the quarantine baseline.
2. data/pdfs/: one PDF per document.
3. data/registry.json: the simulated public registry.

The companies, their names, tickers and corporate events are real. Every client
code, alias, tax id, LEI, document, date and amount is invented (see
agent/sample.py). The review screen's users are in users.db, which this never touches.

Run from the project root:  python scripts/seed.py [--force]
"""
from __future__ import annotations

import argparse
import json
import sqlite3
import sys
from collections import Counter
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from agent import config, sample  # noqa: E402


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--force", action="store_true", help="replace an existing data/work.db")
    args = ap.parse_args()
    if config.WORK_DB.exists() and not args.force:
        raise SystemExit("%s already exists - `make reset` replaces it (the review decisions in it are lost)" % config.WORK_DB)
    config.DATA.mkdir(exist_ok=True)
    for stale in (config.WORK_DB, Path(str(config.WORK_DB) + "-wal"), Path(str(config.WORK_DB) + "-shm")):
        if stale.exists():
            stale.unlink()
    con = sqlite3.connect(config.WORK_DB)
    sample.seed_into(con)
    con.close()
    w = sample.world()
    statuses = Counter(c["status"] for c in w.clients)
    print("client master: %d rows (%s) -> %s" % (len(w.clients), ", ".join("%d %s" % (n, s) for s, n in sorted(statuses.items())), config.WORK_DB))
    print("quarantined documents: %d (%s)" % (len(w.documents), ", ".join(
        "%s %d" % kv for kv in sorted(Counter(d["source"] for d in w.documents).items()))))
    print("PDFs: %d -> %s" % (sample.write_pdfs(config.PDFS), config.PDFS))
    records = sample.registry_records()
    config.REGISTRY_FILE.write_text(json.dumps(records, indent=1) + "\n")
    print("simulated registry: %d records (%d listed) -> %s" % (
        len(records), sum(r["listing"] == "listed" for r in records), config.REGISTRY_FILE))


if __name__ == "__main__":
    main()
