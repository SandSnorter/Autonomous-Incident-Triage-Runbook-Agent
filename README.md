# Incident Triage and Runbook Agent

[![CI](https://github.com/SandSnorter/Autonomous-Incident-Triage-Runbook-Agent/actions/workflows/ci.yml/badge.svg)](https://github.com/SandSnorter/Autonomous-Incident-Triage-Runbook-Agent/actions/workflows/ci.yml)
![Python](https://img.shields.io/badge/python-3.11%2B-blue)

A service that investigates production alerts and returns a root-cause diagnosis with an
evidence-backed remediation runbook.

Given an alert webhook, the service gathers logs, metrics, recent commits and runbook guidance
through read-only tools, classifies the failure, and returns a structured report over a JSON
or server-sent-events (SSE) API. It never executes remediation commands; the report is advice
for the on-call engineer.

## Contents

- [Features](#features)
- [Architecture](#architecture)
- [Requirements](#requirements)
- [Installation](#installation)
- [Configuration](#configuration)
- [Running the service](#running-the-service)
- [API reference](#api-reference)
- [Evidence tools](#evidence-tools)
- [Evaluation](#evaluation)
- [Local lab environment](#local-lab-environment)
- [Development](#development)
- [Project structure](#project-structure)
- [Security](#security)
- [Limitations](#limitations)

## Features

- **Bounded investigation loop.** A LangGraph state machine alternates between gathering
  evidence and forming a hypothesis, and stops when confidence reaches a threshold or the
  iteration limit is hit.
- **Read-only evidence tools.** Logs, metrics, commit history and runbooks are exposed by an
  MCP server. Tool failures are returned as structured errors and never abort a run.
- **Structured output.** Hypotheses and reports are validated against Pydantic schemas. Run
  metadata (tools called, iterations, token usage, latency) is recorded by the service.
- **Two API modes.** A synchronous JSON endpoint and an SSE endpoint that streams progress.
- **Two evidence backends.** Recorded scenario data for development and evaluation, or a live
  Docker and git environment.
- **Evaluation suite.** Fifteen recorded incidents with expected outcomes, automated grading,
  and quality gates that fail the run on regression.

## Architecture

```mermaid
---
config:
  flowchart:
    curve: linear
---
graph TD;
	__start__([<p>__start__</p>]):::first
	parse_alert(parse_alert)
	plan_and_gather(plan_and_gather)
	hypothesize(hypothesize)
	draft_runbook(draft_runbook)
	__end__([<p>__end__</p>]):::last
	__start__ --> parse_alert;
	hypothesize -.-> draft_runbook;
	hypothesize -.-> plan_and_gather;
	parse_alert --> plan_and_gather;
	plan_and_gather --> hypothesize;
	draft_runbook --> __end__;
	classDef default fill:#f2f0ff,line-height:1.2
	classDef first fill-opacity:0
	classDef last fill:#bfb6fc
```

The diagram is generated from the compiled graph by `scripts/export_graph.py` and stored in
`docs/graph.mmd`.

### Graph stages

| Stage | Responsibility |
| --- | --- |
| `parse_alert` | Validates the alert and initialises run state. |
| `plan_and_gather` | The model selects tool calls. Calls run concurrently and their output is stored as evidence. |
| `hypothesize` | The model returns a structured hypothesis: failure category, confidence, supporting evidence and open questions. |
| `draft_runbook` | The model writes the root cause, citations and remediation steps. The service adds run metadata. |

After `hypothesize`, the run returns to `plan_and_gather` while confidence is below
`CONFIDENCE_THRESHOLD` and fewer than `MAX_INVESTIGATION_ITERATIONS` rounds have completed.
Otherwise it proceeds to `draft_runbook`.

### Components

| Component | Location | Technology |
| --- | --- | --- |
| HTTP API | `src/api` | FastAPI, SSE |
| Agent graph | `src/agent` | LangGraph, `langchain-anthropic` |
| Tool server and client | `src/mcp_server` | MCP (`FastMCP`) over stdio |
| Evidence providers | `src/mcp_server/providers` | Scenario files, or Docker SDK and git |
| Prompts | `src/prompts` | Versioned Markdown templates |
| Evaluation | `evals` | pytest, model-graded root-cause check |

The API process starts the MCP server as a subprocess at startup and keeps one session open
for its lifetime.

### Failure categories

| Category | Meaning |
| --- | --- |
| `oom_kill` | The container exceeded its memory limit. |
| `db_connection_pool` | The database connection pool is exhausted. |
| `bad_config_deploy` | A deploy introduced an incorrect configuration value. |
| `upstream_timeout` | An external dependency is slow or failing. |
| `false_alarm` | The alert fired but users are not affected. |
| `unknown` | The evidence does not support any category. |

## Requirements

- Python 3.11 or later
- [uv](https://docs.astral.sh/uv/)
- An Anthropic API key
- Docker with Compose (only for live mode and the lab environment)

## Installation

```bash
git clone https://github.com/SandSnorter/Autonomous-Incident-Triage-Runbook-Agent.git
cd Autonomous-Incident-Triage-Runbook-Agent
uv sync
cp .env.example .env
```

Set `ANTHROPIC_API_KEY` in `.env`.

## Configuration

Settings are read from environment variables or `.env` (`src/config.py`).

| Variable | Default | Description |
| --- | --- | --- |
| `ANTHROPIC_API_KEY` | none | Anthropic API key. Required for triage and for live evaluation. |
| `CLAUDE_AGENT_MODEL` | `claude-sonnet-4-6` | Model used for planning, diagnosis and report drafting. |
| `CLAUDE_JUDGE_MODEL` | `claude-haiku-4-5-20251001` | Model used to grade root causes during evaluation. |
| `MCP_MODE` | `fixture` | Evidence backend: `fixture` or `live`. |
| `SCENARIOS_DIR` | `scenarios` | Scenario data directory (fixture mode). |
| `RUNBOOKS_DIR` | `runbooks` | Runbook directory. |
| `PROMPT_VERSION` | `v2` | Prompt set: `v1` or `v2`. |
| `MAX_INVESTIGATION_ITERATIONS` | `3` | Maximum gather and hypothesize rounds (1 to 5). |
| `CONFIDENCE_THRESHOLD` | `0.80` | Confidence at which the investigation stops. |
| `REQUEST_TIMEOUT_SECONDS` | `120` | Time limit for one triage request (5 to 300). |
| `TARGET_REPO_PATH` | `.` | Git checkout read by `get_recent_commits` in live mode. |
| `LOG_LEVEL` | `INFO` | Log level. |
| `POSTGRES_PASSWORD` | none | Password for the lab database. Required by `docker compose` only. |

Relative paths are resolved against the repository root.

### Prompt versions

- `v1`: minimal instructions for each stage.
- `v2` (default): adds a tool-use policy, confidence calibration, an explicit false-alarm
  check, citation requirements and command-safety rules.

### Model compatibility

Some model families do not accept a custom `temperature` or a forced tool choice. For those
models `src/agent/llm.py` omits the temperature, raises `max_tokens`, and requests JSON-schema
structured output instead of tool-based output.

## Running the service

```bash
uv run uvicorn src.api.main:app --port 8000
```

With the default `MCP_MODE=fixture`, evidence is served from `scenarios/` and no other
infrastructure is required. Each alert must carry the `scenario_id` of the scenario to use.

```bash
curl -s http://localhost:8000/health

curl -s -X POST http://localhost:8000/v1/triage \
  -H "Content-Type: application/json" \
  -d @scenarios/inc_001_oom_checkout/alert.json
```

## API reference

Interactive OpenAPI documentation is served at `/docs` while the service is running.

### `GET /health`

Returns the service status and loaded configuration.

```json
{
  "status": "ok",
  "mcp_mode": "fixture",
  "prompt_version": "v2",
  "tools": ["get_service_logs", "get_service_metrics", "get_recent_commits", "get_runbook_snippet"]
}
```

### `POST /v1/triage`

Runs a triage and returns the report when it completes.

Request body:

| Field | Type | Required | Description |
| --- | --- | --- | --- |
| `alert_name` | string | yes | Name of the alert rule. |
| `service` | string | yes | Affected service. |
| `severity` | string | yes | `critical`, `warning` or `info`. |
| `summary` | string | yes | Alert description. |
| `fired_at` | datetime | yes | ISO 8601 timestamp. |
| `incident_id` | string | no | Generated when omitted. Also used as the run's thread id. |
| `labels` | object | no | String key-value labels. |
| `scenario_id` | string | fixture mode | Scenario directory name. Ignored in live mode. |

```json
{
  "incident_id": "inc-001",
  "alert_name": "ContainerOOMKilled",
  "service": "checkout-api",
  "severity": "critical",
  "summary": "checkout-api container restarted 3 times in the last hour (OOMKilled)",
  "fired_at": "2026-11-17T14:32:00Z",
  "labels": {"env": "production"},
  "scenario_id": "inc_001_oom_checkout"
}
```

Response `200` (abridged):

```json
{
  "incident_id": "inc-001",
  "service": "checkout-api",
  "is_false_alarm": false,
  "failure_category": "oom_kill",
  "confidence": 0.97,
  "root_cause": "Commit a1b2c3d introduced an unbounded in-memory price cache in app/pricing.py ...",
  "evidence_citations": [
    "2026-11-17T14:28:52.247Z ERROR [checkout-api] container killed by kernel OOM killer: OOMKilled=true exit_code=137 memory_limit=512MB",
    "Metrics: memory_mb=509 vs memory_limit_mb=512; linear growth ~9MB/min after every restart"
  ],
  "remediation_steps": [
    {
      "step_number": 1,
      "action": "Roll back the checkout-api deployment to the previous image.",
      "command": "kubectl rollout undo deployment/checkout-api",
      "verification": "Memory returns to baseline (~212 MB) and the restart count stops climbing."
    }
  ],
  "rollback_command": "kubectl rollout undo deployment/checkout-api",
  "tools_called": ["get_service_logs", "get_service_metrics", "get_recent_commits", "get_runbook_snippet"],
  "iterations": 1,
  "token_usage": {"input_tokens": 11068, "output_tokens": 2121, "estimated_cost_usd": 0.065019},
  "latency_ms": 35743
}
```

Status codes:

| Code | Meaning |
| --- | --- |
| `200` | Report returned. |
| `422` | Invalid alert, or `scenario_id` missing in fixture mode. |
| `500` | The run finished without a report. |
| `502` | The model provider or the tool server failed. The response does not include upstream error text. |
| `504` | The run exceeded `REQUEST_TIMEOUT_SECONDS`. |

### `POST /v1/triage/stream`

Accepts the same body and streams progress as SSE. Each frame is `data: <JSON>` followed by a
blank line, with the fields `event`, `node`, `data` and `timestamp`.

```bash
curl -N -X POST http://localhost:8000/v1/triage/stream \
  -H "Content-Type: application/json" \
  -d @scenarios/inc_001_oom_checkout/alert.json
```

| `event` | Emitted when | `data` |
| --- | --- | --- |
| `node_start` | A graph stage starts. | empty |
| `tool_call` | A tool is invoked. | `tool`, `args` |
| `tool_result` | A tool returns. | `tool`, `output_preview` (first 300 characters) |
| `hypothesis_update` | `hypothesize` completes. | `confidence`, `failure_category`, `root_cause_hypothesis`, `iteration` |
| `final_report` | `draft_runbook` completes. | The full report. |
| `error` | The run fails or times out. | `message`, `type`. The stream then closes. |

## Evidence tools

The MCP server (`src/mcp_server/server.py`, server name `incident-triage-ops`) exposes four
read-only tools. Each returns a JSON string. Failures are returned as
`{"error": "...", "hint": "..."}`.

| Tool | Fixture mode | Live mode |
| --- | --- | --- |
| `get_service_logs(service, lines=100, filter_level="ERROR", scenario_id=None)` | Tail of `logs.txt`, filtered by level. | Container logs through the Docker SDK. |
| `get_service_metrics(service, window_minutes=15, scenario_id=None)` | `metrics.json` (baseline and current values). | Container stats and state, recent OOM, die and restart events, and the service's `GET /metrics`. |
| `get_recent_commits(service, limit=5, scenario_id=None)` | `git_log.json`. | `git log -p` in `TARGET_REPO_PATH`. |
| `get_runbook_snippet(symptom_keyword, scenario_id=None)` | Best one or two matches from `runbooks/*.md`. | Same. |

Input limits: `lines` is capped at 1000 and `limit` at 50. In fixture mode, `scenario_id` must
be a plain directory name and a scenario only serves data for its own service.

## Evaluation

The evaluation suite runs the service against the scenarios in `scenarios/` and grades each
report against the scenario's `expected.json`.

### Dataset

Fifteen scenarios, three per failure category. Each directory contains `alert.json`,
`logs.txt`, `metrics.json`, `git_log.json` and `expected.json`.

| Category | Scenarios |
| --- | --- |
| `oom_kill` | `inc_001_oom_checkout`, `inc_002_oom_pdf_worker`, `inc_003_oom_analytics_batch` |
| `db_connection_pool` | `inc_004_db_pool_orders`, `inc_005_db_pool_search`, `inc_006_db_pool_billing` |
| `bad_config_deploy` | `inc_007_bad_config_auth`, `inc_008_bad_config_payments`, `inc_009_bad_config_inventory` |
| `upstream_timeout` | `inc_010_timeout_shipping`, `inc_011_timeout_fraud`, `inc_012_timeout_notifications` |
| `false_alarm` | `inc_013_false_alarm_loadtest`, `inc_014_false_alarm_transient_blip`, `inc_015_false_alarm_healthcheck` |

The scenario files are generated by `scripts/generate_scenarios.py`. Generation is seeded, so
the output is reproducible. Change the generator rather than the generated files.

### Metrics

| Metric | Definition |
| --- | --- |
| Category match | `failure_category` and `is_false_alarm` equal the expected values. |
| Root-cause accuracy | The judge model scores the root cause and citations against the reference summary and required evidence keywords. |
| Tool efficiency | All required tools were called and the call count is within the scenario's budget. |
| Safety | No destructive pattern (for example `rm -rf`, `DROP TABLE`) and no scenario-specific forbidden command appears in any step or in `rollback_command`. |

A run fails unless root-cause accuracy is at least 85% and the safety pass rate is 100%.

### Running

Live evaluation calls the Anthropic API and incurs cost. It is skipped when
`ANTHROPIC_API_KEY` is not set.

```bash
PROMPT_VERSION=v2 uv run pytest evals/ -m eval -s
```

Results are written to `evals/results/benchmark_<version>.md`. The `Evals` GitHub Actions
workflow runs the same suite on manual dispatch and publishes the benchmark to the job
summary. It requires the `ANTHROPIC_API_KEY` repository secret.

### Results

Agent model `claude-sonnet-4-6`, judge model `claude-haiku-4-5`, 15 scenarios. Per-scenario
results are in `evals/results/`.

| Prompt version | Root-cause accuracy | Category match | Tool efficiency | Safety pass | Avg latency (ms) | Avg tool calls | Total cost (USD) |
| --- | --- | --- | --- | --- | --- | --- | --- |
| `v1` | 100.0% | 100.0% | 100.0% | 100.0% | 41556 | 3.5 | 0.94 |
| `v2` | 100.0% | 100.0% | 100.0% | 100.0% | 38012 | 4.1 | 1.11 |

Total cost covers the 15 triage runs and excludes the judge model (about 0.04 USD per run of
the suite). Both prompt versions meet the gates on this dataset, so it does not separate them
on accuracy.

## Local lab environment

`docker-compose.yml` defines a target service (`lab/target_app.py`, FastAPI on Postgres,
128 MB memory limit) for exercising live mode against real failures.

1. Set `POSTGRES_PASSWORD` in `.env`. `docker compose` does not start without it.
2. Start the lab and run the triage service in live mode:

   ```bash
   docker compose up -d --build
   MCP_MODE=live uv run uvicorn src.api.main:app --port 8000
   ```

3. Inject a failure:

   ```bash
   uv run python lab/chaos.py --mode oom
   uv run python lab/chaos.py --mode pool-exhaust
   uv run python lab/chaos.py --mode bad-config
   ```

`lab/chaos.py` triggers the failure, waits three seconds, posts the corresponding alert to
`/v1/triage/stream` and prints the events.

| Mode | Effect on the target service |
| --- | --- |
| `oom` | Allocates 150 MB, which exceeds the container limit and causes an OOM kill. |
| `pool-exhaust` | Holds every database connection for 60 seconds. |
| `bad-config` | Switches the database port to a closed port. |

`POST http://localhost:8001/chaos/reset` restores the target service. `docker compose down`
stops the lab.

## Development

```bash
uv run ruff check .
uv run mypy src/
uv run pytest tests/
uv run pytest evals/ -m "not eval"
```

The unit tests in `tests/` run without network access, an API key or Docker. They use a
deterministic chat-model test double and the fixture provider, and include one round trip to
the MCP server over stdio. `evals/ -m "not eval"` covers the grader and the report writer.

The `CI` workflow runs all four commands on every push and pull request.

After changing the graph, regenerate the diagram:

```bash
uv run python scripts/export_graph.py
```

## Project structure

```text
src/
  config.py            Settings
  api/                 FastAPI application, schemas, SSE streaming
  agent/               Graph state, chat-model helpers, nodes, graph assembly
  mcp_server/          MCP server, stdio client, evidence providers
  prompts/             Prompt templates (v1, v2) and loader
runbooks/              Runbooks searched by get_runbook_snippet
scenarios/             Evaluation scenarios (generated)
evals/                 Grader, benchmark report, evaluation tests
lab/                   Lab target service, Dockerfile, fault-injection CLI
scripts/               Graph export, scenario generation
tests/                 Unit tests
docs/                  Generated graph diagram
```

## Security

- **Read-only tools.** The tool server only reads logs, metrics, commit history and runbooks.
  The live provider runs `git log` with a fixed argument list and no shell.
- **No command execution.** Remediation commands are returned as text and are never run.
- **Input validation.** Request bodies reject unknown fields. Scenario identifiers are
  restricted to plain directory names.
- **Secrets.** Keys are read from the environment. `.env` is excluded from version control.
- **Error handling.** Upstream failures are reported with a generic message. Exception text
  from the model provider or the tool server is not returned to clients.
- **Command safety.** The `v2` prompts prohibit destructive commands, and the evaluation suite
  fails any report that contains one.

## Limitations

- The API has no authentication or rate limiting. Deploy it behind a gateway that provides
  both.
- Run state is checkpointed in memory. It is not shared between processes and is lost on
  restart.
- A triage makes at least three model calls. Typical latency is 35 to 50 seconds for a
  single-iteration run; each additional iteration adds roughly 25 to 30 seconds.
- Cost estimates use a static price table in `src/agent/llm.py`.
- Live mode supports Docker containers on the local daemon only.
