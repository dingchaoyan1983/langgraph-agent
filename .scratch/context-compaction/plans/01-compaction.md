# 01: 用户手动压缩 Session 的上下文

**Goal:** Session 空闲时，用户点"压缩"，引擎把此前的对话写成一份摘要追加成一条消息；之后模型只读"摘要 + 摘要之后的消息"，页面仍显示完整对话，并在压缩点显示可展开的摘要。

**Architecture:**

- 新模块 `src/lgagent/compaction.py`：`is_summary`、`summary_message`、`window`（模型读到的部分）、`summarize`（调模型写摘要）。
- 摘要是 `messages` 里的一条 `SystemMessage`（`additional_kwargs["summary"] = True`），不删任何消息，见 `docs/adr/0003-compression-adds-a-summary-message.md`。
- `graph.py` 的 `agent` 节点用 `window()`：系统提示里带上摘要，历史只取摘要之后的消息。
- `Engine.compact` 像 `delete_session` 一样占住 Session 的 Run 位置（`self._runs`），所以压缩期间不能发消息，也不会两次压缩同时进行。它检查空闲、调 `summarize`、用 `aupdate_state(..., as_node="guard")` 追加摘要（`_drop_unchecked` 同样这样写检查点）。
- `POST /sessions/{id}/compact` 返回 204。`history()` 把摘要渲染成 `role: "system"` 的消息，部件是 `data-summary {text}`。
- 前端：`Api.compact`，`toTurns` 新增 `summary` 一种 `Turn`，`Transcript` 渲染成可折叠的分隔提示，`Composer` 旁加"压缩"按钮，压缩成功后用服务端返回的历史替换页面上的消息。

**Tech Stack:** Python（`langchain-core`、`langgraph`、Starlette、pytest）、TypeScript/React（AI SDK `useChat`、vitest、Testing Library）。

**Spec:** 无独立 spec，需求与决定来自对话，已写入 `CONTEXT.md`（"压缩""摘要"两条）和 `docs/adr/0003-compression-adds-a-summary-message.md`。

**Ticket:** 无。

**Global Constraints:**

- 手动触发，没有自动压缩，没有按 token 数的触发线。
- 只在 Session 空闲时能压缩：没有进行中的 Run（`SessionBusy`）、没有待答 Form（`FormPending`）、没有被中断而未续跑的 Run（`CannotCompact`）。上次压缩之后没有新消息时也不压缩（`CannotCompact`）。
- 摘要覆盖压缩点之前的全部消息，不保留最近一轮原文。再次压缩时，上一份摘要连同其后的消息一起写成新摘要。
- 写摘要的模型是主模型；它读到的附件和主 Agent 读到的一样（经 `with_attachments`，图片也在内）。工具结果在交给它之前，每条最多 `TOOL_RESULT_CHARS`（4000）个字符。
- 不删任何消息；摘要是 `SystemMessage`，不是 `HumanMessage` 或 `AIMessage`，所以话题检查的 `_history`、`Engine.anchor`、`_backfill` 的标题都不会碰到它。
- 摘要写不出来（模型报错、超时、空回复）时，Session 保持原样，接口返回 502，错误文字只有固定的一句，不带异常内容。
- 只压主 Agent 的 Session，Subagent 的线程不压；终端 CLI 不加命令；没有"撤销压缩"。
- 不改历史计划文档、`docs/research/`、`docs/specs/`。
- 已知的遗留问题：`TOOLS = []`，测试里用的 `add` 工具不存在，全量 pytest 里有 13 个与本计划无关的失败（`Unknown tool: add`），分布是 `test_engine` 3、`test_playground_demo` 1、`test_server` 2、`test_tool_kinds` 5、`test_tools` 1、`test_users` 1。新增失败才算问题。
- 改带中文的文件只用 edit 或 write 工具，不要用 PowerShell 管道给 Python 传中文（上一批因此写出过乱码）。需要脚本时，中文只写在脚本文件里，并用 `encoding="utf-8", newline=""` 读写。

**Checks:**

- `uv run pytest tests/test_compaction.py tests/test_compact.py tests/test_server_compact.py tests/test_ui_stream.py`
- `cd playground; pnpm typecheck`
- `cd playground; pnpm test`

## Task 1: `compaction` 模块

**Files:**

- Create: `src/lgagent/compaction.py`
- Test: `tests/test_compaction.py`

**Interfaces:**

- Consumes: `with_attachments(messages: list[BaseMessage], store: AttachmentStore) -> list[BaseMessage]`（`attachments.py`）；`FakeModel`、`ai`（`tests/fakes.py`）。
- Produces:
  - `SUMMARY_PROMPT: str`、`TOOL_RESULT_CHARS: int`
  - `is_summary(message: BaseMessage) -> bool`
  - `summary_message(text: str) -> SystemMessage`：带新的 id 和 `additional_kwargs={"summary": True}`
  - `window(messages: Sequence[BaseMessage]) -> tuple[SystemMessage | None, list[BaseMessage]]`：最后一条摘要，和它之后的消息；没有摘要时是 `(None, 全部)`
  - `async summarize(model: BaseChatModel, messages: Sequence[BaseMessage], store: AttachmentStore) -> str`

**Checks:**

- `uv run pytest tests/test_compaction.py`

- [ ] **Step 1: 写失败的测试**

新建 `tests/test_compaction.py`：

