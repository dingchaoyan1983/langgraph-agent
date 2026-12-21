import json

import pytest
from langchain_core.messages import AIMessage, AIMessageChunk, HumanMessage, ToolMessage
from langgraph.types import Interrupt

from fakes import calls
from lgagent.attachments import Attachment
from lgagent.compaction import summary_message
from lgagent.engine import RunInterrupted, WrongUser
from lgagent.sessions import SessionInfo
from lgagent.ui_stream import BadMessage, encode, history, session_json, user_message


def agent_chunk(text, reasoning=""):
    extra = {"reasoning_content": reasoning} if reasoning else {}
    return ("messages", (AIMessageChunk(content=text, additional_kwargs=extra), {"langgraph_node": "agent"}))


def update(node, *messages):
    return ("updates", {node: {"messages": list(messages)}})


def custom(**event):
    return ("custom", event)


async def lines_of(*items, then=None, empty_ok=False):
    async def source():
        for item in items:
            yield item
        if then:
            raise then

    return [line async for line in encode("a-1", source(), refusals=(WrongUser,), empty_ok=empty_ok)]


async def run(*items, then=None):
    lines = await lines_of(*items, then=then)
    assert lines[-1] == "data: [DONE]\n\n"
    return [json.loads(line.removeprefix("data: ")) for line in lines[:-1]]


def kinds(frames):
    return [f["type"] for f in frames]


async def test_a_plain_answer_is_one_step_of_text():
    frames = await run(agent_chunk("hel"), agent_chunk("lo"))
    assert kinds(frames) == ["start", "start-step", "text-start", "text-delta", "text-delta", "text-end", "finish-step", "finish"]
    assert [f["delta"] for f in frames if f["type"] == "text-delta"] == ["hel", "lo"]
    assert (frames[0]["messageId"], frames[-1]["finishReason"]) == ("a-1", "stop")


async def test_a_tool_call_its_result_and_the_next_answer_are_two_steps():
    frames = await run(
        agent_chunk("let me add"),
        update("agent", calls(("c1", "add", {"a": 2, "b": 3}))),
        update("tools", ToolMessage("5", tool_call_id="c1", name="add")),
        agent_chunk("sum=5"),
    )
    assert kinds(frames) == [
        "start", "start-step", "text-start", "text-delta", "text-end", "tool-input-start", "tool-input-available", "tool-output-available", "finish-step",
        "start-step", "text-start", "text-delta", "text-end", "finish-step", "finish",
    ]
    assert frames[6] == {"type": "tool-input-available", "toolCallId": "c1", "toolName": "add", "input": {"a": 2, "b": 3}, "providerMetadata": {"lgagent": {"kind": "unknown"}}}
    assert frames[7] == {"type": "tool-output-available", "toolCallId": "c1", "output": "5"}


async def test_a_call_with_no_words_before_it_still_opens_its_step():
    frames = await run(update("agent", calls(("c1", "add", {}))), update("tools", ToolMessage("5", tool_call_id="c1", name="add")))
    assert kinds(frames) == ["start", "start-step", "tool-input-start", "tool-input-available", "tool-output-available", "finish-step", "finish"]


async def test_a_failed_tool_says_so_under_the_name_the_protocol_uses():
    frames = await run(update("tools", ToolMessage("boom", tool_call_id="c1", name="add", status="error")))
    assert frames[2] == {"type": "tool-output-error", "toolCallId": "c1", "error": "boom", "errorText": "boom"}


async def test_a_pending_form_is_a_call_with_no_output_and_the_run_ends_on_it():
    form = ("f1", "AskForm", {"fields": [{"key": "city", "type": "string"}]})
    frames = await run(agent_chunk("I will ask"), update("agent", calls(form)), ("updates", {"__interrupt__": (Interrupt(value={"form_id": "f1", "fields": []}),)}))
    assert kinds(frames)[-4:] == ["tool-input-start", "tool-input-available", "finish-step", "finish"]
    assert frames[-1]["finishReason"] == "tool-calls"


