import os

import pytest

from src.client import (
    BudgetExceededError,
    get_session_cost_usd,
    query_bot,
    record_usage,
    reset_cost_tracker,
)
from src.models import (
    MODEL_REGISTRY,
    PRICING_AS_OF,
    estimate_cost_usd,
    find_model,
    get_model,
    resolve_model_id_from_env,
)
from src.providers import get_env_value, get_provider


def test_registry_pins_prices_for_every_model():
    assert PRICING_AS_OF
    assert MODEL_REGISTRY

    for key, spec in MODEL_REGISTRY.items():
        assert key == spec.id
        assert spec.provider in {"gemini", "openai_compatible"}
        assert spec.input_price_per_million >= 0
        assert spec.output_price_per_million >= 0
        assert spec.context_window > 0


def test_registry_alias_resolves_to_pinned_id():
    assert get_model("flash").id == "gemini-2.5-flash"
    assert get_model("qwen-aligned").id == "qwen3.8:27b"
    assert get_model("luna").id == "openai/gpt-6-luna"
    assert get_model("deepseek").id == "deepseek/deepseek-v4.1-flash-1017"
    assert get_model("qwen4").id == "qwen/qwen4-35b-a3b"
    assert get_model("lite35").id == "gemini-3.5-flash-lite"


def test_cost_estimate_matches_registry_prices():
    spec = get_model("gemini-2.5-flash")
    expected = spec.input_price_per_million + spec.output_price_per_million

    assert estimate_cost_usd(spec.id, 1_000_000, 1_000_000) == pytest.approx(expected)
    assert estimate_cost_usd(spec.id, 0, 0) == 0.0


def test_unregistered_model_cost_is_unknown():
    assert estimate_cost_usd("not-a-registered-model", 1_000_000, 1_000_000) is None


@pytest.mark.budget
def test_cost_cap_blocks_overspend(monkeypatch):
    reset_cost_tracker()
    monkeypatch.setenv("MAX_TOTAL_COST_USD", "0.000001")

    try:
        with pytest.raises(BudgetExceededError, match="Budget cap exceeded"):
            record_usage("gemini-2.5-flash", 1_000_000, 1_000_000)
        assert get_session_cost_usd() > 0.000001
    finally:
        reset_cost_tracker()


@pytest.mark.budget
def test_preflight_stops_before_a_capped_call(monkeypatch):
    reset_cost_tracker()
    monkeypatch.delenv("MAX_TOTAL_COST_USD", raising=False)
    monkeypatch.setenv("PROVIDER", "gemini")
    monkeypatch.setenv("GEMINI_MODEL", "gemini-2.5-flash")
    record_usage("gemini-2.5-flash", 1_000_000, 0)  # $0.30 estimated
    monkeypatch.setenv("MAX_TOTAL_COST_USD", "0.25")

    try:
        with pytest.raises(BudgetExceededError, match="Budget cap exceeded"):
            query_bot("AcmeCloud Pro is $79/month.", "How much is Pro?")
    finally:
        reset_cost_tracker()


@pytest.mark.live
@pytest.mark.budget
def test_live_query_respects_cost_cap(monkeypatch):
    provider = get_provider()
    model_id = resolve_model_id_from_env()
    spec = find_model(model_id)
    if spec is None or not spec.billable:
        pytest.skip(
            f"Live cost-cap test requires a priced model; '{model_id}' is unpriced"
        )
    if provider == "gemini":
        if not (os.getenv("GEMINI_API_KEY") or os.getenv("GOOGLE_API_KEY")):
            pytest.skip("GEMINI_API_KEY / GOOGLE_API_KEY is not configured")
    elif not get_env_value(provider, "BASE_URL"):
        pytest.skip(f"Base URL for provider '{provider}' is not configured")

    reset_cost_tracker()
    monkeypatch.setenv("MAX_TOTAL_COST_USD", "0.000001")

    try:
        with pytest.raises(BudgetExceededError, match="Budget cap exceeded"):
            query_bot("AcmeCloud Pro is $79/month.", "How much is Pro?")
    finally:
        reset_cost_tracker()
