"""Server-sent events for a triage run, mapped from LangGraph's `astream_events` (v2)."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import AsyncIterator, Mapping
from datetime import UTC, datetime
from typing import Any

import anthropic
import anyio
import httpx
from langchain_core.runnables import RunnableConfig
from langchain_core.tools import ToolException
from mcp import McpError

from src.agent.nodes import NODE_DRAFT_RUNBOOK, NODE_HYPOTHESIZE, NODE_NAMES
from src.agent.state import AgentState
from src.api.schemas import HypothesisOutput, SSEEvent, TriageReport
from src.mcp_server.client import tool_output_to_text

logger = logging.getLogger("incident_triage.api")

TOOL_OUTPUT_PREVIEW_CHARS = 300

_MODEL_ERRORS: tuple[type[BaseException], ...] = (anthropic.AnthropicError,)
_MCP_ERRORS: tuple[type[BaseException], ...] = (
    McpError,
    ToolException,
    anyio.ClosedResourceError,
    anyio.BrokenResourceError,
)
_NETWORK_ERRORS: tuple[type[BaseException], ...] = (httpx.HTTPError, ConnectionError)


def is_upstream_error(exc: BaseException) -> bool:
    """True for failures of the model provider or the MCP tool server (HTTP 502)."""
    return isinstance(exc, _MODEL_ERRORS + _MCP_ERRORS + _NETWORK_ERRORS)


def describe_error(exc: BaseException) -> str:
    """A client-safe description: the kind of failure, never the raw exception text."""
    if isinstance(exc, TimeoutError):
        return "Triage timed out before a report was produced."
    if isinstance(exc, _MODEL_ERRORS):
        return f"Model provider error ({type(exc).__name__})."
    if isinstance(exc, _MCP_ERRORS):
        return f"MCP tool server error ({type(exc).__name__})."
    if isinstance(exc, _NETWORK_ERRORS):
        return f"Upstream connection error ({type(exc).__name__})."
    return f"Internal error ({type(exc).__name__})."


def _now() -> datetime:
    return datetime.now(UTC)


def _preview(output: Any) -> str:
    text = tool_output_to_text(output)
    if len(text) <= TOOL_OUTPUT_PREVIEW_CHARS:
        return text
    return text[:TOOL_OUTPUT_PREVIEW_CHARS]


def map_event(event: Mapping[str, Any]) -> SSEEvent | None:
    """Translate one LangGraph event into an SSE event; `None` for events we do not surface."""
    kind = event.get("event")
    name = event.get("name")
    metadata = event.get("metadata") or {}
    data = event.get("data") or {}
    node = metadata.get("langgraph_node")
    # A node's own start/end events carry its name; runnables nested inside it do not.
    is_node_event = name in NODE_NAMES and node == name

    if kind == "on_chain_start" and is_node_event:
        return SSEEvent(event="node_start", node=name, data={}, timestamp=_now())

    if kind == "on_tool_start":
        args = data.get("input")
        return SSEEvent(
            event="tool_call",
            node=node,
            data={"tool": name, "args": args if isinstance(args, dict) else {"input": args}},
            timestamp=_now(),
        )

    if kind == "on_tool_end":
        return SSEEvent(
            event="tool_result",
            node=node,
            data={"tool": name, "output_preview": _preview(data.get("output"))},
            timestamp=_now(),
        )

    if kind == "on_chain_end" and is_node_event:
        output = data.get("output")
        if not isinstance(output, Mapping):
            return None
        if name == NODE_HYPOTHESIZE:
            hypothesis = output.get("latest_hypothesis")
            if isinstance(hypothesis, HypothesisOutput):
                return SSEEvent(
                    event="hypothesis_update",
                    node=name,
                    data={
                        "confidence": hypothesis.confidence,
                        "failure_category": hypothesis.failure_category,
                        "root_cause_hypothesis": hypothesis.root_cause_hypothesis,
                        "iteration": output.get("iteration"),
                    },
                    timestamp=_now(),
                )
        if name == NODE_DRAFT_RUNBOOK:
            report = output.get("final_report")
            if isinstance(report, TriageReport):
                return SSEEvent(
                    event="final_report",
                    node=name,
                    data=report.model_dump(mode="json"),
                    timestamp=_now(),
                )
    return None


def format_sse(event: SSEEvent) -> str:
    return f"data: {event.model_dump_json()}\n\n"


def _error_event(exc: BaseException) -> str:
    return format_sse(
        SSEEvent(
            event="error",
            data={"message": describe_error(exc), "type": type(exc).__name__},
            timestamp=_now(),
        )
    )


async def stream_triage_events(
    graph: Any,
    initial_state: AgentState,
    config: RunnableConfig,
    timeout_seconds: float,
) -> AsyncIterator[str]:
    """Run the graph and yield one SSE frame per surfaced event.

    Any failure (including the timeout) becomes a final `error` event, after which the
    stream closes cleanly.
    """
    try:
        async with asyncio.timeout(timeout_seconds):
            async for event in graph.astream_events(initial_state, config=config, version="v2"):
                sse_event = map_event(event)
                if sse_event is not None:
                    yield format_sse(sse_event)
    except Exception as exc:
        logger.exception("triage stream failed for thread %s", config.get("configurable"))
        yield _error_event(exc)
