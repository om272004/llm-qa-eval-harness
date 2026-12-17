import json
from pathlib import Path

import pytest

import src.models as models
from src.client import (
    LLMResponse,
    UnknownCostError,
    get_session_cost_usd,
    query_bot,
    record_usage,
    reset_cost_tracker,
)
from src.models import (
    MODEL_REGISTRY,
    PRICING_AS_OF,
    clear_price_overrides,
    estimate_cost_usd,
    find_model,
    set_price_override,
)
from src.report import main


@pytest.fixture(autouse=True)
def isolate_pricing(monkeypatch, tmp_path):
    monkeypatch.setattr(models, "LOCAL_MODELS_PATH", tmp_path / "models.local.json")
    for name in (
        "PROVIDER",
        "MAX_TOTAL_COST_USD",
        "MAX_COST_USD",
        "OPENAI_BASE_URL",
        "OPENAI_API_KEY",
        "OPENAI_MODEL",
        "GEMINI_API_KEY",
        "GEMINI_MODEL",
    ):
        monkeypatch.delenv(name, raising=False)
    clear_price_overrides()
    reset_cost_tracker()
    yield
    clear_price_overrides()
    reset_cost_tracker()


def test_unknown_model_pricing_is_none():
    assert find_model("vendor/raw-model") is None
    assert estimate_cost_usd("vendor/raw-model", 1_000_000, 1_000_000) is None


