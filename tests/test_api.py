"""API tests over ASGI with a mocked graph, plus one SSE run through the real graph."""

from __future__ import annotations

from collections.abc import AsyncIterator, Iterator
from types import SimpleNamespace
from typing import Any

import anthropic
import httpx
import pytest
from mcp import McpError
from mcp.types import ErrorData

from src.agent.graph import build_graph
from src.api.main import app
from src.api.schemas import (
    HypothesisOutput,
    RemediationStep,
    SSEEvent,
    TokenUsage,
    TriageReport,
)
from tests.conftest import FakeClaudeLLM, in_process_tools

TOOL_NAMES = [
    "get_service_logs",
    "get_service_metrics",
    "get_recent_commits",
    "get_runbook_snippet",
]


def make_report(incident_id: str = "inc-001") -> TriageReport:
    return TriageReport(
        incident_id=incident_id,
        service="checkout-api",
        is_false_alarm=False,
        failure_category="oom_kill",
        root_cause="Unbounded cache exhausted the 512MB memory limit.",
        confidence=0.92,
        evidence_citations=["exit_code=137"],
        remediation_steps=[
            RemediationStep(
                step_number=1,
                action="Roll back the deploy.",
                command="kubectl rollout undo deployment/checkout-api",
                verification="Memory stays flat.",
            )
        ],
        rollback_command="kubectl rollout undo deployment/checkout-api",
        tools_called=["get_service_logs", "get_service_metrics"],
        iterations=1,
        token_usage=TokenUsage(input_tokens=6000, output_tokens=550, estimated_cost_usd=0.02625),
        latency_ms=1234,
    )


def node_event(kind: str, node: str, output: Any = None) -> dict[str, Any]:
    return {
        "event": kind,
        "name": node,
        "metadata": {"langgraph_node": node},
        "data": {} if output is None else {"output": output},
    }


def langgraph_events() -> list[dict[str, Any]]:
    """A realistic astream_events sequence, including events the API must ignore."""
    in_plan = {"langgraph_node": "plan_and_gather"}
    hypothesis = HypothesisOutput(
        root_cause_hypothesis="Unbounded cache",
        failure_category="oom_kill",
        confidence=0.92,
        supporting_evidence=["exit_code=137"],
        missing_info=[],
    )
    return [
        {"event": "on_chain_start", "name": "LangGraph", "metadata": {}, "data": {}},
        node_event("on_chain_start", "parse_alert"),
        node_event("on_chain_end", "parse_alert", {"iteration": 0}),
        node_event("on_chain_start", "plan_and_gather"),
        {"event": "on_chat_model_start", "name": "ChatAnthropic", "metadata": in_plan, "data": {}},
        {
            "event": "on_tool_start",
            "name": "get_service_logs",
            "metadata": in_plan,
            "data": {"input": {"service": "checkout-api", "scenario_id": "inc_001_oom_checkout"}},
        },
        {
            "event": "on_tool_end",
            "name": "get_service_logs",
            "metadata": in_plan,
            "data": {"output": "x" * 1000},
        },
        node_event("on_chain_end", "plan_and_gather", {"evidence": []}),
        node_event("on_chain_start", "hypothesize"),
        {
            "event": "on_chain_start",
            "name": "should_continue",
            "metadata": {"langgraph_node": "hypothesize"},
            "data": {},
        },
        node_event(
            "on_chain_end", "hypothesize", {"latest_hypothesis": hypothesis, "iteration": 1}
        ),
        node_event("on_chain_start", "draft_runbook"),
        node_event("on_chain_end", "draft_runbook", {"final_report": make_report()}),
        {"event": "on_chain_end", "name": "LangGraph", "metadata": {}, "data": {}},
    ]


class FakeGraph:
    """Stands in for the compiled graph on `app.state`."""

    checkpointer = None

    def __init__(
        self,
        error: BaseException | None = None,
        events: list[dict[str, Any]] | None = None,
        stream_error: BaseException | None = None,
    ) -> None:
        self.error = error
        self.events = langgraph_events() if events is None else events
        self.stream_error = stream_error
        self.calls: list[tuple[dict[str, Any], dict[str, Any]]] = []

    async def ainvoke(self, state: dict[str, Any], config: Any = None) -> dict[str, Any]:
        self.calls.append((state, config))
        if self.error is not None:
            raise self.error
        return {**state, "final_report": make_report(state["incident_id"])}

    async def astream_events(
        self, state: dict[str, Any], config: Any = None, version: str = "v2"
    ) -> AsyncIterator[dict[str, Any]]:
        assert version == "v2"
        self.calls.append((state, config))
        for event in self.events:
            yield event
        if self.stream_error is not None:
            raise self.stream_error