```python
import pytest
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage

from fakes import FakeModel, ai
from lgagent.compaction import SUMMARY_PROMPT, TOOL_RESULT_CHARS, is_summary, summarize, summary_message, window


def asked(reply="summary"):
    """A model that records what it is asked and answers `reply`; the second item is the list of prompts."""
    prompts = []

    def respond(messages):
        prompts.append(messages)
        return ai(reply)

    return FakeModel(respond=respond), prompts


def words(prompt):
    return "\n".join(b["text"] for b in prompt[1].content if b["type"] == "text")


def test_a_summary_is_told_from_other_messages_by_its_mark():
    assert is_summary(summary_message("S"))
    assert not is_summary(HumanMessage("S"))


def test_without_a_summary_the_window_is_everything():
    messages = [HumanMessage("a"), AIMessage("b")]
    assert window(messages) == (None, messages)


def test_the_window_is_the_last_summary_and_what_follows_it():
    first, second, after = summary_message("S1"), summary_message("S2"), HumanMessage("c")
    assert window([HumanMessage("a"), first, HumanMessage("b"), second, after]) == (second, [after])


async def test_the_summary_is_written_from_the_earlier_summary_and_the_messages_after_it():
    model, prompts = asked("  new summary \n")
    messages = [HumanMessage("old"), summary_message("S1"), HumanMessage("question"), AIMessage("answer")]
    assert await summarize(model, messages, None) == "new summary"
    assert prompts[0][0].content == SUMMARY_PROMPT
    text = words(prompts[0])
    assert "S1" in text and "[user]\nquestion" in text and "[assistant]\nanswer" in text
    assert "old" not in text


async def test_a_long_tool_result_is_cut_in_what_the_model_is_asked_to_summarize():
    model, prompts = asked()
    call = {"id": "c1", "name": "grep", "args": {"q": "x"}, "type": "tool_call"}
    messages = [HumanMessage("q"), AIMessage("", tool_calls=[call]), ToolMessage("y" * 10_000, tool_call_id="c1", name="grep")]
    await summarize(model, messages, None)
    text = words(prompts[0])
    assert '[call grep] {"q": "x"}' in text
    assert "y" * TOOL_RESULT_CHARS in text and "y" * (TOOL_RESULT_CHARS + 1) not in text


async def test_an_empty_summary_is_an_error_not_a_summary():
    model, _ = asked("  ")
    with pytest.raises(ValueError):
        await summarize(model, [HumanMessage("q")], None)
```

Expected: 本步骤只新建测试文件。

- [ ] **Step 2: 运行，确认是红的**

```powershell
uv run pytest tests/test_compaction.py -q
```

Expected: 收集阶段失败，`ModuleNotFoundError: No module named 'lgagent.compaction'`。

- [ ] **Step 3: 写模块**

新建 `src/lgagent/compaction.py`：

```python
"""Compression: the summary a user asks for, and how the model reads a Session once it has one."""

import json
import uuid
from collections.abc import Sequence

from langchain_core.language_models import BaseChatModel
from langchain_core.messages import AIMessage, BaseMessage, HumanMessage, SystemMessage, ToolMessage

from .attachments import AttachmentStore, with_attachments

SUMMARY_PROMPT = (
    "You compress a conversation between a user and an assistant into a summary that takes its place. "
    "Write in the language the user writes in. Keep what the assistant needs to carry on: the user's goals and requests, decisions made, "
    "facts and values learned (names, numbers, paths, identifiers), what was done and what is still open, and the key points of every attached file. "
    "Leave out pleasantries and whatever is no longer needed. If the conversation starts with an earlier summary, fold it into yours. Reply with the summary only."
)
# A tool result is usually the biggest thing in a conversation; the summary needs its gist, not all of it.
TOOL_RESULT_CHARS = 4000


def is_summary(message: BaseMessage) -> bool:
    return isinstance(message, SystemMessage) and bool(message.additional_kwargs.get("summary"))


def summary_message(text: str) -> SystemMessage:
    return SystemMessage(text, id=uuid.uuid4().hex, additional_kwargs={"summary": True})


def window(messages: Sequence[BaseMessage]) -> tuple[SystemMessage | None, list[BaseMessage]]:
    """What the model reads of a Session: its last summary, and the messages after it."""
    start = max((i for i, m in enumerate(messages) if is_summary(m)), default=-1)
    return (messages[start] if start >= 0 else None), list(messages[start + 1 :])


def _text(text: str) -> dict:
    return {"type": "text", "text": text}


def _render(message: BaseMessage) -> list[dict]:
    if isinstance(message, HumanMessage):
        if isinstance(message.content, str):
            return [_text(f"[user]\n{message.content}")]
        return [_text("[user]"), *message.content]
    if isinstance(message, AIMessage):
        calls = [f"[call {c['name']}] {json.dumps(c['args'], ensure_ascii=False)}" for c in message.tool_calls]
        return [_text("\n".join(filter(None, ["[assistant]", message.text, *calls])))]
    if isinstance(message, ToolMessage):
        result = message.text
        if len(result) > TOOL_RESULT_CHARS:
            result = f"{result[:TOOL_RESULT_CHARS]}…(cut: {len(result)} characters in all)"
        return [_text(f"[result of {message.name}]\n{result}")]
    return []


async def summarize(model: BaseChatModel, messages: Sequence[BaseMessage], store: AttachmentStore) -> str:
    """The conversation from its last summary on, written as one summary. Its files are read as the Agent reads them."""
    earlier, recent = window(messages)
    blocks = [_text(f"[summary of the conversation before]\n{earlier.text}")] if earlier else []
    for message in await with_attachments(recent, store):
        blocks.extend(_render(message))
    # shortcut: the whole conversation goes in one call, so one longer than the model's window fails here; summarize it in pieces if that happens.
    reply = await model.ainvoke([SystemMessage(SUMMARY_PROMPT), HumanMessage(blocks)])
    if not reply.text.strip():
        raise ValueError("the model wrote an empty summary")
    return reply.text.strip()
```