async def test_the_answer_to_a_form_goes_on_in_the_same_message():
    frames = await run(update("ask_form", ToolMessage('{"city": "Paris"}', tool_call_id="f1", name="AskForm")), agent_chunk("thanks"))
    assert kinds(frames) == ["start", "start-step", "tool-output-available", "finish-step", "start-step", "text-start", "text-delta", "text-end", "finish-step", "finish"]
    assert frames[0]["messageId"] == "a-1"


async def test_a_result_replayed_after_a_form_is_answered_does_not_break_the_stream():
    replay = ("updates", {"tools": {"messages": [ToolMessage("ok", tool_call_id="p1", name="UpdatePlan")]}, "__metadata__": {"cached": True}})
    frames = await run(replay, update("ask_form", ToolMessage('{"city": "Paris"}', tool_call_id="f1", name="AskForm")))
    assert frames[-1]["type"] == "finish"
    assert "error" not in kinds(frames)


async def test_a_follower_of_a_run_that_goes_on_is_first_told_what_its_reply_already_held():
    asking = AIMessage("I will ask", id="m2", tool_calls=[{"id": "f1", "name": "AskForm", "args": {"fields": []}, "type": "tool_call"}])
    stored = [HumanMessage("hi", id="u1"), asking]
    frames = await run(("history", stored), update("ask_form", ToolMessage("{}", tool_call_id="f1", name="AskForm")), agent_chunk("thanks"))
    assert kinds(frames) == [
        "start", "start-step", "text-start", "text-delta", "text-end", "tool-input-start", "tool-input-available", "tool-output-available", "finish-step",
        "start-step", "text-start", "text-delta", "text-end", "finish-step", "finish",
    ]
    announced = [f["toolCallId"] for f in frames if f["type"] == "tool-input-available"]
    assert announced == ["f1"]  # the call comes before its result, and only once


async def test_what_the_reply_already_held_comes_with_its_results():
    done = AIMessage("", id="m2", tool_calls=[{"id": "c1", "name": "add", "args": {}, "type": "tool_call"}, {"id": "c2", "name": "add", "args": {}, "type": "tool_call"}])
    stored = [HumanMessage("hi", id="u1"), done, ToolMessage("5", tool_call_id="c1", name="add"), ToolMessage("boom", tool_call_id="c2", name="add", status="error")]
    frames = await run(("history", stored))
    assert [(f["type"], f["toolCallId"]) for f in frames if f["type"].startswith("tool-output")] == [("tool-output-available", "c1"), ("tool-output-error", "c2")]
    assert [f["errorText"] for f in frames if f["type"] == "tool-output-error"] == ["boom"]


async def test_a_refusal_is_a_data_part_and_its_words():
    frames = await run(update("guard", HumanMessage("hi")), custom(event="topic.blocked", text="no"))
    assert kinds(frames) == ["start", "start-step", "data-topic-blocked", "text-start", "text-delta", "text-end", "finish-step", "finish"]
    assert frames[2] == {"type": "data-topic-blocked", "data": {"text": "no"}}


async def test_a_server_that_needs_authorization_is_a_transient_notice():
    frames = await run(custom(event="mcp.needs_auth", server="demo"))
    assert frames[1] == {"type": "data-mcp-needs-auth", "data": {"server": "demo"}, "transient": True}


