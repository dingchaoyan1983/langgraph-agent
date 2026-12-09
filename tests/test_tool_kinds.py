import asyncio
import json

import pytest
from langchain_core.messages import AIMessage, ToolMessage
from langchain_core.tools import StructuredTool

from fakes import FakeModel, ai, calls, is_subagent
from lgagent.engine import Engine
from lgagent.skills import load_skills, skill_tool
from lgagent.tools import FORM, SUBAGENT, TOOLS, ToolKind, Toolset, call_tool, kind_of_call, kind_of_result
from mcp_helpers import stdio_connection


def test_a_kind_is_a_plain_dict_with_the_server_only_when_there_is_one():
    assert ToolKind("builtin").as_dict() == {"kind": "builtin"}
    assert ToolKind("mcp", "weather").as_dict() == {"kind": "mcp", "server": "weather"}


def an_mcp_tool(name, server):
    tool = StructuredTool.from_function(func=lambda: "x", name=name, description="d", metadata={"_meta": {"keep": "me"}})
    tool.metadata = {**tool.metadata, "kind": "mcp", "server": server}
    return tool


def test_every_tool_the_model_can_call_has_a_kind(tmp_path, builtin_add):
    skill = tmp_path / "s"
    skill.mkdir()
    (skill / "SKILL.md").write_text("---\nname: s\ndescription: A skill.\n---\nbody", encoding="utf-8")
    toolset = Toolset([builtin_add, skill_tool(load_skills(tmp_path)), an_mcp_tool("my_web_echo", "my_web")])
    assert toolset.kind_of("add") == ToolKind("builtin")
    assert toolset.kind_of("Skill") == ToolKind("skill")
    assert toolset.kind_of("my_web_echo") == ToolKind("mcp", "my_web")
    assert toolset.kind_of("Task") == SUBAGENT == ToolKind("subagent")
    assert toolset.kind_of("AskForm") == FORM == ToolKind("form")
    assert toolset.kind_of("made_up") == ToolKind("unknown")


async def test_a_tool_result_says_what_kind_of_tool_made_it(builtin_add):
    toolset = Toolset([builtin_add, an_mcp_tool("my_web_echo", "my_web")])
    for name, args, kind in [("add", {"a": 1, "b": 2}, {"kind": "builtin"}), ("my_web_echo", {}, {"kind": "mcp", "server": "my_web"}), ("made_up", {}, {"kind": "unknown"})]:
        message = await call_tool(toolset, {"id": "c1", "name": name, "args": args})
        assert message.additional_kwargs["tool_kind"] == kind


async def test_a_failed_or_slow_tool_still_says_what_it_was():
    async def hang():
        await asyncio.sleep(5)

    tool = StructuredTool.from_function(coroutine=hang, name="hang", description="never returns")
    message = await call_tool(Toolset([tool]), {"id": "c1", "name": "hang", "args": {}}, timeout=0.1)
    assert (message.status, message.additional_kwargs["tool_kind"]) == ("error", {"kind": "builtin"})


USER = "alice"
FORM_ARGS = {"fields": [{"key": "city", "type": "string", "label": "City"}]}


@pytest.fixture
def db(tmp_path):
    return str(tmp_path / "sessions.db")


@pytest.fixture
def root(tmp_path):
    return tmp_path / "agent-data"


async def drain(stream):
    return [item async for item in stream]


def calling_once(*specs):
    def respond(messages):
        return ai("done") if isinstance(messages[-1], ToolMessage) else calls(*specs)

    return FakeModel(respond=respond)


async def stamps(engine, session="s1"):
    """The kinds stored with the model's calls, and with the results."""
    messages = await engine.messages(session, user_id=USER)
    called = [m for m in messages if isinstance(m, AIMessage) and m.tool_calls]
    results = [m for m in messages if isinstance(m, ToolMessage)]
    return called[0].additional_kwargs["tool_kinds"], {m.tool_call_id: m.additional_kwargs["tool_kind"] for m in results}


