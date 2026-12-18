import asyncio
from collections.abc import Callable

import boto3
from botocore.stub import Stubber
from langchain_core.language_models import BaseChatModel
from langchain_core.messages import AIMessage, BaseMessage
from langchain_core.outputs import ChatGeneration, ChatResult
from langchain_core.utils.function_calling import convert_to_openai_tool
from llama_index.core.base.embeddings.base import BaseEmbedding

from lgagent.compaction import SUMMARY_PROMPT
from lgagent.subagent import SUBAGENT_PROMPT


def ai(text: str) -> AIMessage:
    return AIMessage(content=text)


def calls(*specs: tuple[str, str, dict]) -> AIMessage:
    """Each spec is (call id, tool name, args)."""
    return AIMessage(content="", tool_calls=[{"id": i, "name": n, "args": a} for i, n, a in specs])


def is_subagent(messages: list[BaseMessage]) -> bool:
    return messages[0].content == SUBAGENT_PROMPT


class FakeModel(BaseChatModel):
    """Deterministic model: `respond` sees the full prompt (system message included) and returns the next AIMessage."""

    respond: Callable[[list[BaseMessage]], AIMessage]
    seen: list[list[BaseMessage]] = []
    subagent_delay: float = 0
    agent_delay: float = 0
    bound: list[list[str]] = []

    @property
    def _llm_type(self) -> str:
        return "fake"

    def bind_tools(self, tools, **kwargs):
        self.bound.append([convert_to_openai_tool(t)["function"]["name"] for t in tools])
        return self

    def _generate(self, messages, stop=None, run_manager=None, **kwargs):
        self.seen.append(messages)
        return ChatResult(generations=[ChatGeneration(message=self.respond(messages))])

    async def _agenerate(self, messages, stop=None, run_manager=None, **kwargs):
        delay = self.subagent_delay if is_subagent(messages) else self.agent_delay
        if delay:
            await asyncio.sleep(delay)
        return self._generate(messages, stop, run_manager, **kwargs)


class Staggered(FakeModel):
    """A Subagent whose prompt is "slow" takes five seconds; the others answer at once."""

    async def _agenerate(self, messages, stop=None, run_manager=None, **kwargs):
        if is_subagent(messages) and messages[1].content == "slow":
            await asyncio.sleep(5)
        return self._generate(messages, stop, run_manager, **kwargs)


def three_subagents():
    def respond(messages):
        if is_subagent(messages):
            return ai("sub done")
        return calls(*[(f"t{i}", "Task", {"description": f"d{i}", "prompt": p}) for i, p in enumerate(["quick", "slow", "slow"], start=1)])

    return Staggered(respond=respond)


def summarizing():
    """A model that answers every message with "reply" and writes the summaries "S1", "S2", ...; the list holds the prompts it was asked to summarize."""
    asked = []

    def respond(messages):
        if messages[0].content == SUMMARY_PROMPT:
            asked.append(messages)
            return ai(f"S{len(asked)}")
        return ai("reply")

    return FakeModel(respond=respond), asked


def prompt_text(prompt: list[BaseMessage]) -> str:
    """The words of a summary prompt's transcript."""
    return "\n".join(b["text"] for b in prompt[1].content if b["type"] == "text")


class KeywordEmbedding(BaseEmbedding):
    """Embeds a text as how often each keyword occurs in it, so a search is deterministic and needs no network."""

    words: list[str] = ["apple", "banana", "cat"]
    fail: bool = False
    delay: float = 0
    gate: asyncio.Event | None = None
    batches: list[int] = []

    def _vector(self, text: str) -> list[float]:
        low = text.lower()
        return [float(low.count(word)) + 0.01 for word in self.words]

    def _get_query_embedding(self, query: str) -> list[float]:
        return self._vector(query)

    async def _aget_query_embedding(self, query: str) -> list[float]:
        if self.fail:
            raise RuntimeError("boom https://secret.example/v1?key=abc")
        return self._vector(query)

    def _get_text_embedding(self, text: str) -> list[float]:
        return self._vector(text)

    async def _aget_text_embeddings(self, texts: list[str]) -> list[list[float]]:
        self.batches.append(len(texts))
        if self.fail:
            raise RuntimeError("boom https://secret.example/v1?key=abc")
        if self.gate is not None:
            await self.gate.wait()
        if self.delay:
            await asyncio.sleep(self.delay)
        return [self._vector(t) for t in texts]


def transcribe_client():
    """A boto3 `transcribe` client that never leaves the process, and the `Stubber` that answers its calls."""
    client = boto3.client("transcribe", region_name="us-east-1", aws_access_key_id="k", aws_secret_access_key="s")
    return client, Stubber(client)


def transcript(text):
    """The reply of `TranscribeAudio` with just this transcript."""
    return {"TranscriptResponse": {"Results": {"Transcript": text, "Items": []}}}
