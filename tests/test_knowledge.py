import asyncio
import os
import threading
import time
from pathlib import Path

import aiosqlite
import pytest
from lancedb.table import LanceTable
from llama_index.core.storage.docstore import SimpleDocumentStore
from llama_index.vector_stores.lancedb import LanceDBVectorStore

import lgagent.knowledge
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


async def test_the_same_name_updates_the_document(kb):
    first = await kb.add(USER, "recipe.txt", b"apple pie recipe")
    await settled(kb, first.id)
    second = await kb.add(USER, "recipe.txt", b"banana bread recipe")
    assert (second.id, second.status, second.size) == (first.id, "pending", 19)
    await settled(kb, second.id)
    assert [d.id for d in await kb.documents(USER)] == [first.id]
    found = await kb.search(USER, "recipe")
    assert "banana bread" in found and "apple pie" not in found
    assert "[2]" not in found


async def test_the_same_content_again_is_not_embedded_again(kb, embed):
    doc = await kb.add(USER, "apples.txt", b"apple pie")
    await settled(kb, doc.id)
    embed.batches.clear()
    await kb.add(USER, "apples.txt", b"apple pie")
    assert (await settled(kb, doc.id)).status == "ready"
    assert embed.batches == []
    assert "[2]" not in await kb.search(USER, "apple")


async def test_the_old_content_is_found_while_an_update_is_indexed_and_after_it_fails(kb, embed):
    doc = await kb.add(USER, "recipe.txt", b"apple pie")
    await settled(kb, doc.id)
    embed.gate = asyncio.Event()
    await kb.add(USER, "recipe.txt", b"banana bread")
    await embedding(kb)
    assert "apple pie" in await kb.search(USER, "apple")
    embed.fail = True
    with pytest.raises(RuntimeError):
        await kb.search(USER, "apple")
    embed.fail = False
    await kb.close()  # cancels the update half way
    assert "apple pie" in await kb.search(USER, "apple")


async def test_an_update_that_fails_keeps_the_old_content_and_can_be_retried(kb, embed):
    doc = await kb.add(USER, "recipe.txt", b"apple pie")
    await settled(kb, doc.id)
    embed.fail = True
    await kb.add(USER, "recipe.txt", b"banana bread")
    assert (await settled(kb, doc.id)).status == "failed"
    embed.fail = False
    assert "apple pie" in await kb.search(USER, "apple")
    await kb.retry(USER, doc.id)
    await settled(kb, doc.id)
    found = await kb.search(USER, "banana")
    assert "banana bread" in found and "apple pie" not in found


async def test_a_second_update_takes_the_place_of_one_still_being_indexed(kb, embed):
    doc = await kb.add(USER, "recipe.txt", b"apple pie")
    await settled(kb, doc.id)
    embed.gate = asyncio.Event()
    await kb.add(USER, "recipe.txt", b"banana bread")
    await embedding(kb)
    await kb.add(USER, "recipe.txt", b"cat food")
    embed.gate.set()
    await settled(kb, doc.id)
    found = await kb.search(USER, "cat")
    assert "cat food" in found and "banana" not in found and "apple" not in found


async def test_the_similarity_is_the_cosine(kb):
    doc = await kb.add(USER, "apples.txt", b"apple")
    await settled(kb, doc.id)
    # The chunk is embedded with its file name in front, so it points the same way as the query but for the 0.01 floor.
    assert "(similarity 1.00)" in await kb.search(USER, "apple")
    assert "(similarity 0.0" in await kb.search(USER, "banana")


async def test_another_embedding_model_starts_a_new_index_and_removes_the_old_one(kb, embed, tmp_path):
    doc = await kb.add(USER, "apples.txt", b"apple pie")
    await settled(kb, doc.id)
    folder = tmp_path / "users" / USER / "knowledge"
    [old] = folder.glob("index-*")
    embed.model_name = "another-model"
    assert await kb.search(USER, "apple") == "No relevant passages found in the knowledge base."
    embed.batches.clear()
    await kb.add(USER, "apples.txt", b"apple pie")
    await settled(kb, doc.id)
    assert embed.batches == [1]
    assert not old.exists() and len(list(folder.glob("index-*"))) == 1
    assert "apple pie" in await kb.search(USER, "apple")


