import json

import pytest

from http_helpers import frames, serving
from playground_demo import make_guard, make_model, make_root


@pytest.fixture
def db(tmp_path):
    return str(tmp_path / "sessions.db")


@pytest.fixture
def root(tmp_path):
    return make_root(tmp_path / "agent-data")


async def say(http, text, session="s1"):
    return frames(await http.post(f"/sessions/{session}/messages", json={"text": text}))


async def test_the_tools_message_shows_every_kind_of_tool_but_a_subagent(db, root):
    async with serving(db, make_model(), root=root) as (http, _):
        events = await say(http, "use all the tools")
        calls = [(e["data"]["name"], e["data"]["kind"], e["data"].get("server")) for e in events if e["type"] == "tool.call"]
        assert calls == [("add", "builtin", None), ("Skill", "skill", None), ("my_web_echo", "mcp", "my_web"), ("made_up_tool", "unknown", None)]
        assert events[-1]["type"] == "run.done"


async def test_the_subagent_message_shows_a_subagent_that_uses_tools(db, root):
    async with serving(db, make_model(), root=root) as (http, _):
        events = await say(http, "delegate to a subagent")
        types = [e["type"] for e in events]
        assert "task.started" in types and "task.finished" in types
        inner = [(e["data"]["name"], e["data"]["kind"], e["data"].get("server")) for e in events if e["type"] == "task.tool_call"]
        assert inner == [("add", "builtin", None), ("my_web_echo", "mcp", "my_web")]


async def test_the_form_message_asks_a_form_and_goes_on_after_the_answer(db, root):
    async with serving(db, make_model(), root=root) as (http, _):
        events = await say(http, "ask me a form")
        assert [e["type"] for e in events][-2:] == ["form.requested", "run.done"]
        form_id = events[-2]["data"]["form_id"]
        answer = {"city": "Paris", "guests": 2, "vegan": False, "days": ["Sat"]}
        reply = frames(await http.post("/sessions/s1/form/reply", json={"answer": answer}))
        assert reply[-1]["type"] == "run.done"
        # the answer reached the tool call the form was asked from, with its types intact
        result = next(e["data"] for e in reply if e["type"] == "tool.result")
        assert result["name"] == "AskForm" and result["id"] == form_id
        assert json.loads(result["content"]) == answer


async def test_the_whoami_message_calls_the_oauth_servers_tool(db, root):
    async with serving(db, make_model(), root=root) as (http, _):
        events = await say(http, "whoami")
        # this root has no `demo` server, so the call is to a tool nobody has; the playground's own root does have it
        assert [(e["data"]["name"], e["data"]["kind"]) for e in events if e["type"] == "tool.call"] == [("demo_whoami", "unknown")]


async def test_anything_else_is_echoed_with_a_note_on_its_files(db, root):
    async with serving(db, make_model(), root=root) as (http, _):
        events = await say(http, "hello there")
        assert "You said: 'hello there'." in "".join(e["data"]["text"] for e in events if e["type"] == "text.delta")


async def test_a_message_about_the_weather_is_blocked_by_the_demo_guard(db, root):
    (root / "global" / "topics.md").write_text("Anything but the weather.", encoding="utf-8")
    async with serving(db, make_model(), guard_model=make_guard(), root=root) as (http, _):
        assert [e["type"] for e in await say(http, "what is the weather?")] == ["topic.blocked", "run.done"]
        assert [e["type"] for e in await say(http, "今天天气怎么样？", session="s3")] == ["topic.blocked", "run.done"]
        assert (await say(http, "hello", session="s2"))[-1]["type"] == "run.done"
