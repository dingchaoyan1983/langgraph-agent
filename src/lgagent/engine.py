import asyncio
import logging
import re
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from pathlib import Path

from langchain_core.language_models import BaseChatModel
from langchain_core.messages import AIMessage, BaseMessage, HumanMessage, ToolMessage
from langgraph.checkpoint.sqlite.aio import AsyncSqliteSaver
from langgraph.types import Command

from .catalog import Catalog, McpStatus
from .forms import FormField, InvalidAnswer, validate_answer
from .graph import build_graph
from .mcp_credentials import CredentialStore
from .mcp_pool import DEFAULT_REDIRECT_URI, McpPool
from .subagent import subagent_thread
from .tools import TOOL_TIMEOUT

logger = logging.getLogger(__name__)


class SessionBusy(Exception):
    pass


class FormPending(Exception):
    pass


class NoPendingForm(Exception):
    pass


class NothingToResume(Exception):
    pass


class WrongUser(Exception):
    pass


class InvalidUserId(Exception):
    pass


class InvalidSessionId(Exception):
    pass


# Mistakes by the caller: they reach the subscriber, but are not worth a log record.
_CALLER_ERRORS = (FormPending, NoPendingForm, NothingToResume, InvalidAnswer, WrongUser, InvalidUserId, InvalidSessionId)
# A user id ends up in file paths, so it must not be able to climb out of its folder. A session id must not contain ":",
# which joins it to a Subagent's id in that Subagent's thread: a thread has no owner, so another user could address it.
_ID = re.compile(r"[A-Za-z0-9_-]{1,64}")


