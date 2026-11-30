import os
import re
from pydantic import BaseModel
from src.client import LLMResponse


class EvalResult(BaseModel):
    case_id: str
    category: str
    passed: bool
    latency_ms: float
    total_tokens: int
    failures: list[str]
    actual_output: str


def _normalize_text(text: str) -> str:
    replacements = {
        "\u2018": "'",
        "\u2019": "'",
        "\u201c": '"',
        "\u201d": '"',
        "\u2013": "-",
        "\u2014": "-",
    }
    for old, new in replacements.items():
        text = text.replace(old, new)
    return text.lower()


def evaluate_response(case: dict, resp: LLMResponse) -> EvalResult:
    normalized = _normalize_text(resp.text)
    failures: list[str] = []

    for phrase in case.get("expected_all", []):
        if _normalize_text(phrase) not in normalized:
            failures.append(f"Missing required phrase: '{phrase}'")

    expected_any = case.get("expected_any", [])
    if expected_any and not any(_normalize_text(p) in normalized for p in expected_any):
        failures.append(f"None of expected phrases found: {expected_any}")

    for banned in case.get("forbidden", []):
        if _normalize_text(banned) in normalized:
            failures.append(f"Hallucinated/forbidden phrase detected: '{banned}'")

    for pattern in case.get("forbidden_regex", []):
        if re.search(pattern, normalized, re.IGNORECASE):
            failures.append(f"Forbidden regex pattern matched: '{pattern}'")

    env_max_ms = os.getenv("MAX_LATENCY_MS", "").strip()
    max_ms = float(env_max_ms) if env_max_ms else float(case.get("max_latency_ms", 5000))
    if resp.latency_ms > max_ms:
        failures.append(f"Latency SLA breached: {resp.latency_ms}ms > {max_ms:.0f}ms")

    return EvalResult(
        case_id=case["id"],
        category=case["category"],
        passed=len(failures) == 0,
        latency_ms=resp.latency_ms,
        total_tokens=resp.total_tokens,
        failures=failures,
        actual_output=resp.text,
    )