import logging

import pytest
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage

from fakes import FakeModel, ai
from lgagent.attachments import StoredAttachment
from lgagent.topics import ATTACHMENT_CHARS, DEFAULT_REFUSAL, TopicCheckFailed, classify, load_refusal, load_topics


def configured(root, name, content):
    folder = root / "global"
    folder.mkdir(exist_ok=True)
    (folder / name).write_bytes(content if isinstance(content, bytes) else content.encode("utf-8"))
    return root


def reply(text):
    return FakeModel(respond=lambda messages: ai(text))


def shown(model):
    """The text of the user message the model was asked about."""
    return "".join(b["text"] for b in model.seen[-1][1].content if b["type"] == "text")


class Files:
    def __init__(self, *stored):
        self.by_id = {s.id: s for s in stored}

    async def get(self, attachment_id):
        return self.by_id.get(attachment_id)


def test_no_root_no_file_and_a_blank_file_mean_no_check(tmp_path):
    assert load_topics(None) is None
    assert load_topics(tmp_path) is None
    assert load_topics(configured(tmp_path, "topics.md", " \n\t ")) is None


def test_the_topics_are_the_file_without_surrounding_blanks(tmp_path):
    assert load_topics(configured(tmp_path, "topics.md", "\n- cloud products\n")) == "- cloud products"


def test_an_unreadable_topics_file_is_a_failed_check(tmp_path):
    with pytest.raises(TopicCheckFailed):
        load_topics(configured(tmp_path, "topics.md", b"\xff\xfe\x00bad"))


def test_the_refusal_is_the_default_unless_the_file_has_text(tmp_path):
    assert load_refusal(None) == DEFAULT_REFUSAL
    assert load_refusal(tmp_path) == DEFAULT_REFUSAL
    assert load_refusal(configured(tmp_path, "refusal.md", "  \n")) == DEFAULT_REFUSAL
    assert load_refusal(configured(tmp_path, "refusal.md", "Only cloud, please.\n")) == "Only cloud, please."


def test_an_unreadable_refusal_falls_back_to_the_default_and_warns(tmp_path, caplog):
    root = configured(tmp_path, "refusal.md", b"\xff\xfe")
    with caplog.at_level(logging.WARNING, logger="lgagent.topics"):
        assert load_refusal(root) == DEFAULT_REFUSAL
    assert "refusal.md" in caplog.text


@pytest.mark.parametrize(
    ("text", "allowed"),
    [
        ('{"allowed": true, "reason": "ok"}', True),
        ('{"allowed": false, "reason": "off topic"}', False),
        ('```json\n{"allowed": false, "reason": "x"}\n```', False),
    ],
)
async def test_the_verdict_is_read_from_json_text(text, allowed):
    verdict = await classify(reply(text), "cloud", [HumanMessage("hi")], None)
    assert verdict.allowed is allowed


@pytest.mark.parametrize("text", ["sure, allowed", '{"allowed": "maybe"}', "{}", ""])
async def test_anything_but_a_verdict_fails_the_check(text):
    with pytest.raises(TopicCheckFailed):
        await classify(reply(text), "cloud", [HumanMessage("hi")], None)


async def test_a_model_error_fails_the_check_and_keeps_its_cause():
    def boom(messages):
        raise TimeoutError("slow")

    with pytest.raises(TopicCheckFailed) as caught:
        await classify(FakeModel(respond=boom), "cloud", [HumanMessage("hi")], None)
    assert isinstance(caught.value.__cause__, TimeoutError)


async def test_the_model_gets_the_topics_and_only_the_last_two_rounds_as_context():
    model = reply('{"allowed": true}')
    history = [
        HumanMessage("q1"),
        AIMessage("a1"),
        HumanMessage("q2"),
        AIMessage("a2"),
        ToolMessage("tool output", tool_call_id="c"),
        HumanMessage("q3"),
        AIMessage("a3"),
        HumanMessage("now"),
    ]
    await classify(model, "cloud products", history, None)
    system, _ = model.seen[-1]
    assert "cloud products" in system.content
    text = shown(model)
    assert "q1" not in text and "a1" not in text and "tool output" not in text
    assert all(part in text for part in ("q2", "a2", "q3", "a3", "now"))


async def test_text_attachments_are_cut_to_a_limit_and_images_are_given_as_they_are():
    big = StoredAttachment("a1", "s1", "log.txt", "text/plain", ("z" * ATTACHMENT_CHARS * 2).encode())
    pic = StoredAttachment("a2", "s1", "p.png", "image/png", b"\x89PNG\r\n\x1a\n0000")
    refs = [{"id": "a1", "name": "log.txt", "mime": "text/plain", "size": 1}, {"id": "a2", "name": "p.png", "mime": "image/png", "size": 1}]
    current = HumanMessage("see these", additional_kwargs={"attachments": refs})
    model = reply('{"allowed": true}')
    await classify(model, "cloud", [current], Files(big, pic))
    blocks = model.seen[-1][1].content
    attachment = next(b["text"] for b in blocks if b["type"] == "text" and b["text"].startswith("<attachment "))
    assert attachment.count("z") == ATTACHMENT_CHARS and attachment.endswith("</attachment>")
    assert any(b["type"] == "image_url" for b in blocks)
    assert "see these" in shown(model)


async def test_a_long_message_that_looks_like_an_attachment_is_not_cut():
    long = "<attachment " + "y" * ATTACHMENT_CHARS * 2
    model = reply('{"allowed": true}')
    await classify(model, "cloud", [HumanMessage(long)], None)
    assert long in shown(model)


async def test_an_attachment_that_cannot_be_read_fails_the_check():
    class Broken:
        async def get(self, attachment_id):
            raise OSError("disk")

    current = HumanMessage("see", additional_kwargs={"attachments": [{"id": "a1", "name": "x.txt", "mime": "text/plain", "size": 1}]})
    with pytest.raises(TopicCheckFailed):
        await classify(reply('{"allowed": true}'), "cloud", [current], Broken())


async def test_a_text_attachment_that_is_not_text_fails_the_check():
    bad = StoredAttachment("a1", "s1", "x.txt", "text/plain", b"\xff\xfe")
    current = HumanMessage("see", additional_kwargs={"attachments": [{"id": "a1", "name": "x.txt", "mime": "text/plain", "size": 2}]})
    with pytest.raises(TopicCheckFailed):
        await classify(reply('{"allowed": true}'), "cloud", [current], Files(bad))
