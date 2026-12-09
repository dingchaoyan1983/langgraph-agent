import base64

import pytest
from langchain_core.messages import HumanMessage

from fakes import FakeModel, ai
from http_helpers import frames, serving, user_message

BOB = {"X-User-Id": "bob"}
PNG = b"\x89PNG\r\n\x1a\n" + b"UNIQUE-IMAGE-PAYLOAD"


@pytest.fixture
def db(tmp_path):
    return str(tmp_path / "sessions.db")


def hello():
    return FakeModel(respond=lambda m: ai("hello"))


def file(name, data):
    return {"name": name, "data": base64.b64encode(data).decode()}


async def upload(http, *files, text="look", session="s1", headers=None):
    response = await http.post(f"/sessions/{session}/chat", json=user_message(text, *files), headers=headers)
    return response


async def attachments_of(http, session="s1"):
    history = (await http.get(f"/sessions/{session}/messages")).json()["messages"]
    return [
        {"id": p["providerMetadata"]["lgagent"]["id"], "name": p["filename"], "mime": p["mediaType"], "size": p["providerMetadata"]["lgagent"]["size"]}
        for p in history[0]["parts"]
        if p["type"] == "file"
    ]


async def test_the_model_gets_the_files_and_the_history_lists_them_without_bytes(db):
    model = hello()
    async with serving(db, model) as (http, _):
        response = await upload(http, file("notes.txt", b"remember the milk"), file("red.png", PNG))
        assert response.status_code == 200 and frames(response)[-1]["type"] == "finish"
        listed = await attachments_of(http)
        assert [(a["name"], a["mime"], a["size"]) for a in listed] == [("notes.txt", "text/plain", 17), ("red.png", "image/png", len(PNG))]
        assert "UNIQUE-IMAGE-PAYLOAD" not in str((await http.get("/sessions/s1/messages")).json())
    last = [m for m in model.seen[-1] if isinstance(m, HumanMessage)][-1]
    assert [b["type"] for b in last.content] == ["text", "text", "image_url"]


async def test_a_message_can_be_just_files(db):
    async with serving(db, hello()) as (http, _):
        response = await http.post("/sessions/s1/chat", json=user_message("", file("a.md", b"# hi")))
        assert response.status_code == 200
        assert (await http.get("/sessions")).json()["sessions"][0]["title"] == "a.md"


@pytest.mark.parametrize(
    "body",
    [
        {},
        {"messages": []},
        {"messages": [{"role": "user", "parts": [{"type": "text", "text": 5}]}]},
        {"messages": [{"role": "user", "parts": [{"type": "file", "filename": "a.txt", "url": "a.txt"}]}]},
        {"messages": [{"role": "user", "parts": [{"type": "file", "url": "data:text/plain;base64,eA=="}]}]},
        {"messages": [{"role": "user", "parts": [{"type": "file", "filename": 5, "url": "data:text/plain;base64,eA=="}]}]},
        {"messages": [{"role": "user", "parts": [{"type": "file", "filename": "a.txt", "url": "data:text/plain;base64,not base64!"}]}]},
        {"messages": [{"role": "user", "parts": [{"type": "file", "filename": "a.txt", "url": "data:text/plain;base64,eA"}]}]},
        {"messages": [{"role": "user", "parts": [{"type": "file", "filename": "a.txt", "url": "data:text/plain;base64,é"}]}]},
    ],
)
async def test_a_malformed_message_body_is_refused(db, body):
    async with serving(db, hello()) as (http, _):
        response = await http.post("/sessions/s1/chat", json=body)
        assert response.status_code == 422 and "detail" in response.json()
        assert (await http.get("/sessions")).json()["sessions"] == []


@pytest.mark.parametrize(
    "files, message",
    [
        ([file(f"{n}.txt", b"x") for n in range(6)], "at most 5 attachments"),
        ([file("a.exe", b"MZ")], "not a supported type"),
        ([file("a.png", b"not an image")], "not a valid image"),
        ([file("a.txt", b"\xff\xfe")], "not UTF-8 text"),
    ],
)
async def test_a_file_the_engine_will_not_take_is_a_bad_request_with_the_reason(db, files, message):
    async with serving(db, hello()) as (http, _):
        response = await upload(http, *files)
        assert response.status_code == 400 and message in response.json()["error"]
        assert (await http.get("/sessions")).json()["sessions"] == []


