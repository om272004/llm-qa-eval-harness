"""Pinned model registry and token pricing.

All prices are in USD per 1,000,000 tokens. Each entry records its
routing class (``gemini`` for the native Google SDK vs
``openai_compatible`` for any OpenAI-compatible endpoint), published
input and output prices, and one short alias. Base URLs, API keys, and
model IDs are read from ``.env`` by :mod:`src.providers`, so no
provider-specific code is needed to point the harness at a new endpoint.

``gemini-2.5-pro`` is intentionally absent from the selectable registry:
a single full run against it can exceed the default
``MAX_TOTAL_COST_USD=1.00`` cap on its own.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from src.providers import get_model_from_env

PRICING_AS_OF = "2026-12-17"
TOKENS_PER_MILLION = 1_000_000
LOCAL_MODELS_PATH = Path(__file__).resolve().parent.parent / "models.local.json"

Provider = Literal["gemini", "openai_compatible"]


@dataclass(frozen=True)
class ModelSpec:
    """A pinned model entry with its provider route and token prices."""

    id: str
    provider: Provider
    alias: str
    input_price_per_million: float
    output_price_per_million: float
    display_name: str
    context_window: int
    # Optional informational endpoint; runtime routing always uses .env.
    base_url: str | None = None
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
        input_price_per_million=0.10,
        output_price_per_million=0.40,
        display_name="Gemini 2.5 Flash-Lite",
        context_window=1_048_576,
        notes="Lowest-cost first-party model for high-volume smoke runs.",
    ),
    "gemini-3.5-flash-lite": ModelSpec(
        id="gemini-3.5-flash-lite",
        provider="gemini",
        alias="lite35",
        input_price_per_million=0.30,
        output_price_per_million=2.50,
        display_name="Gemini 3.5 Flash-Lite",
        context_window=1_048_576,
        notes="run on free AI Studio tier; actual billed cost $0",
    ),
    "anthropic/claude-haiku-5.5": ModelSpec(
        id="anthropic/claude-haiku-5.5",
        provider="openai_compatible",
        alias="haiku",
        input_price_per_million=0.10,
        output_price_per_million=0.50,
        display_name="Claude Haiku 5.5",
        context_window=200_000,
        notes="Pinned pricing for a Claude Haiku endpoint configured via .env.",
    ),
    "openai/gpt-6-luna": ModelSpec(
        id="openai/gpt-6-luna",
        provider="openai_compatible",
        alias="luna",
        input_price_per_million=0.10,
        output_price_per_million=0.50,
        display_name="GPT-6 Luna",
        context_window=1_100_000,
        notes="NanoGPT list price; higher above 272k input tokens.",
    ),
    "deepseek/deepseek-v4.1-flash-1017": ModelSpec(
        id="deepseek/deepseek-v4.1-flash-1017",
        provider="openai_compatible",
        alias="deepseek",
        input_price_per_million=0.10,
        output_price_per_million=0.60,
        display_name="DeepSeek V4.1 Flash 1017",
        context_window=1_048_576,
        notes="NanoGPT list price; October 17, 2026 snapshot.",
    ),
    "qwen/qwen4-35b-a3b": ModelSpec(
        id="qwen/qwen4-35b-a3b",
        provider="openai_compatible",
        alias="qwen4",
        input_price_per_million=0.0225,
        output_price_per_million=0.15,
        display_name="Qwen4 35B A3B",
        context_window=1_048_576,
        notes="NanoGPT list price; 35B total / 3B active MoE.",
    ),
    "qwen3.8:27b": ModelSpec(
        id="qwen3.8:27b",
        provider="openai_compatible",
        alias="qwen",
        input_price_per_million=0.0,
        output_price_per_million=0.0,
        display_name="Qwen3.8 27B",
        context_window=262_144,
        notes="Self-hosted aligned weights; unpriced, endpoint comes from .env.",
    ),
    "qwen3.8-27b-uncensored-mtp": ModelSpec(
        id="qwen3.8-27b-uncensored-mtp",
        provider="openai_compatible",
        alias="uncensored",
        input_price_per_million=0.0,
        output_price_per_million=0.0,
        display_name="Qwen3.8 27B Uncensored (MTP)",
        context_window=262_144,
        notes="Self-hosted uncensored build; unpriced, endpoint comes from .env.",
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


def _registry_lookup(model_id: str) -> ModelSpec | None:
    resolved = _resolution_index().get(model_id.strip().lower())
    if resolved is None:
        return None
    return MODEL_REGISTRY[resolved]


def load_local_models(path: Path | None = None) -> dict[str, ModelSpec]:
    """Load optional custom model pricing from ``models.local.json``."""
    target = path if path is not None else LOCAL_MODELS_PATH
    if not target.exists():
        return {}

    try:
        raw = json.loads(target.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError) as err:
        raise ValueError(f"Could not read {target}: {err}") from err
    if not isinstance(raw, dict) or not isinstance(raw.get("models"), dict):
        raise ValueError(
            f"{target} must contain a top-level 'models' object keyed by model ID."
        )

    specs: dict[str, ModelSpec] = {}
    for model_id, entry in raw["models"].items():
        if not isinstance(model_id, str) or not model_id.strip():
            raise ValueError(f"{target}: model IDs must be non-empty strings.")
        if not isinstance(entry, dict):
            raise ValueError(f"{target}: entry for '{model_id}' must be an object.")
        missing = [
            field
            for field in ("input_price_per_million", "output_price_per_million")
            if field not in entry
        ]
        if missing:
            raise ValueError(
                f"{target}: entry for '{model_id}' is missing {', '.join(missing)}."
            )
        try:
            input_price = float(entry["input_price_per_million"])
            output_price = float(entry["output_price_per_million"])
            context_window = int(entry.get("context_window", 0))
        except (TypeError, ValueError) as err:
            raise ValueError(
                f"{target}: prices and context_window for '{model_id}' must be numbers."
            ) from err
        if input_price < 0 or output_price < 0:
            raise ValueError(
                f"{target}: prices for '{model_id}' must be non-negative."
            )
        canonical = model_id.strip()
        specs[canonical] = ModelSpec(
            id=canonical,
            provider="openai_compatible",
            alias=canonical,
            input_price_per_million=input_price,
            output_price_per_million=output_price,
            display_name=str(entry.get("display_name") or canonical),
            context_window=context_window,
            notes="Pricing from models.local.json.",
        )
    return specs


_PRICE_OVERRIDES: dict[str, ModelSpec] = {}


def clear_price_overrides() -> None:
    """Drop in-process price overrides (mainly for tests)."""
    _PRICE_OVERRIDES.clear()


def set_price_override(
    model_id: str,
    input_price_per_million: float,
    output_price_per_million: float,
) -> ModelSpec:
    """Register explicit USD-per-1M prices for ``model_id`` in this process."""
    raw = model_id.strip()
    if not raw:
        raise ValueError("Model ID for a price override must not be empty.")
    if input_price_per_million < 0 or output_price_per_million < 0:
        raise ValueError("Price overrides must be non-negative.")
    existing = find_model(raw)
    canonical = existing.id if existing is not None else raw
    spec = ModelSpec(
        id=canonical,
        provider=existing.provider if existing is not None else "openai_compatible",
        alias=existing.alias if existing is not None else canonical,
        input_price_per_million=float(input_price_per_million),
        output_price_per_million=float(output_price_per_million),
        display_name=existing.display_name if existing is not None else canonical,
        context_window=existing.context_window if existing is not None else 0,
        base_url=existing.base_url if existing is not None else None,
        notes="Price override from CLI flags.",
    )
    _PRICE_OVERRIDES[canonical.lower()] = spec
    return spec


def list_models() -> list[ModelSpec]:
    """Return every selectable pinned model, ordered by display name."""
    return sorted(MODEL_REGISTRY.values(), key=lambda spec: spec.display_name.lower())


def find_model(model_id: str) -> ModelSpec | None:
    """Return pricing for a registry/local/override model, else None."""
    key = model_id.strip().lower()
    if not key:
        return None
    override = _PRICE_OVERRIDES.get(key)
    if override is not None:
        return override
    spec = _registry_lookup(model_id)
    if spec is not None:
        return _PRICE_OVERRIDES.get(spec.id.lower(), spec)
    for candidate_id, local_spec in load_local_models().items():
        if candidate_id.lower() == key:
            return _PRICE_OVERRIDES.get(local_spec.id.lower(), local_spec)
    return None


def get_model(model_id: str) -> ModelSpec:
    """Return pricing for a model or alias; raise KeyError if unknown."""
    spec = find_model(model_id)
    if spec is None:
        available = ", ".join(sorted(MODEL_REGISTRY))
        raise KeyError(
            f"Unknown model '{model_id}'. Pinned models: {available}. "
            "Any provider model ID can still be used if it is configured in .env."
        )
    return spec


def resolve_model_id(model_id: str) -> str:
    """Resolve an alias, case variant, or canonical ID to its model ID."""
    return get_model(model_id).id


def resolve_model_id_from_env() -> str:
    """Return the model configured for the active provider."""
    return get_model_from_env()


def estimate_cost_usd(
    model_id: str, prompt_tokens: int, completion_tokens: int
) -> float | None:
    """Estimate USD cost for a call; None means pricing is unknown."""
    spec = find_model(model_id)
    if spec is None:
        return None
    return round(spec.estimate_cost(prompt_tokens, completion_tokens), 8)