async def test_a_subagent_is_a_small_snapshot_that_grows_and_its_work_is_streamed_apart():
    frames = await run(
        update("agent", calls(("t1", "Task", {"description": "look", "prompt": "p"}))),
        custom(event="task.started", id="t1", description="look"),
        custom(event="task.delta", id="t1", text="rea"),
        custom(event="task.tool_call", id="t1", call_id="c1", name="add", args={"a": 1}, kind="builtin"),
        custom(event="task.tool_result", id="t1", call_id="c1", name="add", content="9", kind="builtin", status="success"),
        custom(event="task.finished", id="t1"),
    )
    snapshots = [(f["id"], f["data"]) for f in frames if f["type"] == "data-subagent"]
    assert snapshots == [
        ("t1", {"subtaskId": "t1", "title": "look", "status": "running", "toolCount": 0}),
        ("t1", {"subtaskId": "t1", "title": "look", "status": "running", "toolCount": 1, "lastTool": "add"}),
        ("t1", {"subtaskId": "t1", "title": "look", "status": "completed", "toolCount": 1, "lastTool": "add"}),
    ]
    work = [f for f in frames if f["type"] in ("data-subagent-delta", "data-subagent-call", "data-subagent-result")]
    assert work == [
        {"type": "data-subagent-delta", "data": {"subtaskId": "t1", "text": "rea"}, "transient": True},
        {"type": "data-subagent-call", "data": {"subtaskId": "t1", "callId": "c1", "name": "add", "args": {"a": 1}, "kind": "builtin"}, "transient": True},
        {"type": "data-subagent-result", "data": {"subtaskId": "t1", "callId": "c1", "content": "9", "status": "success"}, "transient": True},
    ]


async def test_an_mcp_tool_a_subagent_calls_says_which_server():
    frames = await run(custom(event="task.tool_call", id="t1", call_id="c1", name="q", args={}, kind="mcp", server="demo"))
    assert next(f for f in frames if f["type"] == "data-subagent-call")["data"]["server"] == "demo"


async def test_an_interrupted_run_closes_its_step_and_aborts():
    frames = await run(agent_chunk("so"), then=RunInterrupted("s1"))
    assert kinds(frames)[-3:] == ["text-end", "finish-step", "abort"] or kinds(frames)[-2:] == ["finish-step", "abort"]
    assert frames[-1] == {"type": "abort", "reason": "interrupted"}


async def test_a_run_interrupted_before_it_said_anything_still_aborts():
    assert kinds(await run(then=RunInterrupted("s1"))) == ["start", "abort"]


async def test_a_failure_names_only_its_type_whenever_it_comes():
    for items in ([], [agent_chunk("so")]):
        lines = await lines_of(*items, then=RuntimeError("TOPSECRET"))
        assert '"errorText":"RuntimeError"' in lines[-2] and "TOPSECRET" not in "".join(lines)


async def test_a_refusal_before_anything_came_is_raised_but_a_later_one_is_a_frame():
    with pytest.raises(WrongUser):
        await lines_of(then=WrongUser("s1"))
    assert '"errorText":"WrongUser"' in "".join(await lines_of(agent_chunk("so"), then=WrongUser("s1")))


async def test_a_run_with_nothing_to_say_is_nothing_when_that_is_allowed():
    assert await lines_of(empty_ok=True) == []
    assert kinds(await run()) == ["start", "finish"]


def stamped(message, **kinds_by_id):
    return message.model_copy(update={"additional_kwargs": {"tool_kinds": kinds_by_id}})


def test_a_runs_steps_are_one_message_and_a_new_user_message_starts_the_next():
    first = stamped(AIMessage("here", id="m2", tool_calls=[{"id": "c1", "name": "add", "args": {"a": 1}, "type": "tool_call"}]), c1={"kind": "builtin"})
    messages = [HumanMessage("hi", id="u1"), first, ToolMessage("5", tool_call_id="c1", name="add"), AIMessage("done", id="m3"), HumanMessage("more", id="u2"), AIMessage("ok", id="m4")]
    ui = history(messages, session_id="s1")
    assert [m["id"] for m in ui] == ["u1", "a-u1", "u2", "a-u2"]
    assert ui[1]["parts"] == [
        {"type": "step-start"},
        {"type": "text", "text": "here"},
        {"type": "tool-add", "toolCallId": "c1", "input": {"a": 1}, "callProviderMetadata": {"lgagent": {"kind": "builtin"}}, "state": "output-available", "output": "5"},
        {"type": "step-start"},
        {"type": "text", "text": "done"},
    ]


