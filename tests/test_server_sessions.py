import asyncio

import pytest

from fakes import FakeModel, ai, three_subagents
from http_helpers import frames, serving, types, user_message

BOB = {"X-User-Id": "bob"}


@pytest.fixture
def db(tmp_path):
    return str(tmp_path / "sessions.db")


def hello():
    return FakeModel(respond=lambda m: ai("hello"))


def slow(delay=5.0):
    return FakeModel(respond=lambda m: ai("late"), agent_delay=delay)


async def test_a_session_is_created_empty_and_belongs_to_its_user(db):
    async with serving(db, hello()) as (http, _):
        response = await http.post("/sessions")
        assert response.status_code == 201
        session = response.json()["session_id"]
        assert (await http.get(f"/sessions/{session}/messages")).json()["messages"] == []
        assert (await http.get(f"/sessions/{session}/messages", headers=BOB)).status_code == 404
        assert (await http.post(f"/sessions/{session}/messages", json=user_message("mine"), headers=BOB)).status_code == 404
        listed = (await http.get("/sessions")).json()["sessions"]
        assert [(s["id"], s["title"], s["running"]) for s in listed] == [(session, "", False)]


async def test_the_list_shows_title_and_times_and_only_the_users_own(db):
    async with serving(db, hello()) as (http, _):
        await http.post("/sessions/s1/messages", json=user_message("plan a trip"))
        await http.post("/sessions/s2/messages", json=user_message("other"), headers=BOB)
        [item] = (await http.get("/sessions")).json()["sessions"]
        assert (item["id"], item["title"]) == ("s1", "plan a trip")
        assert item["created_at"].endswith("+00:00") and item["updated_at"] >= item["created_at"]
        assert [s["id"] for s in (await http.get("/sessions", headers=BOB)).json()["sessions"]] == ["s2"]


async def test_the_list_is_paged_with_a_cursor(db):
    async with serving(db, hello()) as (http, _):
        for n in range(5):
            await http.post(f"/sessions/s{n}/messages", json=user_message(f"m{n}"))
        seen, cursor = [], None
        while True:
            body = (await http.get("/sessions", params={"limit": 2, **({"cursor": cursor} if cursor else {})})).json()
            seen += [s["id"] for s in body["sessions"]]
            cursor = body["next_cursor"]
            if cursor is None:
                break
        assert sorted(seen) == ["s0", "s1", "s2", "s3", "s4"] and len(seen) == 5


@pytest.mark.parametrize("params, error", [({"cursor": "!!!"}, "invalid cursor"), ({"limit": "0"}, "limit must be a positive integer"), ({"limit": "x"}, "limit must be a positive integer"), ({"limit": "9" * 5000}, "limit must be a positive integer"), ({"limit": "1234567890"}, "limit must be a positive integer")])
async def test_a_bad_cursor_or_limit_is_refused(db, params, error):
    async with serving(db, hello()) as (http, _):
        response = await http.get("/sessions", params=params)
        assert (response.status_code, response.json()) == (400, {"error": error})


async def test_an_empty_cursor_means_the_first_page(db):
    async with serving(db, hello()) as (http, _):
        await http.post("/sessions/s1/messages", json=user_message("hi"))
        response = await http.get("/sessions?limit=20&cursor=")
        assert response.status_code == 200 and [s["id"] for s in response.json()["sessions"]] == ["s1"]


async def test_the_session_routes_need_a_user(db):
    async with serving(db, hello()) as (http, _):
        nobody = {"X-User-Id": ""}
        assert (await http.post("/sessions", headers=nobody)).status_code == 401
        assert (await http.get("/sessions", headers=nobody)).status_code == 401
        assert (await http.delete("/sessions/s1", headers=nobody)).status_code == 401
        assert (await http.post("/sessions/s1/interrupt", headers=nobody)).status_code == 401


async def test_a_session_can_be_deleted(db):
    async with serving(db, hello()) as (http, _):
        await http.post("/sessions/s1/messages", json=user_message("hi"))
        assert (await http.delete("/sessions/s1")).status_code == 204
        assert (await http.get("/sessions/s1/messages")).status_code == 404  # gone, like a Session that never was
        assert (await http.get("/sessions")).json()["sessions"] == []


async def test_deleting_what_is_missing_or_not_yours_is_not_found(db):
    async with serving(db, hello()) as (http, _):
        await http.post("/sessions/s1/messages", json=user_message("hi"))
        for session, headers in [("nope", None), ("s1", BOB)]:
            response = await http.delete(f"/sessions/{session}", headers=headers)
            assert (response.status_code, response.json()) == (404, {"error": "not found"})
        assert (await http.get("/sessions/s1/messages")).json()["messages"] != []
        assert (await http.delete("/sessions/s1:c1")).status_code == 400


async def test_a_session_with_a_run_is_not_deleted(db):
    async with serving(db, slow(0.5)) as (http, _):
        running = asyncio.create_task(http.post("/sessions/s1/messages", json=user_message("go")))
        await asyncio.sleep(0.2)
        response = await http.delete("/sessions/s1")
        assert (response.status_code, response.json()) == (409, {"error": "the session is busy"})
        await running
        assert (await http.delete("/sessions/s1")).status_code == 204


async def test_interrupting_ends_the_stream_with_run_interrupted(db):
    async with serving(db, slow()) as (http, _):
        running = asyncio.create_task(http.post("/sessions/s1/messages", json=user_message("go")))
        await asyncio.sleep(0.3)
        assert (await http.post("/sessions/s1/interrupt")).status_code == 204
        response = await running
        assert response.status_code == 200
        assert frames(response) == [{"type": "start", "messageId": frames(response)[0]["messageId"]}, {"type": "abort", "reason": "interrupted"}]
        assert (await http.get("/sessions")).json()["sessions"][0]["running"] is False


async def test_interrupting_tells_the_client_which_subagents_were_stopped(db):
    async with serving(db, three_subagents()) as (http, _):
        running = asyncio.create_task(http.post("/sessions/s1/messages", json=user_message("go")))
        await asyncio.sleep(0.5)
        await http.post("/sessions/s1/interrupt")
        sent = frames(await running)
        assert sent[-1] == {"type": "abort", "reason": "interrupted"}
        assert sorted(f["id"] for f in sent if f["type"] == "data-subagent" and f["data"]["status"] == "stopped") == ["t2", "t3"]


async def test_a_follower_sees_the_interrupt_too(db):
    async with serving(db, slow()) as (http, _):
        running = asyncio.create_task(http.post("/sessions/s1/messages", json=user_message("go")))
        await asyncio.sleep(0.3)
        follower = asyncio.create_task(http.get("/sessions/s1/events"))
        await asyncio.sleep(0.2)
        await http.post("/sessions/s1/interrupt")
        assert types(await follower) == types(await running) == ["start", "abort"]


async def test_interrupting_a_session_without_a_run_does_nothing(db):
    async with serving(db, hello()) as (http, _):
        await http.post("/sessions/s1/messages", json=user_message("hi"))
        assert (await http.post("/sessions/s1/interrupt")).status_code == 204


async def test_only_the_owner_can_interrupt(db):
    async with serving(db, slow()) as (http, _):
        running = asyncio.create_task(http.post("/sessions/s1/messages", json=user_message("go")))
        await asyncio.sleep(0.3)
        response = await http.post("/sessions/s1/interrupt", headers=BOB)
        assert (response.status_code, response.json()) == (404, {"error": "not found"})
        assert (await http.get("/sessions")).json()["sessions"][0]["running"] is True
        await http.post("/sessions/s1/interrupt")
        await running
