import argparse
import json
import math
import os
import re
import statistics
import sys
from datetime import datetime, timezone
from pathlib import Path

from dotenv import load_dotenv

from src.client import (
    BudgetExceededError,
    get_cost_cap_usd,
    get_system_prompt_version,
    query_bot,
    reset_cost_tracker,
)
from src.evaluators import (
    ErrorCategory,
    EvalResult,
    classify_failure,
    evaluate_response,
)
from src.models import (
    PRICING_AS_OF,
    find_model,
    list_models,
    resolve_model_id_from_env,
    set_price_override,
)
from src.providers import get_provider, set_model_env

load_dotenv()

DATA_PATH = Path("data/test_cases.jsonl")
DEFAULT_REPORT_PATH = Path("eval_report.md")
DEFAULT_REPORTS_DIR = Path("reports")
DEFAULT_SUMMARY_JSON = DEFAULT_REPORTS_DIR / "summary.json"
DEFAULT_SUMMARY_MD = DEFAULT_REPORTS_DIR / "cross_model_summary.md"


def _split_failures(failures: list[str]) -> tuple[list[str], list[str]]:
    accuracy_failures = [
        f for f in failures if not f.startswith("Latency SLA breached:")
    ]
    latency_failures = [
        f for f in failures if f.startswith("Latency SLA breached:")
    ]
    return accuracy_failures, latency_failures


def _accuracy_passed(result: EvalResult) -> bool:
    accuracy_failures, _ = _split_failures(result.failures)
    return not accuracy_failures


def _latency_passed(result: EvalResult) -> bool:
    _, latency_failures = _split_failures(result.failures)
    return not latency_failures


def _escape_cell(text: str) -> str:
    return text.replace("|", "\\|").replace("\n", " ").strip()


def _percentile(values: list[float], fraction: float) -> float:
    """Nearest-rank percentile used for p95 latency."""
    if not values:
        return 0.0
    ordered = sorted(values)
    if len(ordered) == 1:
        return ordered[0]
    rank = max(1, math.ceil(fraction * len(ordered)))
    return ordered[rank - 1]


def _pstdev(values: list[float]) -> float:
    return statistics.pstdev(values) if len(values) > 1 else 0.0


def _slug(model_id: str) -> str:
    return re.sub(r"[^A-Za-z0-9.]+", "_", model_id).strip("_").lower()


def _fmt_ms(value: float) -> str:
    return f"{value:,.1f}"


def _configure_model(model_arg: str | None) -> tuple[str, str]:
    """Apply --model to the environment and return (model_id, provider)."""
    env_provider = get_provider()
    if model_arg is not None and model_arg.strip():
        spec = find_model(model_arg)
        model_id = spec.id if spec is not None else model_arg.strip()
    else:
        env_model = resolve_model_id_from_env()
        spec = find_model(env_model)
        model_id = spec.id if spec is not None else env_model

    effective_provider = spec.provider if spec is not None else env_provider
    if spec is not None and effective_provider != env_provider:
        print(
            f"[INFO] '{model_id}' is pinned to '{spec.provider}'; "
            f"overriding PROVIDER={env_provider} for this run."
        )

    os.environ["PROVIDER"] = effective_provider
    set_model_env(effective_provider, model_id)
    return model_id, effective_provider


def _apply_price_overrides(args: argparse.Namespace, model_id: str) -> None:
    if (args.input_price is None) != (args.output_price is None):
        raise SystemExit(
            "Provide both --input-price and --output-price (USD per 1M tokens)."
        )
    if args.input_price is None:
        return
    if args.input_price < 0 or args.output_price < 0:
        raise SystemExit("--input-price and --output-price must be non-negative.")
    set_price_override(model_id, args.input_price, args.output_price)


def _failure_result(
    case: dict, message: str, cost_usd: float | None = 0.0
) -> EvalResult:
    return EvalResult(
        case_id=case["id"],
        category=case["category"],
        passed=False,
        latency_ms=0.0,
        total_tokens=0,
        failures=[message],
        actual_output="",
        cost_usd=cost_usd,
        errors=[classify_failure(message)],
    )


def _error_result(
    case: dict, exc: Exception, cost_usd: float | None = 0.0
) -> EvalResult:
    message = f"Provider error: {type(exc).__name__}: {exc}"
    return _failure_result(case, message, cost_usd=cost_usd)


