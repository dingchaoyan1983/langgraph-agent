import asyncio

import aiosqlite
import pytest

from lgagent.documents import SCHEMA, DocumentExists, DocumentStore


@pytest.fixture
async def store():
    async with aiosqlite.connect(":memory:") as conn:
        documents = DocumentStore(conn, asyncio.Lock())
        await documents.setup()
        yield documents


async def test_a_new_document_is_pending_and_the_newest_is_listed_first(store):
    first = await store.add("d1", "alice", "a.txt", 10)
    await store.add("d2", "alice", "b.txt", 20)
    assert (first.status, first.stage, first.done, first.total, first.error) == ("pending", None, 0, 0, None)
    assert [d.name for d in await store.documents("alice")] == ["b.txt", "a.txt"]
    assert first.as_dict() == {
        "id": "d1",
        "name": "a.txt",
        "size": 10,
        "status": "pending",
        "stage": None,
        "progress": {"done": 0, "total": 0},
        "error": None,
        "created_at": first.created_at,
        "updated_at": first.updated_at,
    }


async def test_a_name_is_taken_once_per_user(store):
    await store.add("d1", "alice", "a.txt", 1)
    with pytest.raises(DocumentExists):
        await store.add("d2", "alice", "a.txt", 1)
    await store.add("d3", "bob", "a.txt", 1)
    assert [d.id for d in await store.documents("bob")] == ["d3"]


async def test_a_document_is_found_by_id_and_by_name_for_its_own_user_only(store):
    await store.add("d1", "alice", "a.txt", 1)
    assert (await store.get("alice", "d1")).name == "a.txt"
    assert (await store.find("alice", "a.txt")).id == "d1"
    assert await store.get("bob", "d1") is None
    assert await store.find("bob", "a.txt") is None
    assert await store.count("alice") == 1 and await store.count("bob") == 0


async def test_an_update_changes_only_the_fields_it_names(store):
    await store.add("d1", "alice", "a.txt", 1)
    await store.update("d1", status="indexing", stage="embedding", total=21)
    await store.update("d1", done=10)
    doc = await store.get("alice", "d1")
    assert (doc.status, doc.stage, doc.done, doc.total, doc.error) == ("indexing", "embedding", 10, 21, None)
    assert doc.updated_at >= doc.created_at


async def test_delete_removes_the_row(store):
    await store.add("d1", "alice", "a.txt", 1)
    await store.delete("d1")
    assert await store.documents("alice") == []
    await store.add("d2", "alice", "a.txt", 1)  # the name is free again


async def test_a_table_from_before_the_index_format_changed_asks_for_its_ready_documents_to_be_indexed_again():
    async with aiosqlite.connect(":memory:") as conn:
        await conn.execute(SCHEMA.replace("    indexed INTEGER NOT NULL DEFAULT 0,\n", ""))
        for doc_id, status in [("r", "ready"), ("f", "failed")]:
            await conn.execute("INSERT INTO documents (id, user_id, name, size, status, created_at, updated_at) VALUES (?, 'alice', ?, 1, ?, 0, 0)", (doc_id, doc_id, status))
        documents = DocumentStore(conn, asyncio.Lock())
        await documents.setup()
        await documents.setup()  # a second start changes nothing
        got = {d.id: (d.status, d.error, d.indexed) for d in await documents.documents("alice")}
    assert got == {"r": ("failed", "the index format changed, retry to index it again", 0), "f": ("failed", None, 0)}


async def test_what_a_restart_interrupted_is_failed_and_what_is_done_stays(store):
    for doc_id, status in [("p", "pending"), ("i", "indexing"), ("r", "ready"), ("f", "failed")]:
        await store.add(doc_id, "alice", f"{doc_id}.txt", 1)
        await store.update(doc_id, status=status)
    await store.fail_unfinished()
    got = {d.id: (d.status, d.error) for d in await store.documents("alice")}
    assert got == {
        "p": ("failed", "interrupted by a restart"),
        "i": ("failed", "interrupted by a restart"),
        "r": ("ready", None),
        "f": ("failed", None),
    }
