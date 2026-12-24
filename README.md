# quarantine-auto-approval-agent

An agent that works through quarantined documents: the invoices and onboarding forms that loaded but could not be attached to a client. Code resolves a document when an identifier on it matches one client. Everything else goes to a maker model that proposes a client, then to two people: a maker who decides and a different person, the checker, who confirms the decision or sends it back. A checker model decides the same document without seeing the maker's choice, as advice for the human checker.

It runs on its own sample data, built by `make seed` from `agent/sample.py`. The companies, their names, tickers and corporate events (renames, acquisitions, spin-offs, failures) are real. Every client code, alias, tax id, LEI, document, date and amount is invented, and so is the idea that these companies are anyone's clients. See [The sample data](#the-sample-data).

## Who knows what

- **The client master is the authority.** It stands in for the internal client portal: the one place a client id comes from. A client is a listed company, an unlisted company or an individual, and its row is active, closed or merged into another client.
- **The public registry is only evidence.** It stands in for EDGAR (US listed companies: name, ticker, tax id) and GLEIF (LEIs). It knows companies, never people. **By default it is simulated:** a local file built from the sample data, optionally served on localhost, and no real service is contacted. `--live` switches to the real EDGAR and GLEIF.
- **A client is added without a person in one case only:** a newly listed company that code can prove from an identifier and its name in the registry, and only when the maker and the checker both reach it. Every other new client is added by a person.

## How a document is decided

One sentence: **code resolves exact identifier matches; everything else is a model's proposal that a person decides and a second model checks.**

```
quarantined document
        |
1. DIRECT LOOKUP (code, no model)
   look each identifier on the document up in the client master
        |
        |-- one active client, name agrees ------------------> auto-approved: applied
        |-- anything else
        |
2. MAKER (model with lookup tools)
   reads the document, looks up the master and the public registry, and
   proposes: link to a client, re-open a closed client, add a new client,
   or "cannot tell"
        |
        |-- code can prove the proposal from an identifier ---> 3a
        |-- anything else ------------------------------------> 3b

3a. PROVEN BY IDENTIFIER (no person)
   every tax id, LEI and ticker on the document is one registry record with
   the same name. The CHECKER decides the document without seeing the proposal.
        |
        |-- maker, code and checker name the same answer ----> auto-approved: applied
        |-- anything else -----------------------------------> 3b

3b. HUMAN GATE: MAKER (a person)
   sees the maker model's proposal first among the candidates
        |
        |-- adds information ("acquired by Y") --------------> back to 2: the maker model verifies
        |                                                      it and proposes again
        |-- picks a client, or proposes to reject -----------> pending checker review:
        |                                                      NOTHING is applied
4. CHECKER MODEL (advice only, when the models are on)
   decides the same document, with the same information, never shown the
   maker's choice. Its answer is shown to the checker; it applies and blocks nothing.
        |
5. HUMAN GATE: CHECKER (a different person)
        |
        |-- confirms ----------------------------------------> approved: applied (or rejected),
        |                                                      with the other documents it settles
        |-- sends back, with a note -------------------------> open again, for a maker to decide
```

- **Where automation ends:** at step 1. It is the rung ladder below, plain code, and the only step that needs no model and no person.
- **Where the models start:** at step 2. The maker and the checker are the same Claude model with the same three read-only tools and the same guide; they differ in what they are told about their role, and the checker is never shown an answer to agree with.
- **Where a person is skipped:** only on path 3a, and only when three things name the same answer: the maker, the code check on the identifiers, and the checker.
- **Two people on every human decision:** whoever decides an item is its maker, and a different person, the checker, confirms it or sends it back. Nothing a person decides is applied on one person's say, approvals and rejections alike.
- **Without the models** (the default, no `--models`): step 1 runs, everything else goes to a person with the candidates code found, and the checker sees no model answer. The two-person rule is the same.

A flow chart: https://claude.ai/artifact/NYmPivr8jVrNxmwb6P2Vhr (private to its owner). It shows the flow before the human checker was added: there, the checker model's agreement applied an approval.

### The rungs

R1 to R6 are exact lookups against active clients. All of them are climbed, so a disagreement between identifiers is noticed.