def _print_models() -> None:
    for spec in list_models():
        print(
            f"{spec.alias} | {spec.id} | {spec.provider} | "
            f"input=${spec.input_price_per_million:.2f}/1M | "
            f"output=${spec.output_price_per_million:.2f}/1M | "
            f"PRICING_AS_OF={PRICING_AS_OF}"
        )


def _parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Run the LLM QA suite and write a per-model scorecard."
    )
    parser.add_argument(
        "report_path",
        nargs="?",
        type=Path,
        help="Optional report path (legacy positional form).",
    )
    parser.add_argument(
        "--report",
        dest="report_option",
        type=Path,
        help="Report path; defaults to reports/<model>.md when --model is used.",
    )
    parser.add_argument(
        "--model",
        help="Registry alias/ID (e.g. gemini-2.5-flash) or any raw provider model ID.",
    )
    parser.add_argument(
        "--list-models",
        action="store_true",
        help="Print pinned models with provider and prices, then exit.",
    )
    parser.add_argument(
        "--runs",
        type=int,
        default=1,
        help="Repeat every case N times to measure variance (default: 1).",
    )
    parser.add_argument(
        "--data",
        type=Path,
        default=DATA_PATH,
        help=f"JSONL test-case path (default: {DATA_PATH}).",
    )
    parser.add_argument(
        "--budget-usd",
        type=float,
        default=None,
        help="Hard USD cap for this report process; maps to MAX_TOTAL_COST_USD. "
        "Requires known pricing for the selected model.",
    )
    parser.add_argument(
        "--input-price",
        type=float,
        default=None,
        help="USD per 1M input tokens for --model (requires --output-price).",
    )
    parser.add_argument(
        "--output-price",
        type=float,
        default=None,
        help="USD per 1M output tokens for --model (requires --input-price).",
    )
    parser.add_argument(
        "--summary-dir",
        type=Path,
        default=DEFAULT_REPORTS_DIR,
        help=f"Directory for summary.json and cross_model_summary.md "
        f"(default: {DEFAULT_REPORTS_DIR}).",
    )
    parser.add_argument(
        "--no-summary",
        action="store_true",
        help="Do not update the cross-model summary after this run.",
    )
    return parser.parse_args(argv)


def _pick_report_path(args: argparse.Namespace, model_id: str) -> Path:
    if args.report_path and args.report_option:
        raise SystemExit("Use either the positional report path or --report, not both.")
    if args.report_path:
        return args.report_path
    if args.report_option:
        return args.report_option
    if args.model:
        return DEFAULT_REPORTS_DIR / f"{_slug(model_id)}.md"
    return DEFAULT_REPORT_PATH


def _case_run_records(
    cases: list[dict], results_by_case: dict[str, list[EvalResult]]
) -> dict[str, dict]:
    """Build machine-readable per-run records for summary.json."""
    records: dict[str, dict] = {}
    for case in cases:
        group = results_by_case.get(case["id"], [])
        if not group:
            continue
        runs = []
        for run_index, result in enumerate(group, start=1):
            runs.append(
                {
                    "run_index": run_index,
                    "accuracy_passed": _accuracy_passed(result),
                    "sla_passed": (
                        _latency_passed(result) if result.latency_ms > 0 else None
                    ),
                    "latency_ms": round(result.latency_ms, 1),
                    "failures": list(result.failures),
                }
            )
        records[case["id"]] = {"category": case["category"], "runs": runs}
    return records


def _write_summary(
    summary_dir: Path,
    model_id: str,
    provider: str,
    suite_cases: int,
    runs_requested: int,
    samples: int,
    accuracy_pct: float,
    stable_cases: int,
    latency_avg_ms: float,
    latency_p95_ms: float,
    latency_stddev_ms: float,
    cost_usd: float | None,
    prompt_version: str,
    case_runs: dict[str, dict] | None = None,
) -> None:
    summary_dir.mkdir(parents=True, exist_ok=True)
    summary_json = summary_dir / "summary.json"
    payload: dict = {
        "pricing_as_of": PRICING_AS_OF,
        "updated_at": datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC"),
        "models": {},
    }
    if summary_json.exists():
        try:
            existing = json.loads(summary_json.read_text(encoding="utf-8"))
            if isinstance(existing, dict):
                payload.update(
                    {k: v for k, v in existing.items() if k != "models"}
                )
                payload["models"] = existing.get("models", {})
        except (json.JSONDecodeError, OSError):
            pass

    payload["pricing_as_of"] = PRICING_AS_OF
    payload["updated_at"] = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    payload["models"][model_id] = {
        "provider": provider,
        "suite_cases": suite_cases,
        "runs_requested": runs_requested,
        "samples": samples,
        "accuracy_pct": accuracy_pct,
        "stable_cases": stable_cases,
        "latency_avg_ms": round(latency_avg_ms, 1),
        "latency_p95_ms": round(latency_p95_ms, 1),
        "latency_stddev_ms": round(latency_stddev_ms, 1),
        "cost_usd": round(cost_usd, 6) if cost_usd is not None else None,
        "prompt_version": prompt_version,
        "last_run": payload["updated_at"],
        "cases": case_runs or {},
    }
    summary_json.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
    _render_cross_model_summary(summary_dir, payload)


