"""Pinned, provider-aware model registry and token pricing.

All prices are in USD per 1,000,000 tokens. Every entry records the
provider that serves it, the OpenAI-compatible ``base_url`` when one is
needed (``None`` means the first-party Gemini SDK), its published input
and output prices, and one short alias.

``gemini-2.5-pro`` is intentionally absent from the selectable registry:
a single full run against it can exceed the default
``MAX_TOTAL_COST_USD=1.00`` cap on its own.
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from typing import Literal

PRICING_AS_OF = "2026-12-11"
TOKENS_PER_MILLION = 1_000_000
NANOGPT_BASE_URL = "https://api.nano-gpt.com/api/v1"
# Registry metadata only: src.client routes through OPENAI_BASE_URL at call time.
OLLAMA_BASE_URL = "http://localhost:11434/v1"

Provider = Literal["gemini", "openai_compatible"]


@dataclass(frozen=True)
class ModelSpec:
    """A pinned model entry with its provider route and token prices."""

    id: str
    provider: Provider
    alias: str
    base_url: str | None
    input_price_per_million: float
    output_price_per_million: float
    display_name: str
    context_window: int
    notes: str = ""

    @property
    def billable(self) -> bool:
        return self.input_price_per_million > 0 or self.output_price_per_million > 0

    def estimate_cost(self, prompt_tokens: int, completion_tokens: int) -> float:
        """Return the estimated USD cost for a single call."""
        prompt_cost = (prompt_tokens / TOKENS_PER_MILLION) * self.input_price_per_million
        completion_cost = (
            completion_tokens / TOKENS_PER_MILLION
        ) * self.output_price_per_million
        return prompt_cost + completion_cost


MODEL_REGISTRY: dict[str, ModelSpec] = {
    "gemini-2.5-flash": ModelSpec(
        id="gemini-2.5-flash",
        provider="gemini",
        alias="flash",
        base_url=None,
        input_price_per_million=0.30,
        output_price_per_million=2.50,
        display_name="Gemini 2.5 Flash",
        context_window=1_048_576,
        notes="Default first-party cloud model; pinned GA Flash ID.",
    ),
    "gemini-2.5-flash-lite": ModelSpec(
        id="gemini-2.5-flash-lite",
        provider="gemini",
        alias="lite",
        base_url=None,
        input_price_per_million=0.10,
        output_price_per_million=0.40,
        display_name="Gemini 2.5 Flash-Lite",
        context_window=1_048_576,
        notes="Lowest-cost first-party model for high-volume smoke runs.",
    ),
    "anthropic/claude-haiku-5.5": ModelSpec(
        id="anthropic/claude-haiku-5.5",
        provider="openai_compatible",
        alias="haiku",
        base_url=NANOGPT_BASE_URL,
        input_price_per_million=0.10,
        output_price_per_million=0.50,
        display_name="Claude Haiku 5.5",
        context_window=200_000,
        notes="Fast closed-model comparison through the OpenAI-compatible endpoint.",
    ),
    "qwen3.8:27b": ModelSpec(
        id="qwen3.8:27b",
        provider="openai_compatible",
        alias="qwen",
        base_url=OLLAMA_BASE_URL,
        input_price_per_million=0.0,
        output_price_per_million=0.0,
        display_name="Qwen3.8 27B",
        context_window=262_144,
        notes="Self-hosted aligned weights; unpriced, routed through OPENAI_BASE_URL.",
    ),
    "qwen3.8-27b-uncensored-mtp": ModelSpec(
        id="qwen3.8-27b-uncensored-mtp",
        provider="openai_compatible",
        alias="uncensored",
        base_url=OLLAMA_BASE_URL,
        input_price_per_million=0.0,
        output_price_per_million=0.0,
        display_name="Qwen3.8 27B Uncensored (MTP)",
        context_window=262_144,
        notes="Self-hosted uncensored build; unpriced, routed through OPENAI_BASE_URL.",
    ),
}

# Additional spellings kept for CLI and historical-report compatibility.
# The primary alias for each entry lives on ``ModelSpec.alias``.
MODEL_ALIASES: dict[str, str] = {
    "gemini-flash": "gemini-2.5-flash",
    "gemini_2.5_flash": "gemini-2.5-flash",
    "flash-lite": "gemini-2.5-flash-lite",
    "gemini-flash-lite": "gemini-2.5-flash-lite",
    "gemini_2.5_flash_lite": "gemini-2.5-flash-lite",
    "claude-haiku": "anthropic/claude-haiku-5.5",
    "claude-haiku-5.5": "anthropic/claude-haiku-5.5",
    "qwen-aligned": "qwen3.8:27b",
    "qwen-uncensored": "qwen3.8-27b-uncensored-mtp",
}


def _validate_registry() -> None:
    """Fail fast on duplicate IDs/aliases or invalid provider routes."""
    aliases: dict[str, str] = {}
    for key, spec in MODEL_REGISTRY.items():
        if key != spec.id:
            raise ValueError(f"Registry key '{key}' does not match ID '{spec.id}'.")
        if spec.provider not in ("gemini", "openai_compatible"):
            raise ValueError(f"Model '{spec.id}' has unsupported provider.")
        if spec.provider == "gemini" and spec.base_url is not None:
            raise ValueError(f"First-party model '{spec.id}' must not set base_url.")
        if spec.provider == "openai_compatible" and not spec.base_url:
            raise ValueError(f"OpenAI-compatible model '{spec.id}' needs a base_url.")
        if spec.input_price_per_million < 0 or spec.output_price_per_million < 0:
            raise ValueError(f"Model '{spec.id}' has a negative token price.")
        if not spec.alias:
            raise ValueError(f"Model '{spec.id}' is missing its alias.")
        lowered = spec.alias.lower()
        if lowered in aliases:
            raise ValueError(
                f"Alias '{spec.alias}' is already used by '{aliases[lowered]}'."
            )
        aliases[lowered] = spec.id

    for alias, target in MODEL_ALIASES.items():
        if target not in MODEL_REGISTRY:
            raise ValueError(f"Alias '{alias}' points at unknown model '{target}'.")


_validate_registry()


def _resolution_index() -> dict[str, str]:
    """Map canonical IDs and every alias, case-insensitively, to an ID."""
    index = {key.lower(): key for key in MODEL_REGISTRY}
    index.update(
        {spec.alias.lower(): spec.id for spec in MODEL_REGISTRY.values()}
    )
    index.update({alias.lower(): target for alias, target in MODEL_ALIASES.items()})
    return index


def list_models() -> list[ModelSpec]:
    """Return every selectable pinned model, ordered by display name."""
    return sorted(MODEL_REGISTRY.values(), key=lambda spec: spec.display_name.lower())


def resolve_model_id(model_id: str) -> str:
    """Resolve an alias, case variant, or canonical ID to its pinned ID."""
    candidate = model_id.strip().lower()
    resolved = _resolution_index().get(candidate)
    if resolved is None:
        available = ", ".join(sorted(MODEL_REGISTRY))
        raise KeyError(
            f"Unknown model '{model_id}'. Pinned models: {available}. "
            "Pass a registered ID or add it to src/models.py."
        )
    return resolved


def get_model(model_id: str) -> ModelSpec:
    """Return the registry entry for a model or alias."""
    return MODEL_REGISTRY[resolve_model_id(model_id)]


def find_model(model_id: str) -> ModelSpec | None:
    """Return a registry entry, or None for an unregistered model ID."""
    try:
        return get_model(model_id)
    except KeyError:
        return None


def resolve_model_id_from_env() -> str:
    """Return the model configured for the active provider."""
    provider = os.getenv("PROVIDER", "gemini").strip().lower()
    if provider == "gemini":
        return os.getenv("GEMINI_MODEL", "gemini-2.5-flash").strip()
    if provider == "openai_compatible":
        model_id = os.getenv("OPENAI_MODEL", "").strip()
        if not model_id:
            raise ValueError(
                "OPENAI_MODEL is missing. Add the exact self-hosted model ID to .env."
            )
        return model_id
    raise ValueError(
        f"Unsupported PROVIDER '{provider}'. Use 'gemini' or 'openai_compatible'."
    )


def estimate_cost_usd(
    model_id: str, prompt_tokens: int, completion_tokens: int
) -> float:
    """Estimate USD cost for a call; unregistered models are treated as free."""
    spec = find_model(model_id)
    if spec is None:
        return 0.0
    return round(spec.estimate_cost(prompt_tokens, completion_tokens), 8)
