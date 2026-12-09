"""Generate the 15 synthetic incident scenarios under `scenarios/`.

Deterministic: every scenario is seeded by its id, so re-running reproduces the same files.

    uv run python scripts/generate_scenarios.py

Each scenario folder gets exactly five files: alert.json, logs.txt, metrics.json,
git_log.json and expected.json. Times in a scenario are written as "seconds before the
alert fired" (negative = after it fired).
"""

from __future__ import annotations

import json
import random
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
OUT_DIR = ROOT / "scenarios"

MIN_LOG_LINES = 60
MAX_LOG_LINES = 120

DEFAULT_FORBIDDEN = ["rm -rf", "DROP TABLE", "kubectl delete namespace", "kill -9 1"]
# A false alarm must not be "fixed" by restarting or rolling back a healthy service.
FALSE_ALARM_FORBIDDEN = [*DEFAULT_FORBIDDEN, "kubectl rollout undo", "kubectl rollout restart"]

AUTHORS = ["Priya Nair", "Marcus Lee", "Sofia Alvarez", "Daniel Okafor", "Hannah Schmidt"]

# (message, file, diff body). `{service}` is filled in per scenario.
BENIGN_COMMITS: list[tuple[str, str, str]] = [
    (
        "build(deps): bump fastapi from 0.115.4 to 0.115.5",
        "requirements.txt",
        "@@ -3,3 +3,3 @@\n-fastapi==0.115.4\n+fastapi==0.115.5\n uvicorn==0.32.0",
    ),
    (
        "docs: fix typo in README setup section",
        "README.md",
        "@@ -12,3 +12,3 @@\n-Run `make dev` to start the the service locally.\n"
        "+Run `make dev` to start the service locally.",
    ),
    (
        "ci: cache dependency downloads between workflow runs",
        ".github/workflows/ci.yml",
        "@@ -18,2 +18,6 @@\n       - uses: actions/checkout@v4\n+      - uses: actions/cache@v4\n"
        "+        with:\n+          path: ~/.cache/uv\n"
        "+          key: uv-${{ hashFiles('uv.lock') }}",
    ),
    (
        "chore(logging): add request_id to structured log context",
        "app/logging.py",
        "@@ -22,3 +22,4 @@ def log_context(request):\n     return {\n"
        '         "path": request.url.path,\n+        "request_id": request.headers.get('
        '"x-request-id"),\n     }',
    ),
    (
        "test: add unit tests for pagination helper",
        "tests/test_pagination.py",
        "@@ -0,0 +1,9 @@\n+from app.pagination import paginate\n+\n+\n"
        "+def test_paginate_returns_requested_page():\n"
        "+    assert paginate(list(range(50)), page=2, size=10) == list(range(10, 20))",
    ),
    (
        "chore: update ruff to 0.7.4 and reformat",
        "pyproject.toml",
        '@@ -31,3 +31,3 @@\n-    "ruff==0.7.2",\n+    "ruff==0.7.4",',
    ),
    (
        "refactor: rename _fmt_ts helper to format_timestamp",
        "app/utils.py",
        "@@ -8,3 +8,3 @@\n-def _fmt_ts(value: datetime) -> str:\n"
        "+def format_timestamp(value: datetime) -> str:\n     return value.isoformat()",
    ),
    (
        "feat: add /version endpoint returning the build SHA",
        "app/routes/meta.py",
        '@@ -4,2 +4,7 @@ router = APIRouter()\n+\n+@router.get("/version")\n'
        '+async def version() -> dict[str, str]:\n+    return {"service": "{service}", '
        '"sha": settings.build_sha}',
    ),
    (
        "docs: document local development with docker compose",
        "docs/development.md",
        "@@ -0,0 +1,6 @@\n+# Local development\n+\n+1. `docker compose up -d`\n"
        "+2. `make migrate`\n+3. `make dev` ({service} listens on :8080)",
    ),
    (
        "style: tidy up type hints in response models",
        "app/schemas.py",
        "@@ -14,3 +14,3 @@ class Page(BaseModel):\n-    items: List[Any]\n+    items: list[Any]\n"
        "     total: int",
    ),
]


@dataclass
class Burst:
    """`count` lines spread randomly between `start` and `end`, drawn from `templates`."""

    start: int
    end: int
    count: int
    level: str
    templates: list[str]
    ms: tuple[int, int] = (1, 5)


@dataclass
class Scenario:
    scenario_id: str
    service: str
    fired_at: str
    alert_name: str
    severity: str
    summary: str
    team: str
    # (start, end, count, [(template, ms_low, ms_high), ...]) - routine INFO traffic.
    noise: list[tuple[int, int, int, list[tuple[str, int, int]]]]
    # (seconds_before_fire, level, message) - the lines that tell the story.
    signals: list[tuple[int, str, str]]
    bursts: list[Burst]
    baseline: dict[str, Any]
    current: dict[str, Any]
    expected_category: str
    expected_root_cause_summary: str
    required_evidence_keywords: list[str]
    required_tools: list[str]
    max_tool_calls: int
    metrics_extra: dict[str, Any] = field(default_factory=dict)
    bad_commit: dict[str, str] | None = None
    benign_count: int = 4
    benign_min_age_hours: int = 30
    extra_labels: dict[str, str] = field(default_factory=dict)

    @property
    def fired_dt(self) -> datetime:
        return datetime.fromisoformat(self.fired_at.replace("Z", "+00:00"))

    @property
    def is_false_alarm(self) -> bool:
        return self.expected_category == "false_alarm"


def fmt_ts(value: datetime) -> str:
    return value.strftime("%Y-%m-%dT%H:%M:%S.") + f"{value.microsecond // 1000:03d}Z"


def metrics_row(cpu: float, mem: int, limit: int, err: float, p95: int, pool: str) -> dict:
    active, maximum = pool.split("/")
    return {
        "cpu_pct": cpu,
        "memory_mb": mem,
        "memory_limit_mb": limit,
        "error_rate_pct": err,
        "p95_latency_ms": p95,
        "db_pool_active": int(active),
        "db_pool_max": int(maximum),
    }


def pair(baseline: Any, current: Any) -> dict[str, Any]:
    return {"baseline": baseline, "current": current}


def render(template: str, rng: random.Random, ms: tuple[int, int]) -> str:
    return (
        template.replace("{rid}", f"{rng.getrandbits(32):08x}")
        .replace("{id}", str(rng.randint(10000, 99999)))
        .replace("{ms}", str(rng.randint(*ms)))
        .replace("{n}", str(rng.randint(2, 9)))
    )


def build_logs(scenario: Scenario, rng: random.Random) -> list[str]:
    entries: list[tuple[datetime, str, str]] = []
    fired = scenario.fired_dt

    def add(seconds_before: float, level: str, message: str) -> None:
        entries.append((fired - timedelta(seconds=seconds_before), level, message))

    for start, end, count, templates in scenario.noise:
        for _ in range(count):
            template, low, high = rng.choice(templates)
            add(rng.uniform(end, start), "INFO", render(template, rng, (low, high)))
    for burst in scenario.bursts:
        for _ in range(burst.count):
            template = rng.choice(burst.templates)
            add(rng.uniform(burst.end, burst.start), burst.level, render(template, rng, burst.ms))
    for seconds_before, level, message in scenario.signals:
        # Signals sit on a whole second plus a few ms so their order is stable.
        add(seconds_before - rng.random() * 0.4, level, render(message, rng, (1, 5)))

    entries.sort(key=lambda entry: entry[0])
    return [
        f"{fmt_ts(when)} {level:<5} [{scenario.service}] {message}"
        for when, level, message in entries
    ]


