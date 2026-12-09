import asyncio

import pytest
from langchain_core.messages import HumanMessage, ToolMessage
from langchain_core.tools import StructuredTool
from langgraph.errors import GraphRecursionError

from fakes import FakeModel, ai, calls, is_subagent
from lgagent.engine import (
    Engine,
    FormPending,
    InvalidSessionId,
    InvalidUserId,
    NoPendingForm,
    NothingToResume,
    SessionBusy,
    WrongUser,
    _Run,
)
from lgagent.forms import InvalidAnswer
from lgagent.tools import TOOLS, Toolset

USER = "alice"


async def drain(stream):
    return [item async for item in stream]


@pytest.fixture
def db(tmp_path):
    return str(tmp_path / "sessions.db")


def last_text(messages):
    return messages[-1].text


async def test_replies_to_a_plain_message(db):
    model = FakeModel(respond=lambda m: ai("hello"))
    async with Engine.open(db, model) as engine:
        await drain(engine.send("s1", "hi", user_id=USER))
        assert last_text(await engine.messages("s1", user_id=USER)) == "hello"


async def test_runs_a_plain_tool_and_continues(db, builtin_add):
    def respond(messages):
        if isinstance(messages[-1], ToolMessage):
            return ai(f"sum={messages[-1].content}")
        return calls(("c1", "add", {"a": 2, "b": 3}))

    async with Engine.open(db, FakeModel(respond=respond)) as engine:
        await drain(engine.send("s1", "2+3?", user_id=USER))
        assert last_text(await engine.messages("s1", user_id=USER)) == "sum=5"


def by_id(items, subagent_id):
    return [chunk for mode, chunk in items if mode == "custom" and chunk["id"] == subagent_id]


async def test_runs_subagents_in_parallel_and_collects_their_results(db):
    def respond(messages):
        if is_subagent(messages):
            return ai(f"done:{messages[1].content}")
        if isinstance(messages[-1], ToolMessage):
            results = sorted(m.content for m in messages if isinstance(m, ToolMessage))
            return ai("all " + ",".join(results))
        return calls(
            ("t1", "Task", {"description": "one", "prompt": "alpha"}),
            ("t2", "Task", {"description": "two", "prompt": "beta"}),
        )

    model = FakeModel(respond=respond)
    async with Engine.open(db, model) as engine:
        items = await drain(engine.send("s1", "go", user_id=USER))
        assert last_text(await engine.messages("s1", user_id=USER)) == "all done:alpha,done:beta"
        lifecycle = [c["event"] for c in by_id(items, "t1") + by_id(items, "t2") if c["event"] != "task.delta"]
        assert sorted(lifecycle) == ["task.finished", "task.finished", "task.started", "task.started"]
    subagent_prompts = [m for m in model.seen if is_subagent(m)]
    assert subagent_prompts
    # isolation: a Subagent sees only its system prompt and the task prompt
    assert all(len(m) == 2 and isinstance(m[1], HumanMessage) for m in subagent_prompts)


async def test_a_failing_subagent_becomes_an_error_tool_result(db):
    def respond(messages):
        if is_subagent(messages):
            raise RuntimeError("boom")
        if isinstance(messages[-1], ToolMessage):
            return ai(f"{messages[-1].status}:{messages[-1].content}")
        return calls(("t1", "Task", {"description": "x", "prompt": "p"}))

    async with Engine.open(db, FakeModel(respond=respond)) as engine:
        await drain(engine.send("s1", "go", user_id=USER))
        assert last_text(await engine.messages("s1", user_id=USER)) == "error:Subagent failed: boom"


def progress_model():
    def respond(messages):
        if is_subagent(messages):
            if messages[1].content == "plain":
                return ai("plain done")
            if isinstance(messages[-1], ToolMessage):
                return ai(f"sum={messages[-1].content}")
            return calls(("a1", "add", {"a": 1, "b": 2}))
        if isinstance(messages[-1], ToolMessage):
            return ai("fin")
        return calls(
            ("t1", "Task", {"description": "adder", "prompt": "add"}),
            ("t2", "Task", {"description": "plain", "prompt": "plain"}),
        )

    return FakeModel(respond=respond)