Expected: 只新增这个文件。

- [ ] **Step 4: 运行，确认变绿**

```powershell
uv run pytest tests/test_compaction.py -q
```

Expected: 6 个用例全部通过。

## Task 2: `Engine.compact`，`agent` 节点读摘要

**Files:**

- Modify: `src/lgagent/graph.py:82-86`（`agent` 节点）
- Modify: `src/lgagent/engine.py`（异常类、`Engine.__init__`、`Engine.open`、新增 `compact`）
- Modify: `tests/fakes.py`（加 `summarizing`、`prompt_text`）
- Test: `tests/test_compact.py`

**Interfaces:**

- Consumes: Task 1 的 `window`、`summarize`、`summary_message`；`Engine._pending_form`、`_unanswered_calls`、`_drop_unchecked`、`_messages`（已有）。
- Produces:
  - `class CannotCompact(Exception)`、`class CompactionFailed(Exception)`（`engine.py`）
  - `async Engine.compact(session_id: str, *, user_id: str) -> None`：成功时检查点末尾多一条摘要消息；`SessionBusy`、`FormPending`、`CannotCompact`、`CompactionFailed`、`WrongUser`、`InvalidSessionId`、`InvalidUserId` 时检查点不变。
  - `Engine.__init__` 新增参数 `model: BaseChatModel`，放在 `guard_model` 之前。
  - `tests/fakes.py`：`summarizing() -> tuple[FakeModel, list]`（每条消息回答"reply"，摘要依次是"S1""S2"…，第二项是被要求写摘要时收到的 prompt 列表）、`prompt_text(prompt) -> str`。

**Checks:**

- `uv run pytest tests/test_compact.py tests/test_compaction.py tests/test_topic_guard.py tests/test_interrupt.py tests/test_delete.py`

- [ ] **Step 1: 测试辅助**

在 `tests/fakes.py` 里，把导入行 `from lgagent.subagent import SUBAGENT_PROMPT` 之前加 `from lgagent.compaction import SUMMARY_PROMPT`（保持字母序），并在文件末尾追加：

```python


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
```

Expected: 现有测试不受影响。

- [ ] **Step 2: 写失败的测试**

新建 `tests/test_compact.py`：