@pytest.fixture
def fake_graph() -> Iterator[FakeGraph]:
    graph = FakeGraph()
    app.state.graph = graph
    app.state.tools = [SimpleNamespace(name=name) for name in TOOL_NAMES]
    yield graph
    del app.state.graph
    del app.state.tools


@pytest.fixture
async def client(fake_graph: FakeGraph) -> AsyncIterator[httpx.AsyncClient]:
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as http_client:
        yield http_client


def parse_sse(body: str) -> list[SSEEvent]:
    """Check the wire framing (`data: <json>\\n\\n`) and return the decoded events."""
    assert body.endswith("\n\n")
    frames = body.split("\n\n")[:-1]
    events = []
    for frame in frames:
        assert frame.startswith("data: ")
        assert "\n" not in frame
        events.append(SSEEvent.model_validate_json(frame.removeprefix("data: ")))
    return events


# ----------------------------------------------------------------------------- health
async def test_health(client: httpx.AsyncClient) -> None:
    response = await client.get("/health")
    assert response.status_code == 200
    assert response.json() == {
        "status": "ok",
        "mcp_mode": "fixture",
        "prompt_version": "v2",
        "tools": TOOL_NAMES,
    }


# ----------------------------------------------------------------------------- triage
async def test_triage_returns_the_report(
    client: httpx.AsyncClient, fake_graph: FakeGraph, sample_alert: dict[str, Any]
) -> None:
    response = await client.post("/v1/triage", json=sample_alert)

    assert response.status_code == 200
    assert TriageReport.model_validate(response.json()) == make_report("inc-001")

    state, config = fake_graph.calls[0]
    assert config == {"configurable": {"thread_id": "inc-001"}}
    assert state["scenario_id"] == "inc_001_oom_checkout"
    assert state["alert_payload"]["service"] == "checkout-api"
    assert state["evidence"] == [] and state["iteration"] == 0


async def test_triage_generates_an_incident_id_when_omitted(
    client: httpx.AsyncClient, sample_alert: dict[str, Any]
) -> None:
    payload = {k: v for k, v in sample_alert.items() if k != "incident_id"}
    response = await client.post("/v1/triage", json=payload)
    assert response.status_code == 200
    incident_id = response.json()["incident_id"]
    assert incident_id.startswith("inc-") and len(incident_id) == 12


@pytest.mark.parametrize(
    "mutation",
    [
        {"severity": "catastrophic"},
        {"service": None},
        {"fired_at": "yesterday"},
        {"unexpected_field": "x"},
        {"scenario_id": None},  # required in fixture mode
    ],
)
async def test_triage_rejects_invalid_alerts(
    client: httpx.AsyncClient,
    fake_graph: FakeGraph,
    sample_alert: dict[str, Any],
    mutation: dict[str, Any],
) -> None:
    response = await client.post("/v1/triage", json={**sample_alert, **mutation})
    assert response.status_code == 422
    assert fake_graph.calls == []


async def test_triage_requires_a_body(client: httpx.AsyncClient) -> None:
    assert (await client.post("/v1/triage", json={})).status_code == 422


async def test_triage_timeout_maps_to_504(
    client: httpx.AsyncClient, fake_graph: FakeGraph, sample_alert: dict[str, Any]
) -> None:
    fake_graph.error = TimeoutError()
    response = await client.post("/v1/triage", json=sample_alert)
    assert response.status_code == 504


@pytest.mark.parametrize(
    "error",
    [
        anthropic.AnthropicError("invalid x-api-key sk-ant-secret-value"),
        McpError(ErrorData(code=-32000, message="server died: sk-ant-secret-value")),
    ],
)
async def test_upstream_errors_map_to_502_with_sanitized_detail(
    client: httpx.AsyncClient,
    fake_graph: FakeGraph,
    sample_alert: dict[str, Any],
    error: Exception,
) -> None:
    fake_graph.error = error
    response = await client.post("/v1/triage", json=sample_alert)
    assert response.status_code == 502
    assert type(error).__name__ in response.json()["detail"]
    assert "sk-ant-secret-value" not in response.text


