import pytest
from langchain_core.messages import AIMessage, AIMessageChunk, HumanMessage, ToolMessage
from langgraph.types import Interrupt

from fakes import calls
from lgagent.sessions import SessionInfo
from lgagent.wire import done, failed, interrupted, message_json, session_json, to_events


def agent_chunk(text):
    return AIMessageChunk(content=text), {"langgraph_node": "agent"}


def test_the_agents_text_becomes_a_delta():
    assert to_events("messages", agent_chunk("hi")) == [{"type": "text.delta", "data": {"text": "hi"}}]


@pytest.mark.parametrize("chunk", [agent_chunk(""), (AIMessageChunk(content="x"), {"langgraph_node": "subagent"})])
def test_empty_text_and_text_from_other_nodes_are_dropped(chunk):
    assert to_events("messages", chunk) == []


def test_tool_calls_become_events():
    update = {"agent": {"messages": [calls(("c1", "add", {"a": 1, "b": 2}), ("c2", "Task", {"prompt": "p"}))]}}
    assert to_events("updates", update) == [
        {"type": "tool.call", "data": {"id": "c1", "name": "add", "args": {"a": 1, "b": 2}}},
        {"type": "tool.call", "data": {"id": "c2", "name": "Task", "args": {"prompt": "p"}}},
    ]


def test_a_final_answer_has_no_tool_call_events():
    assert to_events("updates", {"agent": {"messages": [AIMessage(content="done")]}}) == []


@pytest.mark.parametrize("node", ["tools", "task", "ask_form"])
def test_tool_results_become_events(node):
    update = {node: {"messages": [ToolMessage("5", tool_call_id="c1", name="add", status="error")]}}
    assert to_events("updates", update) == [
        {"type": "tool.result", "data": {"id": "c1", "name": "add", "content": "5", "status": "error"}}
    ]


def test_a_pending_form_becomes_a_form_event():
    form = {"form_id": "c1", "fields": [{"key": "city", "type": "string"}]}
    assert to_events("updates", {"__interrupt__": (Interrupt(value=form),)}) == [{"type": "form.requested", "data": form}]


def test_custom_events_keep_their_fields_under_data():
    assert to_events("custom", {"event": "task.started", "id": "c1", "description": "d"}) == [
        {"type": "task.started", "data": {"id": "c1", "description": "d"}}
    ]
    assert to_events("custom", {"event": "mcp.needs_auth", "server": "demo"}) == [
        {"type": "mcp.needs_auth", "data": {"server": "demo"}}
    ]


def test_a_run_ends_with_done_or_with_the_type_of_its_error():
    assert done() == {"type": "run.done", "data": {}}
    assert failed(TimeoutError("TOPSECRET")) == {"type": "run.error", "data": {"error": "TimeoutError"}}


def test_messages_become_plain_json():
    assert message_json(HumanMessage("hi")) == {"role": "user", "text": "hi"}
    assert message_json(AIMessage(content="ok", tool_calls=[{"id": "c1", "name": "add", "args": {"a": 1}}])) == {
        "role": "assistant",
        "text": "ok",
        "tool_calls": [{"id": "c1", "name": "add", "args": {"a": 1}}],
    }
    assert message_json(ToolMessage("5", tool_call_id="c1", name="add")) == {
        "role": "tool",
        "id": "c1",
        "name": "add",
        "content": "5",
        "status": "success",
    }


def test_an_interrupted_run_has_its_own_ending():
    assert interrupted() == {"type": "run.interrupted", "data": {}}


def test_a_session_becomes_json_with_iso_times():
    info = SessionInfo("s1", "a title", 1_700_000_000.0, 1_700_000_060.5, running=True)
    assert session_json(info) == {
        "id": "s1",
        "title": "a title",
        "created_at": "2023-11-14T22:13:20+00:00",
        "updated_at": "2023-11-14T22:14:20.500000+00:00",
        "running": True,
    }


def test_a_user_message_lists_its_attachments_but_not_their_bytes():
    refs = [{"id": "a1", "name": "n.txt", "mime": "text/plain", "size": 3}]
    assert message_json(HumanMessage("see", additional_kwargs={"attachments": refs})) == {"role": "user", "text": "see", "attachments": refs}
    assert "attachments" not in message_json(HumanMessage("plain"))