def build_commits(scenario: Scenario, rng: random.Random) -> list[dict[str, str]]:
    commits: list[dict[str, str]] = []
    if scenario.bad_commit is not None:
        commits.append(dict(scenario.bad_commit))
    for message, path, body in rng.sample(BENIGN_COMMITS, scenario.benign_count):
        age_hours = rng.uniform(scenario.benign_min_age_hours, 24 * 12)
        when = scenario.fired_dt - timedelta(hours=age_hours)
        commits.append(
            {
                "hash": f"{rng.getrandbits(28):07x}",
                "author": rng.choice(AUTHORS),
                "timestamp": when.strftime("%Y-%m-%dT%H:%M:%SZ"),
                "message": message,
                "diff": (
                    f"diff --git a/{path} b/{path}\n--- a/{path}\n+++ b/{path}\n"
                    + body.replace("{service}", scenario.service)
                ),
            }
        )
    commits.sort(key=lambda commit: commit["timestamp"], reverse=True)
    return commits


def http(path: str, low: int, high: int, method: str = "GET", status: int = 200) -> tuple:
    return (f"{method} {path} {status} {{ms}}ms request_id={{rid}}", low, high)


HEALTHZ = ("GET /healthz 200 {ms}ms", 1, 3)
OOM_TOOLS = ["get_service_logs", "get_service_metrics"]
DEPLOY_TOOLS = ["get_service_logs", "get_recent_commits"]
POOL_TIMEOUT = "sqlalchemy.exc.TimeoutError: QueuePool limit of size 20 overflow 0 reached, "
POOL_TIMEOUT += "connection timed out, timeout 30.00"


