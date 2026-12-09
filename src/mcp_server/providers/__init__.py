"""Evidence providers: `fixture` reads scenario folders, `live` reads Docker and git."""

from __future__ import annotations

from src.config import Settings
from src.mcp_server.providers.base import EvidenceProvider
from src.mcp_server.providers.fixture import FixtureProvider
from src.mcp_server.providers.live import LiveProvider


def build_provider(settings: Settings) -> EvidenceProvider:
    """Select the provider for the configured `MCP_MODE`."""
    if settings.mcp_mode == "live":
        return LiveProvider(
            runbooks_dir=settings.runbooks_path,
            target_repo_path=settings.target_repo,
        )
    return FixtureProvider(
        scenarios_dir=settings.scenarios_path,
        runbooks_dir=settings.runbooks_path,
    )


__all__ = ["EvidenceProvider", "FixtureProvider", "LiveProvider", "build_provider"]
