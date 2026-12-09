"""Chaos-lab target: a minimal shop API on Postgres with endpoints that break it on purpose.

Runs inside the `target-app` container (see `docker-compose.yml`). The triage agent, in
`MCP_MODE=live`, reads this container's logs and stats and calls `GET /metrics`.
"""

from __future__ import annotations

import asyncio
import logging
import os
import time
from collections import deque
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager, suppress
from dataclasses import dataclass, field
from typing import Any

import asyncpg
from fastapi import FastAPI, HTTPException, Request, Response

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s [target-app] %(message)s",
)
logger = logging.getLogger("target_app")

# Connection settings come from the environment (docker-compose.yml passes them in).
# The password has no default on purpose: nothing credential-like lives in the code.
DB_HOST = os.environ.get("DB_HOST", "postgres")
DB_PORT = int(os.environ.get("DB_PORT", "5432"))
DB_USER = os.environ.get("DB_USER", "postgres")
DB_NAME = os.environ.get("DB_NAME", "shop")
DB_PASSWORD = os.environ.get("DB_PASSWORD", "")
DB_POOL_MAX = int(os.environ.get("DB_POOL_MAX", "10"))
ACQUIRE_TIMEOUT_SECONDS = 3.0
LEAK_TOTAL_MB = 150
LEAK_CHUNK_MB = 10
POOL_HOLD_SECONDS = 60
BAD_CONFIG_PORT = 5433


@dataclass
class AppState:
    db_port: int = DB_PORT
    pool: asyncpg.Pool | None = None
    leaked: list[bytes] = field(default_factory=list)
    holders: set[asyncio.Task[None]] = field(default_factory=set)
    requests_total: int = 0
    errors_total: int = 0
    latencies_ms: deque[float] = field(default_factory=lambda: deque(maxlen=500))


state = AppState()


async def open_pool() -> asyncpg.Pool:
    return await asyncpg.create_pool(
        host=DB_HOST,
        port=state.db_port,
        user=DB_USER,
        password=DB_PASSWORD,
        database=DB_NAME,
        min_size=1,
        max_size=DB_POOL_MAX,
        timeout=ACQUIRE_TIMEOUT_SECONDS,
    )


async def get_pool() -> asyncpg.Pool:
    """The shared pool, (re)created on demand so a bad config fails per request, not at import."""
    if state.pool is None:
        state.pool = await open_pool()
    return state.pool


async def close_pool() -> None:
    pool, state.pool = state.pool, None
    if pool is not None:
        pool.terminate()


def pool_usage() -> tuple[int, int]:
    if state.pool is None:
        return 0, DB_POOL_MAX
    return state.pool.get_size() - state.pool.get_idle_size(), state.pool.get_max_size()


async def select_one() -> int:
    """Run `SELECT 1`, translating pool/connection failures into loggable HTTP errors."""
    try:
        pool = await get_pool()
        async with pool.acquire(timeout=ACQUIRE_TIMEOUT_SECONDS) as connection:
            return int(await connection.fetchval("SELECT 1"))
    except TimeoutError as exc:
        active, maximum = pool_usage()
        logger.error(
            "db pool exhausted: active=%d max=%d, timed out acquiring a connection after %.1fs",
            active,
            maximum,
            ACQUIRE_TIMEOUT_SECONDS,
        )
        raise HTTPException(status_code=503, detail="database connection pool exhausted") from exc
    except (OSError, asyncpg.PostgresError) as exc:
        logger.error("database unavailable: %s: %s", type(exc).__name__, exc)
        raise HTTPException(status_code=503, detail="database unavailable") from exc


@asynccontextmanager
async def lifespan(_: FastAPI) -> AsyncIterator[None]:
    logger.info("Starting target-app db_pool_max=%d", DB_POOL_MAX)
    if not DB_PASSWORD:
        logger.error("DB_PASSWORD is not set; database connections will be rejected")
    for attempt in range(1, 16):
        try:
            await get_pool()
            logger.info("database connection pool ready")
            break
        except (OSError, asyncpg.PostgresError) as exc:
            logger.warning("database not ready (attempt %d): %s", attempt, exc)
            await asyncio.sleep(2)
    yield
    await close_pool()


