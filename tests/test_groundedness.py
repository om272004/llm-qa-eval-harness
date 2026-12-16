import json
from pathlib import Path
import pytest
from src.client import query_bot
from src.evaluators import evaluate_response

pytestmark = pytest.mark.live

DATA_PATH = Path(__file__).resolve().parents[1] / "data" / "test_cases.jsonl"


def load_cases() -> list[dict]:
    with DATA_PATH.open("r", encoding="utf-8") as f:
        return [json.loads(line) for line in f if line.strip()]


CASES = load_cases()


@pytest.mark.parametrize("case", CASES, ids=[c["id"] for c in CASES])
def test_chatbot_groundedness(case: dict):
    response = query_bot(case["context"], case["question"])
    result = evaluate_response(case, response)

    assert result.passed, (
        f"\nCase '{result.case_id}' failed:\n"
        f"Reasons: {result.failures}\n"
        f"Model Output: {result.actual_output}"
    )