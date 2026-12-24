"""The same decision, wired as a LangGraph graph instead of four function calls.

The nodes are the functions in agent/steps.py, unchanged. Only the wiring is
different: plain Python calls them in order, LangGraph is told the edges.

    START -> ladder --(decided)----------------------------------------> END
                    \\--> name --(decided)----------------------------> END
                               \\--> search_registry -> decide -------> END

This file is a comparison, not part of the agent. See docs/langgraph-evaluation.md.
"""
from __future__ import annotations

from typing import Any, TypedDict

from langgraph.graph import END, START, StateGraph

from agent import steps


class State(TypedDict, total=False):
    facts: Any
    hits: list
    closed_ids: list
    merged_ids: list
    candidates: list
    evidence: list
    registry: Any
    decision: Any


def build_graph(registry):
    # The master index changes between documents, so it travels in the config
    # of each call. The registry does not change, so the nodes simply close over it.
    def ladder(state, config):
        return steps.ladder_step(dict(state), config["configurable"]["master"])

    def name(state, config):
        return steps.name_step(dict(state), config["configurable"]["master"], registry)

    def search_registry(state):
        return steps.registry_step(dict(state), registry)

    def decide(state, config):
        return steps.decide_step(dict(state), config["configurable"]["master"])

    def decided_or(next_node):
        return lambda state: "decided" if state.get("decision") else next_node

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


def make_evaluate(registry):
    """Return a drop-in replacement for agent.steps.evaluate."""
    graph = build_graph(registry)

    def evaluate(facts, master, _registry):
        return graph.invoke(steps.new_state(facts), config={"configurable": {"master": master}})

    return evaluate
