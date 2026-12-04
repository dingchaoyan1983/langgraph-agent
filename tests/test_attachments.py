import base64

import pytest
from langchain_core.messages import HumanMessage

from fakes import FakeModel, ai
from lgagent.attachments import Attachment, InvalidAttachment, AttachmentNotFound, check
from lgagent.engine import Engine, WrongUser

USER = "alice"
PNG = b"\x89PNG\r\n\x1a\n" + b"UNIQUE-IMAGE-PAYLOAD"
LIMIT = 1024


@pytest.fixture
def db(tmp_path):
    return str(tmp_path / "sessions.db")


async def drain(stream):
    return [item async for item in stream]


def hello():
    return FakeModel(respond=lambda m: ai("hello"))


@pytest.mark.parametrize(
    "name, data, mime",
    [
        ("a.png", PNG, "image/png"),
        ("a.JPG", b"\xff\xd8\xff\xe0rest", "image/jpeg"),
        ("a.jpeg", b"\xff\xd8\xff\xe0rest", "image/jpeg"),
        ("a.gif", b"GIF89a...", "image/gif"),
        ("a.webp", b"RIFF\x00\x00\x00\x00WEBPVP8 ", "image/webp"),
        ("notes.txt", "héllo".encode(), "text/plain"),
        ("data.json", b"{}", "text/plain"),
        ("main.py", b"print(1)", "text/plain"),
        ("../../etc/notes.md", b"# hi", "text/plain"),
    ],
)
def test_an_accepted_file_gets_its_type_from_its_content(name, data, mime):
    assert check(name, data, LIMIT)[1] == mime


def test_the_name_loses_its_directories():
    assert check("..\\..\\secret\\notes.md", b"x", LIMIT)[0] == "notes.md"
    assert check("../../etc/notes.md", b"x", LIMIT)[0] == "notes.md"


@pytest.mark.parametrize(
    "name, data, message",
    [
        ("a.png", b"not an image", "not a valid image"),
        ("a.txt", b"\xff\xfe\x00", "not UTF-8 text"),
        ("a.exe", b"MZ", "not a supported type"),
        ("a.svg", b"<svg/>", "not a supported type"),
        ("noextension", b"x", "not a supported type"),
        ("", b"x", "needs a name"),
        ("\ud800.txt", b"x", "valid text"),
        ("/", b"x", "needs a name"),
        ("x" * 256 + ".txt", b"x", "needs a name"),
        ("big.txt", b"x" * (LIMIT + 1), "larger than"),
    ],
)
def test_a_file_that_is_not_what_it_claims_or_not_allowed_is_refused(name, data, message):
    with pytest.raises(InvalidAttachment, match=message):
        check(name, data, LIMIT)


def prompt_of(model):
    """The last user message of the last prompt the model saw."""
    return [m for m in model.seen[-1] if isinstance(m, HumanMessage)][-1]


async def test_the_model_sees_text_inline_and_images_as_data_urls(db):
    model = hello()
    async with Engine.open(db, model) as engine:
        files = [Attachment("notes.txt", "remember the milk".encode()), Attachment("red.png", PNG)]
        await drain(engine.send("s1", "look at these", user_id=USER, attachments=files))
    blocks = prompt_of(model).content
    assert blocks[0] == {"type": "text", "text": "look at these"}
    assert blocks[1] == {"type": "text", "text": '<attachment name="notes.txt">\nremember the milk\n</attachment>'}
    assert blocks[2] == {"type": "image_url", "image_url": {"url": "data:image/png;base64," + base64.b64encode(PNG).decode()}}


async def test_the_conversation_keeps_only_references_not_the_bytes(db):
    async with Engine.open(db, hello()) as engine:
        await drain(engine.send("s1", "look", user_id=USER, attachments=[Attachment("red.png", PNG), Attachment("n.txt", b"TEXT-PAYLOAD")]))
        first = (await engine.messages("s1", user_id=USER))[0]
        assert first.content == "look"
        assert [(r["name"], r["mime"], r["size"]) for r in first.additional_kwargs["attachments"]] == [
            ("red.png", "image/png", len(PNG)),
            ("n.txt", "text/plain", 12),
        ]
        for table in ("checkpoints", "writes"):
            cursor = await engine._saver.conn.execute(f"SELECT * FROM {table}")
            blobs = b"".join(v for row in await cursor.fetchall() for v in row if isinstance(v, bytes))
            assert b"UNIQUE-IMAGE-PAYLOAD" not in blobs and b"TEXT-PAYLOAD" not in blobs and base64.b64encode(PNG) not in blobs