async def test_the_text_of_a_deleted_or_replaced_document_is_not_left_on_disk(kb, tmp_path):
    def holding(text):
        return [p for p in (tmp_path / "users" / USER / "knowledge").rglob("*") if p.is_file() and text in p.read_bytes()]

    others = await kb.add(USER, "big.txt", LONG)
    await settled(kb, others.id)
    doc = await kb.add(USER, "secret.txt", b"apple zebra-first")
    await settled(kb, doc.id)
    await kb.add(USER, "secret.txt", b"apple zebra-second")
    await settled(kb, doc.id)
    assert holding(b"zebra-first") == []
    await kb.delete(USER, doc.id)
    assert holding(b"zebra-second") == []


async def test_deleting_one_document_leaves_the_others_and_it_can_be_added_again(kb):
    first = await kb.add(USER, "apples.txt", b"apple pie")
    second = await kb.add(USER, "bananas.txt", b"banana bread")
    await settled(kb, first.id)
    await settled(kb, second.id)
    await kb.delete(USER, first.id)
    found = await kb.search(USER, "apple")
    assert "banana bread" in found and "apple pie" not in found
    again = await kb.add(USER, "apples.txt", b"apple pie")
    await settled(kb, again.id)
    assert "apple pie" in await kb.search(USER, "apple")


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


def breaking(monkeypatch, owner, name, after=0):
    """Makes `owner.name` raise as a full disk would, after it has worked `after` times."""
    real, seen = getattr(owner, name), []

    def broken(*args, **kwargs):
        seen.append(1)
        if len(seen) > after:
            raise OSError("disk full")
        return real(*args, **kwargs)

    monkeypatch.setattr(owner, name, broken)


@pytest.mark.parametrize("owner, name, after", [(LanceDBVectorStore, "add", 0), (SimpleDocumentStore, "persist", 1)])
async def test_a_write_to_the_index_that_fails_keeps_the_old_content(kb, monkeypatch, owner, name, after):
    doc = await kb.add(USER, "recipe.txt", b"apple pie")
    await settled(kb, doc.id)
    breaking(monkeypatch, owner, name, after)
    await kb.add(USER, "recipe.txt", b"banana bread")
    assert (await settled(kb, doc.id)).status == "failed"
    monkeypatch.undo()
    found = await kb.search(USER, "apple")
    assert "apple pie" in found and "banana" not in found
    await kb.retry(USER, doc.id)
    assert (await settled(kb, doc.id)).status == "ready"
    found = await kb.search(USER, "banana")
    assert "banana bread" in found and "apple pie" not in found


async def test_a_first_write_that_fails_leaves_nothing_of_the_document_to_find(kb, monkeypatch):
    other = await kb.add(USER, "cats.txt", b"cat food")
    await settled(kb, other.id)
    breaking(monkeypatch, SimpleDocumentStore, "persist", 1)
    doc = await kb.add(USER, "apples.txt", b"apple pie")
    assert (await settled(kb, doc.id)).status == "failed"
    monkeypatch.undo()
    assert "apple pie" not in await kb.search(USER, "apple")


async def test_a_write_cut_off_half_way_is_not_taken_for_unchanged_content(kb, monkeypatch):
    doc = await kb.add(USER, "recipe.txt", b"apple pie")
    await settled(kb, doc.id)
    # As when the process is killed: the new chunks are in the table, nothing is rolled back and their hash was never saved.
    monkeypatch.setattr(LanceTable, "restore", lambda *args: None)
    breaking(monkeypatch, SimpleDocumentStore, "persist", 1)
    await kb.add(USER, "recipe.txt", b"banana bread")
    await settled(kb, doc.id)
    monkeypatch.undo()
    await kb.add(USER, "recipe.txt", b"apple pie")
    assert (await settled(kb, doc.id)).status == "ready"
    found = await kb.search(USER, "apple")
    assert "apple pie" in found and "banana" not in found


