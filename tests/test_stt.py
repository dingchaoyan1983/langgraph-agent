import base64
import os

import pytest

from fakes import FakeModel, ai, transcribe_client, transcript
from lgagent import stt
from lgagent.models import make_model
from lgagent.stt import PROMPT, InvalidAudio, TranscriptionFailed, make_transcriber, tidy

WAV = b"RIFF\x24\x00\x00\x00WAVEfmt "


@pytest.fixture(autouse=True)
def no_voice_environment(monkeypatch):
    for name in ("LG_PROVIDER", "LG_STT_PROVIDER", "LG_STT_MODEL", "LG_STT_LANGUAGE", "LG_STT_REGION"):
        monkeypatch.delenv(name, raising=False)


class Hearing(FakeModel):
    """A FakeModel that also keeps the keyword arguments each call was made with."""

    kwargs: list[dict] = []

    async def _agenerate(self, messages, stop=None, run_manager=None, **kwargs):
        self.kwargs.append(kwargs)
        return await super()._agenerate(messages, stop, run_manager, **kwargs)


async def test_the_recording_goes_to_the_model_as_input_audio_with_the_fixed_prompt(monkeypatch):
    monkeypatch.setenv("DMXAPI_API_KEY", "k")
    model = Hearing(respond=lambda messages: ai("  你好。\n"))
    text = await make_transcriber(model)(WAV)
    assert text == "你好。"
    assert model.kwargs == [{"reasoning_effort": "none"}]
    # What the service is sent: langchain turns the audio block into its own form and back, so this is checked on the wire.
    wire = make_model("qwen3.8-omni-flash")._get_request_payload(model.seen[0], reasoning_effort="none")
    assert wire["reasoning_effort"] == "none"
    assert wire["messages"][0]["content"] == [
        {"type": "text", "text": PROMPT},
        {"type": "input_audio", "input_audio": {"data": "data:;base64," + base64.b64encode(WAV).decode(), "format": "wav"}},
    ]


async def test_something_that_is_not_a_wav_never_reaches_the_model():
    model = Hearing(respond=lambda messages: ai("x"))
    for data in (b"", b"hello", b"RIFF\x00\x00\x00\x00AVI "):
        with pytest.raises(InvalidAudio):
            await make_transcriber(model)(data)
    assert model.seen == []


async def test_a_model_that_fails_is_a_transcription_failure_that_says_nothing_of_why():
    def respond(messages):
        raise RuntimeError("secret url")

    with pytest.raises(TranscriptionFailed) as raised:
        await make_transcriber(FakeModel(respond=respond))(WAV)
    assert "secret" not in str(raised.value)


async def test_a_model_that_hears_nothing_gives_empty_text():
    assert await make_transcriber(FakeModel(respond=lambda messages: ai("  ")))(WAV) == ""


@pytest.mark.parametrize(
    "raw, closed_up",
    [
        ("今天下午 3点 开会， 请 帮 我查 一下 上个月 的 销售 报表， 一共 是 1,234元。", "今天下午3点开会，请帮我查一下上个月的销售报表，一共是1,234元。"),
        ("请用 Python 写 一个 函数， 把 知识库 里 的 文档 上 传到 服务器。", "请用 Python 写一个函数，把知识库里的文档上传到服务器。"),
        ("hello world 3 4 apples", "hello world 3 4 apples"),
        ("我有 3 个 apple", "我有3个 apple"),
    ],
)
def test_a_space_between_chinese_words_goes_but_one_beside_a_latin_letter_stays(raw, closed_up):
    assert tidy(raw) == closed_up


async def test_the_recording_goes_to_amazon_transcribe_as_bytes_and_the_words_come_back_closed_up():
    client, stubber = transcribe_client()
    stubber.add_response("transcribe_audio", transcript("请用 Python 写 一个 函数。"), {"Media": {"MediaBytes": WAV}, "Language": "zh-CN"})
    with stubber:
        assert await make_transcriber(client=client)(WAV) == "请用 Python 写一个函数。"
    stubber.assert_no_pending_responses()


