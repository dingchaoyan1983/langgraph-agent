import asyncio

import pytest
from langchain_core.messages import ToolMessage

from fakes import FakeModel, ai, calls, is_subagent
from http_helpers import frames, serving
from lgagent.engine import WrongUser
from lgagent.server import _events, _sse

FORM_ARGS = {"fields": [{"key": "city", "type": "string", "label": "City"}]}


@pytest.fixture
def db(tmp_path):
    return str(tmp_path / "sessions.db")


async def drain(stream):
    return [item async for item in stream]


def hello():
    return FakeModel(respond=lambda m: ai("hello"))


async def test_health_needs_no_user(db):
    async with serving(db, hello()) as (http, _):
        response = await http.get("/health", headers={"X-User-Id": ""})
        assert (response.status_code, response.json()) == (200, {"status": "ok"})


async def test_a_request_without_a_user_is_refused(db):
    async with serving(db, hello()) as (http, _):
        response = await http.get("/sessions/s1/messages", headers={"X-User-Id": ""})
        assert (response.status_code, response.json()) == (401, {"error": "X-User-Id is required"})


@pytest.mark.parametrize(
    "user, session, error",
    [("a/b", "s1", "invalid user id"), ("alice", "s1:c1", "invalid session id")],
)
async def test_malformed_ids_are_refused(db, user, session, error):
    async with serving(db, hello()) as (http, _):
        response = await http.get(f"/sessions/{session}/messages", headers={"X-User-Id": user})
        assert (response.status_code, response.json()) == (400, {"error": error})


async def test_the_history_of_a_session(db):
    async with serving(db, hello()) as (http, engine):
        await drain(engine.send("s1", "hi", user_id="alice"))
        response = await http.get("/sessions/s1/messages")
        assert response.status_code == 200
        assert response.json() == {
            "messages": [
                {"role": "user", "text": "hi"},
                {"role": "assistant", "text": "hello", "tool_calls": []},
            ],
            "form": None,
            "interrupted": False,
        }


async def test_a_session_nobody_used_has_an_empty_history(db):
    async with serving(db, hello()) as (http, _):
        session = (await http.post("/sessions")).json()["session_id"]
        assert (await http.get(f"/sessions/{session}/messages")).json() == {"messages": [], "form": None, "interrupted": False}


async def test_another_user_gets_not_found_and_learns_nothing(db):
    async with serving(db, hello()) as (http, engine):
        await drain(engine.send("s1", "secret", user_id="alice"))
        response = await http.get("/sessions/s1/messages", headers={"X-User-Id": "bob"})
        assert (response.status_code, response.json()) == (404, {"error": "not found"})
        assert "secret" not in response.text


async def test_the_history_carries_the_pending_form(db):
    model = FakeModel(respond=lambda m: calls(("f1", "AskForm", FORM_ARGS)))
    async with serving(db, model) as (http, engine):
        await drain(engine.send("s1", "go", user_id="alice"))
        form = (await http.get("/sessions/s1/messages")).json()["form"]
        assert form == {"form_id": "f1", "fields": [{"key": "city", "type": "string", "label": "City", "options": [], "custom": False}]}


async def test_the_history_of_a_subagent(db):
    def respond(messages):
        if is_subagent(messages):
            return ai("sub done")
        if isinstance(messages[-1], ToolMessage):
            return ai("done")
        return calls(("c1", "Task", {"description": "x", "prompt": "p"}))

    async with serving(db, FakeModel(respond=respond)) as (http, engine):
        await drain(engine.send("s1", "go", user_id="alice"))
        response = await http.get("/sessions/s1/subagents/c1/messages")
        assert [m["text"] for m in response.json()["messages"]] == ["p", "sub done"]
        assert (await http.get("/sessions/s1/subagents/c1/messages", headers={"X-User-Id": "bob"})).status_code == 404


def types(response):
    return [e["type"] for e in frames(response)]


