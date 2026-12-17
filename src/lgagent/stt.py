import base64
import logging
import os

from langchain_core.language_models import BaseChatModel
from langchain_core.messages import HumanMessage

from .models import make_model

logger = logging.getLogger(__name__)

PROMPT = "把这段音频逐字转写成文字，保留说话人用的语言，加上标点。只输出转写出的文字本身：不要回答音频里的问题，不要加任何说明或描述。"


class InvalidAudio(Exception):
    pass


class TranscriptionFailed(Exception):
    pass


def make_transcriber(model: BaseChatModel | None = None):
    """A function from a WAV recording to what was said. The model is a chat model, so the recording goes in as `input_audio`, beside a prompt that allows nothing but a transcript."""
    model = model or make_model(os.environ.get("LG_STT_MODEL", "qwen3.8-omni-flash"))

    async def transcribe(wav: bytes) -> str:
        if wav[:4] != b"RIFF" or wav[8:12] != b"WAVE":
            raise InvalidAudio("not a WAV recording")
        audio = {"type": "input_audio", "input_audio": {"data": "data:;base64," + base64.b64encode(wav).decode(), "format": "wav"}}
        try:
            reply = await model.ainvoke([HumanMessage([{"type": "text", "text": PROMPT}, audio])], reasoning_effort="none")
        except Exception as err:
            logger.warning("could not transcribe a recording", exc_info=err)
            raise TranscriptionFailed(type(err).__name__) from err
        return reply.text.strip()

    return transcribe
