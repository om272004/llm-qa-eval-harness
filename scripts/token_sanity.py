"""Token and cost sanity probe for the active provider route.

Exercises the real client path (:func:`src.client.query_bot`) so provider
selection, prompt loading, usage parsing, pricing, and ``MAX_TOTAL_COST_USD``
enforcement match the evaluation suite. Sends one short AcmeCloud question a
small number of times and prints per-call usage, registry pricing, and summary
statistics.

Usage:
    python -m scripts.token_sanity [--calls N] [--question TEXT]
"""

from __future__ import annotations

import argparse
import sys

from dotenv import load_dotenv

from src.client import LLMResponse, query_bot, reset_cost_tracker
from src.models import PRICING_AS_OF, find_model
from src.providers import get_model_from_env, get_provider

load_dotenv()

DEFAULT_CALLS = 5
MAX_CALLS = 5
EXPECTED_PROMPT_TOKENS = 800
EXPECTED_COMPLETION_TOKENS = 200
PROMPT_ENVELOPE = (
    EXPECTED_PROMPT_TOKENS // 2,
    EXPECTED_PROMPT_TOKENS * 3 // 2,
)
COMPLETION_ENVELOPE = (
    EXPECTED_COMPLETION_TOKENS // 2,
    EXPECTED_COMPLETION_TOKENS * 3 // 2,
)

DEFAULT_CONTEXT = (
    "AcmeCloud Plans: Starter is $29/month (up to 3 users). "
    "Pro is $79/month (up to 15 users), billed on the 1st of each month."
)
DEFAULT_QUESTION = "What does the Pro plan cost per month?"


def _format_cost(cost_usd: float | None) -> str:
    return "unknown" if cost_usd is None else f"${cost_usd:.6f}"


def _in_envelope(response: LLMResponse) -> bool:
    return (
        PROMPT_ENVELOPE[0] <= response.prompt_tokens <= PROMPT_ENVELOPE[1]
        and COMPLETION_ENVELOPE[0]
        <= response.completion_tokens
        <= COMPLETION_ENVELOPE[1]
    )


def _parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Validate provider-reported token usage and registry pricing "
        "through the real client path."
    )
    parser.add_argument(
        "--calls",
        type=int,
        default=DEFAULT_CALLS,
        help=f"Number of calls to make (default: {DEFAULT_CALLS}, max: {MAX_CALLS}).",
    )
    parser.add_argument(
        "--question",
        default=DEFAULT_QUESTION,
        help=f"Question to send (default: {DEFAULT_QUESTION!r}).",
    )
    return parser.parse_args(argv)


def _print_registry_row(model_id: str) -> None:
    spec = find_model(model_id)
    if spec is None:
        print(
            f"Registry: '{model_id}' is not in the pinned registry; pricing "
            f"unknown | PRICING_AS_OF={PRICING_AS_OF}"
        )
        return
    print(
        f"Registry: {spec.id} | input=${spec.input_price_per_million:.2f}/1M | "
        f"output=${spec.output_price_per_million:.2f}/1M | "
        f"PRICING_AS_OF={PRICING_AS_OF}"
    )


def main(argv: list[str] | None = None) -> int:
    args = _parse_args(argv)
    if args.calls < 1:
        raise SystemExit("--calls must be at least 1.")
    if args.calls > MAX_CALLS:
        raise SystemExit(
            f"--calls must be at most {MAX_CALLS}; refusing to exceed "
            f"{MAX_CALLS} calls."
        )

    try:
        provider = get_provider()
        model_id = get_model_from_env(provider)
    except ValueError as exc:
        print(f"[ERROR] {exc}", file=sys.stderr)
        return 1

    print(f"Provider: {provider} | Model: {model_id} | Calls: {args.calls}")
    _print_registry_row(model_id)

    reset_cost_tracker()
    responses: list[LLMResponse] = []
    for index in range(1, args.calls + 1):
        try:
            response = query_bot(DEFAULT_CONTEXT, args.question)
        except Exception as exc:
            print(f"[ERROR] {exc}", file=sys.stderr)
            return 1
        responses.append(response)
        print(
            f"call {index}/{args.calls} | {response.model} | "
            f"{response.prompt_tokens} | {response.completion_tokens} | "
            f"{response.total_tokens} | {response.latency_ms:.1f} | "
            f"{_format_cost(response.cost_usd)}"
        )

    mean_prompt = sum(r.prompt_tokens for r in responses) / len(responses)
    mean_completion = sum(r.completion_tokens for r in responses) / len(responses)
    mean_latency = sum(r.latency_ms for r in responses) / len(responses)
    costs = [r.cost_usd for r in responses]
    total_cost = None if any(c is None for c in costs) else sum(costs)
    inside_envelope = sum(1 for r in responses if _in_envelope(r))
    zero_usage_calls = sum(1 for r in responses if r.total_tokens == 0)

    print("")
    print(
        f"Summary: mean prompt tokens={mean_prompt:.1f} | "
        f"mean completion tokens={mean_completion:.1f} | "
        f"mean latency={mean_latency:.1f} ms | "
        f"total estimated cost={_format_cost(total_cost)} | "
        f"inside expected (~{EXPECTED_PROMPT_TOKENS} prompt / "
        f"~{EXPECTED_COMPLETION_TOKENS} completion) envelope="
        f"{inside_envelope}/{len(responses)} "
        f"(prompt {PROMPT_ENVELOPE[0]}-{PROMPT_ENVELOPE[1]}, "
        f"completion {COMPLETION_ENVELOPE[0]}-{COMPLETION_ENVELOPE[1]})"
    )

    if zero_usage_calls:
        print(
            f"[ERROR] {zero_usage_calls}/{len(responses)} call(s) returned "
            "total_tokens == 0; the provider is not reporting usage and cost "
            "cannot be trusted.",
            file=sys.stderr,
        )
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