async def test_a_built_in_and_a_made_up_tool_are_told_apart(db, builtin_add):
    async with Engine.open(db, calling_once(("c1", "add", {"a": 1, "b": 2}), ("c2", "nope", {}))) as engine:
        await drain(engine.send("s1", "go", user_id=USER))
        called, results = await stamps(engine)
    assert called == results == {"c1": {"kind": "builtin"}, "c2": {"kind": "unknown"}}


async def test_a_skill_is_a_skill(db, root):
    folder = root / "global" / "skills" / "antd"
    folder.mkdir(parents=True)
    (folder / "SKILL.md").write_text("---\nname: antd\ndescription: A skill.\n---\nbody", encoding="utf-8")
    async with Engine.open(db, calling_once(("c1", "Skill", {"name": "antd"})), root=root) as engine:
        await drain(engine.send("s1", "go", user_id=USER))
        called, results = await stamps(engine)
    assert called == results == {"c1": {"kind": "skill"}}


async def test_an_mcp_tool_says_which_server_even_when_the_server_name_has_an_underscore(db, root):
    (root / "global").mkdir(parents=True)
    (root / "global" / "mcp.json").write_text(json.dumps({"my_web": stdio_connection("my_web")}), encoding="utf-8")
    async with Engine.open(db, calling_once(("c1", "my_web_echo", {"text": "hi"})), root=root) as engine:
        await drain(engine.send("s1", "go", user_id=USER))
        called, results = await stamps(engine)
    assert called == results == {"c1": {"kind": "mcp", "server": "my_web"}}


async def test_a_subagent_task_and_what_the_subagent_calls_are_both_stamped(db, builtin_add):
    def respond(messages):
        if is_subagent(messages):
            return ai("sub done") if isinstance(messages[-1], ToolMessage) else calls(("s1", "add", {"a": 1, "b": 2}))
        return ai("done") if isinstance(messages[-1], ToolMessage) else calls(("t1", "Task", {"description": "x", "prompt": "p"}))

    async with Engine.open(db, FakeModel(respond=respond)) as engine:
        items = await drain(engine.send("s1", "go", user_id=USER))
        called, results = await stamps(engine)
        inside = await engine.subagent_messages("s1", "t1", user_id=USER)
    assert called == results == {"t1": {"kind": "subagent"}}
    assert [m.additional_kwargs for m in inside if isinstance(m, AIMessage) and m.tool_calls] == [{"tool_kinds": {"s1": {"kind": "builtin"}}}]
    events = {c["event"]: c for mode, c in items if mode == "custom" and c["event"] in ("task.tool_call", "task.tool_result")}
    assert (events["task.tool_call"]["kind"], events["task.tool_result"]["kind"]) == ("builtin", "builtin")


async def test_a_question_to_the_user_is_a_form(db):
    async with Engine.open(db, calling_once(("f1", "AskForm", FORM_ARGS))) as engine:
        await drain(engine.send("s1", "go", user_id=USER))
        messages = await engine.messages("s1", user_id=USER)
        assert messages[-1].additional_kwargs["tool_kinds"] == {"f1": {"kind": "form"}}
        await drain(engine.reply("s1", {"city": "Paris"}, user_id=USER))
        called, results = await stamps(engine)
    assert results == {"f1": {"kind": "form"}}


async def test_a_task_or_form_that_cannot_be_run_still_says_what_it_was(db):
    async with Engine.open(db, calling_once(("t1", "Task", {}), ("f1", "AskForm", {}))) as engine:
        await drain(engine.send("s1", "go", user_id=USER))
        _, results = await stamps(engine)
    assert results == {"t1": {"kind": "subagent"}, "f1": {"kind": "form"}}


