"""FastAPI service: health check, synchronous triage and SSE-streamed triage.

    uv run uvicorn src.api.main:app --port 8000
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import StreamingResponse

from src.agent.graph import build_graph, reset_thread, thread_config
from src.agent.state import build_initial_state
from src.api.schemas import AlertWebhook, TriageReport
from src.api.streaming import describe_error, is_upstream_error, stream_triage_events
from src.config import Settings, get_settings
from src.mcp_server.client import get_mcp_tools, mcp_tool_session

logger = logging.getLogger("incident_triage.api")


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    """Start the MCP server, load its tools and compile the graph once per process."""
    settings = get_settings()
    logging.basicConfig(
        level=settings.log_level.upper(),
        format="%(asctime)s %(levelname)s %(name)s %(message)s",
    )
    async with mcp_tool_session() as session:
        tools = await get_mcp_tools(session)
        app.state.tools = tools
        app.state.graph = build_graph(tools)
        logger.info(
            "ready: mcp_mode=%s prompt_version=%s tools=%s",
            settings.mcp_mode,
            settings.prompt_version,
            [tool.name for tool in tools],
        )
        yield


app = FastAPI(
    title="Incident Triage & Runbook Agent",
    version="0.1.0",
    lifespan=lifespan,
)


def _require_scenario(alert: AlertWebhook, settings: Settings) -> None:
    if settings.mcp_mode == "fixture" and not alert.scenario_id:
        raise HTTPException(
            status_code=422,
            detail="scenario_id is required when MCP_MODE=fixture",
        )


@app.get("/health")
async def health(request: Request) -> dict[str, Any]:
    settings = get_settings()
    return {
        "status": "ok",
        "mcp_mode": settings.mcp_mode,
        "prompt_version": settings.prompt_version,
        "tools": [tool.name for tool in request.app.state.tools],
    }


@app.post("/v1/triage", response_model=TriageReport)
async def triage(alert: AlertWebhook, request: Request) -> TriageReport:
    settings = get_settings()
    _require_scenario(alert, settings)
    graph = request.app.state.graph
    await reset_thread(graph, alert.incident_id)
    try:
        final_state = await asyncio.wait_for(
            graph.ainvoke(
                build_initial_state(alert),
                config=thread_config(alert.incident_id),
            ),
            timeout=settings.request_timeout_seconds,
        )
    except TimeoutError as exc:
        logger.warning("triage of %s timed out", alert.incident_id)
        raise HTTPException(status_code=504, detail=describe_error(exc)) from exc
    except Exception as exc:
        if is_upstream_error(exc):
            logger.exception("upstream failure while triaging %s", alert.incident_id)
            raise HTTPException(status_code=502, detail=describe_error(exc)) from exc
        raise

    report = final_state.get("final_report")
    if not isinstance(report, TriageReport):
        raise HTTPException(status_code=500, detail="Triage finished without a report.")
    return report


@app.post("/v1/triage/stream")
async def triage_stream(alert: AlertWebhook, request: Request) -> StreamingResponse:
    settings = get_settings()
    _require_scenario(alert, settings)
    graph = request.app.state.graph
    await reset_thread(graph, alert.incident_id)
    return StreamingResponse(
        stream_triage_events(
            graph,
            build_initial_state(alert),
            thread_config(alert.incident_id),
            settings.request_timeout_seconds,
        ),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )
