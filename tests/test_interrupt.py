import asyncio

import pytest
from langchain_core.messages import ToolMessage

from fakes import FakeModel, Staggered, ai, calls, is_subagent, three_subagents
from lgagent.engine import Engine, InvalidSessionId, RunInterrupted, WrongUser

USER = "alice"


@pytest.fixture
def db(tmp_path):
    return str(tmp_path / "sessions.db")


async def drain(stream):
    return [item async for item in stream]


def slow(delay=5.0):
    return FakeModel(respond=lambda m: ai("late"), agent_delay=delay)


def with_a_subagent(**delays):
    def respond(messages):
        if is_subagent(messages):
            return ai("sub done")
        if isinstance(messages[-1], ToolMessage):
            return ai("all done")
        return calls(("t1", "Task", {"description": "x", "prompt": "p"}))

    return FakeModel(respond=respond, **delays)


async def test_interrupting_ends_the_run_and_tells_its_subscribers(db):
    async with Engine.open(db, slow()) as engine:
        sender = asyncio.create_task(drain(engine.send("s1", "go", user_id=USER)))
        await asyncio.sleep(0.2)
        follower = asyncio.create_task(drain(engine.subscribe("s1", user_id=USER)))
        await asyncio.sleep(0.1)
        assert await engine.interrupt("s1", user_id=USER) is True
        for watcher in (sender, follower):
            with pytest.raises(RunInterrupted):
                await watcher
        assert "s1" not in engine._runs


async def collect(stream):
    """What a subscriber saw before the stream ended, including when it ended with the interrupt."""
    items = []
    try:
        async for item in stream:
            items.append(item)
    except RunInterrupted:
        pass
    return items


def lifecycle(items):
    return [(c["event"], c["id"]) for m, c in items if m == "custom" and c["event"] in ("task.started", "task.finished", "task.stopped")]


async def test_interrupting_stops_the_subagents_that_are_still_working_and_says_so(db):
    async with Engine.open(db, three_subagents()) as engine:
        sender = asyncio.create_task(collect(engine.send("s1", "go", user_id=USER)))
        await asyncio.sleep(0.5)
        follower = asyncio.create_task(collect(engine.subscribe("s1", user_id=USER)))
        await asyncio.sleep(0.1)
        await engine.interrupt("s1", user_id=USER)
        for items in await asyncio.gather(sender, follower):
            events = lifecycle(items)
            assert sorted(e for e in events if e[0] == "task.stopped") == [("task.stopped", "t2"), ("task.stopped", "t3")]
            assert ("task.finished", "t1") in events and ("task.stopped", "t1") not in events
            # each stop comes after its start, and a Subagent is stopped once
            for subagent in ("t2", "t3"):
                assert events.index(("task.started", subagent)) < events.index(("task.stopped", subagent))


async def test_an_interrupt_with_no_subagent_working_publishes_no_task_event(db):
    async with Engine.open(db, slow()) as engine:
        sender = asyncio.create_task(collect(engine.send("s1", "go", user_id=USER)))
        await asyncio.sleep(0.2)
        await engine.interrupt("s1", user_id=USER)
        assert lifecycle(await sender) == []


async def test_a_resumed_run_still_finishes_what_an_interrupt_stopped(db):
    async with Engine.open(db, three_subagents()) as engine:
        sender = asyncio.create_task(collect(engine.send("s1", "go", user_id=USER)))
        await asyncio.sleep(0.5)
        await engine.interrupt("s1", user_id=USER)
        await sender
    quick = Staggered(respond=lambda m: ai("sub done") if is_subagent(m) else ai("all done"))
    async with Engine.open(db, quick) as engine:
        assert await engine.interrupted("s1", user_id=USER)
        await drain(engine.resume("s1", user_id=USER))
        assert (await engine.messages("s1", user_id=USER))[-1].text == "all done"


async def test_interrupting_without_a_run_does_nothing(db):
    async with Engine.open(db, slow(0)) as engine:
        assert await engine.interrupt("s1", user_id=USER) is False
        await drain(engine.send("s1", "hi", user_id=USER))
        assert await engine.interrupt("s1", user_id=USER) is False