```python
import asyncio

import pytest

from fakes import FakeModel, ai, calls, prompt_text, summarizing, three_subagents
from lgagent.attachments import Attachment
from lgagent.compaction import SUMMARY_PROMPT, is_summary
from lgagent.engine import CannotCompact, CompactionFailed, Engine, FormPending, RunInterrupted, SessionBusy, WrongUser

USER = "alice"
FORM_ARGS = {"fields": [{"key": "city", "type": "string", "label": "City"}]}


@pytest.fixture
def db(tmp_path):
    return str(tmp_path / "sessions.db")


async def drain(stream):
    return [item async for item in stream]


async def collect(stream):
    items = []
    try:
        async for item in stream:
            items.append(item)
    except RunInterrupted:
        pass
    return items


async def test_after_a_compression_the_model_reads_the_summary_and_what_comes_after(db):
    model, _ = summarizing()
    async with Engine.open(db, model) as engine:
        await drain(engine.send("s1", "first question", user_id=USER))
        await engine.compact("s1", user_id=USER)
        await drain(engine.send("s1", "second question", user_id=USER))
        system, *rest = model.seen[-1]
        assert "S1" in system.content
        assert [m.content for m in rest] == ["second question"]


async def test_compressing_deletes_no_message(db):
    model, _ = summarizing()
    async with Engine.open(db, model) as engine:
        await drain(engine.send("s1", "hello", user_id=USER))
        before = await engine.messages("s1", user_id=USER)
        await engine.compact("s1", user_id=USER)
        after = await engine.messages("s1", user_id=USER)
        assert after[:-1] == before
        assert is_summary(after[-1]) and after[-1].text == "S1"


async def test_a_second_compression_folds_the_first_summary_in(db):
    model, asked = summarizing()
    async with Engine.open(db, model) as engine:
        await drain(engine.send("s1", "alpha question", user_id=USER))
        await engine.compact("s1", user_id=USER)
        await drain(engine.send("s1", "beta question", user_id=USER))
        await engine.compact("s1", user_id=USER)
        text = prompt_text(asked[1])
        assert "S1" in text and "beta question" in text and "alpha question" not in text


async def test_the_files_of_the_conversation_are_read_by_the_summary_writer(db):
    model, asked = summarizing()
    async with Engine.open(db, model) as engine:
        await drain(engine.send("s1", "see the file", user_id=USER, attachments=[Attachment("notes.txt", b"the secret is 42")]))
        await engine.compact("s1", user_id=USER)
        assert "the secret is 42" in prompt_text(asked[0])


async def test_there_is_nothing_to_compress_in_a_new_session_or_right_after_a_compression(db):
    model, _ = summarizing()
    async with Engine.open(db, model) as engine:
        with pytest.raises(CannotCompact):
            await engine.compact("s1", user_id=USER)
        await drain(engine.send("s1", "hello", user_id=USER))
        await engine.compact("s1", user_id=USER)
        with pytest.raises(CannotCompact):
            await engine.compact("s1", user_id=USER)


async def test_a_session_with_a_run_in_flight_is_not_compressed(db):
    async with Engine.open(db, FakeModel(respond=lambda m: ai("x"), agent_delay=0.4)) as engine:
        sender = asyncio.create_task(drain(engine.send("s1", "go", user_id=USER)))
        await asyncio.sleep(0.15)
        with pytest.raises(SessionBusy):
            await engine.compact("s1", user_id=USER)
        await sender


async def test_a_session_with_a_pending_form_is_not_compressed(db):
    async with Engine.open(db, FakeModel(respond=lambda m: calls(("f1", "AskForm", FORM_ARGS)))) as engine:
        await drain(engine.send("s1", "go", user_id=USER))
        with pytest.raises(FormPending):
            await engine.compact("s1", user_id=USER)


async def test_a_session_whose_run_was_interrupted_is_not_compressed(db):
    async with Engine.open(db, three_subagents()) as engine:
        sender = asyncio.create_task(collect(engine.send("s1", "go", user_id=USER)))
        await asyncio.sleep(0.5)
        await engine.interrupt("s1", user_id=USER)
        await sender
        with pytest.raises(CannotCompact):
            await engine.compact("s1", user_id=USER)


async def test_a_message_sent_during_a_compression_is_refused(db):
    model, _ = summarizing()
    async with Engine.open(db, model) as engine:
        await drain(engine.send("s1", "hello", user_id=USER))
        model.agent_delay = 0.4  # the summary writer is slow too
        compacting = asyncio.create_task(engine.compact("s1", user_id=USER))
        await asyncio.sleep(0.15)
        with pytest.raises(SessionBusy):
            await drain(engine.send("s1", "again", user_id=USER))
        await compacting


async def test_a_summary_that_fails_leaves_the_session_as_it_was_and_free(db):
    def respond(messages):
        if messages[0].content == SUMMARY_PROMPT:
            raise RuntimeError("boom with a secret url")
        return ai("reply")

    async with Engine.open(db, FakeModel(respond=respond)) as engine:
        await drain(engine.send("s1", "hello", user_id=USER))
        before = await engine.messages("s1", user_id=USER)
        with pytest.raises(CompactionFailed) as failed:
            await engine.compact("s1", user_id=USER)
        assert "secret" not in str(failed.value)
        assert await engine.messages("s1", user_id=USER) == before
        await drain(engine.send("s1", "again", user_id=USER))


async def test_only_the_owner_compresses(db):
    model, _ = summarizing()
    async with Engine.open(db, model) as engine:
        await drain(engine.send("s1", "hello", user_id=USER))
        with pytest.raises(WrongUser):
            await engine.compact("s1", user_id="bob")
```

Expected: 本步骤只新建测试文件和改 `fakes.py`。

- [ ] **Step 3: 运行，确认是红的**

```powershell
uv run pytest tests/test_compact.py -q
```

Expected: 收集阶段失败，`ImportError: cannot import name 'CannotCompact' from 'lgagent.engine'`。

- [ ] **Step 4: 异常类和 `Engine` 的模型**

`src/lgagent/engine.py`：

1. 导入区加 `from .compaction import summarize, summary_message, window`（放在 `.catalog` 与 `.events` 之间，保持字母序）。
2. 在 `class NothingToResume` 之后加：

```python
class CannotCompact(Exception):
    """There is nothing to compress yet, or a Run was cut off and has to be resumed or given up first. The text is ours."""


class CompactionFailed(Exception):
    """The summary could not be written. Its text is only the type of what went wrong, because library errors can echo URLs and tokens."""
```

3. `Engine.__init__` 参数列表里，在 `max_attachment_bytes: int,` 之后、`guard_model: BaseChatModel,` 之前加 `model: BaseChatModel,`，并在 `self._guard_model = guard_model` 前加 `self._model = model`。
4. `Engine.open` 里 `cls(...)` 的调用，把 `max_attachment_bytes, guard_model or model, root_path` 改为 `max_attachment_bytes, model, guard_model or model, root_path`。

Expected: 其余不动；`rg "Engine\(" src tests` 没有别处直接构造 `Engine`。

- [ ] **Step 5: `Engine.compact`**

在 `delete_session` 之前加：

```python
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
```

Expected: 只加这一个方法。

- [ ] **Step 6: `agent` 节点读摘要**

`src/lgagent/graph.py`：导入区加 `from .compaction import window`（在 `.attachments` 之后）；`agent` 节点改为：

```python
    async def agent(state: MessagesState, config: RunnableConfig):
        bound = model.bind_tools([AskForm, Task, *config["configurable"]["toolset"].tools])
        summary, recent = window(state["messages"])
        history = await with_attachments(recent, config["configurable"]["attachments"])
        system = AGENT_PROMPT if summary is None else f"{AGENT_PROMPT}\n\nSummary of the conversation so far; the messages below continue from it:\n{summary.text}"
        reply = await bound.ainvoke([SystemMessage(system), *history])
        return {"messages": [with_kinds(reply, config["configurable"]["toolset"])]}
```