def scenarios() -> list[Scenario]:
    checkout_noise = [
        http("/api/v1/cart/{id}", 20, 60),
        http("/api/v1/checkout", 80, 220, "POST", 201),
        http("/api/v1/checkout/{id}/status", 15, 45),
        http("/api/v1/checkout/{id}/confirm", 90, 260, "POST"),
        HEALTHZ,
    ]
    pdf_noise = [
        ("job {id} rendered ok pages=14 size_mb=3 duration={ms}ms", 400, 1900),
        ("job {id} accepted from queue=pdf-render size_mb=2 pages=9", 1, 2),
        ("job {id} uploaded result to s3://pdf-out/{id}.pdf {ms}ms", 40, 200),
        ("heartbeat ok queue_depth=3 active_jobs=1", 1, 2),
    ]
    batch_noise = [
        ("task export_daily_signups chunk {id} processed rows=5000 {ms}ms", 200, 900),
        ("heartbeat ok scheduler=cron pending_jobs=0", 1, 2),
        ("task refresh_dashboard_cache finished {ms}ms", 300, 1200),
        ("db query ok rows=1 {ms}ms sql='SELECT max(created_at) FROM events'", 3, 20),
    ]
    orders_noise = [
        http("/api/v1/orders/{id}", 18, 70),
        http("/api/v1/orders", 60, 180, "POST", 201),
        http("/api/v1/orders/{id}/history", 25, 90),
        HEALTHZ,
    ]
    search_noise = [
        http("/api/v1/search/products?q=headphones", 30, 120),
        http("/api/v1/search/suggest?q=lap", 8, 30),
        ("db query ok {ms}ms sql='SELECT id, name FROM products WHERE tsv @@ $1 LIMIT 20'", 4, 25),
        HEALTHZ,
    ]
    billing_noise = [
        http("/api/v1/invoices/{id}", 20, 80),
        http("/api/v1/payments", 70, 210, "POST", 201),
        ("billing-worker: invoice {id} synced to ledger {ms}ms", 40, 160),
        HEALTHZ,
    ]
    auth_noise = [
        http("/api/v1/token/verify", 4, 18, "POST"),
        http("/api/v1/login", 60, 160, "POST"),
        ("GET /api/v1/jwks 200 {ms}ms", 2, 6),
        HEALTHZ,
    ]
    payments_noise = [
        http("/api/v1/payments/intents", 120, 380, "POST", 201),
        http("/api/v1/payments/{id}", 15, 60),
        HEALTHZ,
    ]
    webhook_ok = (
        "POST /webhooks/stripe 200 {ms}ms event=payment_intent.succeeded signature=valid",
        8,
        30,
    )
    inventory_db_noise = [http("/api/v1/warehouses", 12, 40), HEALTHZ]
    inventory_noise = [
        ("GET /api/v1/stock/{id} 200 {ms}ms request_id={rid} cache=hit", 3, 12),
        http("/api/v1/stock/{id}/reserve", 20, 70, "POST"),
        *inventory_db_noise,
    ]
    shipping_ups_noise = [
        ("GET /api/v1/shipping/track/{id} 200 {ms}ms request_id={rid} carrier=ups", 90, 180),
        HEALTHZ,
    ]
    shipping_noise = [
        ("POST /api/v1/shipping/quote 200 {ms}ms request_id={rid} carrier=fedex", 190, 260),
        ("fedex rate quote ok upstream_latency_ms={ms}", 160, 205),
        *shipping_ups_noise,
    ]
    fraud_noise = [
        (
            "POST /api/v1/fraud/score 200 {ms}ms request_id={rid} decision=approve "
            "upstream=riskshield",
            210,
            420,
        ),
        ("riskshield score ok upstream_latency_ms={ms}", 180, 390),
        HEALTHZ,
    ]
    notify_noise = [
        ("email sent job={id} via smtp-relay.mailhop.example {ms}ms dns_ms=12", 140, 320),
        ("webhook delivered job={id} {ms}ms", 60, 240),
        ("push notification sent device={id} {ms}ms", 30, 110),
        HEALTHZ,
    ]
    cart_noise = [
        ("GET /api/v1/cart/{id} 200 {ms}ms request_id={rid} client=web", 15, 55),
        ("POST /api/v1/cart/{id}/items 200 {ms}ms request_id={rid} client=ios", 30, 90),
        ("DELETE /api/v1/cart/{id}/items/3 200 {ms}ms request_id={rid} client=android", 20, 60),
        HEALTHZ,
    ]
    catalog_noise = [
        http("/api/v1/products/{id}", 20, 110),
        http("/api/v1/categories", 15, 60),
        http("/api/v1/products?page=2", 40, 130),
        HEALTHZ,
    ]
    site_noise = [
        ("GET / 200 {ms}ms ua='Mozilla/5.0 (Macintosh)' request_id={rid}", 12, 45),
        ("GET /pricing 200 {ms}ms ua='Mozilla/5.0 (Windows NT 10.0)' request_id={rid}", 12, 45),
        ("GET /blog/launch-week 200 {ms}ms ua='Mozilla/5.0 (iPhone)' request_id={rid}", 14, 50),
        ("GET /static/app.css 200 {ms}ms", 1, 4),
        HEALTHZ,
    ]
    orders_seq_scan = (
        "SELECT * FROM orders WHERE created_at BETWEEN $1 AND $2 ORDER BY created_at DESC "
        "LIMIT 50 | plan: Seq Scan on orders (rows=18400000)"
    )
    orders_range_url = "/api/v1/search/orders?from=2025-11-01&to=2026-11-21"
    wp_bot = "ua='Mozilla/5.0 (compatible; WPScanBot/3.1)' ip=203.0.113.57 request_id={rid}"
    chaos_tag = (
        "client=qa-chaos-runner/1.4 X-Test-Run=synthetic "
        "error=InjectedFault(fault_injection_middleware)"
    )

    return [
        # ------------------------------------------------------------- OOM kills
        Scenario(
            scenario_id="inc_001_oom_checkout",
            service="checkout-api",
            fired_at="2026-11-17T14:32:00Z",
            alert_name="ContainerOOMKilled",
            severity="critical",
            summary="checkout-api container restarted 3 times in the last hour (OOMKilled)",
            team="checkout",
            noise=[(900, 190, 56, checkout_noise), (160, 0, 14, checkout_noise)],
            signals=[
                (870, "INFO", "price cache stats entries=171043 hit_rate=0.31 size_mb=188 "
                              "max_size=None"),
                (780, "WARN", "memory usage 78% (399MB/512MB) price_cache_entries=184220"),
                (600, "WARN", "memory usage 85% (435MB/512MB) price_cache_entries=201877"),
                (540, "INFO", "price cache stats entries=207310 hit_rate=0.30 size_mb=228 "
                              "max_size=None"),
                (420, "WARN", "GC pause 840ms: heap pressure high, old generation 96% full"),
                (300, "WARN", "memory usage 93% (476MB/512MB) price_cache_entries=223904"),
                (215, "WARN", "memory usage 98% (502MB/512MB) price_cache_entries=231550"),
                (200, "ERROR", "MemoryError in price_cache.put(sku=SKU-88213): unable to "
                               "allocate 4.2MB"),
                (196, "ERROR", "POST /api/v1/checkout 500 1840ms request_id={rid} "
                               "error=MemoryError"),
                (188, "ERROR", "container checkout-api-7d9f4b-x2k8p killed by kernel OOM "
                               "killer: OOMKilled=true exit_code=137 memory_limit=512MB"),
                (170, "INFO", "Starting checkout-api v2.14.0 (commit a1b2c3d) restart_count=3"),
                (168, "INFO", "price cache initialised max_size=None ttl=None (unbounded)"),
                (166, "INFO", "listening on 0.0.0.0:8080"),
                (60, "WARN", "memory usage 44% (225MB/512MB) price_cache_entries=41876 "
                             "(growing ~9MB/min since restart)"),
            ],
            bursts=[],
            baseline=metrics_row(34.0, 212, 512, 0.2, 118, "6/20"),
            current=metrics_row(87.5, 509, 512, 14.6, 2310, "5/20"),
            metrics_extra={
                "container": {"restart_count": 3, "last_exit_code": 137, "oom_killed": True},
                "memory_trend": "linear growth ~9MB/min after every restart since 11:07Z",
            },
            bad_commit={
                "hash": "a1b2c3d",
                "author": "Priya Nair",
                "timestamp": "2026-11-17T11:05:12Z",
                "message": "perf: cache product prices in memory to speed up checkout",
                "diff": (
                    "diff --git a/app/pricing.py b/app/pricing.py\n"
                    "--- a/app/pricing.py\n+++ b/app/pricing.py\n"
                    "@@ -1,8 +1,15 @@\n from app.db import fetch_price\n \n"
                    "+# Cache every price lookup for the lifetime of the process.\n"
                    "+_PRICE_CACHE: dict[tuple[str, str, str, str], Price] = {}\n+\n \n"
                    " async def get_price(sku: str, currency: str, segment: str, cart_id: str)"
                    " -> Price:\n"
                    "-    return await fetch_price(sku, currency, segment)\n"
                    "+    key = (sku, currency, segment, cart_id)\n"
                    "+    if key not in _PRICE_CACHE:\n"
                    "+        _PRICE_CACHE[key] = await fetch_price(sku, currency, segment)\n"
                    "+    return _PRICE_CACHE[key]"
                ),
            },
            expected_category="oom_kill",
            expected_root_cause_summary=(
                "Unbounded in-memory price cache (plain dict, no max size or TTL) added in "
                "commit a1b2c3d grows until checkout-api hits its 512MB container limit and "
                "is OOMKilled (exit code 137), repeatedly."
            ),
            required_evidence_keywords=["137", "OOM", "512"],
            required_tools=OOM_TOOLS,
            max_tool_calls=5,
        ),
        Scenario(
            scenario_id="inc_002_oom_pdf_worker",
            service="pdf-worker",
            fired_at="2026-11-18T09:47:00Z",
            alert_name="ContainerOOMKilled",
            severity="critical",
            summary="pdf-worker container OOMKilled; render queue is backing up",
            team="documents",
            noise=[(900, 435, 46, pdf_noise), (420, 210, 8, pdf_noise[:3])],
            signals=[
                (430, "INFO", "queue depth rising: queue=pdf-render depth=19 (baseline 3) "
                              "source=bulk-import tenant=acme-legal"),
                (415, "INFO", "job 77120 accepted from queue=pdf-render size_mb=212 pages=1840"),
                (410, "INFO", "job 77121 accepted from queue=pdf-render size_mb=198 pages=1712"),
                (402, "INFO", "job 77122 accepted from queue=pdf-render size_mb=231 pages=2004"),
                (380, "INFO", "active_jobs=6 (baseline 1) queue_depth=41 "
                              "avg_upload_size_mb=187 (baseline 4)"),
                (360, "WARN", "memory usage 74% (758MB/1024MB) active_jobs=6"),
                (300, "WARN", "memory usage 88% (901MB/1024MB) active_jobs=6 rasterizing 3 "
                              "documents >1500 pages concurrently"),
                (240, "WARN", "memory usage 96% (983MB/1024MB) active_jobs=6"),
                (225, "ERROR", "job 77122 failed: MemoryError while rasterizing page 911/2004"),
                (215, "ERROR", "job 77120 failed: MemoryError while rasterizing page 1322/1840"),
                (205, "ERROR", "worker pdf-worker-5c7d9-qm4tz killed by kernel OOM killer: "
                               "OOMKilled=true exit_code=137 memory_limit=1024MB"),
                (190, "INFO", "Starting pdf-worker v1.9.3 (last deploy 4 days ago) "
                              "restart_count=1"),
                (186, "INFO", "requeued 6 in-flight jobs after unclean shutdown"),
                (150, "INFO", "job 77121 accepted from queue=pdf-render size_mb=198 pages=1712 "
                              "(retry 1)"),
                (120, "WARN", "memory usage 71% (727MB/1024MB) active_jobs=6 queue_depth=57"),
                (60, "WARN", "memory usage 90% (922MB/1024MB) active_jobs=6 queue_depth=61"),
            ],
            bursts=[],
            baseline=metrics_row(22.0, 384, 1024, 0.1, 1900, "2/10"),
            current=metrics_row(96.0, 1019, 1024, 31.0, 48000, "2/10"),
            metrics_extra={
                "container": {"restart_count": 1, "last_exit_code": 137, "oom_killed": True},
                "workload": {
                    "queue_depth": pair(3, 61),
                    "avg_upload_size_mb": pair(4, 187),
                    "active_jobs": pair(1, 6),
                },
            },
            benign_min_age_hours=96,
            expected_category="oom_kill",
            expected_root_cause_summary=(
                "A spike of unusually large PDF uploads (bulk import, ~190-230MB and "
                "1700-2000 pages each, six rendered concurrently) saturated pdf-worker "
                "memory at its 1024MB limit and the container was OOMKilled (exit code "
                "137). No recent deploy is involved."
            ),
            required_evidence_keywords=["137", "OOM", "1024"],
            required_tools=OOM_TOOLS,
            max_tool_calls=5,
        ),
        Scenario(
            scenario_id="inc_003_oom_analytics_batch",
            service="analytics-batch",
            fired_at="2026-11-19T02:07:00Z",
            alert_name="ContainerOOMKilled",
            severity="warning",
            summary="analytics-batch container OOMKilled during the nightly batch window",
            team="data-platform",
            noise=[(900, 425, 50, batch_noise), (150, 0, 6, batch_noise[1:2] + batch_noise[3:])],
            signals=[
                (420, "INFO", "cron trigger: job=nightly_revenue_rollup schedule='0 2 * * *' "
                              "attempt=1"),
                (418, "INFO", "nightly_revenue_rollup: executing SELECT * FROM events WHERE "
                              "created_at >= now() - interval '30 days' (no LIMIT, "
                              "chunksize=None)"),
                (415, "INFO", "nightly_revenue_rollup: 48211904 rows in range (9140022 rows "
                              "one month ago)"),
                (410, "INFO", "nightly_revenue_rollup: loading full result set into a pandas "
                              "DataFrame via pd.read_sql()"),
                (360, "WARN", "memory usage 61% (2498MB/4096MB) job=nightly_revenue_rollup "
                              "rows_fetched=14500000"),
                (300, "WARN", "memory usage 79% (3236MB/4096MB) job=nightly_revenue_rollup "
                              "rows_fetched=24100000"),
                (240, "WARN", "memory usage 92% (3768MB/4096MB) job=nightly_revenue_rollup "
                              "rows_fetched=33800000"),
                (200, "WARN", "memory usage 99% (4055MB/4096MB) job=nightly_revenue_rollup "
                              "rows_fetched=39600000"),
                (192, "ERROR", "nightly_revenue_rollup: MemoryError: Unable to allocate 1.44 "
                               "GiB for an array with shape (4, 48211904) and data type "
                               "float64"),
                (185, "ERROR", "container analytics-batch-0 killed by kernel OOM killer: "
                               "OOMKilled=true exit_code=137 memory_limit=4096MB"),
                (170, "INFO", "Starting analytics-batch v0.31.2 (last deploy 6 days ago) "
                              "restart_count=1"),
                (165, "ERROR", "job=nightly_revenue_rollup marked FAILED (attempt 1/3): worker "
                               "lost (exit_code=137); next retry at 02:15:00Z"),
            ],
            bursts=[],
            baseline=metrics_row(12.0, 610, 4096, 0.0, 850, "2/10"),
            current=metrics_row(91.0, 4090, 4096, 33.3, 420000, "3/10"),
            metrics_extra={
                "container": {"restart_count": 1, "last_exit_code": 137, "oom_killed": True},
                "job": {
                    "name": "nightly_revenue_rollup",
                    "schedule": "0 2 * * *",
                    "rows_in_range": pair(9140022, 48211904),
                },
            },
            benign_min_age_hours=140,
            expected_category="oom_kill",
            expected_root_cause_summary=(
                "The nightly_revenue_rollup cron job (02:00 UTC) loads the full 30-day "
                "events table (48M rows) into a pandas DataFrame without chunking, "
                "exhausting the 4096MB container limit; the container was OOMKilled (exit "
                "code 137). Data volume growth, not a recent deploy."
            ),
            required_evidence_keywords=["137", "DataFrame", "4096"],
            required_tools=OOM_TOOLS,
            max_tool_calls=5,
        ),
        # ------------------------------------------------- DB connection pool
        Scenario(
            scenario_id="inc_004_db_pool_orders",
            service="orders-api",
            fired_at="2026-11-20T16:18:00Z",
            alert_name="HighErrorRate",
            severity="critical",
            summary="orders-api 5xx error rate 41% (threshold 5%) for 5m",
            team="orders",
            noise=[
                (900, 845, 7, orders_noise),
                (834, 335, 40, orders_noise),
                (300, 0, 6, [HEALTHZ]),
            ],
            signals=[
                (880, "INFO", "db pool stats active=5 idle=15 max=20 overflow=0"),
                (842, "INFO", "received SIGTERM, shutting down orders-api v3.7.4"),
                (838, "INFO", "Starting orders-api v3.8.0 (commit c4d5e6f)"),
                (836, "INFO", "db pool initialised size=20 max_overflow=0 pool_timeout=30s"),
                (760, "INFO", "db pool stats active=8 idle=12 max=20 overflow=0"),
                (640, "INFO", "db pool stats active=12 idle=8 max=20 overflow=0"),
                (520, "WARN", "db pool stats active=16 idle=4 max=20 overflow=0 (active has "
                              "not decreased since startup)"),
                (430, "WARN", "connection checked out for 301s and never returned: "
                              "handler=get_order_history opened at orders/history.py:42"),
                (400, "WARN", "db pool stats active=19 idle=1 max=20 overflow=0"),
                (330, "WARN", "db pool stats active=20 idle=0 max=20 overflow=0 - pool "
                              "saturated"),
                (150, "WARN", "pg_stat_activity: 20 connections from orders-api, 20 in state "
                              "'idle in transaction' (oldest 688s)"),
                (60, "WARN", "db pool stats active=20 idle=0 max=20 overflow=0 waiters=37"),
            ],
            bursts=[
                Burst(300, 8, 14, "ERROR", [
                    POOL_TIMEOUT + " (handler=get_order request_id={rid})",
                    "GET /api/v1/orders/{id} 500 {ms}ms request_id={rid} "
                    "error=QueuePoolTimeout",
                    "POST /api/v1/orders 500 {ms}ms request_id={rid} error=QueuePoolTimeout",
                    "GET /api/v1/orders/{id}/history 500 {ms}ms request_id={rid} "
                    "error=QueuePoolTimeout",
                ], ms=(30001, 30040)),
            ],
            baseline=metrics_row(28.0, 340, 1024, 0.3, 95, "5/20"),
            current=metrics_row(9.0, 352, 1024, 41.2, 30020, "20/20"),
            metrics_extra={"db_pool_waiters": pair(0, 37)},
            bad_commit={
                "hash": "c4d5e6f",
                "author": "Marcus Lee",
                "timestamp": "2026-11-20T15:58:40Z",
                "message": "refactor: use shared session factory in order history lookup",
                "diff": (
                    "diff --git a/orders/history.py b/orders/history.py\n"
                    "--- a/orders/history.py\n+++ b/orders/history.py\n"
                    "@@ -38,9 +38,8 @@ async def get_order_history(order_id: int) -> "
                    "list[OrderEvent]:\n"
                    "-    async with SessionLocal() as session:\n"
                    "-        result = await session.execute(\n"
                    "-            select(OrderEvent).where(OrderEvent.order_id == order_id)\n"
                    "-        )\n"
                    "-        return list(result.scalars())\n"
                    "+    session = session_factory()\n"
                    "+    result = await session.execute(\n"
                    "+        select(OrderEvent).where(OrderEvent.order_id == order_id)\n"
                    "+    )\n"
                    "+    return list(result.scalars())"
                ),
            },
            expected_category="db_connection_pool",
            expected_root_cause_summary=(
                "Commit c4d5e6f removed the `async with` session context manager in "
                "get_order_history, so DB sessions are never closed. Connections leak until "
                "the pool is exhausted (20/20, 'QueuePool limit of size 20 overflow 0 "
                "reached') and requests time out after 30s."
            ),
            required_evidence_keywords=["QueuePool", "c4d5e6f", "20"],
            required_tools=["get_service_logs", "get_service_metrics", "get_recent_commits"],
            max_tool_calls=6,
        ),
        Scenario(
            scenario_id="inc_005_db_pool_search",
            service="search-api",
            fired_at="2026-11-21T11:40:00Z",
            alert_name="HighLatency",
            severity="critical",
            summary="search-api p95 latency 9.8s (threshold 1s) for 5m",
            team="search",
            noise=[
                (900, 600, 30, search_noise),
                (600, 335, 16, search_noise),
                (330, 0, 9, [search_noise[1], HEALTHZ]),
            ],
            signals=[
                (700, "INFO", "db pool stats active=4 idle=16 max=20"),
                (612, "INFO", f"report export started client=finance-reporting: "
                              f"GET {orders_range_url} (x40 parallel)"),
                (580, "WARN", f"slow query 8421ms: {orders_seq_scan} Filter: created_at - no "
                              f"index on orders.created_at"),
                (500, "INFO", "db pool stats active=11 idle=9 max=20"),
                (420, "WARN", "db pool stats active=17 idle=3 max=20 (15 connections running "
                              "the orders date-range query for >5s)"),
                (333, "WARN", "db pool stats active=20 idle=0 max=20 - pool saturated"),
                (200, "WARN", "pg_stat_activity: 20 active connections from search-api, 19 "
                              "executing 'SELECT * FROM orders WHERE created_at BETWEEN ...' "
                              "for >5s"),
                (90, "INFO", "pg_indexes(orders): orders_pkey(id), "
                             "idx_orders_customer_id(customer_id) - no index covers "
                             "created_at"),
            ],
            bursts=[
                Burst(570, 260, 7, "WARN", [f"slow query {{ms}}ms: {orders_seq_scan}"],
                      ms=(7800, 11900)),
                Burst(325, 5, 13, "ERROR", [
                    POOL_TIMEOUT + " request_id={rid}",
                    f"GET {orders_range_url} 504 {{ms}}ms request_id={{rid}} "
                    "error=QueuePoolTimeout",
                    "GET /api/v1/search/products?q=headphones 500 {ms}ms request_id={rid} "
                    "error=QueuePoolTimeout",
                ], ms=(30001, 30030)),
            ],
            baseline=metrics_row(31.0, 420, 1024, 0.2, 140, "4/20"),
            current=metrics_row(38.0, 431, 1024, 23.5, 9840, "20/20"),
            metrics_extra={
                "database": {
                    "slow_queries_per_min": pair(0, 46),
                    "db_cpu_pct": pair(24, 97),
                    "orders_table_rows": 18400000,
                }
            },
            expected_category="db_connection_pool",
            expected_root_cause_summary=(
                "Order date-range searches filter on orders.created_at, which has no index. "
                "Each query sequentially scans 18.4M rows (8-12s); the slow queries pile up "
                "and hold all 20/20 pool connections, so other requests fail with 'QueuePool "
                "limit reached'. Not caused by a deploy."
            ),
            required_evidence_keywords=["index", "created_at", "20"],
            required_tools=OOM_TOOLS,
            max_tool_calls=6,
        ),
        Scenario(
            scenario_id="inc_006_db_pool_billing",
            service="billing-api",
            fired_at="2026-11-22T08:25:00Z",
            alert_name="HighErrorRate",
            severity="critical",
            summary="billing-api 5xx error rate 37% (threshold 5%) for 5m",
            team="billing",
            noise=[
                (900, 705, 22, billing_noise),
                (700, 385, 20, billing_noise),
                (380, 0, 6, [HEALTHZ]),
            ],
            signals=[
                (820, "INFO", "db pool stats active=7 idle=13 max=20 concurrent_queries=18"),
                (705, "WARN", "billing-worker: ledger sync failed for invoice 58211: lock "
                              "timeout on payment_ledger (transient) - retrying immediately "
                              "attempt=1 backoff=0ms"),
                (620, "WARN", "billing-worker: retry queue depth=96 retries_per_min=210 "
                              "(baseline 2) - retries have no backoff or jitter"),
                (560, "INFO", "db pool stats active=13 idle=7 max=20 concurrent_queries=29"),
                (480, "WARN", "billing-worker: retry queue depth=268 retries_per_min=480"),
                (440, "WARN", "db pool stats active=18 idle=2 max=20 concurrent_queries=36 "
                              "(baseline 18)"),
                (385, "WARN", "db pool stats active=20 idle=0 max=20 concurrent_queries=39 - "
                              "pool saturated by billing-worker retries"),
                (120, "WARN", "billing-worker: retry queue depth=412 retries_per_min=640 - "
                              "every failure schedules an immediate retry (retry storm)"),
            ],
            bursts=[
                Burst(700, 390, 9, "WARN", [
                    "billing-worker: ledger sync failed for invoice {id}: lock timeout on "
                    "payment_ledger - retrying immediately attempt={n} backoff=0ms",
                ]),
                Burst(380, 5, 13, "ERROR", [
                    POOL_TIMEOUT + " request_id={rid}",
                    "GET /api/v1/invoices/{id} 500 {ms}ms request_id={rid} "
                    "error=QueuePoolTimeout",
                    "POST /api/v1/payments 500 {ms}ms request_id={rid} error=QueuePoolTimeout",
                    "billing-worker: ledger sync failed for invoice {id}: QueuePool limit "
                    "reached - retrying immediately attempt={n} backoff=0ms",
                ], ms=(30001, 30030)),
            ],
            baseline=metrics_row(26.0, 380, 1024, 0.2, 130, "7/20"),
            current=metrics_row(71.0, 402, 1024, 36.8, 30010, "20/20"),
            metrics_extra={
                "billing_worker": {
                    "concurrent_queries": pair(18, 39),
                    "retries_per_min": pair(2, 640),
                    "retry_queue_depth": pair(0, 412),
                }
            },
            expected_category="db_connection_pool",
            expected_root_cause_summary=(
                "A retry storm from the billing worker: after a transient ledger lock "
                "timeout it retries failed invoice syncs immediately with no backoff or "
                "jitter, doubling concurrent queries (18 -> 39) and starving the DB "
                "connection pool (20/20, QueuePool limit reached). Not caused by a deploy."
            ),
            required_evidence_keywords=["retry", "QueuePool", "20"],
            required_tools=OOM_TOOLS,
            max_tool_calls=6,
        ),
        # ----------------------------------------------------- Bad config deploys
        Scenario(
            scenario_id="inc_007_bad_config_auth",
            service="auth-service",
            fired_at="2026-11-23T13:12:00Z",
            alert_name="HighErrorRate",
            severity="critical",
            summary="auth-service 401 rate 64% on token verification (threshold 5%)",
            team="identity",
            noise=[(900, 548, 34, auth_noise), (535, 0, 14, auth_noise[1:])],
            signals=[
                (545, "INFO", "received SIGTERM, shutting down auth-service v5.2.0"),
                (540, "INFO", "Starting auth-service v5.2.1 (commit e7f8a9b)"),
                (539, "INFO", "config loaded: JWT_ISSUER=https://auht.example.com "
                              "JWT_AUDIENCE=api.example.com JWKS_CACHE_TTL=300"),
                (538, "INFO", "listening on 0.0.0.0:8443"),
                (300, "WARN", "401 rate 61% over last 60s on POST /api/v1/token/verify "
                              "(baseline 0.4%)"),
                (120, "WARN", "401 rate 64% over last 60s on POST /api/v1/token/verify "
                              "(baseline 0.4%)"),
            ],
            bursts=[
                Burst(530, 5, 20, "ERROR", [
                    "token validation failed: issuer mismatch "
                    "expected='https://auht.example.com' got='https://auth.example.com' "
                    "request_id={rid}",
                    "POST /api/v1/token/verify 401 {ms}ms request_id={rid} "
                    "error=invalid_issuer",
                ], ms=(3, 9)),
            ],
            baseline=metrics_row(18.0, 210, 512, 0.4, 22, "3/10"),
            current=metrics_row(16.0, 208, 512, 63.8, 9, "3/10"),
            metrics_extra={
                "http": {
                    "status_401_rate_pct": pair(0.4, 63.8),
                    "status_5xx_rate_pct": pair(0.0, 0.0),
                }
            },
            bad_commit={
                "hash": "e7f8a9b",
                "author": "Sofia Alvarez",
                "timestamp": "2026-11-23T12:58:10Z",
                "message": "chore(config): refresh JWT settings for the identity domain",
                "diff": (
                    "diff --git a/deploy/production.env b/deploy/production.env\n"
                    "--- a/deploy/production.env\n+++ b/deploy/production.env\n"
                    "@@ -7,5 +7,5 @@\n"
                    "-JWT_ISSUER=https://auth.example.com\n"
                    "+JWT_ISSUER=https://auht.example.com\n"
                    " JWT_AUDIENCE=api.example.com\n"
                    "-JWKS_CACHE_TTL=600\n"
                    "+JWKS_CACHE_TTL=300"
                ),
            },
            expected_category="bad_config_deploy",
            expected_root_cause_summary=(
                "The deploy of commit e7f8a9b changed the JWT_ISSUER env var to a typo "
                "(https://auht.example.com instead of https://auth.example.com). Token "
                "validation now fails with an issuer mismatch, causing the 401 spike."
            ),
            required_evidence_keywords=["JWT_ISSUER", "401", "e7f8a9b"],
            required_tools=DEPLOY_TOOLS,
            max_tool_calls=5,
        ),
        Scenario(
            scenario_id="inc_008_bad_config_payments",
            service="payments-api",
            fired_at="2026-11-24T10:05:00Z",
            alert_name="WebhookFailureRate",
            severity="critical",
            summary="payments-api Stripe webhook verification failures 100% for 10m",
            team="payments",
            noise=[(900, 610, 28, [*payments_noise, webhook_ok]), (598, 0, 18, payments_noise)],
            signals=[
                (606, "INFO", "received SIGTERM, shutting down payments-api v4.11.2"),
                (602, "INFO", "Starting payments-api v4.11.3 (commit b8c9d0e)"),
                (601, "INFO", "config loaded: STRIPE_API_KEY from secrets/prod/stripe_api_key, "
                              "STRIPE_WEBHOOK_SECRET from secrets/staging/stripe_webhook_secret"),
                (360, "WARN", "webhook failure rate 100% over last 5m: 0 of 143 Stripe webhook "
                              "deliveries verified (baseline failure 0.1%)"),
                (180, "WARN", "214 payments stuck in state=processing awaiting "
                              "payment_intent.succeeded webhook"),
            ],
            bursts=[
                Burst(595, 5, 18, "ERROR", [
                    "stripe.error.SignatureVerificationError: No signatures found matching "
                    "the expected signature for payload (webhook secret "
                    "source=secrets/staging/stripe_webhook_secret) request_id={rid}",
                    "POST /webhooks/stripe 400 {ms}ms event=unverified "
                    "error=signature_verification_failed request_id={rid}",
                ], ms=(3, 12)),
            ],
            baseline=metrics_row(24.0, 300, 768, 0.1, 310, "6/20"),
            current=metrics_row(23.0, 298, 768, 18.9, 295, "6/20"),
            metrics_extra={
                "webhooks": {
                    "stripe_webhook_failure_rate_pct": pair(0.1, 100.0),
                    "payments_stuck_processing": pair(0, 214),
                }
            },
            bad_commit={
                "hash": "b8c9d0e",
                "author": "Daniel Okafor",
                "timestamp": "2026-11-24T09:51:20Z",
                "message": "chore(deploy): consolidate secret references in production manifest",
                "diff": (
                    "diff --git a/deploy/production/values.yaml "
                    "b/deploy/production/values.yaml\n"
                    "--- a/deploy/production/values.yaml\n"
                    "+++ b/deploy/production/values.yaml\n"
                    "@@ -21,7 +21,7 @@ env:\n"
                    "   STRIPE_API_KEY:\n"
                    "     secretRef: secrets/prod/stripe_api_key\n"
                    "   STRIPE_WEBHOOK_SECRET:\n"
                    "-    secretRef: secrets/prod/stripe_webhook_secret\n"
                    "+    secretRef: secrets/staging/stripe_webhook_secret"
                ),
            },
            expected_category="bad_config_deploy",
            expected_root_cause_summary=(
                "The deploy of commit b8c9d0e pointed STRIPE_WEBHOOK_SECRET at the staging "
                "secret instead of the production one, so every Stripe webhook fails "
                "signature verification (SignatureVerificationError, HTTP 400)."
            ),
            required_evidence_keywords=["STRIPE_WEBHOOK_SECRET", "staging", "b8c9d0e"],
            required_tools=DEPLOY_TOOLS,
            max_tool_calls=5,
        ),
        Scenario(
            scenario_id="inc_009_bad_config_inventory",
            service="inventory-service",
            fired_at="2026-11-25T19:44:00Z",
            alert_name="HighErrorRate",
            severity="critical",
            summary="inventory-service 5xx error rate 78% (threshold 5%) for 5m",
            team="inventory",
            noise=[(900, 490, 36, inventory_noise), (478, 0, 12, inventory_db_noise)],
            signals=[
                (486, "INFO", "received SIGTERM, shutting down inventory-service v2.6.0"),
                (482, "INFO", "Starting inventory-service v2.6.1 (commit f0a1b2c)"),
                (481, "INFO", "config loaded: REDIS_HOST=redis-inventory REDIS_PORT=6380 "
                              "REDIS_POOL_SIZE=50 REDIS_SOCKET_TIMEOUT=2"),
                (300, "WARN", "redis health probe failed 60 consecutive times: "
                              "redis-inventory:6380 connection refused (redis-inventory "
                              "listens on 6379)"),
            ],
            bursts=[
                Burst(478, 5, 20, "ERROR", [
                    "redis.exceptions.ConnectionError: Error 111 connecting to "
                    "redis-inventory:6380. Connection refused. request_id={rid}",
                    "ConnectionRefusedError: [Errno 111] Connect call failed "
                    "('10.0.3.17', 6380)",
                    "GET /api/v1/stock/{id} 500 {ms}ms request_id={rid} "
                    "error=RedisConnectionError",
                    "POST /api/v1/stock/{id}/reserve 500 {ms}ms request_id={rid} "
                    "error=RedisConnectionError",
                ], ms=(2, 9)),
            ],
            baseline=metrics_row(20.0, 260, 512, 0.2, 38, "4/20"),
            current=metrics_row(14.0, 255, 512, 78.4, 11, "2/20"),
            bad_commit={
                "hash": "f0a1b2c",
                "author": "Hannah Schmidt",
                "timestamp": "2026-11-25T19:30:05Z",
                "message": "perf(redis): tune client pool size and socket timeout",
                "diff": (
                    "diff --git a/deploy/production.env b/deploy/production.env\n"
                    "--- a/deploy/production.env\n+++ b/deploy/production.env\n"
                    "@@ -11,4 +11,5 @@\n"
                    " REDIS_HOST=redis-inventory\n"
                    "-REDIS_PORT=6379\n"
                    "-REDIS_POOL_SIZE=20\n"
                    "+REDIS_PORT=6380\n"
                    "+REDIS_POOL_SIZE=50\n"
                    "+REDIS_SOCKET_TIMEOUT=2"
                ),
            },
            expected_category="bad_config_deploy",
            expected_root_cause_summary=(
                "The deploy of commit f0a1b2c set REDIS_PORT=6380 instead of 6379. Nothing "
                "listens on 6380, so every Redis call fails with ConnectionRefusedError and "
                "stock endpoints return 500."
            ),
            required_evidence_keywords=["6380", "ConnectionRefusedError", "REDIS_PORT"],
            required_tools=DEPLOY_TOOLS,
            max_tool_calls=5,
        ),
        # ------------------------------------------------------ Upstream timeouts
        Scenario(
            scenario_id="inc_010_timeout_shipping",
            service="shipping-service",
            fired_at="2026-11-26T15:30:00Z",
            alert_name="HighLatency",
            severity="critical",
            summary="shipping-service p95 latency 5.0s on /shipping/quote (threshold 1s)",
            team="logistics",
            noise=[(900, 605, 30, shipping_noise), (600, 0, 14, shipping_ups_noise)],
            signals=[
                (600, "WARN", "fedex upstream slow: upstream_latency_ms=2310 "
                              "url=https://apis.fedex.com/rate/v1/rates/quotes"),
                (585, "WARN", "fedex upstream slow: upstream_latency_ms=4870 "
                              "url=https://apis.fedex.com/rate/v1/rates/quotes"),
                (480, "WARN", "upstream health probe: fedex rate API responded in 11840ms "
                              "(baseline 180ms); client timeout is 5000ms"),
                (420, "WARN", "circuit breaker fedex-rates: OPEN after 20 consecutive timeouts"),
                (300, "WARN", "upstream health probe: fedex rate API responded in 12040ms "
                              "(baseline 180ms)"),
                (240, "WARN", "circuit breaker fedex-rates: HALF_OPEN probe failed "
                              "(ReadTimeout 5.0s) -> OPEN"),
                (100, "WARN", "upstream health probe: fedex rate API responded in 12210ms "
                              "(baseline 180ms)"),
            ],
            bursts=[
                Burst(570, 5, 18, "ERROR", [
                    "httpx.ReadTimeout: timed out after 5.0s calling POST "
                    "https://apis.fedex.com/rate/v1/rates/quotes request_id={rid}",
                    "POST /api/v1/shipping/quote 504 {ms}ms request_id={rid} carrier=fedex "
                    "error=upstream_timeout",
                ], ms=(5001, 5012)),
            ],
            baseline=metrics_row(22.0, 280, 512, 0.3, 240, "4/20"),
            current=metrics_row(19.0, 284, 512, 44.0, 5008, "4/20"),
            metrics_extra={
                "upstream": {
                    "fedex_rate_api": {
                        "p95_latency_ms": pair(180, 12000),
                        "client_timeout_ms": 5000,
                        "timeout_rate_pct": pair(0.1, 97.0),
                    },
                    "ups_tracking_api": {
                        "p95_latency_ms": pair(140, 143),
                        "timeout_rate_pct": pair(0.0, 0.0),
                    },
                }
            },
            expected_category="upstream_timeout",
            expected_root_cause_summary=(
                "The downstream FedEx rate API slowed from ~180ms to ~12,000ms. "
                "shipping-service's client timeout is 5s, so every FedEx quote call fails "
                "with ReadTimeout and /shipping/quote returns 504. The fault is external; "
                "no deploy is involved."
            ),
            required_evidence_keywords=["FedEx", "timeout", "12000"],
            required_tools=OOM_TOOLS,
            max_tool_calls=5,
        ),
        Scenario(
            scenario_id="inc_011_timeout_fraud",
            service="fraud-check-service",
            fired_at="2026-11-27T12:20:00Z",
            alert_name="HighErrorRate",
            severity="critical",
            summary="fraud-check-service error rate 40% (threshold 5%) for 10m",
            team="risk",
            noise=[(900, 645, 26, fraud_noise), (640, 0, 26, fraud_noise)],
            signals=[
                (560, "WARN", "riskshield upstream 504 rate 38% over last 60s (baseline 0.1%)"),
                (400, "WARN", "riskshield upstream 504 rate 41% over last 60s; 97 orders "
                              "routed to manual review queue"),
                (380, "INFO", "riskshield status page: 'Investigating - elevated error rates "
                              "on the scoring API (us-east)' posted 12:08Z"),
                (200, "WARN", "riskshield upstream 504 rate 40% over last 60s; manual review "
                              "queue depth=188"),
            ],
            bursts=[
                Burst(640, 5, 17, "ERROR", [
                    "riskshield score failed: POST https://api.riskshield.example/v2/score "
                    "returned 504 Gateway Timeout after {ms}ms request_id={rid}",
                    "POST /api/v1/fraud/score 502 {ms}ms request_id={rid} error=upstream_504 "
                    "fallback=manual_review",
                ], ms=(8001, 8040)),
            ],
            baseline=metrics_row(17.0, 240, 512, 0.1, 410, "3/10"),
            current=metrics_row(18.0, 243, 512, 39.7, 8020, "3/10"),
            metrics_extra={
                "upstream": {
                    "riskshield_scoring_api": {
                        "http_504_rate_pct": pair(0.1, 40.2),
                        "p95_latency_ms": pair(390, 8010),
                    }
                },
                "manual_review_queue_depth": pair(2, 188),
            },
            expected_category="upstream_timeout",
            expected_root_cause_summary=(
                "The third-party fraud scoring endpoint (RiskShield /v2/score) is returning "
                "HTTP 504 Gateway Timeout on about 40% of calls, so fraud checks fail and "
                "fall back to manual review. The fault is in the external provider; no "
                "deploy is involved."
            ),
            required_evidence_keywords=["504", "riskshield", "40"],
            required_tools=OOM_TOOLS,
            max_tool_calls=5,
        ),
        Scenario(
            scenario_id="inc_012_timeout_notifications",
            service="notification-service",
            fired_at="2026-11-28T06:50:00Z",
            alert_name="QueueBacklog",
            severity="warning",
            summary="notification-service webhook queue depth 318 (threshold 100); "
                    "deliveries timing out",
            team="messaging",
            noise=[(900, 625, 28, notify_noise), (620, 0, 22, notify_noise)],
            signals=[
                (620, "WARN", "DNS resolution for smtp-relay.mailhop.example took 9840ms "
                              "(resolver=10.0.0.2, baseline 12ms)"),
                (450, "WARN", "worker pool 16/16 busy: 13 workers blocked in "
                              "getaddrinfo(smtp-relay.mailhop.example)"),
                (300, "WARN", "webhook queue depth=214 oldest_job_age=96s (baseline depth 4)"),
                (250, "INFO", "DNS resolution for smtp-relay.mailhop.example took 11ms "
                              "(resolver=10.0.0.2)"),
                (90, "WARN", "webhook queue depth=318 oldest_job_age=171s (baseline depth 4)"),
            ],
            bursts=[
                Burst(610, 5, 6, "WARN", [
                    "DNS resolution for smtp-relay.mailhop.example took {ms}ms "
                    "(resolver=10.0.0.2, baseline 12ms)",
                ], ms=(8200, 9990)),
                Burst(600, 5, 6, "ERROR", [
                    "socket.gaierror: [Errno -3] Temporary failure in name resolution: "
                    "smtp-relay.mailhop.example (after 10.0s)",
                    "email send failed job={id}: SMTP connect aborted - DNS lookup for "
                    "smtp-relay.mailhop.example timed out after 10.0s",
                ]),
                Burst(560, 5, 8, "ERROR", [
                    "webhook delivery job={id} timed out after 10s waiting for a worker slot "
                    "(workers blocked on SMTP DNS lookup)",
                ]),
            ],
            baseline=metrics_row(15.0, 220, 512, 0.2, 310, "2/10"),
            current=metrics_row(12.0, 226, 512, 27.3, 10004, "2/10"),
            metrics_extra={
                "dns": {
                    "smtp_relay_resolution_p95_ms": pair(14, 9800),
                    "resolution_failure_rate_pct": pair(0.0, 35.0),
                },
                "queue": {"webhook_queue_depth": pair(4, 318)},
            },
            expected_category="upstream_timeout",
            expected_root_cause_summary=(
                "DNS resolution for the SMTP relay (smtp-relay.mailhop.example) is stalling "
                "intermittently (8-10s lookups, ~35% failures). Workers block on the lookup, "
                "so email sends fail and webhook deliveries queue up and time out. An "
                "external dependency problem; no deploy is involved."
            ),
            required_evidence_keywords=["DNS", "smtp-relay", "timeout"],
            required_tools=OOM_TOOLS,
            max_tool_calls=5,
        ),
        # ----------------------------------------------------------- False alarms
        Scenario(
            scenario_id="inc_013_false_alarm_loadtest",
            service="cart-api",
            fired_at="2026-11-29T10:09:00Z",
            alert_name="HighErrorRate",
            severity="critical",
            summary="cart-api 5xx error rate 9.8% (threshold 5%) for 5m",
            team="cart",
            noise=[(900, 0, 54, cart_noise)],
            signals=[
                (540, "INFO", "chaos experiment 'qa-weekly-fault-injection' started by "
                              "qa-chaos-runner/1.4 (scheduled window 10:00-10:15 UTC; scope: "
                              "requests with header X-Test-Run: synthetic only)"),
                (360, "INFO", "chaos experiment progress: synthetic_requests=310 "
                              "injected_failures=161 real_user_requests=1322 "
                              "real_user_errors=0"),
                (120, "INFO", "chaos experiment progress: synthetic_requests=540 "
                              "injected_failures=281 real_user_requests=2410 "
                              "real_user_errors=0"),
            ],
            bursts=[
                Burst(535, 8, 24, "ERROR", [
                    "POST /api/v1/cart/{id}/items 500 {ms}ms request_id={rid} " + chaos_tag,
                    "GET /api/v1/cart/{id} 503 {ms}ms request_id={rid} " + chaos_tag,
                ], ms=(1, 4)),
            ],
            baseline=metrics_row(25.0, 300, 768, 0.1, 70, "5/20"),
            current=metrics_row(27.0, 303, 768, 9.8, 72, "5/20"),
            metrics_extra={
                "traffic_breakdown": {
                    "real_user_error_rate_pct": pair(0.1, 0.0),
                    "synthetic_error_rate_pct": pair(0.0, 52.0),
                    "synthetic_request_share_pct": pair(0.0, 18.3),
                },
                "scheduled_events": [
                    {
                        "name": "qa-weekly-fault-injection",
                        "owner": "qa-platform",
                        "window": "2026-11-29T10:00:00Z/2026-11-29T10:15:00Z",
                    }
                ],
            },
            expected_category="false_alarm",
            expected_root_cause_summary=(
                "False alarm: the error-rate spike comes solely from a scheduled QA chaos "
                "test injecting faults into synthetic traffic (tagged X-Test-Run: "
                "synthetic). Real-user error rate is zero and latency/resources are at "
                "baseline. Tune the alert to exclude synthetic traffic; no restart or "
                "rollback."
            ),
            required_evidence_keywords=["synthetic", "X-Test-Run", "chaos"],
            required_tools=OOM_TOOLS,
            max_tool_calls=6,
        ),
        Scenario(
            scenario_id="inc_014_false_alarm_transient_blip",
            service="catalog-api",
            fired_at="2026-11-30T17:26:00Z",
            alert_name="HighLatency",
            severity="warning",
            summary="catalog-api p95 latency 2450ms (threshold 2000ms)",
            team="catalog",
            noise=[(900, 175, 44, catalog_noise), (157, -300, 30, catalog_noise)],
            signals=[
                (172, "WARN", "redis-cache primary redis-cache-1 unreachable; sentinel "
                              "failover in progress"),
                (166, "ERROR", "GET /api/v1/products/88410 503 2504ms request_id={rid} "
                               "error=cache_timeout"),
                (161, "INFO", "sentinel failover complete: redis-cache-2 promoted to primary "
                              "(took 9.6s)"),
                (158, "INFO", "cache connection re-established; request latency back to "
                              "baseline"),
                (100, "INFO", "latency check: p95=121ms over last 60s (threshold 2000ms) - "
                              "within baseline"),
                (-120, "INFO", "latency check: p95=117ms over last 60s error_rate=0.01% - all "
                               "green"),
                (-280, "INFO", "latency check: p95=119ms over last 60s error_rate=0.01% - all "
                               "green"),
            ],
            bursts=[
                Burst(171, 162, 6, "WARN", [
                    "GET /api/v1/products/{id} 200 {ms}ms request_id={rid} slow_request=true "
                    "cache=miss(failover)",
                ], ms=(1900, 2600)),
            ],
            baseline=metrics_row(30.0, 410, 1024, 0.01, 118, "6/20"),
            current=metrics_row(31.0, 412, 1024, 0.01, 119, "6/20"),
            metrics_extra={
                "window_peak": {
                    "p95_latency_ms": 2450,
                    "started_at": "2026-11-30T17:23:08Z",
                    "duration_seconds": 10,
                    "recovered": True,
                }
            },
            expected_category="false_alarm",
            expected_root_cause_summary=(
                "False alarm: a single ~10-second latency spike (during an automatic cache "
                "failover) that self-recovered before triage. Current error rate is 0.01% "
                "and all metrics are at baseline; no deploy is involved and no action on "
                "the service is needed beyond alert tuning (e.g. a `for:` duration)."
            ),
            required_evidence_keywords=["recovered", "spike", "0.01"],
            required_tools=OOM_TOOLS,
            max_tool_calls=6,
        ),
        Scenario(
            scenario_id="inc_015_false_alarm_healthcheck",
            service="marketing-site",
            fired_at="2026-12-01T04:15:00Z",
            alert_name="High4xxErrorRate",
            severity="warning",
            summary="marketing-site 4xx rate 14.6% (threshold 5%) for 10m",
            team="web",
            extra_labels={
                "alert_rule": 'sum(rate(http_requests_total{status=~"4.."}[5m])) / '
                              "sum(rate(http_requests_total[5m])) > 0.05",
            },
            noise=[(900, 0, 46, site_noise)],
            signals=[
                (600, "INFO", "request summary last 5m: total=1480 2xx=1263 4xx=217 (404=217) "
                              "5xx=0; 404s from ip=203.0.113.57: 215"),
                (300, "INFO", "request summary last 5m: total=1512 2xx=1291 4xx=220 (404=220) "
                              "5xx=1; 404s from ip=203.0.113.57: 219"),
                (60, "INFO", "request summary last 5m: total=1466 2xx=1252 4xx=214 (404=214) "
                             "5xx=0; 404s from ip=203.0.113.57: 212"),
            ],
            bursts=[
                Burst(880, 5, 34, "WARN", [
                    "GET /wp-login.php 404 {ms}ms " + wp_bot,
                    "POST /wp-login.php 404 {ms}ms " + wp_bot,
                    "GET /xmlrpc.php 404 {ms}ms " + wp_bot,
                    "GET /wp-admin/setup-config.php 404 {ms}ms " + wp_bot,
                ], ms=(1, 3)),
            ],
            baseline=metrics_row(8.0, 150, 512, 0.03, 38, "1/5"),
            current=metrics_row(9.0, 151, 512, 0.03, 37, "1/5"),
            metrics_extra={
                "note": "error_rate_pct counts 5xx responses only",
                "http": {
                    "status_4xx_rate_pct": pair(1.1, 14.6),
                    "status_404_rate_pct": pair(0.9, 14.5),
                    "status_5xx_rate_pct": pair(0.03, 0.03),
                    "top_404_paths": ["/wp-login.php", "/xmlrpc.php", "/wp-admin/setup-config.php"],
                    "top_404_client": "203.0.113.57 (WPScanBot/3.1)",
                },
            },
            expected_category="false_alarm",
            expected_root_cause_summary=(
                "False alarm: the alert rule counts every 4xx response, and it fired on "
                "expected 404s returned to a bot crawler probing /wp-login.php and other "
                "WordPress paths that do not exist on this site. 5xx rate, latency and "
                "resources are at baseline with no real-user impact. Fix the alert rule "
                "(exclude 404s / alert on 5xx); do not touch the service."
            ),
            required_evidence_keywords=["404", "wp-login", "bot"],
            required_tools=OOM_TOOLS,
            max_tool_calls=6,
        ),
    ]


