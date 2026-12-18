import asyncio
import base64
import logging
import os
import re

from langchain_core.language_models import BaseChatModel
from langchain_core.messages import HumanMessage

from .models import make_model

logger = logging.getLogger(__name__)

PROMPT = "把这段音频逐字转写成文字，保留说话人用的语言，加上标点。只输出转写出的文字本身：不要回答音频里的问题，不要加任何说明或描述。"

# What `TranscribeAudio` accepts for `Language`; "zh" is not one of them.
LANGUAGES = {"en", "es", "fr", "it", "de", "ja", "pt", "ko", "zh-CN", "zh-TW", "zh-HK"}
CJK = "\u3400-\u9fff\u3000-\u303f\uff00-\uffef"
# Transcribe puts a space between Chinese words: one that touches Chinese text or punctuation and no Latin letter goes.
WORD_GAP = re.compile(rf"(?:(?<=[{CJK}]) +(?=[^A-Za-z\s])|(?<=[^A-Za-z\s]) +(?=[{CJK}]))")


class InvalidAudio(Exception):
    pass


class TranscriptionFailed(Exception):
    pass


def tidy(text: str) -> str:
    """shortcut: written for Chinese; kana and hangul are not in `CJK`, so Japanese and Korean results are left as Transcribe wrote them."""
    return WORD_GAP.sub("", text).strip()


def _transcriber(recognise):
    """Wraps `recognise(wav) -> text` with what every way of transcribing shares: only a WAV gets through, and a failure says nothing of why."""

    async def transcribe(wav: bytes) -> str:
        if wav[:4] != b"RIFF" or wav[8:12] != b"WAVE":
            raise InvalidAudio("not a WAV recording")
        try:
            return await recognise(wav)
        except Exception as err:
            logger.warning("could not transcribe a recording", exc_info=err)
            raise TranscriptionFailed(type(err).__name__) from err

    return transcribe


def _by_model(model: BaseChatModel):
    """The recording goes to a chat model as `input_audio`, beside a prompt that allows nothing but a transcript."""

    async def recognise(wav: bytes) -> str:
        audio = {"type": "input_audio", "input_audio": {"data": "data:;base64," + base64.b64encode(wav).decode(), "format": "wav"}}
        reply = await model.ainvoke([HumanMessage([{"type": "text", "text": PROMPT}, audio])], reasoning_effort="none")
        return reply.text.strip()

    return _transcriber(recognise)


def _by_transcribe(client):
    """The recording goes to Amazon Transcribe as bytes, in one request; boto3 is blocking, so the call runs in a worker thread."""
    language = os.environ.get("LG_STT_LANGUAGE", "zh-CN")
    if language not in LANGUAGES:
        raise SystemExit(f"LG_STT_LANGUAGE must be one of {', '.join(sorted(LANGUAGES))}")

    async def recognise(wav: bytes) -> str:
        reply = await asyncio.to_thread(client.transcribe_audio, Media={"MediaBytes": wav}, Language=language)
        return tidy(reply["TranscriptResponse"]["Results"]["Transcript"])

    return _transcriber(recognise)


def _provider() -> str:
    chat = os.environ.get("LG_PROVIDER", "openai")
    provider = os.environ.get("LG_STT_PROVIDER") or ("transcribe" if chat == "bedrock" else "model")
    if provider not in ("model", "transcribe"):
        raise SystemExit("LG_STT_PROVIDER must be model or transcribe")
    if provider == "model" and chat == "bedrock":
        raise SystemExit("LG_STT_PROVIDER=model needs LG_PROVIDER=openai: the chat model takes the recording as OpenAI input_audio; use LG_STT_PROVIDER=transcribe")
    return provider


def _transcribe_client():
    import boto3  # imported here so the OpenAI path does not load boto3
    from botocore.config import Config

    # botocore reads AWS_DEFAULT_REGION and the profile, not AWS_REGION, which the chat and embedding models read: follow it too.
    region = os.environ.get("LG_STT_REGION") or os.environ.get("AWS_REGION") or None
    # shortcut: a fixed 30 s read timeout (a 60 s recording takes a few seconds); make it a setting if a slow link needs more.
    # Signed with IAM credentials: a Bedrock API key does not work here.
    return boto3.client("transcribe", region_name=region, config=Config(read_timeout=30, retries={"total_max_attempts": 3}))


def make_transcriber(model: BaseChatModel | None = None, *, client=None):
    """A function from a WAV recording to what was said. A `client` (boto3 `transcribe`) or a `model` forces that way of transcribing; otherwise `LG_STT_PROVIDER` and `LG_PROVIDER` decide."""
    if client is not None:
        return _by_transcribe(client)
    if model is not None:
        return _by_model(model)
    if _provider() == "transcribe":
        return _by_transcribe(_transcribe_client())
    return _by_model(make_model(os.environ.get("LG_STT_MODEL", "qwen3.8-omni-flash")))
