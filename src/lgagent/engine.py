from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager

from langchain_core.language_models import BaseChatModel
from langchain_core.messages import BaseMessage, HumanMessage
from langgraph.checkpoint.sqlite.aio import AsyncSqliteSaver
from langgraph.types import Command

from .forms import FormField, validate_answer
from .graph import build_graph
from .subagent import subagent_thread


class SessionBusy(Exception):
    pass


class FormPending(Exception):
    pass


class NoPendingForm(Exception):
    pass


class Engine:
    def __init__(self, graph):
        self._graph = graph
        # shortcut: in-process lock, valid for a single process; use a shared lock if the engine is ever scaled out.
        self._running: set[str] = set()

    @classmethod
    @asynccontextmanager
    async def open(cls, db_path: str, model: BaseChatModel) -> AsyncIterator["Engine"]:
        async with AsyncSqliteSaver.from_conn_string(db_path) as saver:
            yield cls(build_graph(model, saver))

    @staticmethod
    def _config(session_id: str) -> dict:
        return {"configurable": {"thread_id": session_id}}

    async def pending_form(self, session_id: str) -> dict | None:
        state = await self._graph.aget_state(self._config(session_id))
        return next((i.value for t in state.tasks for i in t.interrupts), None)

    async def messages(self, session_id: str) -> list[BaseMessage]:
        return (await self._graph.aget_state(self._config(session_id))).values.get("messages", [])

    async def subagent_messages(self, session_id: str, subagent_id: str) -> list[BaseMessage]:
        return await self.messages(subagent_thread(session_id, subagent_id))

    # Not an async generator itself: returning `_run` directly means closing the stream closes the Run and releases its lock.
    def send(self, session_id: str, text: str) -> AsyncIterator[tuple]:
        async def build():
            if await self.pending_form(session_id):
                raise FormPending(session_id)
            return {"messages": [HumanMessage(text)]}

        return self._run(session_id, build)

    def reply(self, session_id: str, answer: dict) -> AsyncIterator[tuple]:
        async def build():
            form = await self._require_form(session_id)
            fields = [FormField.model_validate(f) for f in form["fields"]]
            return Command(resume={"answer": validate_answer(fields, answer)})

        return self._run(session_id, build)

    def cancel(self, session_id: str, message: str | None = None) -> AsyncIterator[tuple]:
        async def build():
            await self._require_form(session_id)
            return Command(resume={"cancelled": message or "User cancelled this question"})

        return self._run(session_id, build)

    async def _require_form(self, session_id: str) -> dict:
        form = await self.pending_form(session_id)
        if form is None:
            raise NoPendingForm(session_id)
        return form

    async def _run(self, session_id: str, build: Callable[[], Awaitable[object]]) -> AsyncIterator[tuple]:
        if session_id in self._running:
            raise SessionBusy(session_id)
        self._running.add(session_id)
        try:
            graph_input = await build()
            async for mode, chunk in self._graph.astream(
                graph_input, self._config(session_id), stream_mode=["messages", "updates", "custom"]
            ):
                # `messages` is the Agent's reply only; Subagent progress arrives as `custom` events and tool results via `updates`.
                if mode == "messages" and chunk[1].get("langgraph_node") != "agent":
                    continue
                yield mode, chunk
        finally:
            self._running.discard(session_id)