Expected: 没有摘要时，发给模型的内容与改前完全相同。

- [ ] **Step 7: 运行，确认变绿**

```powershell
uv run pytest tests/test_compact.py tests/test_compaction.py tests/test_topic_guard.py tests/test_interrupt.py tests/test_delete.py -q
```

Expected: 全部通过。若 `test_a_message_sent_during_a_compression_is_refused` 因摘要写得太快而不稳，把 `agent_delay` 同样作用于写摘要的调用（`FakeModel._agenerate` 对非 Subagent 的调用都用 `agent_delay`，所以应当有效）；仍不稳就把 `asyncio.sleep` 调大，不改断言。

## Task 3: HTTP 接口，历史里的摘要

**Files:**

- Modify: `src/lgagent/server.py`（导入、`_REFUSALS`、`compact` 处理函数、路由）
- Modify: `src/lgagent/ui_stream.py:190-216`（`history`）
- Test: `tests/test_ui_stream.py`
- Test: `tests/test_server_compact.py`

**Interfaces:**

- Consumes: Task 2 的 `Engine.compact`、`CannotCompact`、`CompactionFailed`；`is_summary`（Task 1）。
- Produces:
  - `POST /sessions/{id}/compact`：204；`SessionBusy`、`FormPending`、`CannotCompact` 为 409（前两个用已有的固定文字，`CannotCompact` 用它自己的文字）；`CompactionFailed` 为 502，文字固定为 `could not compress the conversation`；不是自己的 Session 为 404。
  - `history()`：摘要消息成为 `{"id": <摘要消息 id>, "role": "system", "parts": [{"type": "data-summary", "data": {"text": str}}]}`，在它所处的位置，且之后的 assistant 回复另起一条。

**Checks:**

- `uv run pytest tests/test_ui_stream.py tests/test_server_compact.py`

- [ ] **Step 1: 写失败的测试**

`tests/test_ui_stream.py`：导入区加 `from lgagent.compaction import summary_message`，文件末尾追加：

```python
def test_a_summary_is_a_system_message_of_its_own_where_the_conversation_was_compressed():
    summary = summary_message("S")
    stored = [HumanMessage("hi", id="u1"), AIMessage("yo", id="m2"), summary, HumanMessage("more", id="u3"), AIMessage("ok", id="m4")]
    ui = history(stored, session_id="s1")
    assert [m["role"] for m in ui] == ["user", "assistant", "system", "user", "assistant"]
    assert ui[2] == {"id": summary.id, "role": "system", "parts": [{"type": "data-summary", "data": {"text": "S"}}]}
    assert ui[4]["parts"] == [{"type": "step-start"}, {"type": "text", "text": "ok"}]
```

新建 `tests/test_server_compact.py`：

```python
import pytest

from fakes import FakeModel, ai, summarizing
from http_helpers import serving, user_message
from lgagent.compaction import SUMMARY_PROMPT


@pytest.fixture
def db(tmp_path):
    return str(tmp_path / "sessions.db")


async def test_compressing_adds_a_summary_to_the_conversation(db):
    model, _ = summarizing()
    async with serving(db, model) as (http, _):
        await http.post("/sessions/s1/chat", json=user_message("hi"))
        done = await http.post("/sessions/s1/compact")
        assert done.status_code == 204
        messages = (await http.get("/sessions/s1/messages")).json()["messages"]
        assert [m["role"] for m in messages] == ["user", "assistant", "system"]
        assert messages[-1]["parts"] == [{"type": "data-summary", "data": {"text": "S1"}}]


async def test_compressing_twice_in_a_row_is_refused_with_its_reason(db):
    model, _ = summarizing()
    async with serving(db, model) as (http, _):
        await http.post("/sessions/s1/chat", json=user_message("hi"))
        await http.post("/sessions/s1/compact")
        again = await http.post("/sessions/s1/compact")
        assert again.status_code == 409
        assert again.json() == {"error": "nothing to compress"}


async def test_a_summary_that_cannot_be_written_is_a_502_that_says_nothing_of_why(db):
    def respond(messages):
        if messages[0].content == SUMMARY_PROMPT:
            raise RuntimeError("secret url")
        return ai("reply")

    async with serving(db, FakeModel(respond=respond)) as (http, _):
        await http.post("/sessions/s1/chat", json=user_message("hi"))
        failed = await http.post("/sessions/s1/compact")
        assert failed.status_code == 502
        assert failed.json() == {"error": "could not compress the conversation"}


async def test_another_users_session_is_not_found(db):
    model, _ = summarizing()
    async with serving(db, model) as (http, _):
        await http.post("/sessions/s1/chat", json=user_message("hi"))
        stranger = await http.post("/sessions/s1/compact", headers={"X-User-Id": "bob"})
        assert stranger.status_code == 404
```

Expected: 本步骤只改测试文件。

- [ ] **Step 2: 运行，确认是红的**

```powershell
uv run pytest tests/test_ui_stream.py tests/test_server_compact.py -q
```

Expected: 新增 5 个用例失败：历史里没有 `system` 消息，`/compact` 返回 404 或 405。原有用例通过。

