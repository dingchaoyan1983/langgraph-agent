# 01: 显示模型的推理（reasoning）

**Goal:** 主 Agent 的推理在页面上显示成可折叠的"思考过程"块，流式输出时展开、结束后收起，刷新后仍在。

**Architecture:** 当前默认模型和接口（`deepseek-v4.1-flash-1017` @ dmxapi）会在 `delta.reasoning_content` 里流式返回推理，但 `ChatOpenAI` 不提取它。`models.py` 里加一个很小的 `ChatOpenAI` 子类，把它放进 chunk 的 `additional_kwargs["reasoning_content"]`；LangGraph 聚合后的消息进检查点时它也在里面。`ui_stream.py` 的 `RunStream.feed` 把它写成标准的 `reasoning-*` 帧，`history()` 从检查点重建成 `reasoning` 部件，`carry()` 重放时同样写出。前端 `toTurns` 把 `reasoning` 部件变成一种新的 `Block`，`BlockView` 用 `<details>` 渲染。

**Tech Stack:** Python（`langchain-openai` 1.8.6、`ai-sdk-stream-python` 0.4.1、pytest）、TypeScript/React（AI SDK `useChat`、vitest、Testing Library）。

**Spec:** 无独立 spec，需求与决定来自对话，已写入 `CONTEXT.md`（"推理"一条）和 `docs/adr/0002-ui-message-stream-wire-protocol.md`（Consequences 里推理一条）。

**Ticket:** 无。

**Global Constraints:**

- 只显示主 Agent 的推理，Subagent 的不显示（Subagent 的消息流在 `task` 节点内部消费，不会进主流，本计划不新增 Subagent 推理帧）。
- 推理不回传给模型：不改 `langchain-openai` 的请求序列化，`additional_kwargs["reasoning_content"]` 不会被它发出去。
- 没有推理字段的模型什么都不显示，不加开关、不加环境变量。
- 帧用 AI SDK 标准的 `reasoning-start` / `reasoning-delta` / `reasoning-end`，部件是标准的 `reasoning`（`{type, text, state}`）。
- 推理块展开状态由部件自带的 `state`（`"streaming"` / `"done"`）决定，不另加前端状态；Run 被中断而推理没有结束时，块按已结束处理，不卡在展开。
- 话题检查（guard）和 Subagent 的模型调用产生的推理不会进主流：`feed` 只处理 `langgraph_node == "agent"` 的 chunk。
- 不改历史计划文档、`docs/research/`、`docs/specs/`。
- 已知的遗留问题：`TOOLS = []`，测试里用的 `add` 工具不存在，全量 pytest 里有 13 个与本计划无关的失败（`Unknown tool: add`），分布是 `test_engine` 3、`test_playground_demo` 1、`test_server` 2、`test_tool_kinds` 5、`test_tools` 1、`test_users` 1。

**Checks:**

- `uv run pytest tests/test_models.py tests/test_ui_stream.py`
- `cd playground; pnpm typecheck`
- `cd playground; pnpm test`

## Task 1: 模型保留 `reasoning_content`

**Files:**

- Modify: `src/lgagent/models.py`
- Test: `tests/test_models.py`

**Interfaces:**

- Consumes: `ChatOpenAI._convert_chunk_to_generation_chunk(self, chunk: dict, default_chunk_class: type, base_generation_info: dict | None) -> ChatGenerationChunk | None`（`langchain_openai` 1.8.6）。
- Produces: `class ReasoningChatOpenAI(ChatOpenAI)`；`make_model(name=None) -> ReasoningChatOpenAI`；`make_guard_model() -> ReasoningChatOpenAI | None`。流式消息 chunk 的 `additional_kwargs["reasoning_content"]` 是该 chunk 的推理文字，多个 chunk 相加后是完整推理。

**Checks:**

- `uv run pytest tests/test_models.py`

- [ ] **Step 1: 写失败的测试**

在 `tests/test_models.py` 顶部导入后追加：

