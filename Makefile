# Every target runs from this folder. All writes go to data/ in THIS project:
# the demo project next door is only ever read.
PY ?= uv run --quiet python

.DEFAULT_GOAL := help
.PHONY: help install seed dry-run run run-http dry-run-live dry-run-models run-models registry report check review review-ui review-ui-models reset clean spike lint test

help:        ## list the targets
	@grep -E '^[a-z-]+: .*##' $(MAKEFILE_LIST) | awk -F':.*## ' '{printf "  make %-17s %s\n", $$1, $$2}'

install:     ## create .venv with the one pinned dependency (uv sync)
	uv sync

seed:        ## WRITES data/: build data/work.db, the document PDFs and the simulated registry from agent/sample.py
	$(PY) scripts/seed.py

dry-run:     ## read-only: decide every quarantined document, write nothing
	$(PY) -m agent.cli run --dry-run

run:         ## WRITES data/work.db: auto-approve what can be proven, queue the rest for a person
	$(PY) -m agent.cli run

registry:    ## serve the simulated registry on http://127.0.0.1:8765 (Ctrl-C to stop)
	$(PY) scripts/registry_server.py

run-http:    ## WRITES data/work.db: same as run, but through the HTTP registry (needs `make registry`)
	$(PY) -m agent.cli run --registry-url http://127.0.0.1:8765

dry-run-live: ## read-only for data/: decide everything against the REAL EDGAR and GLEIF (needs SEC_USER_AGENT; sends the names and identifiers on the documents to them)
	$(PY) -m agent.cli run --dry-run --live

dry-run-models: ## read-only for data/: the dry run with the maker and checker models on (calls the Anthropic API, costs tokens)
	uv run --quiet --group reviewer python -m agent.cli run --dry-run --models

run-models:  ## WRITES data/work.db: the run with the maker and checker models on (needs CLAUDE_API_KEY)
	uv run --quiet --group reviewer python -m agent.cli run --models

report:      ## read-only: queue status, rungs, reasons, master changes
	$(PY) -m agent.cli report

check:       ## read-only: the invariants a run must leave true
	$(PY) -m agent.cli check

review:      ## read-only: the open review queue
	$(PY) -m agent.cli review list

review-ui:   ## WRITES data/work.db when a button is pressed: the review queue on http://127.0.0.1:8766 (Ctrl-C to stop)
	$(PY) scripts/review_server.py

review-ui-models: ## as review-ui, with the models on: the maker model re-proposes on added information, and the checker model's answer is shown to the human checker (needs CLAUDE_API_KEY)
	uv run --quiet --group reviewer python scripts/review_server.py --models

reset:       ## WRITES data/: throw the database away and seed again (review decisions are lost; users.db is kept)
	$(PY) scripts/seed.py --force

clean:       ## delete data/ (the database, the PDFs and the registry). Leaves .venv and users.db alone
	rm -rf data

spike:       ## read-only: the LangGraph comparison (installs langgraph into .venv first)
	uv run --quiet --group spike python langgraph_spike/compare.py

lint:        ## read-only: ruff over the whole project (pyflakes, import order, likely bugs, security checks)
	uv run --quiet --group dev ruff check .

test:        ## the tests: sign-in, sessions and the second-person rule on the review screen (uses scratch files only)
	uv run --quiet --group dev pytest -q
