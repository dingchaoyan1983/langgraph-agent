import asyncio
import json
import logging

import pytest
from langchain_core.messages import ToolMessage

from fakes import FakeModel, ai, calls, is_subagent
from lgagent.attachments import Attachment
from lgagent.engine import Engine, InvalidUserId, NothingToResume, RunInterrupted
from lgagent.topics import ATTACHMENT_CHARS, DEFAULT_REFUSAL, TopicCheckFailed

USER = "alice"
PNG = b"\x89PNG\r\n\x1a\n" + b"0" * 8


@pytest.fixture
def db(tmp_path):
    return str(tmp_path / "sessions.db")


@pytest.fixture
def root(tmp_path):
    folder = tmp_path / "agent-data"
    (folder / "global").mkdir(parents=True)
    return folder


def configure(root, topics="Cloud product questions.", refusal=None):
    (root / "global" / "topics.md").write_text(topics, encoding="utf-8")
    if refusal is not None:
        (root / "global" / "refusal.md").write_text(refusal, encoding="utf-8")


def judge(allowed, reason="r"):
    return FakeModel(respond=lambda messages: ai(json.dumps({"allowed": allowed, "reason": reason})))


def agent():
    return FakeModel(respond=lambda messages: ai("hello"))


async def drain(stream):
    return [item async for item in stream]


def shown(model):
    return "".join(b.get("text", "") for b in model.seen[-1][1].content)


async def test_an_allowed_message_goes_to_the_agent_and_is_marked_checked(db, root):
    configure(root)
    main = agent()
    async with Engine.open(db, main, guard_model=judge(True), root=root) as engine:
        items = await drain(engine.send("s1", "how do I resize an ECS?", user_id=USER))
        messages = await engine.messages("s1", user_id=USER)
    assert [m.text for m in messages] == ["how do I resize an ECS?", "hello"]
    assert messages[0].additional_kwargs["checked"] is True
    assert main.seen
    assert [list(chunk) for mode, chunk in items if mode == "updates"] == [["guard"], ["agent"]]


async def test_a_blocked_message_gets_the_refusal_and_never_reaches_the_agent(db, root):
    configure(root, refusal="Only cloud questions, please.")
    main = agent()
    async with Engine.open(db, main, guard_model=judge(False, "weather"), root=root) as engine:
        items = await drain(engine.send("s1", "will it rain?", user_id=USER))
        messages = await engine.messages("s1", user_id=USER)
    assert main.seen == []
    assert [(m.type, m.text) for m in messages] == [("human", "will it rain?"), ("ai", "Only cloud questions, please.")]
    assert messages[0].additional_kwargs["checked"] is True
    assert messages[1].additional_kwargs == {"blocked": True}
    assert ("custom", {"event": "topic.blocked", "text": "Only cloud questions, please."}) in items
    # The classifier's own tokens must not reach the user as the Agent's reply.
    assert all(chunk[1]["langgraph_node"] == "agent" for mode, chunk in items if mode == "messages")
    assert [list(chunk) for mode, chunk in items if mode == "updates"] == [["guard"]]


async def test_the_default_refusal_is_used_without_a_refusal_file(db, root):
    configure(root)
    async with Engine.open(db, agent(), guard_model=judge(False), root=root) as engine:
        await drain(engine.send("s1", "will it rain?", user_id=USER))
        messages = await engine.messages("s1", user_id=USER)
    assert messages[-1].text == DEFAULT_REFUSAL


async def test_a_block_is_logged_with_its_reason_but_not_the_message(db, root, caplog):
    configure(root)
    async with Engine.open(db, agent(), guard_model=judge(False, "weather"), root=root) as engine:
        with caplog.at_level(logging.INFO, logger="lgagent.graph"):
            await drain(engine.send("s1", "will it rain in Paris?", user_id=USER))
    assert "reason=weather" in caplog.text and f"user={USER}" in caplog.text and "session=s1" in caplog.text
    assert "Paris" not in caplog.text


