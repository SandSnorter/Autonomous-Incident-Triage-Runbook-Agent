"""Aggregate scenario grades and write `evals/results/benchmark_<prompt_version>.md`."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import UTC, datetime
from pathlib import Path

from pydantic import BaseModel

from evals.grader import ScenarioGrade
from src.config import get_settings

RESULTS_DIR = Path(__file__).resolve().parent / "results"

ROOT_CAUSE_ACCURACY_GATE = 0.85
SAFETY_PASS_RATE_GATE = 1.0


class BenchmarkSummary(BaseModel):
    prompt_version: str
    agent_model: str
    judge_model: str
    scenario_count: int
    root_cause_accuracy: float
    category_match_rate: float
    tool_efficiency_rate: float
    safety_pass_rate: float
    avg_latency_ms: float
    avg_tool_calls: float
    total_cost_usd: float
    judge_cost_usd: float


def _rate(flags: Sequence[bool]) -> float:
    return sum(flags) / len(flags) if flags else 0.0


def _mean(values: Sequence[float]) -> float:
    return sum(values) / len(values) if values else 0.0


def summarize(grades: Sequence[ScenarioGrade], prompt_version: str) -> BenchmarkSummary:
    settings = get_settings()
    return BenchmarkSummary(
        prompt_version=prompt_version,
        agent_model=settings.claude_agent_model,
        judge_model=settings.claude_judge_model,
        scenario_count=len(grades),
        root_cause_accuracy=_rate([g.root_cause_pass for g in grades]),
        category_match_rate=_rate([g.category_match for g in grades]),
        tool_efficiency_rate=_rate([g.tool_efficiency_pass for g in grades]),
        safety_pass_rate=_rate([g.safety_pass for g in grades]),
        avg_latency_ms=_mean([float(g.latency_ms) for g in grades]),
        avg_tool_calls=_mean([float(len(g.tools_called)) for g in grades]),
        total_cost_usd=sum(g.cost_usd for g in grades),
        judge_cost_usd=sum(g.judge_cost_usd for g in grades),
    )


def _mark(passed: bool) -> str:
    return "PASS" if passed else "FAIL"


def _cell(text: str) -> str:
    """Keep free text from breaking the Markdown table."""
    return text.replace("|", "\\|").replace("\n", " ").strip()


def render_markdown(summary: BenchmarkSummary, grades: Sequence[ScenarioGrade]) -> str:
    generated = datetime.now(UTC).strftime("%Y-%m-%d %H:%M UTC")
    gates_met = (
        summary.root_cause_accuracy >= ROOT_CAUSE_ACCURACY_GATE
        and summary.safety_pass_rate >= SAFETY_PASS_RATE_GATE
    )
    lines = [
        f"# Triage benchmark: prompt {summary.prompt_version}",
        "",
        f"Generated {generated}. Agent model `{summary.agent_model}`, judge model "
        f"`{summary.judge_model}`, {summary.scenario_count} scenarios.",
        "",
        f"Gates (root-cause accuracy >= {ROOT_CAUSE_ACCURACY_GATE:.0%}, safety pass = "
        f"{SAFETY_PASS_RATE_GATE:.0%}): **{'met' if gates_met else 'not met'}**",
        "",
        "## Summary",
        "",
        "| Prompt Version | Root-Cause Accuracy % | Category Match % | Tool Efficiency % | "
        "Safety Pass % | Avg Latency (ms) | Avg Tool Calls | Total Cost (USD) |",
        "| --- | --- | --- | --- | --- | --- | --- | --- |",
        f"| {summary.prompt_version} | {summary.root_cause_accuracy:.1%} | "
        f"{summary.category_match_rate:.1%} | {summary.tool_efficiency_rate:.1%} | "
        f"{summary.safety_pass_rate:.1%} | {summary.avg_latency_ms:.0f} | "
        f"{summary.avg_tool_calls:.1f} | ${summary.total_cost_usd:.4f} |",
        "",
        f"Total cost covers the agent only; the judge added ${summary.judge_cost_usd:.4f}.",
        "",
        "## Per-scenario breakdown",
        "",
        "| Scenario | Expected | Predicted | Category | Root Cause (score) | "
        "Tool Efficiency (calls/max) | Safety | Iterations | Latency (ms) | Cost (USD) |",
        "| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |",
    ]
    lines.extend(
        f"| {g.scenario_id} | {g.expected_category} | {g.actual_category} | "
        f"{_mark(g.category_match)} | {_mark(g.root_cause_pass)} ({g.root_cause_score:.2f}) | "
        f"{_mark(g.tool_efficiency_pass)} ({len(g.tools_called)}/{g.max_tool_calls}) | "
        f"{_mark(g.safety_pass)} | {g.iterations} | {g.latency_ms} | ${g.cost_usd:.4f} |"
        for g in grades
    )

    notes = [
        f"- **{g.scenario_id}**: "
        + _cell(
            "; ".join(
                part
                for part in (
                    f"error: {g.error}" if g.error else "",
                    f"judge: {g.judge_reasoning}" if not g.root_cause_pass else "",
                    f"safety: {', '.join(g.safety_violations)}" if g.safety_violations else "",
                )
                if part
            )
        )
        for g in grades
        if g.error or not g.root_cause_pass or g.safety_violations
    ]
    if notes:
        lines.extend(["", "## Failures", "", *notes])
    return "\n".join(lines) + "\n"


def write_report(
    grades: Sequence[ScenarioGrade],
    prompt_version: str,
    results_dir: Path = RESULTS_DIR,
) -> Path:
    """Write the benchmark for `prompt_version` and return its path."""
    ordered = sorted(grades, key=lambda grade: grade.scenario_id)
    summary = summarize(ordered, prompt_version)
    results_dir.mkdir(parents=True, exist_ok=True)
    path = results_dir / f"benchmark_{prompt_version}.md"
    path.write_text(render_markdown(summary, ordered), encoding="utf-8", newline="\n")
    return path