def test_a_call_without_a_result_waits_and_a_failed_one_is_an_error():
    waiting = AIMessage("", id="m2", tool_calls=[{"id": "f1", "name": "AskForm", "args": {"fields": []}, "type": "tool_call"}])
    [_, reply] = history([HumanMessage("hi", id="u1"), waiting], session_id="s1")
    assert reply["parts"][1] == {"type": "tool-AskForm", "toolCallId": "f1", "input": {"fields": []}, "callProviderMetadata": {"lgagent": {"kind": "unknown"}}, "state": "input-available"}
    failed = AIMessage("", id="m2", tool_calls=[{"id": "c1", "name": "add", "args": {}, "type": "tool_call"}])
    [_, reply] = history([HumanMessage("hi", id="u1"), failed, ToolMessage("boom", tool_call_id="c1", name="add", status="error")], session_id="s1")
    assert (reply["parts"][1]["state"], reply["parts"][1]["errorText"]) == ("output-error", "boom")


def test_a_refusal_and_a_message_with_files_in_the_history():
    [_, reply] = history([HumanMessage("hi", id="u1"), AIMessage("no", additional_kwargs={"blocked": True})], session_id="s1")
    assert [p["type"] for p in reply["parts"]] == ["step-start", "data-topic-blocked", "text"]
    refs = [{"id": "a1", "name": "n.txt", "mime": "text/plain", "size": 3}]
    [ui] = history([HumanMessage("see", id="u1", additional_kwargs={"attachments": refs})], session_id="s1")
    assert ui["parts"][1] == {"type": "file", "url": "/sessions/s1/attachments/a1", "filename": "n.txt", "mediaType": "text/plain", "providerMetadata": {"lgagent": {"id": "a1", "size": 3}}}


def message(*parts, role="user"):
    return {"messages": [{"role": "assistant", "parts": [{"type": "text", "text": "older"}]}, {"role": role, "parts": list(parts)}]}


def test_the_request_gives_the_text_and_files_of_its_last_message_only():
    text, files = user_message(message({"type": "text", "text": "hel"}, {"type": "text", "text": "lo"}, {"type": "file", "url": "data:text/plain;base64,eA==", "filename": "a.txt"}))
    assert (text, files) == ("hello", [Attachment("a.txt", b"x")])


@pytest.mark.parametrize(
    "body",
    [
        {},
        {"messages": []},
        {"messages": "x"},
        message(role="assistant"),
        {"messages": [{"role": "user", "parts": "x"}]},
        message({"type": "text", "text": 5}),
        message("not an object"),
        message({"type": "file", "url": "https://example.com/a.txt", "filename": "a.txt"}),
        message({"type": "file", "url": "data:text/plain;base64,eA=="}),
        message({"type": "file", "url": "data:text/plain;base64,eA==", "filename": 5}),
        message({"type": "file", "url": "data:text/plain;base64,not base64!", "filename": "a.txt"}),
        message({"type": "file", "url": "data:text/plain;base64,eA", "filename": "a.txt"}),
        message({"type": "file", "url": "data:text/plain;base64,é", "filename": "a.txt"}),
    ],
)
def test_a_request_it_cannot_read_is_a_bad_message(body):
    with pytest.raises(BadMessage):
        user_message(body)


def test_a_session_becomes_json_with_iso_times():
    info = SessionInfo("s1", "a title", 1_700_000_000.0, 1_700_000_060.5, running=True)
    assert session_json(info) == {"id": "s1", "title": "a title", "created_at": "2023-11-14T22:13:20+00:00", "updated_at": "2023-11-14T22:14:20.500000+00:00", "running": True}


