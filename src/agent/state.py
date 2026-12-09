"""Graph state shared by every node."""

import operator
from typing import Annotated, Any, TypedDict

from src.api.schemas import AlertWebhook, EvidenceItem, HypothesisOutput, TokenUsage, TriageReport


class AgentState(TypedDict):
    incident_id: str
    scenario_id: str | None
    alert_payload: dict[str, Any]
    service_name: str
    evidence: Annotated[list[EvidenceItem], operator.add]
    tools_called: Annotated[list[str], operator.add]
    latest_hypothesis: HypothesisOutput | None
    confidence: float
    iteration: int
    token_usage: TokenUsage
    started_at_ms: int
    final_report: TriageReport | None


def build_initial_state(alert: AlertWebhook) -> AgentState:
    """The graph input for one alert. `parse_alert` validates and normalises it."""
    return AgentState(
        incident_id=alert.incident_id,
        scenario_id=alert.scenario_id,
        alert_payload=alert.model_dump(mode="json"),
        service_name=alert.service,
        evidence=[],
        tools_called=[],
        latest_hypothesis=None,
        confidence=0.0,
        iteration=0,
        token_usage=TokenUsage(),
        started_at_ms=0,
        final_report=None,
    )
