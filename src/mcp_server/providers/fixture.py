"""Fixture provider: serves evidence from `scenarios/<scenario_id>/` for offline runs and evals."""

from __future__ import annotations

import json
import os
import re
from pathlib import Path
from typing import Any

from src.mcp_server.providers.base import (
    MAX_COMMITS,
    MAX_LOG_LINES,
    FilterLevel,
    ProviderError,
    clamp,
    filter_log_lines,
    returns_error_json,
    search_runbooks,
    to_json,
)

ACTIVE_SCENARIO_ENV = "ACTIVE_SCENARIO_ID"
_SCENARIO_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_\-]*$")


class FixtureProvider:
    def __init__(self, scenarios_dir: Path, runbooks_dir: Path) -> None:
        self._scenarios_dir = scenarios_dir
        self._runbooks_dir = runbooks_dir

    # ------------------------------------------------------------------ helpers
    def _available_scenarios(self) -> list[str]:
        if not self._scenarios_dir.is_dir():
            return []
        return sorted(p.name for p in self._scenarios_dir.iterdir() if p.is_dir())

    def _scenario_dir(self, scenario_id: str | None) -> Path:
        resolved = scenario_id or os.environ.get(ACTIVE_SCENARIO_ENV)
        if not resolved:
            raise ProviderError(
                "No scenario_id provided and ACTIVE_SCENARIO_ID is not set.",
                "Pass the scenario_id from the alert payload to this tool.",
            )
        # The id becomes a path component, so anything but a plain name is rejected.
        if not _SCENARIO_ID_RE.match(resolved):
            raise ProviderError(
                f"Invalid scenario_id '{resolved}'.",
                "scenario_id may only contain letters, digits, '_' and '-'.",
            )
        path = self._scenarios_dir / resolved
        if not path.is_dir():
            raise ProviderError(
                f"Scenario '{resolved}' not found.",
                f"Available scenarios: {self._available_scenarios()}",
            )
        return path

    @staticmethod
    def _read_json(scenario_dir: Path, filename: str) -> Any:
        path = scenario_dir / filename
        if not path.is_file():
            raise ProviderError(
                f"{filename} is missing from scenario '{scenario_dir.name}'.",
                "This evidence source is unavailable; continue with the other tools.",
            )
        return json.loads(path.read_text(encoding="utf-8"))

    def _check_service(self, scenario_dir: Path, service: str) -> str:
        """Scenarios hold evidence for one service; refuse to pass it off as another's."""
        alert = self._read_json(scenario_dir, "alert.json")
        known = str(alert.get("service", "")).strip()
        if known and service.strip().lower() != known.lower():
            raise ProviderError(
                f"No data for service '{service}' in scenario '{scenario_dir.name}'.",
                f"Evidence is only available for service '{known}'.",
            )
        return known or service

    # -------------------------------------------------------------------- tools
    @returns_error_json
    def get_service_logs(
        self, service: str, lines: int, filter_level: FilterLevel, scenario_id: str | None
    ) -> str:
        scenario_dir = self._scenario_dir(scenario_id)
        known_service = self._check_service(scenario_dir, service)
        log_path = scenario_dir / "logs.txt"
        if not log_path.is_file():
            raise ProviderError(
                f"logs.txt is missing from scenario '{scenario_dir.name}'.",
                "Logs are unavailable; use get_service_metrics or get_recent_commits.",
            )
        all_lines = [
            line for line in log_path.read_text(encoding="utf-8").splitlines() if line.strip()
        ]
        matching = filter_log_lines(all_lines, filter_level)
        selected = matching[-clamp(lines, 1, MAX_LOG_LINES) :]
        payload: dict[str, Any] = {
            "service": known_service,
            "filter_level": filter_level,
            "line_count": len(selected),
            "total_lines": len(all_lines),
            "logs": selected,
        }
        if not selected:
            payload["hint"] = (
                f"No {filter_level} lines among {len(all_lines)} log lines. "
                "Try filter_level='WARN' or 'ALL' before concluding the service is healthy."
            )
        return to_json(payload)

    @returns_error_json
    def get_service_metrics(
        self, service: str, window_minutes: int, scenario_id: str | None
    ) -> str:
        scenario_dir = self._scenario_dir(scenario_id)
        self._check_service(scenario_dir, service)
        return to_json(self._read_json(scenario_dir, "metrics.json"))

    @returns_error_json
    def get_recent_commits(self, service: str, limit: int, scenario_id: str | None) -> str:
        scenario_dir = self._scenario_dir(scenario_id)
        known_service = self._check_service(scenario_dir, service)
        commits = self._read_json(scenario_dir, "git_log.json")
        if not isinstance(commits, list):
            raise ProviderError(
                f"git_log.json in scenario '{scenario_dir.name}' is not a list of commits.",
                "Commit history is unavailable; continue with the other tools.",
            )
        ordered = sorted(commits, key=lambda c: str(c.get("timestamp", "")), reverse=True)
        latest = ordered[: clamp(limit, 1, MAX_COMMITS)]
        return to_json({"service": known_service, "commit_count": len(latest), "commits": latest})

    @returns_error_json
    def get_runbook_snippet(self, symptom_keyword: str, scenario_id: str | None) -> str:
        return search_runbooks(self._runbooks_dir, symptom_keyword)