@pytest.mark.parametrize("setup", ["no root", "no file", "blank file"])
async def test_without_a_topic_restriction_nothing_is_checked(db, root, setup):
    if setup == "blank file":
        configure(root, "  \n")
    guard = judge(False)
    async with Engine.open(db, agent(), guard_model=guard, root=None if setup == "no root" else root) as engine:
        await drain(engine.send("s1", "hi", user_id=USER))
        messages = await engine.messages("s1", user_id=USER)
    assert guard.seen == []
    assert [m.text for m in messages] == ["hi", "hello"]
    assert messages[0].additional_kwargs["checked"] is True


def raises(messages):
    raise RuntimeError("down")


@pytest.mark.parametrize(
    "respond",
    [raises, lambda m: ai("not json"), lambda m: ai('{"allowed": "maybe"}')],
    ids=["model error", "not json", "not a verdict"],
)
async def test_a_check_that_fails_does_not_let_the_message_through(db, root, respond):
    configure(root)
    main = agent()
    async with Engine.open(db, main, guard_model=FakeModel(respond=respond), root=root) as engine:
        with pytest.raises(TopicCheckFailed):
            await drain(engine.send("s1", "hi", user_id=USER))
    assert main.seen == []


async def test_an_unreadable_topics_file_fails_the_check(db, root):
    (root / "global" / "topics.md").write_bytes(b"\xff\xfe")
    main = agent()
    async with Engine.open(db, main, guard_model=judge(True), root=root) as engine:
        with pytest.raises(TopicCheckFailed):
            await drain(engine.send("s1", "hi", user_id=USER))
    assert main.seen == []


def asking():
    def respond(messages):
        if isinstance(messages[-1], ToolMessage):
            return ai("thanks")
        return calls(("f1", "AskForm", {"fields": [{"key": "city", "type": "string", "label": "City"}]}))

    return FakeModel(respond=respond)


@pytest.mark.parametrize("finish", [lambda e: e.reply("s1", {"city": "Paris"}, user_id=USER), lambda e: e.cancel("s1", user_id=USER)], ids=["reply", "cancel"])
async def test_answering_or_cancelling_a_form_is_not_checked_again(db, root, finish):
    configure(root)
    guard = judge(True)
    async with Engine.open(db, asking(), guard_model=guard, root=root) as engine:
        await drain(engine.send("s1", "plan a trip", user_id=USER))
        assert len(guard.seen) == 1
        await drain(finish(engine))
        assert await engine.pending_form("s1", user_id=USER) is None
    assert len(guard.seen) == 1


def delegating(**delays):
    def respond(messages):
        if is_subagent(messages):
            return ai("sub done")
        if isinstance(messages[-1], ToolMessage):
            return ai("all done")
        return calls(("t1", "Task", {"description": "x", "prompt": "p"}))

    return FakeModel(respond=respond, **delays)


async def test_resuming_an_interrupted_run_is_not_checked_again(db, root):
    configure(root)
    guard = judge(True)
    main = delegating(subagent_delay=5)
    async with Engine.open(db, main, guard_model=guard, root=root) as engine:
        sender = asyncio.create_task(drain(engine.send("s1", "go", user_id=USER)))
        await asyncio.sleep(0.5)
        await engine.interrupt("s1", user_id=USER)
        with pytest.raises(RunInterrupted):
            await sender
        assert await engine.interrupted("s1", user_id=USER) is True
        main.subagent_delay = 0
        await drain(engine.resume("s1", user_id=USER))
        assert (await engine.messages("s1", user_id=USER))[-1].text == "all done"
    assert len(guard.seen) == 1


async def test_the_guard_sees_the_last_two_rounds_of_the_session(db, root):
    configure(root)
    guard = judge(True)
    answers = iter(range(1, 10))
    main = FakeModel(respond=lambda messages: ai(f"answer-{next(answers)}"))
    async with Engine.open(db, main, guard_model=guard, root=root) as engine:
        for n in range(1, 5):
            await drain(engine.send("s1", f"question-{n}", user_id=USER))
    seen = shown(guard)
    assert "question-1" not in seen and "answer-1" not in seen
    assert all(part in seen for part in ("question-2", "answer-2", "question-3", "answer-3", "question-4"))


async def test_the_guard_reads_a_text_attachment_up_to_a_limit(db, root):
    configure(root)
    guard = judge(True)
    big = Attachment("log.txt", ("z" * ATTACHMENT_CHARS * 2).encode())
    async with Engine.open(db, agent(), guard_model=guard, root=root) as engine:
        await drain(engine.send("s1", "see", user_id=USER, attachments=[big]))
    attachment = next(b["text"] for b in guard.seen[-1][1].content if b.get("text", "").startswith("<attachment "))
    assert attachment.count("z") == ATTACHMENT_CHARS and attachment.endswith("</attachment>")


