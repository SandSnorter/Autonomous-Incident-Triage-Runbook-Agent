"""MCP client: launches the evidence server over stdio and exposes its tools to LangChain.

Usage::

    async with mcp_tool_session() as session:
        tools = await get_mcp_tools(session)

The server subprocess lives exactly as long as the `async with` block, so FastAPI's
`lifespan` and pytest both shut it down cleanly. Enter and exit the block from the same
task (anyio cancel scopes require it).
"""

from __future__ import annotations

import json
import os
import sys
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

from langchain_core.tools import BaseTool
from langchain_mcp_adapters.client import MultiServerMCPClient
from langchain_mcp_adapters.sessions import StdioConnection
from langchain_mcp_adapters.tools import load_mcp_tools
from mcp import ClientSession

from src.config import PROJECT_ROOT

SERVER_NAME = "incident-triage-ops"
SERVER_MODULE = "src.mcp_server.server"

_active_session: ClientSession | None = None


def _server_connection(env_overrides: dict[str, str] | None = None) -> StdioConnection:
    # The MCP SDK forwards a minimal environment by default. The server needs the full
    # one to read MCP_MODE, SCENARIOS_DIR and the other settings.
    env = dict(os.environ)
    env["PYTHONUNBUFFERED"] = "1"
    if env_overrides:
        env.update(env_overrides)
    return StdioConnection(
        transport="stdio",
        command=sys.executable,
        args=["-m", SERVER_MODULE],
        env=env,
        cwd=PROJECT_ROOT,
    )


@asynccontextmanager
async def mcp_tool_session(
    env_overrides: dict[str, str] | None = None,
) -> AsyncIterator[ClientSession]:
    """Start the MCP server subprocess and yield an initialised session bound to it."""
    global _active_session
    client = MultiServerMCPClient({SERVER_NAME: _server_connection(env_overrides)})
    async with client.session(SERVER_NAME) as session:
        previous, _active_session = _active_session, session
        try:
            yield session
        finally:
            _active_session = previous


async def get_mcp_tools(session: ClientSession | None = None) -> list[BaseTool]:
    """Load the MCP tools as LangChain tools, bound to `session` (or the open session)."""
    active = session or _active_session
    if active is None:
        raise RuntimeError(
            "No MCP session is open. Call get_mcp_tools() inside `async with mcp_tool_session()`."
        )
    return await load_mcp_tools(active, server_name=SERVER_NAME)


def tool_output_to_text(output: Any) -> str:
    """Flatten a tool result (plain string, content blocks or a ToolMessage) into text."""
    content = getattr(output, "content", output)
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts: list[str] = []
        for block in content:
            if isinstance(block, str):
                parts.append(block)
            elif isinstance(block, dict) and block.get("type") == "text":
                parts.append(str(block.get("text", "")))
            else:
                parts.append(json.dumps(block, default=str))
        return "\n".join(parts)
    return str(content)