app = FastAPI(title="target-app", lifespan=lifespan)


@app.middleware("http")
async def record_metrics(
    request: Request, call_next: Callable[[Request], Awaitable[Response]]
) -> Response:
    started = time.perf_counter()
    response = await call_next(request)
    if not request.url.path.startswith(("/metrics", "/chaos")):
        state.requests_total += 1
        state.errors_total += response.status_code >= 500
        state.latencies_ms.append((time.perf_counter() - started) * 1000)
    return response


@app.get("/health")
async def health() -> dict[str, str]:
    await select_one()
    return {"status": "ok", "database": "ok"}


@app.get("/checkout")
async def checkout() -> dict[str, Any]:
    return {"status": "ok", "result": await select_one()}


@app.get("/metrics")
async def metrics() -> dict[str, Any]:
    latencies = sorted(state.latencies_ms)
    p95 = latencies[int(len(latencies) * 0.95) - 1] if latencies else 0.0
    error_rate = state.errors_total / state.requests_total * 100 if state.requests_total else 0.0
    active, maximum = pool_usage()
    return {
        "requests_total": state.requests_total,
        "errors_total": state.errors_total,
        "error_rate_pct": round(error_rate, 2),
        "p95_latency_ms": round(p95, 1),
        "db_pool_active": active,
        "db_pool_max": maximum,
        "leaked_mb": len(state.leaked) * LEAK_CHUNK_MB,
    }


@app.post("/chaos/leak")
async def chaos_leak() -> dict[str, Any]:
    """Allocate 150MB in a global list; the 128MB container limit gets the process OOMKilled."""
    for _ in range(LEAK_TOTAL_MB // LEAK_CHUNK_MB):
        # Random bytes are really written, so the pages are resident (not lazily mapped).
        state.leaked.append(os.urandom(LEAK_CHUNK_MB * 1024 * 1024))
        logger.warning(
            "memory leak: %dMB held in global list (container limit 128MB)",
            len(state.leaked) * LEAK_CHUNK_MB,
        )
        await asyncio.sleep(0.05)
    return {"leaked_mb": len(state.leaked) * LEAK_CHUNK_MB}


async def _hold_connection(pool: asyncpg.Pool) -> None:
    with suppress(TimeoutError, OSError, asyncpg.PostgresError):
        async with pool.acquire(timeout=ACQUIRE_TIMEOUT_SECONDS) as connection:
            await connection.execute(f"SELECT pg_sleep({POOL_HOLD_SECONDS})")


@app.post("/chaos/exhaust-pool")
async def chaos_exhaust_pool() -> dict[str, Any]:
    """Check out every pooled connection and sleep on each for 60s."""
    pool = await get_pool()
    for _ in range(DB_POOL_MAX):
        task = asyncio.create_task(_hold_connection(pool))
        state.holders.add(task)
        task.add_done_callback(state.holders.discard)
    await asyncio.sleep(0.5)
    active, maximum = pool_usage()
    logger.warning(
        "db pool saturated: active=%d max=%d, connections held for %ds",
        active,
        maximum,
        POOL_HOLD_SECONDS,
    )
    return {"db_pool_active": active, "db_pool_max": maximum, "hold_seconds": POOL_HOLD_SECONDS}


@app.post("/chaos/bad-config")
async def chaos_bad_config() -> dict[str, Any]:
    """Simulate a bad config deploy: point the database port at one nobody listens on."""
    state.db_port = BAD_CONFIG_PORT
    await close_pool()
    logger.info("config reloaded: DATABASE_PORT=%d (was %d)", BAD_CONFIG_PORT, DB_PORT)
    return {"database_port": BAD_CONFIG_PORT}


@app.post("/chaos/reset")
async def chaos_reset() -> dict[str, str]:
    """Undo `bad-config` and release held connections and leaked memory."""
    for task in list(state.holders):
        task.cancel()
    state.leaked.clear()
    state.db_port = DB_PORT
    await close_pool()
    logger.info("chaos reset: configuration restored")
    return {"status": "reset"}