- [ ] **Step 3: `history()` 渲染摘要**

`src/lgagent/ui_stream.py`：导入区加 `from .compaction import is_summary`（在 `.attachments` 之后）；`history` 里 `elif isinstance(message, AIMessage):` 之前加一支：

```python
        elif is_summary(message):
            ui.append({"id": message.id, "role": "system", "parts": [{"type": "data-summary", "data": {"text": message.text}}]})
            reply = None
```

Expected: 其余分支不动；`carry()` 用 `history(...)[-1]` 并在不是 assistant 时返回，所以不受影响。

- [ ] **Step 4: 路由和错误**

`src/lgagent/server.py`：

1. 从 `.engine` 的导入里加 `CannotCompact` 和 `CompactionFailed`（和现有的 `FormPending` 等同一处）。
2. `_REFUSALS` 里 `NothingToResume` 之后加：

```python
    CannotCompact: (409, None),  # its text is ours
    CompactionFailed: (502, "could not compress the conversation"),
```

3. `interrupt` 处理函数之后加：

```python
    @own
    async def compact(request: Request, user_id: str) -> Response:
        await engine.compact(request.path_params["session_id"], user_id=user_id)
        return Response(status_code=204)
```

4. 路由表里 `/sessions/{session_id}/interrupt` 之后加：

```python
            Route("/sessions/{session_id}/compact", compact, methods=["POST"]),
```

Expected: 只改这四处。

- [ ] **Step 5: 运行，确认变绿**

```powershell
uv run pytest tests/test_ui_stream.py tests/test_server_compact.py -q
```

Expected: 全部通过。

## Task 4: 前端：压缩按钮和摘要的显示

**Files:**

- Modify: `playground/src/core/api.ts`（`compact`）
- Modify: `playground/src/core/transcript.ts`（`SummaryTurn`、`toTurns`、`canCompact`）
- Modify: `playground/src/components/Transcript.tsx`
- Modify: `playground/src/components/Composer.tsx`
- Modify: `playground/src/components/Conversation.tsx`
- Modify: `playground/src/App.tsx`
- Modify: `playground/src/styles.css`
- Test: `playground/src/core/api.test.ts`、`playground/src/core/transcript.test.ts`、`playground/src/components/Conversation.test.tsx`

**Interfaces:**

- Consumes: Task 3 的 `POST /sessions/{id}/compact` 和历史里的 `role: "system"` 消息（部件 `data-summary {text}`）。
- Produces:
  - `Api.compact(id: string): Promise<void>`
  - `type SummaryTurn = { type: "summary"; text: string }`；`Turn = UserTurn | AssistantTurn | SummaryTurn`
  - `canCompact(messages: UIMessage[]): boolean`
  - `Conversation` 新增必填属性 `onCompact: () => Promise<History>`
  - `Composer` 新增必填属性 `onCompact: () => void`、`canCompact: boolean`、`compacting: boolean`

**Checks:**

- `cd playground; pnpm typecheck`
- `cd playground; pnpm vitest run src/core/api.test.ts src/core/transcript.test.ts src/components/Conversation.test.tsx`

- [ ] **Step 1: 写失败的测试**

`playground/src/core/api.test.ts` 的 `describe("Api", ...)` 里加：

```ts
  it("asks the engine to compress a session", async () => {
    const { api, calls } = fakeFetch(() => new Response(null, { status: 204 }));
    await api.compact("s1");
    expect(calls[0]).toMatchObject({ url: "/sessions/s1/compact", method: "POST" });
  });
```

`playground/src/core/transcript.test.ts`：把导入行改为 `import { addWork, canCompact, errorText, toTurns, type AssistantTurn, type View, type Work } from "./transcript.ts";`，在 `const lastTurn` 之后加辅助，并在文件末尾追加：

```ts
const summary = (text: string): UIMessage => ({ id: "s1", role: "system", parts: [{ type: "data-summary", data: { text } }] }) as UIMessage;

describe("summaries", () => {
  it("shows a summary as a turn of its own, where the conversation was compressed", () => {
    expect(toTurns([user("hi"), reply({ type: "text", text: "yo" }), summary("the gist")], view).at(-1)).toEqual({ type: "summary", text: "the gist" });
  });

  it("can compress a conversation that has a message after its last summary and no question waiting", () => {
    expect(canCompact([user("hi"), reply({ type: "text", text: "yo" })])).toBe(true);
  });

  it("cannot compress an empty conversation, one that was just compressed, or one with a question waiting", () => {
    expect(canCompact([])).toBe(false);
    expect(canCompact([user("hi"), reply({ type: "text", text: "yo" }), summary("S")])).toBe(false);
    expect(canCompact([user("hi"), reply(tool("AskForm", "input-available"))])).toBe(false);
  });
});
```

`playground/src/components/Conversation.test.tsx`：

1. 导入区加 `import { HttpError } from "../core/api.ts";`。
2. `mount` 的 `over` 类型加 `onCompact?: () => Promise<Opened["history"]>`，`props` 里加：

```ts
    onCompact: vi.fn(over.onCompact ?? (async () => ({ messages: [], interrupted: false }))),
```

3. `describe("Conversation", ...)` 里加（`history` 用例的消息放在 `describe` 外的常量里）：

