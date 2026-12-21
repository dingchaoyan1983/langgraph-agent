import asyncio

import aiosqlite
import pytest

from fakes import KeywordEmbedding
from lgagent.documents import DocumentStore
from lgagent.knowledge import DocumentNotFound, InvalidDocument, Knowledge, NotRetryable

USER = "alice"
NO_DOCUMENTS = "The knowledge base has no documents."
LONG = ("Apples are red. " * 1500).encode()  # about 21 chunks, so three embedding batches


@pytest.fixture
def embed():
    return KeywordEmbedding()


@pytest.fixture
async def kb(tmp_path, embed):
    async with aiosqlite.connect(":memory:") as conn:
        store = DocumentStore(conn, asyncio.Lock())
        await store.setup()
        knowledge = Knowledge(store, embed, lambda user: tmp_path / "users" / user, max_documents=3, max_document_bytes=100_000)
        yield knowledge
        await knowledge.close()


async def settled(kb, doc_id, user=USER):
    async with asyncio.timeout(10):
        while True:
            doc = next(d for d in await kb.documents(user) if d.id == doc_id)
            if doc.status in ("ready", "failed"):
                return doc
            await asyncio.sleep(0.01)


async def embedding(kb, user=USER):
    async with asyncio.timeout(10):
        while (doc := (await kb.documents(user))[0]).stage != "embedding":
            await asyncio.sleep(0.01)
    return doc


async def test_a_document_is_indexed_in_the_background_and_then_found(kb, tmp_path):
    doc = await kb.add(USER, "apples.txt", b"apple pie is sweet")
    assert (doc.status, doc.name, doc.size) == ("pending", "apples.txt", 18)
    done = await settled(kb, doc.id)
    assert (done.status, done.stage, done.error) == ("ready", None, None)
    assert (tmp_path / "users" / USER / "knowledge" / "files" / f"{doc.id}.txt").read_bytes() == b"apple pie is sweet"
    found = await kb.search(USER, "apple")
    assert found.startswith("[1] apples.txt (similarity ")
    assert "apple pie is sweet" in found


async def test_a_search_returns_the_whole_chunk_not_its_first_500_characters(kb):
    table = "\n".join(f"apple row {i:02d} 762-0232 79 79 2 79 79 100% N/A N/A" for i in range(12)) + "\nlast apple row 5604-129R"
    assert len(table) > 500
    doc = await kb.add(USER, "table.txt", table.encode())
    await settled(kb, doc.id)
    assert "5604-129R" in await kb.search(USER, "apple")


async def test_a_search_with_no_documents_says_so(kb):
    assert await kb.search(USER, "apple") == NO_DOCUMENTS


async def test_deleting_the_last_document_leaves_nothing_to_find(kb, tmp_path):
    doc = await kb.add(USER, "apples.txt", b"apple pie")
    await settled(kb, doc.id)
    await kb.delete(USER, doc.id)
    assert await kb.search(USER, "apple") == NO_DOCUMENTS
    assert await kb.documents(USER) == []
    assert list((tmp_path / "users" / USER / "knowledge" / "files").iterdir()) == []


async def test_the_same_name_replaces_the_document(kb):
    first = await kb.add(USER, "recipe.txt", b"apple pie recipe")
    await settled(kb, first.id)
    second = await kb.add(USER, "recipe.txt", b"banana bread recipe")
    await settled(kb, second.id)
    assert [d.id for d in await kb.documents(USER)] == [second.id]
    found = await kb.search(USER, "recipe")
    assert "banana bread" in found and "apple pie" not in found


async def test_a_document_belongs_to_its_user(kb):
    doc = await kb.add(USER, "apples.txt", b"apple pie")
    await settled(kb, doc.id)
    assert await kb.search("bob", "apple") == NO_DOCUMENTS
    assert await kb.documents("bob") == []
    with pytest.raises(DocumentNotFound):
        await kb.delete("bob", doc.id)
    with pytest.raises(DocumentNotFound):
        await kb.retry("bob", doc.id)