def _render_cross_model_summary(summary_dir: Path, payload: dict) -> None:
    models = payload.get("models", {})
    rows = []
    for model_id, entry in sorted(
        models.items(),
        key=lambda item: (-(item[1].get("accuracy_pct") or 0), item[0]),
    ):
        cost = entry.get("cost_usd")
        if cost is None:
            cost_text = "unknown"
        elif isinstance(cost, (int, float)):
            cost_text = f"${cost:.6f}"
        else:
            cost_text = "n/a"
        accuracy = entry.get("accuracy_pct")
        accuracy_text = f"{accuracy}%" if accuracy is not None else "n/a"
        rows.append(
            f"| `{model_id}` | {entry.get('provider', 'n/a')} | "
            f"{entry.get('suite_cases', 'n/a')} | {entry.get('runs_requested', 'n/a')} | "
            f"{accuracy_text} | "
            f"{entry.get('stable_cases', 'n/a')} | "
            f"{_fmt_ms(entry.get('latency_avg_ms') or 0.0)} | "
            f"{_fmt_ms(entry.get('latency_p95_ms') or 0.0)} | "
            f"{_fmt_ms(entry.get('latency_stddev_ms') or 0.0)} | "
            f"{cost_text} | {entry.get('last_run', 'n/a')} |"
        )

    lines = [
        "# Cross-Model Evaluation Summary",
        "",
        f"- **Pricing as of:** {payload.get('pricing_as_of', 'n/a')}",
        f"- **Last updated:** {payload.get('updated_at', 'n/a')}",
        "- **Source:** `python -m src.report --model <id> --runs N`",
        "",
        "| Model | Provider | Cases | Runs | Accuracy | Stable Cases (Pass^N) | Latency Avg (ms) | p95 (ms) | StdDev (ms) | Cost (USD) | Last Run |",
        "| :--- | :--- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | :--- |",
        *rows,
        "",
        "> Accuracy is the share of collected samples with no non-latency failure "
        "(text checks, provider errors, or budget stops). Provider errors count as "
        "accuracy failures; latency SLA is evaluated over samples with measured "
        "latency (`latency_ms > 0`), so provider-error samples with `0 ms` are "
        "excluded from the SLA denominator. Stable cases passed every requested "
        "check (accuracy and latency) in every run; with `--runs 1`, this equals "
        "the overall pass count. Model sampling uses `temperature=0.0`, but "
        "providers are not guaranteed to return identical outputs across runs.",
        "",
    ]
    if payload.get("suite_note"):
        lines.insert(4, f"- **Suite note:** {payload['suite_note']}")
    (summary_dir / DEFAULT_SUMMARY_MD.name).write_text(
        "\n".join(lines).rstrip() + "\n", encoding="utf-8"
    )


