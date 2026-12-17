import json

import pytest

from fakes import KeywordEmbedding
from http_helpers import frames, indexed, serving, types, user_message
from playground_demo import make_guard, make_model, make_root


@pytest.fixture
def db(tmp_path):
    return str(tmp_path / "sessions.db")


@pytest.fixture
def root(tmp_path):
    return make_root(tmp_path / "agent-data")


def calls_of(events):
    return [(e["toolName"], e["providerMetadata"]["lgagent"]["kind"], e["providerMetadata"]["lgagent"].get("server")) for e in events if e["type"] == "tool-input-available"]


async def say(http, text, session="s1"):
    return frames(await http.post(f"/sessions/{session}/chat", json=user_message(text)))


async def test_the_tools_message_shows_every_kind_of_tool_but_a_subagent(db, root):
    async with serving(db, make_model(), root=root) as (http, _):
        events = await say(http, "use all the tools")
        assert calls_of(events) == [("list_dir", "builtin", None), ("Skill", "skill", None), ("my_web_echo", "mcp", "my_web"), ("made_up_tool", "unknown", None)]
        assert events[-1]["type"] == "finish"


async def test_the_subagent_message_shows_a_subagent_that_uses_tools(db, root):
    async with serving(db, make_model(), root=root) as (http, _):
        events = await say(http, "delegate to a subagent")
        snapshots = [e["data"] for e in events if e["type"] == "data-subagent"]
        assert [s["status"] for s in snapshots] == ["running", "running", "running", "completed"]
        assert (snapshots[-1]["title"], snapshots[-1]["toolCount"], snapshots[-1]["lastTool"]) == ("list workspace files", 2, "my_web_echo")


async def test_the_form_message_asks_a_form_and_goes_on_after_the_answer(db, root):
    async with serving(db, make_model(), root=root) as (http, _):
        events = await say(http, "ask me a form")
        asked = next(e for e in events if e["type"] == "tool-input-available")
        assert asked["toolName"] == "AskForm" and events[-1] == {"type": "finish", "finishReason": "tool-calls"}
        answer = {"city": "Paris", "guests": 2, "vegan": False, "days": ["Sat"]}
        reply = frames(await http.post("/sessions/s1/form/reply", json={"answer": answer}))
        assert reply[-1]["type"] == "finish"
        # the answer reached the tool call the form was asked from, with its types intact
        result = next(e for e in reply if e["type"] == "tool-output-available")
        assert result["toolCallId"] == asked["toolCallId"]
        assert json.loads(result["output"]) == answer


async def test_the_whoami_message_calls_the_oauth_servers_tool(db, root):
    async with serving(db, make_model(), root=root) as (http, _):
        events = await say(http, "whoami")
        # this root has no `demo` server, so the call is to a tool nobody has; the playground's own root does have it
        assert [(name, kind) for name, kind, _ in calls_of(events)] == [("demo_whoami", "unknown")]


async def test_anything_else_is_echoed_with_a_note_on_its_files(db, root):
    async with serving(db, make_model(), root=root) as (http, _):
        events = await say(http, "hello there")
        assert "You said: 'hello there'." in "".join(e["delta"] for e in events if e["type"] == "text-delta")


async def test_a_message_about_the_weather_is_blocked_by_the_demo_guard(db, root):
    (root / "global" / "topics.md").write_text("Anything but the weather.", encoding="utf-8")
    async with serving(db, make_model(), guard_model=make_guard(), root=root) as (http, _):
        blocked = ["start", "start-step", "data-topic-blocked", "text-start", "text-delta", "text-end", "finish-step", "finish"]
        assert [e["type"] for e in await say(http, "what is the weather?")] == blocked
        assert [e["type"] for e in await say(http, "今天天气怎么样？", session="s3")] == blocked
        assert (await say(http, "hello", session="s2"))[-1]["type"] == "finish"


async def test_the_knowledge_message_searches_the_documents_the_user_uploaded(db, root):
    async with serving(db, make_model(), root=root, embed_model=KeywordEmbedding()) as (http, _):
        await http.put("/knowledge/documents/apples.md", content=b"apple pie is sweet")
        await indexed(http)
        events = await say(http, "knowledge: tell me about apple")
        assert calls_of(events) == [("KnowledgeSearch", "builtin", None)]
        output = next(e["output"] for e in events if e["type"] == "tool-output-available")
        assert output.startswith("[1] apples.md") and "apple pie is sweet" in output
