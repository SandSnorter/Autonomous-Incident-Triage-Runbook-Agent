"""Load a prompt by name and version from `src/prompts/<version>/<name>.md`."""

from __future__ import annotations

from pathlib import Path
from typing import Literal

from src.config import get_settings

PromptName = Literal["plan_and_gather", "hypothesize", "draft_runbook"]

PROMPTS_DIR = Path(__file__).resolve().parent


def load_prompt(name: PromptName, version: str | None = None) -> str:
    """Return the prompt text; `version` defaults to `settings.prompt_version`."""
    resolved_version = version or get_settings().prompt_version
    path = PROMPTS_DIR / resolved_version / f"{name}.md"
    if not path.is_file():
        raise FileNotFoundError(
            f"Prompt '{name}' not found for version '{resolved_version}' (looked in {path})"
        )
    return path.read_text(encoding="utf-8").strip()
