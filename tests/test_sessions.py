import asyncio
import itertools

import pytest

from fakes import FakeModel, ai
from lgagent import sessions as sessions_module
from lgagent.engine import Engine, InvalidSessionId, InvalidUserId, SessionBusy, WrongUser
from lgagent.sessions import InvalidCursor

USER = "alice"


@pytest.fixture
def db(tmp_path):
    return str(tmp_path / "sessions.db")


@pytest.fixture
def clock(monkeypatch):
    """A clock that moves one second per reading, so the order of activity is never a tie."""
    ticks = itertools.count(1000)
    monkeypatch.setattr(sessions_module, "_now", lambda: float(next(ticks)))


def hello():
    return FakeModel(respond=lambda m: ai("hello"))


async def drain(stream):
    return [item async for item in stream]


async def say(engine, session, text="hi", user=USER):
    await drain(engine.send(session, text, user_id=user))


async def listed(engine, user=USER, **kwargs):
    return [s.id for s in (await engine.list_sessions(user_id=user, **kwargs)).sessions]


async def test_a_created_session_is_empty_and_belongs_to_its_user(db):
    async with Engine.open(db, hello()) as engine:
        first, second = await engine.create_session(user_id=USER), await engine.create_session(user_id=USER)
        assert first != second
        assert await engine.messages(first, user_id=USER) == []
        with pytest.raises(WrongUser):
            await engine.messages(first, user_id="bob")


async def test_another_user_cannot_take_a_created_session_by_sending_first(db):
    async with Engine.open(db, hello()) as engine:
        session = await engine.create_session(user_id=USER)
        with pytest.raises(WrongUser):
            await drain(engine.send(session, "mine now", user_id="bob"))
        await say(engine, session)
        assert (await engine.messages(session, user_id=USER))[-1].text == "hello"


async def test_two_users_sending_to_a_new_session_at_once_leave_one_winner(db):
    async with Engine.open(db, FakeModel(respond=lambda m: ai("x"), agent_delay=0.2)) as engine:
        results = await asyncio.gather(
            drain(engine.send("s1", "a", user_id="alice")), drain(engine.send("s1", "b", user_id="bob")), return_exceptions=True
        )
        assert sorted(type(r).__name__ for r in results) == ["WrongUser", "list"]


async def test_sending_registers_the_session_and_titles_it_from_the_first_message(db, clock):
    async with Engine.open(db, hello()) as engine:
        await say(engine, "s1", "  plan   a trip\nto Paris  ")
        await say(engine, "s1", "and then something else")
        [info] = (await engine.list_sessions(user_id=USER)).sessions
        assert (info.id, info.title) == ("s1", "plan a trip to Paris")


async def test_a_title_is_cut_at_eighty_characters(db):
    async with Engine.open(db, hello()) as engine:
        await say(engine, "s1", "x" * 200)
        assert (await engine.list_sessions(user_id=USER)).sessions[0].title == "x" * 80


async def test_a_created_session_gets_its_title_from_the_first_message(db):
    async with Engine.open(db, hello()) as engine:
        session = await engine.create_session(user_id=USER)
        assert (await engine.list_sessions(user_id=USER)).sessions[0].title == ""
        await say(engine, session, "hello there")
        assert (await engine.list_sessions(user_id=USER)).sessions[0].title == "hello there"


async def test_the_list_is_newest_activity_first_and_only_the_users_own(db, clock):
    async with Engine.open(db, hello()) as engine:
        await say(engine, "s1")
        await say(engine, "s2")
        await say(engine, "other", user="bob")
        assert await listed(engine) == ["s2", "s1"]
        await say(engine, "s1", "again")
        assert await listed(engine) == ["s1", "s2"]
        assert await listed(engine, user="bob") == ["other"]
        assert await listed(engine, user="nobody") == []


async def test_a_run_that_ends_moves_its_session_to_the_top(db, clock):
    model = FakeModel(respond=lambda m: ai("x"), agent_delay=0.4)
    async with Engine.open(db, model) as engine:
        first = asyncio.create_task(say(engine, "s1"))
        await asyncio.sleep(0.1)
        model.agent_delay = 0  # the second Run finishes while the first is still going
        await say(engine, "s2")
        assert await listed(engine) == ["s2", "s1"]
        await first
        assert await listed(engine) == ["s1", "s2"]