async def test_a_message_with_only_an_image_is_still_checked(db, root):
    configure(root)
    guard = judge(True)
    async with Engine.open(db, agent(), guard_model=guard, root=root) as engine:
        await drain(engine.send("s1", "", user_id=USER, attachments=[Attachment("p.png", PNG)]))
    assert any(b["type"] == "image_url" for b in guard.seen[-1][1].content)


async def test_check_topic_judges_one_sentence_without_touching_any_session(db, root):
    configure(root)
    async with Engine.open(db, agent(), guard_model=judge(False, "weather"), root=root) as engine:
        verdict = await engine.check_topic("will it rain?", user_id=USER)
        assert (verdict.allowed, verdict.reason) == (False, "weather")
        assert (await engine.list_sessions(user_id=USER)).sessions == []


async def test_check_topic_says_none_when_nothing_is_configured(db, root):
    async with Engine.open(db, agent(), guard_model=judge(False), root=root) as engine:
        assert await engine.check_topic("will it rain?", user_id=USER) is None


async def test_check_topic_fails_like_the_check_does_and_refuses_a_bad_user(db, root):
    configure(root)
    async with Engine.open(db, agent(), guard_model=FakeModel(respond=raises), root=root) as engine:
        with pytest.raises(TopicCheckFailed):
            await engine.check_topic("hi", user_id=USER)
        with pytest.raises(InvalidUserId):
            await engine.check_topic("hi", user_id="../x")


def judge_after(failures):
    left = {"n": failures}

    def respond(messages):
        if left["n"]:
            left["n"] -= 1
            raise RuntimeError("down")
        return ai('{"allowed": true, "reason": "r"}')

    return FakeModel(respond=respond)


async def test_a_message_whose_check_failed_is_not_kept_when_the_user_sends_it_again(db, root):
    configure(root)
    async with Engine.open(db, agent(), guard_model=judge_after(1), root=root) as engine:
        with pytest.raises(TopicCheckFailed):
            await drain(engine.send("s1", "hi", user_id=USER))
        await drain(engine.send("s1", "hi", user_id=USER))
        messages = await engine.messages("s1", user_id=USER)
    assert [(m.type, m.text) for m in messages] == [("human", "hi"), ("ai", "hello")]


async def test_a_message_whose_check_was_interrupted_is_not_kept_either(db, root):
    configure(root)
    guard = FakeModel(respond=lambda messages: ai('{"allowed": true, "reason": "r"}'), agent_delay=5)
    async with Engine.open(db, agent(), guard_model=guard, root=root) as engine:
        sender = asyncio.create_task(drain(engine.send("s1", "hi", user_id=USER)))
        await asyncio.sleep(0.3)
        assert await engine.interrupt("s1", user_id=USER) is True
        with pytest.raises(RunInterrupted):
            await sender
        left = await engine.messages("s1", user_id=USER)
        assert [m.text for m in left] == ["hi"] and "checked" not in left[0].additional_kwargs
        assert await engine.interrupted("s1", user_id=USER) is False
        with pytest.raises(NothingToResume):
            await drain(engine.resume("s1", user_id=USER))
        guard.agent_delay = 0
        await drain(engine.send("s1", "hi", user_id=USER))
        messages = await engine.messages("s1", user_id=USER)
    assert [(m.type, m.text) for m in messages] == [("human", "hi"), ("ai", "hello")]


async def test_a_message_the_agent_failed_on_stays_when_the_user_sends_again(db, root):
    configure(root)
    first = {"call": True}

    def respond(messages):
        if first.pop("call", False):
            raise RuntimeError("model down")
        return ai("hello")

    async with Engine.open(db, FakeModel(respond=respond), guard_model=judge(True), root=root) as engine:
        with pytest.raises(RuntimeError):
            await drain(engine.send("s1", "a", user_id=USER))
        await drain(engine.send("s1", "b", user_id=USER))
        texts = [m.text for m in await engine.messages("s1", user_id=USER)]
    assert texts == ["a", "b", "hello"]