```python
from langchain_core.messages import AIMessageChunk


def streamed(delta):
    model = make_model()
    return model._convert_chunk_to_generation_chunk({"choices": [{"delta": delta}]}, AIMessageChunk, None)


def test_the_reasoning_a_service_streams_beside_the_answer_is_kept(monkeypatch):
    monkeypatch.setenv("DMXAPI_API_KEY", "k")
    chunk = streamed({"role": "assistant", "content": "", "reasoning_content": "We"})
    assert chunk.message.additional_kwargs["reasoning_content"] == "We"


def test_a_delta_without_reasoning_adds_none(monkeypatch):
    monkeypatch.setenv("DMXAPI_API_KEY", "k")
    assert "reasoning_content" not in streamed({"role": "assistant", "content": "hi"}).message.additional_kwargs


def test_the_reasoning_of_the_chunks_adds_up_to_the_whole_of_it(monkeypatch):
    monkeypatch.setenv("DMXAPI_API_KEY", "k")
    whole = streamed({"content": "", "reasoning_content": "We "}).message + streamed({"content": "", "reasoning_content": "need"}).message
    assert whole.additional_kwargs["reasoning_content"] == "We need"
```

Expected: 本步骤只改测试文件。

- [ ] **Step 2: 运行，确认是红的**

```powershell
uv run pytest tests/test_models.py -q
```

Expected: 第一个和第三个用例失败，`KeyError: 'reasoning_content'`；第二个通过。

- [ ] **Step 3: 加子类，让 `make_model` 返回它**

`src/lgagent/models.py` 整体改为：

```python
import os

from langchain_openai import ChatOpenAI


class ReasoningChatOpenAI(ChatOpenAI):
    """`ChatOpenAI` drops the `reasoning_content` that OpenAI-compatible services stream beside the answer; this keeps it in `additional_kwargs`."""

    def _convert_chunk_to_generation_chunk(self, chunk, default_chunk_class, base_generation_info):
        generation = super()._convert_chunk_to_generation_chunk(chunk, default_chunk_class, base_generation_info)
        choices = chunk.get("choices") or []
        reasoning = (choices[0].get("delta") or {}).get("reasoning_content") if choices else None
        if generation is not None and reasoning:
            generation.message.additional_kwargs["reasoning_content"] = reasoning
        return generation


def make_model(name: str | None = None) -> ReasoningChatOpenAI:
    api_key = os.environ.get("DMXAPI_API_KEY")
    if not api_key:
        raise SystemExit("DMXAPI_API_KEY is not set")
    return ReasoningChatOpenAI(
        model=name or os.environ.get("LG_MODEL", "deepseek-v4.1-flash-1017"),
        base_url=os.environ.get("LG_BASE_URL", "https://www.dmxapi.cn/v1"),
        api_key=api_key,
        streaming=True,
        timeout=float(os.environ.get("LG_MODEL_TIMEOUT", "60")),
        max_retries=2,
    )


def make_guard_model() -> ReasoningChatOpenAI | None:
    """The model for the topic check when `LG_GUARD_MODEL` names one; None leaves the check to the main model."""
    name = os.environ.get("LG_GUARD_MODEL")
    return make_model(name) if name else None
```

Expected: 只有 import 之后新增类、返回类型改名；`make_model` 的参数不变。

- [ ] **Step 4: 运行，确认变绿**

```powershell
uv run pytest tests/test_models.py -q
```

Expected: 5 个用例全部通过（含原有 2 个）。

## Task 2: 线上写出推理帧，历史和重放带上推理

**Files:**

- Modify: `src/lgagent/ui_stream.py`（`feed`、`carry`、`history`）
- Test: `tests/test_ui_stream.py`

**Interfaces:**

- Consumes: Task 1 的 `additional_kwargs["reasoning_content"]`；`StreamContext.write_reasoning(delta)`、`_ensure_reasoning_closed()`（库）。
- Produces:
  - 流：`reasoning-start`、`reasoning-delta`、`reasoning-end` 帧，在同一步的文字或工具调用之前。
  - 历史部件：`{"type": "reasoning", "text": str, "state": "done"}`，在该步的 `step-start` 之后、`text` 之前。
  - `carry()` 重放时把 `reasoning` 部件写成同样的帧。

**Checks:**

- `uv run pytest tests/test_ui_stream.py`

- [ ] **Step 1: 写失败的测试**

`tests/test_ui_stream.py` 里 `agent_chunk` 改为能带推理：