async def test_a_session_is_free_again_right_after_an_interrupt(db):
    model = slow()
    async with Engine.open(db, model) as engine:
        sender = asyncio.create_task(drain(engine.send("s1", "go", user_id=USER)))
        await asyncio.sleep(0.2)
        await engine.interrupt("s1", user_id=USER)
        await asyncio.gather(sender, return_exceptions=True)
        model.agent_delay = 0
        await drain(engine.send("s1", "again", user_id=USER))
        assert (await engine.messages("s1", user_id=USER))[-1].text == "late"


async def test_only_the_owner_can_interrupt_and_the_ids_are_checked(db):
    async with Engine.open(db, slow()) as engine:
        sender = asyncio.create_task(drain(engine.send("s1", "go", user_id=USER)))
        await asyncio.sleep(0.2)
        with pytest.raises(WrongUser):
            await engine.interrupt("s1", user_id="bob")
        with pytest.raises(InvalidSessionId):
            await engine.interrupt("s1:t1", user_id=USER)
        assert "s1" in engine._runs  # the stranger did not stop it
        await engine.interrupt("s1", user_id=USER)
        await asyncio.gather(sender, return_exceptions=True)


async def test_an_interrupt_is_not_logged_as_a_failed_run(db, caplog):
    async with Engine.open(db, slow()) as engine:
        sender = asyncio.create_task(drain(engine.send("s1", "go", user_id=USER)))
        await asyncio.sleep(0.2)
        await engine.interrupt("s1", user_id=USER)
        await asyncio.gather(sender, return_exceptions=True)
    assert not any("run failed" in r.getMessage() for r in caplog.records)


async def test_an_interrupted_run_that_was_working_can_be_resumed(db):
    async with Engine.open(db, with_a_subagent(subagent_delay=5)) as engine:
        sender = asyncio.create_task(drain(engine.send("s1", "go", user_id=USER)))
        await asyncio.sleep(0.5)
        await engine.interrupt("s1", user_id=USER)
        await asyncio.gather(sender, return_exceptions=True)
        assert await engine.interrupted("s1", user_id=USER)
    async with Engine.open(db, with_a_subagent()) as engine:
        await drain(engine.resume("s1", user_id=USER))
        assert (await engine.messages("s1", user_id=USER))[-1].text == "all done"


async def test_a_new_message_abandons_what_an_interrupt_left_unfinished(db):
    async with Engine.open(db, with_a_subagent(subagent_delay=5)) as engine:
        sender = asyncio.create_task(drain(engine.send("s1", "go", user_id=USER)))
        await asyncio.sleep(0.5)
        await engine.interrupt("s1", user_id=USER)
        await asyncio.gather(sender, return_exceptions=True)
    async with Engine.open(db, FakeModel(respond=lambda m: ai("fine"))) as engine:
        await drain(engine.send("s1", "never mind", user_id=USER))
        notes = [m for m in await engine.messages("s1", user_id=USER) if isinstance(m, ToolMessage)]
        assert [(m.status, m.content) for m in notes] == [("error", "Interrupted before it finished; the result is unknown.")]
        assert not await engine.interrupted("s1", user_id=USER)


async def test_an_interrupt_before_the_run_took_its_first_step_still_frees_the_session(db, monkeypatch):
    async with Engine.open(db, slow()) as engine:
        sender = asyncio.create_task(drain(engine.send("s1", "go", user_id=USER)))
        while "s1" not in engine._runs:
            await asyncio.sleep(0)

        async def at_once(*args, **kwargs):
            return None

        # Nothing may happen between the Run being registered and the interrupt, or its task would have started.
        monkeypatch.setattr(engine, "_check_user", at_once)
        assert await engine.interrupt("s1", user_id=USER) is True
        with pytest.raises(RunInterrupted):
            await asyncio.wait_for(sender, 2)
        assert "s1" not in engine._runs
