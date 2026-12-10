import pytest

from fakes import FakeModel, ai, summarizing
from http_helpers import serving, user_message
from lgagent.compaction import SUMMARY_PROMPT


@pytest.fixture
def db(tmp_path):
    return str(tmp_path / "sessions.db")


async def test_compressing_adds_a_summary_to_the_conversation(db):
    model, _ = summarizing()
    async with serving(db, model) as (http, _):
        await http.post("/sessions/s1/chat", json=user_message("hi"))
        done = await http.post("/sessions/s1/compact")
        assert done.status_code == 204
        messages = (await http.get("/sessions/s1/messages")).json()["messages"]
        assert [m["role"] for m in messages] == ["user", "assistant", "system"]
        assert messages[-1]["parts"] == [{"type": "data-summary", "data": {"text": "S1"}}]


async def test_compressing_twice_in_a_row_is_refused_with_its_reason(db):
    model, _ = summarizing()
    async with serving(db, model) as (http, _):
        await http.post("/sessions/s1/chat", json=user_message("hi"))
        await http.post("/sessions/s1/compact")
        again = await http.post("/sessions/s1/compact")
        assert again.status_code == 409
        assert again.json() == {"error": "nothing to compress"}


async def test_a_summary_that_cannot_be_written_is_a_502_that_says_nothing_of_why(db):
    def respond(messages):
        if messages[0].content == SUMMARY_PROMPT:
            raise RuntimeError("secret url")
        return ai("reply")

    async with serving(db, FakeModel(respond=respond)) as (http, _):
        await http.post("/sessions/s1/chat", json=user_message("hi"))
        failed = await http.post("/sessions/s1/compact")
        assert failed.status_code == 502
        assert failed.json() == {"error": "could not compress the conversation"}


async def test_another_users_session_is_not_found(db):
    model, _ = summarizing()
    async with serving(db, model) as (http, _):
        await http.post("/sessions/s1/chat", json=user_message("hi"))
        stranger = await http.post("/sessions/s1/compact", headers={"X-User-Id": "bob"})
        assert stranger.status_code == 404
