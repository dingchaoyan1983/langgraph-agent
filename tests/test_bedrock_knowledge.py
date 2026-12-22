import asyncio
import threading

import aiosqlite
import boto3
import pytest
from botocore.serialize import create_serializer

import lgagent.bedrock_knowledge
from fake_bedrock import FakeBedrock
from fakes import FakeModel, ai
from lgagent.bedrock_knowledge import INLINE_LIMIT, BedrockKnowledge, _payload, bedrock_target_from_env
from lgagent.documents import DocumentStore
from lgagent.engine import Engine
from lgagent.knowledge import InvalidDocument

USER = "alice"
NO_DOCUMENTS = "The knowledge base has no documents."


@pytest.fixture
def fake(monkeypatch):
    monkeypatch.setattr(lgagent.bedrock_knowledge, "POLL_SECONDS", 0.01)
    return FakeBedrock()


@pytest.fixture
async def kb(tmp_path, fake):
    async with aiosqlite.connect(":memory:") as conn:
        store = DocumentStore(conn, asyncio.Lock())
        await store.setup()
        knowledge = BedrockKnowledge(store, fake.target(), lambda user: tmp_path / "users" / user, max_documents=3, max_document_bytes=100_000)
        yield knowledge
        await knowledge.close()


async def settled(kb, doc_id, user=USER):
    async with asyncio.timeout(10):
        while True:
            doc = next(d for d in await kb.documents(user) if d.id == doc_id)
            if doc.status in ("ready", "failed"):
                return doc
            await asyncio.sleep(0.01)


async def until(condition):
    async with asyncio.timeout(10):
        while not condition():
            await asyncio.sleep(0.01)


async def test_a_document_is_sent_to_the_knowledge_base_and_then_found(kb):
    doc = await kb.add(USER, "apples.txt", b"apple pie")
    done = await settled(kb, doc.id)
    assert (done.status, done.stage, done.error) == ("ready", None, None)
    assert await kb.search(USER, "apple") == "[1] apples.txt\napple pie"


async def test_a_binary_document_is_sent_as_bytes(kb, fake):
    doc = await kb.add(USER, "apples.pdf", b"%PDF-1.4 apple")
    await settled(kb, doc.id)
    [content] = fake.contents
    assert content == {"type": "BYTE", "byteContent": {"mimeType": "application/pdf", "data": b"%PDF-1.4 apple"}}
    notes = await kb.add(USER, "notes.md", "苹果".encode())
    await settled(kb, notes.id)
    assert fake.contents[-1] == {"type": "BYTE", "byteContent": {"mimeType": "text/plain", "data": "苹果".encode()}}


async def test_a_user_finds_only_their_own_documents(kb):
    mine = await kb.add(USER, "apples.txt", b"apple pie")
    await settled(kb, mine.id)
    assert await kb.search("bob", "apple") == NO_DOCUMENTS
    theirs = await kb.add("bob", "bananas.txt", b"banana bread")
    await settled(kb, theirs.id, "bob")
    assert "banana" not in await kb.search(USER, "apple")
    assert "apple" not in await kb.search("bob", "banana")


async def test_a_document_the_knowledge_base_cannot_index_fails_and_can_be_retried(kb, fake):
    fake.status = "FAILED"
    doc = await kb.add(USER, "apples.txt", b"apple pie")
    failed = await settled(kb, doc.id)
    assert (failed.status, failed.error) == ("failed", "indexing failed: the knowledge base answered FAILED")
    assert await kb.search(USER, "apple") == NO_DOCUMENTS
    fake.status = "INDEXED"
    await kb.retry(USER, doc.id)
    assert (await settled(kb, doc.id)).status == "ready"


async def test_a_failing_search_is_an_error_without_the_services_own_text(kb, fake):
    doc = await kb.add(USER, "apples.txt", b"apple pie")
    await settled(kb, doc.id)
    fake.fail_search = True
    with pytest.raises(RuntimeError, match=r"^search failed: RuntimeError$"):
        await kb.search(USER, "apple")