async def test_a_file_can_be_downloaded_exactly_as_it_was_sent(db):
    async with serving(db, hello()) as (http, _):
        await upload(http, file("报告 notes.txt", "héllo".encode()), file("red.png", PNG))
        text, image = await attachments_of(http)
        response = await http.get(f"/sessions/s1/attachments/{text['id']}")
        assert (response.status_code, response.content) == (200, "héllo".encode())
        assert response.headers["content-type"].startswith("text/plain")
        assert response.headers["content-disposition"] == "attachment; filename*=UTF-8''%E6%8A%A5%E5%91%8A%20notes.txt"
        assert response.headers["x-content-type-options"] == "nosniff"
        response = await http.get(f"/sessions/s1/attachments/{image['id']}")
        assert (response.headers["content-type"], response.content) == ("image/png", PNG)


async def test_a_preview_is_shown_inline_and_long_text_is_cut(db):
    async with serving(db, hello(), max_attachment_bytes=300_000) as (http, _):
        await upload(http, file("long.txt", b"a" * 150_000), file("short.txt", b"short"), file("red.png", PNG))
        long, short, image = await attachments_of(http)
        response = await http.get(f"/sessions/s1/attachments/{long['id']}/preview")
        assert response.headers["content-disposition"] == "inline"
        assert (len(response.content), response.headers["x-preview-truncated"]) == (100 * 1024, "true")
        response = await http.get(f"/sessions/s1/attachments/{short['id']}/preview")
        assert (response.content, response.headers["x-preview-truncated"]) == (b"short", "false")
        response = await http.get(f"/sessions/s1/attachments/{image['id']}/preview")
        assert (response.headers["content-type"], response.content) == ("image/png", PNG)


async def test_a_cut_preview_does_not_end_in_half_a_character(db):
    async with serving(db, hello(), max_attachment_bytes=300_000) as (http, _):
        await upload(http, file("wide.txt", "€".encode() * 50_000))  # 3 bytes each, so the cut at 102400 lands inside one
        [wide] = await attachments_of(http)
        response = await http.get(f"/sessions/s1/attachments/{wide['id']}/preview")
        response.content.decode("utf-8")


async def test_only_the_owner_can_read_a_file_and_only_through_its_own_session(db):
    async with serving(db, hello()) as (http, _):
        await upload(http, file("a.txt", b"mine"))
        await http.post("/sessions/s2/chat", json=user_message("other"))
        [mine] = await attachments_of(http)
        for path, headers in [
            (f"/sessions/s1/attachments/{mine['id']}", BOB),
            (f"/sessions/s1/attachments/{mine['id']}/preview", BOB),
            (f"/sessions/s2/attachments/{mine['id']}", None),
            ("/sessions/s1/attachments/nope", None),
        ]:
            response = await http.get(path, headers=headers)
            assert (response.status_code, response.json()) == (404, {"error": "not found"})


async def test_deleting_the_session_deletes_its_files(db):
    async with serving(db, hello()) as (http, _):
        await upload(http, file("a.txt", b"mine"))
        [mine] = await attachments_of(http)
        await http.delete("/sessions/s1")
        assert (await http.get(f"/sessions/s1/attachments/{mine['id']}")).status_code == 404


async def test_a_body_larger_than_the_attachments_can_make_is_refused_unread(db):
    # one 1000-byte file makes a body of at most ~1.4 KB of base64, plus 64 KB for the rest
    async with serving(db, hello(), max_attachments=1, max_attachment_bytes=1000) as (http, _):
        big = user_message("x" * 100_000)
        response = await http.post("/sessions/s1/chat", json=big)
        assert (response.status_code, response.json()) == (413, {"error": "the body is too large"})

        async def chunks():
            for _ in range(10):
                yield b" " * 10_000

        response = await http.post("/sessions/s1/chat", content=chunks())  # no Content-Length to go by
        assert response.status_code == 413
        assert (await http.post("/sessions/s1/chat", json=user_message("fine"))).status_code == 200


async def test_a_name_that_is_not_text_is_refused_and_starts_no_session(db):
    body = b'{"messages": [{"role": "user", "parts": [{"type": "file", "filename": "\\ud800.txt", "url": "data:text/plain;base64,eA=="}]}]}'
    async with serving(db, hello()) as (http, _):
        response = await http.post("/sessions/s1/chat", content=body, headers={"Content-Type": "application/json"})
        assert response.status_code == 422 and "detail" in response.json()
        assert (await http.get("/sessions")).json()["sessions"] == []
