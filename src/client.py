import json
import os
import re
import time
from functools import lru_cache
from pathlib import Path
from typing import TypeVar

from dotenv import load_dotenv
from google import genai
from google.genai import errors as genai_errors
from google.genai import types as genai_types
from openai import (
    APIConnectionError,
    APIStatusError,
    APITimeoutError,
    OpenAI,
    RateLimitError,
)
from pydantic import BaseModel

from src.models import estimate_cost_usd, find_model, resolve_model_id_from_env
from src.providers import (
    env_lookup_names,
    get_env_value,
    get_model_from_env,
    get_provider,
)

load_dotenv()

T = TypeVar("T", bound=BaseModel)

PROJECT_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_SYSTEM_PROMPT_PATH = PROJECT_ROOT / "prompts" / "system_prompt.md"
BASE_ROLE_PROMPT = "You are a customer support assistant."


class LLMResponse(BaseModel):
    text: str
    latency_ms: float
    total_tokens: int
    model: str
    prompt_tokens: int = 0
    completion_tokens: int = 0
    cost_usd: float | None = 0.0


class BudgetExceededError(RuntimeError):
    """Raised when a run would exceed the configured USD cost cap."""


class UnknownCostError(RuntimeError):
    """Raised when a cost cap is set but the model has no known pricing."""


def _unknown_pricing_message(model_id: str) -> str:
    return (
        f"MAX_TOTAL_COST_USD is set but pricing for model '{model_id}' is unknown. "
        "Provide --input-price/--output-price to src.report or add a "
        "models.local.json entry for this model."
    )


_session_cost_usd = 0.0


def reset_cost_tracker() -> None:
    """Reset the process-wide estimated spend accumulator."""
    global _session_cost_usd
    _session_cost_usd = 0.0


def get_session_cost_usd() -> float:
    """Return estimated spend accumulated by this process."""
    return round(_session_cost_usd, 8)


def _cost_cap_usd() -> float | None:
    raw = os.getenv("MAX_TOTAL_COST_USD", "").strip() or os.getenv(
        "MAX_COST_USD", ""
    ).strip()
    if not raw:
        return None
    try:
        cap = float(raw)
    except ValueError as err:
        raise ValueError(
            "MAX_TOTAL_COST_USD (or MAX_COST_USD) must be a number, e.g. 1.50"
        ) from err
    return cap if cap > 0 else None


def get_cost_cap_usd() -> float | None:
    """Return the configured USD cost cap, if any."""
    return _cost_cap_usd()


def _assert_budget_available() -> None:
    cap = _cost_cap_usd()
    if cap is None:
        return
    model_id = resolve_model_id_from_env()
    if find_model(model_id) is None:
        raise UnknownCostError(_unknown_pricing_message(model_id))
    if _session_cost_usd >= cap:
        raise BudgetExceededError(
            f"Budget cap exceeded: ${_session_cost_usd:.6f} spent of "
            f"${cap:.6f} allowed. Increase MAX_TOTAL_COST_USD to continue."
        )


def record_usage(
    model_id: str, prompt_tokens: int, completion_tokens: int
) -> float | None:
    """Track estimated spend and enforce MAX_TOTAL_COST_USD.

    The check happens after recording so the first call that crosses the cap
    fails the run instead of silently overspending. Returns None when pricing
    is unknown; a configured cap is rejected for unknown-priced models.
    """
    global _session_cost_usd
    cost = estimate_cost_usd(model_id, prompt_tokens, completion_tokens)
    if cost is None:
        if _cost_cap_usd() is not None:
            raise UnknownCostError(_unknown_pricing_message(model_id))
        return None
    _session_cost_usd = round(_session_cost_usd + cost, 8)

    cap = _cost_cap_usd()
    if cap is not None and _session_cost_usd > cap:
        raise BudgetExceededError(
            f"Budget cap exceeded: ${_session_cost_usd:.6f} spent of "
            f"${cap:.6f} allowed. Increase MAX_TOTAL_COST_USD to continue."
        )
    return cost


def _split_prompt_front_matter(raw: str) -> tuple[dict[str, str], str]:
    """Split optional `---` front matter from a Markdown prompt body."""
    if not raw.startswith("---"):
        return {}, raw

    parts = raw.split("---", 2)
    if len(parts) != 3:
        return {}, raw

    metadata: dict[str, str] = {}
    for line in parts[1].splitlines():
        if ":" not in line:
            continue
        key, value = line.split(":", 1)
        metadata[key.strip().lower()] = value.strip().strip("'\"")
    return metadata, parts[2]


