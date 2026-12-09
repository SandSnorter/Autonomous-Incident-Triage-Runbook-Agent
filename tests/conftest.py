"""Shared fixtures. The unit tests are fully offline: no Anthropic calls, no Docker."""

from __future__ import annotations

import json
from collections.abc import Iterator, Sequence
from pathlib import Path
from typing import Any

import pytest
from langchain_core.messages import AIMessage, BaseMessage
from langchain_core.runnables import Runnable, RunnableLambda
from langchain_core.tools import BaseTool, StructuredTool

from src.api.schemas import DraftReport, FailureCategory, HypothesisOutput, RemediationStep
from src.config import PROJECT_ROOT, get_settings
from src.mcp_server import server as mcp_server

SCENARIOS_DIR = PROJECT_ROOT / "scenarios"
RUNBOOKS_DIR = PROJECT_ROOT / "runbooks"

TEST_ENV = {
    "ANTHROPIC_API_KEY": "",
    "MCP_MODE": "fixture",
    "SCENARIOS_DIR": "scenarios",
    "RUNBOOKS_DIR": "runbooks",
    "PROMPT_VERSION": "v2",
    "MAX_INVESTIGATION_ITERATIONS": "3",
    "CONFIDENCE_THRESHOLD": "0.80",
    "REQUEST_TIMEOUT_SECONDS": "60",
}


def _clear_caches() -> None:
    get_settings.cache_clear()
    mcp_server.get_provider.cache_clear()


