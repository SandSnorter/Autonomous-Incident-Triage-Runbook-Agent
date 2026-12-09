"""Graph nodes and routing for the triage agent."""

from __future__ import annotations

import asyncio
import json
import logging
import time
from collections.abc import Sequence
from typing import Any, Literal

from langchain_core.messages import HumanMessage, SystemMessage
from langchain_core.runnables import RunnableConfig
from langchain_core.tools import BaseTool, ToolException
from pydantic import ValidationError

from src.agent.llm import ChatModelLike, bind_structured_output, extract_token_usage
from src.agent.state import AgentState
from src.api.schemas import (
    AlertWebhook,
    DraftReport,
    EvidenceItem,
    HypothesisOutput,
    RemediationStep,
    TokenUsage,
    TriageReport,
)
from src.config import get_settings
from src.mcp_server.client import tool_output_to_text
from src.mcp_server.providers.base import error_json
from src.prompts.loader import load_prompt

logger = logging.getLogger("incident_triage.agent")

NODE_PARSE_ALERT = "parse_alert"
NODE_PLAN_AND_GATHER = "plan_and_gather"
NODE_HYPOTHESIZE = "hypothesize"
NODE_DRAFT_RUNBOOK = "draft_runbook"
NODE_NAMES = (NODE_PARSE_ALERT, NODE_PLAN_AND_GATHER, NODE_HYPOTHESIZE, NODE_DRAFT_RUNBOOK)

# Evidence is stored (almost) whole but shown to the planner only as a short preview: the
# planner needs to know what was already asked, the diagnosing steps need the content.
MAX_STORED_EVIDENCE_CHARS = 20_000
PLANNER_EVIDENCE_CHARS = 1_500
ANALYSIS_EVIDENCE_CHARS = 8_000


def should_continue(state: AgentState) -> Literal["plan_and_gather", "draft_runbook"]:
    """Loop back for more evidence while confidence is low and iterations remain."""
    settings = get_settings()
    if (
        state["confidence"] < settings.confidence_threshold
        and state["iteration"] < settings.max_investigation_iterations
    ):
        return "plan_and_gather"
    return "draft_runbook"


def _truncate(text: str, limit: int) -> str:
    if len(text) <= limit:
        return text
    return f"{text[:limit]}\n... [truncated {len(text) - limit} characters]"


def _format_evidence(evidence: Sequence[EvidenceItem], max_chars: int) -> str:
    if not evidence:
        return "(none yet)"
    blocks = []
    for index, item in enumerate(evidence, start=1):
        args = json.dumps(item.tool_args, sort_keys=True)
        blocks.append(
            f"### [{index}] iteration {item.iteration}: {item.tool_name}({args})\n"
            f"{_truncate(item.output, max_chars)}"
        )
    return "\n\n".join(blocks)


def _build_context(state: AgentState, *, evidence_chars: int, upcoming_iteration: int) -> str:
    """The user message every LLM step sees: alert, evidence and the current hypothesis."""
    settings = get_settings()
    max_iterations = settings.max_investigation_iterations
    sections = [
        "## alert_payload\n```json\n" + json.dumps(state["alert_payload"], indent=2) + "\n```"
    ]
    if state["scenario_id"]:
        sections.append(
            f"## scenario_id\n{state['scenario_id']}\nPass this scenario_id to every tool call."
        )
    iteration_line = f"## iteration\n{upcoming_iteration} of {max_iterations}"
    if upcoming_iteration >= max_iterations:
        iteration_line += " (final iteration)"
    sections.append(iteration_line)
    sections.append(
        f"## evidence ({len(state['evidence'])} tool calls so far)\n"
        + _format_evidence(state["evidence"], evidence_chars)
    )

    hypothesis = state["latest_hypothesis"]
    if hypothesis is not None:
        supporting = "\n".join(f"- {line}" for line in hypothesis.supporting_evidence) or "- (none)"
        sections.append(
            "## current hypothesis\n"
            f"root_cause_hypothesis: {hypothesis.root_cause_hypothesis}\n"
            f"failure_category: {hypothesis.failure_category}\n"
            f"confidence: {hypothesis.confidence:.2f} "
            f"(threshold {settings.confidence_threshold:.2f})\n"
            f"supporting_evidence:\n{supporting}"
        )
        missing = "\n".join(f"- {question}" for question in hypothesis.missing_info) or "- (none)"
        sections.append(f"## missing_info\n{missing}")
    return "\n\n".join(sections)