async def test_subagent_progress_is_streamed_per_id(db, builtin_add):
    async with Engine.open(db, progress_model()) as engine:
        items = await drain(engine.send("s1", "go", user_id=USER))
    t1 = by_id(items, "t1")
    assert [(c["event"], c.get("text") or c.get("content") or c.get("name")) for c in t1] == [
        ("task.started", None),
        ("task.tool_call", "add"),
        ("task.tool_result", "3"),
        ("task.delta", "sum=3"),
        ("task.finished", None),
    ]
    assert [c["event"] for c in by_id(items, "t2")] == ["task.started", "task.delta", "task.finished"]


async def test_a_subagent_tool_call_and_its_result_share_a_call_id(db):
    async with Engine.open(db, progress_model()) as engine:
        items = await drain(engine.send("s1", "go", user_id=USER))
    t1 = by_id(items, "t1")
    [call] = [c for c in t1 if c["event"] == "task.tool_call"]
    [result] = [c for c in t1 if c["event"] == "task.tool_result"]
    assert call["call_id"] and call["call_id"] == result["call_id"]
    assert result["status"] in ("success", "error")


async def test_a_subagent_transcript_can_be_replayed_by_id_after_a_restart(db, builtin_add):
    async with Engine.open(db, progress_model()) as engine:
        await drain(engine.send("s1", "go", user_id=USER))
    async with Engine.open(db, progress_model()) as engine:
        transcript = await engine.subagent_messages("s1", "t1", user_id=USER)
        assert [type(m).__name__ for m in transcript] == ["HumanMessage", "AIMessage", "ToolMessage", "AIMessage"]
        assert last_text(transcript) == "sum=3"
        assert last_text(await engine.subagent_messages("s1", "t2", user_id=USER)) == "plain done"
        assert await engine.subagent_messages("s1", "nope", user_id=USER) == []
        # a Subagent's messages never leak into the parent Session
        assert all(not isinstance(m, HumanMessage) or m.content == "go" for m in await engine.messages("s1", user_id=USER))


FORM_ARGS = {"fields": [{"key": "city", "type": "string", "label": "City"}]}


def form_model(seen_answers):
    def respond(messages):
        if isinstance(messages[-1], ToolMessage):
            seen_answers.append((messages[-1].status, messages[-1].content))
            return ai("thanks")
        return calls(("f1", "AskForm", FORM_ARGS))

    return FakeModel(respond=respond)


async def test_pauses_on_a_form_and_resumes_with_the_validated_answer(db):
    seen: list = []
    async with Engine.open(db, form_model(seen)) as engine:
        items = await drain(engine.send("s1", "plan a trip", user_id=USER))
        assert any(mode == "updates" and "__interrupt__" in chunk for mode, chunk in items)
        form = await engine.pending_form("s1", user_id=USER)
        assert form["form_id"] == "f1" and form["fields"][0]["key"] == "city"
        await drain(engine.reply("s1", {"city": "Paris"}, user_id=USER))
        assert await engine.pending_form("s1", user_id=USER) is None
        assert seen == [("success", '{"city": "Paris"}')]
        assert last_text(await engine.messages("s1", user_id=USER)) == "thanks"


async def test_an_invalid_answer_is_rejected_and_the_form_stays_pending(db):
    async with Engine.open(db, form_model([])) as engine:
        await drain(engine.send("s1", "go", user_id=USER))
        with pytest.raises(InvalidAnswer):
            await drain(engine.reply("s1", {"city": 5}, user_id=USER))
        assert await engine.pending_form("s1", user_id=USER) is not None


async def test_cancelling_a_form_becomes_an_error_tool_result(db):
    seen: list = []
    async with Engine.open(db, form_model(seen)) as engine:
        await drain(engine.send("s1", "go", user_id=USER))
        await drain(engine.cancel("s1", "no thanks", user_id=USER))
        assert seen == [("error", "User cancelled this question: no thanks")]
        assert await engine.pending_form("s1", user_id=USER) is None


async def test_a_pending_form_survives_a_restart(db):
    async with Engine.open(db, form_model([])) as engine:
        await drain(engine.send("s1", "go", user_id=USER))
    seen: list = []
    async with Engine.open(db, form_model(seen)) as engine:
        assert (await engine.pending_form("s1", user_id=USER))["form_id"] == "f1"
        await drain(engine.reply("s1", {"city": "Rome"}, user_id=USER))
        assert seen == [("success", '{"city": "Rome"}')]


async def test_sending_while_a_form_is_pending_is_rejected(db):
    async with Engine.open(db, form_model([])) as engine:
        await drain(engine.send("s1", "go", user_id=USER))
        with pytest.raises(FormPending):
            await drain(engine.send("s1", "again", user_id=USER))


