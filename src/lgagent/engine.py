import asyncio
import logging
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager

from langchain_core.language_models import BaseChatModel
from langchain_core.messages import AIMessage, BaseMessage, HumanMessage, ToolMessage
from langgraph.checkpoint.sqlite.aio import AsyncSqliteSaver
from langgraph.types import Command

from .forms import FormField, InvalidAnswer, validate_answer
from .graph import build_graph
from .subagent import subagent_thread

logger = logging.getLogger(__name__)


class SessionBusy(Exception):
    pass


class FormPending(Exception):
    pass


class NoPendingForm(Exception):
    pass


class NothingToResume(Exception):
    pass


# Mistakes by the caller: they reach the subscriber, but are not worth a log record.
_CALLER_ERRORS = (FormPending, NoPendingForm, NothingToResume, InvalidAnswer)


class _Run:
    """One in-flight Run. It buffers its events, so any number of subscribers can follow it from its start."""

    def __init__(self):
        # shortcut: a Run keeps every event, token chunks included, until it ends; cap or drop old chunks if Runs get long.
        self.items: list[tuple] = []
        self.finished = False
        self.error: Exception | None = None
        self.task: asyncio.Task | None = None
        self._changed = asyncio.Condition()

    async def publish(self, item: tuple) -> None:
        async with self._changed:
            self.items.append(item)
            self._changed.notify_all()

    async def finish(self, error: Exception | None) -> None:
        async with self._changed:
            self.finished, self.error = True, error
            self._changed.notify_all()

    async def follow(self) -> AsyncIterator[tuple]:
        seen = 0
        while True:
            async with self._changed:
                await self._changed.wait_for(lambda: len(self.items) > seen or self.finished)
                batch = self.items[seen:]
                seen += len(batch)
                done = self.finished and seen == len(self.items)
            for item in batch:
                yield item
            if done:
                if self.error:
                    raise self.error
                return


class Engine:
    def __init__(self, graph, saver, max_steps: int, run_timeout: float):
        self._graph = graph
        self._saver = saver
        self._max_steps = max_steps
        self._run_timeout = run_timeout
        # shortcut: in-process registry, valid for a single process; use a shared lock if the engine is ever scaled out.
        self._runs: dict[str, _Run] = {}

    @classmethod
    @asynccontextmanager
    async def open(
        cls,
        db_path: str,
        model: BaseChatModel,
        *,
        max_steps: int = 50,
        run_timeout: float = 600.0,
        subagent_timeout: float = 120.0,
    ) -> AsyncIterator["Engine"]:
        async with AsyncSqliteSaver.from_conn_string(db_path) as saver:
            graph = build_graph(model, saver, max_steps=max_steps, subagent_timeout=subagent_timeout)
            engine = cls(graph, saver, max_steps, run_timeout)
            try:
                yield engine
            finally:
                await engine._shutdown()

    async def _shutdown(self) -> None:
        runs = list(self._runs.values())
        tasks = [run.task for run in runs if run.task]
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        # A task cancelled before its first step never reaches its own `finish`, which would leave its subscribers waiting forever.
        for run in runs:
            await run.finish(None)

    def _config(self, session_id: str) -> dict:
        return {"configurable": {"thread_id": session_id}, "recursion_limit": self._max_steps}

    async def pending_form(self, session_id: str) -> dict | None:
        state = await self._graph.aget_state(self._config(session_id))
        return next((i.value for t in state.tasks for i in t.interrupts), None)

    async def messages(self, session_id: str) -> list[BaseMessage]:
        return (await self._graph.aget_state(self._config(session_id))).values.get("messages", [])

    async def subagent_messages(self, session_id: str, subagent_id: str) -> list[BaseMessage]:
        return await self.messages(subagent_thread(session_id, subagent_id))

    async def _unanswered_calls(self, session_id: str) -> list[dict]:
        """Tool calls of the last AI message that have no result and are not waiting on a Form: what a killed Run leaves behind."""
        if await self.pending_form(session_id):
            return []
        messages = await self.messages(session_id)
        answered = {m.tool_call_id for m in messages if isinstance(m, ToolMessage)}
        last_ai = next((m for m in reversed(messages) if isinstance(m, AIMessage)), None)
        return [c for c in (last_ai.tool_calls if last_ai else []) if c["id"] not in answered]

    async def interrupted(self, session_id: str) -> bool:
        return session_id not in self._runs and bool(await self._unanswered_calls(session_id))

    async def _abandon(self, session_id: str) -> None:
        calls = await self._unanswered_calls(session_id)
        if calls:
            notes = [
                ToolMessage(
                    "Interrupted before it finished; the result is unknown.",
                    tool_call_id=c["id"],
                    name=c["name"],
                    status="error",
                )
                for c in calls
            ]
            await self._graph.aupdate_state(self._config(session_id), {"messages": notes}, as_node="tools")

    async def subscribe(self, session_id: str) -> AsyncIterator[tuple]:
        """Follow the Session's in-flight Run from its start; yields nothing when no Run is in flight."""
        run = self._runs.get(session_id)
        if run:
            async for item in run.follow():
                yield item

    def send(self, session_id: str, text: str) -> AsyncIterator[tuple]:
        async def build():
            if await self.pending_form(session_id):
                raise FormPending(session_id)
            await self._abandon(session_id)
            return {"messages": [HumanMessage(text)]}

        return self._run(session_id, build)

    def resume(self, session_id: str) -> AsyncIterator[tuple]:
        async def build():
            calls = await self._unanswered_calls(session_id)
            if not calls:
                raise NothingToResume(session_id)
            # Subagents restart from scratch, so drop their partial transcripts first.
            for call in calls:
                await self._saver.adelete_thread(subagent_thread(session_id, call["id"]))
            return None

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

    # The Run lives in its own task, so a subscriber leaving never cancels it.
    async def _run(self, session_id: str, build: Callable[[], Awaitable[object]]) -> AsyncIterator[tuple]:
        if session_id in self._runs:
            raise SessionBusy(session_id)
        run = self._runs[session_id] = _Run()
        run.task = asyncio.create_task(self._drive(session_id, run, build))
        async for item in run.follow():
            yield item

    async def _drive(self, session_id: str, run: _Run, build: Callable[[], Awaitable[object]]) -> None:
        error = None
        try:
            async with asyncio.timeout(self._run_timeout):
                graph_input = await build()
                # durability="sync" persists each step before the next starts, so a killed process leaves a clean checkpoint.
                async for mode, chunk in self._graph.astream(
                    graph_input,
                    self._config(session_id),
                    stream_mode=["messages", "updates", "custom"],
                    durability="sync",
                ):
                    # `messages` is the Agent's reply only; Subagent progress arrives as `custom` events and tool results via `updates`.
                    if mode == "messages" and chunk[1].get("langgraph_node") != "agent":
                        continue
                    await run.publish((mode, chunk))
        except Exception as err:
            error = err
            if not isinstance(err, _CALLER_ERRORS):
                # The error also reaches subscribers, but a Run nobody follows would otherwise fail silently.
                logger.error("run failed: session=%s", session_id, exc_info=err)
        finally:
            self._runs.pop(session_id, None)
            await run.finish(error)