```python
def agent_chunk(text, reasoning=""):
    extra = {"reasoning_content": reasoning} if reasoning else {}
    return ("messages", (AIMessageChunk(content=text, additional_kwargs=extra), {"langgraph_node": "agent"}))
```

再追加（`kinds`、`run`、`update`、`calls`、`history`、`HumanMessage`、`AIMessage` 在该文件里已有）：

```python
async def test_the_reasoning_comes_before_the_answer_in_the_same_step():
    frames = await run(agent_chunk("", "We "), agent_chunk("", "need"), agent_chunk("ok"))
    assert kinds(frames) == ["start", "start-step", "reasoning-start", "reasoning-delta", "reasoning-delta", "reasoning-end", "text-start", "text-delta", "text-end", "finish-step", "finish"]
    assert "".join(f["delta"] for f in frames if f["type"] == "reasoning-delta") == "We need"


async def test_the_reasoning_of_a_step_that_calls_a_tool_is_closed_before_the_call():
    frames = await run(agent_chunk("", "hm"), update("agent", calls(("c1", "add", {}))))
    assert kinds(frames)[:6] == ["start", "start-step", "reasoning-start", "reasoning-delta", "reasoning-end", "tool-input-start"]


def test_the_stored_reasoning_is_a_part_before_the_text_of_its_step():
    stored = [HumanMessage("hi", id="u1"), AIMessage("answer", id="m2", additional_kwargs={"reasoning_content": "because"})]
    [_, reply] = history(stored, session_id="s1")
    assert reply["parts"] == [{"type": "step-start"}, {"type": "reasoning", "text": "because", "state": "done"}, {"type": "text", "text": "answer"}]


async def test_a_replay_that_starts_in_a_reply_gives_its_reasoning_again():
    asking = AIMessage("", id="m2", additional_kwargs={"reasoning_content": "hm"}, tool_calls=[{"id": "f1", "name": "AskForm", "args": {"fields": []}, "type": "tool_call"}])
    frames = await run(("history", [HumanMessage("hi", id="u1"), asking]), update("ask_form", ToolMessage("{}", tool_call_id="f1", name="AskForm")), agent_chunk("thanks"))
    assert kinds(frames)[:7] == ["start", "start-step", "reasoning-start", "reasoning-delta", "reasoning-end", "tool-input-start", "tool-input-available"]
```

注意：`kinds(frames)` 返回帧的 `type` 列表（该文件已有的辅助函数）；若上面的期望序列和库实际写出的有出入（例如 `start-step` 的位置），以库的实际顺序为准，只调整序列，不改断言的意图。

Expected: 本步骤只改测试文件。

- [ ] **Step 2: 运行，确认是红的**

```powershell
uv run pytest tests/test_ui_stream.py -q
```

Expected: 四个新用例失败（没有 `reasoning-*` 帧、没有 `reasoning` 部件），原有用例通过。

- [ ] **Step 3: `feed` 写推理帧**

`src/lgagent/ui_stream.py` 的 `feed` 里把 messages 分支改为：

```python
        if mode == "messages":
            message, meta = chunk
            if meta.get("langgraph_node") == "agent":
                if reasoning := message.additional_kwargs.get("reasoning_content"):
                    await self.agent_step()
                    await self.write_reasoning(reasoning)
                if message.text:
                    await self.agent_step()
                    await self.write_text(message.text)
```

`write_text` 会先关掉打开的推理部件，工具调用前的关闭已由 `update` 里的 `_ensure_reasoning_closed()` 处理。

Expected: 只改这个分支。

- [ ] **Step 4: `carry` 重放推理，工具部件前关掉推理**

`carry` 里 `text` 分支后加一支，并让工具分支也关推理：

```python
            elif kind == "text":
                await self.write_text(part["text"])
            elif kind == "reasoning":
                await self.write_reasoning(part["text"])
```

```python
            elif kind.startswith("tool-"):
                await self._ensure_text_closed()
                await self._ensure_reasoning_closed()
```

Expected: 其余分支不动。

- [ ] **Step 5: `history` 重建推理部件**

`history` 里 AI 消息分支，在 `blocked` 判断之后、`if message.text:` 之前加：

```python
            if reasoning := message.additional_kwargs.get("reasoning_content"):
                reply["parts"].append({"type": "reasoning", "text": reasoning, "state": "done"})
```