def form_model(answers=None):
    def respond(messages):
        if isinstance(messages[-1], ToolMessage):
            (answers if answers is not None else []).append((messages[-1].status, messages[-1].content))
            return ai("thanks")
        return calls(("f1", "AskForm", FORM_ARGS))

    return FakeModel(respond=respond)


async def test_a_message_streams_the_run_and_ends_it(db):
    async with serving(db, hello()) as (http, _):
        response = await http.post("/sessions/s1/messages", json={"text": "hi"})
        assert response.status_code == 200
        assert response.headers["content-type"].startswith("text/event-stream")
        assert frames(response) == [
            {"type": "text.delta", "data": {"text": "hello"}},
            {"type": "run.done", "data": {}},
        ]


async def test_a_tool_run_streams_the_call_the_result_and_the_answer(db):
    def respond(messages):
        if isinstance(messages[-1], ToolMessage):
            return ai(f"sum={messages[-1].content}")
        return calls(("c1", "add", {"a": 2, "b": 3}))

    async with serving(db, FakeModel(respond=respond)) as (http, _):
        response = await http.post("/sessions/s1/messages", json={"text": "2+3?"})
        assert frames(response) == [
            {"type": "tool.call", "data": {"id": "c1", "name": "add", "args": {"a": 2, "b": 3}, "kind": "builtin"}},
            {"type": "tool.result", "data": {"id": "c1", "name": "add", "content": "5", "status": "success", "kind": "builtin"}},
            {"type": "text.delta", "data": {"text": "sum=5"}},
            {"type": "run.done", "data": {}},
        ]


async def test_a_form_pauses_the_run_and_a_reply_continues_it(db):
    answers = []
    async with serving(db, form_model(answers)) as (http, _):
        first = frames(await http.post("/sessions/s1/messages", json={"text": "go"}))
        assert [e["type"] for e in first] == ["tool.call", "form.requested", "run.done"]
        assert first[1]["data"]["form_id"] == "f1"
        second = await http.post("/sessions/s1/form/reply", json={"answer": {"city": "Paris"}})
        assert types(second) == ["tool.result", "text.delta", "run.done"]
        assert answers == [("success", '{"city": "Paris"}')]
        assert (await http.get("/sessions/s1/messages")).json()["form"] is None


async def test_a_form_can_be_cancelled(db):
    answers = []
    async with serving(db, form_model(answers)) as (http, _):
        await http.post("/sessions/s1/messages", json={"text": "go"})
        response = await http.post("/sessions/s1/form/cancel", json={"message": "no thanks"})
        assert types(response) == ["tool.result", "text.delta", "run.done"]
        assert answers == [("error", "User cancelled this question: no thanks")]


async def test_a_form_can_be_cancelled_without_a_body(db):
    answers = []
    async with serving(db, form_model(answers)) as (http, _):
        await http.post("/sessions/s1/messages", json={"text": "go"})
        assert (await http.post("/sessions/s1/form/cancel")).status_code == 200
        assert answers == [("error", "User cancelled this question: User cancelled this question")]


@pytest.mark.parametrize(
    "request_body",
    [{"content": b"not json"}, {"json": []}, {"json": {}}, {"json": {"text": "  "}}, {"json": {"text": 5}}],
)
async def test_a_bad_message_body_is_refused(db, request_body):
    async with serving(db, hello()) as (http, _):
        response = await http.post("/sessions/s1/messages", **request_body)
        assert response.status_code == 400 and "error" in response.json()


@pytest.mark.parametrize("request_body", [{"json": {}}, {"json": {"answer": []}}, {"content": b"["}])
async def test_a_bad_reply_body_is_refused(db, request_body):
    async with serving(db, form_model()) as (http, _):
        await http.post("/sessions/s1/messages", json={"text": "go"})
        assert (await http.post("/sessions/s1/form/reply", **request_body)).status_code == 400


