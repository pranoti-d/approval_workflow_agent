# Why I built a workflow agent in plain Python, not a LangGraph agent

When you build with a language model, one early choice shapes everything else: **should the model decide what happens next, or should your code?**

Anthropic's article [Building effective agents](https://www.anthropic.com/research/building-effective-agents) draws the line this way:

- **A workflow** runs models and tools "through predefined code paths". Your code sets the order.
- **An agent** directs its own process. In practice, it's usually a model using tools in a loop: it acts, looks at the result, and decides what to do next.

## When to use a loop, and when to use a workflow

| Question | Use a workflow | Use an agent loop |
|---|---|---|
| Can you list the steps in advance? | Yes, the task is well defined | No, the number of steps is hard to predict |
| What matters most? | Predictability and consistency | Flexibility |
| How far do you trust the model's decisions? | You want checks between steps | Enough to let it run for many turns |
| What does it cost you? | Less flexibility when a case is unusual | Higher cost, and errors that can compound |

The article's first advice is to use neither until you need to: find the simplest solution that works, and add complexity only when it clearly improves the result. It also suggests calling the model's API directly before reaching for a framework, because many patterns take only a few lines of code.

## Why I chose a workflow

My project decides which client a document belongs to. I chose a workflow for four reasons:

- **The steps are known.** Every document follows the same order: look it up, propose an answer, try to prove it. If that doesn't settle it, two people do.
- **Most of the control has to be fixed.** Two people must make every human decision. That rule belongs in code, not in a prompt.
- **Mistakes are costly.** A wrong link sends an invoice to the wrong client, so a model can't apply an answer by itself.
- **Many documents don't need a model.** Code alone settles 52 of the 106 sample documents.

I still use a loop in one place. When a model researches a document, I can't predict which lookups it will need, so it chooses them itself, within a limit of six requests. **The workflow controls the process, and the loop handles the one open-ended step inside it.**

That left a second question: should LangGraph run the workflow? With two model roles and two points where it waits for a person, it looked like a natural fit. I kept it in plain Python, mainly because **the waiting work already has a home, a review queue in the database, and LangGraph would have added a second one**. To test part of that decision, I also built the lookup rules as a LangGraph graph and compared the results.

The rest of this post covers how the flow works, what I measured, what I didn't, and what would change my mind.

## The problem

Invoices and onboarding forms sometimes load but can't be attached to a client. The tax id might be missing, the company might have been renamed, or two identifiers on the page might point to different clients. These documents go into quarantine until someone works out who they belong to.

A wrong answer is costly, because it links an invoice to the wrong client or adds a duplicate to the client master. So the agent follows two strict rules:

- **A name is never proof.** Only an exact identifier match can be applied without a person.
- **Two people make every human decision.** One person decides (the maker), and a different person confirms it (the checker).

The project runs on sample data: 106 quarantined documents and a client master of 55 rows. The companies are real, but the documents and identifiers are invented.

## How the flow works

Here is one invoice from the sample data, followed from start to finish. It's billed to **Activision Blizzard, Inc.** and carries client code **981975**. Microsoft bought Activision in 2023, so that code now belongs to a client record that was merged into Microsoft's.

Solid arrows show the path this invoice took. Dotted arrows show where another document could have gone.

```mermaid
flowchart TD
    A["Invoice: Activision Blizzard, code 981975"] --> B{"Step 1, code: does 981975 match an active client?"}
    B -->|"No, that client was merged"| C["Step 2, maker model: link it to Microsoft"]
    C --> D{"Step 3, code: can a tax id, LEI or ticker prove it?"}
    D -->|"No, the invoice has none"| F["Step 4, Asha decides: link to Microsoft"]
    F --> G["Waiting for a checker, nothing applied"]
    G --> M["Checker model, not shown her choice: also Microsoft"]
    M -->|"advice only"| H{"Step 5, Ravi: does he agree?"}
    H -->|"Yes, he confirms"| Z["Invoice linked to Microsoft, with 2 matching invoices"]

    B -.->|"Yes, and the name agrees"| X["Linked by code, no person needed"]
    D -.->|"Yes, and the checker model agrees"| Y["Applied, no person needed"]
    F -.->|"Or adds information"| C
    H -.->|"No, sends it back"| F

    classDef code fill:#e5e7eb,stroke:#6b7280,color:#111827
    classDef model fill:#ede9fe,stroke:#6d28d9,color:#111827
    classDef person fill:#fef3c7,stroke:#b45309,color:#111827
    classDef done fill:#dcfce7,stroke:#15803d,color:#111827
    classDef doc fill:#ffffff,stroke:#111827,color:#111827
    class A doc
    class B,D code
    class C,M model
    class F,G,H person
    class X,Y,Z done
```

Grey steps are code, purple steps are models, yellow steps are people, and green means the answer is applied.