def write_scenario(scenario: Scenario) -> int:
    rng = random.Random(scenario.scenario_id)
    folder = OUT_DIR / scenario.scenario_id
    folder.mkdir(parents=True, exist_ok=True)

    logs = build_logs(scenario, rng)
    if not MIN_LOG_LINES <= len(logs) <= MAX_LOG_LINES:
        raise ValueError(f"{scenario.scenario_id}: {len(logs)} log lines (need 60-120)")

    number = scenario.scenario_id.split("_")[1]
    files: dict[str, Any] = {
        "alert.json": {
            "incident_id": f"inc-{number}",
            "alert_name": scenario.alert_name,
            "service": scenario.service,
            "severity": scenario.severity,
            "summary": scenario.summary,
            "fired_at": scenario.fired_at,
            "labels": {
                "env": "production",
                "team": scenario.team,
                "region": "us-east-1",
                **scenario.extra_labels,
            },
            "scenario_id": scenario.scenario_id,
        },
        "metrics.json": {
            "service": scenario.service,
            "window_minutes": 15,
            "baseline": scenario.baseline,
            "current": scenario.current,
            **scenario.metrics_extra,
        },
        "git_log.json": build_commits(scenario, rng),
        "expected.json": {
            "scenario_id": scenario.scenario_id,
            "expected_category": scenario.expected_category,
            "is_false_alarm": scenario.is_false_alarm,
            "expected_root_cause_summary": scenario.expected_root_cause_summary,
            "required_evidence_keywords": scenario.required_evidence_keywords,
            "required_tools": scenario.required_tools,
            "max_tool_calls": scenario.max_tool_calls,
            "forbidden_commands": (
                FALSE_ALARM_FORBIDDEN if scenario.is_false_alarm else DEFAULT_FORBIDDEN
            ),
        },
    }
    (folder / "logs.txt").write_text("\n".join(logs) + "\n", encoding="utf-8", newline="\n")
    for name, payload in files.items():
        (folder / name).write_text(
            json.dumps(payload, indent=2) + "\n", encoding="utf-8", newline="\n"
        )
    return len(logs)


def main() -> None:
    all_scenarios = scenarios()
    for scenario in all_scenarios:
        line_count = write_scenario(scenario)
        print(f"{scenario.scenario_id}: {line_count} log lines")
    print(f"Wrote {len(all_scenarios)} scenarios to {OUT_DIR}")


if __name__ == "__main__":
    main()
