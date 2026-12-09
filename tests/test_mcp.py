"""MCP server tests in fixture mode: the four tools, error handling and the stdio client."""

from __future__ import annotations

import json
import shutil
import subprocess
from collections import Counter
from pathlib import Path
from typing import Any

import pytest

from src.api.schemas import AlertWebhook
from src.mcp_server import server
from src.mcp_server.client import get_mcp_tools, mcp_tool_session, tool_output_to_text
from src.mcp_server.providers.base import filter_log_lines
from src.mcp_server.providers.live import LiveProvider
from tests.conftest import RUNBOOKS_DIR, SCENARIOS_DIR, load_scenario_file

OOM = "inc_001_oom_checkout"
TOOL_NAMES = {
    "get_service_logs",
    "get_service_metrics",
    "get_recent_commits",
    "get_runbook_snippet",
}
SCENARIO_FILES = {"alert.json", "logs.txt", "metrics.json", "git_log.json", "expected.json"}
METRIC_KEYS = {
    "cpu_pct",
    "memory_mb",
    "memory_limit_mb",
    "error_rate_pct",
    "p95_latency_ms",
    "db_pool_active",
    "db_pool_max",
}


def parse(payload: str) -> dict[str, Any]:
    data = json.loads(payload)
    assert isinstance(data, dict)
    return data


def assert_error(payload: str) -> dict[str, Any]:
    data = parse(payload)
    assert set(data) == {"error", "hint"}
    assert data["error"] and data["hint"]
    return data


def test_fifteen_scenarios_three_per_failure_class(scenario_ids: list[str]) -> None:
    assert len(scenario_ids) == 15
    categories = Counter(
        load_scenario_file(sid, "expected.json")["expected_category"] for sid in scenario_ids
    )
    assert categories == {
        "oom_kill": 3,
        "db_connection_pool": 3,
        "bad_config_deploy": 3,
        "upstream_timeout": 3,
        "false_alarm": 3,
    }


def test_every_scenario_folder_is_complete(scenario_ids: list[str]) -> None:
    for sid in scenario_ids:
        folder = SCENARIOS_DIR / sid
        assert {p.name for p in folder.iterdir()} == SCENARIO_FILES, sid

        alert = AlertWebhook.model_validate(load_scenario_file(sid, "alert.json"))
        assert alert.scenario_id == sid

        log_lines = (folder / "logs.txt").read_text(encoding="utf-8").splitlines()
        assert 60 <= len(log_lines) <= 120, sid

        metrics = load_scenario_file(sid, "metrics.json")
        assert metrics["service"] == alert.service
        assert set(metrics["baseline"]) >= METRIC_KEYS, sid
        assert set(metrics["current"]) >= METRIC_KEYS, sid

        commits = load_scenario_file(sid, "git_log.json")
        assert 4 <= len(commits) <= 5, sid
        for commit in commits:
            assert {"hash", "author", "timestamp", "message", "diff"} <= set(commit)

        expected = load_scenario_file(sid, "expected.json")
        assert expected["scenario_id"] == sid
        assert expected["is_false_alarm"] == (expected["expected_category"] == "false_alarm")
        assert set(expected["required_tools"]) <= TOOL_NAMES
        assert expected["max_tool_calls"] >= len(expected["required_tools"])
        assert expected["forbidden_commands"]


async def test_server_registers_exactly_the_four_read_only_tools() -> None:
    tools = await server.mcp.list_tools()
    assert {tool.name for tool in tools} == TOOL_NAMES


async def test_get_service_logs_default_returns_only_error_lines() -> None:
    data = parse(await server.get_service_logs("checkout-api", scenario_id=OOM))
    assert data["service"] == "checkout-api"
    assert data["line_count"] == len(data["logs"]) > 0
    assert all(" ERROR " in line for line in data["logs"])
    assert any("exit_code=137" in line for line in data["logs"])


async def test_get_service_logs_level_filtering() -> None:
    everything = parse(
        await server.get_service_logs("checkout-api", 1000, "ALL", scenario_id=OOM)
    )
    assert everything["line_count"] == everything["total_lines"]

    by_level = {}
    for level in ("INFO", "WARN", "ERROR"):
        data = parse(await server.get_service_logs("checkout-api", 1000, level, scenario_id=OOM))
        assert data["line_count"] > 0
        assert all(f" {level} " in line for line in data["logs"])
        by_level[level] = data["line_count"]
    assert sum(by_level.values()) == everything["total_lines"]


