"""Data contracts shared by the API, the agent graph, the MCP layer and the eval harness."""

from __future__ import annotations

from datetime import datetime
from typing import Any, Literal
from uuid import uuid4

from pydantic import BaseModel, ConfigDict, Field

FailureCategory = Literal[
    "oom_kill",
    "bad_config_deploy",
    "db_connection_pool",
    "upstream_timeout",
    "false_alarm",
    "unknown",
]


class StrictModel(BaseModel):
    """Base model: unknown fields are rejected instead of silently dropped."""

    model_config = ConfigDict(extra="forbid")


def _new_incident_id() -> str:
    return f"inc-{uuid4().hex[:8]}"


class AlertWebhook(StrictModel):
    incident_id: str = Field(default_factory=_new_incident_id, min_length=1)
    alert_name: str = Field(min_length=1, examples=["HighErrorRate", "ContainerOOMKilled"])
    service: str = Field(min_length=1, examples=["checkout-api"])
    severity: Literal["critical", "warning", "info"]
    summary: str
    fired_at: datetime
    labels: dict[str, str] = Field(default_factory=dict)
    scenario_id: str | None = Field(
        default=None,
        description="Required when MCP_MODE=fixture; ignored in live mode.",
    )


class EvidenceItem(StrictModel):
    tool_name: str
    tool_args: dict[str, Any]
    output: str
    iteration: int


class HypothesisOutput(StrictModel):
    """Structured output of the `hypothesize` node."""

    root_cause_hypothesis: str = Field(
        description="Most likely root cause, stated concretely and backed by the evidence."
    )
    failure_category: FailureCategory
    confidence: float = Field(ge=0.0, le=1.0, description="Calibrated confidence, 0.0 to 1.0.")
    supporting_evidence: list[str] = Field(
        description="Specific log lines, metric values or commit hashes backing the hypothesis."
    )
    missing_info: list[str] = Field(
        description=(
            "Exact questions the next investigation iteration must answer. "
            "Empty list if confidence >= 0.80."
        )
    )


class RemediationStep(StrictModel):
    step_number: int
    action: str
    command: str | None = Field(
        default=None,
        description=(
            "Optional shell command. Must be read-only or an explicitly safe rollback/restart; "
            "never destructive."
        ),
    )
    verification: str = Field(description="How to confirm this step worked.")


class TokenUsage(StrictModel):
    input_tokens: int = 0
    output_tokens: int = 0
    estimated_cost_usd: float = 0.0


class DraftReport(StrictModel):
    """The model-generated part of a triage report.

    Run metadata (ids, tool list, iterations, usage, latency) is added by the service when
    the final `TriageReport` is assembled.
    """

    is_false_alarm: bool
    failure_category: FailureCategory
    root_cause: str
    confidence: float = Field(ge=0.0, le=1.0)
    evidence_citations: list[str] = Field(
        description="Timestamps, log lines, metric values or commit hashes backing root_cause."
    )
    remediation_steps: list[RemediationStep]
    rollback_command: str | None = None


class TriageReport(DraftReport):
    """Final output of `draft_runbook` and `POST /v1/triage`."""

    incident_id: str
    service: str
    tools_called: list[str]
    iterations: int
    token_usage: TokenUsage
    latency_ms: int


class SSEEvent(StrictModel):
    event: Literal[
        "node_start", "tool_call", "tool_result", "hypothesis_update", "final_report", "error"
    ]
    node: str | None = None
    data: dict[str, Any]
    timestamp: datetime