async def test_earlier_attachments_are_part_of_every_later_prompt(db):
    model = hello()
    async with Engine.open(db, model) as engine:
        await drain(engine.send("s1", "first", user_id=USER, attachments=[Attachment("n.txt", b"remember")]))
        await drain(engine.send("s1", "second", user_id=USER))
    earlier = [m for m in model.seen[-1] if isinstance(m, HumanMessage)][0]
    assert any("remember" in b["text"] for b in earlier.content)


async def test_a_message_may_be_nothing_but_a_file_and_is_titled_after_it(db):
    async with Engine.open(db, hello()) as engine:
        await drain(engine.send("s1", "", user_id=USER, attachments=[Attachment("report.md", b"# q3")]))
        assert (await engine.list_sessions(user_id=USER)).sessions[0].title == "report.md"


async def test_a_file_only_message_is_titled_after_the_name_without_its_directories(db):
    async with Engine.open(db, hello()) as engine:
        await drain(engine.send("s1", "", user_id=USER, attachments=[Attachment("../../x.txt", b"x")]))
        assert (await engine.list_sessions(user_id=USER)).sessions[0].title == "x.txt"


async def test_an_attachment_that_is_gone_is_said_so_to_the_model(db):
    model = hello()
    async with Engine.open(db, model) as engine:
        await drain(engine.send("s1", "see", user_id=USER, attachments=[Attachment("n.txt", b"x")]))
        await engine._attachments.delete_session("s1")
        await drain(engine.send("s1", "again", user_id=USER))
    earlier = [m for m in model.seen[-1] if isinstance(m, HumanMessage)][0]
    assert earlier.content[-1] == {"type": "text", "text": '[attachment "n.txt" is no longer available]'}


async def test_too_many_or_too_big_files_are_refused_before_anything_is_stored(db):
    async with Engine.open(db, hello(), max_attachments=2, max_attachment_bytes=10) as engine:
        for files, message in [
            ([Attachment(f"{n}.txt", b"x") for n in range(3)], "at most 2"),
            ([Attachment("big.txt", b"x" * 11)], "larger than"),
        ]:
            with pytest.raises(InvalidAttachment, match=message):
                await drain(engine.send("s1", "hi", user_id=USER, attachments=files))
        cursor = await engine._saver.conn.execute("SELECT COUNT(*) FROM attachments")
        assert (await cursor.fetchone())[0] == 0
        assert (await engine.list_sessions(user_id=USER)).sessions == []  # the refused message did not start a Session


async def test_a_stranger_gets_wrong_user_before_the_files_are_even_looked_at(db):
    async with Engine.open(db, hello()) as engine:
        await drain(engine.send("s1", "mine", user_id=USER))
        with pytest.raises(WrongUser):
            await drain(engine.send("s1", "x", user_id="bob", attachments=[Attachment("a.exe", b"MZ")]))


async def test_an_attachment_can_be_read_back_only_through_its_own_session_by_its_owner(db):
    async with Engine.open(db, hello()) as engine:
        await drain(engine.send("s1", "a", user_id=USER, attachments=[Attachment("n.txt", b"mine")]))
        await drain(engine.send("s2", "b", user_id=USER))
        ref = (await engine.messages("s1", user_id=USER))[0].additional_kwargs["attachments"][0]
        stored = await engine.attachment("s1", ref["id"], user_id=USER)
        assert (stored.name, stored.mime, stored.data) == ("n.txt", "text/plain", b"mine")
        with pytest.raises(WrongUser):
            await engine.attachment("s1", ref["id"], user_id="bob")
        with pytest.raises(AttachmentNotFound):
            await engine.attachment("s2", ref["id"], user_id=USER)
        with pytest.raises(AttachmentNotFound):
            await engine.attachment("s1", "nope", user_id=USER)


async def test_deleting_a_session_deletes_its_attachments(db):
    async with Engine.open(db, hello()) as engine:
        await drain(engine.send("s1", "a", user_id=USER, attachments=[Attachment("n.txt", b"x")]))
        await drain(engine.send("s2", "b", user_id=USER, attachments=[Attachment("m.txt", b"y")]))
        await engine.delete_session("s1", user_id=USER)
        cursor = await engine._saver.conn.execute("SELECT name FROM attachments")
        assert [row[0] for row in await cursor.fetchall()] == ["m.txt"]
