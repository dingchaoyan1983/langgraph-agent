import asyncio
import logging
import re
import time
import uuid
from collections.abc import AsyncIterator, Awaitable, Callable, Sequence
from contextlib import asynccontextmanager
from dataclasses import replace
from datetime import datetime
from functools import partial
from pathlib import Path

from langchain_core.language_models import BaseChatModel
from langchain_core.messages import AIMessage, BaseMessage, HumanMessage, RemoveMessage, ToolMessage
from langgraph.checkpoint.sqlite.aio import AsyncSqliteSaver
from langgraph.errors import GraphRecursionError
from langgraph.types import Command
from llama_index.core.base.embeddings.base import BaseEmbedding

from .attachments import (
    Attachment,
    AttachmentNotFound,
    AttachmentStore,
    InvalidAttachment,
    StoredAttachment,
    check,
    clean_name,
    reference,
)
from .bedrock_knowledge import INLINE_LIMIT, BedrockKnowledge, BedrockTarget
from .catalog import Catalog, McpStatus, personal_dir
from .compaction import summarize, summary_message, window
from .documents import Document, DocumentStore
from .events import TASK_FAILED, TASK_FINISHED, TASK_STARTED, TASK_STOPPED, task_event
from .forms import FormField, InvalidAnswer, validate_answer
from .graph import build_graph
from .knowledge import Knowledge, KnowledgeDisabled
from .mcp_credentials import CredentialStore
from .mcp_pool import DEFAULT_REDIRECT_URI, McpPool
from .sessions import SessionPage, SessionStore, make_title
from .subagent import subagent_thread
from .tools import TOOL_TIMEOUT, kind_of_call
from .topics import Verdict, classify, load_topics

logger = logging.getLogger(__name__)


class SessionBusy(Exception):
    pass


class FormPending(Exception):
    pass


class NoPendingForm(Exception):
    pass


class NothingToResume(Exception):
    pass


class CannotCompact(Exception):
    """There is nothing to compress yet, or a Run was cut off and has to be resumed or given up first. The text is ours."""


class CompactionFailed(Exception):
    """The summary could not be written. Its text is only the type of what went wrong, because library errors can echo URLs and tokens."""


class WrongUser(Exception):
    pass


class InvalidUserId(Exception):
    pass


class InvalidSessionId(Exception):
    pass


class SessionNotFound(Exception):
    pass


class RunInterrupted(Exception):
    """A Run was stopped by Engine.interrupt; its subscribers get this as the end of their stream."""


# Mistakes by the caller: they reach the subscriber, but are not worth a log record.
_CALLER_ERRORS = (FormPending, NoPendingForm, NothingToResume, InvalidAnswer, WrongUser, InvalidUserId, InvalidSessionId, InvalidAttachment)
# A user id ends up in file paths, so it must not be able to climb out of its folder. A session id must not contain ":",
# which joins it to a Subagent's id in that Subagent's thread: a thread has no owner, so another user could address it.
_ID = re.compile(r"[A-Za-z0-9_-]{1,64}")