async def test_replying_without_a_pending_form_is_rejected(db):
    async with Engine.open(db, FakeModel(respond=lambda m: ai("x"))) as engine:
        with pytest.raises(NoPendingForm):
            await drain(engine.reply("s1", {}, user_id=USER))


async def test_a_session_has_one_run_at_a_time(db):
    async with Engine.open(db, FakeModel(respond=lambda m: ai("x"), agent_delay=0.3)) as engine:
        first = asyncio.create_task(drain(engine.send("s1", "a", user_id=USER)))
        await asyncio.sleep(0.1)  # the Run is now in flight, waiting for the model
        with pytest.raises(SessionBusy):
            await drain(engine.send("s1", "b", user_id=USER))
        await first
        await drain(engine.send("s1", "c", user_id=USER))  # the lock is released once the Run ends


async def test_the_messages_stream_carries_only_the_agent_reply(db):
    async with Engine.open(db, progress_model()) as engine:
        items = await drain(engine.send("s1", "go", user_id=USER))
    nodes = {chunk[1]["langgraph_node"] for mode, chunk in items if mode == "messages"}
    assert nodes == {"agent"}


def two_tasks_model(delay=0.0):
    def respond(messages):
        if is_subagent(messages):
            return ai("done")
        if isinstance(messages[-1], ToolMessage):
            return ai("all " + ",".join(m.content for m in messages if isinstance(m, ToolMessage)))
        return calls(
            ("t1", "Task", {"description": "one", "prompt": "alpha"}),
            ("t2", "Task", {"description": "two", "prompt": "beta"}),
        )

    return FakeModel(respond=respond, subagent_delay=delay)


async def test_a_run_survives_its_subscriber_leaving(db):
    async with Engine.open(db, two_tasks_model(delay=0.2)) as engine:
        stream = engine.send("s1", "go", user_id=USER)
        async for mode, chunk in stream:
            if mode == "custom" and chunk["event"] == "task.started":
                break
        await stream.aclose()
        items = await drain(engine.subscribe("s1", user_id=USER))  # a new subscriber follows the same Run from its start
        assert [c["event"] for m, c in items if m == "custom"].count("task.started") == 2
        assert last_text(await engine.messages("s1", user_id=USER)) == "all done,done"


async def test_a_follower_of_a_run_that_goes_on_in_a_reply_is_first_given_what_the_reply_held(db):
    def respond(messages):
        return ai("thanks") if isinstance(messages[-1], ToolMessage) else calls(("f1", "AskForm", FORM_ARGS))

    async with Engine.open(db, FakeModel(respond=respond, agent_delay=0.3)) as engine:
        await drain(engine.send("s1", "go", user_id=USER))
        answering = asyncio.create_task(drain(engine.reply("s1", {"city": "Paris"}, user_id=USER)))
        await asyncio.sleep(0.1)
        followed = await drain(engine.subscribe("s1", user_id=USER))
        await answering
        mode, held = followed[0]
        assert mode == "history" and [type(m).__name__ for m in held] == ["HumanMessage", "AIMessage"]  # before the answer
        assert await drain(engine.subscribe("s1", user_id=USER)) == []

    async with Engine.open(db, FakeModel(respond=lambda m: ai("x"), agent_delay=0.3)) as engine:
        sending = asyncio.create_task(drain(engine.send("s2", "go", user_id=USER)))
        await asyncio.sleep(0.1)
        assert "history" not in [mode for mode, _ in await drain(engine.subscribe("s2", user_id=USER))]  # a message starts its reply: nothing came before
        await sending


async def test_subscribing_without_a_run_yields_nothing(db):
    async with Engine.open(db, FakeModel(respond=lambda m: ai("x"))) as engine:
        assert await drain(engine.subscribe("s1", user_id=USER)) == []


async def start_and_stop_mid_subagents(db):
    """Leaving the Engine cancels its Runs, which is what a killed process leaves behind."""
    async with Engine.open(db, two_tasks_model(delay=5)) as engine:
        stream = engine.send("s1", "go", user_id=USER)
        async for mode, chunk in stream:
            if mode == "custom" and chunk["event"] == "task.started":
                break
        await stream.aclose()