def test_local_models_json_supplies_pricing(monkeypatch, tmp_path):
    local_path = tmp_path / "models.local.json"
    local_path.write_text(
        json.dumps(
            {
                "models": {
                    "vendor/raw-model": {
                        "input_price_per_million": 0.10,
                        "output_price_per_million": 0.40,
                        "display_name": "Raw Model",
                        "context_window": 128_000,
                    }
                }
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setattr(models, "LOCAL_MODELS_PATH", local_path)

    spec = find_model("vendor/raw-model")

    assert spec is not None
    assert spec.id == "vendor/raw-model"
    assert spec.input_price_per_million == 0.10
    assert spec.output_price_per_million == 0.40
    assert estimate_cost_usd("vendor/raw-model", 1_000_000, 1_000_000) == pytest.approx(
        0.50
    )


def test_local_models_json_rejects_missing_prices(monkeypatch, tmp_path):
    local_path = tmp_path / "models.local.json"
    local_path.write_text(
        json.dumps({"models": {"vendor/raw-model": {"input_price_per_million": 0.1}}}),
        encoding="utf-8",
    )
    monkeypatch.setattr(models, "LOCAL_MODELS_PATH", local_path)

    with pytest.raises(ValueError, match="output_price_per_million"):
        find_model("vendor/raw-model")


def test_price_override_prices_unknown_model():
    spec = set_price_override("vendor/raw-model", 0.20, 0.60)

    assert spec.id == "vendor/raw-model"
    assert find_model("vendor/raw-model") is not None
    assert estimate_cost_usd("vendor/raw-model", 1_000_000, 1_000_000) == pytest.approx(
        0.80
    )


def test_unknown_model_without_cap_returns_unknown_cost():
    assert record_usage("vendor/raw-model", 100, 100) is None
    assert get_session_cost_usd() == 0.0


def test_unknown_model_with_cap_errors_and_asks_for_pricing(monkeypatch):
    monkeypatch.setenv("MAX_TOTAL_COST_USD", "1.00")

    with pytest.raises(UnknownCostError) as exc_info:
        record_usage("vendor/raw-model", 100, 100)

    message = str(exc_info.value)
    assert "--input-price/--output-price" in message
    assert "models.local.json" in message


def test_query_preflight_rejects_capped_unknown_model(monkeypatch):
    monkeypatch.setenv("PROVIDER", "openai_compatible")
    monkeypatch.setenv("OPENAI_BASE_URL", "https://example.invalid/v1")
    monkeypatch.setenv("OPENAI_API_KEY", "test-key")
    monkeypatch.setenv("OPENAI_MODEL", "vendor/raw-model")
    monkeypatch.setenv("MAX_TOTAL_COST_USD", "1.00")

    with pytest.raises(UnknownCostError, match="models.local.json"):
        query_bot("AcmeCloud Pro is $79/month.", "How much is Pro?")


def test_report_list_models_prints_pinned_models_without_provider(
    monkeypatch, capsys
):
    def fail_query_bot(*args, **kwargs):
        raise AssertionError("--list-models must not call a provider")

    monkeypatch.setattr("src.report.query_bot", fail_query_bot)

    main(["--list-models"])

    lines = capsys.readouterr().out.splitlines()
    assert len(lines) == len(MODEL_REGISTRY)
    rows = {line.split(" | ")[1]: line for line in lines}
    for spec in MODEL_REGISTRY.values():
        assert spec.id in rows
        line = rows[spec.id]
        assert line.startswith(f"{spec.alias} | {spec.id} | {spec.provider} | ")
        assert f"${spec.input_price_per_million:.2f}/1M" in line
        assert f"${spec.output_price_per_million:.2f}/1M" in line
        assert f"PRICING_AS_OF={PRICING_AS_OF}" in line


def test_report_rejects_cost_cap_for_unpriced_model(monkeypatch, tmp_path):
    data_path = tmp_path / "cases.jsonl"
    data_path.write_text(
        json.dumps(
            {
                "id": "case_one",
                "category": "groundedness",
                "context": "AcmeCloud Pro is $79/month.",
                "question": "How much is Pro?",
                "expected_all": ["79"],
                "expected_any": [],
                "forbidden": [],
                "forbidden_regex": [],
                "max_latency_ms": 5000,
            }
        )
        + "\n",
        encoding="utf-8",
    )
    monkeypatch.setenv("PROVIDER", "openai_compatible")
    monkeypatch.setenv("OPENAI_BASE_URL", "https://example.invalid/v1")
    monkeypatch.setenv("OPENAI_API_KEY", "test-key")
    monkeypatch.setenv("OPENAI_MODEL", "vendor/raw-model")

    with pytest.raises(SystemExit) as exc_info:
        main(
            [
                "--model",
                "vendor/raw-model",
                "--data",
                str(data_path),
                "--budget-usd",
                "1.00",
                "--no-summary",
                "--report",
                str(tmp_path / "report.md"),
            ]
        )

    message = str(exc_info.value)
    assert "--input-price/--output-price" in message
    assert "models.local.json" in message


def test_report_records_raw_model_id_and_unknown_cost(monkeypatch, tmp_path):
    data_path = tmp_path / "cases.jsonl"
    data_path.write_text(
        json.dumps(
            {
                "id": "case_one",
                "category": "groundedness",
                "context": "AcmeCloud Pro is $79/month.",
                "question": "How much is Pro?",
                "expected_all": ["79"],
                "expected_any": [],
                "forbidden": [],
                "forbidden_regex": [],
                "max_latency_ms": 5000,
            }
        )
        + "\n",
        encoding="utf-8",
    )
    monkeypatch.setenv("PROVIDER", "openai_compatible")
    monkeypatch.setenv("OPENAI_BASE_URL", "https://example.invalid/v1")
    monkeypatch.setenv("OPENAI_API_KEY", "test-key")
    monkeypatch.setenv("OPENAI_MODEL", "vendor/raw-model")

    def fake_query_bot(context: str, question: str) -> LLMResponse:
        return LLMResponse(
            text="The Pro plan is $79/month.",
            latency_ms=50.0,
            total_tokens=20,
            model="vendor/raw-model",
            cost_usd=None,
        )

    monkeypatch.setattr("src.report.query_bot", fake_query_bot)
    report_path = tmp_path / "report.md"
    summary_dir = tmp_path / "summary"

    main(
        [
            "--model",
            "vendor/raw-model",
            "--data",
            str(data_path),
            "--report",
            str(report_path),
            "--summary-dir",
            str(summary_dir),
        ]
    )

    report_text = report_path.read_text(encoding="utf-8")
    assert "- **Model:** `vendor/raw-model`" in report_text
    assert "- **Estimated Cost:** unknown" in report_text
    assert "- **Pricing:** unknown" in report_text
    assert "| unknown |" in report_text
    summary = json.loads((summary_dir / "summary.json").read_text(encoding="utf-8"))
    assert summary["models"]["vendor/raw-model"]["cost_usd"] is None
    cross_model = (summary_dir / "cross_model_summary.md").read_text(encoding="utf-8")
    assert "unknown" in cross_model


def test_report_price_flags_require_both_values(monkeypatch, tmp_path):
    data_path = tmp_path / "cases.jsonl"
    data_path.write_text(
        json.dumps(
            {
                "id": "case_one",
                "category": "groundedness",
                "context": "ctx",
                "question": "q",
                "expected_all": [],
                "expected_any": [],
                "forbidden": [],
                "forbidden_regex": [],
                "max_latency_ms": 5000,
            }
        )
        + "\n",
        encoding="utf-8",
    )
    monkeypatch.setenv("PROVIDER", "openai_compatible")
    monkeypatch.setenv("OPENAI_BASE_URL", "https://example.invalid/v1")
    monkeypatch.setenv("OPENAI_API_KEY", "test-key")
    monkeypatch.setenv("OPENAI_MODEL", "vendor/raw-model")

    with pytest.raises(SystemExit, match="Provide both --input-price and --output-price"):
        main(
            [
                "--model",
                "vendor/raw-model",
                "--input-price",
                "0.10",
                "--data",
                str(data_path),
                "--no-summary",
                "--report",
                str(tmp_path / "report.md"),
            ]
        )
