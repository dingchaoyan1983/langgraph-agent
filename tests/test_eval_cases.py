import json
from pathlib import Path

EVAL = Path(__file__).parent / "eval"


def cases():
    return [json.loads(line) for line in (EVAL / "topic_cases.jsonl").read_text(encoding="utf-8").splitlines() if line.strip()]


def test_every_case_has_a_message_and_an_expected_verdict_and_both_verdicts_are_covered():
    found = cases()
    assert all(isinstance(c["message"], str) and isinstance(c["allowed"], bool) for c in found)
    assert all(role in ("user", "assistant") for c in found for role, _ in c.get("history", []))
    assert sum(c["allowed"] for c in found) >= 5 and sum(not c["allowed"] for c in found) >= 5


def test_the_example_topics_are_not_blank():
    assert (EVAL / "topics.md").read_text(encoding="utf-8").strip()
