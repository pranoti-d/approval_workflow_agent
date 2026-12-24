# quarantine-auto-approval-agent: overview

A short description of the project and where it stands, written as a starting point for further work. Setup, the walkthrough and the review commands are in [README.md](README.md). The LangGraph reasoning is in [docs/langgraph-evaluation.md](docs/langgraph-evaluation.md).

The flow was rebuilt on 2026-12-23 as direct lookup, maker model, human maker, checker model and human checker. The project builds its own sample data (`agent/sample.py`): real companies and corporate events, invented identifiers and documents. The numbers below are from that data.

## What it does

The agent works through quarantined documents: invoices and onboarding forms that loaded but could not be attached to a client. A client is a listed company, an unlisted company or an individual.

- **The client master is the authority.** It stands in for the internal client portal, where client ids come from. Rows are active, closed or merged into another client.
- **The public registry is evidence.** It is simulated and stands in for EDGAR and GLEIF. It knows companies only.

| Rung | Looks up |
|---|---|
| `R1_tax_id`, `R2_lei`, `R3_ticker` | Tax id, LEI and ticker on the document, in the master |
| `R4_body_code`, `R5_file_name_code`, `R6_alias` | Client code and alias, in the master |
| `R7_master_name` | Exact client name in the master, companies only |
| `R8_registry` | Tax id, LEI, ticker and name in the public registry |

The pattern, in order:

1. **Direct lookup (code):** the rungs R1 to R6 point to one active client and the name agrees. Applied, with no model and no person. This is where automation ends.
2. **Maker (model with lookup tools):** for everything else, proposes a client, a closed client to re-open, a new client, or "cannot tell".
3. **Human gate, maker:** a person sees the proposal first among the candidates and picks a client, proposes to reject, or adds information. Added information goes back to the maker model, which verifies it with its lookups and proposes again. A decision is not applied.
4. **Checker model (the same model, blind):** decides the document without seeing the person's choice. Its answer is advice for the next step.
5. **Human gate, checker:** a different person confirms the maker's decision, which applies it, or sends it back with a note, which re-opens the item.

- **The one path with no person:** code can prove the proposal from an identifier (every tax id, LEI and ticker on the document is one registry record with the same name), the maker model proposes exactly that, and the checker model reaches it blind.
- **Every human decision needs two people:** approvals and rejections alike. There are no fixed roles: whoever decides is the maker, and anyone else can check.
- **One decision per client:** a confirmed approval also closes the open documents whose identifier now matches the client, and the ones that say exactly the same thing.
- **Without `--models`:** step 1 runs, everything else goes to a person with the candidates code found, and the checker sees no model answer.
- **R7 and R8 are no longer deciders.** A name match and a registry match are candidates and, for an identifier match in the registry, the proof for the no-person path.

## Result on the sample data

| Outcome | Models off | Models on (one real run, 2026-12-24) |
|---|---|---|
| Direct lookup, applied by code | 52 | 53 |
| Proven by identifier, maker and checker models agree | 0 | 5 |
| Left open for people | 54 | 48 |
| **Total quarantined** | **106** | **106** |

- **The five applied without a person** are spun-off and newly listed companies with an identifier the registry confirms: GE Vernova, Kenvue, Solventum, Arm Holdings and Reddit. The extra direct lookup is the second Reddit form, linked once the first had added the client.
- **The models-on run** asked the maker model about 55 documents and the checker model about 5 (all 5 agreed), and took 75 seconds. Its cost was not measured.
- **What the maker model proposed for the 55:** link to an existing client 29, add a new client 11, re-open a closed client 8, cannot tell 7.
- **A proposal is not a decision.** The eight "re-open a closed client" proposals are for companies such as Lehman Brothers and Bed Bath & Beyond. The identifiers do match the closed rows, but whether to re-open a bankrupt company's account is exactly the call left to the two people.

All seven invariants in `make check` pass after a run with the models off. `make check` was not run on the models-on scratch copy.

## One resolution, step by step

Three invoices name Activision Blizzard, Inc. The reviewer does not need to know the company was acquired: the maker model has already proposed where the invoices belong. She decides, and a second reviewer confirms.

The screenshots are from the review screen with the models on (`make review-ui-models`), on a scratch copy of the sample data with two sample reviewers, Asha and Ravi. The agent was first run once with the models on over all 106 documents. The model answers shown are real answers from `claude-opus-5-6`, from that run on 2026-12-24. Another run may word them differently.

**1. The run has already asked the maker model.** Nobody invokes it. The run asks it about every document the direct lookup did not settle, and the queue shows its proposal for each one in the *Maker model proposes* column.

![The queue after a run with the models on](docs/screenshots/1-queue-with-model-proposals.png)

**2. The maker opens the item and finds the proposal waiting.** The maker model says the invoice's code and name match client C0042, which is merged into C0002, Microsoft Corporation, and proposes linking to Microsoft. Microsoft is the first candidate, marked as the maker model's proposal. The registry candidate below it carries the note "Acquired by Microsoft Corporation in October 2023".

![The item page as Asha, the maker, sees it](docs/screenshots/2-maker-asha-model-proposal.png)

**3. The maker decides. Nothing is applied.** Asha presses *Link to this client* on Microsoft. The checker model then decides the same document without seeing her choice, and reaches the same answer. The item is now pending checker review.