async def test_progress_shows_while_embedding_and_ends_complete(kb, embed):
    embed.gate = asyncio.Event()
    doc = await kb.add(USER, "long.txt", LONG)
    current = await embedding(kb)
    assert (current.status, current.done) == ("indexing", 0) and current.total > 10
    embed.gate.set()
    done = await settled(kb, doc.id)
    assert (done.status, done.done) == ("ready", done.total)
    assert sum(embed.batches) == done.total and max(embed.batches) <= 10


async def test_a_failed_embedding_fails_the_document_without_leaking_the_error_and_can_be_retried(kb, embed):
    embed.fail = True
    doc = await kb.add(USER, "apples.txt", b"apple pie")
    failed = await settled(kb, doc.id)
    assert (failed.status, failed.error) == ("failed", "indexing failed: RuntimeError")
    embed.fail = False
    retried = await kb.retry(USER, doc.id)
    assert (retried.status, retried.error) == ("pending", None)
    assert (await settled(kb, doc.id)).status == "ready"
    with pytest.raises(NotRetryable):
        await kb.retry(USER, doc.id)


async def test_a_document_without_text_fails_with_a_reason(kb):
    doc = await kb.add(USER, "blank.txt", b"   \n")
    failed = await settled(kb, doc.id)
    assert (failed.status, failed.error) == ("failed", "no text could be extracted from the document")


async def test_a_failing_search_is_an_error_and_not_an_empty_result(kb, embed):
    doc = await kb.add(USER, "apples.txt", b"apple pie")
    await settled(kb, doc.id)
    embed.fail = True
    with pytest.raises(RuntimeError, match=r"^search failed: RuntimeError$"):
        await kb.search(USER, "apple")


async def test_the_quota_counts_documents_but_not_replacements(kb):
    for n in range(3):
        await kb.add(USER, f"d{n}.txt", b"apple")
    with pytest.raises(InvalidDocument, match="at most 3"):
        await kb.add(USER, "d3.txt", b"apple")
    await kb.add(USER, "d0.txt", b"apple again")
    assert len(await kb.documents(USER)) == 3


async def test_a_file_that_is_not_allowed_is_refused_before_anything_is_stored(kb):
    with pytest.raises(InvalidDocument, match="not a supported type"):
        await kb.add(USER, "virus.exe", b"x")
    assert await kb.documents(USER) == []


async def test_deleting_a_document_that_is_being_indexed_stops_it(kb, embed):
    embed.gate = asyncio.Event()
    doc = await kb.add(USER, "long.txt", LONG)
    await embedding(kb)
    await kb.delete(USER, doc.id)
    embed.gate.set()
    assert await kb.documents(USER) == []
    assert await kb.search(USER, "apple") == NO_DOCUMENTS


async def test_the_tool_searches_for_its_user(kb):
    doc = await kb.add(USER, "apples.txt", b"apple pie")
    await settled(kb, doc.id)
    tool = kb.tool_for(USER)
    assert tool.name == "KnowledgeSearch"
    assert "apples.txt" in await tool.ainvoke({"query": "apple"})
    assert await kb.tool_for("bob").ainvoke({"query": "apple"}) == NO_DOCUMENTS


async def test_two_uploads_at_once_cannot_get_past_the_quota(kb):
    results = await asyncio.gather(*(kb.add(USER, f"d{n}.txt", b"apple") for n in range(5)), return_exceptions=True)
    assert sum(isinstance(r, InvalidDocument) for r in results) == 2
    assert len(await kb.documents(USER)) == 3


async def test_two_retries_at_once_index_the_document_once(kb, embed):
    embed.fail = True
    doc = await kb.add(USER, "apples.txt", b"apple pie")
    await settled(kb, doc.id)
    embed.fail = False
    embed.batches.clear()
    await asyncio.gather(kb.retry(USER, doc.id), kb.retry(USER, doc.id), return_exceptions=True)
    assert (await settled(kb, doc.id)).status == "ready"
    assert embed.batches == [1]
