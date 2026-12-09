"""Assemble the triage StateGraph."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

from langchain_core.runnables import RunnableConfig
from langchain_core.tools import BaseTool
from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.checkpoint.memory import MemorySaver
from langgraph.graph import END, START, StateGraph
from langgraph.graph.state import CompiledStateGraph

from src.agent.llm import ChatModelLike, build_llm
from src.agent.nodes import (
    NODE_DRAFT_RUNBOOK,
    NODE_HYPOTHESIZE,
    NODE_PARSE_ALERT,
    NODE_PLAN_AND_GATHER,
    TriageNodes,
    should_continue,
)
from src.agent.state import AgentState

TriageGraph = CompiledStateGraph[Any, Any, Any, Any]


def build_graph(tools: Sequence[BaseTool], llm: ChatModelLike | None = None) -> TriageGraph:
    """Compile the triage graph. Pass `llm` to inject a fake model for offline tests."""
    nodes = TriageNodes(tools, llm if llm is not None else build_llm())

    graph = StateGraph(AgentState)
    graph.add_node(NODE_PARSE_ALERT, nodes.parse_alert)
    graph.add_node(NODE_PLAN_AND_GATHER, nodes.plan_and_gather)
    graph.add_node(NODE_HYPOTHESIZE, nodes.hypothesize)
    graph.add_node(NODE_DRAFT_RUNBOOK, nodes.draft_runbook)

    graph.add_edge(START, NODE_PARSE_ALERT)
    graph.add_edge(NODE_PARSE_ALERT, NODE_PLAN_AND_GATHER)
    graph.add_edge(NODE_PLAN_AND_GATHER, NODE_HYPOTHESIZE)
    graph.add_conditional_edges(
        NODE_HYPOTHESIZE,
        should_continue,
        {NODE_PLAN_AND_GATHER: NODE_PLAN_AND_GATHER, NODE_DRAFT_RUNBOOK: NODE_DRAFT_RUNBOOK},
    )
    graph.add_edge(NODE_DRAFT_RUNBOOK, END)
    return graph.compile(checkpointer=MemorySaver())


def thread_config(incident_id: str) -> RunnableConfig:
    """Each incident runs on its own checkpoint thread."""
    return {"configurable": {"thread_id": incident_id}}


async def reset_thread(graph: Any, incident_id: str) -> None:
    """Drop any checkpoint left by an earlier run of the same incident.

    `evidence` and `tools_called` are append-only channels, so re-triaging an incident on
    its old thread would otherwise inherit the previous run's evidence.
    """
    checkpointer = getattr(graph, "checkpointer", None)
    if isinstance(checkpointer, BaseCheckpointSaver):
        await checkpointer.adelete_thread(incident_id)