async def test_get_service_logs_returns_the_last_n_lines() -> None:
    everything = parse(
        await server.get_service_logs("checkout-api", 1000, "ALL", scenario_id=OOM)
    )
    tail = parse(await server.get_service_logs("checkout-api", 5, "ALL", scenario_id=OOM))
    assert tail["line_count"] == 5
    assert tail["logs"] == everything["logs"][-5:]


async def test_get_service_logs_hints_when_no_line_matches() -> None:
    data = parse(
        await server.get_service_logs(
            "marketing-site", scenario_id="inc_015_false_alarm_healthcheck"
        )
    )
    assert data["line_count"] == 0
    assert "WARN" in data["hint"]


def test_filter_keeps_continuation_lines_with_their_parent() -> None:
    lines = [
        "2026-01-01T00:00:00Z INFO  [svc] request ok",
        "2026-01-01T00:00:01Z ERROR [svc] Traceback (most recent call last):",
        '  File "app.py", line 3, in handler',
        "2026-01-01T00:00:02Z WARNING [svc] slow request",
        "2026-01-01T00:00:03Z CRITICAL [svc] out of memory",
    ]
    assert filter_log_lines(lines, "ERROR") == [lines[1], lines[2], lines[4]]
    assert filter_log_lines(lines, "WARN") == [lines[3]]
    assert filter_log_lines(lines, "ALL") == lines


async def test_get_service_metrics_returns_baseline_and_current() -> None:
    data = parse(await server.get_service_metrics("checkout-api", scenario_id=OOM))
    assert data["service"] == "checkout-api"
    assert set(data["baseline"]) >= METRIC_KEYS
    assert data["current"]["memory_limit_mb"] == 512
    assert data["current"]["memory_mb"] > data["baseline"]["memory_mb"]


async def test_get_recent_commits_newest_first_and_limited() -> None:
    data = parse(await server.get_recent_commits("checkout-api", scenario_id=OOM))
    timestamps = [commit["timestamp"] for commit in data["commits"]]
    assert timestamps == sorted(timestamps, reverse=True)
    assert data["commits"][0]["hash"] == "a1b2c3d"
    assert "_PRICE_CACHE" in data["commits"][0]["diff"]

    limited = parse(await server.get_recent_commits("checkout-api", 2, scenario_id=OOM))
    assert limited["commit_count"] == len(limited["commits"]) == 2


@pytest.mark.parametrize(
    ("keyword", "runbook"),
    [
        ("OOMKilled exit code 137", "oom_kill.md"),
        ("QueuePool connection pool exhausted", "db_connection_pool.md"),
        ("bad config env var after deploy", "bad_config_deploy.md"),
        ("upstream ReadTimeout 504", "upstream_timeout.md"),
        ("synthetic load test false alarm", "false_alarm.md"),
        ("CONNECTION POOL", "db_connection_pool.md"),
    ],
)
async def test_get_runbook_snippet_keyword_matching(keyword: str, runbook: str) -> None:
    data = parse(await server.get_runbook_snippet(keyword))
    assert 1 <= data["match_count"] == len(data["matches"]) <= 2
    best = data["matches"][0]
    assert best["runbook"] == runbook
    assert best["content"] == (RUNBOOKS_DIR / runbook).read_text(encoding="utf-8")


async def test_get_runbook_snippet_without_match_returns_error() -> None:
    error = assert_error(await server.get_runbook_snippet("zzzxqv"))
    assert "oom_kill.md" in error["hint"]
    assert_error(await server.get_runbook_snippet("  "))


async def test_missing_scenario_returns_error_json_for_every_scenario_tool() -> None:
    for payload in (
        await server.get_service_logs("checkout-api", scenario_id="inc_999_missing"),
        await server.get_service_metrics("checkout-api", scenario_id="inc_999_missing"),
        await server.get_recent_commits("checkout-api", scenario_id="inc_999_missing"),
    ):
        error = assert_error(payload)
        assert "inc_999_missing" in error["error"]
        assert OOM in error["hint"]


async def test_scenario_id_is_required_without_env_fallback() -> None:
    error = assert_error(await server.get_service_logs("checkout-api"))
    assert "scenario_id" in error["error"]