async def test_an_update_keeps_the_old_content_until_the_new_one_is_indexed(kb, fake):
    doc = await kb.add(USER, "recipe.txt", b"apple pie")
    await settled(kb, doc.id)
    fake.status = "IN_PROGRESS"
    await kb.add(USER, "recipe.txt", b"banana bread")
    await until(lambda: len(fake.ingested) == 2)
    assert "apple pie" in await kb.search(USER, "apple")
    assert "banana" not in await kb.search(USER, "apple")
    fake.status = "FAILED"
    assert (await settled(kb, doc.id)).status == "failed"
    assert "apple pie" in await kb.search(USER, "apple")
    fake.status = "INDEXED"
    await kb.retry(USER, doc.id)
    await settled(kb, doc.id)
    assert await kb.search(USER, "banana") == "[1] recipe.txt\nbanana bread"
    assert len(fake.documents) == 1


async def test_the_same_content_again_is_not_sent_again(kb, fake):
    doc = await kb.add(USER, "apples.txt", b"apple pie")
    await settled(kb, doc.id)
    await kb.add(USER, "apples.txt", b"apple pie")
    assert (await settled(kb, doc.id)).status == "ready"
    assert len(fake.ingested) == 1


async def test_deleting_removes_every_version_from_the_knowledge_base(kb, fake):
    doc = await kb.add(USER, "recipe.txt", b"apple pie")
    await settled(kb, doc.id)
    fake.status = "FAILED"
    await kb.add(USER, "recipe.txt", b"banana bread")
    await settled(kb, doc.id)
    assert len(fake.documents) == 2
    await kb.delete(USER, doc.id)
    assert fake.documents == {} and await kb.documents(USER) == []


async def test_a_delete_the_knowledge_base_refuses_keeps_the_document_to_delete_again(kb, fake):
    doc = await kb.add(USER, "apples.txt", b"apple pie")
    await settled(kb, doc.id)
    fake.refuse_delete = True
    with pytest.raises(InvalidDocument, match="delete it again"):
        await kb.delete(USER, doc.id)
    [kept] = await kb.documents(USER)
    assert kept.status == "failed"
    assert await kb.search(USER, "apple") == NO_DOCUMENTS
    fake.refuse_delete = False
    await kb.delete(USER, doc.id)
    assert fake.documents == {} and await kb.documents(USER) == []


async def test_an_old_version_that_could_not_be_removed_goes_with_the_document(kb, fake):
    doc = await kb.add(USER, "recipe.txt", b"apple pie")
    await settled(kb, doc.id)
    fake.refuse_delete = True
    await kb.add(USER, "recipe.txt", b"banana bread")
    assert (await settled(kb, doc.id)).status == "ready"
    assert "apple" not in await kb.search(USER, "apple")
    fake.refuse_delete = False
    await kb.delete(USER, doc.id)
    assert fake.documents == {}


async def test_deleting_while_the_knowledge_base_is_still_indexing_removes_it_there(kb, fake):
    fake.status = "IN_PROGRESS"
    doc = await kb.add(USER, "apples.txt", b"apple pie")
    await until(lambda: fake.ingested)
    await kb.delete(USER, doc.id)
    assert fake.documents == {} and await kb.documents(USER) == []


async def test_a_local_index_does_not_keep_the_text(kb, tmp_path):
    local = tmp_path / "users" / USER / "knowledge" / "index-abc"
    local.mkdir(parents=True)
    (local / "docstore.json").write_text("old text")
    doc = await kb.add(USER, "apples.txt", b"apple pie")
    await settled(kb, doc.id)
    assert not local.exists()