async def test_a_docstore_that_cannot_be_written_whole_stays_readable(kb, monkeypatch):
    doc = await kb.add(USER, "apples.txt", b"apple pie")
    await settled(kb, doc.id)

    def half(self, persist_path, *args, **kwargs):
        with open(persist_path, "w") as file:
            file.write('{"half')
        raise OSError("disk full")

    monkeypatch.setattr(SimpleDocumentStore, "persist", half)
    await kb.add(USER, "apples.txt", b"apple tart")
    await settled(kb, doc.id)
    monkeypatch.undo()
    await kb.add(USER, "apples.txt", b"apple tart")
    assert (await settled(kb, doc.id)).status == "ready"


async def test_a_failing_cleanup_does_not_fail_what_was_written(kb, monkeypatch):
    doc = await kb.add(USER, "recipe.txt", b"apple pie")
    await settled(kb, doc.id)
    breaking(monkeypatch, LanceTable, "optimize")
    await kb.add(USER, "recipe.txt", b"banana bread")
    assert (await settled(kb, doc.id)).status == "ready"
    assert "banana bread" in await kb.search(USER, "banana")


async def test_an_upload_that_cannot_be_saved_leaves_the_one_being_indexed_alone(kb, embed, monkeypatch):
    embed.gate = asyncio.Event()
    doc = await kb.add(USER, "recipe.txt", b"apple pie")
    await embedding(kb)
    breaking(monkeypatch, Path, "write_bytes")
    with pytest.raises(OSError):
        await kb.add(USER, "recipe.txt", b"banana bread")
    monkeypatch.undo()
    embed.gate.set()
    same = await settled(kb, doc.id)
    assert (same.status, same.size) == ("ready", 9)
    assert "apple pie" in await kb.search(USER, "apple")


async def test_an_upload_that_cannot_be_put_in_place_is_failed_and_not_stuck(kb, monkeypatch):
    doc = await kb.add(USER, "recipe.txt", b"apple pie")
    await settled(kb, doc.id)
    breaking(monkeypatch, os, "replace")
    with pytest.raises(OSError):
        await kb.add(USER, "recipe.txt", b"banana bread")
    monkeypatch.undo()
    [same] = await kb.documents(USER)
    assert (same.status, same.error) == ("failed", "the file could not be saved, upload it again")
    assert "apple pie" in await kb.search(USER, "apple")


async def test_a_delete_whose_caller_gives_up_is_still_finished(kb, monkeypatch):
    doc = await kb.add(USER, "apples.txt", b"apple pie")
    await settled(kb, doc.id)
    erase, started = Knowledge._erase, threading.Event()

    def slow(self, *args):
        started.set()
        time.sleep(0.3)
        erase(self, *args)

    monkeypatch.setattr(Knowledge, "_erase", slow)
    deleting = asyncio.create_task(kb.delete(USER, doc.id))
    await asyncio.to_thread(started.wait, 5)
    deleting.cancel()
    await asyncio.gather(deleting, return_exceptions=True)
    await kb.close()
    assert await kb.documents(USER) == []


def slow_parsing(monkeypatch):
    """Parsing that keeps the file open for a while, as the PDF reader does."""
    started = threading.Event()

    def held(path):
        with path.open("rb") as file:
            started.set()
            time.sleep(0.3)
            return file.read().decode()

    monkeypatch.setattr(lgagent.knowledge, "parse", held)
    return started


async def test_a_document_can_be_updated_while_it_is_being_parsed(kb, monkeypatch):
    started = slow_parsing(monkeypatch)
    doc = await kb.add(USER, "recipe.txt", b"apple pie")
    await asyncio.to_thread(started.wait, 5)
    await kb.add(USER, "recipe.txt", b"banana bread")
    assert (await settled(kb, doc.id)).status == "ready"
    assert "banana bread" in await kb.search(USER, "banana")


