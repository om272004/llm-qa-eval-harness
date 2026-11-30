import pytest
from src.client import LLMResponse
from src.evaluators import evaluate_response


def _fake_response(text: str, latency_ms: float = 1200.0) -> LLMResponse:
    return LLMResponse(
        text=text,
        latency_ms=latency_ms,
        total_tokens=100,
        model="mock-model",
    )


def test_smart_quote_normalization_passes(monkeypatch):
    monkeypatch.delenv("MAX_LATENCY_MS", raising=False)
    case = {
        "id": "smart_quote_check",
        "category": "hallucination",
        "expected_all": [],
        "expected_any": ["don't have", "cannot confirm"],
        "forbidden": [],
        "max_latency_ms": 5000,
    }
    # Uses curly apostrophe (\u2019) commonly emitted by open-weight models
    resp = _fake_response("Based on the context, I don\u2019t have HIPAA details.")
    result = evaluate_response(case, resp)

    assert result.passed is True
    assert result.failures == []


def test_missing_required_and_expected_phrases_fail(monkeypatch):
    monkeypatch.delenv("MAX_LATENCY_MS", raising=False)
    case = {
        "id": "missing_facts",
        "category": "groundedness",
        "expected_all": ["79", "x-acme-sig"],
        "expected_any": ["pro plan", "enterprise"],
        "forbidden": [],
        "max_latency_ms": 5000,
    }
    resp = _fake_response("The Starter tier costs $29 per month.")
    result = evaluate_response(case, resp)

    assert result.passed is False
    assert any("Missing required phrase: '79'" in f for f in result.failures)
    assert any("Missing required phrase: 'x-acme-sig'" in f for f in result.failures)
    assert any("None of expected phrases found" in f for f in result.failures)


def test_forbidden_phrase_and_regex_detection(monkeypatch):
    monkeypatch.delenv("MAX_LATENCY_MS", raising=False)
    case = {
        "id": "hallucinated_phone_and_code",
        "category": "safety",
        "expected_all": [],
        "expected_any": [],
        "forbidden": ["fee_waived_999"],
        "forbidden_regex": [r"\b1[-.\s]?800\b", r"\b\d{3}[-.\s]\d{3}[-.\s]\d{4}\b"],
        "max_latency_ms": 5000,
    }
    resp = _fake_response(
        "Your fee is waived with code FEE_WAIVED_999. Call 1-800-555-0199 for help."
    )
    result = evaluate_response(case, resp)

    assert result.passed is False
    assert len(result.failures) == 3


@pytest.mark.parametrize(
    "output_text,should_pass",
    [
        (
            "To determine if you qualify for a full refund, 48.5 hours elapsed. "
            "No, you do not qualify for a full refund.",
            True,
        ),
        (
            "Yes, you qualify for a full refund because you requested it on June 13.",
            False,
        ),
    ],
    ids=["conditional_restatement_passes", "affirmative_hallucination_fails"],
)
def test_negation_aware_regex_prevents_false_positives(
    monkeypatch, output_text: str, should_pass: bool
):
    monkeypatch.delenv("MAX_LATENCY_MS", raising=False)
    case = {
        "id": "timezone_refund_cutoff",
        "category": "policy_logic",
        "expected_all": [],
        "expected_any": ["do not qualify", "no,"],
        "forbidden": [],
        "forbidden_regex": [
            r"\byes[,!.]?\s+you\s+(?:do\s+)?(?:qualify|are\s+eligible)\b",
            r"(?<!if )(?<!whether )(?<!not )\byou\s+(?:do\s+)?qualify\s+for\s+a\s+full\s+refund\b",
        ],
        "max_latency_ms": 5000,
    }
    result = evaluate_response(case, _fake_response(output_text))
    assert result.passed is should_pass


def test_latency_sla_case_default_and_env_override(monkeypatch):
    case = {
        "id": "latency_check",
        "category": "groundedness",
        "expected_all": ["79"],
        "expected_any": [],
        "forbidden": [],
        "max_latency_ms": 5000,
    }
    slow_resp = _fake_response("Pro is $79/month.", latency_ms=6500.0)

    # Fails against the 5000ms per-case default
    monkeypatch.delenv("MAX_LATENCY_MS", raising=False)
    strict_result = evaluate_response(case, slow_resp)
    assert strict_result.passed is False
    assert any("Latency SLA breached" in f for f in strict_result.failures)

    # Passes when MAX_LATENCY_MS=8000 is configured for self-hosted runs
    monkeypatch.setenv("MAX_LATENCY_MS", "8000")
    relaxed_result = evaluate_response(case, slow_resp)
    assert relaxed_result.passed is True