def test_the_target_comes_from_both_ids_or_neither(monkeypatch):
    monkeypatch.delenv("LG_BEDROCK_KB_ID", raising=False)
    monkeypatch.delenv("LG_BEDROCK_DATA_SOURCE_ID", raising=False)
    assert bedrock_target_from_env() is None
    monkeypatch.setenv("LG_BEDROCK_KB_ID", "KB00000000")
    with pytest.raises(SystemExit, match="must be set together"):
        bedrock_target_from_env()
    monkeypatch.setenv("LG_BEDROCK_DATA_SOURCE_ID", "DS00000000")
    monkeypatch.setenv("AWS_REGION", "us-west-2")
    target = bedrock_target_from_env()
    assert (target.knowledge_base_id, target.data_source_id, target.runtime.meta.region_name) == ("KB00000000", "DS00000000", "us-west-2")


async def test_the_engine_uses_bedrock_without_an_embedding_model(tmp_path, fake):
    model = FakeModel(respond=lambda m: ai("hi"))
    async with Engine.open(str(tmp_path / "s.db"), model, root=tmp_path / "agent-data", bedrock_kb=fake.target()) as engine:
        assert engine.knowledge_enabled and engine.max_document_bytes == INLINE_LIMIT
        [item async for item in engine.send("s1", "hi", user_id=USER)]
    assert "KnowledgeSearch" in model.bound[-1]


@pytest.mark.parametrize("name", ["a.txt", "a.md", "a.pdf"])
def test_the_largest_file_fits_in_one_request(name):
    model = boto3.client("bedrock-agent", region_name="us-west-2").meta.service_model
    data = "中".encode() * (INLINE_LIMIT // 3)
    params = {"knowledgeBaseId": "KB00000000", "dataSourceId": "DS00000000", "documents": [_payload("v", "u", name, data)]}
    request = create_serializer(model.protocol).serialize_to_request(params, model.operation_model("IngestKnowledgeBaseDocuments"))
    assert len(request["body"]) < 6_000_000


async def test_a_file_over_the_limit_is_not_sent_by_a_retry(kb, fake):
    fake.status = "FAILED"
    doc = await kb.add(USER, "apples.txt", b"apple pie")
    await settled(kb, doc.id)
    kb._max_document_bytes = 3  # as for a file the local backend took, under its higher limit
    await kb.retry(USER, doc.id)
    failed = await settled(kb, doc.id)
    assert (failed.status, failed.error) == ("failed", "document apples.txt is larger than 3 bytes")
    assert len(fake.ingested) == 1


async def test_content_that_comes_back_gets_an_id_of_its_own(kb, fake):
    for content in (b"apple pie", b"banana bread", b"apple pie"):
        doc = await kb.add(USER, "recipe.txt", content)
        await settled(kb, doc.id)
    assert len(set(fake.ingested)) == 3
    assert await kb.search(USER, "apple") == "[1] recipe.txt\napple pie"


async def test_a_search_that_an_update_overtakes_is_asked_again(kb, fake):
    doc = await kb.add(USER, "recipe.txt", b"apple pie")
    await settled(kb, doc.id)
    fake.search_gate = threading.Event()
    searching = asyncio.create_task(kb.search(USER, "apple"))
    await until(lambda: fake.searching)
    await kb.add(USER, "recipe.txt", b"banana bread")
    await settled(kb, doc.id)  # the search, stuck at the service, holds nothing up
    fake.search_gate.set()
    assert await searching == "[1] recipe.txt\nbanana bread"


async def test_an_old_version_left_by_a_restart_goes_with_the_next_upload(kb, fake):
    doc = await kb.add(USER, "recipe.txt", b"apple pie")
    await settled(kb, doc.id)
    [current] = fake.ingested
    fake.documents["stale"] = ("old", {"user_id": USER, "version": "stale"})
    await kb._store.update(doc.id, remote_all=f"stale {current}")
    await kb.add(USER, "recipe.txt", b"apple pie")
    await settled(kb, doc.id)
    assert list(fake.documents) == [current] and fake.ingested == [current]