| Rung | Looks up | Notes |
|---|---|---|
| `R1_tax_id` | Tax id on the document | |
| `R2_lei` | LEI on the document | Listed companies |
| `R3_ticker` | Ticker on the document | Listed companies. Tickers get reused, so the name must agree |
| `R4_body_code` | Client code typed in the body | |
| `R5_file_name_code` | Client code in the invoice file name | Catches a code mistyped in the body |
| `R6_alias` | Client alias | |
| `R7_master_name` | Exact client name in the master | Only when R1 to R6 find no client. Companies only |
| `R8_registry` | Tax id, LEI, ticker and name in the public registry | Only when the master has no match at all |

### What is applied without a person

- **Direct lookup:** the rungs R1 to R6 point to exactly one active client, the name on the document equals that client's name, and no tax id, LEI or ticker on the document contradicts the client's own. Code alone, no model.
- **Proven by identifier, maker and checker agree:** every tax id, LEI and ticker on the document resolves to the same registry record and the name on the document equals the registered name (`identifier_proof` in `agent/pipeline.py`). Then either
  - the company is active, listed and not in the master: it is added with the registry's name, tax id, ticker and LEI, and the document is linked; or
  - one of the record's identifiers belongs to one active client with the same name: the document is linked and the identifier the master row lacked is filled in.

  The maker must propose exactly that and the checker must reach it blind. If either does not, the document goes to a person.

A match by name alone is never applied without a person, however clean it looks. R7 and the name search in R8 only produce candidates.

Names are compared after lower-casing and removing punctuation. Nothing else is dropped, so "Orchard Gate Holdings" and "Orchard Gate Holdings Co" are different names.

An LEI or tax id that matches two active clients is a conflict, not a match. That happens in real masters: a branch or division filed as its own client under the head office's LEI, a subsidiary recorded under its parent's, or a merged company's retired LEI.

### Why a document is with a person

The queue's `reason` is what code found. The maker model's proposal is shown beside it.

| Reason | Meaning |
|---|---|
| `id_conflict` | Identifiers point to different clients |
| `name_differs_from_master` | An identifier matched, but the name is another client's |
| `identifier_disagrees` | The client matches, but an identifier on the document is clearly another value |
| `client_closed_in_master` | Only a closed client matches. Re-opening a client is a person's call |
| `client_merged_in_master` | The client was merged into another one. The successor is offered as a candidate |
| `name_match_only` | One active company has this exact name and no identifier confirms it. A name is not proof |
| `registry_match_unconfirmed` | The identifiers match one registry record, but the maker and checker have not both confirmed it (or the models are off) |
| `individual_name_only` | The name is an individual client's. A name alone does not identify a person |
| `master_name_ambiguous` | Two active clients have this exact name |
| `name_shared_in_registry` | The name is a client's, but another business in the registry has the same name |
| `new_client_name_only` | A new client found in the registry by name only, with no identifier to prove it |
| `new_client_not_listed` | A new client the registry confirms, but it is unlisted or delisted |
| `no_registry_match` | Not a client, and the registry has nothing close. Every new individual ends here |
| `no_exact_registry_match` | Not a client, and the registry has close names but no exact one |
| `registry_name_ambiguous` | Two businesses share the exact name and the document has no identifier |
| `registry_identifier_differs` | The registry has the name, but not with the document's identifier |
| `registry_identifiers_disagree` | The document's identifiers point to different registry records |
| `registry_name_differs` | An identifier matches a registry record with another name, such as a reused ticker |
| `registry_entity_not_active` | The business is struck off in the registry |
| `registry_record_matches_several_clients` | The registry record's identifiers belong to more than one active client |
| `document_codes_disagree` | A new client would be added, but the body code and file-name code differ |
| `no_name_on_document` | No name on the document to confirm a match with |

## Setup