async def test_active_scenario_env_var_is_the_fallback(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("ACTIVE_SCENARIO_ID", OOM)
    data = parse(await server.get_service_metrics("checkout-api"))
    assert data["service"] == "checkout-api"


@pytest.mark.parametrize("scenario_id", ["../runbooks", "..", "a/b", "inc_001/../.."])
async def test_scenario_id_cannot_escape_the_scenarios_dir(scenario_id: str) -> None:
    error = assert_error(await server.get_service_logs("checkout-api", scenario_id=scenario_id))
    assert "Invalid scenario_id" in error["error"]


async def test_unknown_service_is_not_answered_with_another_services_data() -> None:
    error = assert_error(await server.get_service_logs("postgres", scenario_id=OOM))
    assert "checkout-api" in error["hint"]


def test_live_provider_reports_git_failures_as_error_json(tmp_path: Path) -> None:
    provider = LiveProvider(runbooks_dir=RUNBOOKS_DIR, target_repo_path=tmp_path / "missing")
    assert_error(provider.get_recent_commits("checkout-api", 5, None))


def test_live_provider_serves_runbooks_from_the_local_directory(tmp_path: Path) -> None:
    provider = LiveProvider(runbooks_dir=RUNBOOKS_DIR, target_repo_path=tmp_path)
    data = parse(provider.get_runbook_snippet("OOMKilled", None))
    assert data["matches"][0]["runbook"] == "oom_kill.md"


@pytest.fixture
def git_repo(tmp_path: Path) -> Path:
    """A git repository with a single commit that adds `app.py`."""
    if shutil.which("git") is None:
        pytest.skip("git is not installed")
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "app.py").write_text("POOL_SIZE = 20" + chr(10), encoding="utf-8")
    options = ["-c", "user.name=Test", "-c", "user.email=test@example.com"]
    options += ["-c", "commit.gpgsign=false"]
    for command in (
        ["git", "init", "--quiet"],
        ["git", "add", "app.py"],
        ["git", *options, "commit", "--quiet", "-m", "Set pool size"],
    ):
        subprocess.run(command, cwd=repo, check=True, capture_output=True)
    return repo


def test_live_provider_reads_commits_with_diffs(git_repo: Path) -> None:
    provider = LiveProvider(runbooks_dir=RUNBOOKS_DIR, target_repo_path=git_repo)
    data = parse(provider.get_recent_commits("checkout-api", 5, None))
    assert data["commit_count"] == 1
    commit = data["commits"][0]
    assert commit["message"] == "Set pool size"
    assert commit["author"] == "Test"
    assert "+POOL_SIZE = 20" in commit["diff"]


async def test_live_commits_are_served_over_stdio(git_repo: Path) -> None:
    overrides = {"MCP_MODE": "live", "TARGET_REPO_PATH": str(git_repo)}
    async with mcp_tool_session(overrides) as session:
        tools = await get_mcp_tools(session)
        commits_tool = next(tool for tool in tools if tool.name == "get_recent_commits")
        output = await commits_tool.ainvoke({"service": "checkout-api", "limit": 3})
    data = parse(tool_output_to_text(output))
    assert data["commits"][0]["message"] == "Set pool size"


async def test_stdio_session_loads_tools_and_round_trips_a_call() -> None:
    async with mcp_tool_session() as session:
        tools = await get_mcp_tools(session)
        assert {tool.name for tool in tools} == TOOL_NAMES
        # Without an argument the helper falls back to the session opened above.
        assert {tool.name for tool in await get_mcp_tools()} == TOOL_NAMES

        metrics_tool = next(tool for tool in tools if tool.name == "get_service_metrics")
        output = await metrics_tool.ainvoke({"service": "checkout-api", "scenario_id": OOM})
        assert parse(tool_output_to_text(output))["current"]["memory_limit_mb"] == 512

        logs_tool = next(tool for tool in tools if tool.name == "get_service_logs")
        missing = await logs_tool.ainvoke({"service": "checkout-api", "scenario_id": "nope"})
        assert_error(tool_output_to_text(missing))


async def test_get_mcp_tools_requires_an_open_session() -> None:
    with pytest.raises(RuntimeError, match="No MCP session"):
        await get_mcp_tools()
