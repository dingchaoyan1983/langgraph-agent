import base64

import pytest

from fakes import FakeModel, ai
from http_helpers import serving, user_message
from lgagent.engine import Engine
from lgagent.server import create_app

BOB = {"X-User-Id": "bob"}
NOT_FOUND = (404, {"error": "not found"})

# Every route that works on an existing Session, with a body that is valid for it.
ROUTES = [
    ("GET", "/sessions/{id}/messages", None),
    ("GET", "/sessions/{id}/subagents/t1/messages", None),
    ("GET", "/sessions/{id}/events", None),
    ("POST", "/sessions/{id}/resume", None),
    ("POST", "/sessions/{id}/form/reply", {"answer": {}}),
    ("POST", "/sessions/{id}/form/cancel", {}),
    ("POST", "/sessions/{id}/interrupt", None),
]


@pytest.fixture
def db(tmp_path):
    return str(tmp_path / "sessions.db")


def hello():
    return FakeModel(respond=lambda m: ai("hello"))


async def call(http, method, path, body, headers=None):
    response = await http.request(method, path, json=body, headers=headers)
    return response.status_code, response.json()


@pytest.mark.parametrize("method, path, body", ROUTES)
async def test_a_session_that_does_not_exist_is_not_found_on_every_route(db, method, path, body):
    async with serving(db, hello()) as (http, _):
        assert await call(http, method, path.format(id="nope"), body) == NOT_FOUND


@pytest.mark.parametrize("method, path, body", ROUTES)
async def test_someone_elses_session_looks_exactly_like_one_that_does_not_exist(db, method, path, body):
    async with serving(db, hello()) as (http, _):
        await http.post("/sessions/s1/chat", json=user_message("secret"))
        theirs = await http.request(method, path.format(id="s1"), json=body, headers=BOB)
        missing = await http.request(method, path.format(id="nope"), json=body, headers=BOB)
        assert (theirs.status_code, theirs.json()) == NOT_FOUND
        assert (theirs.status_code, theirs.content, dict(theirs.headers)) == (missing.status_code, missing.content, dict(missing.headers))


async def test_the_owner_still_reaches_a_session_that_has_never_been_used(db):
    async with serving(db, hello()) as (http, _):
        session = (await http.post("/sessions")).json()["session_id"]
        assert (await http.get(f"/sessions/{session}/messages")).status_code == 200
        assert (await http.get(f"/sessions/{session}/events")).status_code == 204  # nothing to follow
        assert (await http.post(f"/sessions/{session}/interrupt")).status_code == 204
        assert (await http.post(f"/sessions/{session}/resume")).status_code == 409


async def test_a_session_with_a_conversation_but_no_owner_cannot_be_read_by_anyone(db):
    async with serving(db, hello()) as (http, engine):
        await http.post("/sessions/old/chat", json=user_message("left over from before owners were recorded"))
        await engine._sessions.delete("old")  # what a Session from before the registry looks like to a running engine
        for headers in (None, BOB):
            response = await http.get("/sessions/old/messages", headers=headers)
            assert (response.status_code, response.json()) == NOT_FOUND
            assert "left over" not in response.text


async def test_sending_still_creates_the_session_it_names(db):
    async with serving(db, hello()) as (http, _):
        assert (await http.post("/sessions/fresh/chat", json=user_message("hi"))).status_code == 200
        assert (await http.get("/sessions/fresh/messages")).status_code == 200


async def test_malformed_ids_are_still_a_bad_request_not_a_not_found(db):
    async with serving(db, hello()) as (http, _):
        response = await http.get("/sessions/s1:c1/messages")
        assert (response.status_code, response.json()) == (400, {"error": "invalid session id"})


@pytest.mark.parametrize("method, path, body", ROUTES)
@pytest.mark.parametrize("headers", [None, BOB], ids=["its former owner", "somebody else"])
async def test_a_conversation_with_no_recorded_owner_looks_like_one_that_does_not_exist_on_every_route(db, method, path, body, headers):
    async with serving(db, hello()) as (http, engine):
        await http.post("/sessions/old/chat", json=user_message("left over from before owners were recorded"))
        await engine._sessions.delete("old")
        theirs = await http.request(method, path.format(id="old"), json=body, headers=headers)
        missing = await http.request(method, path.format(id="nope"), json=body, headers=headers)
        assert (theirs.status_code, theirs.content, dict(theirs.headers)) == (missing.status_code, missing.content, dict(missing.headers))
        assert theirs.status_code == 404 and "left over" not in theirs.text


@pytest.mark.parametrize("headers", [None, BOB], ids=["its former owner", "somebody else"])
async def test_a_file_of_a_conversation_with_no_recorded_owner_cannot_be_fetched(db, headers):
    async with serving(db, hello()) as (http, engine):
        file = {"name": "n.txt", "data": base64.b64encode(b"left over").decode()}
        await http.post("/sessions/old/chat", json=user_message("see", file))
        attachment = (await http.get("/sessions/old/messages")).json()["messages"][0]["parts"][1]["providerMetadata"]["lgagent"]["id"]
        await engine._sessions.delete("old")
        for suffix in ("", "/preview"):
            response = await http.get(f"/sessions/old/attachments/{attachment}{suffix}", headers=headers)
            assert (response.status_code, response.json()) == NOT_FOUND


async def test_every_route_on_a_session_hides_whether_it_exists_except_the_one_that_creates_it(db):
    """So that a route added later cannot forget the check."""
    async with serving(db, hello()) as (http, engine):
        routes = [r for r in create_app(lambda: Engine.open(db, hello())).routes if "{session_id}" in r.path]
        assert len(routes) >= 11  # the list below would otherwise quietly shrink to nothing
        for route in routes:
            for method in sorted(route.methods - {"HEAD"}):
                if (method, route.path) == ("POST", "/sessions/{session_id}/chat"):
                    continue  # sending is what creates a Session
                path = route.path.format(session_id="nope", subagent_id="t1", attachment_id="a1")
                response = await http.request(method, path, json={})
                assert (response.status_code, response.json()) == NOT_FOUND, f"{method} {route.path}"
