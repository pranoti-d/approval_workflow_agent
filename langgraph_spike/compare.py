"""Run the agent twice on the same data, plain Python and LangGraph, and compare.

Read-only for the project: each engine gets its own throwaway in-memory copy of
the sample data. data/work.db is not opened.

    make spike

Part 2 shows LangGraph's human-in-the-loop mechanism (interrupt + resume) on
one review item, because that is the feature most often given as the reason to
adopt it.
"""
from __future__ import annotations

import importlib.metadata
import sqlite3
import sys
from pathlib import Path
from typing import TypedDict

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from langgraph.checkpoint.memory import InMemorySaver  # noqa: E402
from langgraph.graph import END, START, StateGraph  # noqa: E402
from langgraph.types import Command, interrupt  # noqa: E402

from agent import steps  # noqa: E402
from agent.config import REGISTRY_FILE  # noqa: E402
from agent.pipeline import run_agent  # noqa: E402
from agent.registry import CachedRegistry, LocalRegistry  # noqa: E402
from agent.sample import seed_into  # noqa: E402
from langgraph_spike.graph import make_evaluate  # noqa: E402


def run_once(label, make):
    con = sqlite3.connect(":memory:")
    con.row_factory = sqlite3.Row
    seed_into(con)
    registry = CachedRegistry(LocalRegistry(REGISTRY_FILE))
    evaluate = make(registry)
    summary = run_agent(con, registry, evaluate)
    decisions = {r["doc_id"]: (r["outcome"], r["rung"], r["reason"], r["client_id"]) for r in con.execute(
        "SELECT doc_id, outcome, rung, reason, client_id FROM aa_decision")}
    print("%-13s %d documents, %d passes, outcomes %s" % (
        label, summary["documents"], summary["passes"], dict(sorted(summary["outcomes"].items()))))
    return decisions


def part_1_same_decisions():
    print("1. Same data, two engines")
    plain = run_once("plain Python", lambda registry: steps.evaluate)
    graph = run_once("LangGraph", make_evaluate)
    different = [d for d in plain if plain[d] != graph.get(d)]
    print("   decisions that differ: %d of %d" % (len(different), len(plain)))
    return not different and len(plain) == len(graph)


class ReviewState(TypedDict, total=False):
    doc: str
    candidates: list
    chosen: str


def part_2_interrupt():
    """One review item as a paused graph run: what LangGraph offers for a human step."""
    print("\n2. LangGraph human-in-the-loop on one review item")

    def human_review(state):
        # interrupt() stops the run here. The value passed to Command(resume=...)
        # later becomes its return value, and the node runs again from the top.
        choice = interrupt({"doc": state["doc"], "candidates": state["candidates"]})
        return {"chosen": choice}

    graph = StateGraph(ReviewState)
    graph.add_node("human_review", human_review)
    graph.add_edge(START, "human_review")
    graph.add_edge("human_review", END)
    app = graph.compile(checkpointer=InMemorySaver())       # no checkpointer, no pause

    thread = {"configurable": {"thread_id": "doc-ONB-0087"}}  # one thread per waiting document
    paused = app.invoke({"doc": "ONB-0087.pdf", "candidates": ["C0003", "C0020"]}, config=thread)
    print("   paused, waiting for a person:", paused["__interrupt__"][0].value)
    done = app.invoke(Command(resume="C0020"), config=thread)
    print("   resumed with the reviewer's choice:", done["chosen"])
    print("   the wait lives in the checkpointer, keyed by thread_id, not in review_queue")


def main():
    if not REGISTRY_FILE.exists():
        raise SystemExit("no registry at %s - run `make seed` first" % REGISTRY_FILE)
    print("langgraph %s, langchain-core %s\n" % (
        importlib.metadata.version("langgraph"), importlib.metadata.version("langchain-core")))
    same = part_1_same_decisions()
    part_2_interrupt()
    if not same:
        raise SystemExit("the two engines disagree")


if __name__ == "__main__":
    main()
