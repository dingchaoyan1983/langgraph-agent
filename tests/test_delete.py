import asyncio

import pytest
from langchain_core.messages import ToolMessage

from fakes import FakeModel, ai, calls, is_subagent
from lgagent.engine import Engine, InvalidSessionId, SessionBusy, SessionNotFound, WrongUser

USER = "alice"
FORM_ARGS = {"fields": [{"key": "city", "type": "string", "label": "City"}]}


@pytest.fixture
def db(tmp_path):
    return str(tmp_path / "sessions.db")


async def drain(stream):
    return [item async for item in stream]


def with_a_subagent():
    def respond(messages):
        if is_subagent(messages):
            return ai("sub done")
        if isinstance(messages[-1], ToolMessage):
            return ai("all done")
        return calls(("t1", "Task", {"description": "x", "prompt": "p"}))

    return FakeModel(respond=respond)


async def threads(engine):
    cursor = await engine._saver.conn.execute("SELECT DISTINCT thread_id FROM checkpoints")
    return sorted(row[0] for row in await cursor.fetchall())


async def listed(engine, user=USER):
    return [s.id for s in (await engine.list_sessions(user_id=user)).sessions]


async def test_deleting_removes_the_conversation_its_subagents_and_the_listing(db):
    async with Engine.open(db, with_a_subagent()) as engine:
        await drain(engine.send("s1", "go", user_id=USER))
        assert await threads(engine) == ["s1", "s1:t1"]
        await engine.delete_session("s1", user_id=USER)
        assert await threads(engine) == []
        assert await listed(engine) == []
        assert await engine.messages("s1", user_id=USER) == []
        assert await engine.subagent_messages("s1", "t1", user_id=USER) == []


async def test_deleting_one_session_leaves_the_others_alone_even_with_similar_ids(db):
    async with Engine.open(db, with_a_subagent()) as engine:
        for session in ("s1", "s10", "s1_"):
            await drain(engine.send(session, "go", user_id=USER))
        await engine.delete_session("s1", user_id=USER)
        assert await threads(engine) == sorted(["s1_", "s1_:t1", "s10", "s10:t1"])
        assert sorted(await listed(engine)) == ["s10", "s1_"]


async def test_a_session_with_a_pending_form_can_be_deleted(db):
    model = FakeModel(respond=lambda m: calls(("f1", "AskForm", FORM_ARGS)))
    async with Engine.open(db, model) as engine:
        await drain(engine.send("s1", "go", user_id=USER))
        assert await engine.pending_form("s1", user_id=USER) is not None
        await engine.delete_session("s1", user_id=USER)
        assert await engine.pending_form("s1", user_id=USER) is None


async def test_a_created_session_that_was_never_used_can_be_deleted(db):
    async with Engine.open(db, with_a_subagent()) as engine:
        session = await engine.create_session(user_id=USER)
        await engine.delete_session(session, user_id=USER)
        assert await listed(engine) == []


async def test_a_session_with_a_run_in_flight_is_not_deleted(db):
    async with Engine.open(db, FakeModel(respond=lambda m: ai("x"), agent_delay=0.4)) as engine:
        sender = asyncio.create_task(drain(engine.send("s1", "go", user_id=USER)))
        await asyncio.sleep(0.15)
        with pytest.raises(SessionBusy):
            await engine.delete_session("s1", user_id=USER)
        await sender
        assert await listed(engine) == ["s1"]
        assert (await engine.messages("s1", user_id=USER))[-1].text == "x"


async def test_a_message_sent_while_the_deletion_is_under_way_is_refused(db, monkeypatch):
    async with Engine.open(db, FakeModel(respond=lambda m: ai("x"))) as engine:
        await drain(engine.send("s1", "go", user_id=USER))
        real = engine._saver.adelete_thread

        async def slowly(thread_id):
            await asyncio.sleep(0.3)
            await real(thread_id)

        monkeypatch.setattr(engine._saver, "adelete_thread", slowly)
        deleting = asyncio.create_task(engine.delete_session("s1", user_id=USER))
        await asyncio.sleep(0.1)
        with pytest.raises(SessionBusy):
            await drain(engine.send("s1", "too late", user_id=USER))
        await deleting
        assert await threads(engine) == []


async def test_deleting_what_does_not_exist_or_belongs_to_someone_else_changes_nothing(db):
    async with Engine.open(db, with_a_subagent()) as engine:
        await drain(engine.send("s1", "go", user_id=USER))
        with pytest.raises(SessionNotFound):
            await engine.delete_session("nope", user_id=USER)
        with pytest.raises(WrongUser):
            await engine.delete_session("s1", user_id="bob")
        with pytest.raises(InvalidSessionId):
            await engine.delete_session("s1:t1", user_id=USER)
        assert await threads(engine) == ["s1", "s1:t1"]


async def test_a_deleted_id_is_free_for_anyone(db):
    async with Engine.open(db, with_a_subagent()) as engine:
        await drain(engine.send("s1", "go", user_id=USER))
        await engine.delete_session("s1", user_id=USER)
        await drain(engine.send("s1", "mine", user_id="bob"))
        assert await listed(engine, "bob") == ["s1"]
        assert await listed(engine) == []