```tsx
  it("compresses on request and shows the summary where the conversation was cut", async () => {
    const before: UIMessage[] = [
      { id: "u1", role: "user", parts: [{ type: "text", text: "hi" }] },
      { id: "a-u1", role: "assistant", parts: [{ type: "text", text: "yo" }] },
    ];
    const summary = { id: "s1", role: "system", parts: [{ type: "data-summary", data: { text: "the gist" } }] } as UIMessage;
    const page = mount(() => sse(start, finish), { history: { messages: before, interrupted: false }, onCompact: async () => ({ messages: [...before, summary], interrupted: false }) });
    fireEvent.click(screen.getByRole("button", { name: "压缩" }));
    expect(await screen.findByText("早前的对话已压缩")).toBeTruthy();
    expect(screen.getByText("the gist")).toBeTruthy();
    expect(screen.getByText("hi")).toBeTruthy();
    expect(page.onCompact).toHaveBeenCalledOnce();
    await waitFor(() => expect((screen.getByRole("button", { name: "压缩" }) as HTMLButtonElement).disabled).toBe(true));
  });

  it("has nothing to compress in an empty conversation", () => {
    mount(() => sse(start, finish));
    expect((screen.getByRole("button", { name: "压缩" }) as HTMLButtonElement).disabled).toBe(true);
  });

  it("says why a compression was refused and leaves the conversation as it was", async () => {
    const before: UIMessage[] = [
      { id: "u1", role: "user", parts: [{ type: "text", text: "hi" }] },
      { id: "a-u1", role: "assistant", parts: [{ type: "text", text: "yo" }] },
    ];
    mount(() => sse(start, finish), { history: { messages: before, interrupted: false }, onCompact: async () => Promise.reject(new HttpError(502, "could not compress the conversation")) });
    fireEvent.click(screen.getByRole("button", { name: "压缩" }));
    expect((await screen.findByRole("alert")).textContent).toContain("could not compress the conversation");
    expect(screen.getByText("yo")).toBeTruthy();
    expect(screen.queryByText("早前的对话已压缩")).toBeNull();
  });
```

Expected: 本步骤只改测试文件。

- [ ] **Step 2: 运行，确认是红的**

```powershell
cd playground; pnpm vitest run src/core/api.test.ts src/core/transcript.test.ts src/components/Conversation.test.tsx
```

Expected: 新增 7 个用例失败（`api.compact is not a function`、`canCompact is not a function`、页面上没有"压缩"按钮）。

- [ ] **Step 3: `api.ts` 和 `transcript.ts`**

`playground/src/core/api.ts`，`interrupt` 之后加：

```ts
  async compact(id: string): Promise<void> {
    await this.request(`/sessions/${id}/compact`, { method: "POST" });
  }
```

`playground/src/core/transcript.ts`：

1. `export type Turn = UserTurn | AssistantTurn;` 之前加 `export type SummaryTurn = { type: "summary"; text: string };`，并改为 `export type Turn = UserTurn | AssistantTurn | SummaryTurn;`。
2. `toTurns` 里 `const turns = messages.map((message): Turn => {` 之后第一行加：

```ts
    if (message.role === "system") return { type: "summary", text: message.parts.flatMap((p) => (p.type === "data-summary" ? [(p as unknown as { data: { text: string } }).data.text] : [])).join("") };
```

3. 文件末尾（`errorText` 之前）加：

```ts
/** Whether there is something to compress: a message after the last summary, and no question waiting for its answer. */
export function canCompact(messages: UIMessage[]): boolean {
  const last = messages.at(-1);
  if (!last || last.role === "system") return false;
  return !last.parts.some((p) => p.type === "tool-AskForm" && (p as { state?: string }).state === "input-available");
}
```

Expected: `pnpm typecheck` 会因 `Transcript.tsx` 里 `Turn` 的使用而报错，下一步修。

- [ ] **Step 4: 显示、按钮、接线**

`playground/src/components/Transcript.tsx`，`Transcript` 里 `turns.map` 的回调改为：

```tsx
      {turns.map((turn, i) =>
        turn.type === "user" ? (
          <div key={i} className="turn user">
            {turn.text && <div className="text">{turn.text}</div>}
            {turn.attachments.length > 0 && <AttachmentChips sessionId={actions.sessionId} files={turn.attachments} />}
          </div>
        ) : turn.type === "summary" ? (
          <details key={i} className="compacted">
            <summary>早前的对话已压缩</summary>
            <div className="text muted">{turn.text}</div>
          </details>
        ) : (
          <AssistantView key={i} turn={turn} live={running && i === turns.length - 1} actions={actions} />
        ),
      )}
```

`playground/src/components/Composer.tsx`：`Composer` 的参数和类型加三个属性：

```tsx
export function Composer({
  running,
  onSend,
  onStop,
  onCompact,
  canCompact,
  compacting,
}: {
  running: boolean;
  /** Resolves to `false` when the engine would not take the message, so it is kept for another try. */
  onSend: (text: string, files: OutgoingAttachment[]) => Promise<boolean>;
  onStop: () => void;
  onCompact: () => void;
  canCompact: boolean;
  compacting: boolean;
}) {
```

并在 `📎` 按钮之后、`<textarea` 之前加：

```tsx
        <button type="button" onClick={onCompact} disabled={!canCompact || running || compacting} title="把此前的对话压成摘要，模型之后只读摘要和新消息">
          {compacting ? "压缩中…" : "压缩"}
        </button>
```