1. **Code looks up the identifiers.** Code 981975 belongs to a merged client, so code won't link the invoice by itself. If it had matched one active client with the same name, the invoice would have been linked here.
2. **The maker model proposes an answer.** It looks up the code, finds the merged record and proposes its successor, Microsoft. It has three read-only lookup tools and can also answer "cannot tell".
3. **Code checks whether the proposal can be proven.** That takes a tax id, LEI (a company's legal entity identifier) or ticker, and this invoice has none. With proof, a checker model would decide without seeing the proposal, and a match would be applied with no person involved.
4. **Asha, the maker, decides.** She agrees with Microsoft, but nothing is applied yet. She could also have proposed a rejection, or added information for the maker model to try again.
5. **Ravi, the checker, confirms.** He sees that the checker model also chose Microsoft, without being shown Asha's choice. Once he confirms, the invoice is linked, along with two others that have the same name and code. If he disagreed, he would send it back with a note.

The model answers come from a real run. Asha and Ravi are sample reviewers.

## Choosing a workflow didn't choose the framework

A workflow doesn't have to mean plain Python. LangGraph can run a workflow, an agent loop or a mix of both, so the framework was a separate decision.

Having a fixed order did make it easier, though. The model can't skip a step, approve its own proposal or write to the database, so there was less for a graph framework to manage.

## What I tested

I wired the lookup rules as a LangGraph graph, reusing the same four step functions. Only the wiring changed. Then I ran both versions on the same documents.

| | Plain Python | LangGraph |
|---|---|---|
| Decisions that differ | Baseline | 0 of 106 |
| Wiring code | 6 lines | 70 lines, with comments |
| Installed packages, rules only | 1 | 39 |
| Where a waiting item lives | A row in the review queue | A checkpointer, keyed by thread id |

I used langgraph 1.3.5. Calling the models also needs the Anthropic SDK, which isn't in the package count.

Here is the plain Python wiring:

```python
def evaluate(facts, master, registry) -> dict:
    """Run the four steps for one document and return the finished state."""
    state = ladder_step(new_state(facts), master)
    state = name_step(state, master, registry)
    state = registry_step(state, registry)
    return decide_step(state, master)
```

And here is the core of the graph version:

```python
graph = StateGraph(State)
graph.add_node("ladder", ladder)
graph.add_node("name", name)
graph.add_node("search_registry", search_registry)
graph.add_node("decide", decide)
graph.add_edge(START, "ladder")
graph.add_conditional_edges("ladder", decided_or("name"), {"decided": END, "name": "name"})
graph.add_conditional_edges("name", decided_or("search_registry"), {"decided": END, "search_registry": "search_registry"})
graph.add_edge("search_registry", "decide")
graph.add_edge("decide", END)
return graph.compile()
```

**This test has a limit.** It covers only the lookup rules, with no models and no people. I haven't built the full flow in LangGraph, so the rest of this post is design reasoning, not measurement.

## Why plain Python won

### The review queue already holds the waiting state

LangGraph pauses with `interrupt()` and saves the paused run in a checkpointer. That works well when one run waits for one answer. My reviewers work through a shared backlog, which behaves differently:

- **People pick items in any order, possibly days later.** The queue has to be listed and filtered by who can act on each item.
- **Open items get refreshed.** Each new run looks again at open documents, because the client master may have changed.
- **One decision can settle several documents.** Confirming a new client also links other open documents that match it.

These are all queries and updates on one table. In LangGraph, I could have used one paused thread per document, but I'd still need the queue for the review screen. Then I'd have to keep the two in step.

In plain Python, "pause" means setting a row's status:

```python
con.execute(
    "UPDATE review_queue SET status = 'escalated', updated_at = ? "
    "WHERE review_id = ? AND status = 'open'",
    (now(), item["review_id"]),
)
```

Nothing has to stay running while the item waits.

### The model loop is small

The model asks for lookups, code runs them, and the model asks again or answers. Simplified, the loop looks like this:

```python
for _round in range(MAX_ROUNDS):  # 6
    response = create(messages)
    if response.stop_reason == "tool_use":
        messages.append(assistant_turn(response))
        messages.append(run_lookups(response))
        continue
    return parse_answer(response)
return None  # no usable answer, so a person decides
```

The real version adds error handling and records every lookup. It's still one short function I can read and debug directly.

### The hard parts would still be my code

A framework wouldn't have written the rules that matter most here:

- Nobody can confirm their own decision.
- The checker model never sees the maker's choice.
- If the records change before a decision is confirmed, it can't be applied and has to be decided again.
- A new client can't reuse an active client's identifiers.

A separate `make check` command then tests seven rules against the database, such as "every quarantined document has exactly one queue row". It checks the final state, so it would work with either approach.

## What I gave up

- **Built-in persistence.** I wrote the status changes myself, and I have to get each one right.
- **Ready-made tracing and streaming.** My audit trail is a set of database tables. It suits auditors better than it suits someone debugging a live run.
- **A graph to look at.** The flow lives in code, so I maintain the diagram by hand. It has already gone out of date once.

## When I would choose LangGraph

The case for LangGraph is stronger now than when I started. The first version had no models and no loops. The current one has two human pauses and a path back to the maker model. **LangGraph would be a reasonable choice today**, and I'd expect to switch if the project needed any of these:

- **Long conversations about one document,** such as emailing the sender for a missing tax id and continuing when they reply.
- **Models that hand work to each other,** beyond one proposing and one checking.
- **Tools that write data,** with approval needed in the middle of a model's run.
- **Live progress,** with results from parallel lookups streamed to a reviewer.

Moving wouldn't mean starting again. The step functions already take a state and return a state, so they became graph nodes with thin wrappers. The harder parts would be making that state serializable and choosing one source of truth for paused items.

## How to decide for your own project

1. **Who chooses the next step?** If it's mostly code, start with functions.
2. **Where does waiting work live?** If you already need a queue that people search and filter, be careful about adding a second store.
3. **How big is the model loop?** One model with a few read-only tools may not need a framework.
4. **Can you switch later?** Keep the steps as plain functions that take and return state, and the choice stays cheap to reverse.

If you're unsure, build a small piece both ways. For me, that turned a debate about frameworks into a much simpler question: **where should the waiting work live?**
