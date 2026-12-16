"""Token and cost sanity check for the active provider route.

The script deliberately goes through :func:`src.client.query_bot` so it
exercises the same provider selection, model env resolution, prompt loading,
usage parsing, and cost tracking as the real evaluation path. It does not make
its own HTTP requests.

Usage:
    python scripts/token_sanity.py
    python scripts/token_sanity.py --models flash,lite
    python scripts/token_sanity.py --fallback-case pricing_basic
    python scripts/token_sanity.py --fallback-case path/to/case.jsonl

For every selected alias it makes exactly five calls with one representative
case (the first case in ``data/test_cases.jsonl`` by default) and prints one
row with provider-reported token averages and registry-priced cost per call.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from dataclasses import dataclass
from pathlib import Path

from dotenv import load_dotenv

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

# Load the repository .env before importing the client, which also reads it.
load_dotenv(PROJECT_ROOT / ".env")

from src.client import LLMResponse, query_bot, reset_cost_tracker  # noqa: E402
from src.models import MODEL_REGISTRY, ModelSpec, find_model  # noqa: E402
from src.providers import get_provider, set_model_env  # noqa: E402

DATA_PATH = PROJECT_ROOT / "data" / "test_cases.jsonl"
CALLS_PER_MODEL = 5
CAP_ENV_VARS = ("MAX_TOTAL_COST_USD", "MAX_COST_USD")
MODEL_ENV_VARS = ("GEMINI_MODEL", "OPENAI_MODEL")


@dataclass(frozen=True)
class Target:
    """One alias to exercise, with its resolved registry entry if any."""

    alias: str
    model_id: str
    spec: ModelSpec | None
    route: str


def _validate_case(raw: object, source: str) -> dict:
    if not isinstance(raw, dict):
        raise SystemExit(f"{source}: expected a JSON object for the case.")
    context = raw.get("context")
    question = raw.get("question")
    if not isinstance(context, str) or not context.strip():
        raise SystemExit(f"{source}: case is missing a non-empty 'context'.")
    if not isinstance(question, str) or not question.strip():
        raise SystemExit(f"{source}: case is missing a non-empty 'question'.")
    return raw


def _first_case_from_file(path: Path) -> dict | None:
    """Read the first case from a JSONL file or a JSON object/list file."""
    if not path.exists():
        return None
    try:
        text = path.read_text(encoding="utf-8-sig")
    except OSError as err:
        raise SystemExit(f"Could not read {path}: {err}") from err

    first_line = next((line.strip() for line in text.splitlines() if line.strip()), "")
    if first_line:
        try:
            parsed_line = json.loads(first_line)
        except json.JSONDecodeError:
            parsed_line = None
        if isinstance(parsed_line, list):
            if parsed_line:
                return _validate_case(parsed_line[0], str(path))
        elif parsed_line is not None:
            return _validate_case(parsed_line, str(path))

    try:
        parsed = json.loads(text)
    except json.JSONDecodeError as err:
        raise SystemExit(f"{path} is not valid JSON or JSONL: {err}") from err
    if isinstance(parsed, list):
        if not parsed:
            return None
        return _validate_case(parsed[0], str(path))
    return _validate_case(parsed, str(path))


def _case_by_id(path: Path, case_id: str) -> dict | None:
    if not path.exists():
        return None
    try:
        lines = path.read_text(encoding="utf-8-sig").splitlines()
    except OSError as err:
        raise SystemExit(f"Could not read {path}: {err}") from err
    for line in lines:
        if not line.strip():
            continue
        try:
            raw = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(raw, dict) and raw.get("id") == case_id:
            return _validate_case(raw, str(path))
    return None


def _resolve_fallback_case(value: str) -> dict:
    """Accept an inline JSON object, a case ID, or a JSON/JSONL path."""
    raw = value.strip()
    if not raw:
        raise SystemExit("--fallback-case must not be empty.")

    if raw.startswith("{"):
        try:
            parsed = json.loads(raw)
        except json.JSONDecodeError as err:
            raise SystemExit(f"--fallback-case is not valid JSON: {err}") from err
        return _validate_case(parsed, "--fallback-case")

    candidate = Path(raw)
    if candidate.exists():
        case = _first_case_from_file(candidate)
        if case is None:
            raise SystemExit(f"--fallback-case file is empty: {candidate}")
        return case

    case = _case_by_id(DATA_PATH, raw)
    if case is not None:
        return case

    raise SystemExit(
        f"Could not resolve --fallback-case '{value}'. Pass a case ID from "
        f"{DATA_PATH}, an inline JSON object, or a JSON/JSONL file."
    )


def _load_case(fallback_case: str | None) -> tuple[dict, str]:
    if fallback_case:
        return _resolve_fallback_case(fallback_case), "--fallback-case"

    case = _first_case_from_file(DATA_PATH)
    if case is None:
        raise SystemExit(
            f"No cases found in {DATA_PATH}. Pass --fallback-case with a case "
            "ID, inline JSON, or JSON/JSONL path."
        )
    return case, str(DATA_PATH)


def _default_aliases(provider: str) -> list[str]:
    """Return each registry model's primary alias for the active route."""
    return [
        spec.alias
        for spec in MODEL_REGISTRY.values()
        if spec.provider == provider
    ]