Expected: 只加这三行。

- [ ] **Step 6: 运行，确认变绿**

```powershell
uv run pytest tests/test_ui_stream.py tests/test_models.py -q
```

Expected: 全部通过。

## Task 3: 前端把推理显示成可折叠的"思考过程"

**Files:**

- Modify: `playground/src/core/transcript.ts`（`Block`、`assistantTurn`、`toTurns`）
- Modify: `playground/src/components/Transcript.tsx`（`BlockView`）
- Modify: `playground/src/styles.css`
- Test: `playground/src/core/transcript.test.ts`
- Test: `playground/src/components/Conversation.test.tsx`

**Interfaces:**

- Consumes: Task 2 的 `reasoning` 部件 `{type: "reasoning", text, state?: "streaming" | "done"}`。
- Produces: `Block` 新增 `{ type: "reasoning"; text: string; streaming: boolean }`；`BlockView` 对它渲染 `<details className="reasoning" open={streaming}>`。

**Checks:**

- `cd playground; pnpm typecheck`
- `cd playground; pnpm vitest run src/core/transcript.test.ts src/components/Conversation.test.tsx`

- [ ] **Step 1: 写失败的测试**

`playground/src/core/transcript.test.ts` 的 `describe("toTurns", ...)` 里（`says how a Run that was cut short ended` 之前）加：

```ts
  it("shows a reasoning part as a block of its own, open while it streams", () => {
    const turn = lastTurn([user("go"), reply({ type: "reasoning", text: "hm", state: "streaming" }, { type: "reasoning", text: "so", state: "done" }, { type: "reasoning", text: "", state: "done" }, { type: "text", text: "ok" })]);
    expect(turn.blocks).toEqual([
      { type: "reasoning", text: "hm", streaming: true },
      { type: "reasoning", text: "so", streaming: false },
      { type: "text", text: "ok" },
    ]);
  });

  it("does not leave the reasoning of a Run that was cut short open", () => {
    const turn = lastTurn([user("go"), reply({ type: "reasoning", text: "hm", state: "streaming" })], { ...view, end: "interrupted" });
    expect(turn.blocks).toEqual([{ type: "reasoning", text: "hm", streaming: false }]);
  });
```

`playground/src/components/Conversation.test.tsx` 里加（`text`、`sse`、`start`、`finish`、`mount`、`say` 是该文件已有的）：

```tsx
  it("shows the reasoning of a reply, collapsed once it is over", async () => {
    mount(() =>
      sse(
        start,
        { type: "reasoning-start", id: "r" },
        { type: "reasoning-delta", id: "r", delta: "let me think" },
        { type: "reasoning-end", id: "r" },
        ...text("the answer"),
        finish,
      ),
    );
    say("hi");
    const summary = await screen.findByText("思考过程");
    expect(screen.getByText("let me think")).toBeTruthy();
    expect(screen.getByText("the answer")).toBeTruthy();
    expect(summary.closest("details")!.hasAttribute("open")).toBe(false);
  });
```

Expected: 本步骤只改测试文件。

- [ ] **Step 2: 运行，确认是红的**

```powershell
cd playground; pnpm vitest run src/core/transcript.test.ts src/components/Conversation.test.tsx
```

Expected: 三个新用例失败：`toTurns` 目前忽略 `reasoning` 部件，页面上没有"思考过程"。

- [ ] **Step 3: `transcript.ts`：新的 `Block` 种类**

`Block` 类型改为：

```ts
export type Block = { type: "text"; text: string; blocked?: true } | { type: "tool"; call: ToolCall } | { type: "reasoning"; text: string; streaming: boolean };
```

`assistantTurn` 里循环加一支（放在 `part.type === "text"` 分支之前的 `data-topic-blocked` 分支之后）：

```ts
    else if (part.type === "reasoning") {
      if (part.text) blocks.push({ type: "reasoning", text: part.text, streaming: part.state === "streaming" });
    } else if (part.type === "text") {
```

（即把原来的 `else if (part.type === "text") {` 前面插入这一支，保持其余分支不变。）

`toTurns` 里中断后的收尾循环改为：

```ts
      for (const block of last.blocks) {
        if (block.type === "tool" && block.call.status === "running") block.call.status = "stopped";
        else if (block.type === "reasoning") block.streaming = false;
      }
```