You need Python 3.11 or later and [`uv`](https://docs.astral.sh/uv/). Nothing else: the project builds its own data.

```bash
make install
make seed
```

`make seed` writes three things under `data/`: the database `data/work.db` (client master and quarantined documents), one PDF per document under `data/pdfs/`, and the simulated registry `data/registry.json`. `make reset` rebuilds them and discards the review decisions. Neither touches `users.db`, so the review screen's accounts survive a reset.

### The sample data

106 quarantined documents (39 invoices, 67 onboarding forms) against a master of 55 rows: 41 active clients, 8 merged and 6 closed.

| Kind of case | Documents | Examples |
|---|---|---|
| Settled by the direct lookup | 52 | A placeholder or mistyped client code in the invoice body with the right code in the file name; a form with only a tax id, a ticker or an LEI |
| Renamed company, old name on the document | 8 | Facebook, Inc. (now Meta Platforms, Inc.), Square, Inc. (Block, Inc.), Anthem, Inc. (Elevance Health, Inc.), Twitter, Inc. (X Corp.) |
| Acquired company | 9 | Activision Blizzard (Microsoft), VMware (Broadcom), Splunk (Cisco), Hess (Chevron), First Republic Bank (JPMorgan Chase) |
| Spun-off company | 6 | GE Vernova and GE HealthCare (General Electric), Kenvue (Johnson & Johnson), Solventum (3M) |
| Newly listed company | 3 | Arm Holdings plc, Reddit, Inc. |
| Closed company | 8 | Bed Bath & Beyond, SVB Financial Group, Sears Holdings, Signature Bank, Lehman Brothers |
| Fat fingers | 12 | Two digits of a tax id swapped, `MSTF` for `MSFT`, a letter O for a zero in an LEI, "Microsft Corporation", another client's code, a retired ticker |
| A name only, or nobody the registry knows | 8 | Cargill by name alone, an individual by name alone, a new unlisted company |

- **What is real:** the companies, their current and former names, their tickers, and the events.
- **What is invented:** every client code, alias, tax id and LEI, every document, date and amount, the three individuals, and the client relationships. Tax ids are written `TIN-########` and LEIs start with `9999`, so neither can be taken for a real one.
- **Several documents repeat** for one client (three Activision Blizzard invoices, three Bed Bath & Beyond invoices, two Cargill forms), to show one confirmed decision closing the rest.
- **The registry knows former names.** Searching "Facebook, Inc." finds Meta Platforms, Inc. as a lead. A former name is never an exact match.
- **To change the data,** edit `agent/sample.py` and run `make reset`.

### Settings in `.env`

The default run needs no settings. Two optional features do, and they read them from a file named `.env` in this folder, next to `Makefile`.

1. Create the file:

   ```bash
   touch .env && chmod 600 .env
   ```

2. Open it in an editor and add the lines you need:

   ```
   # The maker and checker models (--models): an Anthropic API key
   CLAUDE_API_KEY=sk-ant-...

   # Only if the key is scoped to the organization and not to one workspace
   CLAUDE_WORKSPACE_ID=wrkspc_...

   # The real EDGAR registry (--live): who you are, as the SEC asks of automated clients
   SEC_USER_AGENT=Your Name you@example.com
   ```

3. Run as usual. There is nothing to `source` or export: every `make` target and `agent.cli` command reads the file when it starts.

| Setting | Needed for | Where to get it |
|---|---|---|
| `CLAUDE_API_KEY` | `make dry-run-models`, `make run-models`, `make review-ui-models`, any command with `--models` | Create a key in the [Claude Console](https://platform.claude.com/) under API keys |
| `CLAUDE_WORKSPACE_ID` | The same commands, only when the key is scoped to the organization. Without it the API answers "This API key is not scoped to a workspace" | The **ID** column on the Workspaces page of the Claude Console |
| `SEC_USER_AGENT` | `make dry-run-live`, `lookup --live`, `run --live` | Your own name or organisation and a contact email |

The rules of the file:

- One `NAME=value` per line. Quotes around the value and an `export ` prefix are allowed. Lines starting with `#` are ignored.
- A variable already set in your shell wins over the file.
- `.env` is listed in `.gitignore`. Do not commit it or paste the key anywhere else.
- Without `CLAUDE_API_KEY`, the models fall back to `ANTHROPIC_API_KEY` or an `ant auth login` sign-in.

## Working in the browser

This is the way to use the agent day to day. The terminal is needed only to set it up and to start the screen.

**Once, in a terminal:**

```bash
make install          # the Python environment
make seed             # the sample data: data/work.db, data/pdfs/, data/registry.json
```

**Each time, in a terminal:**

```bash
make review-ui            # models off: you decide from the candidates the lookups found
make review-ui-models     # models on: the maker proposes and the checker confirms (needs CLAUDE_API_KEY in .env)
```

**Then everything else is at http://127.0.0.1:8766:**

| Step | Where | What you do |
|---|---|---|
| 1. Create your account | The first page, on first use only | Type a name and a password. Later reviewers are added on the Users page |
| 2. Run the agent | Queue, **Run the agent again** | It links every document whose identifier matches one client and leaves the rest in the queue |
| 3. Open an item | Queue, click an id | You see what the document says, the PDF, the evidence and the candidates. With the models on, the maker model's proposal is first |
| 4. Decide it, as the maker | The item page | Press the button on the right candidate, link to any client id, add a new client, or propose to reject with a note. Nothing is applied yet |
| 5. Or add what you know | The item page, **Something the records do not show** | For example an acquisition. With the models on, the maker model checks it and proposes again |
| 6. Check other people's decisions, as the checker | Queue, **For me to decide**, status **Pending checker review** | **Confirm**, which applies the decision, or **Send back** with a note, which re-opens the item |
| 7. Check the result | Status | The counts, and whether every check passes |

- **There are no fixed roles.** Whoever decides an item first is its maker. Any other signed-in user can be its checker. Nobody checks their own decision.
- **Nothing is applied until the checker confirms.** That holds for approvals and for rejections. The checker cannot change the decision; an item that is sent back is open again for anyone to decide.
- **The checker model only advises.** With the models on it decides each approved document without seeing the maker's choice, and its answer is shown to the checker. It applies and blocks nothing.
- **One decision per client, not per document.** A confirmed approval also closes the other open documents it settles, and the message after it lists them:
  - documents whose identifier now matches the client, because the approval added or re-opened it (`auto_approved`, by the agent);
  - documents that say exactly the same thing: the same name and the same tax id, LEI, ticker, client code and alias, including the same ones missing (`approved`, with a note naming the item they followed).

  Items waiting for their own checker, and rejections, are never carried over.
- **A new client is not added over an existing one.** If the document's client code or alias already belongs to an active client, adding a new client is refused: link to that client, or add what is wrong with the document as information.
- **Two reviewers are needed** for anything to be applied. Add the second on the Users page.
- **The same guide is in the screen,** under **How to work the queue**, and it says whether the models are on.

The queue has three tabs, and each reviewer sees their own split:

| Tab | What is in it |
|---|---|
| For me to decide | Open items to decide as the maker, and items someone else decided, to check. This is the default |
| Waiting for a checker | Items you decided. You can read them but not act on them |
| All | Every item, including the finished ones |

Each row shows **Decided by (maker)**, **For you?** and a **Review status**:

| Review status | Meaning |
|---|---|
| Pending maker review | Nobody has decided it yet |
| Pending checker review | A maker decided it; a different person has to confirm. With the models on, the checker model's answer follows in brackets |
| Pending checker review: maker proposes to reject | The same, for a proposed rejection |
| Rejected by checker: back with maker | The checker sent it back. It is open again, with the checker's reason on the item |
| Approved by checker | Decided by a maker, confirmed by a checker, and applied |
| Approved with an identical document | It says exactly the same as an item that was decided and confirmed, and was closed with it |
| Rejected, confirmed by checker | A maker proposed to reject it and a checker confirmed. It stays quarantined |
| Auto-approved by direct lookup, Auto-approved, proven by identifier | Applied without a person |
| Approved, before the checker queue | Approved under an earlier version, by one person |

In the database an item pending checker review has status `escalated`.

The pages:

| Page | What it is for |
|---|---|
| Queue | The items to decide and to check, and the button that runs the agent |
| Item | One document: evidence, candidates, the models' answers, and the decision buttons |
| Status | What `make report` and `make check` print |
| Users | The reviewers who can sign in; add or remove one |
| How to work the queue | The steps above |

## The same steps as commands

The rest of this README uses the command line, which does the same things and is useful for scripting.

```bash
make dry-run     # decide everything, write nothing
make run         # apply: link, add clients, fill the review queue
make check       # the invariants a run must leave true
make report      # counts by status, rung and reason
make review      # the open review queue
```

On the sample data, from a fresh `make reset`:

| Outcome | `make run` (models off) | `make run-models` (one real run, 2026-12-24) |
|---|---|---|
| Auto-approved by direct lookup (R1 to R6) | 52 | 53 |
| Auto-approved, proven by identifier, maker and checker models agree | 0 | 5 |
| Left open for people | 54 | 48 |
| **Quarantined in total** | **106** | **106** |

The five applied without a person are spun-off and newly listed companies with an identifier the registry confirms. The models-on run asked the maker model about 55 documents and the checker model about 5, and took 75 seconds; its cost was not measured, and another run may answer differently. [OVERVIEW.md](OVERVIEW.md) walks through one resolution with screenshots.

`make report` lists the open items by reason.

### Reviewing

```bash
uv run python -m agent.cli review show 42                                  # Hess Corporation, merged into Chevron
uv run python -m agent.cli review approve 42 --candidate 1 --by your-name --note "invoice belongs to the acquirer"
uv run python -m agent.cli review approve 66 --client-id C0020 --by your-name      # Netflix, alias mistyped
uv run python -m agent.cli review approve 47 --new-client individual --by your-name
uv run python -m agent.cli review reject 106 --note "walk-in, no client" --by your-name
uv run python -m agent.cli review info 99 --text "Twitter, Inc. was merged into X Corp. in 2023" --by your-name
uv run python -m agent.cli review confirm 42 --by another-name                     # the checker applies the decision
make run
```

- `--candidate N` takes the numbered candidate from `review show`. A closed client is re-onboarded as a new active row, a merged client's successor is linked, and a registry record is added as a new client.
- `--client-id` links to any active client.
- `--new-client TYPE` (`listed`, `unlisted` or `individual`) adds a client from what the document says, for an unlisted company or a person that no candidate covers.
- A client added by a person gets an id starting with `H`; one the agent added starts with `A`.
- `review info` keeps something the records do not show on the item. With `--models` the maker is asked again with it.
- `review approve` and `review reject` do not apply anything: the item becomes pending checker review. A different person runs `review confirm ID`, which applies the decision, or `review return ID --note TEXT`, which re-opens the item (see [The human gate](#the-human-gate)). Once rejected, an item stays quarantined and the agent does not look at it again.
- A confirmed approval also closes the other open documents it settles (see [Working in the browser](#working-in-the-browser)). Running the agent again is only needed after new documents arrive or the master changes some other way.

### Reviewing in the browser

```bash
make review-ui                                    # http://127.0.0.1:8766
```

The steps are in [Working in the browser](#working-in-the-browser). The details:

The same queue and the same decisions as the commands above, as a page: the items to decide and to check, one item with its evidence, candidates and PDF, a button per candidate, a box for any active client id, adding a new client of a chosen type, adding information, and reject. Once the models have run, the list shows what the maker model proposes for each document, and the item page shows the maker model's proposal and every answer of the checker with their reasons, doubts and lookups. The buttons call the `review` commands' own functions, so an approval is implemented once. **Run the agent again** is `make run`, or `make run-models` when the screen was started with the models on.

**Signing in.** Every page needs a sign-in, and the name on a decision is the signed-in user. It cannot be typed into a form, so the checker of an item is a different account from its maker.

- **Users:** the first account is created on the first page; after that, a signed-in reviewer adds and removes others on the Users page. Adding a name that exists replaces its password. The same is available as `user add NAME`, `user list` and `user remove NAME` in the terminal.
- **Where they are kept:** in `users.db` beside the project (or the file named by `REVIEW_USERS_DB`), not in `data/`, so `make reset` does not delete the accounts. The file is gitignored.
- **Passwords:** stored as scrypt hashes with a per-user salt. Five wrong passwords in a row lock the account for five minutes.
- **Sessions:** last eight hours and are held in memory, so restarting the screen signs everyone out.
- **Forms:** each carries a token tied to the session, and a form posted from another site or without the token is refused.
- **Network:** it listens on 127.0.0.1 over plain HTTP. To reach it from another machine, put it behind a reverse proxy that adds TLS; do not change the bind address.
- **The terminal is not covered.** `review approve --by NAME` still takes a typed name. Anyone who can run commands on this machine can also edit the database file, so the sign-in protects the screen, not the machine.

### The registry over HTTP

```bash
make registry    # terminal 1: http://127.0.0.1:8765/search?name=... and /lookup?kind=ticker&value=...
make run-http    # terminal 2
```

The decisions are the same as with the local file.

### The real registry: EDGAR and GLEIF

```bash
# needs SEC_USER_AGENT in .env (see Setup): the SEC asks every automated client to identify itself
uv run python -m agent.cli lookup --live --ticker AAPL --name "Apple Inc."
make dry-run-live
```

`agent/live_registry.py` answers the same two questions as the simulated registry, from the real services:

| Question | Answered by |
|---|---|
| Ticker | EDGAR's company list, then the company's record for its name, EIN and exchange |
| LEI | GLEIF. If exactly one EDGAR company has the same name, the two become one record |
| Tax id | EDGAR, as a check and not a search: the companies found for the document's name are fetched and their EIN compared. Without a name there is no answer |
| Name | Both, merged |

- **Parallel:** one document's lookups are sent together, and so are the requests inside each lookup, so a document waits for the slowest answer and not the sum. Each source has its own rate limit (8 a second for the SEC, 50 a minute for GLEIF) and failed requests are retried.
- **One business, one record:** an EDGAR company gets its LEI only when exactly one active GLEIF entity has the identical name. When the names differ, as with "MICROSOFT CORP" and "MICROSOFT CORPORATION", they stay two records and a document carrying both identifiers goes to a person.
- **Listed** means EDGAR shows a ticker on an exchange. EDGAR has no struck-off flag, so every EDGAR company counts as active; only GLEIF reports an inactive entity.
- **Tax ids** come back as `NN-NNNNNNN`. The master must store EINs in that form for an existing client to be recognised.
- **The sample identifiers are invented,** so a live run matches the tickers and the names but none of the tax ids or LEIs, and it sends the names and identifiers on the documents to the SEC and GLEIF.

### The maker and the checker

```bash
# needs CLAUDE_API_KEY in .env (see Setup)
make dry-run-models           # the run with the models on, write nothing (the proposals are not kept)
make run-models               # the run with the models on
make review-ui-models         # the review screen with the models on
```

Both are `claude-opus-5-6`, in `agent/models.py`.

| | Maker | Checker |
|---|---|---|
| Asked about | Every document the direct lookup did not resolve | A proposal proven by identifier, and every approval a person makes |
| Told | To work out the most likely client | That someone has already chosen, and that it will not be told what |
| Given | The PDF text, the master rows that share an identifier or a similar name, and any information people added | The same |
| Its answer goes to | A person, as the first candidate | Code, which compares it with the other answer |

- **One vocabulary.** Both answer with one of: link to an existing client, re-open a closed client, add a new client (from a registry record or from the document, with its type), or cannot tell. A person's choice is put in the same terms, so `compare` in `agent/models.py` can set any two side by side.
- **They look things up themselves.** Three read-only tools: `search_registry_by_name`, `lookup_registry_by_identifier` and `lookup_client_master` (client rows, in any status, with exactly this identifier). The registry tools go through the same registry the run uses (local file, HTTP stub or `--live`). The loop is capped at six requests per document; a model still asking after that counts as no usable answer.
- **The checker model is blind.** Its request carries nothing of the maker model's proposal or the person's choice. The same client id, the same closed client, or the same registry record and type counts as agreement.
- **Neither can approve on its own.** The maker model only proposes. The checker model's answer decides one thing: whether a proposal proven by identifier is applied without a person (path 3a). On a person's decision it is advice to the human checker. No usable answer (API down, refusal, malformed) always means people decide.
- **The maker is asked again only when something changed:** the information people added, or the records code finds near the document. Otherwise its last proposal stands, so a second `make run-models` asks nothing.
- **Everything is kept.** `aa_model_decision` has one row per answer: role, answer, reasons, doubts, lookups, the information it was given and, for the checker, what it was compared with and the verdict.
- **Cost and privacy.** `claude-opus-5-6` is $4 per million input tokens and $20 per million output tokens, and needs 30-day data retention. The PDF text and master rows are sent to the Anthropic API. A dry run pays for the proposals and then discards them.

### The human gate

```bash
make review-ui-models
uv run --group reviewer python -m agent.cli review info 42 --text "Hess was acquired by Chevron in July 2025" --by Asha --models
uv run --group reviewer python -m agent.cli review approve 42 --candidate 1 --by Asha --models     # the maker: nothing is applied
uv run python -m agent.cli review confirm 42 --by Ravi                                              # the checker: applies it
uv run python -m agent.cli review return 42 --by Ravi --note "wrong company, see the tax id"        # or sends it back
```

Two people stand at the gate (`agent/human_check.py`). The maker sees the maker model's proposal first among the candidates.

| Who | Does | What happens |
|---|---|---|
| Maker | Adds information | It is kept on the item. The maker model is asked again with it, verifies it with its lookups, and the item gets its new proposal. Nothing is decided |
| Maker | Picks a client, a closed client to re-open, or a new client | Nothing is applied. The item is pending checker review. With the models on, the checker model's answer is stored as advice |
| Maker | Proposes to reject | Nothing is rejected. The item is pending checker review |
| Checker | Confirms | The maker's decision is applied exactly as made, with the other documents it settles |
| Checker | Sends back, with a note | Nothing is applied. The item is open again, with the note, for anyone to decide |

**Information is a lead, not a fact.** "Acquired by Y" does not link the document to Y. The maker model and the checker model are both told to confirm it in the master or the registry before relying on it, and to say whether the records bear it out. The checker model gets the information but never the choice.

An item pending checker review:

- **Must be checked by a different person** from its maker. The same name, in any letter case, is refused.
- **Cannot be decided again** until it is confirmed or sent back.
- **Shows the checker everything:** the maker's decision and note, the checker model's answer with its reasons and lookups, the evidence and the candidates.
- **Is confirmed as made, or not at all.** If the records changed so that the decision would now mean something else, confirming is refused and the item has to be sent back.
- **Is left alone by the agent.** Later runs do not re-decide it.

Other points:

- **Nothing is written before the confirmation.** A decision that is sent back leaves the master untouched.
- **Every decision, confirmation and return is kept** in `aa_human_check`, and every piece of information in `review_info`.
- **"A different person" is a different signed-in user on the review screen.** In the terminal it is still a typed `--by` name.
- **The two-person rule does not depend on the models.** Without `--models` the checker simply has no model answer to look at.

## Layout

```
agent/
  config.py     paths and constants
  db.py         opening data/work.db safely, and the agent's tables
  facts.py      what one document says: codes, alias, tax id, name
  master.py     the client master in memory (the internal client portal)
  registry.py   the public registry: name search and identifier lookup (local file or HTTP)
  live_registry.py  the real registry: EDGAR and GLEIF clients, with parallel lookups
  models.py     the maker and the checker: prompts, tools, the comparison in code
  human_check.py  the human gate: added information, a maker's decision, the checker's confirmation or return
  env.py        reads CLAUDE_API_KEY and SEC_USER_AGENT from .env
  auth.py       the review screen's users: scrypt password hashes, lockout
  steps.py      the lookups and rules: ladder -> name -> registry -> what code can say
  sample.py     the sample data: clients, documents, registry records, PDFs
  actions.py    every database write
  pipeline.py   one run over the queue: direct lookup, maker, proof, checker
  cli.py        run, report, check, review
scripts/
  seed.py            build the database, the PDFs and the registry from agent/sample.py
  registry_server.py the registry on localhost
  review_server.py   the review queue in the browser
tests/               sign-in, sessions and the second-person rule on the screen (`make test`)
langgraph_spike/     the LangGraph comparison (not part of the agent)
docs/
  langgraph-evaluation.md
```

Tables the agent adds: `review_queue` (one row per quarantined document), `aa_decision` (the audit trail, with evidence), `aa_model_decision` (every answer of the maker and checker), `aa_human_check`, `review_info`, `aa_run` and `aa_baseline`. Its changes to the client master are logged in `master_change_log` under the batch `auto_approval`, and a reviewer's under `human_review`.

## Design rules worth pointing out

- **The agent only writes to its own database.** `data/work.db` carries a marker that only `make seed` writes, and the agent refuses any database without it.
- **Deciding and writing are separate.** `steps.py` never writes and `actions.py` never decides. A dry run is the same code followed by a rollback.
- **A conflict is never guessed.** Two identifiers pointing to two clients always goes to a person.
- **A person's decision survives.** The agent refreshes open items on every run and never touches an approved or rejected one.
- **Only what the registry proves is added without a person.** A new client's name, tax id, ticker and LEI come from the registry, it must be a listed company, and the maker and checker must both reach it. A code or alias the document does not carry is left empty and filled in by a later document for the same client.
- **A name is never proof.** A match by name alone, for a company or a person, is a candidate for a person to decide.
- **A model never writes.** The maker proposes and the checker is compared in code. Every write is made by `actions.py` after code or a person has decided.

## Should this use LangGraph?

It is now a reasonable choice, and the earlier "no" no longer holds as stated.

- **What changed:** the flow has a real pause for a person and a loop back from the person to the maker. Pause-and-resume around a human, with a model that is asked again when new information arrives, is what LangGraph is built for.
- **Why it is still plain Python here:** the pause is a row in `review_queue`, which reviewers already work from, and the loop back is one function call (`add_information`). The two model roles are one tool loop of about 40 lines in `agent/models.py`. A graph would hold the waiting state in a second place, its checkpoint store.
- **When to switch:** if the maker and checker become several agents handing work to each other, if tools start to write, or if the waiting state needs to outlive this database.

The measured comparison (`make spike`) covers only the lookup-and-rules step, and has not been rerun on the maker and checker flow. See [docs/langgraph-evaluation.md](docs/langgraph-evaluation.md).

## What has and has not been tested

- **Tested by running, on the current sample data:** seed, run, check, the LangGraph comparison (0 of 106 decisions differ) and `make test`. Each of the 106 documents landed where its case was meant to: 52 applied by the direct lookup, 54 left for a person. The HTTP registry and the dry run were tested on the earlier data and not re-run.
- **Live registry, tested:** against stub servers shaped like the real responses (merging, twin names, dual-class tickers, unknown and inactive LEIs, the rate limiter, parallel against one-at-a-time), and against the real GLEIF and EDGAR company records for Apple and Microsoft.
- **Live registry, not tested:** the download of the SEC's company list, which needs `SEC_USER_AGENT` with a real contact. The test used a two-company list in its place. `make dry-run-live` has not been run.
- **Maker and checker flow, tested with the real models once:** one run with the models on over the 106 sample documents on a scratch copy (2026-12-24): 53 direct lookups, 5 proposals proven by identifier and applied after the checker model agreed, 48 left for people. One item was then decided by a maker, checked by the checker model, and confirmed by a second user on the review screen. The failure paths (a checker model that disagrees, is unsure or gives no answer) were tested only with a stand-in, on the earlier data.
- **Human gate, tested:** through the commands on a scratch copy. A maker's approval and a maker's rejection each left the document quarantined and pending checker review; the maker was refused as their own checker in any letter case; a second decision on a pending item was refused; a return re-opened the item with nothing applied; a confirmation applied the approval, including re-opening a closed client, and closed the other documents it settled. With a stand-in checker model its answer was stored and applied nothing. Added information (tested before the human checker was added): it was kept, the maker model was asked again with it, and its new proposal became the first candidate.
- **Earlier versions, tested with a stand-in:** the tool loop (two lookups at once, an invalid input, a model that never stops asking, the six-request cap), a refusal, a malformed answer and a sign-in failure. That loop is unchanged.
- **Models, not measured:** what the run costs, how the answers vary between runs, and whether the maker model's 55 proposals are right. Nobody has reviewed them against the cases.
- **Not re-tested since the client-type change:** `review approve` and `review reject` typed in the terminal. The screen calls the same functions, and reject is unchanged.
- **Not tested:** the former-name search against the HTTP registry stub and the live registry. Only the local file was run.
- **Sign-in and the screen's pages, tested:** `make test` runs 29 tests on scratch files: password hashing and lockout, and the review screen over real HTTP (no page or decision without a sign-in, a typed name is ignored, an approval is not applied until a different signed-in user confirms it, sending back, the per-reviewer tabs and review statuses, one confirmed decision closing identical documents, no new client over another client's code, form tokens, sign-out, one user's messages are not shown to another). The sign-in page was not used in a browser by hand.
- **Lint:** `make lint` (ruff, including its security checks) passes.
- **The decision rules have no unit tests.** `make check` verifies the state a run leaves behind. It does not test the rules one by one.
- **No upstream loader.** The sample data starts where a loader gave up: every document is seeded as quarantined, and nothing in this project loads a PDF into the database.
