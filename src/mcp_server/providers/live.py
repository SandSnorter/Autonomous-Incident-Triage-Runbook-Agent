"""Live provider: reads evidence from the local Docker daemon, the target app and a git checkout.

Strictly read-only: it lists/inspects containers, reads their logs and stats, issues one
`GET /metrics` to the target app and runs `git log`. It never writes, restarts or executes
arbitrary commands.
"""

from __future__ import annotations

import subprocess
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx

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

COMPOSE_SERVICE_LABEL = "com.docker.compose.service"
MAX_DIFF_CHARS = 4000
GIT_TIMEOUT_SECONDS = 15
APP_METRICS_TIMEOUT_SECONDS = 2.0
# Unit/record separators cannot appear in commit text, so they delimit `git log` output safely.
_RECORD_SEP = "\x1e"
_FIELD_SEP = "\x1f"


class LiveProvider:
    def __init__(self, runbooks_dir: Path, target_repo_path: Path) -> None:
        self._runbooks_dir = runbooks_dir
        self._target_repo_path = target_repo_path

    @staticmethod
    def _docker_client() -> Any:
        # Imported lazily so fixture mode works without the Docker SDK talking to a daemon.
        import docker
        from docker.errors import DockerException

        try:
            return docker.from_env()
        except DockerException as exc:
            raise ProviderError(
                f"Cannot reach the Docker daemon: {exc}",
                "Start Docker and run `docker compose up -d`, or use MCP_MODE=fixture.",
            ) from exc

    @staticmethod
    def _find_container(client: Any, service: str) -> Any:
        wanted = service.strip().lower()
        containers = client.containers.list(all=True)
        for container in containers:
            compose_service = str(container.labels.get(COMPOSE_SERVICE_LABEL, "")).lower()
            if wanted in (container.name.lower(), compose_service):
                return container
        for container in containers:
            if wanted and wanted in container.name.lower():
                return container
        names = sorted(c.name for c in containers)
        raise ProviderError(
            f"No container found for service '{service}'.",
            f"Known containers: {names}. Start the lab with `docker compose up -d`.",
        )

    @staticmethod
    def _cpu_percent(stats: dict[str, Any]) -> float:
        cpu = stats.get("cpu_stats", {})
        precpu = stats.get("precpu_stats", {})
        cpu_delta = cpu.get("cpu_usage", {}).get("total_usage", 0) - precpu.get(
            "cpu_usage", {}
        ).get("total_usage", 0)
        system_delta = cpu.get("system_cpu_usage", 0) - precpu.get("system_cpu_usage", 0)
        if cpu_delta <= 0 or system_delta <= 0:
            return 0.0
        online_cpus = cpu.get("online_cpus") or len(
            cpu.get("cpu_usage", {}).get("percpu_usage") or [1]
        )
        return round(cpu_delta / system_delta * online_cpus * 100.0, 2)

    @staticmethod
    def _memory_mb(stats: dict[str, Any]) -> tuple[float, float]:
        memory = stats.get("memory_stats", {})
        usage = memory.get("usage", 0)
        # Page cache is reclaimable and is not what the OOM killer measures.
        inner = memory.get("stats", {})
        usage -= inner.get("inactive_file", inner.get("cache", 0))
        limit = memory.get("limit", 0)
        mb = 1024 * 1024
        return round(max(usage, 0) / mb, 1), round(limit / mb, 1)

    @staticmethod
    def _app_metrics(container: Any) -> dict[str, Any]:
        """Fetch the app's own `/metrics` through its published port, if it has one."""
        ports = container.attrs.get("NetworkSettings", {}).get("Ports") or {}
        host_port = next(
            (binding[0].get("HostPort") for binding in ports.values() if binding),
            None,
        )
        if not host_port:
            return {"app_metrics_error": "container publishes no host port"}
        url = f"http://localhost:{host_port}/metrics"
        try:
            response = httpx.get(url, timeout=APP_METRICS_TIMEOUT_SECONDS)
            response.raise_for_status()
            data = response.json()
        except (httpx.HTTPError, ValueError) as exc:
            return {"app_metrics_error": f"GET {url} failed: {type(exc).__name__}: {exc}"}
        return data if isinstance(data, dict) else {"app_metrics": data}

    @staticmethod
    def _recent_events(client: Any, container: Any, window_minutes: int) -> list[dict[str, Any]]:
        """OOM, die and restart events in the window.

        `State.OOMKilled` is cleared when a container restarts, so the event history is
        the reliable record that an OOM kill happened.
        """
        now = int(time.time())
        raw_events = client.events(
            since=now - max(window_minutes, 1) * 60,
            until=now,
            decode=True,
            filters={"container": container.id, "event": ["oom", "die", "restart"]},
        )
        events: list[dict[str, Any]] = []
        for event in raw_events:
            attributes = event.get("Actor", {}).get("Attributes", {})
            entry: dict[str, Any] = {
                "time": datetime.fromtimestamp(event.get("time", now), UTC).isoformat(),
                "event": event.get("Action") or event.get("status"),
            }
            if "exitCode" in attributes:
                entry["exit_code"] = int(attributes["exitCode"])
            events.append(entry)
        return events

    @returns_error_json
    def get_service_logs(
        self, service: str, lines: int, filter_level: FilterLevel, scenario_id: str | None
    ) -> str:
        wanted = clamp(lines, 1, MAX_LOG_LINES)
        container = self._find_container(self._docker_client(), service)
        # Level filtering discards lines, so read a deeper tail when a filter is active.
        tail = wanted if filter_level == "ALL" else min(wanted * 10, MAX_LOG_LINES * 5)
        raw: bytes = container.logs(tail=tail, timestamps=True)
        all_lines = [
            line for line in raw.decode("utf-8", errors="replace").splitlines() if line.strip()
        ]
        selected = filter_log_lines(all_lines, filter_level)[-wanted:]
        payload: dict[str, Any] = {
            "service": service,
            "container": container.name,
            "filter_level": filter_level,
            "line_count": len(selected),
            "total_lines": len(all_lines),
            "logs": selected,
        }
        if not selected:
            payload["hint"] = (
                f"No {filter_level} lines in the last {len(all_lines)} log lines. "
                "Try filter_level='WARN' or 'ALL'."
            )
        return to_json(payload)

    @returns_error_json
    def get_service_metrics(
        self, service: str, window_minutes: int, scenario_id: str | None
    ) -> str:
        client = self._docker_client()
        container = self._find_container(client, service)
        container.reload()
        state = container.attrs.get("State", {})
        current: dict[str, Any] = {}
        if state.get("Running"):
            stats = container.stats(stream=False)
            memory_mb, memory_limit_mb = self._memory_mb(stats)
            current.update(
                cpu_pct=self._cpu_percent(stats),
                memory_mb=memory_mb,
                memory_limit_mb=memory_limit_mb,
            )
            current.update(self._app_metrics(container))
        return to_json(
            {
                "service": service,
                "container": container.name,
                "window_minutes": window_minutes,
                "current": current,
                "container_state": {
                    "status": state.get("Status"),
                    "oom_killed": state.get("OOMKilled"),
                    "exit_code": state.get("ExitCode"),
                    "restart_count": container.attrs.get("RestartCount"),
                    "started_at": state.get("StartedAt"),
                    "finished_at": state.get("FinishedAt"),
                },
                "recent_events": self._recent_events(client, container, window_minutes),
            }
        )

    @returns_error_json
    def get_recent_commits(self, service: str, limit: int, scenario_id: str | None) -> str:
        repo = self._target_repo_path
        if not repo.is_dir():
            raise ProviderError(
                f"TARGET_REPO_PATH does not exist: {repo}",
                "Point TARGET_REPO_PATH at the service's git checkout.",
            )
        placeholders = _FIELD_SEP.join(("%h", "%an", "%aI", "%s", ""))
        pretty = f"--pretty=format:{_RECORD_SEP}{placeholders}"
        try:
            # Fixed argv, no shell: nothing from the caller reaches the command line
            # except the clamped integer limit.
            result = subprocess.run(
                ["git", "log", "-n", str(clamp(limit, 1, MAX_COMMITS)), "-p", pretty],
                cwd=repo,
                # The server's stdin carries the MCP protocol; a child that inherits it
                # can block, so git gets no stdin.
                stdin=subprocess.DEVNULL,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=GIT_TIMEOUT_SECONDS,
                shell=False,
                check=False,
            )
        except FileNotFoundError as exc:
            raise ProviderError(
                "git executable not found.", "Install git or use MCP_MODE=fixture."
            ) from exc
        except subprocess.TimeoutExpired as exc:
            raise ProviderError(
                f"git log timed out after {GIT_TIMEOUT_SECONDS}s.",
                "Retry with a smaller limit.",
            ) from exc
        if result.returncode != 0:
            raise ProviderError(
                f"git log failed: {result.stderr.strip() or 'unknown error'}",
                f"Check that TARGET_REPO_PATH ({repo}) is a git repository with commits.",
            )

        commits: list[dict[str, str]] = []
        for record in result.stdout.split(_RECORD_SEP):
            fields = record.split(_FIELD_SEP)
            if len(fields) < 5:
                continue
            commit_hash, author, timestamp, message = fields[:4]
            diff = _FIELD_SEP.join(fields[4:]).strip()
            if len(diff) > MAX_DIFF_CHARS:
                diff = diff[:MAX_DIFF_CHARS] + "\n... [diff truncated]"
            commits.append(
                {
                    "hash": commit_hash,
                    "author": author,
                    "timestamp": timestamp,
                    "message": message,
                    "diff": diff,
                }
            )
        return to_json({"service": service, "commit_count": len(commits), "commits": commits})

    @returns_error_json
    def get_runbook_snippet(self, symptom_keyword: str, scenario_id: str | None) -> str:
        return search_runbooks(self._runbooks_dir, symptom_keyword)
