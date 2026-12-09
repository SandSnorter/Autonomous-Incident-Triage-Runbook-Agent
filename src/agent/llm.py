"""Claude chat-model construction, structured-output binding and token/cost accounting."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any, Protocol

from langchain_anthropic import ChatAnthropic
from langchain_core.runnables import Runnable
from pydantic import BaseModel

from src.api.schemas import TokenUsage
from src.config import get_settings

DEFAULT_MAX_TOKENS = 2048
# Models with always-on adaptive thinking spend part of `max_tokens` on reasoning, so the
# 2048 default would truncate their answers.
THINKING_MODEL_MAX_TOKENS = 8192

# USD per 1M tokens: (input, output). Looked up by longest matching model-ID prefix.
MODEL_PRICING: dict[str, tuple[float, float]] = {
    "claude-sonnet-4-6": (3.00, 15.00),
    "claude-sonnet-5": (2.00, 10.00),
    "claude-haiku-4-5": (1.00, 5.00),
    "claude-haiku-5-5": (0.10, 0.50),
    "claude-opus-5-5": (4.00, 20.00),
}
DEFAULT_SONNET_PRICING = (3.00, 15.00)
DEFAULT_HAIKU_PRICING = (1.00, 5.00)

# Model families that reject `temperature` other than the default.
_FIXED_SAMPLING_PREFIXES = (
    "claude-sonnet-5",
    "claude-haiku-5",
    "claude-opus-5",
    "claude-opus-4-7",
    "claude-opus-4-8",
    "claude-fable-5",
    "claude-mythos-5",
)
# Models that reject a forced `tool_choice`, which function-calling structured output needs.
_NO_FORCED_TOOL_CHOICE_PREFIXES = (
    "claude-sonnet-5-5",
    "claude-opus-5-5",
    "claude-fable-5-1",
    "claude-fable-5-2",
    "claude-mythos-5",
)


class ChatModelLike(Protocol):
    """What the graph needs from a chat model; lets tests inject an offline fake."""

    def bind_tools(self, tools: Sequence[Any], **kwargs: Any) -> Runnable[Any, Any]: ...

    def with_structured_output(
        self, schema: Any, *, include_raw: bool = False, **kwargs: Any
    ) -> Runnable[Any, Any]: ...


def accepts_sampling_params(model: str) -> bool:
    return not model.startswith(_FIXED_SAMPLING_PREFIXES)


def supports_forced_tool_choice(model: str) -> bool:
    return not model.startswith(_NO_FORCED_TOOL_CHOICE_PREFIXES)


def build_llm(model: str | None = None, *, max_tokens: int = DEFAULT_MAX_TOKENS) -> ChatAnthropic:
    """Build the Claude chat model (defaults to `settings.claude_agent_model`)."""
    settings = get_settings()
    model_id = model or settings.claude_agent_model
    kwargs: dict[str, Any] = {
        "model": model_id,
        "api_key": settings.anthropic_api_key,
        "max_tokens": max_tokens,
    }
    if accepts_sampling_params(model_id):
        kwargs["temperature"] = 0
    else:
        kwargs["max_tokens"] = max(max_tokens, THINKING_MODEL_MAX_TOKENS)
    return ChatAnthropic(**kwargs)


def bind_structured_output(llm: ChatModelLike, schema: type[BaseModel]) -> Runnable[Any, Any]:
    """`llm.with_structured_output(schema, include_raw=True)`.

    The runnable returns `{"raw": AIMessage, "parsed": schema | None, "parsing_error": ...}`,
    so both the parsed model and the raw `usage_metadata` are available.
    """
    if isinstance(llm, ChatAnthropic) and not supports_forced_tool_choice(llm.model):
        return llm.with_structured_output(schema, include_raw=True, method="json_schema")
    return llm.with_structured_output(schema, include_raw=True)


def pricing_for(model: str) -> tuple[float, float]:
    """USD per 1M (input, output) tokens for a model ID."""
    matches = [prefix for prefix in MODEL_PRICING if model.startswith(prefix)]
    if matches:
        return MODEL_PRICING[max(matches, key=len)]
    return DEFAULT_HAIKU_PRICING if "haiku" in model else DEFAULT_SONNET_PRICING


def extract_token_usage(
    response: Any,
    running: TokenUsage | None = None,
    model: str | None = None,
) -> TokenUsage:
    """Read `response.usage_metadata` and add it to the running totals."""
    usage = getattr(response, "usage_metadata", None) or {}
    input_tokens = int(usage.get("input_tokens") or 0)
    output_tokens = int(usage.get("output_tokens") or 0)
    input_price, output_price = pricing_for(model or get_settings().claude_agent_model)
    cost = (input_tokens * input_price + output_tokens * output_price) / 1_000_000

    totals = running or TokenUsage()
    return TokenUsage(
        input_tokens=totals.input_tokens + input_tokens,
        output_tokens=totals.output_tokens + output_tokens,
        estimated_cost_usd=round(totals.estimated_cost_usd + cost, 6),
    )
