import asyncio

import pytest
from langchain_core.messages import ToolMessage

from fakes import FakeModel, KeywordEmbedding, ai, calls, is_subagent
from lgagent.engine import Engine, InvalidUserId
from lgagent.knowledge import KnowledgeDisabled

USER = "alice"
LONG = ("Apples are red. " * 1500).encode()


@pytest.fixture
def db(tmp_path):
    return str(tmp_path / "sessions.db")


@pytest.fixture
def root(tmp_path):
    return tmp_path / "agent-data"


async def drain(stream):
    return [item async for item in stream]


async def indexed(engine, user=USER):
    async with asyncio.timeout(10):
        while any(d.status not in ("ready", "failed") for d in await engine.knowledge_list(user)):
            await asyncio.sleep(0.01)


def hello():
    return FakeModel(respond=lambda m: ai("hi"))


def searching(messages):
    if isinstance(messages[-1], ToolMessage):
        return ai(messages[-1].content)
    return calls(("k1", "KnowledgeSearch", {"query": "apple"}))


def delegating(messages):
    if isinstance(messages[-1], ToolMessage):
        return ai(messages[-1].content)
    if is_subagent(messages):
        return calls(("k1", "KnowledgeSearch", {"query": "apple"}))
    return calls(("t1", "Task", {"description": "look it up", "prompt": "search the knowledge base for apples"}))


async def test_the_search_tool_is_offered_only_when_a_knowledge_base_is_configured(db, root):
    with_kb, without = hello(), hello()
    async with Engine.open(db, with_kb, root=root, embed_model=KeywordEmbedding()) as engine:
        await drain(engine.send("s1", "hi", user_id=USER))
    async with Engine.open(db, without, root=root) as engine:
        await drain(engine.send("s2", "hi", user_id=USER))
    assert "KnowledgeSearch" in with_kb.bound[-1]
    assert "KnowledgeSearch" not in without.bound[-1]


async def test_the_agent_finds_what_the_user_put_in_the_knowledge_base(db, root):
    async with Engine.open(db, FakeModel(respond=searching), root=root, embed_model=KeywordEmbedding()) as engine:
        await engine.knowledge_add(USER, "apples.txt", b"apple pie is sweet")
        await indexed(engine)
        await drain(engine.send("s1", "what do my notes say about apples?", user_id=USER))
        last = (await engine.messages("s1", user_id=USER))[-1]
    assert last.text.startswith("[1] apples.txt") and "apple pie is sweet" in last.text


async def test_a_subagent_can_search_too(db, root):
    async with Engine.open(db, FakeModel(respond=delegating), root=root, embed_model=KeywordEmbedding()) as engine:
        await engine.knowledge_add(USER, "apples.txt", b"apple pie is sweet")
        await indexed(engine)
        await drain(engine.send("s1", "look it up", user_id=USER))
        last = (await engine.messages("s1", user_id=USER))[-1]
    assert "[1] apples.txt" in last.text


async def test_another_user_does_not_find_it(db, root):
    async with Engine.open(db, FakeModel(respond=searching), root=root, embed_model=KeywordEmbedding()) as engine:
        await engine.knowledge_add(USER, "apples.txt", b"apple pie is sweet")
        await indexed(engine)
        await drain(engine.send("s1", "apples?", user_id="bob"))
        last = (await engine.messages("s1", user_id="bob"))[-1]
    assert last.text == "The knowledge base has no documents."


async def test_without_an_embedding_model_or_a_data_folder_there_is_no_knowledge_base(db, root):
    async with Engine.open(db, hello(), root=root) as engine:
        for call in (engine.knowledge_list(USER), engine.knowledge_add(USER, "a.txt", b"x"), engine.knowledge_retry(USER, "d"), engine.knowledge_delete(USER, "d")):
            with pytest.raises(KnowledgeDisabled):
                await call
    async with Engine.open(db, hello(), embed_model=KeywordEmbedding()) as engine:
        with pytest.raises(KnowledgeDisabled):
            await engine.knowledge_list(USER)


async def test_a_user_id_that_is_not_allowed_is_refused(db, root):
    async with Engine.open(db, hello(), root=root, embed_model=KeywordEmbedding()) as engine:
        with pytest.raises(InvalidUserId):
            await engine.knowledge_list("../bob")


async def test_a_document_a_restart_cut_off_is_failed_and_can_be_indexed_again(db, root):
    stuck = KeywordEmbedding()
    stuck.gate = asyncio.Event()  # never opened: the document stays in embedding
    async with Engine.open(db, hello(), root=root, embed_model=stuck) as engine:
        await engine.knowledge_add(USER, "long.txt", LONG)
    async with Engine.open(db, hello(), root=root, embed_model=KeywordEmbedding()) as engine:
        [doc] = await engine.knowledge_list(USER)
        assert (doc.status, doc.error) == ("failed", "interrupted by a restart")
        await engine.knowledge_retry(USER, doc.id)
        await indexed(engine)
        assert (await engine.knowledge_list(USER))[0].status == "ready"


async def test_a_failing_search_reaches_the_model_as_a_tool_error_and_not_as_no_hits(db, root):
    embed = KeywordEmbedding()
    async with Engine.open(db, FakeModel(respond=searching), root=root, embed_model=embed) as engine:
        await engine.knowledge_add(USER, "apples.txt", b"apple pie is sweet")
        await indexed(engine)
        embed.fail = True
        await drain(engine.send("s1", "apples?", user_id=USER))
        result = next(m for m in await engine.messages("s1", user_id=USER) if isinstance(m, ToolMessage))
    assert (result.status, result.content) == ("error", "Tool failed: search failed: RuntimeError")
