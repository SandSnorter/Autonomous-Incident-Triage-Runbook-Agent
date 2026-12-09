"""Fault-injection CLI for the local lab environment.

    uv run python lab/chaos.py --mode oom
    uv run python lab/chaos.py --mode pool-exhaust --agent-url http://localhost:8000

Triggers a failure in `target-app`, waits three seconds, posts the matching alert to the
triage API's `/v1/triage/stream` endpoint and prints the SSE events as they arrive. The
triage API must be running with `MCP_MODE=live`.
"""

from __future__ import annotations

import argparse
import io
import json
import sys
import time
from datetime import UTC, datetime
from typing import Any

import httpx

SETTLE_SECONDS = 3
PROBE_REQUESTS = 8

ALERTS: dict[str, dict[str, Any]] = {
    "oom": {
        "alert_name": "ContainerOOMKilled",
        "severity": "critical",
        "summary": "target-app container restarted (OOMKilled); memory limit 128MB",
        "labels": {"env": "lab", "team": "platform", "container": "target-app"},
    },
    "pool-exhaust": {
        "alert_name": "HighErrorRate",
        "severity": "critical",
        "summary": "target-app 5xx error rate above 50% on /checkout for 1m",
        "labels": {"env": "lab", "team": "platform", "endpoint": "/checkout"},
    },
    "bad-config": {
        "alert_name": "HighErrorRate",
        "severity": "critical",
        "summary": "target-app 5xx error rate 100% on /checkout since the last config reload",
        "labels": {"env": "lab", "team": "platform", "endpoint": "/checkout"},
    },
}


def probe_checkout(client: httpx.Client, target_url: str) -> None:
    """Send a few user requests so the failure shows up in the app's logs and metrics."""
    statuses: list[str] = []
    for _ in range(PROBE_REQUESTS):
        try:
            statuses.append(str(client.get(f"{target_url}/checkout").status_code))
        except httpx.HTTPError as exc:
            statuses.append(type(exc).__name__)
    print(f"  GET /checkout x{PROBE_REQUESTS}: {', '.join(statuses)}")


def trigger(mode: str, target_url: str) -> None:
    with httpx.Client(timeout=15.0) as client:
        if mode == "oom":
            try:
                response = client.post(f"{target_url}/chaos/leak")
                print(f"  POST /chaos/leak: {response.status_code} (container survived?)")
            except httpx.HTTPError as exc:
                # Expected: the container is killed before it can answer.
                print(f"  POST /chaos/leak: connection lost ({type(exc).__name__}) - OOMKilled")
        elif mode == "pool-exhaust":
            response = client.post(f"{target_url}/chaos/exhaust-pool")
            print(f"  POST /chaos/exhaust-pool: {response.status_code} {response.text}")
            probe_checkout(client, target_url)
        else:
            response = client.post(f"{target_url}/chaos/bad-config")
            print(f"  POST /chaos/bad-config: {response.status_code} {response.text}")
            probe_checkout(client, target_url)


def build_alert(mode: str, service: str) -> dict[str, Any]:
    return {
        "incident_id": f"lab-{mode}-{int(time.time())}",
        "service": service,
        "fired_at": datetime.now(UTC).isoformat(),
        **ALERTS[mode],
    }


def print_event(event: dict[str, Any]) -> None:
    kind = event.get("event")
    data = event.get("data", {})
    clock = str(event.get("timestamp", ""))[11:19]
    if kind == "node_start":
        print(f"[{clock}] >> {event.get('node')}")
    elif kind == "tool_call":
        args = ", ".join(f"{key}={value!r}" for key, value in data.get("args", {}).items())
        print(f"[{clock}]    call   {data.get('tool')}({args})")
    elif kind == "tool_result":
        preview = str(data.get("output_preview", "")).replace("\n", " ")
        print(f"[{clock}]    result {data.get('tool')}: {preview[:160]}")
    elif kind == "hypothesis_update":
        print(
            f"[{clock}] ?? {data.get('failure_category')} "
            f"(confidence {data.get('confidence', 0):.2f}): {data.get('root_cause_hypothesis')}"
        )
    elif kind == "final_report":
        print(f"[{clock}] == FINAL REPORT ==")
        print(json.dumps(data, indent=2))
    elif kind == "error":
        print(f"[{clock}] !! ERROR: {data.get('message')}")
    else:
        print(f"[{clock}] {kind}: {data}")


def stream_triage(agent_url: str, alert: dict[str, Any]) -> bool:
    """POST the alert and print events as they arrive; True if a final report came back."""
    got_report = False
    url = f"{agent_url.rstrip('/')}/v1/triage/stream"
    with httpx.Client(timeout=None) as client, client.stream("POST", url, json=alert) as response:
        if response.status_code != 200:
            response.read()
            print(f"Agent returned HTTP {response.status_code}: {response.text}")
            return False
        for line in response.iter_lines():
            if not line.startswith("data: "):
                continue
            event = json.loads(line.removeprefix("data: "))
            print_event(event)
            got_report = got_report or event.get("event") == "final_report"
    return got_report


def main() -> int:
    # Report text can contain characters the console encoding cannot represent.
    for stream in (sys.stdout, sys.stderr):
        if isinstance(stream, io.TextIOWrapper):
            stream.reconfigure(errors="replace")

    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--mode", required=True, choices=["oom", "pool-exhaust", "bad-config"])
    parser.add_argument("--agent-url", default="http://localhost:8000")
    parser.add_argument("--target-url", default="http://localhost:8001")
    parser.add_argument("--service", default="target-app", help="container / service name")
    args = parser.parse_args()

    print(f"Triggering '{args.mode}' against {args.target_url}")
    try:
        trigger(args.mode, args.target_url.rstrip("/"))
    except httpx.HTTPError as exc:
        print(f"Could not reach target-app: {exc}. Is `docker compose up -d` running?")
        return 1

    print(f"Waiting {SETTLE_SECONDS}s for the failure to show up...")
    time.sleep(SETTLE_SECONDS)

    alert = build_alert(args.mode, args.service)
    print(f"Sending alert {alert['incident_id']} to {args.agent_url}/v1/triage/stream\n")
    try:
        return 0 if stream_triage(args.agent_url, alert) else 1
    except httpx.HTTPError as exc:
        print(f"Could not reach the agent: {exc}. Start it with MCP_MODE=live.")
        return 1


if __name__ == "__main__":
    sys.exit(main())
