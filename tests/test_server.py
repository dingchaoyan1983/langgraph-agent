import asyncio

import pytest
from langchain_core.messages import ToolMessage

from fakes import FakeModel, ai, calls, is_subagent
from http_helpers import frames, serving, types, user_message
from lgagent.engine import WrongUser
from lgagent.server import _sse
from lgagent.ui_stream import encode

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


async def test_fastapi_default_docs_and_openapi_are_available(db):
    async with serving(db, hello()) as (http, _):
        assert (await http.get("/docs")).status_code == 200
        assert (await http.get("/redoc")).status_code == 200
        schema = (await http.get("/openapi.json")).json()
        assert "/sessions/{session_id}/chat" in schema["paths"]
        operation = schema["paths"]["/sessions/{session_id}/chat"]["post"]
        chat_parameters = {parameter["name"]: parameter for parameter in operation["parameters"]}
        assert chat_parameters["session_id"]["in"] == "path" and chat_parameters["session_id"]["required"] is True
        assert chat_parameters["X-User-Id"]["in"] == "header" and chat_parameters["X-User-Id"]["required"] is True
        request_body = operation["requestBody"]
        assert "messages" in request_body["content"]["application/json"]["schema"]["properties"]
        validation_schema = operation["responses"]["422"]["content"]["application/json"]["schema"]
        assert validation_schema["required"] == ["detail"]
        assert validation_schema["properties"]["detail"]["type"] == "array"
        list_parameters = schema["paths"]["/sessions"]["get"]["parameters"]
        assert {parameter["name"] for parameter in list_parameters} == {"limit", "cursor", "X-User-Id"}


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
        [user, reply] = response.json()["messages"]
        assert user["role"] == "user" and user["parts"] == [{"type": "text", "text": "hi"}]
        assert reply == {"id": f"a-{user['id']}", "role": "assistant", "parts": [{"type": "step-start"}, {"type": "text", "text": "hello"}]}
        assert response.json()["interrupted"] is False


async def test_a_session_nobody_used_has_an_empty_history(db):
    async with serving(db, hello()) as (http, _):
        session = (await http.post("/sessions")).json()["session_id"]
        assert (await http.get(f"/sessions/{session}/messages")).json() == {"messages": [], "interrupted": False}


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
        [_, reply] = (await http.get("/sessions/s1/messages")).json()["messages"]
        asking = next(p for p in reply["parts"] if p["type"] == "tool-AskForm")
        assert (asking["toolCallId"], asking["state"], asking["input"]) == ("f1", "input-available", FORM_ARGS)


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
        assert [p["text"] for m in response.json()["messages"] for p in m["parts"] if p["type"] == "text"] == ["p", "sub done"]
        assert (await http.get("/sessions/s1/subagents/c1/messages", headers={"X-User-Id": "bob"})).status_code == 404


def form_model(answers=None, delay=0):
    def respond(messages):
        if isinstance(messages[-1], ToolMessage):
            (answers if answers is not None else []).append((messages[-1].status, messages[-1].content))
            return ai("thanks")
        return calls(("f1", "AskForm", FORM_ARGS))

    return FakeModel(respond=respond, agent_delay=delay)


async def test_a_message_streams_the_run_and_ends_it(db):
    async with serving(db, hello()) as (http, _):
        response = await http.post("/sessions/s1/chat", json=user_message("hi"))
        assert response.status_code == 200
        assert response.headers["content-type"].startswith("text/event-stream")
        assert response.headers["x-vercel-ai-ui-message-stream"] == "v1"
        assert types(response) == ["start", "text-delta", "finish"]
        assert frames(response)[0]["messageId"].startswith("a-")
        assert next(f for f in frames(response) if f["type"] == "text-delta")["delta"] == "hello"


async def test_the_old_messages_route_no_longer_accepts_a_post(db):
    async with serving(db, hello()) as (http, _):
        assert (await http.post("/sessions/s1/messages", json=user_message("hi"))).status_code == 405


async def test_a_tool_run_streams_the_call_the_result_and_the_answer(db, builtin_add):
    def respond(messages):
        if isinstance(messages[-1], ToolMessage):
            return ai(f"sum={messages[-1].content}")
        return calls(("c1", "add", {"a": 2, "b": 3}))

    async with serving(db, FakeModel(respond=respond)) as (http, _):
        response = await http.post("/sessions/s1/chat", json=user_message("2+3?"))
        sent = frames(response)
        assert types(response) == ["start", "tool-input-start", "tool-input-available", "tool-output-available", "text-delta", "finish"]
        assert next(f for f in sent if f["type"] == "tool-input-available") == {
            "type": "tool-input-available",
            "toolCallId": "c1",
            "toolName": "add",
            "input": {"a": 2, "b": 3},
            "providerMetadata": {"lgagent": {"kind": "builtin"}},
        }
        assert next(f for f in sent if f["type"] == "tool-output-available")["output"] == "5"
        assert next(f for f in sent if f["type"] == "text-delta")["delta"] == "sum=5"