async def test_pages_follow_a_cursor_without_repeats_or_gaps(db, clock):
    async with Engine.open(db, hello()) as engine:
        for n in range(5):
            await say(engine, f"s{n}")
        seen, cursor = [], None
        while True:
            page = await engine.list_sessions(user_id=USER, limit=2, cursor=cursor)
            assert len(page.sessions) <= 2
            seen += [s.id for s in page.sessions]
            cursor = page.next_cursor
            if cursor is None:
                break
        assert seen == ["s4", "s3", "s2", "s1", "s0"]


@pytest.mark.parametrize("cursor", ["!!!", "bm90LWEtY3Vyc29y", "", "YWJjfHg="])
async def test_a_bad_cursor_is_refused(db, cursor):
    async with Engine.open(db, hello()) as engine:
        with pytest.raises(InvalidCursor):
            await engine.list_sessions(user_id=USER, cursor=cursor)


async def test_the_list_marks_the_session_that_is_running(db):
    async with Engine.open(db, FakeModel(respond=lambda m: ai("x"), agent_delay=0.3)) as engine:
        running = asyncio.create_task(say(engine, "s1"))
        await asyncio.sleep(0.1)
        assert [s.running for s in (await engine.list_sessions(user_id=USER)).sessions] == [True]
        await running
        assert [s.running for s in (await engine.list_sessions(user_id=USER)).sessions] == [False]


async def test_sessions_from_before_the_registry_are_found_again(db):
    async with Engine.open(db, hello()) as engine:
        await say(engine, "old", "an old question")
        await engine._sessions.delete("old")  # what a database from before the registry looks like
        assert await listed(engine) == []
    async with Engine.open(db, hello()) as engine:
        [info] = (await engine.list_sessions(user_id=USER)).sessions
        assert (info.id, info.title) == ("old", "an old question")
        assert await listed(engine, user="bob") == []
        with pytest.raises(WrongUser):
            await engine.messages("old", user_id="bob")


async def test_backfill_skips_subagent_threads(db):
    from fakes import calls, is_subagent
    from langchain_core.messages import ToolMessage

    def respond(messages):
        if is_subagent(messages):
            return ai("sub done")
        return ai("done") if isinstance(messages[-1], ToolMessage) else calls(("t1", "Task", {"description": "x", "prompt": "p"}))

    async with Engine.open(db, FakeModel(respond=respond)) as engine:
        await say(engine, "s1")
        await engine._sessions.delete("s1")
    async with Engine.open(db, hello()) as engine:
        assert await listed(engine) == ["s1"]


async def test_one_session_that_cannot_be_read_does_not_stop_the_engine_from_opening(db, caplog):
    async with Engine.open(db, hello()) as engine:
        await say(engine, "good", "fine")
        await say(engine, "bad", "broken")
        await engine._sessions.delete("good")
        await engine._sessions.delete("bad")
        await engine._saver.conn.execute("UPDATE checkpoints SET checkpoint = ? WHERE thread_id = 'bad'", (b"garbage",))
        await engine._saver.conn.commit()
    async with Engine.open(db, hello()) as engine:
        assert await listed(engine) == ["good"]
    assert any("could not register session bad" in r.getMessage() for r in caplog.records)


async def test_a_session_is_owned_only_by_the_user_it_was_registered_for(db):
    async with Engine.open(db, hello()) as engine:
        await say(engine, "s1")
        created = await engine.create_session(user_id=USER)
        assert await engine.owns("s1", user_id=USER) and await engine.owns(created, user_id=USER)
        assert not await engine.owns("s1", user_id="bob")
        assert not await engine.owns("unknown", user_id=USER)
        await engine._sessions.delete("s1")  # a conversation nobody is recorded as owning
        assert not await engine.owns("s1", user_id=USER)


async def test_owns_still_refuses_malformed_ids(db):
    async with Engine.open(db, hello()) as engine:
        with pytest.raises(InvalidSessionId):
            await engine.owns("s1:t1", user_id=USER)
        with pytest.raises(InvalidUserId):
            await engine.owns("s1", user_id="a/b")
