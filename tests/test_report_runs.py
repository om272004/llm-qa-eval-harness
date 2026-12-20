import json

from src.client import LLMResponse
from src.report import main


def _case(case_id: str, question: str) -> dict:
    return {
        "id": case_id,
        "category": "groundedness",
        "context": f"context for {case_id}",
        "question": question,
        "expected_all": ["79"],
        "expected_any": [],
        "forbidden": [],
        "forbidden_regex": [],
        "max_latency_ms": 5000,
    }


def test_runs_report_flaky_cases_and_per_run_summary(monkeypatch, tmp_path):
    data_path = tmp_path / "cases.jsonl"
    cases = [
        _case("flaky_case", "Q-flaky"),
        _case("stable_case", "Q-stable"),
    ]
    data_path.write_text(
        "\n".join(json.dumps(case) for case in cases) + "\n", encoding="utf-8"
    )

    monkeypatch.setenv("PROVIDER", "gemini")
    monkeypatch.setenv("GEMINI_API_KEY", "test-key")
    monkeypatch.setenv("MAX_LATENCY_MS", "5000")

    responses = {
        "Q-flaky": ["Pro is $79/month.", "I do not know.", "Pro is $79/month."],
        "Q-stable": ["Pro is $79/month."] * 3,
    }
    calls = {"Q-flaky": 0, "Q-stable": 0}

    def fake_query_bot(context: str, question: str) -> LLMResponse:
        index = calls[question]
        calls[question] += 1
        return LLMResponse(
            text=responses[question][index],
            latency_ms=100.0,
            total_tokens=20,
            model="gemini-2.5-flash",
            cost_usd=0.00001,
        )

    monkeypatch.setattr("src.report.query_bot", fake_query_bot)
    report_path = tmp_path / "report.md"
    summary_dir = tmp_path / "summary"

    main(
        [
            "--model",
            "gemini-2.5-flash",
            "--runs",
            "3",
            "--data",
            str(data_path),
            "--report",
            str(report_path),
            "--summary-dir",
            str(summary_dir),
        ]
    )

    report = report_path.read_text(encoding="utf-8")
    assert "- **Pass^3 Stability" in report
    assert "## Flaky Cases (Inconsistent Across Runs)" in report
    assert (
        "`flaky_case` — accuracy 2/3, SLA 3/3: "
        "Run 1: PASS (100.0ms) | Run 2: FAIL (100.0ms) | "
        "Run 3: PASS (100.0ms)"
    ) in report
    flaky_section = report.split("## Flaky Cases")[1].split("## Failed Cases")[0]
    assert "`stable_case`" not in flaky_section
    assert "**Run 2** — latency 100.0 ms" in report
    assert "- **Failures:** Missing required phrase: '79'" in report

    summary = json.loads((summary_dir / "summary.json").read_text(encoding="utf-8"))
    entry = summary["models"]["gemini-2.5-flash"]
    assert entry["runs_requested"] == 3
    assert entry["stable_cases"] == 1
    flaky_runs = entry["cases"]["flaky_case"]["runs"]
    assert [run["run_index"] for run in flaky_runs] == [1, 2, 3]
    assert [run["accuracy_passed"] for run in flaky_runs] == [True, False, True]
    assert [run["sla_passed"] for run in flaky_runs] == [True, True, True]
    assert flaky_runs[1]["failures"] == ["Missing required phrase: '79'"]
    assert flaky_runs[0]["latency_ms"] == 100.0
    assert entry["cases"]["stable_case"]["runs"][0]["failures"] == []

    cross_model = (summary_dir / "cross_model_summary.md").read_text(encoding="utf-8")
    assert "Stable Cases (Pass^N)" in cross_model
    assert (
        "no non-latency failure (text checks, provider errors, or budget stops)"
        in cross_model
    )