async def test_the_language_is_the_configured_one(monkeypatch):
    monkeypatch.setenv("LG_STT_LANGUAGE", "en")
    client, stubber = transcribe_client()
    stubber.add_response("transcribe_audio", transcript("hello"), {"Media": {"MediaBytes": WAV}, "Language": "en"})
    with stubber:
        assert await make_transcriber(client=client)(WAV) == "hello"
    stubber.assert_no_pending_responses()


async def test_something_that_is_not_a_wav_never_reaches_amazon_transcribe():
    client, stubber = transcribe_client()
    with stubber:  # no answer is queued: a call would fail
        for data in (b"", b"hello", b"RIFF\x00\x00\x00\x00AVI "):
            with pytest.raises(InvalidAudio):
                await make_transcriber(client=client)(data)
    stubber.assert_no_pending_responses()


async def test_a_failure_of_amazon_transcribe_is_a_transcription_failure_that_says_nothing_of_why():
    client, stubber = transcribe_client()
    stubber.add_client_error("transcribe_audio", "BadRequestException", service_message="secret url", http_status_code=400)
    with stubber:
        with pytest.raises(TranscriptionFailed) as raised:
            await make_transcriber(client=client)(WAV)
    assert str(raised.value) == "BadRequestException"


async def test_amazon_transcribe_hearing_nothing_gives_empty_text():
    client, stubber = transcribe_client()
    stubber.add_response("transcribe_audio", transcript(""))
    with stubber:
        assert await make_transcriber(client=client)(WAV) == ""


@pytest.mark.parametrize(
    "env, expected",
    [
        ({}, "model"),
        ({"LG_PROVIDER": "bedrock"}, "transcribe"),
        ({"LG_PROVIDER": "bedrock", "LG_STT_PROVIDER": "transcribe"}, "transcribe"),
        ({"LG_PROVIDER": "openai", "LG_STT_PROVIDER": "transcribe"}, "transcribe"),
        ({"LG_STT_PROVIDER": "model"}, "model"),
    ],
)
def test_transcription_follows_the_chat_provider_unless_told_otherwise(monkeypatch, env, expected):
    for name, value in env.items():
        monkeypatch.setenv(name, value)
    assert stt._provider() == expected


@pytest.mark.parametrize(
    "env, message",
    [
        ({"LG_PROVIDER": "bedrock", "LG_STT_PROVIDER": "model"}, "needs LG_PROVIDER=openai"),
        ({"LG_STT_PROVIDER": "whisper"}, "must be model or transcribe"),
    ],
)
def test_a_way_of_transcribing_that_cannot_work_stops_the_start(monkeypatch, env, message):
    for name, value in env.items():
        monkeypatch.setenv(name, value)
    with pytest.raises(SystemExit, match=message):
        make_transcriber()


def test_a_language_amazon_transcribe_does_not_know_stops_the_start(monkeypatch):
    monkeypatch.setenv("LG_STT_LANGUAGE", "zh")
    with pytest.raises(SystemExit, match="LG_STT_LANGUAGE"):
        make_transcriber(client=transcribe_client()[0])


@pytest.mark.parametrize(
    "env, region",
    [
        ({"LG_STT_REGION": "eu-west-1", "AWS_REGION": "us-west-2"}, "eu-west-1"),
        ({"AWS_REGION": "us-west-2"}, "us-west-2"),
        ({"AWS_DEFAULT_REGION": "ap-south-1"}, "ap-south-1"),
    ],
)
def test_the_region_of_amazon_transcribe_is_the_stt_one_then_aws_region_then_botocores_own(monkeypatch, env, region):
    for name in ("AWS_REGION", "AWS_DEFAULT_REGION", "AWS_PROFILE"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("AWS_CONFIG_FILE", os.devnull)  # a region in the developer's own profile must not decide the test
    monkeypatch.setenv("AWS_SHARED_CREDENTIALS_FILE", os.devnull)
    for name, value in env.items():
        monkeypatch.setenv(name, value)
    assert stt._transcribe_client().meta.region_name == region