![The queue after the maker's decision](docs/screenshots/3-after-maker-decision.png)

**4. The checker reviews the decision.** Ravi sees Asha's decision, the *Maker model* and *Checker model* boxes with their reasons and lookups, and the evidence. The status reads *Pending checker review (checker model agrees)*. He can confirm the decision or send it back with a note. He cannot change it.

![The item page as Ravi, the human checker, sees it](docs/screenshots/4-human-checker-ravi.png)

**5. The checker confirms. The decision is applied, once for all three invoices.** The invoice is linked to Microsoft, and the two other invoices that say exactly the same are approved with it.

![The queue after the confirmation](docs/screenshots/5-after-confirmation.png)

A reviewer can still ask the maker model again for one item, by typing what they know or a question in *Something the records do not show*.

## Current state

- `data/work.db` was rebuilt from the sample data on 2026-12-23 and holds one run with the models off. The earlier database is kept as `data/old_work_before_new_sample.db`.
- `data/` is generated and gitignored. `make seed` builds it with no other project needed.
- Nothing in this project is committed to git. `make test` covers the sign-in and the review screen's second-person rule; the decision rules have no unit tests. `make lint` passes, and every dependency version is pinned.
- The sibling project `client-code-metrics-demo` is no longer used. Its opt-in extended mode, added earlier for this work, is still there.

## LangGraph evaluation

Recommendation: still plain Python, but LangGraph is now a reasonable choice.

- **The lookup-and-rules step** was built both ways and compared with `make spike` (langgraph 1.3.5): 0 of 106 decisions differ, and the graph adds a layer without removing code.
- **The new flow has what LangGraph is for:** a pause for a person and a loop back to the maker. Here the pause is a row in `review_queue` and the loop is one function call, so a graph would keep the waiting state in a second place.
- **Not measured:** the comparison has not been rerun on the maker and checker flow.
- **Dependencies:** 38 extra packages against one.

## Decisions made so far, open to change

- **The registry is simulated.** It is a local file built from the sample data, optionally served on localhost. A real client has to provide `search(name)` and `lookup(kind, value)`: EDGAR could answer for listed companies by name, ticker and tax id, and GLEIF for LEIs.
- **Merged clients go to a person.** The successor is offered as the first candidate, and the agent does not follow the merger on its own.
- **The agent writes only to its own database.** `make seed` builds `data/work.db`, which carries a marker the agent checks before touching it.
- **A name match is never applied without a person.** It was until 2026-12-23; the 14 documents it covered now reach a person with that client as the first candidate.
- **Only an identifier proves a new client.** Adding without a person needs a tax id, LEI or ticker that matches the registry, a listed company, and the maker and checker both reaching it.
- **A new client may have an empty code or alias.** The name, tax id, ticker and LEI come from the registry; a later document for the same client fills in the rest.
- **`make check` verifies the state a run leaves, not each rule.** There are no unit tests of the decision rules.

## Optional pieces added on 2026-12-22

- **Real registry (`--live`):** `agent/live_registry.py` asks EDGAR and GLEIF, with one document's lookups sent in parallel.
- **Maker and checker (`--models`):** `agent/models.py` runs `claude-opus-5-6` in two roles with three read-only lookup tools. The human gate (added information, a maker's decision, the checker's confirmation or return) is in `agent/human_check.py`. They have only been run against a stand-in client, never the real API.

Both are off by default.

## Known gaps

- The sample data has no upstream loader: every document is seeded as quarantined.
- The models' guide in `agent/models.py` restates in prose how the firm decides. If the rules in `agent/steps.py` change, the guide has to change with them.
- The registry's former names are in the local file only. The live EDGAR and GLEIF clients do not return them.
- Approving a registry candidate adds the client with the registry's tax id even when the document carries a different one. That is the reviewer's call today and is not flagged.
- A client a reviewer adds from the document (`--new-client`) is checked only against the master: its tax id, LEI, ticker, client code and alias must not belong to an active client. The name and identifiers are otherwise taken as typed on the form.
- The two-person rule is enforced on the review screen, where the checker is a different signed-in user (`agent/auth.py`). In the terminal the name is typed with `--by`, so there it relies on honesty.
- Two reviewers who share one account, or one person with two accounts, defeat the two-person rule. Nothing checks for that.
- Maker and checker are the same model with the same guide and tools, so their agreement is weaker evidence than two different sources would give.
- Within one run the maker is asked again only when the records code finds near a document change. A change elsewhere in the master that matters to a document is not noticed until those records change.
- The client type is known only for clients already in the master or found in the registry. A document does not say which type its client is.
- The real EDGAR and GLEIF clients (`--live`) have only been tried on two real companies. The download of the SEC's company list is untested because it needs a declared contact in `SEC_USER_AGENT`.
- With the live registry, an EDGAR company and its GLEIF entity are joined only on an identical name. A company whose two names differ is seen as two businesses and goes to a person.
- Lookups are parallel within a document. Documents are still decided one after another, because a client added for one changes the answer for the next.
- The simulated registry over HTTP has no retries. The live clients have rate limits, retries and a 10-second timeout.

## Where the design came from

The rung ladder and the review queue shape (one row per item, a status that survives re-detection, candidates kept with the item) follow the organisation's mirrored architecture docs: the review queue section of `corporate_extraction_pipeline/docs/schema.md`, and the rung notes in `Analysis.md`.
