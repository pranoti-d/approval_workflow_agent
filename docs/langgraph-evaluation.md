# Should this agent use LangGraph?

**Recommendation: still plain Python, but the question is closer than when this was written. Update of 2026-12-23: the flow is now direct lookup, a maker model, a human gate and a checker model, with a loop from the person back to the maker when they add information. A pause for a person and a loop back to a model are what LangGraph is built for. Here the pause is a row in `review_queue` and the loop is one function call, so it stays plain Python; the comparison below covers only the lookup-and-rules step and has not been rerun on the new flow.**

This was checked by building it both ways, not only argued. `make spike` runs the agent with the plain pipeline and with a LangGraph graph over the same data, and compares every decision.

## What was measured

Run on 2026-12-22 with langgraph 1.3.5 and langchain-core 1.9.6, after the client-type rules were added.

| | Plain Python | LangGraph |
|---|---|---|
| Decisions of the rules on the quarantined documents | 34 link, 5 create, 50 review on the 89 documents of the data used then | identical, 0 of 89 differ. Re-run on 2026-12-23 on the current 106-document sample data: 0 of 106 differ |
| Wiring code | `evaluate()` in `agent/steps.py`, 6 lines | `langgraph_spike/graph.py`, 70 lines with comments |
| Packages installed | 1 (`pypdf`) | 39 (`pypdf` plus 38 for `langgraph`) |
| Human step | `review_queue` table and the `review` commands | `interrupt()` plus a checkpointer, shown in part 2 of the spike |

The LangGraph version reuses the four step functions unchanged. Only the wiring differs, so the comparison is about the framework and not about two different implementations.

## Why it does not pay for itself here

**The control flow is a short, fixed ladder.** The whole graph is four nodes and two branches: climb the rungs, try the name in the master if no identifier matched, ask the registry if the master has no match, decide. There are no loops inside a document, no parallel branches and no step that chooses the next step. A graph engine adds a layer without removing any code.

**No model steers the flow.** LangGraph is built for workflows where a language model picks tools or routes between steps. Here every decision is a rule that can be read and replayed, which is what you want for something that adds clients to a master and links invoices on its own.

The optional models (`--models`, first a single reviewer, added after this comparison was first written) changes this, and it is worth being exact about how far.

- The rules are unchanged: no model, fixed order.
- The reviewer is a model with three read-only tools. It chooses which lookups to make, reads the results, and either asks again or gives its own decision, which plain code then compares with the agent's. A model deciding what happens next is the case this document named as the point where LangGraph starts to earn its place.
- At its present size the loop is one model, three read-only tools and a cap of six requests. In `agent/models.py` that is about 40 lines (`_ask`): send, run the tool calls, send the results, stop on an answer. A graph would replace those lines and add the dependency.

So the recommendation is still plain Python, but for the reviewer it is now a judgment about size, not a clear-cut case.

The measured comparison in `make spike` runs the rules only. The reviewer has not been built on LangGraph, so there is no measurement for it.

**The review queue is the durable state, and LangGraph would add a second one.** LangGraph pauses a run with `interrupt()` and stores the paused run in a checkpointer under a `thread_id`. This agent needs something different:

- Reviewers work a backlog in any order, days later, and the agent re-reads open items on every run to refresh their candidates.
- A person's decision has to survive the agent seeing the document again. A rejected item stays rejected.
- One approval can unblock other documents. In the test run, re-onboarding one closed client let the next run link two more documents on its own.

All three are queries and updates on one table. With LangGraph there would be 50 paused threads in a checkpoint store as well as the queue, and the two would have to be kept in step.

**The useful properties come from the structure, not the framework.** The dry run is the same code followed by a rollback. The audit trail is one row per decision with its evidence. Both work because deciding and writing are separate, and that holds with or without a graph.

**The dependency cost is real for a rule engine.** 38 extra packages, including an HTTP client stack and a tracing client, for a program that otherwise needs one.

## When LangGraph would become the right choice

Adopt it when one or more of these is added:

- **The reviewer's loop growing.** It already chooses its own lookups. The framework pays for itself when there is more to coordinate: several models handing work to each other, tools that write and so need approval, a reviewer that pauses to ask a person, or a model that reads the 12 documents whose name finds nothing and feeds what it learns back into the rules.
- **Several registries, queried as tools.** If the agent has to choose between a tax registry, a company registry and a sanctions list, and follow up on what each returns, the flow stops being a fixed ladder. Calling EDGAR and GLEIF for every document, in a fixed order, does not need this: it is two lookups behind `agent/registry.py`.
- **A multi-step conversation per document.** For example asking the sender for a missing identifier, waiting, then continuing. That is a paused run, and `interrupt()` with a persistent checkpointer fits it well.
- **Fan-out and streaming.** Parallel lookups per document with partial results shown to a reviewer as they arrive.

## What the move would involve

- The step functions already take a state and return it, so they become nodes as they are. `langgraph_spike/graph.py` is the working proof.
- `run_agent()` takes the decision function as an argument, so the batch loop, the writes, the queue and the checks are reused.
- A persistent checkpointer would be needed for any paused run. The spike uses the in-memory one, which loses its threads when the process ends.
- The step state would have to be made serializable. The spike passes the master index through the call's config because it is not.

## What was not evaluated

- Throughput. About a hundred documents finish in well under a second either way, so no timing is reported.
- LangGraph's hosted platform, tracing and the prebuilt agent helpers. None is needed by a rule-only pipeline.
- A persistent checkpointer such as the SQLite or Postgres ones. Only the in-memory checkpointer was run.
