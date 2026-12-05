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
        {"type": "tool.call", "data": {"id": "c1", "name": "add", "args": {"a": 1, "b": 2}, "kind": "unknown"}},
        {"type": "tool.call", "data": {"id": "c2", "name": "Task", "args": {"prompt": "p"}, "kind": "unknown"}},
    ]


def test_a_final_answer_has_no_tool_call_events():
    assert to_events("updates", {"agent": {"messages": [AIMessage(content="done")]}}) == []


def test_a_refusal_is_marked_blocked_in_the_history():
    assert message_json(AIMessage("no", additional_kwargs={"blocked": True})) == {"role": "assistant", "text": "no", "tool_calls": [], "blocked": True}
    assert "blocked" not in message_json(AIMessage("yes"))


def test_the_guard_nodes_updates_say_nothing():
    update = {"guard": {"messages": [HumanMessage("hi", additional_kwargs={"checked": True}), AIMessage("no", additional_kwargs={"blocked": True})]}}
    assert to_events("updates", update) == []


@pytest.mark.parametrize("node", ["tools", "task", "ask_form"])
def test_tool_results_become_events(node):
    update = {node: {"messages": [ToolMessage("5", tool_call_id="c1", name="add", status="error")]}}
    assert to_events("updates", update) == [
        {"type": "tool.result", "data": {"id": "c1", "name": "add", "content": "5", "status": "error", "kind": "unknown"}}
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
        "tool_calls": [{"id": "c1", "name": "add", "args": {"a": 1}, "kind": "unknown"}],
    }
    assert message_json(ToolMessage("5", tool_call_id="c1", name="add")) == {
        "role": "tool",
        "id": "c1",
        "name": "add",
        "content": "5",
        "status": "success",
        "kind": "unknown",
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


KINDS = {"c1": {"kind": "builtin"}, "c2": {"kind": "mcp", "server": "my_web"}, "c3": {"kind": "subagent"}}


def stamped_calls():
    message = calls(("c1", "add", {"a": 1}), ("c2", "my_web_echo", {}), ("c3", "Task", {"prompt": "p"}))
    return message.model_copy(update={"additional_kwargs": {"tool_kinds": KINDS}})


def test_a_tool_call_event_says_what_kind_of_tool_it_names_and_for_mcp_which_server():
    data = [e["data"] for e in to_events("updates", {"agent": {"messages": [stamped_calls()]}})]
    assert [(d["id"], d["kind"], d.get("server")) for d in data] == [("c1", "builtin", None), ("c2", "mcp", "my_web"), ("c3", "subagent", None)]
    assert "server" not in data[0]


def test_a_tool_result_event_says_it_too():
    result = ToolMessage("x", tool_call_id="c2", name="my_web_echo", additional_kwargs={"tool_kind": KINDS["c2"]})
    [event] = to_events("updates", {"tools": {"messages": [result]}})
    assert (event["data"]["kind"], event["data"]["server"]) == ("mcp", "my_web")


def test_the_history_carries_the_kinds_too():
    calls_json = message_json(stamped_calls())["tool_calls"]
    assert [(c["kind"], c.get("server")) for c in calls_json] == [("builtin", None), ("mcp", "my_web"), ("subagent", None)]
    result = ToolMessage("x", tool_call_id="c2", name="my_web_echo", additional_kwargs={"tool_kind": KINDS["c2"]})
    assert (message_json(result)["kind"], message_json(result)["server"]) == ("mcp", "my_web")


def test_a_message_stored_before_kinds_were_kept_is_unknown_not_an_error():
    old = calls(("c1", "add", {"a": 1}))
    assert message_json(old)["tool_calls"][0]["kind"] == "unknown"
    assert to_events("updates", {"agent": {"messages": [old]}})[0]["data"]["kind"] == "unknown"
