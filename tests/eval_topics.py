"""Runs the topic check on a file of cases with the real model; prints the accuracy and the cases it got wrong.

    uv run python tests/eval_topics.py [--topics tests/eval/topics.md] [--cases tests/eval/topic_cases.jsonl]

Needs DMXAPI_API_KEY and the network, so it is not part of the test suite. Run it after changing the guard prompt, the topics or LG_GUARD_MODEL.
"""

import argparse
import asyncio
import json
from pathlib import Path

from langchain_core.messages import AIMessage, HumanMessage

from lgagent.models import make_guard_model, make_model
from lgagent.topics import classify

EVAL = Path(__file__).parent / "eval"


async def main(topics_path: Path, cases_path: Path) -> None:
    topics = topics_path.read_text(encoding="utf-8").strip()
    model = make_guard_model() or make_model()
    cases = [json.loads(line) for line in cases_path.read_text(encoding="utf-8").splitlines() if line.strip()]
    wrong = []
    for case in cases:
        history = [(HumanMessage if role == "user" else AIMessage)(text) for role, text in case.get("history", [])]
        verdict = await classify(model, topics, [*history, HumanMessage(case["message"])], None)
        if verdict.allowed != case["allowed"]:
            wrong.append((case, verdict))
    print(f"{len(cases) - len(wrong)}/{len(cases)} correct")
    for case, verdict in wrong:
        print(f"- expected allowed={case['allowed']}, got {verdict.allowed}: {case['message']!r} ({verdict.reason})")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--topics", type=Path, default=EVAL / "topics.md")
    parser.add_argument("--cases", type=Path, default=EVAL / "topic_cases.jsonl")
    args = parser.parse_args()
    asyncio.run(main(args.topics, args.cases))