async def test_a_form_pauses_the_run_and_a_reply_continues_it(db):
    answers = []
    async with serving(db, form_model(answers)) as (http, _):
        first = await http.post("/sessions/s1/chat", json=user_message("go"))
        assert types(first) == ["start", "tool-input-start", "tool-input-available", "finish"]
        assert frames(first)[-1]["finishReason"] == "tool-calls"
        second = await http.post("/sessions/s1/form/reply", json={"answer": {"city": "Paris"}})
        assert types(second) == ["start", "tool-output-available", "text-delta", "finish"]
        assert frames(second)[0]["messageId"] == frames(first)[0]["messageId"]  # the answer goes on in the same message
        assert answers == [("success", '{"city": "Paris"}')]
        [_, reply] = (await http.get("/sessions/s1/messages")).json()["messages"]
        assert [p["state"] for p in reply["parts"] if p["type"] == "tool-AskForm"] == ["output-available"]


async def test_the_replay_of_a_run_that_goes_on_after_a_form_has_the_call_before_its_result(db):
    # A client that follows the Run starts its reply over at `start`, so a result must never be the first it reads of its call.
    async with serving(db, form_model(delay=0.5)) as (http, _):
        await http.post("/sessions/s1/chat", json=user_message("go"))
        answering = asyncio.create_task(http.post("/sessions/s1/form/reply", json={"answer": {"city": "Paris"}}))
        await asyncio.sleep(0.2)
        replay = await http.get("/sessions/s1/events")
        await answering
        assert types(replay) == ["start", "tool-input-start", "tool-input-available", "tool-output-available", "text-delta", "finish"]


async def test_a_form_can_be_cancelled(db):
    answers = []
    async with serving(db, form_model(answers)) as (http, _):
        await http.post("/sessions/s1/chat", json=user_message("go"))
        response = await http.post("/sessions/s1/form/cancel", json={"message": "no thanks"})
        assert types(response) == ["start", "tool-output-error", "text-delta", "finish"]
        assert answers == [("error", "User cancelled this question: no thanks")]


async def test_a_form_can_be_cancelled_without_a_body(db):
    answers = []
    async with serving(db, form_model(answers)) as (http, _):
        await http.post("/sessions/s1/chat", json=user_message("go"))
        assert (await http.post("/sessions/s1/form/cancel")).status_code == 200
        assert answers == [("error", "User cancelled this question: User cancelled this question")]


@pytest.mark.parametrize(
    "request_body",
    [{"content": b"not json"}, {"json": []}, {"json": {}}, {"json": {"text": "  "}}, {"json": {"text": 5}}],
)
async def test_a_bad_message_body_is_refused(db, request_body):
    async with serving(db, hello()) as (http, _):
        response = await http.post("/sessions/s1/chat", **request_body)
        assert response.status_code == 422 and "detail" in response.json()


@pytest.mark.parametrize("request_body", [{"json": {}}, {"json": {"answer": []}}, {"content": b"["}])
async def test_a_bad_reply_body_is_refused(db, request_body):
    async with serving(db, form_model()) as (http, _):
        await http.post("/sessions/s1/chat", json=user_message("go"))
        response = await http.post("/sessions/s1/form/reply", **request_body)
        assert response.status_code == 422
        assert "detail" in response.json()


async def test_an_answer_that_does_not_fit_the_form_is_refused_and_the_form_stays(db):
    async with serving(db, form_model()) as (http, _):
        await http.post("/sessions/s1/chat", json=user_message("go"))
        response = await http.post("/sessions/s1/form/reply", json={"answer": {"city": 5}})
        assert response.status_code == 400 and "city" in response.json()["error"]
        assert (await http.get("/sessions/s1/messages")).json()["messages"][-1]["parts"][-1]["state"] == "input-available"


@pytest.mark.parametrize(
    "path, body, error",
    [
        ("/sessions/s1/chat", user_message("again"), "a form is waiting for an answer"),
        ("/sessions/{other}/form/reply", {"answer": {}}, "no form is waiting for an answer"),
        ("/sessions/{other}/form/cancel", {}, "no form is waiting for an answer"),
        ("/sessions/{other}/resume", None, "nothing to resume"),
    ],
)
async def test_a_request_the_session_cannot_take_is_a_conflict(db, path, body, error):
    async with serving(db, form_model()) as (http, _):
        await http.post("/sessions/s1/chat", json=user_message("go"))
        other = (await http.post("/sessions")).json()["session_id"]  # a Session with no form and nothing to resume
        response = await http.post(path.format(other=other), json=body)
        assert (response.status_code, response.json()) == (409, {"error": error})


async def test_another_user_cannot_use_a_session(db):
    async with serving(db, form_model()) as (http, _):
        await http.post("/sessions/s1/chat", json=user_message("go"))
        bob = {"X-User-Id": "bob"}
        for path, body in [("/sessions/s1/chat", user_message("x")), ("/sessions/s1/form/reply", {"answer": {"city": "x"}}), ("/sessions/s1/resume", None)]:
            response = await http.post(path, json=body, headers=bob)
            assert (response.status_code, response.json()) == (404, {"error": "not found"})
        assert (await http.get("/sessions/s1/events", headers=bob)).status_code == 404


