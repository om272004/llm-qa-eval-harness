"""Environment-driven provider resolution.

Two routes, both configured only through ``.env``:

* ``PROVIDER=gemini`` (or ``google``) uses the native Google Gen AI SDK
  with ``GEMINI_API_KEY`` (or ``GOOGLE_API_KEY``) and ``GEMINI_MODEL``.
* ``PROVIDER=openai_compatible`` uses any OpenAI-compatible endpoint
  with ``OPENAI_BASE_URL``, ``OPENAI_API_KEY``, and ``OPENAI_MODEL``.

Any provider (NanoGPT, Groq, OpenRouter, Ollama, ...) is just a different
set of ``OPENAI_*`` values, so no provider-specific code or variables are
needed.
"""

from __future__ import annotations

import os

GEMINI_PROVIDER_NAMES = {"gemini", "google"}
OPENAI_PROVIDER_NAMES = {"openai_compatible", "openai"}
GENERIC_PROVIDER = "openai_compatible"


def normalize_provider(raw: str | None = None) -> str:
    """Resolve ``PROVIDER`` to ``gemini`` or ``openai_compatible``.

    When ``PROVIDER`` is unset or blank, infer ``openai_compatible`` if any
    ``OPENAI_*`` setting is present; otherwise default to ``gemini``.
    """
    if raw is None:
        raw = os.getenv("PROVIDER")
    value = (raw or "").strip().lower()
    if not value:
        if any(
            os.getenv(name, "").strip()
            for name in ("OPENAI_BASE_URL", "OPENAI_API_KEY", "OPENAI_MODEL")
        ):
            return GENERIC_PROVIDER
        return "gemini"
    if value in GEMINI_PROVIDER_NAMES:
        return "gemini"
    if value in OPENAI_PROVIDER_NAMES:
        return GENERIC_PROVIDER
    raise ValueError(
        f"Unsupported PROVIDER '{raw}'. Use 'gemini' for Google, or "
        "'openai_compatible' with OPENAI_BASE_URL, OPENAI_API_KEY, and "
        "OPENAI_MODEL for any OpenAI-compatible provider."
    )


def get_provider() -> str:
    """Return the normalized provider configured in the environment."""
    return normalize_provider(os.getenv("PROVIDER"))


def is_gemini(provider: str) -> bool:
    return normalize_provider(provider) == "gemini"


def env_lookup_names(provider: str, suffix: str) -> list[str]:
    """Return the env var names for a setting, in precedence order."""
    if is_gemini(provider):
        if suffix == "API_KEY":
            return ["GEMINI_API_KEY", "GOOGLE_API_KEY"]
        if suffix == "MODEL":
            return ["GEMINI_MODEL"]
        return [f"GEMINI_{suffix}"]
    return [f"OPENAI_{suffix}"]


def get_env_value(provider: str, suffix: str) -> str | None:
    """Read a provider setting from the first populated env var."""
    for name in env_lookup_names(provider, suffix):
        value = os.getenv(name, "").strip()
        if value:
            return value
    return None


def get_model_from_env(provider: str | None = None) -> str:
    """Return the configured model ID for ``provider``."""
    provider = normalize_provider(provider)
    if is_gemini(provider):
        return get_env_value(provider, "MODEL") or "gemini-2.5-flash"
    model = get_env_value(provider, "MODEL")
    if not model:
        raise ValueError(
            "OPENAI_MODEL is missing. Set it in .env to the model ID your "
            "OpenAI-compatible endpoint serves."
        )
    return model


def set_model_env(provider: str, model_id: str) -> str:
    """Persist ``model_id`` into the env var used by ``provider``."""
    provider = normalize_provider(provider)
    if is_gemini(provider):
        os.environ["GEMINI_MODEL"] = model_id
        return "GEMINI_MODEL"
    os.environ["OPENAI_MODEL"] = model_id
    return "OPENAI_MODEL"