@lru_cache(maxsize=8)
def _load_prompt_file(path_str: str) -> tuple[str, dict[str, str]]:
    path = Path(path_str)
    if not path.exists():
        raise FileNotFoundError(
            f"System prompt not found at {path}. "
            "Restore prompts/system_prompt.md or set SYSTEM_PROMPT_PATH."
        )
    metadata, body = _split_prompt_front_matter(
        path.read_text(encoding="utf-8-sig")
    )
    prompt = body.strip()
    if not prompt:
        raise ValueError(f"System prompt at {path} is empty.")
    return prompt, metadata


def _prompt_path() -> Path:
    override = os.getenv("SYSTEM_PROMPT_PATH", "").strip()
    return Path(override) if override else DEFAULT_SYSTEM_PROMPT_PATH


def load_system_prompt() -> str:
    """Load the versioned system prompt body and prepend the base role."""
    prompt, _ = _load_prompt_file(str(_prompt_path().resolve()))
    return f"{BASE_ROLE_PROMPT}\n\n{prompt}"


def get_system_prompt_version() -> str:
    """Return the prompt's declared version, e.g. ``v1``."""
    _, metadata = _load_prompt_file(str(_prompt_path().resolve()))
    return metadata.get("version", "unversioned")


def _get_provider() -> str:
    return get_provider()


def _get_gemini_client() -> tuple[genai.Client, str]:
    api_key = get_env_value("gemini", "API_KEY")
    if not api_key:
        raise ValueError(
            "GEMINI_API_KEY (or GOOGLE_API_KEY) is missing. Add it to your .env file."
        )
    model_name = get_model_from_env("gemini")
    return genai.Client(api_key=api_key), model_name


def _get_openai_client() -> tuple[OpenAI, str]:
    provider = get_provider()
    base_url = get_env_value(provider, "BASE_URL")
    if not base_url:
        names = " or ".join(env_lookup_names(provider, "BASE_URL"))
        raise ValueError(
            f"Base URL is missing for provider '{provider}'. Set {names} in .env "
            "(for example https://HOST/v1)."
        )
    api_key = get_env_value(provider, "API_KEY") or "not-needed"
    model_name = get_model_from_env(provider)
    timeout = float(get_env_value(provider, "TIMEOUT_SEC") or "120")
    client = OpenAI(
        base_url=base_url.rstrip("/"),
        api_key=api_key,
        timeout=timeout,
    )
    return client, model_name


def _apply_openai_options(kwargs: dict) -> dict:
    reasoning_effort = get_env_value(get_provider(), "REASONING_EFFORT") or ""
    if reasoning_effort:
        kwargs["reasoning_effort"] = reasoning_effort.lower()
    return kwargs


def _extract_retry_seconds(err_text: str, default: float = 62.0) -> float:
    match = re.search(r"retry in (\d+(?:\.\d+)?)s", err_text, re.IGNORECASE)
    if match:
        return float(match.group(1)) + 2.0
    return default


def _generate_gemini_with_retry(
    client: genai.Client,
    model_name: str,
    contents: str,
    config: genai_types.GenerateContentConfig,
    max_retries: int = 3,
):
    for attempt in range(max_retries):
        try:
            start = time.perf_counter()
            response = client.models.generate_content(
                model=model_name,
                contents=contents,
                config=config,
            )
            latency_ms = round((time.perf_counter() - start) * 1000, 1)
            return response, latency_ms
        except genai_errors.ClientError as err:
            if "429" in str(err) and attempt < max_retries - 1:
                wait_sec = _extract_retry_seconds(str(err))
                print(f"[Gemini Rate Limit] 429 hit. Waiting {wait_sec:.0f}s...")
                time.sleep(wait_sec)
                continue
            raise


def _generate_openai_with_retry(
    client: OpenAI,
    kwargs: dict,
    max_retries: int = 3,
):
    retryable_codes = {429, 502, 503, 504}
    for attempt in range(max_retries):
        try:
            start = time.perf_counter()
            response = client.chat.completions.create(**kwargs)
            latency_ms = round((time.perf_counter() - start) * 1000, 1)
            return response, latency_ms
        except (RateLimitError, APITimeoutError, APIConnectionError) as err:
            if attempt < max_retries - 1:
                wait_sec = 3 * (attempt + 1)
                print(
                    f"[OpenAI-Compatible Retry] {type(err).__name__}. Waiting {wait_sec}s..."
                )
                time.sleep(wait_sec)
                continue
            raise
        except APIStatusError as err:
            if err.status_code in retryable_codes and attempt < max_retries - 1:
                wait_sec = 3 * (attempt + 1)
                print(
                    f"[OpenAI-Compatible Retry] HTTP {err.status_code}. Waiting {wait_sec}s..."
                )
                time.sleep(wait_sec)
                continue
            raise