# ----------------------------------------------------------------------------- stream
async def test_stream_frames_and_event_mapping(
    client: httpx.AsyncClient, fake_graph: FakeGraph, sample_alert: dict[str, Any]
) -> None:
    response = await client.post("/v1/triage/stream", json=sample_alert)

    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/event-stream")
    assert response.headers["cache-control"] == "no-cache"
    assert response.headers["connection"] == "keep-alive"

    events = parse_sse(response.text)
    assert [(event.event, event.node) for event in events] == [
        ("node_start", "parse_alert"),
        ("node_start", "plan_and_gather"),
        ("tool_call", "plan_and_gather"),
        ("tool_result", "plan_and_gather"),
        ("node_start", "hypothesize"),
        ("hypothesis_update", "hypothesize"),
        ("node_start", "draft_runbook"),
        ("final_report", "draft_runbook"),
    ]
    tool_call, tool_result = events[2], events[3]
    assert tool_call.data == {
        "tool": "get_service_logs",
        "args": {"service": "checkout-api", "scenario_id": "inc_001_oom_checkout"},
    }
    assert tool_result.data == {"tool": "get_service_logs", "output_preview": "x" * 300}
    assert events[5].data == {
        "confidence": 0.92,
        "failure_category": "oom_kill",
        "root_cause_hypothesis": "Unbounded cache",
        "iteration": 1,
    }
    assert TriageReport.model_validate(events[7].data) == make_report()
    assert fake_graph.calls[0][1] == {"configurable": {"thread_id": "inc-001"}}


async def test_stream_failure_emits_error_event_then_closes(
    client: httpx.AsyncClient, fake_graph: FakeGraph, sample_alert: dict[str, Any]
) -> None:
    fake_graph.events = langgraph_events()[:4]
    fake_graph.stream_error = anthropic.AnthropicError("overloaded sk-ant-secret-value")

    response = await client.post("/v1/triage/stream", json=sample_alert)

    assert response.status_code == 200
    events = parse_sse(response.text)
    assert [event.event for event in events] == ["node_start", "node_start", "error"]
    assert events[-1].data == {
        "message": "Model provider error (AnthropicError).",
        "type": "AnthropicError",
    }
    assert "sk-ant-secret-value" not in response.text


async def test_stream_rejects_invalid_alerts(
    client: httpx.AsyncClient, sample_alert: dict[str, Any]
) -> None:
    response = await client.post("/v1/triage/stream", json={**sample_alert, "severity": "bad"})
    assert response.status_code == 422


async def test_stream_over_the_real_graph(
    client: httpx.AsyncClient, sample_alert: dict[str, Any]
) -> None:
    """End to end minus Claude: real LangGraph events, real fixture tools, fake model."""
    app.state.graph = build_graph(in_process_tools(), llm=FakeClaudeLLM(confidences=[0.45, 0.88]))

    response = await client.post("/v1/triage/stream", json=sample_alert)
    events = parse_sse(response.text)

    assert [event.node for event in events if event.event == "node_start"] == [
        "parse_alert",
        "plan_and_gather",
        "hypothesize",
        "plan_and_gather",
        "hypothesize",
        "draft_runbook",
    ]
    assert [event.data["tool"] for event in events if event.event == "tool_call"] == [
        "get_service_logs",
        "get_service_metrics",
        "get_recent_commits",
    ]
    results = [event for event in events if event.event == "tool_result"]
    assert len(results) == 3
    assert all(len(event.data["output_preview"]) <= 300 for event in results)
    assert all(event.data["output_preview"].startswith("{") for event in results)

    updates = [event.data["confidence"] for event in events if event.event == "hypothesis_update"]
    assert updates == [0.45, 0.88]

    assert events[-1].event == "final_report"
    report = TriageReport.model_validate(events[-1].data)
    assert report.iterations == 2
    assert report.tools_called == [
        "get_service_logs",
        "get_service_metrics",
        "get_recent_commits",
    ]
