import asyncio

import pytest
from langchain_core.messages import HumanMessage, ToolMessage
from langgraph.errors import GraphRecursionError

from fakes import FakeModel, ai, calls, is_subagent
from lgagent.engine import Engine, FormPending, NoPendingForm, NothingToResume, SessionBusy
from lgagent.forms import InvalidAnswer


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
        await drain(engine.send("s1", "hi"))
        assert last_text(await engine.messages("s1")) == "hello"


async def test_runs_a_plain_tool_and_continues(db):
    def respond(messages):
        if isinstance(messages[-1], ToolMessage):
            return ai(f"sum={messages[-1].content}")
        return calls(("c1", "add", {"a": 2, "b": 3}))

    async with Engine.open(db, FakeModel(respond=respond)) as engine:
        await drain(engine.send("s1", "2+3?"))
        assert last_text(await engine.messages("s1")) == "sum=5"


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
        items = await drain(engine.send("s1", "go"))
        assert last_text(await engine.messages("s1")) == "all done:alpha,done:beta"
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
        await drain(engine.send("s1", "go"))
        assert last_text(await engine.messages("s1")) == "error:Subagent failed: boom"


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


async def test_subagent_progress_is_streamed_per_id(db):
    async with Engine.open(db, progress_model()) as engine:
        items = await drain(engine.send("s1", "go"))
    t1 = by_id(items, "t1")
    assert [(c["event"], c.get("text") or c.get("content") or c.get("name")) for c in t1] == [
        ("task.started", None),
        ("task.tool_call", "add"),
        ("task.tool_result", "3"),
        ("task.delta", "sum=3"),
        ("task.finished", None),
    ]
    assert [c["event"] for c in by_id(items, "t2")] == ["task.started", "task.delta", "task.finished"]


async def test_a_subagent_transcript_can_be_replayed_by_id_after_a_restart(db):
    async with Engine.open(db, progress_model()) as engine:
        await drain(engine.send("s1", "go"))
    async with Engine.open(db, progress_model()) as engine:
        transcript = await engine.subagent_messages("s1", "t1")
        assert [type(m).__name__ for m in transcript] == ["HumanMessage", "AIMessage", "ToolMessage", "AIMessage"]
        assert last_text(transcript) == "sum=3"
        assert last_text(await engine.subagent_messages("s1", "t2")) == "plain done"
        assert await engine.subagent_messages("s1", "nope") == []
        # a Subagent's messages never leak into the parent Session
        assert all(not isinstance(m, HumanMessage) or m.content == "go" for m in await engine.messages("s1"))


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
        items = await drain(engine.send("s1", "plan a trip"))
        assert any(mode == "updates" and "__interrupt__" in chunk for mode, chunk in items)
        form = await engine.pending_form("s1")
        assert form["form_id"] == "f1" and form["fields"][0]["key"] == "city"
        await drain(engine.reply("s1", {"city": "Paris"}))
        assert await engine.pending_form("s1") is None
        assert seen == [("success", '{"city": "Paris"}')]
        assert last_text(await engine.messages("s1")) == "thanks"


async def test_an_invalid_answer_is_rejected_and_the_form_stays_pending(db):
    async with Engine.open(db, form_model([])) as engine:
        await drain(engine.send("s1", "go"))
        with pytest.raises(InvalidAnswer):
            await drain(engine.reply("s1", {"city": 5}))
        assert await engine.pending_form("s1") is not None


async def test_cancelling_a_form_becomes_an_error_tool_result(db):
    seen: list = []
    async with Engine.open(db, form_model(seen)) as engine:
        await drain(engine.send("s1", "go"))
        await drain(engine.cancel("s1", "no thanks"))
        assert seen == [("error", "User cancelled this question: no thanks")]
        assert await engine.pending_form("s1") is None


async def test_a_pending_form_survives_a_restart(db):
    async with Engine.open(db, form_model([])) as engine:
        await drain(engine.send("s1", "go"))
    seen: list = []
    async with Engine.open(db, form_model(seen)) as engine:
        assert (await engine.pending_form("s1"))["form_id"] == "f1"
        await drain(engine.reply("s1", {"city": "Rome"}))
        assert seen == [("success", '{"city": "Rome"}')]


async def test_sending_while_a_form_is_pending_is_rejected(db):
    async with Engine.open(db, form_model([])) as engine:
        await drain(engine.send("s1", "go"))
        with pytest.raises(FormPending):
            await drain(engine.send("s1", "again"))


async def test_replying_without_a_pending_form_is_rejected(db):
    async with Engine.open(db, FakeModel(respond=lambda m: ai("x"))) as engine:
        with pytest.raises(NoPendingForm):
            await drain(engine.reply("s1", {}))


async def test_a_session_has_one_run_at_a_time(db):
    async with Engine.open(db, FakeModel(respond=lambda m: ai("x"))) as engine:
        first = engine.send("s1", "a")
        await first.__anext__()  # the Run is now in flight
        with pytest.raises(SessionBusy):
            await drain(engine.send("s1", "b"))
        await drain(first)
        await drain(engine.send("s1", "c"))  # the lock is released once the Run ends


async def test_the_messages_stream_carries_only_the_agent_reply(db):
    async with Engine.open(db, progress_model()) as engine:
        items = await drain(engine.send("s1", "go"))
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
        stream = engine.send("s1", "go")
        async for mode, chunk in stream:
            if mode == "custom" and chunk["event"] == "task.started":
                break
        await stream.aclose()
        items = await drain(engine.subscribe("s1"))  # a new subscriber follows the same Run from its start
        assert [c["event"] for m, c in items if m == "custom"].count("task.started") == 2
        assert last_text(await engine.messages("s1")) == "all done,done"