@pytest.fixture(autouse=True)
def test_environment(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """Pin every setting so a developer's `.env` or shell cannot change test behaviour."""
    for key, value in TEST_ENV.items():
        monkeypatch.setenv(key, value)
    monkeypatch.delenv("ACTIVE_SCENARIO_ID", raising=False)
    _clear_caches()
    yield
    _clear_caches()


@pytest.fixture
def scenario_ids() -> list[str]:
    return sorted(p.name for p in SCENARIOS_DIR.iterdir() if p.is_dir())


@pytest.fixture
def sample_alert() -> dict[str, Any]:
    alert_path = SCENARIOS_DIR / "inc_001_oom_checkout" / "alert.json"
    alert: dict[str, Any] = json.loads(alert_path.read_text(encoding="utf-8"))
    return alert


def load_scenario_file(scenario_id: str, filename: str) -> Any:
    path: Path = SCENARIOS_DIR / scenario_id / filename
    return json.loads(path.read_text(encoding="utf-8"))


# --------------------------------------------------------------------------- fakes
def in_process_tools() -> list[BaseTool]:
    """The four MCP tool functions wrapped as LangChain tools, without a subprocess."""
    return [
        StructuredTool.from_function(
            coroutine=function,
            name=function.__name__,
            description=(function.__doc__ or function.__name__).strip(),
        )
        for function in (
            mcp_server.get_service_logs,
            mcp_server.get_service_metrics,
            mcp_server.get_recent_commits,
            mcp_server.get_runbook_snippet,
        )
    ]


def tool_call(name: str, call_id: str, **args: Any) -> dict[str, Any]:
    return {"name": name, "args": args, "id": call_id, "type": "tool_call"}


DEFAULT_TOOL_PLANS: list[list[dict[str, Any]]] = [
    # Iteration 1 deliberately omits scenario_id: the node has to inject it.
    [
        tool_call("get_service_logs", "call_logs", service="checkout-api"),
        tool_call("get_service_metrics", "call_metrics", service="checkout-api"),
    ],
    [tool_call("get_recent_commits", "call_commits", service="checkout-api", limit=3)],
    [tool_call("get_runbook_snippet", "call_runbook", symptom_keyword="OOMKilled")],
]
PLAN_USAGE = {"input_tokens": 1000, "output_tokens": 50, "total_tokens": 1050}
HYPOTHESIS_USAGE = {"input_tokens": 2000, "output_tokens": 100, "total_tokens": 2100}
DRAFT_USAGE = {"input_tokens": 3000, "output_tokens": 400, "total_tokens": 3400}
MISSING_INFO_QUESTION = "Do the recent commits explain the memory growth?"


class FakeClaudeLLM:
    """Deterministic stand-in for ChatAnthropic.

    `confidences[i]` is the confidence returned by the i-th hypothesis (the last value
    repeats), and `tool_plans[i]` the tool calls requested by the i-th planning step.
    """

    def __init__(
        self,
        confidences: Sequence[float],
        tool_plans: Sequence[Sequence[dict[str, Any]]] | None = None,
        category: FailureCategory = "oom_kill",
        unparseable_hypotheses: int = 0,
        unparseable_draft: bool = False,
    ) -> None:
        self.confidences = list(confidences)
        self.tool_plans = [list(plan) for plan in (tool_plans or DEFAULT_TOOL_PLANS)]
        self.category = category
        self.unparseable_hypotheses = unparseable_hypotheses
        self.unparseable_draft = unparseable_draft
        self.bound_tool_names: list[str] = []
        self.planner_inputs: list[str] = []
        self.hypothesis_inputs: list[str] = []
        self.draft_inputs: list[str] = []
        self.system_prompts: list[str] = []

    def _record(self, messages: Sequence[BaseMessage], bucket: list[str]) -> int:
        self.system_prompts.append(str(messages[0].content))
        bucket.append(str(messages[-1].content))
        return len(bucket) - 1

    def bind_tools(self, tools: Sequence[Any], **kwargs: Any) -> Runnable[Any, Any]:
        self.bound_tool_names = [tool.name for tool in tools]
        return RunnableLambda(self._plan)

    def with_structured_output(
        self, schema: Any, *, include_raw: bool = False, **kwargs: Any
    ) -> Runnable[Any, Any]:
        assert include_raw, "the graph needs the raw message for token usage"
        if schema is HypothesisOutput:
            return RunnableLambda(self._hypothesize)
        if schema is DraftReport:
            return RunnableLambda(self._draft)
        raise AssertionError(f"unexpected structured output schema: {schema}")

    async def _plan(self, messages: Sequence[BaseMessage]) -> AIMessage:
        index = self._record(messages, self.planner_inputs)
        plan = self.tool_plans[min(index, len(self.tool_plans) - 1)]
        return AIMessage(content="", tool_calls=plan, usage_metadata=PLAN_USAGE)

    async def _hypothesize(self, messages: Sequence[BaseMessage]) -> dict[str, Any]:
        index = self._record(messages, self.hypothesis_inputs)
        raw = AIMessage(content="", usage_metadata=HYPOTHESIS_USAGE)
        if index < self.unparseable_hypotheses:
            return {"raw": raw, "parsed": None, "parsing_error": ValueError("bad json")}
        confidence = self.confidences[min(index, len(self.confidences) - 1)]
        parsed = HypothesisOutput(
            root_cause_hypothesis="Unbounded price cache exhausts the 512MB memory limit.",
            failure_category=self.category,
            confidence=confidence,
            supporting_evidence=["OOMKilled=true exit_code=137", "memory_mb 509 of 512"],
            missing_info=[] if confidence >= 0.8 else [MISSING_INFO_QUESTION],
        )
        return {"raw": raw, "parsed": parsed, "parsing_error": None}

    async def _draft(self, messages: Sequence[BaseMessage]) -> dict[str, Any]:
        self._record(messages, self.draft_inputs)
        raw = AIMessage(content="", usage_metadata=DRAFT_USAGE)
        if self.unparseable_draft:
            return {"raw": raw, "parsed": None, "parsing_error": ValueError("bad json")}
        parsed = DraftReport(
            # Deliberately inconsistent with the category for false alarms: the node
            # derives is_false_alarm from failure_category.
            is_false_alarm=False,
            failure_category=self.category,
            root_cause="Unbounded price cache from commit a1b2c3d exhausted the 512MB limit.",
            confidence=self.confidences[-1],
            evidence_citations=["exit_code=137", "memory_mb=509/512", "commit a1b2c3d"],
            remediation_steps=[
                RemediationStep(
                    step_number=1,
                    action="Roll back the deploy that introduced the cache.",
                    command="kubectl rollout undo deployment/checkout-api",
                    verification="Memory usage stays flat below 300MB.",
                )
            ],
            rollback_command="kubectl rollout undo deployment/checkout-api",
        )
        return {"raw": raw, "parsed": parsed, "parsing_error": None}
