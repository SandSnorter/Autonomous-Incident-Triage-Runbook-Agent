"""Export the triage graph as a Mermaid diagram to `docs/graph.mmd`.

    uv run python scripts/export_graph.py

Runs offline: the graph is compiled with placeholder tools and a placeholder model.
"""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Any

from langchain_core.runnables import Runnable, RunnableLambda
from langchain_core.tools import BaseTool, StructuredTool

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from src.agent.graph import build_graph  # noqa: E402

OUTPUT_PATH = ROOT / "docs" / "graph.mmd"
TOOL_NAMES = (
    "get_service_logs",
    "get_service_metrics",
    "get_recent_commits",
    "get_runbook_snippet",
)


def _placeholder_tool(name: str) -> BaseTool:
    def run(service: str = "", scenario_id: str | None = None) -> str:
        return "{}"

    return StructuredTool.from_function(func=run, name=name, description=f"Placeholder {name}.")


class PlaceholderLLM:
    """Satisfies the graph's model interface; never called while drawing the diagram."""

    def bind_tools(self, tools: Any, **kwargs: Any) -> Runnable[Any, Any]:
        return RunnableLambda(lambda _: None)

    def with_structured_output(
        self, schema: Any, *, include_raw: bool = False, **kwargs: Any
    ) -> Runnable[Any, Any]:
        return RunnableLambda(lambda _: None)


def main() -> None:
    graph = build_graph([_placeholder_tool(name) for name in TOOL_NAMES], llm=PlaceholderLLM())
    mermaid = graph.get_graph().draw_mermaid()
    OUTPUT_PATH.parent.mkdir(parents=True, exist_ok=True)
    OUTPUT_PATH.write_text(mermaid, encoding="utf-8", newline="\n")
    print(f"Wrote {OUTPUT_PATH.relative_to(ROOT)}")
    print(mermaid)


if __name__ == "__main__":
    main()