class _Run:
    """One in-flight Run. It buffers its events, so any number of subscribers can follow it from its start."""

    def __init__(self, user_id: str):
        self.user_id = user_id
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
    def __init__(self, graph, saver, catalog: Catalog, max_steps: int, run_timeout: float):
        self._graph = graph
        self._saver = saver
        self._catalog = catalog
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
        root: str | Path | None = None,
        allow_private_urls: bool = False,
        oauth_redirect_uri: str = DEFAULT_REDIRECT_URI,
        max_steps: int = 50,
        run_timeout: float = 600.0,
        subagent_timeout: float = 120.0,
        tool_timeout: float = TOOL_TIMEOUT,
    ) -> AsyncIterator["Engine"]:
        async with AsyncSqliteSaver.from_conn_string(db_path) as saver:
            graph = build_graph(model, saver, max_steps=max_steps, subagent_timeout=subagent_timeout, tool_timeout=tool_timeout)
            credentials = CredentialStore(saver.conn, saver.lock)
            await credentials.setup()
            pool = McpPool(allow_private_urls=allow_private_urls, credentials=credentials, redirect_uri=oauth_redirect_uri)
            engine = cls(graph, saver, Catalog(Path(root) if root else None, pool, credentials), max_steps, run_timeout)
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
        await self._catalog.close()

    def _config(self, session_id: str) -> dict:
        return {"configurable": {"thread_id": session_id}, "recursion_limit": self._max_steps}

    @staticmethod
    def _require_valid_id(user_id: str) -> None:
        if not _ID.fullmatch(user_id):
            raise InvalidUserId(user_id)

    async def _check_user(self, session_id: str, user_id: str) -> None:
        self._require_valid_id(user_id)
        if not _ID.fullmatch(session_id):
            raise InvalidSessionId(session_id)
        # A starting Run has no checkpoint yet (its tools are still loading), so its owner is only known here.
        run = self._runs.get(session_id)
        if run and run.user_id != user_id:
            raise WrongUser(session_id)
        owner = (await self._graph.aget_state(self._config(session_id))).values.get("user_id")
        if owner not in (None, user_id):
            raise WrongUser(session_id)

    async def _pending_form(self, session_id: str) -> dict | None:
        state = await self._graph.aget_state(self._config(session_id))
        return next((i.value for t in state.tasks for i in t.interrupts), None)

    async def _messages(self, session_id: str) -> list[BaseMessage]:
        return (await self._graph.aget_state(self._config(session_id))).values.get("messages", [])

    async def pending_form(self, session_id: str, *, user_id: str) -> dict | None:
        await self._check_user(session_id, user_id)
        return await self._pending_form(session_id)

    async def messages(self, session_id: str, *, user_id: str) -> list[BaseMessage]:
        await self._check_user(session_id, user_id)
        return await self._messages(session_id)

    async def subagent_messages(self, session_id: str, subagent_id: str, *, user_id: str) -> list[BaseMessage]:
        await self._check_user(session_id, user_id)
        return await self._messages(subagent_thread(session_id, subagent_id))

    async def _unanswered_calls(self, session_id: str) -> list[dict]:
        """Tool calls of the last AI message that have no result and are not waiting on a Form: what a killed Run leaves behind."""
        if await self._pending_form(session_id):
            return []
        messages = await self._messages(session_id)
        answered = {m.tool_call_id for m in messages if isinstance(m, ToolMessage)}
        last_ai = next((m for m in reversed(messages) if isinstance(m, AIMessage)), None)
        return [c for c in (last_ai.tool_calls if last_ai else []) if c["id"] not in answered]

    async def interrupted(self, session_id: str, *, user_id: str) -> bool:
        await self._check_user(session_id, user_id)
        return session_id not in self._runs and bool(await self._unanswered_calls(session_id))

    async def mcp_status(self, user_id: str) -> list[McpStatus]:
        """The MCP servers the user can use and how each stands."""
        self._require_valid_id(user_id)
        return await self._catalog.status(user_id)

    async def mcp_authorize(self, user_id: str, name: str) -> str | None:
        """Start authorizing one of the user's OAuth servers; returns the URL to open, or None when it is already authorized."""
        self._require_valid_id(user_id)
        return await self._catalog.authorize(user_id, name)

    async def mcp_complete(self, user_id: str, name: str, callback_url: str) -> None:
        """Finish an authorization with the URL the browser ended up on; raises `AuthFailed` when it did not work."""
        self._require_valid_id(user_id)
        await self._catalog.complete(user_id, name, callback_url)

    async def mcp_complete_callback(self, callback_url: str) -> None:
        """Like `mcp_complete`, for a callback that carries no user, such as the browser coming back on its own: the `state` in the URL finds the authorization."""
        await self._catalog.complete_callback(callback_url)

    async def mcp_cancel(self, user_id: str, name: str) -> None:
        self._require_valid_id(user_id)
        await self._catalog.cancel(user_id, name)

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

    async def subscribe(self, session_id: str, *, user_id: str) -> AsyncIterator[tuple]:
        """Follow the Session's in-flight Run from its start; yields nothing when no Run is in flight."""
        await self._check_user(session_id, user_id)
        run = self._runs.get(session_id)
        if run:
            async for item in run.follow():
                yield item

    def send(self, session_id: str, text: str, *, user_id: str) -> AsyncIterator[tuple]:
        async def build():
            if await self._pending_form(session_id):
                raise FormPending(session_id)
            await self._abandon(session_id)
            return {"messages": [HumanMessage(text)], "user_id": user_id}

        return self._run(session_id, user_id, build)

    def resume(self, session_id: str, *, user_id: str) -> AsyncIterator[tuple]:
        async def build():
            calls = await self._unanswered_calls(session_id)
            if not calls:
                raise NothingToResume(session_id)
            # Subagents restart from scratch, so drop their partial transcripts first.
            for call in calls:
                await self._saver.adelete_thread(subagent_thread(session_id, call["id"]))
            return None

        return self._run(session_id, user_id, build)

    def reply(self, session_id: str, answer: dict, *, user_id: str) -> AsyncIterator[tuple]:
        async def build():
            form = await self._require_form(session_id)
            fields = [FormField.model_validate(f) for f in form["fields"]]
            return Command(resume={"answer": validate_answer(fields, answer)})

        return self._run(session_id, user_id, build)

    def cancel(self, session_id: str, message: str | None = None, *, user_id: str) -> AsyncIterator[tuple]:
        async def build():
            await self._require_form(session_id)
            return Command(resume={"cancelled": message or "User cancelled this question"})

        return self._run(session_id, user_id, build)

    async def _require_form(self, session_id: str) -> dict:
        form = await self._pending_form(session_id)
        if form is None:
            raise NoPendingForm(session_id)
        return form

    # The Run lives in its own task, so a subscriber leaving never cancels it.
    async def _run(self, session_id: str, user_id: str, build: Callable[[], Awaitable[object]]) -> AsyncIterator[tuple]:
        # Before the Run is registered: a stranger must neither hold the Session busy nor learn that it is.
        await self._check_user(session_id, user_id)
        if session_id in self._runs:
            raise SessionBusy(session_id)
        run = self._runs[session_id] = _Run(user_id)
        run.task = asyncio.create_task(self._drive(session_id, user_id, run, build))
        async for item in run.follow():
            yield item

    async def _drive(self, session_id: str, user_id: str, run: _Run, build: Callable[[], Awaitable[object]]) -> None:
        error = None
        try:
            async with asyncio.timeout(self._run_timeout):
                graph_input = await build()
                config = self._config(session_id)
                toolset = config["configurable"]["toolset"] = await self._catalog.toolset(user_id)
                for notice in toolset.notices:
                    await run.publish(("custom", notice))
                # durability="sync" persists each step before the next starts, so a killed process leaves a clean checkpoint.
                async for mode, chunk in self._graph.astream(
                    graph_input,
                    config,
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
