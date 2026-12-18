import pytest

from fakes import FakeModel, ai, transcribe_client, transcript
from http_helpers import serving
from lgagent.stt import make_transcriber

WAV = b"RIFF\x24\x00\x00\x00WAVEfmt "
CHAT = FakeModel(respond=lambda messages: ai("unused"))


@pytest.fixture
def db(tmp_path):
    return str(tmp_path / "sessions.db")


def hearing(text="你好。"):
    return make_transcriber(FakeModel(respond=lambda messages: ai(text)))


async def test_a_recording_comes_back_as_text(db):
    async with serving(db, CHAT, transcribe=hearing()) as (http, _):
        said = await http.post("/transcribe", content=WAV, headers={"Content-Type": "audio/wav"})
        assert said.status_code == 200
        assert said.json() == {"text": "你好。"}


async def test_a_recording_with_nothing_in_it_is_still_a_200_with_empty_text(db):
    async with serving(db, CHAT, transcribe=hearing(" ")) as (http, _):
        assert (await http.post("/transcribe", content=WAV)).json() == {"text": ""}


async def test_it_needs_to_know_the_user(db):
    async with serving(db, CHAT, transcribe=hearing()) as (http, _):
        assert (await http.post("/transcribe", content=WAV, headers={"X-User-Id": ""})).status_code == 401


async def test_something_that_is_not_a_wav_is_a_400(db):
    async with serving(db, CHAT, transcribe=hearing()) as (http, _):
        refused = await http.post("/transcribe", content=b"hello")
        assert refused.status_code == 400
        assert refused.json() == {"error": "not a WAV recording"}


async def test_a_recording_over_the_attachment_limit_is_a_413(db):
    async with serving(db, CHAT, transcribe=hearing(), max_attachment_bytes=64) as (http, _):
        refused = await http.post("/transcribe", content=WAV + b"0" * 100)
        assert refused.status_code == 413
        assert refused.json() == {"error": "the body is too large"}


async def test_a_model_that_fails_is_a_502_that_says_nothing_of_why(db):
    def respond(messages):
        raise RuntimeError("secret url")

    async with serving(db, CHAT, transcribe=make_transcriber(FakeModel(respond=respond))) as (http, _):
        failed = await http.post("/transcribe", content=WAV)
        assert failed.status_code == 502
        assert failed.json() == {"error": "could not transcribe the audio"}


async def test_without_a_transcriber_there_is_nothing_to_call(db):
    async with serving(db, CHAT) as (http, _):
        missing = await http.post("/transcribe", content=WAV)
        assert missing.status_code == 404
        assert missing.json() == {"error": "voice input is not configured"}


async def test_a_recording_is_transcribed_by_amazon_transcribe(db, monkeypatch):
    monkeypatch.delenv("LG_STT_LANGUAGE", raising=False)
    client, stubber = transcribe_client()
    stubber.add_response("transcribe_audio", transcript("你好 世界。"))
    with stubber:
        async with serving(db, CHAT, transcribe=make_transcriber(client=client)) as (http, _):
            said = await http.post("/transcribe", content=WAV, headers={"Content-Type": "audio/wav"})
    assert (said.status_code, said.json()) == (200, {"text": "你好世界。"})