def test_the_kind_of_a_call_or_result_is_read_from_the_message_and_unknown_when_it_was_not_kept():
    message = AIMessage(content="", tool_calls=[{"id": "c1", "name": "add", "args": {}}], additional_kwargs={"tool_kinds": {"c1": {"kind": "skill"}}})
    assert kind_of_call(message, {"id": "c1"}) == {"kind": "skill"}
    assert kind_of_call(message, {"id": "other"}) == {"kind": "unknown"}
    assert kind_of_call(AIMessage(content=""), {"id": "c1"}) == {"kind": "unknown"}
    assert kind_of_result(ToolMessage("x", tool_call_id="c1", additional_kwargs={"tool_kind": {"kind": "mcp", "server": "s"}})) == {"kind": "mcp", "server": "s"}
    assert kind_of_result(ToolMessage("x", tool_call_id="c1")) == {"kind": "unknown"}


def test_a_subagent_has_no_task_or_form_tool_of_its_own(builtin_add):
    toolset = Toolset([builtin_add])
    assert (toolset.kind_of("Task"), toolset.kind_of("AskForm")) == (SUBAGENT, FORM)
    assert (toolset.kind_of("Task", subagent=True), toolset.kind_of("AskForm", subagent=True)) == (ToolKind("unknown"),) * 2
    assert toolset.kind_of("add", subagent=True) == ToolKind("builtin")


async def test_a_call_that_names_no_tool_is_unknown_even_if_it_borrows_the_name_of_an_engine_tool():
    message = await call_tool(Toolset(TOOLS), {"id": "c1", "name": "Task", "args": {}})
    assert (message.content, message.additional_kwargs["tool_kind"]) == ("Unknown tool: Task", {"kind": "unknown"})


async def test_a_subagent_that_calls_task_or_askform_gets_unknown_not_an_answer_it_cannot_have_had(db):
    def respond(messages):
        if is_subagent(messages):
            return ai("sub done") if isinstance(messages[-1], ToolMessage) else calls(("s1", "Task", {}), ("s2", "AskForm", {}))
        return ai("done") if isinstance(messages[-1], ToolMessage) else calls(("t1", "Task", {"description": "x", "prompt": "p"}))

    async with Engine.open(db, FakeModel(respond=respond)) as engine:
        items = await drain(engine.send("s1", "go", user_id=USER))
        inside = await engine.subagent_messages("s1", "t1", user_id=USER)
        _, results = await stamps(engine)
    assert results == {"t1": {"kind": "subagent"}}  # the main Agent's own Task is still a Task
    events = [c for mode, c in items if mode == "custom" and c["event"] in ("task.tool_call", "task.tool_result")]
    assert [e["kind"] for e in events] == ["unknown"] * 4
    assert [m.additional_kwargs for m in inside if isinstance(m, AIMessage) and m.tool_calls] == [{"tool_kinds": {"s1": {"kind": "unknown"}, "s2": {"kind": "unknown"}}}]
    assert [m.additional_kwargs["tool_kind"] for m in inside if isinstance(m, ToolMessage)] == [{"kind": "unknown"}] * 2


async def test_what_a_killed_run_left_unanswered_is_closed_with_the_kind_of_the_call(db):
    def respond(messages):
        if is_subagent(messages):
            return ai("sub done")
        return ai("done") if isinstance(messages[-1], ToolMessage) else calls(("t1", "Task", {"description": "x", "prompt": "p"}))

    async with Engine.open(db, FakeModel(respond=respond, subagent_delay=5)) as engine:
        stream = engine.send("s1", "go", user_id=USER)
        async for mode, chunk in stream:
            if mode == "custom" and chunk["event"] == "task.started":
                break
        await stream.aclose()  # leaving the engine kills the Run, as a crash would
    async with Engine.open(db, FakeModel(respond=lambda m: ai("fine"))) as engine:
        await drain(engine.send("s1", "never mind", user_id=USER))
        [note] = [m for m in await engine.messages("s1", user_id=USER) if isinstance(m, ToolMessage)]
    assert (note.content, note.status, note.additional_kwargs["tool_kind"]) == ("Interrupted before it finished; the result is unknown.", "error", {"kind": "subagent"})