async def test_an_answer_that_does_not_fit_the_form_is_refused_and_the_form_stays(db):
    async with serving(db, form_model()) as (http, _):
        await http.post("/sessions/s1/messages", json={"text": "go"})
        response = await http.post("/sessions/s1/form/reply", json={"answer": {"city": 5}})
        assert response.status_code == 400 and "city" in response.json()["error"]
        assert (await http.get("/sessions/s1/messages")).json()["form"]["form_id"] == "f1"


@pytest.mark.parametrize(
    "path, body, error",
    [
        ("/sessions/s1/messages", {"text": "again"}, "a form is waiting for an answer"),
        ("/sessions/{other}/form/reply", {"answer": {}}, "no form is waiting for an answer"),
        ("/sessions/{other}/form/cancel", {}, "no form is waiting for an answer"),
        ("/sessions/{other}/resume", None, "nothing to resume"),
    ],
)
async def test_a_request_the_session_cannot_take_is_a_conflict(db, path, body, error):
    async with serving(db, form_model()) as (http, _):
        await http.post("/sessions/s1/messages", json={"text": "go"})
        other = (await http.post("/sessions")).json()["session_id"]  # a Session with no form and nothing to resume
        response = await http.post(path.format(other=other), json=body)
        assert (response.status_code, response.json()) == (409, {"error": error})


async def test_another_user_cannot_use_a_session(db):
    async with serving(db, form_model()) as (http, _):
        await http.post("/sessions/s1/messages", json={"text": "go"})
        bob = {"X-User-Id": "bob"}
        for path, body in [("/sessions/s1/messages", {"text": "x"}), ("/sessions/s1/form/reply", {"answer": {"city": "x"}}), ("/sessions/s1/resume", None)]:
            response = await http.post(path, json=body, headers=bob)
            assert (response.status_code, response.json()) == (404, {"error": "not found"})
        assert (await http.get("/sessions/s1/events", headers=bob)).status_code == 404


async def test_a_session_has_one_run_at_a_time(db):
    async with serving(db, FakeModel(respond=lambda m: ai("slow"), agent_delay=0.5)) as (http, _):
        first = asyncio.create_task(http.post("/sessions/s1/messages", json={"text": "a"}))
        await asyncio.sleep(0.2)
        response = await http.post("/sessions/s1/messages", json={"text": "b"})
        assert (response.status_code, response.json()) == (409, {"error": "the session is busy"})
        assert types(await first) == ["text.delta", "run.done"]


async def test_a_second_client_can_follow_a_run_from_its_start(db):
    async with serving(db, FakeModel(respond=lambda m: ai("slow"), agent_delay=0.5)) as (http, _):
        first = asyncio.create_task(http.post("/sessions/s1/messages", json={"text": "a"}))
        await asyncio.sleep(0.2)
        follower = await http.get("/sessions/s1/events")
        assert frames(follower) == frames(await first)
        assert types(follower) == ["text.delta", "run.done"]


async def test_following_a_session_without_a_run_just_ends(db):
    async with serving(db, hello()) as (http, _):
        session = (await http.post("/sessions")).json()["session_id"]
        assert frames(await http.get(f"/sessions/{session}/events")) == [{"type": "run.done", "data": {}}]


async def test_a_failing_run_ends_the_stream_with_the_type_of_the_error(db):
    def respond(messages):
        raise RuntimeError("TOPSECRET")

    async with serving(db, FakeModel(respond=respond)) as (http, _):
        response = await http.post("/sessions/s1/messages", json={"text": "go"})
        assert response.status_code == 200
        assert frames(response) == [{"type": "run.error", "data": {"error": "RuntimeError"}}]
        assert "TOPSECRET" not in response.text