async def test_an_upload_whose_caller_gives_up_is_still_indexed(kb, monkeypatch):
    started = slow_parsing(monkeypatch)
    doc = await kb.add(USER, "recipe.txt", b"apple pie")
    await asyncio.to_thread(started.wait, 5)
    adding = asyncio.create_task(kb.add(USER, "recipe.txt", b"banana bread"))
    await asyncio.sleep(0.05)
    adding.cancel()
    await asyncio.gather(adding, return_exceptions=True)
    assert (await settled(kb, doc.id)).status == "ready"
    assert "banana bread" in await kb.search(USER, "banana")


async def test_a_file_that_cannot_be_written_does_not_fail_the_document(kb, monkeypatch):
    doc = await kb.add(USER, "recipe.txt", b"apple pie")
    await settled(kb, doc.id)
    breaking(monkeypatch, Path, "write_bytes")
    with pytest.raises(OSError):
        await kb.add(USER, "recipe.txt", b"banana bread")
    monkeypatch.undo()
    [same] = await kb.documents(USER)
    assert (same.status, same.error) == ("ready", None)


async def test_a_delete_that_fails_does_not_leave_the_content_passing_for_indexed(kb, monkeypatch):
    doc = await kb.add(USER, "apples.txt", b"apple pie")
    await settled(kb, doc.id)
    real = LanceDBVectorStore.delete

    def delete_and_then_fail(self, *args, **kwargs):
        real(self, *args, **kwargs)
        raise OSError("disk full")

    monkeypatch.setattr(LanceDBVectorStore, "delete", delete_and_then_fail)
    with pytest.raises(OSError):
        await kb.delete(USER, doc.id)
    monkeypatch.undo()
    await kb.add(USER, "apples.txt", b"apple pie")
    assert (await settled(kb, doc.id)).status == "ready"
    assert "apple pie" in await kb.search(USER, "apple")


async def test_deleting_removes_what_an_upload_cut_off_left_behind(kb, tmp_path):
    doc = await kb.add(USER, "apples.txt", b"apple pie")
    await settled(kb, doc.id)
    files = tmp_path / "users" / USER / "knowledge" / "files"
    (files / f"{doc.id}.txt.tmp").write_bytes(b"apple tart")
    await kb.delete(USER, doc.id)
    assert list(files.iterdir()) == []


async def test_closing_while_a_parsed_document_is_deleted_still_deletes_it(kb, monkeypatch):
    started = slow_parsing(monkeypatch)
    doc = await kb.add(USER, "apples.txt", b"apple pie")
    await asyncio.to_thread(started.wait, 5)
    deleting = asyncio.create_task(kb.delete(USER, doc.id))
    await asyncio.sleep(0.05)
    await kb.close()
    await deleting
    assert await kb.documents(USER) == []


async def test_a_local_upload_forgets_which_version_bedrock_had(kb):
    doc = await kb.add(USER, "apples.txt", b"apple pie")
    await settled(kb, doc.id)
    await kb._store.update(doc.id, remote_current="v1", remote_all="v1")
    await kb.add(USER, "apples.txt", b"banana bread")
    done = await settled(kb, doc.id)
    assert (done.remote_current, done.remote_all) == (None, "v1")


async def test_a_table_from_before_bedrock_gets_the_new_columns():
    async with aiosqlite.connect(":memory:") as conn:
        await conn.execute(
            "CREATE TABLE documents (id TEXT PRIMARY KEY, user_id TEXT NOT NULL, name TEXT NOT NULL, size INTEGER NOT NULL, status TEXT NOT NULL, "
            "stage TEXT, done INTEGER NOT NULL DEFAULT 0, total INTEGER NOT NULL DEFAULT 0, error TEXT, created_at REAL NOT NULL, "
            "updated_at REAL NOT NULL, indexed INTEGER NOT NULL DEFAULT 0, UNIQUE (user_id, name))"
        )
        store = DocumentStore(conn, asyncio.Lock())
        await store.setup()
        doc = await store.add("d1", USER, "a.txt", 1)
    assert (doc.remote_current, doc.remote_all) == (None, "")
