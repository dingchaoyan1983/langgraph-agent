import asyncio

import pytest

from fakes import FakeModel, ai, calls, prompt_text, summarizing, three_subagents
from lgagent.attachments import Attachment
from lgagent.compaction import SUMMARY_PROMPT, is_summary
from lgagent.engine import CannotCompact, CompactionFailed, Engine, FormPending, RunInterrupted, SessionBusy, WrongUser

USER = "alice"
FORM_ARGS = {"fields": [{"key": "city", "type": "string", "label": "City"}]}


@pytest.fixture
def db(tmp_path):
    return str(tmp_path / "sessions.db")


async def drain(stream):
    return [item async for item in stream]


async def collect(stream):
    items = []
    try:
        async for item in stream:
            items.append(item)
    except RunInterrupted:
        pass
    return items


async def test_after_a_compression_the_model_reads_the_summary_and_what_comes_after(db):
    model, _ = summarizing()
    async with Engine.open(db, model) as engine:
        await drain(engine.send("s1", "first question", user_id=USER))
        await engine.compact("s1", user_id=USER)
        await drain(engine.send("s1", "second question", user_id=USER))
        system, *rest = model.seen[-1]
        assert "S1" in system.content
        assert [m.content for m in rest] == ["second question"]


async def test_compressing_deletes_no_message(db):
    model, _ = summarizing()
    async with Engine.open(db, model) as engine:
        await drain(engine.send("s1", "hello", user_id=USER))
        before = await engine.messages("s1", user_id=USER)
        await engine.compact("s1", user_id=USER)
        after = await engine.messages("s1", user_id=USER)
        assert after[:-1] == before
        assert is_summary(after[-1]) and after[-1].text == "S1"


async def test_a_second_compression_folds_the_first_summary_in(db):
    model, asked = summarizing()
    async with Engine.open(db, model) as engine:
        await drain(engine.send("s1", "alpha question", user_id=USER))
        await engine.compact("s1", user_id=USER)
        await drain(engine.send("s1", "beta question", user_id=USER))
        await engine.compact("s1", user_id=USER)
        text = prompt_text(asked[1])
        assert "S1" in text and "beta question" in text and "alpha question" not in text


async def test_the_files_of_the_conversation_are_read_by_the_summary_writer(db):
    model, asked = summarizing()
    async with Engine.open(db, model) as engine:
        await drain(engine.send("s1", "see the file", user_id=USER, attachments=[Attachment("notes.txt", b"the secret is 42")]))
        await engine.compact("s1", user_id=USER)
        assert "the secret is 42" in prompt_text(asked[0])


async def test_there_is_nothing_to_compress_in_a_new_session_or_right_after_a_compression(db):
    model, _ = summarizing()
    async with Engine.open(db, model) as engine:
        with pytest.raises(CannotCompact):
            await engine.compact("s1", user_id=USER)
        await drain(engine.send("s1", "hello", user_id=USER))
        await engine.compact("s1", user_id=USER)
        with pytest.raises(CannotCompact):
            await engine.compact("s1", user_id=USER)


async def test_a_session_with_a_run_in_flight_is_not_compressed(db):
    async with Engine.open(db, FakeModel(respond=lambda m: ai("x"), agent_delay=0.4)) as engine:
        sender = asyncio.create_task(drain(engine.send("s1", "go", user_id=USER)))
        await asyncio.sleep(0.15)
        with pytest.raises(SessionBusy):
            await engine.compact("s1", user_id=USER)
        await sender


async def test_a_session_with_a_pending_form_is_not_compressed(db):
    async with Engine.open(db, FakeModel(respond=lambda m: calls(("f1", "AskForm", FORM_ARGS)))) as engine:
        await drain(engine.send("s1", "go", user_id=USER))
        with pytest.raises(FormPending):
            await engine.compact("s1", user_id=USER)


async def test_a_session_whose_run_was_interrupted_is_not_compressed(db):
    async with Engine.open(db, three_subagents()) as engine:
        sender = asyncio.create_task(collect(engine.send("s1", "go", user_id=USER)))
        await asyncio.sleep(0.5)
        await engine.interrupt("s1", user_id=USER)
        await sender
        with pytest.raises(CannotCompact):
            await engine.compact("s1", user_id=USER)


async def test_a_message_sent_during_a_compression_is_refused(db):
    model, _ = summarizing()
    async with Engine.open(db, model) as engine:
        await drain(engine.send("s1", "hello", user_id=USER))
        model.agent_delay = 0.4  # the summary writer is slow too
        compacting = asyncio.create_task(engine.compact("s1", user_id=USER))
        await asyncio.sleep(0.15)
        with pytest.raises(SessionBusy):
            await drain(engine.send("s1", "again", user_id=USER))
        await compacting


async def test_a_summary_that_fails_leaves_the_session_as_it_was_and_free(db):
    def respond(messages):
        if messages[0].content == SUMMARY_PROMPT:
            raise RuntimeError("boom with a secret url")
        return ai("reply")

    async with Engine.open(db, FakeModel(respond=respond)) as engine:
        await drain(engine.send("s1", "hello", user_id=USER))
        before = await engine.messages("s1", user_id=USER)
        with pytest.raises(CompactionFailed) as failed:
            await engine.compact("s1", user_id=USER)
        assert "secret" not in str(failed.value)
        assert await engine.messages("s1", user_id=USER) == before
        await drain(engine.send("s1", "again", user_id=USER))


async def test_only_the_owner_compresses(db):
    model, _ = summarizing()
    async with Engine.open(db, model) as engine:
        await drain(engine.send("s1", "hello", user_id=USER))
        with pytest.raises(WrongUser):
            await engine.compact("s1", user_id="bob")