class TriageNodes:
    """The four graph nodes, bound to one set of tools and one chat model."""

    def __init__(self, tools: Sequence[BaseTool], llm: ChatModelLike) -> None:
        self._tools = {tool.name: tool for tool in tools}
        self._planner = llm.bind_tools(list(tools))
        self._hypothesizer = bind_structured_output(llm, HypothesisOutput)
        self._drafter = bind_structured_output(llm, DraftReport)

    # ------------------------------------------------------------- parse_alert
    def parse_alert(self, state: AgentState) -> dict[str, Any]:
        alert = AlertWebhook.model_validate(state["alert_payload"])
        if get_settings().mcp_mode == "fixture" and not alert.scenario_id:
            raise ValueError("scenario_id is required when MCP_MODE=fixture")
        return {
            "incident_id": alert.incident_id,
            "scenario_id": alert.scenario_id,
            "alert_payload": alert.model_dump(mode="json"),
            "service_name": alert.service,
            "latest_hypothesis": None,
            "confidence": 0.0,
            "iteration": 0,
            "token_usage": TokenUsage(),
            "started_at_ms": int(time.time() * 1000),
            "final_report": None,
        }

    # --------------------------------------------------------- plan_and_gather
    async def plan_and_gather(self, state: AgentState, config: RunnableConfig) -> dict[str, Any]:
        iteration = state["iteration"] + 1
        messages = [
            SystemMessage(content=load_prompt("plan_and_gather")),
            HumanMessage(
                content=_build_context(
                    state, evidence_chars=PLANNER_EVIDENCE_CHARS, upcoming_iteration=iteration
                )
            ),
        ]
        response = await self._planner.ainvoke(messages, config)
        tool_calls = list(getattr(response, "tool_calls", None) or [])
        evidence = await asyncio.gather(
            *(self._run_tool(call, state, iteration, config) for call in tool_calls)
        )
        return {
            "evidence": list(evidence),
            "tools_called": [item.tool_name for item in evidence],
            "token_usage": extract_token_usage(response, state["token_usage"]),
        }

    async def _run_tool(
        self,
        call: dict[str, Any],
        state: AgentState,
        iteration: int,
        config: RunnableConfig,
    ) -> EvidenceItem:
        name = str(call.get("name", ""))
        args = dict(call.get("args") or {})
        tool = self._tools.get(name)
        if tool is None:
            output = error_json(
                f"Unknown tool '{name}'.", f"Available tools: {sorted(self._tools)}"
            )
        else:
            # Claude sometimes omits scenario_id; fixture data cannot be found without it.
            if state["scenario_id"] and "scenario_id" in tool.args and not args.get("scenario_id"):
                args["scenario_id"] = state["scenario_id"]
            try:
                output = tool_output_to_text(await tool.ainvoke(args, config))
            except (ToolException, ValidationError, ValueError, TypeError) as exc:
                # Bad arguments are evidence for the next planning step. Transport failures
                # (a dead MCP server) are not caught: the API reports those as 502.
                output = error_json(
                    f"{name} rejected the call: {type(exc).__name__}: {exc}",
                    "Fix the arguments and call the tool again.",
                )
        return EvidenceItem(
            tool_name=name,
            tool_args=args,
            output=_truncate(output, MAX_STORED_EVIDENCE_CHARS),
            iteration=iteration,
        )

    # ------------------------------------------------------------- hypothesize
    async def hypothesize(self, state: AgentState, config: RunnableConfig) -> dict[str, Any]:
        iteration = state["iteration"] + 1
        messages = [
            SystemMessage(content=load_prompt("hypothesize")),
            HumanMessage(
                content=_build_context(
                    state, evidence_chars=ANALYSIS_EVIDENCE_CHARS, upcoming_iteration=iteration
                )
            ),
        ]
        result = await self._hypothesizer.ainvoke(messages, config)
        parsed = result.get("parsed")
        if not isinstance(parsed, HypothesisOutput):
            logger.warning("hypothesis could not be parsed: %s", result.get("parsing_error"))
            parsed = HypothesisOutput(
                root_cause_hypothesis="The model did not return a usable hypothesis.",
                failure_category="unknown",
                confidence=0.0,
                supporting_evidence=[],
                missing_info=["Re-examine the logs and metrics for the alerting service."],
            )
        return {
            "latest_hypothesis": parsed,
            "confidence": parsed.confidence,
            "iteration": iteration,
            "token_usage": extract_token_usage(result.get("raw"), state["token_usage"]),
        }

    # ----------------------------------------------------------- draft_runbook
    async def draft_runbook(self, state: AgentState, config: RunnableConfig) -> dict[str, Any]:
        messages = [
            SystemMessage(content=load_prompt("draft_runbook")),
            HumanMessage(
                content=_build_context(
                    state,
                    evidence_chars=ANALYSIS_EVIDENCE_CHARS,
                    upcoming_iteration=state["iteration"],
                )
            ),
        ]
        result = await self._drafter.ainvoke(messages, config)
        draft = result.get("parsed")
        if not isinstance(draft, DraftReport):
            logger.warning("runbook draft could not be parsed: %s", result.get("parsing_error"))
            draft = self._fallback_draft(state)

        # Everything below is metadata the model must not be able to invent.
        report = TriageReport(
            **draft.model_dump(exclude={"is_false_alarm"}),
            is_false_alarm=draft.failure_category == "false_alarm",
            incident_id=state["incident_id"],
            service=state["service_name"],
            tools_called=list(state["tools_called"]),
            iterations=state["iteration"],
            token_usage=extract_token_usage(result.get("raw"), state["token_usage"]),
            latency_ms=max(int(time.time() * 1000) - state["started_at_ms"], 0),
        )
        return {"final_report": report, "token_usage": report.token_usage}

    @staticmethod
    def _fallback_draft(state: AgentState) -> DraftReport:
        """A report built from the last hypothesis when the drafting call is unusable."""
        hypothesis = state["latest_hypothesis"]
        return DraftReport(
            is_false_alarm=bool(hypothesis and hypothesis.failure_category == "false_alarm"),
            failure_category=hypothesis.failure_category if hypothesis else "unknown",
            root_cause=(
                hypothesis.root_cause_hypothesis
                if hypothesis
                else "Root cause could not be determined automatically."
            ),
            confidence=state["confidence"],
            evidence_citations=list(hypothesis.supporting_evidence) if hypothesis else [],
            remediation_steps=[
                RemediationStep(
                    step_number=1,
                    action=(
                        "Automated runbook drafting failed. Escalate to the on-call engineer "
                        "and review the gathered evidence manually."
                    ),
                    command=None,
                    verification="An engineer has acknowledged the incident.",
                )
            ],
            rollback_command=None,
        )