async def test_the_reasoning_comes_before_the_answer_in_the_same_step():
    frames = await run(agent_chunk("", "We "), agent_chunk("", "need"), agent_chunk("ok"))
    assert kinds(frames) == ["start", "start-step", "reasoning-start", "reasoning-delta", "reasoning-delta", "reasoning-end", "text-start", "text-delta", "text-end", "finish-step", "finish"]
    assert "".join(f["delta"] for f in frames if f["type"] == "reasoning-delta") == "We need"


async def test_the_reasoning_of_a_step_that_calls_a_tool_is_closed_before_the_call():
    frames = await run(agent_chunk("", "hm"), update("agent", calls(("c1", "add", {}))))
    assert kinds(frames)[:6] == ["start", "start-step", "reasoning-start", "reasoning-delta", "reasoning-end", "tool-input-start"]


def test_the_stored_reasoning_is_a_part_before_the_text_of_its_step():
    stored = [HumanMessage("hi", id="u1"), AIMessage("answer", id="m2", additional_kwargs={"reasoning_content": "because"})]
    [_, reply] = history(stored, session_id="s1")
    assert reply["parts"] == [{"type": "step-start"}, {"type": "reasoning", "text": "because", "state": "done"}, {"type": "text", "text": "answer"}]


async def test_a_replay_that_starts_in_a_reply_gives_its_reasoning_again():
    asking = AIMessage("", id="m2", additional_kwargs={"reasoning_content": "hm"}, tool_calls=[{"id": "f1", "name": "AskForm", "args": {"fields": []}, "type": "tool_call"}])
    frames = await run(("history", [HumanMessage("hi", id="u1"), asking]), update("ask_form", ToolMessage("{}", tool_call_id="f1", name="AskForm")), agent_chunk("thanks"))
    assert kinds(frames)[:7] == ["start", "start-step", "reasoning-start", "reasoning-delta", "reasoning-end", "tool-input-start", "tool-input-available"]


def test_a_summary_is_a_system_message_of_its_own_where_the_conversation_was_compressed():
    summary = summary_message("S")
    stored = [HumanMessage("hi", id="u1"), AIMessage("yo", id="m2"), summary, HumanMessage("more", id="u3"), AIMessage("ok", id="m4")]
    ui = history(stored, session_id="s1")
    assert [m["role"] for m in ui] == ["user", "assistant", "system", "user", "assistant"]
    assert ui[2] == {"id": summary.id, "role": "system", "parts": [{"type": "data-summary", "data": {"text": "S"}}]}
    assert ui[4]["parts"] == [{"type": "step-start"}, {"type": "text", "text": "ok"}]


def converse_chunk(*blocks):
    return ("messages", (AIMessageChunk(content=list(blocks)), {"langgraph_node": "agent"}))


async def test_the_reasoning_blocks_of_a_converse_stream_are_shown_and_their_signature_is_not():
    frames = await run(
        converse_chunk({"type": "reasoning_content", "reasoning_content": {"text": "We "}, "index": 0}),
        converse_chunk({"type": "reasoning_content", "reasoning_content": {"signature": "SIG"}, "index": 0}),
        converse_chunk({"type": "text", "text": "ok", "index": 1}),
    )
    assert "".join(f["delta"] for f in frames if f["type"] == "reasoning-delta") == "We "
    assert "".join(f["delta"] for f in frames if f["type"] == "text-delta") == "ok"


def test_the_stored_reasoning_blocks_of_a_converse_message_are_a_part():
    blocks = [{"type": "reasoning_content", "reasoning_content": {"text": "because", "signature": "SIG"}}, {"type": "text", "text": "answer"}]
    [_, reply] = history([HumanMessage("hi", id="u1"), AIMessage(blocks, id="m2")], session_id="s1")
    assert reply["parts"] == [{"type": "step-start"}, {"type": "reasoning", "text": "because", "state": "done"}, {"type": "text", "text": "answer"}]