async def test_a_session_has_one_run_at_a_time(db):
    async with serving(db, FakeModel(respond=lambda m: ai("slow"), agent_delay=0.5)) as (http, _):
        first = asyncio.create_task(http.post("/sessions/s1/chat", json=user_message("a")))
        await asyncio.sleep(0.2)
        response = await http.post("/sessions/s1/chat", json=user_message("b"))
        assert (response.status_code, response.json()) == (409, {"error": "the session is busy"})
        assert types(await first) == ["start", "text-delta", "finish"]


async def test_a_second_client_can_follow_a_run_from_its_start(db):
    async with serving(db, FakeModel(respond=lambda m: ai("slow"), agent_delay=0.5)) as (http, _):
        first = asyncio.create_task(http.post("/sessions/s1/chat", json=user_message("a")))
        await asyncio.sleep(0.2)
        follower = await http.get("/sessions/s1/events")
        assert types(follower) == types(await first) == ["start", "text-delta", "finish"]
        assert frames(follower)[0] == frames(await first)[0]  # the same message, so a page that follows a Run can replace its own copy


async def test_following_a_session_without_a_run_is_no_content(db):
    async with serving(db, hello()) as (http, _):
        session = (await http.post("/sessions")).json()["session_id"]
        response = await http.get(f"/sessions/{session}/events")
        assert (response.status_code, response.content) == (204, b"")


async def test_a_failing_run_ends_the_stream_with_the_type_of_the_error(db):
    def respond(messages):
        raise RuntimeError("TOPSECRET")

    async with serving(db, FakeModel(respond=respond)) as (http, _):
        response = await http.post("/sessions/s1/chat", json=user_message("go"))
        assert response.status_code == 200
        assert [f["type"] for f in frames(response)][-1] == "error" and frames(response)[-1]["errorText"] == "RuntimeError"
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
        assert types(response)[-2:] == ["text-delta", "finish"]
        assert (await http.get("/sessions/s1/messages")).json()["interrupted"] is False


async def test_a_body_nested_too_deeply_for_json_is_refused_not_a_server_error(db):
    async with serving(db, hello()) as (http, _):
        response = await http.post("/sessions/s1/chat", content=b"[" * 200000)
        assert response.status_code == 422 and "detail" in response.json()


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


def lines_of(source):
    return encode("a-1", source, refusals=(WrongUser,))


async def test_a_refusal_before_the_first_event_escapes_so_it_can_be_an_error_response():
    with pytest.raises(WrongUser):
        await anext(lines_of(a_source(then=WrongUser("s1"))))


async def test_a_refusal_after_the_first_event_is_an_ordinary_error_frame():
    lines = [line async for line in lines_of(a_source(STARTED, then=WrongUser("s1")))]
    assert '"type":"error"' in lines[-2]


async def test_leaving_a_stream_closes_the_source_behind_it():
    closed = []
    lines = lines_of(a_source(STARTED, STARTED, closed=closed))
    await anext(lines)
    await lines.aclose()
    assert closed == [True]


async def test_a_response_that_is_dropped_closes_the_source_behind_it():
    closed = []
    response = await _sse(a_source(STARTED, STARTED, closed=closed), "a-1")
    await anext(aiter(response.body_iterator))
    await response.body_iterator.aclose()
    assert closed == [True]


@pytest.mark.parametrize("path", ["/sessions/s1/form/reply", "/sessions/s1/form/cancel", "/mcp/demo/authorize/complete"])
async def test_routes_that_take_small_bodies_refuse_large_ones(db, path):
    async with serving(db, hello()) as (http, _):
        await http.post("/sessions/s1/chat", json=user_message("hi"))  # the Session has to exist for its routes to be reached
        response = await http.post(path, json={"answer": {"x": "y" * 70_000}, "message": "y" * 70_000, "callback_url": "y" * 70_000})
        assert (response.status_code, response.json()) == (413, {"error": "the body is too large"})


async def test_the_history_says_what_kind_of_tool_each_call_and_result_was(db, builtin_add):
    def respond(messages):
        if isinstance(messages[-1], ToolMessage):
            return ai("done")
        return calls(("c1", "add", {"a": 2, "b": 3}), ("c2", "Task", {"description": "x", "prompt": "p"}), ("c3", "nope", {}))

    def sub_answer(messages):
        return ai("sub done") if is_subagent(messages) else respond(messages)

    async with serving(db, FakeModel(respond=sub_answer)) as (http, _):
        await http.post("/sessions/s1/chat", json=user_message("go"))
        [_, reply] = (await http.get("/sessions/s1/messages")).json()["messages"]
        tools = [p for p in reply["parts"] if p["type"].startswith("tool-")]
        assert [(p["type"], p["callProviderMetadata"]["lgagent"]["kind"]) for p in tools] == [("tool-add", "builtin"), ("tool-Task", "subagent"), ("tool-nope", "unknown")]
        assert [p["state"] for p in tools] == ["output-available", "output-available", "output-error"]