async def test_an_interrupted_run_is_detected_and_can_be_resumed(db):
    await start_and_stop_mid_subagents(db)
    async with Engine.open(db, two_tasks_model()) as engine:
        assert await engine.interrupted("s1", user_id=USER)
        await drain(engine.resume("s1", user_id=USER))
        assert not await engine.interrupted("s1", user_id=USER)
        assert last_text(await engine.messages("s1", user_id=USER)) == "all done,done"
        # the Subagent restarted from scratch, so its transcript is not duplicated
        assert [type(m).__name__ for m in await engine.subagent_messages("s1", "t1", user_id=USER)] == ["HumanMessage", "AIMessage"]


async def test_sending_after_a_kill_abandons_the_interrupted_calls(db):
    await start_and_stop_mid_subagents(db)
    async with Engine.open(db, FakeModel(respond=lambda m: ai("hi"))) as engine:
        await drain(engine.send("s1", "hello", user_id=USER))
        results = [m for m in await engine.messages("s1", user_id=USER) if isinstance(m, ToolMessage)]
        assert [(m.status, m.content.startswith("Interrupted")) for m in results] == [("error", True)] * 2
        assert last_text(await engine.messages("s1", user_id=USER)) == "hi"
        assert not await engine.interrupted("s1", user_id=USER)


async def test_resuming_without_an_interrupted_run_is_rejected(db):
    async with Engine.open(db, FakeModel(respond=lambda m: ai("x"))) as engine:
        with pytest.raises(NothingToResume):
            await drain(engine.resume("s1", user_id=USER))


async def test_closing_the_engine_ends_every_subscriber(db):
    async with Engine.open(db, two_tasks_model(delay=5)) as engine:
        follower = asyncio.create_task(drain(engine.send("s1", "go", user_id=USER)))
        await asyncio.sleep(0.2)  # the Run is under way when the Engine closes
    await asyncio.wait_for(follower, timeout=2)


async def test_closing_the_engine_ends_subscribers_of_a_run_that_never_took_a_step(db):
    async with Engine.open(db, two_tasks_model(delay=5)) as engine:
        run = _Run(USER)
        run.task = asyncio.create_task(asyncio.sleep(3600))  # cancelled without ever reaching the Run's own `finish`
        engine._runs["s1"] = run
        follower = asyncio.create_task(drain(engine.subscribe("s1", user_id=USER)))
        await asyncio.sleep(0.1)
    await asyncio.wait_for(follower, timeout=2)


async def test_a_runaway_tool_loop_stops_at_the_step_limit(db):
    count = 0

    def respond(messages):
        nonlocal count
        count += 1
        return calls((f"c{count}", "add", {"a": 1, "b": 1}))

    async with Engine.open(db, FakeModel(respond=respond), max_steps=10) as engine:
        with pytest.raises(GraphRecursionError):
            await drain(engine.send("s1", "go", user_id=USER))
    assert count <= 10


async def test_a_runaway_subagent_stops_at_the_step_limit_and_the_run_continues(db):
    def respond(messages):
        if is_subagent(messages):
            return calls((f"w{len(messages)}", "add", {"a": 1, "b": 1}))
        if isinstance(messages[-1], ToolMessage):
            return ai(f"{messages[-1].status}:{messages[-1].content[:15]}")
        return calls(("t1", "Task", {"description": "x", "prompt": "p"}))

    async with Engine.open(db, FakeModel(respond=respond), max_steps=10) as engine:
        await drain(engine.send("s1", "go", user_id=USER))
        assert last_text(await engine.messages("s1", user_id=USER)) == "error:Subagent failed"


async def test_a_slow_subagent_times_out_into_an_error_tool_result(db):
    def respond(messages):
        if is_subagent(messages):
            return ai("late")
        if isinstance(messages[-1], ToolMessage):
            return ai(f"{messages[-1].status}:{messages[-1].content}")
        return calls(("t1", "Task", {"description": "x", "prompt": "p"}))

    model = FakeModel(respond=respond, subagent_delay=5)
    async with Engine.open(db, model, subagent_timeout=0.2) as engine:
        await drain(engine.send("s1", "go", user_id=USER))
        assert last_text(await engine.messages("s1", user_id=USER)) == "error:Subagent failed: TimeoutError"


