"""Central configuration. Every key and model ID is read from the environment / `.env`."""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path
from typing import Literal

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict

PROJECT_ROOT = Path(__file__).resolve().parent.parent


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    anthropic_api_key: str = ""
    claude_agent_model: str = "claude-sonnet-4-6"
    claude_judge_model: str = "claude-haiku-4-5-20251001"
    mcp_mode: Literal["fixture", "live"] = "fixture"
    scenarios_dir: Path = Path("scenarios")
    runbooks_dir: Path = Path("runbooks")
    prompt_version: Literal["v1", "v2"] = "v2"
    max_investigation_iterations: int = Field(default=3, ge=1, le=5)
    confidence_threshold: float = Field(default=0.80, ge=0.0, le=1.0)
    request_timeout_seconds: int = Field(default=60, ge=5, le=300)
    target_repo_path: Path = Path(".")
    log_level: str = "INFO"

    @staticmethod
    def resolve_path(path: Path) -> Path:
        """Anchor relative paths at the project root so behaviour does not depend on the cwd."""
        return path if path.is_absolute() else PROJECT_ROOT / path

    @property
    def scenarios_path(self) -> Path:
        return self.resolve_path(self.scenarios_dir)

    @property
    def runbooks_path(self) -> Path:
        return self.resolve_path(self.runbooks_dir)

    @property
    def target_repo(self) -> Path:
        return self.resolve_path(self.target_repo_path)


@lru_cache
def get_settings() -> Settings:
    """Cached settings. Tests call `get_settings.cache_clear()` after changing the environment."""
    return Settings()