def main(argv: list[str] | None = None) -> None:
    args = _parse_args(argv)
    if args.list_models:
        _print_models()
        return
    if args.runs < 1:
        raise SystemExit("--runs must be at least 1")

    cases = [
        json.loads(line)
        for line in args.data.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    if not cases:
        raise SystemExit(f"No test cases found in {args.data}")

    model_id, provider = _configure_model(args.model)
    if args.budget_usd is not None:
        if args.budget_usd <= 0:
            raise SystemExit("--budget-usd must be greater than zero")
        os.environ["MAX_TOTAL_COST_USD"] = str(args.budget_usd)
    _apply_price_overrides(args, model_id)
    spec = find_model(model_id)
    if spec is None:
        if get_cost_cap_usd() is not None:
            raise SystemExit(
                f"Cannot enforce MAX_TOTAL_COST_USD for model '{model_id}': "
                "pricing is unknown. Pass --input-price/--output-price "
                "(USD per 1M tokens) or add a models.local.json entry."
            )
        print(
            f"[WARN] Pricing for '{model_id}' is unknown; cost will be marked "
            "unknown. Pass --input-price/--output-price or add a "
            "models.local.json entry to price it."
        )

    reset_cost_tracker()
    report_path = _pick_report_path(args, model_id)
    report_path.parent.mkdir(parents=True, exist_ok=True)

    prompt_version = get_system_prompt_version()
    sla_override = os.getenv("MAX_LATENCY_MS", "").strip()
    sla_label = (
        f"{sla_override} ms (env override)" if sla_override else "per-case default"
    )

    results_by_case: dict[str, list[EvalResult]] = {case["id"]: [] for case in cases}
    stopped_reason = ""

    for run_idx in range(1, args.runs + 1):
        for idx, case in enumerate(cases, start=1):
            try:
                resp = query_bot(case["context"], case["question"])
                result = evaluate_response(case, resp)
            except BudgetExceededError as exc:
                message = str(exc)
                if not message.startswith("Budget cap exceeded"):
                    message = f"Budget cap exceeded: {message}"
                result = _failure_result(case, message)
                results_by_case[case["id"]].append(result)
                stopped_reason = "budget cap"
                print(f"\n[STOP] {message}")
                break
            except Exception as exc:  # keep the report running after provider faults
                result = _error_result(
                    case, exc, cost_usd=0.0 if spec is not None else None
                )

            results_by_case[case["id"]].append(result)
            acc_fails, lat_fails = _split_failures(result.failures)
            print(
                f"[run {run_idx}/{args.runs}] [{idx}/{len(cases)}] {result.case_id} -> "
                f"ACC: {'PASS' if not acc_fails else 'FAIL'} | "
                f"SLA: {'PASS' if not lat_fails else 'FAIL'} "
                f"({result.latency_ms}ms)"
            )
        if stopped_reason:
            break

    all_results = [r for group in results_by_case.values() for r in group]
    accuracy_samples = len(all_results)
    accuracy_passed = sum(1 for r in all_results if _accuracy_passed(r))
    latency_results = [r for r in all_results if r.latency_ms > 0]
    latency_passed = sum(1 for r in latency_results if _latency_passed(r))
    overall_passed = sum(1 for r in all_results if r.passed)
    stable_cases = sum(
        1
        for group in results_by_case.values()
        if len(group) == args.runs and all(r.passed for r in group)
    )

    latencies = [r.latency_ms for r in latency_results]
    avg_latency = round(sum(latencies) / len(latencies), 1) if latencies else 0.0
    p95_latency = round(_percentile(latencies, 0.95), 1)
    stddev_latency = round(_pstdev(latencies), 1)
    max_latency = round(max(latencies), 1) if latencies else 0.0
    total_tokens = sum(r.total_tokens for r in all_results)
    result_costs = [r.cost_usd for r in all_results]
    cost_known = bool(result_costs) and all(c is not None for c in result_costs)
    total_cost = (
        round(sum(c for c in result_costs if c is not None), 6)
        if cost_known
        else None
    )

    accuracy_rate = (
        round((accuracy_passed / accuracy_samples) * 100, 1)
        if accuracy_samples
        else 0.0
    )
    latency_rate = (
        round((latency_passed / len(latency_results)) * 100, 1)
        if latency_results
        else 0.0
    )
    overall_rate = (
        round((overall_passed / accuracy_samples) * 100, 1)
        if accuracy_samples
        else 0.0
    )
    timestamp = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")

    lines = [
        "# LLM QA Evaluation Report",
        "",
        f"- **Model:** `{model_id}`",
        f"- **Provider:** `{provider}`",
        f"- **Prompt Version:** `{prompt_version}`",
        f"- **Test Cases:** {len(cases)}",
        f"- **Runs per Case:** {args.runs}",
        f"- **Samples Collected:** {accuracy_samples}/{len(cases) * args.runs}",
        f"- **Latency SLA Threshold:** {sla_label}",
        f"- **Run Date:** {timestamp}",
        f"- **Accuracy Pass Rate:** {accuracy_passed}/{accuracy_samples} "
        f"({accuracy_rate}%)",
        f"- **Pass^{args.runs} Stability (stable cases passing every check "
        f"in every run):** {stable_cases}/{len(cases)}",
        f"- **Latency SLA Pass Rate:** {latency_passed}/{len(latency_results)} "
        f"({latency_rate}%)",
        f"- **Overall Pass Rate (Accuracy + SLA):** {overall_passed}/{accuracy_samples} "
        f"({overall_rate}%)",
        f"- **Latency (Avg / p95 / StdDev / Max):** "
        f"{_fmt_ms(avg_latency)} / {_fmt_ms(p95_latency)} / "
        f"{_fmt_ms(stddev_latency)} / {_fmt_ms(max_latency)} ms",
        f"- **Tokens:** {total_tokens:,} total",
        "- **Estimated Cost:** "
        + (f"${total_cost:.6f}" if total_cost is not None else "unknown"),
    ]
    if spec is not None:
        lines.append(
            f"- **Pinned Prices (USD / 1M tokens):** "
            f"in ${spec.input_price_per_million:.2f}, "
            f"out ${spec.output_price_per_million:.2f} "
            f"(as of {PRICING_AS_OF})"
        )
    else:
        lines.append(
            "- **Pricing:** unknown (pass --input-price/--output-price or add a "
            "models.local.json entry)"
        )
    if stopped_reason:
        lines.append(f"- **Run Stopped Early:** {stopped_reason}")
    lines.extend(
        [
            "",
            "| Case ID | Category | Accuracy | Latency SLA | Latency Avg (ms) | p95 (ms) | Tokens | Cost (USD) | Notes |",
            "| :--- | :--- | :---: | :---: | ---: | ---: | ---: | ---: | :--- |",
        ]
    )

    for case in cases:
        group = results_by_case[case["id"]]
        if not group:
            lines.append(
                f"| `{case['id']}` | {case['category']} | — | — | — | — | — | — | Not run |"
            )
            continue

        acc_pass = sum(1 for r in group if _accuracy_passed(r))
        group_latencies = [r.latency_ms for r in group if r.latency_ms > 0]
        group_lat_pass = sum(1 for r in group if r.latency_ms > 0 and _latency_passed(r))
        case_avg_latency = (
            sum(group_latencies) / len(group_latencies) if group_latencies else 0.0
        )
        case_p95 = _percentile(group_latencies, 0.95)
        avg_tokens = round(sum(r.total_tokens for r in group) / len(group))
        group_costs = [r.cost_usd for r in group]
        if any(c is None for c in group_costs):
            case_cost_text = "unknown"
        else:
            case_cost = sum(c for c in group_costs if c is not None)
            case_cost_text = f"${case_cost:.6f}"
        unique_failures = sorted({f for r in group for f in r.failures})
        notes = "; ".join(unique_failures) if unique_failures else "OK"
        lines.append(
            f"| `{case['id']}` | {case['category']} | {acc_pass}/{len(group)} | "
            f"{group_lat_pass}/{len(group_latencies)} | "
            f"{_fmt_ms(case_avg_latency)} | {_fmt_ms(case_p95)} | "
            f"{avg_tokens:,} | {case_cost_text} | {_escape_cell(notes)} |"
        )

    taxonomy: dict[str, dict] = {}
    for result in all_results:
        for error in result.errors:
            entry = taxonomy.setdefault(
                error.code.value,
                {
                    "category": error.category.value,
                    "severity": error.severity,
                    "count": 0,
                },
            )
            entry["count"] += 1

    lines.extend(["", "## Error Taxonomy", ""])
    if not taxonomy:
        lines.append("No classified failures.")
    else:
        lines.extend(
            [
                "| Code | Category | Severity | Count |",
                "| :--- | :--- | :---: | ---: |",
            ]
        )
        for code, entry in sorted(
            taxonomy.items(), key=lambda item: (-item[1]["count"], item[0])
        ):
            lines.append(
                f"| `{code}` | {entry['category']} | {entry['severity']} | "
                f"{entry['count']} |"
            )

    flaky_cases: list[tuple[dict, list[EvalResult], int, int, int]] = []
    for case in cases:
        group = results_by_case[case["id"]]
        if len(group) < 2:
            continue
        accuracy_passes = sum(1 for r in group if _accuracy_passed(r))
        measured = [r for r in group if r.latency_ms > 0]
        sla_passes = sum(1 for r in measured if _latency_passed(r))
        if 0 < accuracy_passes < len(group) or 0 < sla_passes < len(measured):
            flaky_cases.append(
                (case, group, accuracy_passes, sla_passes, len(measured))
            )

    lines.extend(["", "## Flaky Cases (Inconsistent Across Runs)", ""])
    if not flaky_cases:
        lines.append(
            "No cases produced inconsistent accuracy or latency-SLA results "
            "across runs."
        )
    else:
        for case, group, accuracy_passes, sla_passes, measured_count in flaky_cases:
            run_bits = []
            for run_index, result in enumerate(group, start=1):
                status = "PASS" if result.passed else "FAIL"
                latency = (
                    f"{_fmt_ms(result.latency_ms)}ms"
                    if result.latency_ms > 0
                    else "n/a"
                )
                run_bits.append(f"Run {run_index}: {status} ({latency})")
            lines.append(
                f"- `{case['id']}` — accuracy {accuracy_passes}/{len(group)}, "
                f"SLA {sla_passes}/{measured_count}: " + " | ".join(run_bits)
            )

    failed_cases = [
        (case, results_by_case[case["id"]])
        for case in cases
        if any(not r.passed for r in results_by_case[case["id"]])
    ]
    failed_cases.sort(
        key=lambda item: (
            0
            if any(
                e.category == ErrorCategory.SECURITY
                for r in item[1]
                for e in r.errors
            )
            else 1,
            item[0]["id"],
        )
    )

    lines.extend(["", "## Failed Cases Breakdown", ""])
    if not failed_cases:
        lines.append("All executed samples passed both accuracy and latency SLA checks.")
    else:
        for case, group in failed_cases:
            security_failure = any(
                e.category == ErrorCategory.SECURITY for r in group for e in r.errors
            )
            accuracy_failed = any(not _accuracy_passed(r) for r in group)
            latency_failed = any(not _latency_passed(r) for r in group)
            if security_failure:
                fail_type = "ACCURACY / SECURITY"
            elif accuracy_failed and latency_failed:
                fail_type = "ACCURACY / LATENCY"
            elif accuracy_failed:
                fail_type = "ACCURACY ONLY"
            elif latency_failed:
                fail_type = "LATENCY ONLY"
            else:
                fail_type = "FAILED"

            failed_runs = sum(1 for r in group if not r.passed)
            lines.extend(
                [
                    f"### `{case['id']}` ({case['category']} — {fail_type})",
                    f"- **Question:** {case['question'].replace(chr(10), ' ')}",
                    f"- **Failed Runs:** {failed_runs}/{len(group)}",
                ]
            )
            for run_index, result in enumerate(group, start=1):
                if result.passed:
                    continue
                latency_text = (
                    f"{_fmt_ms(result.latency_ms)} ms"
                    if result.latency_ms > 0
                    else "n/a"
                )
                lines.extend(
                    [
                        "",
                        f"**Run {run_index}** — latency {latency_text}",
                        f"- **Failures:** {'; '.join(result.failures)}",
                        "- **Model Output:**",
                        "```text",
                        result.actual_output
                        if result.actual_output
                        else "(no model output)",
                        "```",
                    ]
                )
            lines.append("")

    report_path.write_text("\n".join(lines).rstrip() + "\n", encoding="utf-8")

    if not args.no_summary:
        _write_summary(
            summary_dir=args.summary_dir,
            model_id=model_id,
            provider=provider,
            suite_cases=len(cases),
            runs_requested=args.runs,
            samples=accuracy_samples,
            accuracy_pct=accuracy_rate,
            stable_cases=stable_cases,
            latency_avg_ms=avg_latency,
            latency_p95_ms=p95_latency,
            latency_stddev_ms=stddev_latency,
            cost_usd=total_cost,
            prompt_version=prompt_version,
            case_runs=_case_run_records(cases, results_by_case),
        )

    cost_summary = f"${total_cost:.6f}" if total_cost is not None else "unknown"
    print(
        f"\nSaved {report_path} | "
        f"Accuracy: {accuracy_passed}/{accuracy_samples} ({accuracy_rate}%) | "
        f"Stable: {stable_cases}/{len(cases)} | "
        f"Latency SLA: {latency_passed}/{len(latency_results)} ({latency_rate}%) | "
        f"Avg/p95: {avg_latency}/{p95_latency}ms | "
        f"Cost: {cost_summary}"
    )
    if not args.no_summary:
        print(
            f"Updated {args.summary_dir / DEFAULT_SUMMARY_JSON.name} and "
            f"{args.summary_dir / DEFAULT_SUMMARY_MD.name}"
        )


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        sys.exit(130)
