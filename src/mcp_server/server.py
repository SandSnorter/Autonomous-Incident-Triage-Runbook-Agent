"""MCP server `incident-triage-ops`: four strictly read-only evidence tools.

Run over stdio with `python -m src.mcp_server.server`. stdout carries the MCP protocol, so
all logging goes to stderr.
"""

from __future__ import annotations

import asyncio
import logging
import sys
from collections.abc import Callable
from functools import lru_cache
from typing import Literal

from mcp.server.fastmcp import FastMCP

from src.config import get_settings
from src.mcp_server.providers import EvidenceProvider, build_provider
from src.mcp_server.providers.base import error_json

logger = logging.getLogger("incident_triage.mcp")

mcp = FastMCP("incident-triage-ops")


@lru_cache
def get_provider() -> EvidenceProvider:
    """The provider for the configured MCP_MODE (cached; cleared in tests)."""
    return build_provider(get_settings())


async def _run(tool_name: str, call: Callable[[], str]) -> str:
    """Run a blocking provider call off the event loop; never let an exception escape."""
    try:
        return await asyncio.to_thread(call)
    except Exception as exc:
        logger.exception("tool %s failed", tool_name)
        return error_json(
            f"{tool_name} failed: {type(exc).__name__}: {exc}",
            "Retry, or continue the investigation with the other tools.",
        )


@mcp.tool()
async def get_service_logs(
    service: str,
    lines: int = 100,
    filter_level: Literal["ALL", "INFO", "WARN", "ERROR"] = "ERROR",
    scenario_id: str | None = None,
) -> str:
    """Return the last `lines` log lines of a service as JSON.

    `filter_level` keeps only lines of exactly that level ("ALL" disables filtering).
    Pass `scenario_id` whenever the alert carries one.
    """
    return await _run(
        "get_service_logs",
        lambda: get_provider().get_service_logs(service, lines, filter_level, scenario_id),
    )


@mcp.tool()
async def get_service_metrics(
    service: str,
    window_minutes: int = 15,
    scenario_id: str | None = None,
) -> str:
    """Return a JSON metrics snapshot for a service (baseline vs current).

    Covers CPU %, memory MB vs limit MB, error rate %, p95 latency ms and DB pool
    active/max. Pass `scenario_id` whenever the alert carries one.
    """
    return await _run(
        "get_service_metrics",
        lambda: get_provider().get_service_metrics(service, window_minutes, scenario_id),
    )


@mcp.tool()
async def get_recent_commits(
    service: str,
    limit: int = 5,
    scenario_id: str | None = None,
) -> str:
    """Return the latest `limit` commits for a service as JSON.

    Each commit has hash, author, timestamp, message and diff. Use it to check whether a
    recent deploy or config change explains the incident. Pass `scenario_id` whenever the
    alert carries one.
    """
    return await _run(
        "get_recent_commits",
        lambda: get_provider().get_recent_commits(service, limit, scenario_id),
    )


@mcp.tool()
async def get_runbook_snippet(
    symptom_keyword: str,
    scenario_id: str | None = None,
) -> str:
    """Search the SRE runbooks for a symptom and return the best 1-2 matches as JSON.

    Use a concrete symptom such as "OOMKilled", "connection pool" or "upstream timeout".
    """
    return await _run(
        "get_runbook_snippet",
        lambda: get_provider().get_runbook_snippet(symptom_keyword, scenario_id),
    )


def main() -> None:
    logging.basicConfig(
        level=get_settings().log_level.upper(),
        stream=sys.stderr,
        format="%(asctime)s %(levelname)s %(name)s %(message)s",
    )
    mcp.run(transport="stdio")


if __name__ == "__main__":
    main()
