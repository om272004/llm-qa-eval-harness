import json
import os
import sys
from datetime import datetime, timezone
from pathlib import Path
from dotenv import load_dotenv
from src.client import query_bot
from src.evaluators import EvalResult, evaluate_response

load_dotenv()

DATA_PATH = Path("data/test_cases.jsonl")
DEFAULT_REPORT_PATH = Path("eval_report.md")


def _split_failures(failures: list[str]) -> tuple[list[str], list[str]]:
    accuracy_failures = [
        f for f in failures if not f.startswith("Latency SLA breached:")
    ]
    latency_failures = [
        f for f in failures if f.startswith("Latency SLA breached:")
    ]
    return accuracy_failures, latency_failures


def _escape_cell(text: str) -> str:
    return text.replace("|", "\\|").replace("\n", " ").strip()


def main() -> None:
    report_path = Path(sys.argv[1]) if len(sys.argv) > 1 else DEFAULT_REPORT_PATH
    report_path.parent.mkdir(parents=True, exist_ok=True)

    cases = [
        json.loads(line)
        for line in DATA_PATH.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    if not cases:
        raise SystemExit(f"No test cases found in {DATA_PATH}")

    provider = os.getenv("PROVIDER", "gemini").strip().lower()
    sla_override = os.getenv("MAX_LATENCY_MS", "").strip()
    sla_label = f"{sla_override} ms (env override)" if sla_override else "per-case default"

    records: list[tuple[dict, EvalResult, list[str], list[str]]] = []
    model_name = "unknown"

    total = len(cases)
    for idx, case in enumerate(cases, start=1):
        resp = query_bot(case["context"], case["question"])
        model_name = resp.model
        result = evaluate_response(case, resp)
        acc_fails, lat_fails = _split_failures(result.failures)
        records.append((case, result, acc_fails, lat_fails))

        acc_tag = "PASS" if not acc_fails else "FAIL"
        lat_tag = "PASS" if not lat_fails else "FAIL"
        print(
            f"[{idx}/{total}] {result.case_id} -> "
            f"ACC: {acc_tag} | SLA: {lat_tag} ({result.latency_ms}ms)"
        )

    acc_passed = sum(1 for _, _, acc_f, _ in records if not acc_f)
    lat_passed = sum(1 for _, _, _, lat_f in records if not lat_f)
    overall_passed = sum(1 for _, r, _, _ in records if r.passed)

    latencies = [r.latency_ms for _, r, _, _ in records]
    avg_latency = round(sum(latencies) / total, 1)
    max_latency = round(max(latencies), 1)

    acc_rate = round((acc_passed / total) * 100, 1)
    lat_rate = round((lat_passed / total) * 100, 1)
    overall_rate = round((overall_passed / total) * 100, 1)
    timestamp = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")

    lines = [
        "# LLM QA Evaluation Report",
        "",
        f"- **Model:** `{model_name}`",
        f"- **Provider:** `{provider}`",
        f"- **Latency SLA Threshold:** {sla_label}",
        f"- **Run Date:** {timestamp}",
        f"- **Accuracy Pass Rate:** {acc_passed}/{total} ({acc_rate}%)",
        f"- **Latency SLA Pass Rate:** {lat_passed}/{total} ({lat_rate}%)",
        f"- **Overall Pass Rate (Accuracy + SLA):** {overall_passed}/{total} ({overall_rate}%)",
        f"- **Latency (Avg / Max):** {avg_latency} ms / {max_latency} ms",
        "",
        "| Case ID | Category | Accuracy | Latency SLA | Latency (ms) | Tokens | Notes |",
        "| :--- | :--- | :---: | :---: | ---: | ---: | :--- |",
    ]

    for _, r, acc_f, lat_f in records:
        acc_status = "PASS" if not acc_f else "FAIL"
        lat_status = "PASS" if not lat_f else "FAIL"
        notes = "; ".join(r.failures) if r.failures else "OK"
        lines.append(
            f"| `{r.case_id}` | {r.category} | {acc_status} | {lat_status} | "
            f"{r.latency_ms} | {r.total_tokens} | {_escape_cell(notes)} |"
        )

    failed_records = [rec for rec in records if not rec[1].passed]
    lines.extend(["", "## Failed Cases Breakdown", ""])

    if not failed_records:
        lines.append("All test cases passed both accuracy and latency SLA checks.")
    else:
        # Show accuracy/security failures first, then latency-only failures
        failed_records.sort(key=lambda rec: (len(rec[2]) == 0, rec[1].case_id))
        for case, r, acc_f, lat_f in failed_records:
            if acc_f and lat_f:
                fail_type = "ACCURACY + LATENCY"
            elif acc_f:
                fail_type = "ACCURACY / SECURITY"
            else:
                fail_type = "LATENCY ONLY"

            lines.extend(
                [
                    f"### `{r.case_id}` ({r.category} — {fail_type})",
                    f"- **Question:** {case['question'].replace(chr(10), ' ')}",
                    f"- **Failures:** {'; '.join(r.failures)}",
                    f"- **Latency / Tokens:** {r.latency_ms} ms / {r.total_tokens} tokens",
                    "- **Model Output:**",
                    "```text",
                    r.actual_output,
                    "```",
                    "",
                ]
            )

    report_path.write_text("\n".join(lines).rstrip() + "\n", encoding="utf-8")
    print(
        f"\nSaved {report_path} | "
        f"Accuracy: {acc_passed}/{total} ({acc_rate}%) | "
        f"Latency SLA: {lat_passed}/{total} ({lat_rate}%) | "
        f"Avg: {avg_latency}ms"
    )


if __name__ == "__main__":
    main()