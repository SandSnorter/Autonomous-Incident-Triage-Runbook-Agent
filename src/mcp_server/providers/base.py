"""Provider contract plus helpers shared by the fixture and live providers.

Every provider method is read-only and returns a JSON string. Failures are reported as
`{"error": ..., "hint": ...}` instead of being raised, so a tool call never crashes the agent.
"""

from __future__ import annotations

import json
import re
from collections.abc import Callable
from functools import wraps
from pathlib import Path
from typing import Any, Literal, ParamSpec, Protocol

FilterLevel = Literal["ALL", "INFO", "WARN", "ERROR"]

MAX_LOG_LINES = 1000
MAX_COMMITS = 50
MAX_RUNBOOK_RESULTS = 2

_LEVEL_RE = re.compile(r"\b(DEBUG|INFO|WARN(?:ING)?|ERROR|FATAL|CRITICAL)\b")
_LEVEL_ALIASES = {"WARNING": "WARN", "FATAL": "ERROR", "CRITICAL": "ERROR"}
_TOKEN_RE = re.compile(r"[a-z0-9]+")
_STOPWORDS = frozenset(
    {
        "a", "an", "and", "the", "of", "in", "on", "or", "to", "is", "for", "with", "at", "by",
        "error", "errors", "service", "alert", "high", "issue", "problem", "failure",
    }
)  # fmt: skip

P = ParamSpec("P")


class EvidenceProvider(Protocol):
    """The four read-only evidence sources, one method per MCP tool."""

    def get_service_logs(
        self, service: str, lines: int, filter_level: FilterLevel, scenario_id: str | None
    ) -> str: ...

    def get_service_metrics(
        self, service: str, window_minutes: int, scenario_id: str | None
    ) -> str: ...

    def get_recent_commits(self, service: str, limit: int, scenario_id: str | None) -> str: ...

    def get_runbook_snippet(self, symptom_keyword: str, scenario_id: str | None) -> str: ...


class ProviderError(Exception):
    """An expected lookup failure, reported to the caller as an error JSON payload."""

    def __init__(self, error: str, hint: str) -> None:
        super().__init__(error)
        self.error = error
        self.hint = hint


def to_json(payload: Any) -> str:
    return json.dumps(payload, ensure_ascii=False, default=str)


def error_json(error: str, hint: str) -> str:
    return to_json({"error": error, "hint": hint})


def returns_error_json(func: Callable[P, str]) -> Callable[P, str]:
    """Turn any exception raised by a provider method into an error JSON payload."""

    @wraps(func)
    def wrapper(*args: P.args, **kwargs: P.kwargs) -> str:
        try:
            return func(*args, **kwargs)
        except ProviderError as exc:
            return error_json(exc.error, exc.hint)
        except Exception as exc:  # the tool contract forbids unhandled exceptions
            return error_json(
                f"{func.__name__} failed: {type(exc).__name__}: {exc}",
                "Check the tool arguments and retry, or continue with the other tools.",
            )

    return wrapper


def clamp(value: int, low: int, high: int) -> int:
    return max(low, min(high, value))


def detect_level(line: str) -> str | None:
    """Return the normalised level of a log line (the first level token found), if any."""
    match = _LEVEL_RE.search(line)
    if match is None:
        return None
    level = match.group(1)
    return _LEVEL_ALIASES.get(level, level)


def filter_log_lines(lines: list[str], filter_level: FilterLevel) -> list[str]:
    """Keep lines whose level equals `filter_level` (`ALL` keeps everything).

    WARNING counts as WARN, FATAL/CRITICAL count as ERROR. A line without a level token
    (for example a stack-trace continuation) inherits the level of the line before it.
    """
    if filter_level == "ALL":
        return list(lines)
    kept: list[str] = []
    current: str | None = None
    for line in lines:
        current = detect_level(line) or current
        if current == filter_level:
            kept.append(line)
    return kept


def tokenize(text: str) -> list[str]:
    return [t for t in _TOKEN_RE.findall(text.lower()) if t not in _STOPWORDS and len(t) > 1]


def search_runbooks(runbooks_dir: Path, symptom_keyword: str) -> str:
    """Case-insensitive token search over the `.md` runbooks; returns the top 1-2 matches."""
    if not runbooks_dir.is_dir():
        raise ProviderError(
            f"Runbooks directory not found: {runbooks_dir}",
            "Set RUNBOOKS_DIR to the folder containing the runbook .md files.",
        )
    runbooks = sorted(runbooks_dir.glob("*.md"))
    available = [p.name for p in runbooks]
    tokens = tokenize(symptom_keyword)
    if not tokens:
        raise ProviderError(
            f"No searchable keyword in '{symptom_keyword}'.",
            f"Pass a concrete symptom such as 'OOMKilled' or 'connection pool'. "
            f"Available runbooks: {available}",
        )

    scored: list[tuple[int, Path, str]] = []
    for path in runbooks:
        content = path.read_text(encoding="utf-8")
        name_tokens = set(tokenize(path.stem))
        content_tokens = tokenize(content)
        score = 0
        for token in set(tokens):
            if token in name_tokens:
                score += 5
            score += min(content_tokens.count(token), 5)
        if score > 0:
            scored.append((score, path, content))

    if not scored:
        raise ProviderError(
            f"No runbook matches '{symptom_keyword}'.",
            f"Try a different symptom keyword. Available runbooks: {available}",
        )

    scored.sort(key=lambda item: (-item[0], item[1].name))
    best_score = scored[0][0]
    # A second runbook is only useful when it is nearly as relevant as the best one.
    top = [item for item in scored[:MAX_RUNBOOK_RESULTS] if item[0] * 2 >= best_score]
    return to_json(
        {
            "query": symptom_keyword,
            "match_count": len(top),
            "matches": [
                {"runbook": path.name, "score": score, "content": content}
                for score, path, content in top
            ],
        }
    )
