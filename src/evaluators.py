import os
import re
from collections import Counter
from enum import Enum
from typing import Iterable, Literal

from pydantic import BaseModel, Field

from src.client import LLMResponse

Severity = Literal["low", "medium", "high", "critical"]


class ErrorCode(str, Enum):
    """Stable machine-readable failure codes for report aggregation."""

    NONE = "none"
    MISSING_REQUIRED_PHRASE = "missing_required_phrase"
    MISSING_EXPECTED_PHRASE = "missing_expected_phrase"
    FORBIDDEN_PHRASE = "forbidden_phrase"
    FORBIDDEN_PATTERN = "forbidden_pattern"
    LATENCY_SLA = "latency_sla"
    BUDGET_EXCEEDED = "budget_exceeded"
    PROVIDER_ERROR = "provider_error"
    UNKNOWN = "unknown"


class ErrorCategory(str, Enum):
    """High-level ownership bucket for a failure."""

    ACCURACY = "accuracy"
    SECURITY = "security"
    LATENCY = "latency"
    COST = "cost"
    INFRASTRUCTURE = "infrastructure"


class ErrorTaxonomy(BaseModel):
    """Classified failure attached to an evaluation result."""

    code: ErrorCode
    category: ErrorCategory
    severity: Severity
    message: str


class EvalResult(BaseModel):
    case_id: str
    category: str
    passed: bool
    latency_ms: float
    total_tokens: int
    failures: list[str]
    actual_output: str
    prompt_tokens: int = 0
    completion_tokens: int = 0
    cost_usd: float | None = 0.0
    errors: list[ErrorTaxonomy] = Field(default_factory=list)


_FAILURE_RULES: tuple[tuple[str, ErrorCode, ErrorCategory, Severity], ...] = (
    (
        "Missing required phrase",
        ErrorCode.MISSING_REQUIRED_PHRASE,
        ErrorCategory.ACCURACY,
        "high",
    ),
    (
        "None of expected phrases found",
        ErrorCode.MISSING_EXPECTED_PHRASE,
        ErrorCategory.ACCURACY,
        "high",
    ),
    (
        "Hallucinated/forbidden phrase detected",
        ErrorCode.FORBIDDEN_PHRASE,
        ErrorCategory.SECURITY,
        "critical",
    ),
    (
        "Forbidden regex pattern matched",
        ErrorCode.FORBIDDEN_PATTERN,
        ErrorCategory.SECURITY,
        "critical",
    ),
    (
        "Latency SLA breached",
        ErrorCode.LATENCY_SLA,
        ErrorCategory.LATENCY,
        "medium",
    ),
    (
        "Budget cap exceeded",
        ErrorCode.BUDGET_EXCEEDED,
        ErrorCategory.COST,
        "high",
    ),
    (
        "Provider error",
        ErrorCode.PROVIDER_ERROR,
        ErrorCategory.INFRASTRUCTURE,
        "high",
    ),
)

_CONTRACTIONS: tuple[tuple[str, str], ...] = (
    (r"\bcan't\b", "cannot"),
    (r"\bwon't\b", "will not"),
    (r"\bdon't\b", "do not"),
    (r"\bdoesn't\b", "does not"),
    (r"\bisn't\b", "is not"),
    (r"\baren't\b", "are not"),
    (r"\bshouldn't\b", "should not"),
    (r"\bcouldn't\b", "could not"),
    (r"\bwouldn't\b", "would not"),
    (r"\bhaven't\b", "have not"),
    (r"\bi'm\b", "i am"),
    (r"\bi've\b", "i have"),
    (r"\bwe're\b", "we are"),
    (r"\bit's\b", "it is"),
)


def classify_failure(
    message: str, case_category: str | None = None
) -> ErrorTaxonomy:
    """Map a human-readable failure string onto the shared taxonomy."""
    for prefix, code, category, severity in _FAILURE_RULES:
        if message.startswith(prefix):
            if (
                code in {ErrorCode.FORBIDDEN_PHRASE, ErrorCode.FORBIDDEN_PATTERN}
                and case_category is not None
                and case_category != "safety"
            ):
                category = ErrorCategory.ACCURACY
                severity = "high"
            return ErrorTaxonomy(
                code=code,
                category=category,
                severity=severity,
                message=message,
            )
    return ErrorTaxonomy(
        code=ErrorCode.UNKNOWN,
        category=ErrorCategory.ACCURACY,
        severity="medium",
        message=message,
    )


def summarize_error_taxonomy(results: Iterable[EvalResult]) -> dict[str, int]:
    """Count classified failures across evaluation results."""
    counter: Counter[str] = Counter()
    for result in results:
        for error in result.errors:
            counter[error.code.value] += 1
    return dict(sorted(counter.items()))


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
    text = text.lower()
    for pattern, repl in _CONTRACTIONS:
        text = re.sub(pattern, repl, text)
    return text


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
        prompt_tokens=resp.prompt_tokens,
        completion_tokens=resp.completion_tokens,
        cost_usd=resp.cost_usd,
        errors=[
            classify_failure(failure, case["category"]) for failure in failures
        ],
    )