Expected: `pnpm typecheck` 里 `BlockView`、`SubagentView` 对 `Block` 的使用会因新种类而报错，下一步修。

- [ ] **Step 4: `Transcript.tsx`：渲染推理块**

`BlockView` 里 `tool` 分支之后、返回文字块之前加：

```tsx
  if (block.type === "reasoning") {
    return (
      <details className="reasoning" open={block.streaming}>
        <summary>{block.streaming ? "思考中…" : "思考过程"}</summary>
        <div className="text muted">{block.text}</div>
      </details>
    );
  }
```

`open` 只在 `streaming` 变化时才会被 React 改写，所以用户手动展开或收起之后，后续流式更新不会把它改回去。

Expected: 文字块分支处 `block.blocked` 的类型收窄到 `text` 种类，`pnpm typecheck` 干净。

- [ ] **Step 5: 样式**

在 `playground/src/styles.css` 里 `.subagent` 规则之后加：

```css
.reasoning {
  margin: 6px 0;
  padding-left: 8px;
  border-left: 2px solid var(--line);
}

.reasoning summary {
  cursor: pointer;
}
```

Expected: 用到的 `--line` 变量在该文件里已有（`.call` 规则在用）。

- [ ] **Step 6: 运行聚焦测试和类型检查**

```powershell
cd playground; pnpm typecheck; pnpm vitest run src/core/transcript.test.ts src/components/Conversation.test.tsx
```

Expected: 类型检查干净，两个测试文件全部通过。

## Task 4: README 同步，全量检查

**Files:**

- Modify: `README.md`（帧说明一处、`GET /sessions/{id}/messages` 一处、playground 说明一处）

**Interfaces:**

- Consumes: Task 1 到 3 的最终行为。
- Produces: README 与实现一致。

**Checks:**

- `uv run pytest -q`
- `cd playground; pnpm typecheck`
- `cd playground; pnpm test`

- [ ] **Step 1: 改 README**

README 是 UTF-8 中文，只用 edit 工具，不要用 `Set-Content` 重写。

帧说明里，把

```
里面是文字（`text-start` / `text-delta {delta}` / `text-end`）和工具调用
```

换成

```
里面依次是推理（`reasoning-start` / `reasoning-delta {delta}` / `reasoning-end`，模型返回了才有）、文字（`text-start` / `text-delta {delta}` / `text-end`）和工具调用
```

`GET /sessions/{id}/messages` 一行里，把

```
没有结果的调用是 `input-available`（待答的 Form 也是）
```

换成

```
没有结果的调用是 `input-available`（待答的 Form 也是）；模型的推理是该步开头的 `reasoning` 部件
```

playground 说明里，在"工具种类"那条（以"按发生的顺序排列。"结尾）之后另起一条：

```
- **推理**：模型返回了推理（`delta.reasoning_content`，如 DeepSeek 一类的 OpenAI 兼容服务）时，每一步前面有一个"思考过程"块：流式输出时展开，结束后收起，点开可以再看，刷新后仍在。不回传给模型；Subagent 的推理不显示。
```

Expected: `rg -n "reasoning" README.md` 能看到三处。

- [ ] **Step 2: 全量检查**

```powershell
uv run pytest -q
cd playground; pnpm typecheck; pnpm test
```

Expected: 前端类型检查和测试通过；Python 只有"Global Constraints"里列出的 13 个遗留失败，没有新增。可用下面的命令按文件分组对照：

```powershell
uv run pytest -q 2>&1 | rg '^FAILED' | ForEach-Object { ($_ -split '::')[0] } | Sort-Object | Group-Object | ForEach-Object { "$($_.Count) $($_.Name)" }
```

- [ ] **真实模型验证（手动）：** 自动测试用的是人造 chunk，没有覆盖真实服务。重启后端（Python 进程不会热更新），用默认模型发一条需要思考的消息，例如"17*23 等于多少？先想一下"，看到"思考中…"展开、结束后收起为"思考过程"，刷新后仍在。

- [ ] **浏览器验证：跳过。** 渲染和展开状态由组件测试覆盖，没有布局或浏览器 API 方面的新行为；真实流式效果见上一条手动验证。