`playground/src/components/Conversation.tsx`：

1. 导入区：`import type { OutgoingAttachment } from "../core/types.ts";` 改为 `import type { History, OutgoingAttachment } from "../core/types.ts";`；`import { addWork, toTurns, ...}` 改为 `import { addWork, canCompact, toTurns, type View, type Work } from "../core/transcript.ts";`。
2. `Props` 里 `loadInterrupted` 之后加：

```ts
  /** Compresses the Session on the engine and gives back what it now stores. */
  onCompact: () => Promise<History>;
```

3. 函数参数里加 `onCompact`，`const [notice, ...]` 之后加 `const [compacting, setCompacting] = useState(false);`。
4. `resume` 之后加：

```ts
  const compact = async () => {
    setNotice(null);
    setCompacting(true);
    try {
      setMessages((await onCompact()).messages);
    } catch (err) {
      setNotice(err instanceof Error ? err.message : String(err));
    } finally {
      setCompacting(false);
    }
  };
```

5. `<Composer ... />` 改为：

```tsx
      <Composer running={running} onSend={send} onStop={() => void onStop()} onCompact={() => void compact()} canCompact={canCompact(messages) && !resumable} compacting={compacting} />
```

`playground/src/App.tsx`：`<Conversation>` 的 `loadInterrupted` 之后加：

```tsx
            onCompact={async () => {
              await api.compact(opened.id);
              return api.history(opened.id);
            }}
```

`playground/src/styles.css`：把 `.reasoning {` 规则和 `.reasoning summary {` 规则的选择器分别改为：

```css
.reasoning,
.compacted {
```

```css
.reasoning summary,
.compacted summary {
```

Expected: 其余样式不动。

- [ ] **Step 5: 运行聚焦测试和类型检查**

```powershell
cd playground; pnpm typecheck; pnpm vitest run src/core/api.test.ts src/core/transcript.test.ts src/components/Conversation.test.tsx
```

Expected: 类型检查干净，三个测试文件全部通过。

## Task 5: README 同步，全量检查

**Files:**

- Modify: `README.md`（接口表一行、历史接口一处、playground 说明一条）

**Interfaces:**

- Consumes: Task 1 到 4 的最终行为。
- Produces: README 与实现一致。

**Checks:**

- `uv run pytest -q`
- `cd playground; pnpm typecheck`
- `cd playground; pnpm test`

- [ ] **Step 1: 改 README**

README 是 UTF-8 中文，只用 edit 工具，不要用 `Set-Content` 重写。

接口表里，在 `POST /sessions/{id}/resume` 那一行之前加一行：

```
| `POST /sessions/{id}/compact` | 压缩：把此前的对话（含附件内容）写成一份摘要，作为一条消息追加在 Session 末尾，204。之后模型读到的是这份摘要和它之后的消息，更早的原文不再给模型；原消息一条不删。再次压缩时，上一份摘要连同其后的消息写成新摘要。有进行中的 Run（`the session is busy`）或待答 Form 时 409；被中断而没续跑的 Run、上次压缩之后没有新消息时也是 409（说明原因）；摘要写不出来时 502（`could not compress the conversation`），Session 保持原样 |
```

`GET /sessions/{id}/messages` 那一行里，把 `模型的推理是该步开头的 \`reasoning\` 部件` 换成 `模型的推理是该步开头的 \`reasoning\` 部件；压缩点是一条 \`role: "system"\` 的消息，部件是 \`data-summary {text}\``。

playground 说明里，在"推理"那条（以"Subagent 的推理不显示。"结尾）之后另起一条：

```
- **压缩**：输入框旁的"压缩"按钮，在 Session 空闲时可点（没有进行中的 Run、没有待答的 Form、没有被中断而未续跑的 Run，且上次压缩之后有新消息）。点了以后，此前的对话被写成一份摘要，压缩点显示"早前的对话已压缩"，点开可看摘要全文，刷新后仍在；对话本身一条不少，只是模型之后只读摘要和新消息。附件的内容也进了摘要，压缩后模型不再有它的原文。没有自动压缩，也不能撤销。
```

Expected: `rg -n "compact|压缩" README.md` 能看到上面三处。

- [ ] **Step 2: 全量检查**

```powershell
uv run pytest -q
cd playground; pnpm typecheck; pnpm test
```

Expected: 前端类型检查和测试通过；Python 只有"Global Constraints"里列出的 13 个遗留失败，没有新增。可用下面的命令按文件分组对照（全量约 2.5 分钟，后台运行）：

```powershell
uv run pytest -q 2>&1 | rg '^FAILED' | ForEach-Object { ($_ -split '::')[0] } | Sort-Object | Group-Object | ForEach-Object { "$($_.Count) $($_.Name)" }
```

- [ ] **真实模型验证（手动）：** 自动测试用的是人造模型。重启后端（Python 进程不会热更新），用默认模型聊几句，其中带一个文本附件，点"压缩"，看到分隔提示和摘要；再问"我们刚才聊了什么、附件里写了什么"，看回答是否基于摘要；刷新后分隔提示仍在。再点一次"压缩"应是禁用的。

- [ ] **浏览器验证：跳过。** 渲染、按钮禁用和消息替换由组件测试覆盖，没有布局或浏览器 API 方面的新行为；真实效果见上一条手动验证。