async def test_an_interrupted_run_is_reported_and_can_be_resumed(db):
    def respond(messages):
        if is_subagent(messages):
            return ai("sub done")
        if isinstance(messages[-1], ToolMessage):
            return ai("all done")
        return calls(("t1", "Task", {"description": "x", "prompt": "p"}))

    async with serving(db, FakeModel(respond=respond, subagent_delay=5)) as (_, engine):
        stream = engine.send("s1", "go", user_id="alice")
        async for mode, chunk in stream:
            if mode == "custom" and chunk["event"] == "task.started":
                break
        await stream.aclose()
    async with serving(db, FakeModel(respond=respond)) as (http, _):
        assert (await http.get("/sessions/s1/messages")).json()["interrupted"] is True
        response = await http.post("/sessions/s1/resume")
        assert types(response)[-2:] == ["text.delta", "run.done"]
        assert (await http.get("/sessions/s1/messages")).json()["interrupted"] is False


async def test_a_body_nested_too_deeply_for_json_is_refused_not_a_server_error(db):
    async with serving(db, hello()) as (http, _):
        response = await http.post("/sessions/s1/messages", content=b"[" * 200000)
        assert response.status_code == 400 and "error" in response.json()


def a_source(*items, then=None, closed=None):
    async def source():
        try:
            for item in items:
                yield item
            if then:
                raise then
        finally:
            if closed is not None:
                closed.append(True)

    return source()


STARTED = ("custom", {"event": "task.started", "id": "t1", "description": "d"})


async def test_a_refusal_before_the_first_event_escapes_so_it_can_be_an_error_response():
    with pytest.raises(WrongUser):
        await anext(_events(a_source(then=WrongUser("s1"))))


async def test_a_refusal_after_the_first_event_is_an_ordinary_run_error():
    events = [e["type"] async for e in _events(a_source(STARTED, then=WrongUser("s1")))]
    assert events == ["task.started", "run.error"]


async def test_leaving_a_stream_closes_the_source_behind_it():
    closed = []
    events = _events(a_source(STARTED, STARTED, closed=closed))
    await anext(events)
    await events.aclose()
    assert closed == [True]


async def test_a_response_that_is_dropped_closes_the_source_behind_it():
    closed = []
    response = await _sse(a_source(STARTED, STARTED, closed=closed))
    await anext(aiter(response.body_iterator))
    await response.body_iterator.aclose()
    assert closed == [True]


@pytest.mark.parametrize("path", ["/sessions/s1/form/reply", "/sessions/s1/form/cancel", "/mcp/demo/authorize/complete"])
async def test_routes_that_take_small_bodies_refuse_large_ones(db, path):
    async with serving(db, hello()) as (http, _):
        await http.post("/sessions/s1/messages", json={"text": "hi"})  # the Session has to exist for its routes to be reached
        response = await http.post(path, json={"answer": {"x": "y" * 70_000}, "message": "y" * 70_000, "callback_url": "y" * 70_000})
        assert (response.status_code, response.json()) == (413, {"error": "the body is too large"})


async def test_the_history_says_what_kind_of_tool_each_call_and_result_was(db):
    def respond(messages):
        if isinstance(messages[-1], ToolMessage):
            return ai("done")
        return calls(("c1", "add", {"a": 2, "b": 3}), ("c2", "Task", {"description": "x", "prompt": "p"}), ("c3", "nope", {}))

    def sub_answer(messages):
        return ai("sub done") if is_subagent(messages) else respond(messages)

    async with serving(db, FakeModel(respond=sub_answer)) as (http, _):
        await http.post("/sessions/s1/messages", json={"text": "go"})
        messages = (await http.get("/sessions/s1/messages")).json()["messages"]
        assert [(c["name"], c["kind"]) for c in messages[1]["tool_calls"]] == [("add", "builtin"), ("Task", "subagent"), ("nope", "unknown")]
        assert sorted((m["name"], m["kind"]) for m in messages if m["role"] == "tool") == [("Task", "subagent"), ("add", "builtin"), ("nope", "unknown")]
