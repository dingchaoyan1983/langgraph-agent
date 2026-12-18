import base64

import pytest

from fakes import FakeModel, ai
from lgagent.models import make_model
from lgagent.stt import PROMPT, InvalidAudio, TranscriptionFailed, make_transcriber

WAV = b"RIFF\x24\x00\x00\x00WAVEfmt "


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
