"""Graph tests with an injected FakeClaudeLLM: routing, state handling, prompts, LLM helpers."""

from __future__ import annotations

import json
from typing import Any

import pytest

from src.agent.graph import build_graph, reset_thread, thread_config
from src.agent.llm import build_llm, extract_token_usage, pricing_for
from src.agent.nodes import should_continue
from src.agent.state import AgentState, build_initial_state
from src.api.schemas import AlertWebhook, TokenUsage, TriageReport
from src.config import get_settings
from src.prompts.loader import load_prompt
from tests.conftest import (
    DEFAULT_TOOL_PLANS,
    MISSING_INFO_QUESTION,
    FakeClaudeLLM,
    in_process_tools,
    tool_call,
)

SCENARIO_ID = "inc_001_oom_checkout"


async def run_triage(llm: FakeClaudeLLM, alert_payload: dict[str, Any]) -> dict[str, Any]:
    alert = AlertWebhook.model_validate(alert_payload)
    graph = build_graph(in_process_tools(), llm=llm)
    final_state: dict[str, Any] = await graph.ainvoke(
        build_initial_state(alert), thread_config(alert.incident_id)
    )
    return final_state


def report_of(state: dict[str, Any]) -> TriageReport:
    report = state["final_report"]
    assert isinstance(report, TriageReport)
    return report


# ---------------------------------------------------------------------------- routing
async def test_high_confidence_goes_straight_to_draft_runbook(
    sample_alert: dict[str, Any],
) -> None:
    llm = FakeClaudeLLM(confidences=[0.92])
    report = report_of(await run_triage(llm, sample_alert))

    assert report.iterations == 1
    assert (len(llm.planner_inputs), len(llm.hypothesis_inputs), len(llm.draft_inputs)) == (1, 1, 1)
    assert report.tools_called == ["get_service_logs", "get_service_metrics"]
    assert report.incident_id == "inc-001"
    assert report.service == "checkout-api"
    assert report.failure_category == "oom_kill"
    assert report.is_false_alarm is False
    assert report.confidence == 0.92
    assert report.latency_ms >= 0
    # One planning, one hypothesis and one drafting call, priced as claude-sonnet-4-6.
    assert report.token_usage == TokenUsage(
        input_tokens=6000, output_tokens=550, estimated_cost_usd=0.02625
    )


async def test_low_then_high_confidence_loops_back_once(sample_alert: dict[str, Any]) -> None:
    llm = FakeClaudeLLM(confidences=[0.45, 0.88])
    state = await run_triage(llm, sample_alert)
    report = report_of(state)

    assert report.iterations == 2
    assert (len(llm.planner_inputs), len(llm.hypothesis_inputs), len(llm.draft_inputs)) == (2, 2, 1)
    assert report.tools_called == [
        "get_service_logs",
        "get_service_metrics",
        "get_recent_commits",
    ]
    assert [item.iteration for item in state["evidence"]] == [1, 1, 2]
    # The second planning step sees the open question and what was already gathered.
    second_plan = llm.planner_inputs[1]
    assert MISSING_INFO_QUESTION in second_plan
    assert "## iteration\n2 of 3" in second_plan
    assert "get_service_logs(" in second_plan
    assert MISSING_INFO_QUESTION not in llm.planner_inputs[0]


async def test_always_low_confidence_stops_at_max_iterations(
    sample_alert: dict[str, Any],
) -> None:
    llm = FakeClaudeLLM(confidences=[0.30])
    report = report_of(await run_triage(llm, sample_alert))

    assert get_settings().max_investigation_iterations == 3
    assert report.iterations == 3
    assert (len(llm.planner_inputs), len(llm.hypothesis_inputs), len(llm.draft_inputs)) == (3, 3, 1)
    assert report.confidence == 0.30
    assert len(report.tools_called) == 4
    assert report.remediation_steps
    assert "(final iteration)" in llm.hypothesis_inputs[2]


def _state(confidence: float, iteration: int) -> AgentState:
    alert = AlertWebhook.model_validate(
        {
            "alert_name": "HighErrorRate",
            "service": "checkout-api",
            "severity": "critical",
            "summary": "s",
            "fired_at": "2026-11-17T14:32:00Z",
            "scenario_id": SCENARIO_ID,
        }
    )
    state = build_initial_state(alert)
    state["confidence"] = confidence
    state["iteration"] = iteration
    return state


