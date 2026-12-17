from urllib.parse import quote

import pytest

from fakes import FakeModel, KeywordEmbedding, ai
from http_helpers import indexed, serving

BOB = {"X-User-Id": "bob"}


@pytest.fixture
def db(tmp_path):
    return str(tmp_path / "sessions.db")


@pytest.fixture
def root(tmp_path):
    return tmp_path / "agent-data"


def knowledge(db, root, **args):
    return serving(db, FakeModel(respond=lambda m: ai("hi")), root=root, embed_model=KeywordEmbedding(), **args)


async def put(http, name, data, **kwargs):
    return await http.put(f"/knowledge/documents/{quote(name)}", content=data, **kwargs)


async def test_an_upload_returns_at_once_and_is_ready_after_indexing(db, root):
    async with knowledge(db, root) as (http, _):
        response = await put(http, "apples.md", b"# Apples\n\napple pie")
        assert response.status_code == 201
        created = response.json()
        assert (created["name"], created["size"], created["status"]) == ("apples.md", 19, "pending")
        [doc] = await indexed(http)
        assert doc["id"] == created["id"]
        assert (doc["status"], doc["stage"], doc["error"]) == ("ready", None, None)
        assert doc["progress"]["done"] == doc["progress"]["total"] > 0


async def test_a_name_with_spaces_and_chinese_is_kept(db, root):
    async with knowledge(db, root) as (http, _):
        assert (await put(http, "我的 文档.txt", "苹果 apple".encode())).status_code == 201
        assert [d["name"] for d in await indexed(http)] == ["我的 文档.txt"]


async def test_the_same_name_replaces_the_document(db, root):
    async with knowledge(db, root) as (http, _):
        first = (await put(http, "a.txt", b"apple one")).json()
        await indexed(http)
        second = (await put(http, "a.txt", b"apple two")).json()
        assert second["id"] != first["id"]
        assert [d["id"] for d in await indexed(http)] == [second["id"]]


@pytest.mark.parametrize(
    "name, data, why",
    [("virus.exe", b"x", "not a supported type"), ("a.txt", b"", "is empty"), ("a.pdf", b"not a pdf", "not a valid pdf")],
)
async def test_a_file_that_is_not_allowed_is_a_400_with_the_reason(db, root, name, data, why):
    async with knowledge(db, root) as (http, _):
        response = await put(http, name, data)
        assert response.status_code == 400 and why in response.json()["error"]
        assert (await http.get("/knowledge/documents")).json() == {"documents": []}


async def test_a_body_over_the_limit_is_a_413(db, root):
    async with knowledge(db, root, max_document_bytes=10) as (http, _):
        assert (await put(http, "a.txt", b"x" * 11)).status_code == 413
        assert (await put(http, "a.txt", b"x" * 10)).status_code == 201


async def test_a_failed_document_can_be_indexed_again_and_a_ready_one_cannot(db, root):
    async with knowledge(db, root) as (http, _):
        await put(http, "blank.txt", b"   ")
        [doc] = await indexed(http)
        assert (doc["status"], doc["error"]) == ("failed", "no text could be extracted from the document")
        assert (await http.post(f"/knowledge/documents/{doc['id']}/retry")).status_code == 200
        await put(http, "apples.txt", b"apple")
        ready = next(d for d in await indexed(http) if d["name"] == "apples.txt")
        response = await http.post(f"/knowledge/documents/{ready['id']}/retry")
        assert response.status_code == 409 and response.json() == {"error": "only a failed document can be retried"}


async def test_a_document_can_be_deleted_once(db, root):
    async with knowledge(db, root) as (http, _):
        await put(http, "apples.txt", b"apple")
        [doc] = await indexed(http)
        assert (await http.delete(f"/knowledge/documents/{doc['id']}")).status_code == 204
        assert (await http.get("/knowledge/documents")).json() == {"documents": []}
        assert (await http.delete(f"/knowledge/documents/{doc['id']}")).status_code == 404


async def test_the_documents_of_one_user_are_not_found_by_another(db, root):
    async with knowledge(db, root) as (http, _):
        await put(http, "apples.txt", b"apple")
        [doc] = await indexed(http)
        assert (await http.get("/knowledge/documents", headers=BOB)).json() == {"documents": []}
        for method, path in [("DELETE", f"/knowledge/documents/{doc['id']}"), ("POST", f"/knowledge/documents/{doc['id']}/retry")]:
            response = await http.request(method, path, headers=BOB)
            assert (response.status_code, response.json()) == (404, {"error": "not found"})


async def test_every_route_needs_the_user_header(db, root):
    async with knowledge(db, root) as (http, _):
        empty = {"X-User-Id": ""}
        assert (await http.get("/knowledge/documents", headers=empty)).status_code == 401
        assert (await put(http, "a.txt", b"x", headers=empty)).status_code == 401
        assert (await http.delete("/knowledge/documents/d1", headers=empty)).status_code == 401
        assert (await http.post("/knowledge/documents/d1/retry", headers=empty)).status_code == 401


async def test_a_user_id_that_is_not_allowed_is_a_400(db, root):
    async with knowledge(db, root) as (http, _):
        assert (await http.get("/knowledge/documents", headers={"X-User-Id": "a b"})).status_code == 400


async def test_without_a_knowledge_base_every_route_is_a_503(db, root):
    async with serving(db, FakeModel(respond=lambda m: ai("hi")), root=root) as (http, _):
        refused = {"error": "the knowledge base is not configured"}
        for response in [
            await http.get("/knowledge/documents"),
            await put(http, "a.txt", b"x"),
            await http.post("/knowledge/documents/d1/retry"),
            await http.delete("/knowledge/documents/d1"),
        ]:
            assert (response.status_code, response.json()) == (503, refused)


async def test_a_refusal_for_a_missing_knowledge_base_does_not_wait_for_the_body_size(db, root):
    async with serving(db, FakeModel(respond=lambda m: ai("hi")), root=root, max_document_bytes=10) as (http, _):
        assert (await put(http, "a.txt", b"x" * 11)).status_code == 503