async def test_subscribing_without_a_run_yields_nothing(db):
    async with Engine.open(db, FakeModel(respond=lambda m: ai("x"))) as engine:
        assert await drain(engine.subscribe("s1")) == []


async def start_and_stop_mid_subagents(db):
    """Leaving the Engine cancels its Runs, which is what a killed process leaves behind."""
    async with Engine.open(db, two_tasks_model(delay=5)) as engine:
        stream = engine.send("s1", "go")
        async for mode, chunk in stream:
            if mode == "custom" and chunk["event"] == "task.started":
                break
        await stream.aclose()


async def test_an_interrupted_run_is_detected_and_can_be_resumed(db):
    await start_and_stop_mid_subagents(db)
    async with Engine.open(db, two_tasks_model()) as engine:
        assert await engine.interrupted("s1")
        await drain(engine.resume("s1"))
        assert not await engine.interrupted("s1")
        assert last_text(await engine.messages("s1")) == "all done,done"
        # the Subagent restarted from scratch, so its transcript is not duplicated
        assert [type(m).__name__ for m in await engine.subagent_messages("s1", "t1")] == ["HumanMessage", "AIMessage"]


async def test_sending_after_a_kill_abandons_the_interrupted_calls(db):
    await start_and_stop_mid_subagents(db)
    async with Engine.open(db, FakeModel(respond=lambda m: ai("hi"))) as engine:
        await drain(engine.send("s1", "hello"))
        results = [m for m in await engine.messages("s1") if isinstance(m, ToolMessage)]
        assert [(m.status, m.content.startswith("Interrupted")) for m in results] == [("error", True)] * 2
        assert last_text(await engine.messages("s1")) == "hi"
        assert not await engine.interrupted("s1")


async def test_resuming_without_an_interrupted_run_is_rejected(db):
    async with Engine.open(db, FakeModel(respond=lambda m: ai("x"))) as engine:
        with pytest.raises(NothingToResume):
            await drain(engine.resume("s1"))


async def test_closing_the_engine_ends_every_subscriber(db):
    async with Engine.open(db, two_tasks_model(delay=5)) as engine:
        follower = asyncio.create_task(drain(engine.send("s1", "go")))
        await asyncio.sleep(0)  # the Run's task is created but has not taken its first step when the Engine closes
    await asyncio.wait_for(follower, timeout=2)


async def test_a_runaway_tool_loop_stops_at_the_step_limit(db):
    count = 0

    def respond(messages):
        nonlocal count
        count += 1
        return calls((f"c{count}", "add", {"a": 1, "b": 1}))

    async with Engine.open(db, FakeModel(respond=respond), max_steps=10) as engine:
        with pytest.raises(GraphRecursionError):
            await drain(engine.send("s1", "go"))
    assert count <= 10


async def test_a_runaway_subagent_stops_at_the_step_limit_and_the_run_continues(db):
    def respond(messages):
        if is_subagent(messages):
            return calls((f"w{len(messages)}", "add", {"a": 1, "b": 1}))
        if isinstance(messages[-1], ToolMessage):
            return ai(f"{messages[-1].status}:{messages[-1].content[:15]}")
        return calls(("t1", "Task", {"description": "x", "prompt": "p"}))

    async with Engine.open(db, FakeModel(respond=respond), max_steps=10) as engine:
        await drain(engine.send("s1", "go"))
        assert last_text(await engine.messages("s1")) == "error:Subagent failed"


async def test_a_slow_subagent_times_out_into_an_error_tool_result(db):
    def respond(messages):
        if is_subagent(messages):
            return ai("late")
        if isinstance(messages[-1], ToolMessage):
            return ai(f"{messages[-1].status}:{messages[-1].content}")
        return calls(("t1", "Task", {"description": "x", "prompt": "p"}))

    model = FakeModel(respond=respond, subagent_delay=5)
    async with Engine.open(db, model, subagent_timeout=0.2) as engine:
        await drain(engine.send("s1", "go"))
        assert last_text(await engine.messages("s1")) == "error:Subagent failed: TimeoutError"


async def test_a_stuck_run_times_out_and_releases_the_session(db):
    model = FakeModel(respond=lambda m: ai("x"), agent_delay=5)
    async with Engine.open(db, model, run_timeout=0.2) as engine:
        with pytest.raises(TimeoutError):
            await drain(engine.send("s1", "go"))
        with pytest.raises(TimeoutError):  # the session is free again: this fails by timing out, not with SessionBusy
            await drain(engine.send("s1", "again"))


async def test_a_failed_run_is_logged(db, caplog):
    def respond(messages):
        raise RuntimeError("model down")

    async with Engine.open(db, FakeModel(respond=respond)) as engine:
        with pytest.raises(RuntimeError):
            await drain(engine.send("s1", "go"))
    assert any("run failed" in r.getMessage() and r.exc_info for r in caplog.records)


async def test_a_failed_subagent_is_logged(db, caplog):
    def respond(messages):
        if is_subagent(messages):
            raise RuntimeError("boom")
        if isinstance(messages[-1], ToolMessage):
            return ai("handled")
        return calls(("t1", "Task", {"description": "x", "prompt": "p"}))

    async with Engine.open(db, FakeModel(respond=respond)) as engine:
        await drain(engine.send("s1", "go"))
    assert any("subagent t1 failed" in r.getMessage() and r.exc_info for r in caplog.records)


async def test_a_callers_mistake_is_not_logged_as_a_failed_run(db, caplog):
    async with Engine.open(db, form_model([])) as engine:
        await drain(engine.send("s1", "go"))
        with pytest.raises(InvalidAnswer):
            await drain(engine.reply("s1", {"city": 5}))
    assert not any("run failed" in r.getMessage() for r in caplog.records)
