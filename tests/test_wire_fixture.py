import re
from pathlib import Path

from langchain_core.messages import ToolMessage

from fakes import calls
from test_ui_stream import agent_chunk, lines_of, update

FIXTURE = Path(__file__).parents[1] / "playground" / "src" / "core" / "fixtures" / "wire.sse"


def stable_ids(text: str) -> str:
    # The encoder mints random ids per run; numbering them in order keeps the committed fixture still.
    seen: dict[str, str] = {}
    return re.sub(r'"id":"([0-9a-f-]{36})"', lambda m: f'"id":"id-{seen.setdefault(m.group(1), str(len(seen) + 1))}"', text)


async def test_the_frames_the_playground_reads_are_the_ones_the_encoder_writes():
    lines = await lines_of(
        agent_chunk("let me add", reasoning="hmm"),
        update("agent", calls(("c1", "add", {"a": 2, "b": 3}))),
        update("tools", ToolMessage("5", tool_call_id="c1", name="add")),
        agent_chunk("sum=5"),
    )
    assert stable_ids("".join(lines)) == FIXTURE.read_text(encoding="utf-8")