async def test_a_stuck_run_times_out_and_releases_the_session(db):
    model = FakeModel(respond=lambda m: ai("x"), agent_delay=5)
    async with Engine.open(db, model, run_timeout=0.2) as engine:
        with pytest.raises(TimeoutError):
            await drain(engine.send("s1", "go", user_id=USER))
        with pytest.raises(TimeoutError):  # the session is free again: this fails by timing out, not with SessionBusy
            await drain(engine.send("s1", "again", user_id=USER))


async def test_a_failed_run_is_logged(db, caplog):
    def respond(messages):
        raise RuntimeError("model down")

    async with Engine.open(db, FakeModel(respond=respond)) as engine:
        with pytest.raises(RuntimeError):
            await drain(engine.send("s1", "go", user_id=USER))
    assert any("run failed" in r.getMessage() and r.exc_info for r in caplog.records)


async def test_a_failed_subagent_is_logged(db, caplog):
    def respond(messages):
        if is_subagent(messages):
            raise RuntimeError("boom")
        if isinstance(messages[-1], ToolMessage):
            return ai("handled")
        return calls(("t1", "Task", {"description": "x", "prompt": "p"}))

    async with Engine.open(db, FakeModel(respond=respond)) as engine:
        await drain(engine.send("s1", "go", user_id=USER))
    assert any("subagent t1 failed" in r.getMessage() and r.exc_info for r in caplog.records)


async def test_a_callers_mistake_is_not_logged_as_a_failed_run(db, caplog):
    async with Engine.open(db, form_model([])) as engine:
        await drain(engine.send("s1", "go", user_id=USER))
        with pytest.raises(InvalidAnswer):
            await drain(engine.reply("s1", {"city": 5}, user_id=USER))
    assert not any("run failed" in r.getMessage() for r in caplog.records)


async def test_another_user_cannot_touch_a_session(db):
    async with Engine.open(db, FakeModel(respond=lambda m: ai("hello"))) as engine:
        await drain(engine.send("s1", "hi", user_id=USER))
        for attempt in (
            drain(engine.send("s1", "hi", user_id="bob")),
            drain(engine.resume("s1", user_id="bob")),
            drain(engine.reply("s1", {}, user_id="bob")),
            drain(engine.cancel("s1", user_id="bob")),
            drain(engine.subscribe("s1", user_id="bob")),
            engine.messages("s1", user_id="bob"),
            engine.pending_form("s1", user_id="bob"),
            engine.interrupted("s1", user_id="bob"),
            engine.subagent_messages("s1", "t1", user_id="bob"),
        ):
            with pytest.raises(WrongUser):
                await attempt
        assert last_text(await engine.messages("s1", user_id=USER)) == "hello"


async def test_a_session_stays_with_its_user_after_a_restart(db):
    model = FakeModel(respond=lambda m: ai("hello"))
    async with Engine.open(db, model) as engine:
        await drain(engine.send("s1", "hi", user_id=USER))
    async with Engine.open(db, model) as engine:
        with pytest.raises(WrongUser):
            await engine.messages("s1", user_id="bob")
        assert last_text(await engine.messages("s1", user_id=USER)) == "hello"


@pytest.mark.parametrize("bad", ["", "a/b", "..", "a b", "x" * 65])
async def test_a_malformed_user_id_is_rejected(db, bad):
    async with Engine.open(db, FakeModel(respond=lambda m: ai("hello"))) as engine:
        with pytest.raises(InvalidUserId):
            await engine.messages("s1", user_id=bad)
        with pytest.raises(InvalidUserId):
            await drain(engine.send("s1", "hi", user_id=bad))


@pytest.mark.parametrize("bad", ["", "s1:c1", "a/b", "..", "a b", "x" * 65])
async def test_a_malformed_session_id_is_rejected(db, bad):
    async with Engine.open(db, FakeModel(respond=lambda m: ai("hello"))) as engine:
        with pytest.raises(InvalidSessionId):
            await engine.messages(bad, user_id=USER)
        with pytest.raises(InvalidSessionId):
            await drain(engine.send(bad, "hi", user_id=USER))


async def test_another_user_cannot_reach_a_subagent_thread_through_a_session_id(db):
    def respond(messages):
        if is_subagent(messages):
            return ai("sub done")
        if isinstance(messages[-1], ToolMessage):
            return ai("done")
        return calls(("c1", "Task", {"description": "x", "prompt": "p"}))

    async with Engine.open(db, FakeModel(respond=respond)) as engine:
        await drain(engine.send("s1", "go", user_id=USER))
        assert (await engine.subagent_messages("s1", "c1", user_id=USER))[-1].text == "sub done"
        with pytest.raises(InvalidSessionId):
            await engine.messages("s1:c1", user_id="bob")