@pytest.mark.parametrize(
    ("confidence", "iteration", "expected"),
    [
        (0.79, 1, "plan_and_gather"),
        (0.80, 1, "draft_runbook"),
        (0.95, 1, "draft_runbook"),
        (0.10, 2, "plan_and_gather"),
        (0.10, 3, "draft_runbook"),
    ],
)
def test_should_continue(confidence: float, iteration: int, expected: str) -> None:
    assert should_continue(_state(confidence, iteration)) == expected


def test_should_continue_honours_configured_limits(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("MAX_INVESTIGATION_ITERATIONS", "1")
    monkeypatch.setenv("CONFIDENCE_THRESHOLD", "0.5")
    get_settings.cache_clear()
    assert should_continue(_state(0.10, 1)) == "draft_runbook"
    assert should_continue(_state(0.49, 0)) == "plan_and_gather"
    assert should_continue(_state(0.50, 0)) == "draft_runbook"


# ------------------------------------------------------------------- node behaviour
async def test_tools_run_against_fixture_data_with_scenario_id_injected(
    sample_alert: dict[str, Any],
) -> None:
    llm = FakeClaudeLLM(confidences=[0.92])
    state = await run_triage(llm, sample_alert)

    assert llm.bound_tool_names == [
        "get_service_logs",
        "get_service_metrics",
        "get_recent_commits",
        "get_runbook_snippet",
    ]
    logs, metrics = state["evidence"]
    assert logs.tool_args == {"service": "checkout-api", "scenario_id": SCENARIO_ID}
    assert metrics.tool_args["scenario_id"] == SCENARIO_ID
    assert "exit_code=137" in logs.output
    assert json.loads(metrics.output)["current"]["memory_limit_mb"] == 512
    # The hypothesis step is shown the real evidence.
    assert "exit_code=137" in llm.hypothesis_inputs[0]
    assert f"## scenario_id\n{SCENARIO_ID}" in llm.planner_inputs[0]


async def test_unknown_tool_and_bad_arguments_become_error_evidence(
    sample_alert: dict[str, Any],
) -> None:
    plans = [
        [
            tool_call("restart_service", "call_1", service="checkout-api"),
            tool_call("get_service_logs", "call_2", service="checkout-api", lines="many"),
        ]
    ]
    state = await run_triage(FakeClaudeLLM(confidences=[0.92], tool_plans=plans), sample_alert)

    unknown, bad_args = state["evidence"]
    assert "Unknown tool 'restart_service'" in json.loads(unknown.output)["error"]
    assert "error" in json.loads(bad_args.output)
    assert report_of(state).tools_called == ["restart_service", "get_service_logs"]


async def test_no_tool_calls_still_produces_a_report(sample_alert: dict[str, Any]) -> None:
    state = await run_triage(FakeClaudeLLM(confidences=[0.92], tool_plans=[[]]), sample_alert)
    assert state["evidence"] == []
    assert report_of(state).tools_called == []


async def test_unparseable_hypothesis_triggers_another_iteration(
    sample_alert: dict[str, Any],
) -> None:
    llm = FakeClaudeLLM(confidences=[0.92], unparseable_hypotheses=1)
    report = report_of(await run_triage(llm, sample_alert))
    assert report.iterations == 2
    assert report.token_usage.input_tokens == 2 * 1000 + 2 * 2000 + 3000


async def test_unparseable_draft_falls_back_to_the_hypothesis(
    sample_alert: dict[str, Any],
) -> None:
    llm = FakeClaudeLLM(confidences=[0.92], unparseable_draft=True)
    report = report_of(await run_triage(llm, sample_alert))
    assert report.failure_category == "oom_kill"
    assert "Unbounded price cache" in report.root_cause
    assert report.rollback_command is None
    assert [step.command for step in report.remediation_steps] == [None]


async def test_is_false_alarm_is_derived_from_the_category(sample_alert: dict[str, Any]) -> None:
    llm = FakeClaudeLLM(confidences=[0.92], category="false_alarm")
    report = report_of(await run_triage(llm, sample_alert))
    assert report.failure_category == "false_alarm"
    assert report.is_false_alarm is True


async def test_retriaging_an_incident_after_reset_starts_clean(
    sample_alert: dict[str, Any],
) -> None:
    alert = AlertWebhook.model_validate(sample_alert)
    # A single plan repeats, so both runs request the same two tools.
    llm = FakeClaudeLLM(confidences=[0.92], tool_plans=DEFAULT_TOOL_PLANS[:1])
    graph = build_graph(in_process_tools(), llm=llm)
    config = thread_config(alert.incident_id)

    first = await graph.ainvoke(build_initial_state(alert), config)
    await reset_thread(graph, alert.incident_id)
    second = await graph.ainvoke(build_initial_state(alert), config)

    assert len(first["evidence"]) == len(second["evidence"]) == 2
    assert report_of(second).tools_called == ["get_service_logs", "get_service_metrics"]


async def test_fixture_mode_requires_a_scenario_id(sample_alert: dict[str, Any]) -> None:
    payload = {**sample_alert, "scenario_id": None}
    with pytest.raises(ValueError, match="scenario_id is required"):
        await run_triage(FakeClaudeLLM(confidences=[0.92]), payload)


# ---------------------------------------------------------------------------- prompts
@pytest.mark.parametrize("version", ["v1", "v2"])
@pytest.mark.parametrize("name", ["plan_and_gather", "hypothesize", "draft_runbook"])
def test_every_prompt_exists_in_both_versions(name: Any, version: str) -> None:
    assert len(load_prompt(name, version)) > 50


def test_prompt_version_defaults_to_settings(monkeypatch: pytest.MonkeyPatch) -> None:
    assert load_prompt("hypothesize") == load_prompt("hypothesize", "v2")
    monkeypatch.setenv("PROMPT_VERSION", "v1")
    get_settings.cache_clear()
    assert load_prompt("hypothesize") == load_prompt("hypothesize", "v1")


def test_missing_prompt_raises_file_not_found() -> None:
    with pytest.raises(FileNotFoundError):
        load_prompt("hypothesize", "v99")


def test_v2_adds_the_guardrails_v1_leaves_out() -> None:
    assert "rm -rf" in load_prompt("draft_runbook", "v2")
    assert "rm -rf" not in load_prompt("draft_runbook", "v1")
    assert "false_alarm" in load_prompt("hypothesize", "v2")
    assert "false" not in load_prompt("hypothesize", "v1").lower()
    assert "scenario_id" in load_prompt("plan_and_gather", "v2")


async def test_nodes_send_the_configured_prompt_version(
    sample_alert: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PROMPT_VERSION", "v1")
    get_settings.cache_clear()
    llm = FakeClaudeLLM(confidences=[0.92])
    await run_triage(llm, sample_alert)
    assert llm.system_prompts == [
        load_prompt("plan_and_gather", "v1"),
        load_prompt("hypothesize", "v1"),
        load_prompt("draft_runbook", "v1"),
    ]


# ------------------------------------------------------------------------ LLM helpers
def test_pricing_defaults_and_known_models() -> None:
    assert pricing_for("claude-sonnet-4-6") == (3.00, 15.00)
    assert pricing_for("claude-haiku-4-5-20251001") == (1.00, 5.00)
    assert pricing_for("claude-sonnet-5-5") == (2.00, 10.00)
    assert pricing_for("claude-haiku-5-5") == (0.10, 0.50)
    assert pricing_for("some-future-haiku") == (1.00, 5.00)
    assert pricing_for("some-future-model") == (3.00, 15.00)


def test_extract_token_usage_adds_to_running_totals() -> None:
    class Response:
        usage_metadata = {"input_tokens": 1_000_000, "output_tokens": 100_000}

    first = extract_token_usage(Response(), model="claude-sonnet-4-6")
    assert first == TokenUsage(
        input_tokens=1_000_000, output_tokens=100_000, estimated_cost_usd=4.5
    )
    second = extract_token_usage(Response(), first, model="claude-haiku-4-5-20251001")
    assert second.input_tokens == 2_000_000
    assert second.estimated_cost_usd == 6.0
    assert extract_token_usage(None, second) == second


def test_build_llm_reads_models_from_settings(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test-key")
    get_settings.cache_clear()

    default = build_llm()
    assert default.model == "claude-sonnet-4-6"
    assert default.temperature == 0
    assert default.max_tokens == 2048

    monkeypatch.setenv("CLAUDE_AGENT_MODEL", "claude-sonnet-5-5")
    get_settings.cache_clear()
    newer = build_llm()
    assert newer.model == "claude-sonnet-5-5"
    # This family rejects a non-default temperature and thinks within max_tokens.
    assert newer.temperature is None
    assert newer.max_tokens == 8192