class _Run:
    """One in-flight Run. It buffers its events, so any number of subscribers can follow it from its start."""

    def __init__(self, user_id: str, carried: list | None = None):
        self.user_id = user_id
        # What a Run that goes on in an earlier reply (an answered Form, a resume) found already stored, so a late follower can be told it too.
        self.carried = carried
        # shortcut: a Run keeps every event, token chunks included, until it ends; cap or drop old chunks if Runs get long.
        self.items: list[tuple] = []
        self.finished = False
        self.error: Exception | None = None
        self.task: asyncio.Task | None = None
        self.interrupted = False
        # shortcut: built from published events only, so a Subagent whose start was written but not yet read when the Run was cancelled gets no task.stopped, and one whose end was written but not yet read gets a spurious one; have the task node register itself if that ever matters.
        # Subagents that have started and not ended, in the order they started.
        self.open_tasks: dict[str, None] = {}
        self._changed = asyncio.Condition()

    async def publish(self, item: tuple) -> None:
        mode, chunk = item
        if mode == "custom":
            event = chunk.get("event")
            if event == TASK_STARTED:
                self.open_tasks[chunk["id"]] = None
            elif event in (TASK_FINISHED, TASK_FAILED):
                self.open_tasks.pop(chunk["id"], None)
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
    def __init__(
        self,
        graph,
        saver,
        catalog: Catalog,
        sessions: SessionStore,
        attachments: AttachmentStore,
        max_steps: int,
        run_timeout: float,
        max_attachments: int,
        max_attachment_bytes: int,
        model: BaseChatModel,
        guard_model: BaseChatModel,
        root: Path | None,
        knowledge: Knowledge | None,
        max_document_bytes: int,
    ):
        self._graph = graph
        self._saver = saver
        self._catalog = catalog
        self._sessions = sessions
        self._attachments = attachments
        self.max_attachments = max_attachments
        self.max_attachment_bytes = max_attachment_bytes
        self._max_steps = max_steps
        self._run_timeout = run_timeout
        self._model = model
        self._guard_model = guard_model
        self._root = root
        self._knowledge = knowledge
        self.max_document_bytes = max_document_bytes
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
        max_steps: int = 100,
        run_timeout: float = 600.0,
        subagent_timeout: float = 120.0,
        tool_timeout: float = TOOL_TIMEOUT,
        max_attachments: int = 5,
        max_attachment_bytes: int = 5 * 1024 * 1024,
        guard_model: BaseChatModel | None = None,
        embed_model: BaseEmbedding | None = None,
        max_documents: int = 100,
        max_document_bytes: int = 20 * 1024 * 1024,
        bedrock_kb: BedrockTarget | None = None,
    ) -> AsyncIterator["Engine"]:
        root_path = Path(root) if root else None
        if bedrock_kb is not None:
            max_document_bytes = min(max_document_bytes, INLINE_LIMIT)
        async with AsyncSqliteSaver.from_conn_string(db_path) as saver:
            graph = build_graph(
                model,
                saver,
                guard_model=guard_model or model,
                root=root_path,
                max_steps=max_steps,
                subagent_timeout=subagent_timeout,
                tool_timeout=tool_timeout,
            )
            credentials = CredentialStore(saver.conn, saver.lock)
            await credentials.setup()
            sessions = SessionStore(saver.conn, saver.lock)
            await sessions.setup()
            attachments = AttachmentStore(saver.conn, saver.lock)
            await attachments.setup()
            knowledge = None
            if root_path and (bedrock_kb is not None or embed_model is not None):
                documents = DocumentStore(saver.conn, saver.lock)
                await documents.setup()
                await documents.fail_unfinished()
                folder_of = partial(personal_dir, root_path)
                limits = {"max_documents": max_documents, "max_document_bytes": max_document_bytes}
                if bedrock_kb is not None:
                    knowledge = BedrockKnowledge(documents, bedrock_kb, folder_of, **limits)
                else:
                    knowledge = Knowledge(documents, embed_model, folder_of, **limits)
            pool = McpPool(allow_private_urls=allow_private_urls, credentials=credentials, redirect_uri=oauth_redirect_uri)
            catalog = Catalog(root_path, pool, credentials, knowledge)
            engine = cls(graph, saver, catalog, sessions, attachments, max_steps, run_timeout, max_attachments, max_attachment_bytes, model, guard_model or model, root_path, knowledge, max_document_bytes)
            try:
                await engine._backfill()
                yield engine
            finally:
                await engine._shutdown()

    async def _backfill(self) -> None:
        """Register the Sessions that existed before the registry did, so they show up in the list; one that never had an owner stays out until somebody sends to it."""
        await self._saver.setup()  # the checkpoint tables are made on first use
        async with self._saver.lock:
            cursor = await self._saver.conn.execute("SELECT DISTINCT thread_id FROM checkpoints WHERE checkpoint_ns = ''")
            threads = [row[0] for row in await cursor.fetchall()]
        known = await self._sessions.ids()
        for thread in threads:
            if thread in known or not _ID.fullmatch(thread):  # a Subagent's thread has a ":" in it
                continue
            try:
                state = await self._graph.aget_state(self._config(thread))
                owner = state.values.get("user_id")
                if not owner or not _ID.fullmatch(owner):
                    continue
                first = next((m for m in state.values.get("messages", []) if isinstance(m, HumanMessage)), None)
                # shortcut: the time of the last checkpoint stands for both creation and last activity of an old Session.
                stamp = datetime.fromisoformat(state.created_at).timestamp() if state.created_at else time.time()
                await self._sessions.add_known(thread, owner, make_title(first.text) if first else "", stamp)
            except Exception:  # one Session that cannot be read must not keep the engine from opening
                logger.warning("could not register session %s", thread, exc_info=True)

    async def _shutdown(self) -> None:
        runs = list(self._runs.values())
        tasks = [run.task for run in runs if run.task]
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        # A task cancelled before its first step never reaches its own `finish`, which would leave its subscribers waiting forever.
        for run in runs:
            await run.finish(None)
        if self._knowledge:
            await self._knowledge.close()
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
        if await self._sessions.owner(session_id) not in (None, user_id):
            raise WrongUser(session_id)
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
        return [{**c, "kind": kind_of_call(last_ai, c)} for c in (last_ai.tool_calls if last_ai else []) if c["id"] not in answered]

    async def anchor(self, session_id: str, *, user_id: str) -> str | None:
        """The id of the user message the Session's latest Run answers: what that Run's reply is named after."""
        await self._check_user(session_id, user_id)
        users = [m for m in await self._messages(session_id) if isinstance(m, HumanMessage)]
        return users[-1].id if users else None

    async def interrupted(self, session_id: str, *, user_id: str) -> bool:
        await self._check_user(session_id, user_id)
        return session_id not in self._runs and bool(await self._unanswered_calls(session_id))

    async def owns(self, session_id: str, *, user_id: str) -> bool:
        """Whether the Session is registered to this user. A Session nobody is recorded as owning, one that does not exist and one that belongs to somebody else all give False."""
        self._require_valid_id(user_id)
        if not _ID.fullmatch(session_id):
            raise InvalidSessionId(session_id)
        return await self._sessions.owner(session_id) == user_id

    async def create_session(self, *, user_id: str) -> str:
        """A new, empty Session that belongs to the user, so nobody else can take its id."""
        self._require_valid_id(user_id)
        session_id = uuid.uuid4().hex
        await self._sessions.claim(session_id, user_id)
        return session_id

    async def list_sessions(self, *, user_id: str, limit: int = 20, cursor: str | None = None) -> SessionPage:
        """The user's Sessions, most recently used first; pass the previous page's `next_cursor` for the next one."""
        self._require_valid_id(user_id)
        page = await self._sessions.page(user_id, limit, cursor)
        return SessionPage([replace(s, running=s.id in self._runs) for s in page.sessions], page.next_cursor)

    async def interrupt(self, session_id: str, *, user_id: str) -> bool:
        """Stop the Session's Run and wait until it is gone; False when none was running. What it leaves behind is what a killed process would: `resume` continues it, a new message abandons it."""
        await self._check_user(session_id, user_id)
        run = self._runs.get(session_id)
        if run is None or run.task is None:
            return False
        run.interrupted = True
        run.task.cancel()
        await asyncio.wait([run.task])
        if self._runs.get(session_id) is run:
            # Cancelled before its first step, so `_drive` never ran to clean up after itself.
            del self._runs[session_id]
            await run.finish(RunInterrupted(session_id))
        return True

    async def compact(self, session_id: str, *, user_id: str) -> None:
        """Write the Session's conversation as a summary that the model reads in its place from now on; no message is deleted.
        Only an idle Session can be compressed. A summary that cannot be written leaves the Session as it was."""
        await self._check_user(session_id, user_id)
        if session_id in self._runs:
            raise SessionBusy(session_id)
        # Taking the Session's slot keeps a message from starting a Run, or a second compression, while the summary is written.
        slot = self._runs[session_id] = _Run(user_id)
        try:
            if await self._pending_form(session_id):
                raise FormPending(session_id)
            if await self._unanswered_calls(session_id):
                raise CannotCompact("a Run was interrupted: resume it or send a message first")
            await self._drop_unchecked(session_id)
            messages = await self._messages(session_id)
            if not window(messages)[1]:
                raise CannotCompact("nothing to compress")
            try:
                text = await summarize(self._model, messages, self._attachments)
            except Exception as err:
                logger.warning("could not compress session %s", session_id, exc_info=err)
                raise CompactionFailed(type(err).__name__) from err
            await self._graph.aupdate_state(self._config(session_id), {"messages": [summary_message(text)]}, as_node="guard")
        finally:
            self._runs.pop(session_id, None)
            await slot.finish(None)

    async def delete_session(self, session_id: str, *, user_id: str) -> None:
        """Remove the Session: its conversation, its Subagents' conversations and its place in the list. Refused while a Run is in flight."""
        await self._check_user(session_id, user_id)
        if session_id in self._runs:
            raise SessionBusy(session_id)
        # Taking the Session's slot keeps a message from starting a Run in the middle of the deletion.
        slot = self._runs[session_id] = _Run(user_id)
        try:
            if await self._sessions.owner(session_id) is None:
                raise SessionNotFound(session_id)
            async with self._saver.lock:
                # Compared as text, not with LIKE, because "_" in an id would be a wildcard.
                found = await self._saver.conn.execute(
                    "SELECT DISTINCT thread_id FROM checkpoints WHERE thread_id = ? OR substr(thread_id, 1, ?) = ?",
                    (session_id, len(session_id) + 1, f"{session_id}:"),
                )
                threads = [row[0] for row in await found.fetchall()]
            for thread in threads:
                await self._saver.adelete_thread(thread)
            # Last, so that a deletion that broke off halfway can be run again.
            await self._attachments.delete_session(session_id)
            await self._sessions.delete(session_id)
        finally:
            self._runs.pop(session_id, None)
            await slot.finish(None)

    async def attachment(self, session_id: str, attachment_id: str, *, user_id: str) -> StoredAttachment:
        """A file that came with one of the Session's messages."""
        await self._check_user(session_id, user_id)
        stored = await self._attachments.get(attachment_id)
        if stored is None or stored.session_id != session_id:
            raise AttachmentNotFound(attachment_id)
        return stored

    async def check_topic(self, text: str, *, user_id: str) -> Verdict | None:
        """What the topic check would say about a message, with no Session or Run involved; None when no topic restriction is configured. A check that cannot be made raises `TopicCheckFailed`."""
        self._require_valid_id(user_id)
        topics = load_topics(self._root)
        if topics is None:
            return None
        return await classify(self._guard_model, topics, [HumanMessage(text)], self._attachments)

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

    async def mcp_add(self, user_id: str, name: str, *, url, headers=None, oauth=None) -> McpStatus:
        """Adds a personal MCP server for the user; raises `InvalidServer` for one that may not be added and `ServerExists` for a taken name."""
        self._require_valid_id(user_id)
        return await self._catalog.add(user_id, name, url=url, headers=headers, oauth=oauth)

    async def mcp_remove(self, user_id: str, name: str) -> None:
        """Removes one of the user's personal MCP servers, with the connection and the credentials the user has for it."""
        self._require_valid_id(user_id)
        await self._catalog.remove(user_id, name)

    @property
    def knowledge_enabled(self) -> bool:
        return self._knowledge is not None

    def _knowledge_of(self, user_id: str) -> Knowledge:
        self._require_valid_id(user_id)
        if self._knowledge is None:
            raise KnowledgeDisabled
        return self._knowledge

    async def knowledge_add(self, user_id: str, name: str, data: bytes) -> Document:
        return await self._knowledge_of(user_id).add(user_id, name, data)

    async def knowledge_list(self, user_id: str) -> list[Document]:
        return await self._knowledge_of(user_id).documents(user_id)

    async def knowledge_retry(self, user_id: str, doc_id: str) -> Document:
        return await self._knowledge_of(user_id).retry(user_id, doc_id)

    async def knowledge_delete(self, user_id: str, doc_id: str) -> None:
        await self._knowledge_of(user_id).delete(user_id, doc_id)

    async def _abandon(self, session_id: str) -> None:
        calls = await self._unanswered_calls(session_id)
        if calls:
            notes = [
                ToolMessage(
                    "Interrupted before it finished; the result is unknown.",
                    tool_call_id=c["id"],
                    name=c["name"],
                    status="error",
                    additional_kwargs={"tool_kind": c["kind"]},
                )
                for c in calls
            ]
            await self._graph.aupdate_state(self._config(session_id), {"messages": notes}, as_node="tools")

    async def _drop_unchecked(self, session_id: str) -> None:
        """A message that never got through the topic check (the check failed or was cut off) would be kept twice once the user sends it again."""
        messages = await self._messages(session_id)
        last = messages[-1] if messages else None
        if isinstance(last, HumanMessage) and not last.additional_kwargs.get("checked"):
            await self._graph.aupdate_state(self._config(session_id), {"messages": [RemoveMessage(id=last.id)]}, as_node="guard")

    async def subscribe(self, session_id: str, *, user_id: str) -> AsyncIterator[tuple]:
        """Follow the Session's in-flight Run from its start; yields nothing when no Run is in flight.
        A Run that goes on in an earlier reply (an answered Form, a resume) is preceded by `("history", messages)`: what was stored when it began.
        Without it a follower would read results of calls it was never told of."""
        await self._check_user(session_id, user_id)
        run = self._runs.get(session_id)
        if run:
            if run.carried:
                yield ("history", run.carried)
            async for item in run.follow():
                yield item

    def send(self, session_id: str, text: str, *, user_id: str, attachments: Sequence[Attachment] = (), message_id: str | None = None) -> AsyncIterator[tuple]:
        """Start a Run with a user message, which may bring files along. A file the engine will not take raises InvalidAttachment, before anything is stored."""
        checked: list[tuple[str, str, bytes]] = []

        def check_files() -> None:
            if len(attachments) > self.max_attachments:
                raise InvalidAttachment(f"at most {self.max_attachments} attachments per message")
            checked.extend((*check(a.name, a.data, self.max_attachment_bytes), a.data) for a in attachments)

        async def build():
            if await self._pending_form(session_id):
                raise FormPending(session_id)
            await self._abandon(session_id)
            await self._drop_unchecked(session_id)
            refs = [reference(await self._attachments.add(session_id, name, mime, data), name, mime, len(data)) for name, mime, data in checked]
            message = HumanMessage(text, id=message_id, additional_kwargs={"attachments": refs} if refs else {})
            return {"messages": [message], "user_id": user_id}

        title = make_title(text) or (make_title(clean_name(attachments[0].name)) if attachments else "")
        return self._run(session_id, user_id, build, title=title, precheck=check_files)

    def resume(self, session_id: str, *, user_id: str) -> AsyncIterator[tuple]:
        async def build():
            calls = await self._unanswered_calls(session_id)
            if not calls:
                raise NothingToResume(session_id)
            # Subagents restart from scratch, so drop their partial transcripts first.
            for call in calls:
                await self._saver.adelete_thread(subagent_thread(session_id, call["id"]))
            return None

        return self._run(session_id, user_id, build, continues=True)

    def reply(self, session_id: str, answer: dict, *, user_id: str) -> AsyncIterator[tuple]:
        async def build():
            form = await self._require_form(session_id)
            fields = [FormField.model_validate(f) for f in form["fields"]]
            return Command(resume={"answer": validate_answer(fields, answer)})

        return self._run(session_id, user_id, build, continues=True)

    def cancel(self, session_id: str, message: str | None = None, *, user_id: str) -> AsyncIterator[tuple]:
        async def build():
            await self._require_form(session_id)
            return Command(resume={"cancelled": message or "User cancelled this question"})

        return self._run(session_id, user_id, build, continues=True)

    async def _require_form(self, session_id: str) -> dict:
        form = await self._pending_form(session_id)
        if form is None:
            raise NoPendingForm(session_id)
        return form

    # The Run lives in its own task, so a subscriber leaving never cancels it.
    async def _run(
        self,
        session_id: str,
        user_id: str,
        build: Callable[[], Awaitable[object]],
        title: str | None = None,
        precheck: Callable[[], None] | None = None,
        continues: bool = False,
    ) -> AsyncIterator[tuple]:
        # Before the Run is registered: a stranger must neither hold the Session busy nor learn that it is.
        await self._check_user(session_id, user_id)
        carried = await self._messages(session_id) if continues else None
        if precheck:  # before the claim, so that a refused first message does not start a Session
            precheck()
        # Only a message may start a Session; the claim also settles who wins when two users pick the same new id at once.
        # A Session that is busy is registered already, and one being deleted must not be registered again.
        if title is not None and session_id not in self._runs and await self._sessions.claim(session_id, user_id, title) != user_id:
            raise WrongUser(session_id)
        if session_id in self._runs:
            raise SessionBusy(session_id)
        run = self._runs[session_id] = _Run(user_id, carried)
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
                config["configurable"]["attachments"] = self._attachments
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
        except asyncio.CancelledError:
            if not run.interrupted:  # the engine is closing
                raise
            error = RunInterrupted(session_id)
            for subagent_id in run.open_tasks:
                await run.publish(("custom", task_event(TASK_STOPPED, subagent_id)))
        except Exception as err:
            error = err
            if isinstance(err, GraphRecursionError):
                # The state is kept with its unanswered tool calls, so the client can `resume`; no traceback needed.
                logger.warning("run hit the step limit: session=%s", session_id)
            elif not isinstance(err, _CALLER_ERRORS):
                # The error also reaches subscribers, but a Run nobody follows would otherwise fail silently.
                logger.error("run failed: session=%s", session_id, exc_info=err)
        finally:
            self._runs.pop(session_id, None)
            try:
                try:
                    await self._sessions.touch(session_id)
                except Exception:
                    logger.warning("could not stamp session %s", session_id, exc_info=True)
            finally:
                await run.finish(error)  # whatever happens above, whoever follows this Run must hear that it ended