async def test_a_wrong_user_is_not_logged_as_a_failed_run(db, caplog):
    async with Engine.open(db, FakeModel(respond=lambda m: ai("hello"))) as engine:
        await drain(engine.send("s1", "hi", user_id=USER))
        with pytest.raises(WrongUser):
            await drain(engine.send("s1", "hi", user_id="bob"))
    assert not any("run failed" in r.getMessage() for r in caplog.records)


async def test_another_user_gets_wrong_user_not_busy_while_the_first_run_is_starting(db, monkeypatch):
    async with Engine.open(db, FakeModel(respond=lambda m: ai("hello"))) as engine:

        async def slow(user_id):
            await asyncio.sleep(0.5)
            return Toolset(TOOLS)

        # Loading the tools happens before the Session has any checkpoint, so nothing in the database names its owner yet.
        monkeypatch.setattr(engine._catalog, "toolset", slow)
        first = asyncio.create_task(drain(engine.send("s1", "hi", user_id=USER)))
        await asyncio.sleep(0.1)
        for attempt in (
            drain(engine.send("s1", "hi", user_id="bob")),
            drain(engine.subscribe("s1", user_id="bob")),
            engine.messages("s1", user_id="bob"),
        ):
            with pytest.raises(WrongUser):
                await attempt
        with pytest.raises(SessionBusy):
            await drain(engine.send("s1", "again", user_id=USER))
        await first


def hanging_toolset():
    async def hang():
        await asyncio.sleep(5)

    return Toolset([*TOOLS, StructuredTool.from_function(coroutine=hang, name="hang", description="never returns")])


async def test_a_tool_that_hangs_does_not_hold_the_run(db, monkeypatch):
    def respond(messages):
        if isinstance(messages[-1], ToolMessage):
            return ai(f"{messages[-1].status}:{messages[-1].content}")
        return calls(("c1", "hang", {}))

    async with Engine.open(db, FakeModel(respond=respond), tool_timeout=0.2) as engine:

        async def toolset(user_id):
            return hanging_toolset()

        monkeypatch.setattr(engine._catalog, "toolset", toolset)
        await drain(engine.send("s1", "go", user_id=USER))
        assert last_text(await engine.messages("s1", user_id=USER)) == "error:Tool failed: TimeoutError"


async def test_a_tool_that_hangs_does_not_hold_a_subagent(db, monkeypatch):
    def respond(messages):
        if is_subagent(messages):
            if isinstance(messages[-1], ToolMessage):
                return ai(f"sub:{messages[-1].status}")
            return calls(("s1", "hang", {}))
        if isinstance(messages[-1], ToolMessage):
            return ai(messages[-1].content)
        return calls(("t1", "Task", {"description": "x", "prompt": "p"}))

    async with Engine.open(db, FakeModel(respond=respond), tool_timeout=0.2) as engine:

        async def toolset(user_id):
            return hanging_toolset()

        monkeypatch.setattr(engine._catalog, "toolset", toolset)
        await drain(engine.send("s1", "go", user_id=USER))
        assert last_text(await engine.messages("s1", user_id=USER)) == "sub:error"


async def test_a_run_speaks_for_the_user_message_it_answers(db):
    async with Engine.open(db, FakeModel(respond=lambda m: ai("hello"))) as engine:
        items = await drain(engine.send("s1", "hi", user_id=USER, message_id="u1"))
        human = next(m for mode, m in items if mode == "updates" and "guard" in m)["guard"]["messages"][0]
        assert human.id == "u1"
        assert await engine.anchor("s1", user_id=USER) == "u1"


async def test_a_later_run_speaks_for_the_latest_user_message(db):
    async with Engine.open(db, FakeModel(respond=lambda m: ai("hello"))) as engine:
        await drain(engine.send("s1", "hi", user_id=USER, message_id="u1"))
        await drain(engine.send("s1", "more", user_id=USER, message_id="u2"))
        assert await engine.anchor("s1", user_id=USER) == "u2"


async def test_a_session_without_a_user_message_has_no_anchor(db):
    async with Engine.open(db, FakeModel(respond=lambda m: ai("hello"))) as engine:
        session = await engine.create_session(user_id=USER)
        assert await engine.anchor(session, user_id=USER) is None
