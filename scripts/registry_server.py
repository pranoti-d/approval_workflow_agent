"""A stand-in for the public registry website, on localhost only.

    python scripts/registry_server.py          # serves http://127.0.0.1:8765
    curl 'http://127.0.0.1:8765/search?name=Ember+Vale+Trading'
    curl 'http://127.0.0.1:8765/lookup?kind=ticker&value=ABCD'      # kind: tax_id, lei or ticker

SIMULATED: it serves the invented records in data/registry.json. It
exists so the agent can be run against something that behaves like a web
service (`make run-http`). Stop it with Ctrl-C.
"""
from __future__ import annotations

import json
import sys
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from agent.config import REGISTRY_FILE  # noqa: E402
from agent.registry import lookup_records, search_records  # noqa: E402

PORT = 8765


class Handler(BaseHTTPRequestHandler):
    records: list = []

    def do_GET(self):
        url = urlparse(self.path)
        query = {k: v[0] for k, v in parse_qs(url.query).items()}
        if url.path == "/search":
            results = search_records(self.records, query.get("name", ""))
        elif url.path == "/lookup":
            results = lookup_records(self.records, query.get("kind", ""), query.get("value", ""))
        else:
            self.send_error(404, "only /search?name=... and /lookup?kind=...&value=... exist")
            return
        body = json.dumps(results).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, fmt, *args):   # one short line per request
        sys.stderr.write("registry: %s\n" % (fmt % args))


def main():
    if not REGISTRY_FILE.exists():
        raise SystemExit("no registry at %s - run `make seed` first" % REGISTRY_FILE)
    Handler.records = json.loads(REGISTRY_FILE.read_text())
    print("simulated registry: %d records on http://127.0.0.1:%d/search?name=..." % (len(Handler.records), PORT))
    HTTPServer(("127.0.0.1", PORT), Handler).serve_forever()


if __name__ == "__main__":
    main()
