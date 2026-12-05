import json

import pytest

from fakes import FakeModel, ai
from http_helpers import frames, serving
from lgagent.topics import DEFAULT_REFUSAL


@pytest.fixture
def db(tmp_path):
    return str(tmp_path / "sessions.db")


@pytest.fixture
def root(tmp_path):
    folder = tmp_path / "agent-data"
    (folder / "global").mkdir(parents=True)
    (folder / "global" / "topics.md").write_text("Cloud product questions.", encoding="utf-8")
    return folder


def judge(allowed):
    return FakeModel(respond=lambda messages: ai(json.dumps({"allowed": allowed, "reason": "r"})))


def agent():
    return FakeModel(respond=lambda messages: ai("hello"))


async def test_a_blocked_message_streams_the_refusal_and_ends_normally(db, root):
    async with serving(db, agent(), guard_model=judge(False), root=root) as (http, _):
        response = await http.post("/sessions/s1/messages", json={"text": "will it rain?"})
        assert response.status_code == 200
        assert frames(response) == [{"type": "topic.blocked", "data": {"text": DEFAULT_REFUSAL}}, {"type": "run.done", "data": {}}]
        history = (await http.get("/sessions/s1/messages")).json()["messages"]
    assert history[0] == {"role": "user", "text": "will it rain?"}
    assert history[1]["blocked"] is True and history[1]["text"] == DEFAULT_REFUSAL


async def test_an_allowed_message_streams_as_before_and_its_reply_is_not_marked(db, root):
    async with serving(db, agent(), guard_model=judge(True), root=root) as (http, _):
        events = frames(await http.post("/sessions/s1/messages", json={"text": "resize my ECS"}))
        history = (await http.get("/sessions/s1/messages")).json()["messages"]
    assert "topic.blocked" not in [e["type"] for e in events] and events[-1]["type"] == "run.done"
    assert "blocked" not in history[1]


async def test_a_failed_check_ends_the_stream_with_its_error_name(db, root):
    def boom(messages):
        raise RuntimeError("down")

    async with serving(db, agent(), guard_model=FakeModel(respond=boom), root=root) as (http, _):
        response = await http.post("/sessions/s1/messages", json={"text": "hi"})
    assert response.status_code == 200
    assert frames(response) == [{"type": "run.error", "data": {"error": "TopicCheckFailed"}}]