def _extract_json_str(raw_text: str) -> str:
    text = raw_text.strip()
    fence_match = re.search(r"```(?:json)?\s*(\{.*?\})\s*```", text, re.DOTALL)
    if fence_match:
        return fence_match.group(1).strip()
    return text


def query_bot(context: str, question: str) -> LLMResponse:
    _assert_budget_available()
    system_prompt = load_system_prompt()
    user_prompt = f"Context:\n{context}\n\nUser Question:\n{question}"
    provider = _get_provider()

    if provider == "gemini":
        client, model_name = _get_gemini_client()
        config = genai_types.GenerateContentConfig(
            system_instruction=system_prompt,
            temperature=0.0,
        )
        response, latency_ms = _generate_gemini_with_retry(
            client, model_name, user_prompt, config
        )
        usage = getattr(response, "usage_metadata", None)
        prompt_tokens = int(getattr(usage, "prompt_token_count", 0) or 0)
        completion_tokens = int(getattr(usage, "candidates_token_count", 0) or 0)
        total_tokens = int(
            getattr(usage, "total_token_count", 0)
            or (prompt_tokens + completion_tokens)
        )
        cost_usd = record_usage(model_name, prompt_tokens, completion_tokens)
        return LLMResponse(
            text=(response.text or "").strip(),
            latency_ms=latency_ms,
            total_tokens=total_tokens,
            model=model_name,
            prompt_tokens=prompt_tokens,
            completion_tokens=completion_tokens,
            cost_usd=cost_usd,
        )

    client, model_name = _get_openai_client()
    kwargs = _apply_openai_options(
        {
            "model": model_name,
            "temperature": 0.0,
            "messages": [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_prompt},
            ],
        }
    )
    response, latency_ms = _generate_openai_with_retry(client, kwargs)
    text = (response.choices[0].message.content or "").strip()
    prompt_tokens = int(getattr(response.usage, "prompt_tokens", 0) or 0)
    completion_tokens = int(getattr(response.usage, "completion_tokens", 0) or 0)
    total_tokens = int(
        getattr(response.usage, "total_tokens", 0)
        or (prompt_tokens + completion_tokens)
    )
    cost_usd = record_usage(model_name, prompt_tokens, completion_tokens)
    return LLMResponse(
        text=text,
        latency_ms=latency_ms,
        total_tokens=total_tokens,
        model=model_name,
        prompt_tokens=prompt_tokens,
        completion_tokens=completion_tokens,
        cost_usd=cost_usd,
    )


def query_structured(
    prompt: str,
    schema: type[T],
    system_instruction: str,
) -> tuple[T, float]:
    _assert_budget_available()
    provider = _get_provider()

    if provider == "gemini":
        client, model_name = _get_gemini_client()
        config = genai_types.GenerateContentConfig(
            system_instruction=system_instruction,
            temperature=0.0,
            response_mime_type="application/json",
            response_schema=schema,
        )
        response, latency_ms = _generate_gemini_with_retry(
            client, model_name, prompt, config
        )
        usage = getattr(response, "usage_metadata", None)
        record_usage(
            model_name,
            int(getattr(usage, "prompt_token_count", 0) or 0),
            int(getattr(usage, "candidates_token_count", 0) or 0),
        )
        parsed = schema.model_validate_json((response.text or "").strip())
        return parsed, latency_ms

    client, model_name = _get_openai_client()
    schema_json = json.dumps(schema.model_json_schema(), indent=2)
    full_system = (
        f"{system_instruction}\n\n"
        f"Respond ONLY with a single valid JSON object matching this JSON Schema "
        f"(no extra prose, no markdown):\n{schema_json}"
    )
    kwargs = _apply_openai_options(
        {
            "model": model_name,
            "temperature": 0.0,
            "response_format": {"type": "json_object"},
            "messages": [
                {"role": "system", "content": full_system},
                {"role": "user", "content": prompt},
            ],
        }
    )
    try:
        response, latency_ms = _generate_openai_with_retry(client, kwargs)
    except APIStatusError as err:
        # Fallback for self-hosted servers that reject response_format=json_object
        if err.status_code == 400:
            kwargs.pop("response_format", None)
            response, latency_ms = _generate_openai_with_retry(client, kwargs)
        else:
            raise

    prompt_tokens = int(getattr(response.usage, "prompt_tokens", 0) or 0)
    completion_tokens = int(getattr(response.usage, "completion_tokens", 0) or 0)
    record_usage(model_name, prompt_tokens, completion_tokens)
    raw_text = (response.choices[0].message.content or "").strip()
    parsed = schema.model_validate_json(_extract_json_str(raw_text))
    return parsed, latency_ms