def _parse_models(value: str | None, provider: str) -> list[str]:
    if value is None:
        aliases = _default_aliases(provider)
        if not aliases:
            raise SystemExit(
                f"No aliases in src/models.py use route '{provider}'. "
                "Pass --models with an explicit alias."
            )
        return aliases

    aliases = [part.strip() for part in value.split(",") if part.strip()]
    if not aliases:
        raise SystemExit("--models must contain at least one comma-separated alias.")
    return aliases


def _resolve_targets(aliases: list[str], provider: str) -> list[Target]:
    targets: list[Target] = []
    seen_ids: dict[str, str] = {}
    for alias in aliases:
        spec = find_model(alias)
        model_id = spec.id if spec is not None else alias
        if model_id in seen_ids:
            raise SystemExit(
                f"Aliases '{seen_ids[model_id]}' and '{alias}' both resolve to "
                f"'{model_id}'. Use one alias per model to keep the "
                f"{CALLS_PER_MODEL}-call cap."
            )
        seen_ids[model_id] = alias
        if spec is not None and spec.provider != provider:
            print(
                f"[WARN] Alias '{alias}' is pinned to route '{spec.provider}' "
                f"but active PROVIDER is '{provider}'; calls will use "
                f"'{provider}'.",
                file=sys.stderr,
            )
        targets.append(
            Target(alias=alias, model_id=model_id, spec=spec, route=provider)
        )
    return targets


def _run_calls(target: Target, case: dict) -> list[LLMResponse]:
    set_model_env(target.route, target.model_id)
    responses: list[LLMResponse] = []
    for _ in range(CALLS_PER_MODEL):
        responses.append(query_bot(case["context"], case["question"]))
    return responses


def _average(values: list[float]) -> float:
    return sum(values) / len(values) if values else 0.0


def _print_table(
    rows: list[tuple[Target, list[LLMResponse], float | None]],
) -> None:
    print(
        "alias | real id | avg prompt_tokens | avg completion_tokens | "
        "avg total_tokens | avg cost/call USD | route"
    )
    print("-" * 118)
    for target, responses, avg_cost in rows:
        avg_prompt = _average([r.prompt_tokens for r in responses])
        avg_completion = _average([r.completion_tokens for r in responses])
        avg_total = _average([r.total_tokens for r in responses])
        cost_text = "unknown" if avg_cost is None else f"${avg_cost:.8f}"
        print(
            f"{target.alias} | {target.model_id} | {avg_prompt:,.1f} | "
            f"{avg_completion:,.1f} | {avg_total:,.1f} | {cost_text} | "
            f"{target.route}"
        )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Validate provider-reported token usage and registry pricing "
        "through the real client path."
    )
    parser.add_argument(
        "--models",
        help="Comma-separated aliases to test. Default: every primary alias "
        "whose route matches the active PROVIDER.",
    )
    parser.add_argument(
        "--fallback-case",
        help="Case ID, inline JSON object, or JSON/JSONL path to use instead "
        "of the first case in data/test_cases.jsonl.",
    )
    args = parser.parse_args(argv)

    provider = get_provider()
    aliases = _parse_models(args.models, provider)
    targets = _resolve_targets(aliases, provider)
    case, case_source = _load_case(args.fallback_case)

    print(
        f"Provider route: {provider} | Case: {case.get('id', 'unknown')} "
        f"({case_source}) | Calls per model: {CALLS_PER_MODEL}"
    )

    saved_env = {
        name: os.environ.get(name)
        for name in ("PROVIDER", *MODEL_ENV_VARS, *CAP_ENV_VARS)
    }
    # A sanity check must still report unknown prices. Temporarily remove any
    # cap so query_bot's preflight does not reject an unpriced model.
    for name in CAP_ENV_VARS:
        os.environ.pop(name, None)
    os.environ["PROVIDER"] = provider
    reset_cost_tracker()

    rows: list[tuple[Target, list[LLMResponse], float | None]] = []
    total_calls = 0
    total_spend = 0.0
    unknown_calls = 0
    try:
        for target in targets:
            responses = _run_calls(target, case)
            total_calls += len(responses)
            if target.spec is None:
                avg_cost = None
                unknown_calls += len(responses)
            else:
                costs = [
                    target.spec.estimate_cost(r.prompt_tokens, r.completion_tokens)
                    for r in responses
                ]
                avg_cost = _average(costs)
                total_spend += sum(costs)
            rows.append((target, responses, avg_cost))
    finally:
        for name, value in saved_env.items():
            if value is None:
                os.environ.pop(name, None)
            else:
                os.environ[name] = value

    _print_table(rows)
    unknown_note = (
        f" ({unknown_calls} unpriced call{'s' if unknown_calls != 1 else ''} "
        "excluded)"
        if unknown_calls
        else ""
    )
    print(
        f"\nTotal calls: {total_calls} | Total estimated spend: "
        f"${total_spend:.8f}{unknown_note}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
