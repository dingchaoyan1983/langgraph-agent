# 01: 宿主页面桥与映射提案（聊天 ↔ 映射详情页）

**Goal:** 用户在映射详情页选中一个快捷方式、写几句要求后发送，Agent 生成或修改 Python 或 Jinja 映射，并以提案形式出现在聊天里；用户点“应用”，宿主页面弹出差异对比，确认后写入页面的 Mapping 编辑器。

**Architecture:**

```
宿主页面 (standard-api-frontend, Detail.tsx)         聊天 (本仓库 playground)                 Agent (本仓库 src/lgagent)
  AgentBridgeButton ──window.open──────────────▶  新标签页，window.opener = 宿主
  登记 manifest / 快捷方式 / 动作  ◀──manifest.get / 聚焦时重取── useHost
  选中快捷方式 + 输入 prompt + 发送 ──shortcut.resolve({id, prompt})──▶ 页面
  页面返回 {text}（快捷方式的指令 + 用户的要求 + 页面数据）──▶ sendMessage(text) ───────────▶ 模型读 Skill，调用 ProposeMapping
                                                  卡片 ◀── tool-ProposeMapping(input, output-available)
  mapping.apply({ruleType, content}) ◀── 点“应用到映射”
  弹 DiffEditor，用户确认 → form.setFieldsValue
  返回 {applied} ──▶ 卡片显示“已应用 / 未应用”
```

- 通道是通用的请求/响应：`createBridge(send, handlers)`，信封 `{channel:"lgagent-bridge", v:1, kind, …}`，传输层（`window.postMessage`）在外面，POC 不校验 origin 和 source。
- 数据形状全由宿主页面的方法定义；聊天只认识 `manifest`、`shortcut.resolve`、一个由 manifest 声明的“应用”方法。
- Agent 一侧只加一个普通工具 `ProposeMapping`（只做语法校验）和一份 Skill，不知道通道存在；`graph.py`、`ui_stream.py`、会话历史都不改。

**Tech Stack:** Python（LangChain 工具、Pydantic、`ast`、`jinja2`、pytest）；TypeScript + React 19（playground，vitest + jsdom + Testing Library）；React 18 + antd 4 + Monaco（`standard-api-frontend`，vitest）。

**Spec:** 无单独文档；设计在对话中经 grill 确认，决定记录在 `docs/adr/0004-host-page-registers-its-own-shortcuts-and-actions.md`，术语（宿主页面、快捷方式、提案）在 `CONTEXT.md`。

**Ticket:** 无（本地 Markdown 追踪，没有工单文件）。

**Global Constraints:**

1. 并存：不改页面现有的 `AiMappingButton`、`postAiMapping`、`extractFirstCodeBlockWithLang`。
2. 只做测试阶段：用 `window.open` + `postMessage`，POC 不校验 origin 和 source，但**必须**校验信封的 `channel` 和 `v`（开发服务器的热更新也在用 `postMessage`）。
3. 只做 Python 和 Jinja；Declarative 不做。输入是 mock 数据，不脱敏、不截断。
4. 聊天里**没有任何隐式附带页面数据**的行为：带数据的消息只来自用户**主动选中**的页面快捷方式。交互是：选中快捷方式（单选开关）→ 在输入框写补充要求（可留空）→ 发送；聊天把 `{id, prompt}` 交给页面的 `shortcut.resolve`，页面拼出完整消息再发给 Agent。选中只对这一次发送有效，发送成功后取消，失败时保持。没选快捷方式时，发送的就是用户输入的原文。
5. 应用前必须由宿主页面弹出差异对比并确认；确认后写入 `ruleType` 与 `mappingTemplate`，`isRun` 由页面现有逻辑自动复位，用户仍要重新点 Run。
6. 模型不自己运行映射；`ProposeMapping` 只校验语法，不执行任何内容。
7. 信封带 `v: 1`；收到未知方法返回 `unknown method` 错误；`createBridge` 的发送方式由参数传入，方便以后换传输层。
8. 通道文件 `agentBridge.ts` 在两个仓库里**逐字节相同**（只允许测试文件的 import 路径不同）。
9. 宿主应用的改动在它自己的仓库和分支（`standard-api-frontend`，当前分支 `feature/OSC-7951`）里提交，提交前先问用户。本仓库不推送。
10. 代码注释用英文；面向用户的说明用中文；字符串暂不进宿主应用的 i18n（测试用界面，带 `shortcut:` 注释）。

**Checks:**

- 后端：`uv run --no-sync pytest tests/test_mapping.py tests/test_example_skills.py -q`；全量 `uv run --no-sync pytest -q`（约 2.5 分钟，后台运行，基线是 13 个已知失败，均为 `Unknown tool: add`，不能多）。
- playground：`cd playground; pnpm typecheck`；`pnpm vitest run <文件>`；全量 `pnpm test`（基线 103 个通过）。
- 宿主应用：`cd C:\Users\daneding\projects\standard-api-frontend; pnpm vitest run <文件>`；类型检查 `pnpm exec tsc --noEmit`（只要求触及的文件没有新增错误，先记录基线）。

---

## Task 1: `ProposeMapping` 工具

**Files:**

- Create: `src/lgagent/mapping.py`
- Modify: `src/lgagent/tools.py:4-11`（导入并加入 `TOOLS`）
- Modify: `pyproject.toml`（`uv add jinja2`）
- Test: `tests/test_mapping.py`

**Interfaces:**

- Produces: `propose_mapping: StructuredTool`（名字 `ProposeMapping`），入参 `rule_type: "python" | "jinja"`、`content: str`（≤ 200000 字符）、`summary: str`；成功返回固定文字 `SHOWN`，语法错误抛 `ValueError`（`call_tool` 把它变成给模型的错误结果）。
- Produces: `tools.TOOLS == [propose_mapping]`。

**Checks:**

- `uv run --no-sync pytest tests/test_mapping.py tests/test_tools.py tests/test_tool_kinds.py -q`

- [ ] **Step 1: 加依赖**（后端要先停，否则 `lgagent.exe` 被占用会失败）

```bash
uv add jinja2
```

Expected: `pyproject.toml` 出现 `jinja2`，`uv run --no-sync python -c "import jinja2"` 不报错。

- [ ] **Step 2: 写失败的测试**

```python
# tests/test_mapping.py
from lgagent.mapping import MAX_MAPPING_CHARS, SHOWN
from lgagent.tools import TOOLS, Toolset, call_tool


async def propose(**args):
    return await call_tool(Toolset(TOOLS), {"id": "c1", "name": "ProposeMapping", "args": args})


async def test_a_valid_python_mapping_is_shown_not_applied():
    message = await propose(rule_type="python", content="result = input", summary="copies the input")
    assert (message.status, message.content) == ("success", SHOWN)


async def test_a_valid_jinja_mapping_is_accepted():
    message = await propose(rule_type="jinja", content='{{ input.get("a") }}', summary="reads a")
    assert message.status == "success"


async def test_a_python_syntax_error_is_told_to_the_model_with_its_line():
    message = await propose(rule_type="python", content="x = 1\ndef (:", summary="broken")
    assert message.status == "error"
    assert "Python syntax error at line 2" in message.content


async def test_a_jinja_syntax_error_is_told_to_the_model_with_its_line():
    message = await propose(rule_type="jinja", content="{{ input.get('a' }}", summary="broken")
    assert message.status == "error"
    assert "Jinja syntax error at line 1" in message.content


async def test_declarative_is_not_a_rule_type_the_tool_takes():
    message = await propose(rule_type="declarative", content="{}", summary="x")
    assert message.status == "error"
    assert "rule_type" in message.content


async def test_an_oversized_mapping_is_refused():
    message = await propose(rule_type="python", content="x" * (MAX_MAPPING_CHARS + 1), summary="big")
    assert message.status == "error"
```

Expected: `ModuleNotFoundError: lgagent.mapping`。

- [ ] **Step 3: 跑红**

```bash
uv run --no-sync pytest tests/test_mapping.py -q
```

Expected: 收集阶段失败，原因是 `lgagent.mapping` 不存在。

- [ ] **Step 4: 实现**

```python
# src/lgagent/mapping.py
import ast
from typing import Literal

from jinja2 import Environment, TemplateSyntaxError
from langchain_core.tools import StructuredTool
from pydantic import BaseModel, Field

MAX_MAPPING_CHARS = 200_000
SHOWN = "Shown to the user as a proposal. It is not applied to the page until they accept it."


class ProposeMapping(BaseModel):
    """Submit a mapping for the user to review. It does not change the page: the user decides whether to apply it.
    Always send the complete mapping, never a fragment. Submit one proposal per reply."""

    rule_type: Literal["python", "jinja"]
    content: str = Field(max_length=MAX_MAPPING_CHARS, description="The complete mapping text for the rule type")
    summary: str = Field(description="One or two sentences: what the mapping does and what it assumes")


def check_syntax(rule_type: str, content: str) -> None:
    """Raise a ValueError the model can read when the mapping does not even parse. Nothing is run."""
    if rule_type == "python":
        try:
            ast.parse(content)
        except SyntaxError as err:
            raise ValueError(f"Python syntax error at line {err.lineno}: {err.msg}") from None
    else:
        try:
            Environment().parse(content)
        except TemplateSyntaxError as err:
            raise ValueError(f"Jinja syntax error at line {err.lineno}: {err.message}") from None


def _propose(rule_type: str, content: str, summary: str) -> str:
    check_syntax(rule_type, content)
    return SHOWN


propose_mapping = StructuredTool.from_function(func=_propose, name="ProposeMapping", description=ProposeMapping.__doc__, args_schema=ProposeMapping)
```

```python
# src/lgagent/tools.py  (imports, then the list)
from .forms import FormField
from .mapping import propose_mapping


TOOLS = [propose_mapping]
```

Expected: 实现只做语法检查，不执行内容。

- [ ] **Step 5: 跑绿并看有没有牵连**

```bash
uv run --no-sync pytest tests/test_mapping.py tests/test_tools.py tests/test_tool_kinds.py -q
```

Expected: `test_mapping.py` 全绿；`test_tools.py` / `test_tool_kinds.py` 的结果与加工具之前相同（`Unknown tool: add` 的已知失败不变，不新增）。如果有测试假定 `TOOLS` 为空而失败，改那个测试使它不依赖 `TOOLS` 的内容，并在提交说明里写出。

---

## Task 2: `standardization-mapping` Skill（示例，部署时复制到 `agent-data/global/skills/`）

**Files:**

- Create: `examples/skills/standardization-mapping/SKILL.md`
- Test: `tests/test_example_skills.py`

**Interfaces:**

- Consumes: `load_skills(*roots: Path) -> dict[str, Skill]`（`src/lgagent/skills.py:114`）；frontmatter 的 `name` 必须等于目录名。
- Produces: 一份能被 `load_skills` 读出的 Skill，名字 `standardization-mapping`。

**Checks:**

- `uv run --no-sync pytest tests/test_example_skills.py -q`

- [ ] **Step 1: 写失败的测试**

```python
# tests/test_example_skills.py
from pathlib import Path

from lgagent.skills import load_skills


def test_the_standardization_mapping_skill_loads_and_mentions_its_tool():
    skills = load_skills(Path(__file__).parent.parent / "examples" / "skills")
    skill = skills["standardization-mapping"]
    assert "ProposeMapping" in skill.read()
```

Expected: `KeyError: 'standardization-mapping'`。

- [ ] **Step 2: 写 Skill（目前已知的内容；业务规则在聊天中逐步补）**

```markdown
---
name: standardization-mapping
description: 为映射详情页生成或改进 Python / Jinja 映射。用户给出页面数据（输入数据、目标结构、当前映射）并要求生成、检查或修改映射时使用。
---

# 标准化映射

## 怎么交付

- 映射只通过 `ProposeMapping` 提交，每次回复最多提交一份，内容必须是**完整**的映射，不要只给片段。
- `ProposeMapping` 只是把方案展示给用户，不会改动页面。不要说“已经应用”；告诉用户在聊天卡片上点“应用到映射”。
- 工具返回语法错误时，改正后重新提交；不要把代码贴在回复里代替提交。
- 回复正文里用两三句话说明映射做了什么、做了哪些假设。

## 页面数据

用户通过快捷方式发来的消息里，`<page_context>` 包含：规则类型、输入数据、输入数据结构、目标输出结构、当前映射。目标输出结构是映射的结果必须满足的格式。没有出现的部分说明页面上是空的。消息里如果有“我的要求：…”，那是用户在输入框里补充的要求，优先满足。

## 规则类型

- **Jinja**：
  1. 所有输出字段都用 `{{input.get("xxx")}}` 取值，保证取值方式一致。
  2. `xxx` 必须是输入数据里真实存在的键，逐个核对，避免 KeyError 或取到未定义的值。
  3. 输入数据里没有 client id 时，不要生成 `client_id` 字段。
- **Python**：脚本读取名为 `input` 的输入对象；输入不是对象或必要字段缺失时抛出带清楚说明的 `ValueError`。**运行约定（返回值写在哪里、可用的库、预置常量）还没有确认，不要臆测**：不确定时用 `AskForm` 问用户，并沿用用户的答复。

## 不确定时

先问，不要猜：用 `AskForm` 一次问清楚几个问题，再提交。
```

Expected: 文件保存为 UTF-8，frontmatter 的 `name` 与目录名一致。

- [ ] **Step 3: 跑绿**

```bash
uv run --no-sync pytest tests/test_example_skills.py -q
```

Expected: 通过。

---

## Task 3: 通道核心（playground 侧）和契约文档

**Files:**

- Create: `playground/src/core/agentBridge.ts`
- Create: `docs/host-bridge.md`
- Test: `playground/src/core/agentBridge.test.ts`

**Interfaces:**

- Produces（宿主应用在 Task 7 里原样复制这个文件）：
  - `const CHANNEL = "lgagent-bridge"`、`const VERSION = 1`
  - `type Envelope`、`type Handler = (payload: any) => unknown | Promise<unknown>`
  - `createBridge(send: (m: Envelope) => void, handlers?: Record<string, Handler>)` 返回 `{ call(method, payload?, timeoutMs?): Promise<unknown>; notify(method, payload?): void; receive(data: unknown): Promise<void>; setHandlers(h): void }`
  - `connectWindow(peer: Window | null, handlers?)` 返回 `{ bridge; setPeer(w: Window | null): void; dispose(): void }`；收到信封消息时把 `event.source` 记成对端。
  - `type Bridge = ReturnType<typeof createBridge>`

**Checks:**

- `cd playground; pnpm typecheck`
- `cd playground; pnpm vitest run src/core/agentBridge.test.ts`

- [ ] **Step 1: 写失败的测试**

```ts
// playground/src/core/agentBridge.test.ts
// @vitest-environment jsdom
import { afterEach, expect, it, vi } from "vitest";
import { CHANNEL, VERSION, connectWindow, createBridge, type Envelope, type Handler } from "./agentBridge.ts";

afterEach(() => vi.useRealTimers());

function pair(a: Record<string, Handler> = {}, b: Record<string, Handler> = {}) {
  const left = createBridge((m) => queueMicrotask(() => void right.receive(m)), a);
  const right = createBridge((m) => queueMicrotask(() => void left.receive(m)), b);
  return { left, right };
}

it("returns what the other side's method returned", async () => {
  const { left } = pair({}, { echo: (p) => ({ got: p }) });
  await expect(left.call("echo", 1)).resolves.toEqual({ got: 1 });
});

it("waits for a slow method when no timeout is asked for", async () => {
  const { left } = pair({}, { slow: () => new Promise((resolve) => setTimeout(() => resolve("done"), 30)) });
  await expect(left.call("slow")).resolves.toBe("done");
});

it("rejects with the message of an error the method threw", async () => {
  const { left } = pair({}, { boom: () => { throw new Error("nope"); } });
  await expect(left.call("boom")).rejects.toThrow("nope");
});

it("rejects a method the other side does not have", async () => {
  const { left } = pair();
  await expect(left.call("missing")).rejects.toThrow("unknown method: missing");
});

it("rejects when the timeout passes first", async () => {
  vi.useFakeTimers();
  const bridge = createBridge(() => {});
  const result = expect(bridge.call("x", undefined, 100)).rejects.toThrow("x timed out");
  await vi.advanceTimersByTimeAsync(100);
  await result;
});

it("runs a notify handler and sends nothing back", async () => {
  const sent: Envelope[] = [];
  const seen: unknown[] = [];
  const bridge = createBridge((m) => void sent.push(m), { ping: (p) => void seen.push(p) });
  await bridge.receive({ channel: CHANNEL, v: VERSION, kind: "notify", method: "ping", payload: 7 });
  expect(seen).toEqual([7]);
  expect(sent).toEqual([]);
});

it("ignores what is not its own: other messages, another version, non-objects", async () => {
  const sent: Envelope[] = [];
  const bridge = createBridge((m) => void sent.push(m), { x: () => 1 });
  await bridge.receive({ type: "webpackOk" });
  await bridge.receive({ channel: CHANNEL, v: 2, kind: "request", id: "1", method: "x" });
  await bridge.receive("text");
  await bridge.receive(null);
  expect(sent).toEqual([]);
});

it("posts to the peer, and takes whoever last wrote as the peer", () => {
  const first = { postMessage: vi.fn() } as unknown as Window;
  const link = connectWindow(first);
  const here = vi.spyOn(window, "postMessage").mockImplementation(() => {});
  link.bridge.notify("a", 1);
  expect(first.postMessage).toHaveBeenCalledWith({ channel: CHANNEL, v: VERSION, kind: "notify", method: "a", payload: 1 }, "*");
  window.dispatchEvent(new MessageEvent("message", { data: { channel: CHANNEL, v: VERSION, kind: "notify", method: "b" }, source: window }));
  link.bridge.notify("a", 2);
  expect(here).toHaveBeenCalledTimes(1);
  link.dispose();
});
```

Expected: 收集阶段失败，`./agentBridge.ts` 不存在。

- [ ] **Step 2: 跑红**

```bash
cd playground; pnpm vitest run src/core/agentBridge.test.ts
```

Expected: 红，原因是模块不存在。

- [ ] **Step 3: 实现通道**

```ts
// playground/src/core/agentBridge.ts
// Shared with the host application: this file is copied there unchanged. See docs/host-bridge.md.
export const CHANNEL = "lgagent-bridge";
export const VERSION = 1;

type Base = { channel: typeof CHANNEL; v: typeof VERSION };
export type Envelope =
  | (Base & { kind: "request"; id: string; method: string; payload?: unknown })
  | (Base & { kind: "response"; id: string; ok: true; result?: unknown })
  | (Base & { kind: "response"; id: string; ok: false; error: string })
  | (Base & { kind: "notify"; method: string; payload?: unknown });

export type Handler = (payload: any) => unknown | Promise<unknown>;

export const isEnvelope = (data: unknown): data is Envelope =>
  typeof data === "object" && data !== null && (data as Base).channel === CHANNEL && (data as Base).v === VERSION;

type Waiting = { resolve: (value: unknown) => void; reject: (error: Error) => void; timer?: ReturnType<typeof setTimeout> };

/** One end of the bridge. `send` is how a message leaves; whatever arrives is handed to `receive`. */
export function createBridge(send: (message: Envelope) => void, handlers: Record<string, Handler> = {}) {
  const waiting = new Map<string, Waiting>();
  let count = 0;
  const base = { channel: CHANNEL, v: VERSION } as const;

  return {
    /** Calls a method on the other side. There is no timeout unless one is asked for: a method that waits for the user may take long. */
    call(method: string, payload?: unknown, timeoutMs?: number): Promise<unknown> {
      const id = String(++count);
      return new Promise((resolve, reject) => {
        const timer = timeoutMs
          ? setTimeout(() => {
              waiting.delete(id);
              reject(new Error(`${method} timed out`));
            }, timeoutMs)
          : undefined;
        waiting.set(id, { resolve, reject, timer });
        send({ ...base, kind: "request", id, method, payload });
      });
    },
    notify(method: string, payload?: unknown) {
      send({ ...base, kind: "notify", method, payload });
    },
    /** Takes in whatever arrived on the wire; what is not ours is ignored. */
    async receive(data: unknown): Promise<void> {
      if (!isEnvelope(data)) return;
      if (data.kind === "response") {
        const call = waiting.get(data.id);
        if (!call) return;
        waiting.delete(data.id);
        clearTimeout(call.timer);
        if (data.ok) call.resolve(data.result);
        else call.reject(new Error(data.error));
      } else if (data.kind === "notify") {
        await handlers[data.method]?.(data.payload);
      } else {
        const handler = handlers[data.method];
        if (!handler) return send({ ...base, kind: "response", id: data.id, ok: false, error: `unknown method: ${data.method}` });
        try {
          send({ ...base, kind: "response", id: data.id, ok: true, result: await handler(data.payload) });
        } catch (err) {
          send({ ...base, kind: "response", id: data.id, ok: false, error: err instanceof Error ? err.message : String(err) });
        }
      }
    },
    setHandlers(next: Record<string, Handler>) {
      handlers = next;
    },
  };
}

export type Bridge = ReturnType<typeof createBridge>;

/** A bridge over `postMessage` to another window. Whoever last wrote an envelope becomes the peer, so a reloaded page is found again when it is next written to. */
export function connectWindow(peer: Window | null, handlers: Record<string, Handler> = {}) {
  // shortcut: posts to "*" and trusts any sender, which is fine for a proof of concept; pin the origin and check the source before it goes anywhere real.
  const bridge = createBridge((message) => peer?.postMessage(message, "*"), handlers);
  const onMessage = (event: MessageEvent) => {
    if (isEnvelope(event.data) && event.source) peer = event.source as Window;
    void bridge.receive(event.data);
  };
  window.addEventListener("message", onMessage);
  return {
    bridge,
    setPeer: (next: Window | null) => {
      peer = next;
    },
    dispose: () => window.removeEventListener("message", onMessage),
  };
}
```

Expected: 实现没有任何业务词。

- [ ] **Step 4: 跑绿加类型检查**

```bash
cd playground; pnpm vitest run src/core/agentBridge.test.ts
cd playground; pnpm typecheck
```

Expected: 8 个用例通过，类型检查无错误。

- [ ] **Step 5: 写契约文档**

```markdown
<!-- docs/host-bridge.md -->
# 宿主页面桥：契约

聊天（`playground`）和宿主页面（例如 `standard-api-frontend` 的映射详情页）之间的通道。决定和取舍见 `docs/adr/0004-host-page-registers-its-own-shortcuts-and-actions.md`。

## 信封

所有消息是 `postMessage` 的对象，`channel` 必须是 `"lgagent-bridge"`，`v` 必须是 `1`；不符合的消息被忽略（开发服务器的热更新也在用 `postMessage`）。

| kind | 字段 | 含义 |
|---|---|---|
| `request` | `id`、`method`、`payload?` | 调用对方的方法，对方必回一个 `response` |
| `response` | `id`、`ok: true`、`result?` 或 `ok: false`、`error` | 对 `request` 的答复；对方没有这个方法时 `error` 是 `unknown method: <名字>` |
| `notify` | `method`、`payload?` | 单向通知，无答复 |

`call` 默认没有超时（“应用”要等用户在页面里确认）；取清单这类调用由调用方传超时。

## 方法

| 方法 | 方向 | payload | result |
|---|---|---|---|
| `manifest.get` | 聊天 → 页面 | 无 | `Manifest` |
| `manifest.changed`（notify） | 页面 → 聊天 | `Manifest` | — |
| `shortcut.resolve` | 聊天 → 页面 | `{ id: string; prompt: string }`：选中的快捷方式，和用户在输入框里写的要求（可为空串） | `{ text: string }`：页面拼好的完整消息（快捷方式的指令、用户的要求、页面数据），聊天原样发给 Agent；页面不接受时抛错，错误文字显示在聊天里，消息不发出 |
| 清单里声明的应用方法（映射是 `mapping.apply`） | 聊天 → 页面 | 工具的入参（`ProposeMapping` 的 `{rule_type, content, summary}`，映射页只用前两个） | `{ applied: boolean }` |

```ts
type Manifest = {
  shortcuts: { id: string; label: string }[];
  // key: the Agent's tool name; the chat shows an Apply card for a finished call of it
  actions: Record<string, { method: string; label: string; preview?: { summary?: string; body?: string } }>;
};
```

`preview.summary` 和 `preview.body` 是工具入参里的字段名：卡片把前者当说明文字，后者当正文展示。聊天对 `manifest` 里格式不对的条目直接丢弃。

## 建立连接

页面用 `window.open(chatUrl, "lgagent-chat")` 打开聊天（不能带 `noopener`），聊天用 `window.opener` 通信。聊天在加载时、每次窗口获得焦点时调用 `manifest.get`；页面登记、离开或规则类型变化时发 `manifest.changed`。页面刷新后，聊天下一次联系它时页面把 `event.source` 记回来。

## 已知限制

- 手动打开的两个独立标签页互相拿不到对方的引用，不能用；宿主应用的 nginx 带 `Cross-Origin-Opener-Policy: same-origin`，部署环境不能用 `window.open`。
- POC 不校验 origin 和 source。
- 宿主页面没有连上时，聊天不认识工具名，历史里的提案只是普通工具调用，没有“应用”按钮。

## 新增一个交互

1. Agent：在 `src/lgagent/` 里加一个工具（入参形状 + 校验），把它加进 `TOOLS`；需要的话再加一份 Skill。
2. 宿主页面：在 `manifest.actions` 里声明 `{ 工具名: { method, label, preview } }`，写这个方法（确认界面加写入页面，返回 `{ applied }`），需要时登记快捷方式并实现 `shortcut.resolve`。
3. 聊天：不用改，前提是提案是“一段文字”；别的形状要先给聊天加预览类型。
```

Expected: 文档里的方法名、字段名和 `agentBridge.ts`、Task 4 到 Task 8 的代码一致。

---

## Task 4: 聊天里读取页面清单（`parseManifest`、`useHost`）

**Files:**

- Create: `playground/src/core/host.ts`
- Create: `playground/src/useHost.ts`
- Modify: `playground/src/App.tsx:27-28,92-106`
- Test: `playground/src/core/host.test.ts`

**Interfaces:**

- Consumes: `connectWindow`、`Bridge` from `./core/agentBridge.ts`
- Produces:
  - `type Shortcut = { id: string; label: string }`
  - `type ActionDecl = { method: string; label: string; preview?: { summary?: string; body?: string } }`
  - `type Manifest = { shortcuts: Shortcut[]; actions: Record<string, ActionDecl> }`
  - `const EMPTY: Manifest`、`parseManifest(raw: unknown): Manifest`
  - `type Host = { manifest: Manifest; call: (method: string, payload?: unknown, timeoutMs?: number) => Promise<unknown> }`、`const NO_HOST: Host`
  - `useHost(): Host`

**Checks:**

- `cd playground; pnpm typecheck`
- `cd playground; pnpm vitest run src/core/host.test.ts`

- [ ] **Step 1: 写失败的测试**

```ts
// playground/src/core/host.test.ts
import { expect, it } from "vitest";
import { EMPTY, NO_HOST, parseManifest } from "./host.ts";

it("keeps what the page declared", () => {
  const raw = {
    shortcuts: [{ id: "a", label: "A" }],
    actions: { ProposeMapping: { method: "mapping.apply", label: "应用", preview: { summary: "summary", body: "content" } } },
  };
  expect(parseManifest(raw)).toEqual(raw);
});

it("drops what is malformed and does not trust the shape", () => {
  const raw = {
    shortcuts: [{ id: "a", label: "A" }, { id: "", label: "x" }, { id: "b" }, "c", null],
    actions: { Good: { method: "m", label: "L" }, NoMethod: { label: "L" }, NotAnObject: 3 },
  };
  expect(parseManifest(raw)).toEqual({ shortcuts: [{ id: "a", label: "A" }], actions: { Good: { method: "m", label: "L", preview: {} } } });
});

it("takes anything that is not an object as nothing declared", () => {
  expect(parseManifest(undefined)).toEqual(EMPTY);
  expect(parseManifest("x")).toEqual(EMPTY);
  expect(parseManifest([])).toEqual(EMPTY);
});

it("has no host to call when none is connected", async () => {
  await expect(NO_HOST.call("manifest.get")).rejects.toThrow("no host page is connected");
});
```

Expected: 模块不存在。

- [ ] **Step 2: 跑红**

```bash
cd playground; pnpm vitest run src/core/host.test.ts
```

Expected: 红。

- [ ] **Step 3: 实现 `host.ts`**

```ts
// playground/src/core/host.ts
export type Shortcut = { id: string; label: string };
export type ActionDecl = { method: string; label: string; preview?: { summary?: string; body?: string } };
export type Manifest = { shortcuts: Shortcut[]; actions: Record<string, ActionDecl> };
export type Host = { manifest: Manifest; call: (method: string, payload?: unknown, timeoutMs?: number) => Promise<unknown> };

export const EMPTY: Manifest = { shortcuts: [], actions: {} };
export const NO_HOST: Host = { manifest: EMPTY, call: () => Promise.reject(new Error("no host page is connected")) };

const isText = (x: unknown): x is string => typeof x === "string" && x !== "";
const isRecord = (x: unknown): x is Record<string, unknown> => typeof x === "object" && x !== null && !Array.isArray(x);

/** What the host page said it can do, with whatever is malformed left out: the page is somebody else's code. */
export function parseManifest(raw: unknown): Manifest {
  if (!isRecord(raw)) return EMPTY;
  const shortcuts = (Array.isArray(raw.shortcuts) ? raw.shortcuts : []).flatMap((s): Shortcut[] => (isRecord(s) && isText(s.id) && isText(s.label) ? [{ id: s.id, label: s.label }] : []));
  const actions: Manifest["actions"] = {};
  if (isRecord(raw.actions)) {
    for (const [tool, d] of Object.entries(raw.actions)) {
      if (!isRecord(d) || !isText(d.method) || !isText(d.label)) continue;
      const p = isRecord(d.preview) ? d.preview : {};
      actions[tool] = { method: d.method, label: d.label, preview: { ...(isText(p.summary) ? { summary: p.summary } : {}), ...(isText(p.body) ? { body: p.body } : {}) } };
    }
  }
  return { shortcuts, actions };
}
```

Expected: 第一个用例的 `preview` 与输入相等；第二个用例没有 `preview` 的条目得到 `preview: {}`。

- [ ] **Step 4: 实现 `useHost.ts`**

```ts
// playground/src/useHost.ts
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { connectWindow, type Bridge } from "./core/agentBridge.ts";
import { EMPTY, parseManifest, type Host, type Manifest } from "./core/host.ts";

/** The host page that opened this window, if any: what it declares, and a way to call it. */
export function useHost(): Host {
  const [manifest, setManifest] = useState<Manifest>(EMPTY);
  const bridge = useRef<Bridge | null>(null);

  useEffect(() => {
    // Only a window the host page opened has an opener to talk to.
    if (!window.opener) return;
    const link = connectWindow(window.opener, { "manifest.changed": (raw) => setManifest(parseManifest(raw)) });
    bridge.current = link.bridge;
    const refresh = () => link.bridge.call("manifest.get", undefined, 3000).then((raw) => setManifest(parseManifest(raw)), () => setManifest(EMPTY));
    void refresh();
    window.addEventListener("focus", refresh);
    return () => {
      window.removeEventListener("focus", refresh);
      link.dispose();
      bridge.current = null;
    };
  }, []);

  const call = useCallback((method: string, payload?: unknown, timeoutMs?: number) => (bridge.current ? bridge.current.call(method, payload, timeoutMs) : Promise.reject(new Error("no host page is connected"))), []);
  return useMemo(() => ({ manifest, call }), [manifest, call]);
}
```

- [ ] **Step 5: 接进 `App.tsx`**

```tsx
// playground/src/App.tsx
import { useHost } from "./useHost.ts";
// ...
export function App() {
  const state = useChatState();
  const host = useHost();
  // ...
          <Conversation
            key={opened.key}
            session={opened}
            title={current?.title || "新会话"}
            link={link}
            host={host}
            // ...the other props as they are
```

Expected: `Conversation` 还没有 `host` 属性，类型检查此时会报错；在 Task 5 里加上。

- [ ] **Step 6: 跑绿（单测）**

```bash
cd playground; pnpm vitest run src/core/host.test.ts
```

Expected: 通过。类型检查在 Task 5 完成后一起过。

---

## Task 5: 聊天里选择快捷方式，和输入的 prompt 一起发送

交互：输入框上方显示页面登记的快捷方式，是**单选的开关按钮**（点一下选中，再点取消）。选中后用户在输入框里写补充要求（可以留空），点发送时，聊天把 `{id, prompt}` 交给宿主页面的 `shortcut.resolve`，页面拼出完整消息（指令 + 用户的要求 + 页面数据），聊天再把它发给 Agent。选中状态只对这一次发送有效：发送成功后自动取消，发送失败（页面没应答、页面报错）时保持选中，输入的文字也保留。快捷方式从清单里消失（页面离开）时选中随之失效。

**Files:**

- Modify: `playground/src/components/Composer.tsx:6-21,38-48,57-90`
- Modify: `playground/src/components/Conversation.tsx:1-34,126-135,174-204`
- Modify: `playground/src/styles.css`（末尾追加）
- Test: `playground/src/components/Composer.test.tsx`（新建）

**Interfaces:**

- Consumes: `Shortcut`、`Host`、`NO_HOST` from `../core/host.ts`
- Produces:
  - `Composer` 新增可选属性 `shortcuts?: Shortcut[]`；`onSend` 的类型变为 `(text: string, files: OutgoingAttachment[], shortcut?: string) => Promise<boolean>`（第三个参数是选中的快捷方式 id，没选时不传）。选中快捷方式时，文字和附件都为空也可以发送。
  - `Conversation` 新增可选属性 `host?: Host`（默认 `NO_HOST`）；`send(text, files, shortcut?)` 在有 `shortcut` 时先调用 `host.call("shortcut.resolve", { id, prompt: text }, 5000)`，用返回的 `{ text }` 作为消息正文；失败时显示提示并返回 `false`。

**Checks:**

- `cd playground; pnpm typecheck`
- `cd playground; pnpm vitest run src/components/Composer.test.tsx src/components/Conversation.test.tsx`

- [ ] **Step 1: 写失败的测试**

```tsx
// playground/src/components/Composer.test.tsx
// @vitest-environment jsdom
import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";
import { Composer } from "./Composer.tsx";

afterEach(cleanup);

const base = { running: false, onSend: async () => true, onStop: () => {}, onCompact: () => {}, canCompact: false, compacting: false };
const shortcuts = [
  { id: "mapping.generate", label: "生成映射" },
  { id: "mapping.revise", label: "修改当前映射" },
];
const pressed = (name: string) => (screen.getByRole("button", { name }) as HTMLButtonElement).getAttribute("aria-pressed");
const sendButton = () => screen.getByRole("button", { name: "发送" }) as HTMLButtonElement;
const type = (text: string) => fireEvent.change(screen.getByLabelText("消息"), { target: { value: text } });

it("selects a shortcut on one click and drops it on the next, one at a time", () => {
  render(<Composer {...base} shortcuts={shortcuts} />);
  fireEvent.click(screen.getByRole("button", { name: "生成映射" }));
  expect(pressed("生成映射")).toBe("true");
  fireEvent.click(screen.getByRole("button", { name: "修改当前映射" }));
  expect([pressed("生成映射"), pressed("修改当前映射")]).toEqual(["false", "true"]);
  fireEvent.click(screen.getByRole("button", { name: "修改当前映射" }));
  expect(pressed("修改当前映射")).toBe("false");
});

it("sends the selected shortcut together with what was typed, and lets the shortcut go afterwards", async () => {
  const onSend = vi.fn().mockResolvedValue(true);
  render(<Composer {...base} onSend={onSend} shortcuts={shortcuts} />);
  fireEvent.click(screen.getByRole("button", { name: "修改当前映射" }));
  type("把 clientId 也映射上");
  fireEvent.click(sendButton());
  expect(onSend).toHaveBeenCalledWith("把 clientId 也映射上", [], "mapping.revise");
  await waitFor(() => expect(pressed("修改当前映射")).toBe("false"));
});

it("can send a selected shortcut with nothing typed, and cannot send nothing at all", () => {
  render(<Composer {...base} shortcuts={shortcuts} />);
  expect(sendButton().disabled).toBe(true);
  fireEvent.click(screen.getByRole("button", { name: "生成映射" }));
  expect(sendButton().disabled).toBe(false);
});

it("keeps the shortcut and the text when the message was not taken", async () => {
  const onSend = vi.fn().mockResolvedValue(false);
  render(<Composer {...base} onSend={onSend} shortcuts={shortcuts} />);
  fireEvent.click(screen.getByRole("button", { name: "生成映射" }));
  type("先试试");
  fireEvent.click(sendButton());
  await waitFor(() => expect((screen.getByLabelText("消息") as HTMLTextAreaElement).value).toBe("先试试"));
  expect(pressed("生成映射")).toBe("true");
});

it("sends without a shortcut when none is selected, and ignores one that is no longer offered", () => {
  const onSend = vi.fn().mockResolvedValue(true);
  const { rerender } = render(<Composer {...base} onSend={onSend} shortcuts={shortcuts} />);
  fireEvent.click(screen.getByRole("button", { name: "生成映射" }));
  rerender(<Composer {...base} onSend={onSend} shortcuts={[]} />);
  type("hello");
  fireEvent.click(sendButton());
  expect(onSend).toHaveBeenCalledWith("hello", [], undefined);
});

it("does not let a shortcut be picked while a Run is going, and shows no row when there are none", () => {
  const { container, rerender } = render(<Composer {...base} running shortcuts={shortcuts} />);
  expect((screen.getByRole("button", { name: "生成映射" }) as HTMLButtonElement).disabled).toBe(true);
  rerender(<Composer {...base} />);
  expect(container.querySelector(".shortcuts")).toBeNull();
});
```

把文件头的 import 改为 `import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";`。

Expected: 这些用例都失败（没有快捷方式按钮，`onSend` 也没有第三个参数）。

- [ ] **Step 2: 跑红**

```bash
cd playground; pnpm vitest run src/components/Composer.test.tsx
```

Expected: 红。

- [ ] **Step 3: 改 `Composer.tsx`**

```tsx
import type { Shortcut } from "../core/host.ts";
// ...
export function Composer({ running, onSend, onStop, onCompact, canCompact, compacting, shortcuts = [] }: {
  running: boolean;
  /** Resolves to `false` when the message was not taken (the engine refused it, or the host page could not build it), so it is kept for another try. */
  onSend: (text: string, files: OutgoingAttachment[], shortcut?: string) => Promise<boolean>;
  // ...the other existing prop types
  /** What the host page registered. At most one is picked at a time, and it goes with the next message. */
  shortcuts?: Shortcut[];
}) {
  // ...
  const [picked, setPicked] = useState<string | null>(null);
  // A shortcut the page no longer offers (it was left) is as good as none.
  const shortcut = shortcuts.some((s) => s.id === picked) ? picked : null;

  const send = async () => {
    const body = text.trim();
    if ((!body && files.length === 0 && !shortcut) || running || compacting) return;
    const sent = { text: body, files, shortcut };
    setText("");
    setFiles([]);
    if (await onSend(sent.text, sent.files, sent.shortcut ?? undefined)) setPicked(null);
    else {
      setText(sent.text);
      setFiles(sent.files);
    }
  };
```

在 `<div className="composer">` 里、`{problem && …}` 之后加：

```tsx
      {shortcuts.length > 0 && (
        <div className="shortcuts">
          {shortcuts.map((s) => (
            <button
              key={s.id}
              type="button"
              className={`shortcut${shortcut === s.id ? " on" : ""}`}
              aria-pressed={shortcut === s.id}
              disabled={running || compacting}
              onClick={() => setPicked(shortcut === s.id ? null : s.id)}
            >
              {s.label}
            </button>
          ))}
        </div>
      )}
```

输入框的 `placeholder` 在选中快捷方式时改成 `补充要求（可留空），Enter 发送`；发送按钮的 `disabled` 条件改为 `!text.trim() && files.length === 0 && !shortcut`。

- [ ] **Step 4: 改 `Conversation.tsx`**

```tsx
import { NO_HOST, type Host } from "../core/host.ts";
// Props gets:
  /** The host page that opened this window, when there is one. */
  host?: Host;
// the component's parameters get `host = NO_HOST`

  const send = async (text: string, files: OutgoingAttachment[], shortcut?: string): Promise<boolean> => {
    let body = text;
    if (shortcut) {
      // The page builds the message: the shortcut's instruction, what the user asked for, and the page's own data. The chat does not look inside it.
      try {
        const reply = (await host.call("shortcut.resolve", { id: shortcut, prompt: text }, 5000)) as { text?: unknown } | undefined;
        if (typeof reply?.text !== "string" || !reply.text.trim()) throw new Error("宿主页面没有返回要发送的消息");
        body = reply.text;
      } catch (err) {
        setNotice(err instanceof Error ? err.message : String(err));
        return false;
      }
    }
    following.current = true;
    begin();
    sending.current = true;
    refused.current = false;
    const attached = files.map((f) => ({ type: "file" as const, mediaType: mimeOf(f.name), filename: f.name, url: `data:${mimeOf(f.name)};base64,${f.data}` }));
    await sendMessage({ parts: [...(body ? [{ type: "text" as const, text: body }] : []), ...attached] });
    sending.current = false;
    return !refused.current;
  };
```

最后一行的 `<Composer …/>` 加上 `shortcuts={host.manifest.shortcuts}`。`actions` 里的 `host` 部分在 Task 6 里加。

- [ ] **Step 5: 样式**

```css
/* playground/src/styles.css (append) */
.shortcuts { display: flex; flex-wrap: wrap; gap: 6px; padding: 4px 6px 0; }
.shortcut { padding: 3px 10px; font-size: 13px; border-radius: 999px; }
.shortcut.on { background: var(--accent); border-color: var(--accent); color: #fff; }
```

- [ ] **Step 6: 跑绿加类型检查**

```bash
cd playground; pnpm vitest run src/components/Composer.test.tsx src/components/Conversation.test.tsx
cd playground; pnpm typecheck
```

Expected: 通过；`Conversation.test.tsx` 不传 `host`，行为不变；Composer 的其他调用方不传 `shortcuts`，也不受影响。

---

## Task 6: “应用”卡片（`ApplyCard`）

**Files:**

- Create: `playground/src/components/ApplyCard.tsx`
- Modify: `playground/src/components/Transcript.tsx:58-64,83-114`
- Modify: `playground/src/components/Conversation.tsx:142-160`
- Modify: `playground/src/components/Transcript.test.tsx:23`
- Modify: `playground/src/styles.css`（末尾追加）
- Test: `playground/src/components/ApplyCard.test.tsx`（新建）、`playground/src/components/Transcript.test.tsx`

**Interfaces:**

- Consumes: `ActionDecl` from `../core/host.ts`
- Produces:
  - `ApplyCard({ decl: ActionDecl; args: Record<string, unknown>; onApply: (method: string, input: Record<string, unknown>) => Promise<boolean> })`
  - `Actions`（`Transcript.tsx`）新增 `hostActions: Record<string, ActionDecl>` 和 `onApply: (method: string, input: Record<string, unknown>) => Promise<boolean>`

**Checks:**

- `cd playground; pnpm typecheck`
- `cd playground; pnpm vitest run src/components/ApplyCard.test.tsx src/components/Transcript.test.tsx`

- [ ] **Step 1: 写失败的测试**

```tsx
// playground/src/components/ApplyCard.test.tsx
// @vitest-environment jsdom
import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";
import { ApplyCard } from "./ApplyCard.tsx";

afterEach(cleanup);

const decl = { method: "mapping.apply", label: "应用到映射", preview: { summary: "summary", body: "content" } };
const args = { rule_type: "python", content: "result = input", summary: "copies the input" };

it("shows the summary and the proposal text", () => {
  render(<ApplyCard decl={decl} args={args} onApply={async () => true} />);
  expect(screen.getByText("copies the input")).toBeTruthy();
  expect(screen.getByText("result = input")).toBeTruthy();
});

it("hands the whole input to the page's method and says it was applied", async () => {
  const onApply = vi.fn().mockResolvedValue(true);
  render(<ApplyCard decl={decl} args={args} onApply={onApply} />);
  fireEvent.click(screen.getByRole("button", { name: "应用到映射" }));
  expect(await screen.findByText("已应用")).toBeTruthy();
  expect(onApply).toHaveBeenCalledWith("mapping.apply", args);
});

it("says it was not applied when the user declined on the page", async () => {
  render(<ApplyCard decl={decl} args={args} onApply={async () => false} />);
  fireEvent.click(screen.getByRole("button", { name: "应用到映射" }));
  expect(await screen.findByText("未应用")).toBeTruthy();
});

it("says why when the page could not be reached", async () => {
  render(<ApplyCard decl={decl} args={args} onApply={() => Promise.reject(new Error("no host page is connected"))} />);
  fireEvent.click(screen.getByRole("button", { name: "应用到映射" }));
  expect(await screen.findByText("失败：no host page is connected")).toBeTruthy();
});
```

在 `Transcript.test.tsx` 末尾追加两个用例，并把第 23 行的 `actions` 改为带上新字段：

```tsx
const actions = { sessionId: "s1", busy: false, onReply: () => {}, onCancel: () => {}, onAuthorize: () => {}, hostActions: {}, onApply: async () => false };

const proposal = (status: "done" | "running"): Turn => ({
  type: "assistant",
  needsAuth: [],
  blocks: [{ type: "tool", call: { id: "c1", name: "ProposeMapping", args: { rule_type: "python", content: "result = input", summary: "s" }, status, result: "ok", kind: "builtin" } }],
});
const declared = { ProposeMapping: { method: "mapping.apply", label: "应用到映射", preview: { summary: "summary", body: "content" } } };

it("offers Apply for a finished call of a tool the host page declared", () => {
  const { getByRole } = render(<Transcript turns={[proposal("done")]} running={false} actions={{ ...actions, hostActions: declared }} />);
  expect(getByRole("button", { name: "应用到映射" })).toBeTruthy();
});

it("offers nothing for a call that is not finished or not declared", () => {
  const { queryByRole, rerender } = render(<Transcript turns={[proposal("running")]} running actions={{ ...actions, hostActions: declared }} />);
  expect(queryByRole("button", { name: "应用到映射" })).toBeNull();
  rerender(<Transcript turns={[proposal("done")]} running={false} actions={actions} />);
  expect(queryByRole("button", { name: "应用到映射" })).toBeNull();
});
```

Expected: `ApplyCard` 不存在；Transcript 新用例失败。

- [ ] **Step 2: 跑红**

```bash
cd playground; pnpm vitest run src/components/ApplyCard.test.tsx src/components/Transcript.test.tsx
```

Expected: 红。

- [ ] **Step 3: 实现 `ApplyCard.tsx`**

```tsx
// playground/src/components/ApplyCard.tsx
import { useState } from "react";
import type { ActionDecl } from "../core/host.ts";

type Outcome = "idle" | "applying" | "applied" | "declined" | "failed";

const textOf = (value: unknown): string => (typeof value === "string" ? value : value === undefined ? "" : JSON.stringify(value, null, 2));

/** A proposal the host page can apply: what the Agent proposed, and a button that hands it to the page, which asks the user before it changes anything. */
export function ApplyCard({ decl, args, onApply }: { decl: ActionDecl; args: Record<string, unknown>; onApply: (method: string, input: Record<string, unknown>) => Promise<boolean> }) {
  const [outcome, setOutcome] = useState<Outcome>("idle");
  const [error, setError] = useState("");
  const summary = decl.preview?.summary ? textOf(args[decl.preview.summary]) : "";
  const body = textOf(decl.preview?.body ? args[decl.preview.body] : args);

  const apply = async () => {
    setOutcome("applying");
    setError("");
    try {
      setOutcome((await onApply(decl.method, args)) ? "applied" : "declined");
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
      setOutcome("failed");
    }
  };

  return (
    <div className="apply-card">
      {summary && <p>{summary}</p>}
      <pre className="apply-body">{body}</pre>
      <div className="apply-bar">
        <button type="button" className="primary" onClick={apply} disabled={outcome === "applying"}>
          {outcome === "applying" ? "等待页面确认…" : decl.label}
        </button>
        {outcome === "applied" && <span className="status done">已应用</span>}
        {outcome === "declined" && <span className="muted">未应用</span>}
        {outcome === "failed" && <span className="status error">失败：{error}</span>}
      </div>
    </div>
  );
}
```

- [ ] **Step 4: 接进 `Transcript.tsx`**

```tsx
import type { ActionDecl } from "../core/host.ts";
import { ApplyCard } from "./ApplyCard.tsx";
// Actions gets two fields:
export type Actions = {
  // ...existing fields
  /** Tools whose finished calls the host page can apply, by tool name. */
  hostActions: Record<string, ActionDecl>;
  onApply: (method: string, input: Record<string, unknown>) => Promise<boolean>;
};
```

`ToolCard` 在函数体开头加 `const decl = actions?.hostActions[call.name];`，并把返回值包成片段：

```tsx
  return (
    <>
      <details className={`call ${call.kind}`} open={open} onToggle={(e) => toggled(e.currentTarget)}>
        {/* ...unchanged */}
      </details>
      {decl && actions && call.status === "done" && <ApplyCard decl={decl} args={call.args} onApply={actions.onApply} />}
    </>
  );
```

- [ ] **Step 5: 接进 `Conversation.tsx` 的 `actions`**

```tsx
  const latest = useRef({ begin, addToolOutput, onAuthorize, host });
  latest.current = { begin, addToolOutput, onAuthorize, host };
  const actions = useMemo<Actions>(
    () => ({
      // ...existing fields
      hostActions: host.manifest.actions,
      onApply: async (method, input) => ((await latest.current.host.call(method, input)) as { applied?: boolean } | undefined)?.applied === true,
    }),
    [session.id, running, host.manifest],
  );
```

- [ ] **Step 6: 样式**

```css
/* playground/src/styles.css (append) */
.apply-card { margin: 6px 0 10px; padding: 10px 12px; border: 1px solid var(--accent); border-radius: 8px; }
.apply-card p { margin: 0 0 6px; }
.apply-body { max-height: 260px; overflow: auto; margin: 0 0 8px; }
.apply-bar { display: flex; align-items: center; gap: 10px; }
```

- [ ] **Step 7: 找出其他构造 `Actions` 的地方，跑绿**

```bash
cd playground; rg -n "onAuthorize: \(\) => \{\}" src
cd playground; pnpm vitest run src/components/ApplyCard.test.tsx src/components/Transcript.test.tsx
cd playground; pnpm typecheck
```

Expected: 其他构造 `Actions` 的测试（如有）补上 `hostActions: {}, onApply: async () => false`；两个测试文件通过，类型检查无错误。

---

## Task 7: 宿主应用——复制通道，写 `agentMapping`（页面消息与应用逻辑）

仓库：`C:\Users\daneding\projects\standard-api-frontend`（分支 `feature/OSC-7951`，开始前确认工作区干净；这里的改动只在该仓库，提交前问用户）。

**Files:**

- Create: `src/utils/agentBridge.ts`（与 `playground/src/core/agentBridge.ts` 逐字节相同）
- Create: `src/utils/agentBridge.test.ts`（Task 3 的测试，import 改为 `./agentBridge`）
- Create: `src/pages/ServiceAPI/components/DataMapping/components/AgentBridgeButton/agentMapping.ts`
- Test: `src/pages/ServiceAPI/components/DataMapping/components/AgentBridgeButton/agentMapping.test.ts`

**Interfaces:**

- Consumes: `DataMappingRuleType` from `@/constants`
- Produces（`agentMapping.ts`）：
  - `type Manifest`（形状同 `docs/host-bridge.md`）、`EMPTY_MANIFEST`
  - `mappingManifest(ruleType: string | undefined): Manifest`：规则类型是 Python 或 Jinja 时有 2 个快捷方式（`mapping.generate`“生成映射”、`mapping.revise`“修改当前映射”），否则没有；`actions` 里始终有 `ProposeMapping → mapping.apply`
  - `type PageContext = { ruleType: string; inputData?: string; inputDataSchema?: string; outputSchema?: unknown; mappingTemplate?: string }`
  - `buildShortcutMessage(id: string, ctx: PageContext, prompt?: string): string`：消息 = 快捷方式的指令 + 用户的要求（`prompt` 非空时，放在页面数据前面，聊天气泡里先看到的是它）+ `<page_context>` 页面数据。规则类型不是 Python/Jinja、id 未知、或 `mapping.revise` 没有 `prompt` 时抛错（错误文字会显示在聊天里，消息不发出，选中和输入保留）
  - `type Confirmation = { fromType: string; toType: string; current: string; proposed: string }`
  - `applyMapping(input: { ruleType: string; content: string }, deps: { form: Pick<FormInstance, "getFieldValue" | "setFieldsValue" | "validateFields">; confirm: (c: Confirmation) => Promise<boolean> }): Promise<{ applied: boolean }>`

**Checks:**

- `pnpm vitest run src/utils/agentBridge.test.ts src/pages/ServiceAPI/components/DataMapping/components/AgentBridgeButton/agentMapping.test.ts`
- `pnpm exec tsc --noEmit`（记录开始前的错误数，结束时触及文件无新增）

- [ ] **Step 1: 复制通道并核对相同**

```powershell
Copy-Item C:\Users\daneding\projects\langgraph-poc\playground\src\core\agentBridge.ts C:\Users\daneding\projects\standard-api-frontend\src\utils\agentBridge.ts
(Get-FileHash C:\Users\daneding\projects\langgraph-poc\playground\src\core\agentBridge.ts).Hash -eq (Get-FileHash C:\Users\daneding\projects\standard-api-frontend\src\utils\agentBridge.ts).Hash
```

Expected: 输出 `True`。把 `playground/src/core/agentBridge.test.ts` 复制为 `src/utils/agentBridge.test.ts`，只把 `from "./agentBridge.ts"` 改成 `from "./agentBridge"`。

- [ ] **Step 2: 跑通道测试**

```bash
pnpm vitest run src/utils/agentBridge.test.ts
```

Expected: 8 个用例通过（如果宿主的 vitest 环境不是 jsdom，文件头部的 `@vitest-environment jsdom` 注释会覆盖它）。

- [ ] **Step 3: 写失败的测试**

```ts
// .../AgentBridgeButton/agentMapping.test.ts
import { DataMappingRuleType } from "@/constants";
import { applyMapping, buildShortcutMessage, mappingManifest, type Confirmation } from "./agentMapping";

const ctx = {
  ruleType: DataMappingRuleType.Python as string,
  inputData: '{"a":1}',
  inputDataSchema: "",
  outputSchema: { type: "object" },
  mappingTemplate: "result = input",
};

describe("buildShortcutMessage", () => {
  it("asks for a proposal and carries the page data, leaving out what is empty", () => {
    const text = buildShortcutMessage("mapping.generate", ctx);
    expect(text).toContain("ProposeMapping");
    expect(text).toContain("<page_context>");
    expect(text).toContain('{"a":1}');
    expect(text).toContain('"type": "object"');
    expect(text).toContain("result = input");
    expect(text).not.toContain("输入数据结构");
    expect(text).not.toContain("我的要求");
  });

  it("puts what the user asked for before the page data", () => {
    const text = buildShortcutMessage("mapping.generate", ctx, "  只映射订单号  ");
    expect(text).toContain("我的要求：只映射订单号");
    expect(text.indexOf("我的要求")).toBeLessThan(text.indexOf("<page_context>"));
  });

  it("asks for a change to the current mapping, and needs to be told what to change", () => {
    expect(buildShortcutMessage("mapping.revise", ctx, "把 clientId 也映射上")).toContain("修改");
    expect(() => buildShortcutMessage("mapping.revise", ctx)).toThrow("请先在输入框里写下要怎么改");
    expect(() => buildShortcutMessage("mapping.revise", ctx, "   ")).toThrow("请先在输入框里写下要怎么改");
  });

  it("refuses a rule type the Agent does not write, and an unknown shortcut", () => {
    expect(() => buildShortcutMessage("mapping.generate", { ...ctx, ruleType: DataMappingRuleType.Declarative })).toThrow();
    expect(() => buildShortcutMessage("nope", ctx)).toThrow("unknown shortcut: nope");
  });
});

describe("mappingManifest", () => {
  it("offers shortcuts only for Python and Jinja, and always the Apply action", () => {
    expect(mappingManifest(DataMappingRuleType.Python).shortcuts.map((s) => s.id)).toEqual(["mapping.generate", "mapping.revise"]);
    expect(mappingManifest(DataMappingRuleType.Jinja).shortcuts).toHaveLength(2);
    expect(mappingManifest(DataMappingRuleType.Declarative).shortcuts).toEqual([]);
    expect(mappingManifest(undefined).actions.ProposeMapping.method).toBe("mapping.apply");
  });
});

describe("applyMapping", () => {
  const fakeForm = (values: Record<string, unknown>) => ({
    getFieldValue: (key: string) => values[key],
    setFieldsValue: vi.fn((next: Record<string, unknown>) => Object.assign(values, next)),
    validateFields: vi.fn().mockResolvedValue(undefined),
  });
  type Deps = Parameters<typeof applyMapping>[1];

  it("shows what is replaced, and writes the proposal and its rule type once confirmed", async () => {
    const values = { ruleType: DataMappingRuleType.Jinja, mappingTemplate: "old" };
    const form = fakeForm(values);
    const confirm = vi.fn<(c: Confirmation) => Promise<boolean>>().mockResolvedValue(true);
    const result = await applyMapping({ ruleType: "python", content: "result = input" }, { form, confirm } as unknown as Deps);
    expect(result).toEqual({ applied: true });
    expect(confirm).toHaveBeenCalledWith({ fromType: DataMappingRuleType.Jinja, toType: DataMappingRuleType.Python, current: "old", proposed: "result = input" });
    expect(values).toEqual({ ruleType: DataMappingRuleType.Python, mappingTemplate: "result = input" });
    expect(form.validateFields).toHaveBeenCalledWith(["mappingTemplate"]);
  });

  it("writes nothing when the user declines", async () => {
    const values = { ruleType: DataMappingRuleType.Python, mappingTemplate: "old" };
    const form = fakeForm(values);
    const result = await applyMapping({ ruleType: "python", content: "new" }, { form, confirm: async () => false } as unknown as Deps);
    expect(result).toEqual({ applied: false });
    expect(form.setFieldsValue).not.toHaveBeenCalled();
  });

  it("rejects a rule type it cannot write", async () => {
    const form = fakeForm({});
    await expect(applyMapping({ ruleType: "declarative", content: "{}" }, { form, confirm: async () => true } as unknown as Deps)).rejects.toThrow("unsupported rule type: declarative");
  });
});
```

Expected: `./agentMapping` 不存在。

- [ ] **Step 4: 跑红**

```bash
pnpm vitest run src/pages/ServiceAPI/components/DataMapping/components/AgentBridgeButton/agentMapping.test.ts
```

Expected: 红。

- [ ] **Step 5: 实现**

```ts
// .../AgentBridgeButton/agentMapping.ts
import type { FormInstance } from "@/components/antd";
import { DataMappingRuleType } from "@/constants";

export type Manifest = {
  shortcuts: { id: string; label: string }[];
  actions: Record<string, { method: string; label: string; preview?: { summary?: string; body?: string } }>;
};
export const EMPTY_MANIFEST: Manifest = { shortcuts: [], actions: {} };

export type PageContext = { ruleType: string; inputData?: string; inputDataSchema?: string; outputSchema?: unknown; mappingTemplate?: string };
export type Confirmation = { fromType: string; toType: string; current: string; proposed: string };

const RULE_NAME: Record<string, "python" | "jinja"> = {
  [DataMappingRuleType.Python]: "python",
  [DataMappingRuleType.Jinja]: "jinja",
};
const RULE_TYPE: Record<string, DataMappingRuleType> = {
  python: DataMappingRuleType.Python,
  jinja: DataMappingRuleType.Jinja,
};

// shortcut: Chinese strings live here, outside the i18n files, because this is test-only; move them into intl before it ships.
export const mappingManifest = (ruleType: string | undefined): Manifest => ({
  shortcuts:
    ruleType && RULE_NAME[ruleType]
      ? [
          { id: "mapping.generate", label: "生成映射" },
          { id: "mapping.revise", label: "修改当前映射" },
        ]
      : [],
  actions: { ProposeMapping: { method: "mapping.apply", label: "应用到映射", preview: { summary: "summary", body: "content" } } },
});

const section = (title: string, lang: string, body: string | undefined) => (body?.trim() ? `## ${title}\n\`\`\`${lang}\n${body.trim()}\n\`\`\`` : "");

export function buildShortcutMessage(id: string, ctx: PageContext, prompt = ""): string {
  const rule = RULE_NAME[ctx.ruleType];
  if (!rule) throw new Error("先把规则类型切换到 Python 或 Jinja");
  const ask =
    id === "mapping.generate"
      ? `请根据下面页面上的数据生成一份 ${rule} 映射，并用 ProposeMapping 提交。`
      : id === "mapping.revise"
        ? `请按我的要求修改下面页面上当前的 ${rule} 映射，并用 ProposeMapping 提交完整的新版本。`
        : undefined;
  if (!ask) throw new Error(`unknown shortcut: ${id}`);
  const want = prompt.trim();
  if (id === "mapping.revise" && !want) throw new Error("请先在输入框里写下要怎么改");
  const parts = [
    `规则类型：${rule}`,
    section("输入数据 inputData", "json", ctx.inputData),
    section("输入数据结构 inputDataSchema", "json", ctx.inputDataSchema),
    section("目标输出结构 outputSchema", "json", ctx.outputSchema === undefined ? undefined : JSON.stringify(ctx.outputSchema, undefined, 2)),
    section("当前映射 mappingTemplate", rule, ctx.mappingTemplate),
  ].filter(Boolean);
  return [ask, ...(want ? ["", `我的要求：${want}`] : []), "", "<page_context>", ...parts, "</page_context>"].join("\n");
}

/** Writes a proposal into the page once the user has seen what it replaces and confirmed; `{applied: false}` when they did not. */
export async function applyMapping(
  { ruleType, content }: { ruleType: string; content: string },
  { form, confirm }: { form: Pick<FormInstance, "getFieldValue" | "setFieldsValue" | "validateFields">; confirm: (c: Confirmation) => Promise<boolean> },
): Promise<{ applied: boolean }> {
  const toType = RULE_TYPE[ruleType];
  if (!toType) throw new Error(`unsupported rule type: ${ruleType}`);
  const current = form.getFieldValue("mappingTemplate") ?? "";
  if (!(await confirm({ fromType: form.getFieldValue("ruleType"), toType, current, proposed: content }))) return { applied: false };
  // `setFieldsValue` does not go through the rule type radio's own confirmation, which would clear the mapping.
  form.setFieldsValue({ ruleType: toType, mappingTemplate: content });
  await form.validateFields(["mappingTemplate"]).catch(() => undefined);
  return { applied: true };
}
```

Expected: 与测试中的字段名、返回值完全一致。

- [ ] **Step 6: 跑绿**

```bash
pnpm vitest run src/pages/ServiceAPI/components/DataMapping/components/AgentBridgeButton/agentMapping.test.ts
```

Expected: 通过。

---

## Task 8: 宿主应用——“AI 助手（测试）”按钮和接线

**Files:**

- Create: `src/pages/ServiceAPI/components/DataMapping/components/AgentBridgeButton/index.tsx`
- Modify: `src/pages/ServiceAPI/components/DataMapping/Detail.tsx:92,913-925`
- Test: `src/pages/ServiceAPI/components/DataMapping/Detail.nmapping.test.tsx`（既有，要保持通过）

**Interfaces:**

- Consumes: `connectWindow` from `@/utils/agentBridge`；`mappingManifest`、`buildShortcutMessage`、`applyMapping`、`EMPTY_MANIFEST` from `./agentMapping`；`useApiSchemaFields` from `../ApiSchemaField`；`useCreateModal` from `@/hooks`；`DiffEditor` from `@/components/app/MonacoEditor`；`getLanguage` from `@/utils`
- Produces: `AgentBridgeButton({ form }: { form: FormInstance })`，只能渲染在 `ApiSchemaFieldsProvider` 里面（`Detail.tsx:569-1623`），生产环境不渲染。

**Checks:**

- `pnpm vitest run src/pages/ServiceAPI/components/DataMapping`
- `pnpm exec tsc --noEmit`

为什么单独一个组件：`useApiSchemaFields` 读的是 `ApiSchemaFieldsProvider` 提供的 context，而 `Detail` 自己就是渲染这个 provider 的组件，直接调用拿不到。组件只在 `!readOnly` 的工具栏里渲染，所以只读页面没有桥。表单值用 `form.getFieldValue` 在调用时读，不依赖重新渲染。

- [ ] **Step 1: 实现组件**

```tsx
// .../AgentBridgeButton/index.tsx
import { useEffect, useMemo, useRef } from "react";
import { Button, Form, type FormInstance } from "@/components/antd";
import { DiffEditor } from "@/components/app/MonacoEditor";
import { useCreateModal } from "@/hooks";
import { getLanguage } from "@/utils";
import { connectWindow } from "@/utils/agentBridge";
import { useApiSchemaFields } from "../ApiSchemaField";
import { EMPTY_MANIFEST, applyMapping, buildShortcutMessage, mappingManifest, type Confirmation } from "./agentMapping";

// shortcut: a fixed address and Chinese strings outside the i18n files, because this is test-only; read the address from config and use intl before it ships.
const CHAT_URL = "http://localhost:5173/";
const CHAT_WINDOW = "lgagent-chat";

export function AgentBridgeButton({ form }: { form: FormInstance }) {
  const { data: outputSchema } = useApiSchemaFields();
  const createModal = useCreateModal();
  const ruleType = Form.useWatch("ruleType", form) as string | undefined;
  const manifest = useMemo(() => mappingManifest(ruleType), [ruleType]);
  const link = useRef<ReturnType<typeof connectWindow> | null>(null);

  const confirm = ({ fromType, toType, current, proposed }: Confirmation) =>
    new Promise<boolean>((resolve) => {
      createModal({
        width: 1000,
        title: "应用 AI 生成的映射",
        okText: "应用",
        children: (
          <>
            {fromType !== toType && <p>规则类型将从 {fromType} 切换为 {toType}，现有映射会被替换。</p>}
            <DiffEditor height={500} originalLanguage={getLanguage(toType)} modifiedLanguage={getLanguage(toType)} original={current} value={proposed} options={{ readOnly: true }} />
          </>
        ),
        onOk: async () => resolve(true),
        onCancel: () => resolve(false),
      });
    });

  const handlers = {
    "manifest.get": () => manifest,
    "shortcut.resolve": ({ id, prompt }: { id: string; prompt?: string }) => ({
      text: buildShortcutMessage(
        id,
        {
          ruleType: form.getFieldValue("ruleType"),
          inputData: form.getFieldValue("inputData"),
          inputDataSchema: form.getFieldValue("inputDataSchema"),
          outputSchema,
          mappingTemplate: form.getFieldValue("mappingTemplate"),
        },
        prompt,
      ),
    }),
    "mapping.apply": (input: { ruleType?: string; rule_type?: string; content: string }) => applyMapping({ ruleType: input.rule_type ?? input.ruleType ?? "", content: input.content }, { form, confirm }),
  };

  useEffect(() => {
    const connected = connectWindow(null);
    link.current = connected;
    return () => {
      connected.bridge.notify("manifest.changed", EMPTY_MANIFEST);
      connected.dispose();
      link.current = null;
    };
  }, []);
  useEffect(() => link.current?.bridge.setHandlers(handlers));
  useEffect(() => link.current?.bridge.notify("manifest.changed", manifest), [manifest]);

  if (process.env.NODE_ENV === "production") return null;
  return (
    <Button className="no-padding-button" type="link" onClick={() => link.current?.setPeer(window.open(CHAT_URL, CHAT_WINDOW))}>
      AI 助手（测试）
    </Button>
  );
}
```

注意：`ProposeMapping` 的入参字段是 `rule_type`，所以 `mapping.apply` 同时接受 `rule_type` 和 `ruleType`；`window.open` 不能带 `noopener`，聊天才拿得到 `window.opener`。

- [ ] **Step 2: 接进 `Detail.tsx`**

```tsx
import { AgentBridgeButton } from "./components/AgentBridgeButton";
// the Mapping toolbar, next to Format and TargetFields (Detail.tsx:914-925)
                              <Space>
                                <Button className="no-padding-button" type="link" icon={<AlignLeftOutlined />} onClick={() => mappingEditorRef.current?.format()}>
                                  {intl.get("Format")}
                                </Button>
                                <AgentBridgeButton form={form} />
                                <TargetFields />
                              </Space>
```

- [ ] **Step 3: 跑既有测试和类型检查**

```bash
pnpm vitest run src/pages/ServiceAPI/components/DataMapping
pnpm exec tsc --noEmit
```

Expected: 原有测试全部保持通过。`Detail.nmapping.test.tsx` 里的 `@/components/app/MonacoEditor` 的 mock 没有导出 `DiffEditor`：它只在点“应用”时才被用到，渲染时不会访问；如果该测试因此报错，在 mock 里补一个 `DiffEditor: () => <div />`。`tsc` 在触及的文件上无新增错误。

- [ ] **Step 4: 为什么这一步没有自动化的组件测试**

`AgentBridgeButton` 的逻辑都在 `agentMapping.ts`（Task 7 已有单测）和 `agentBridge.ts`（Task 3 已有单测）里；剩下的是 `window.open`、真实的 Monaco 差异弹窗和 antd 的 `createModal`，这些在 jsdom 里只能靠大量 mock 证明 mock 本身，没有价值，放到 Task 9 的真实浏览器验证里。

---

## Task 9: 全量检查与真实联调

**Files:** 无新增；只验证。

**Checks:**

- `uv run --no-sync pytest -q`（后台运行）
- `cd playground; pnpm typecheck; pnpm test`
- `cd C:\Users\daneding\projects\standard-api-frontend; pnpm vitest run src/utils src/pages/ServiceAPI; pnpm exec tsc --noEmit`

- [ ] **Step 1: 本仓库全量检查**

```bash
uv run --no-sync pytest -q
cd playground; pnpm typecheck; pnpm test
```

Expected: 后端只有基线的 13 个已知失败（`Unknown tool: add`），没有新增；`pnpm typecheck` 无错误；`pnpm test` 全部通过（比基线 103 多出本计划新增的用例）。

- [ ] **Step 2: 宿主应用检查**

```bash
cd C:\Users\daneding\projects\standard-api-frontend
pnpm vitest run src/utils src/pages/ServiceAPI
pnpm exec tsc --noEmit
```

Expected: 通过；`tsc` 无新增错误。

- [ ] **Step 3: 通道文件仍然相同**

```powershell
(Get-FileHash C:\Users\daneding\projects\langgraph-poc\playground\src\core\agentBridge.ts).Hash -eq (Get-FileHash C:\Users\daneding\projects\standard-api-frontend\src\utils\agentBridge.ts).Hash
```

Expected: `True`。

- [ ] **Step 4: 真实联调（用户和我一起，用真实模型和宿主应用）**

不做自动化浏览器脚本的原因：需要两个不同的源、真实模型、以及宿主应用的登录和后端，脚本只能证明 mock。按清单手工验证：

1. 把 `examples/skills/standardization-mapping/` 复制到 `agent-data/global/skills/`；`uv run lgagent serve`；`cd playground; pnpm dev`（5173）；`cd standard-api-frontend; pnpm start`（9051）。
2. 打开映射详情页，选 Python，输入 mock 数据。工具栏出现“AI 助手（测试）”，点它：新标签页打开聊天，**输入框上方出现 2 个快捷方式（“生成映射”“修改当前映射”）**，都是未选中状态。
3. 点“生成映射”使它高亮，输入框里写“只映射订单相关字段”，点发送：消息出现在聊天里（先是指令和“我的要求：…”，后面是 `<page_context>`），快捷方式的高亮取消，模型调用 `ProposeMapping`，聊天出现带“应用到映射”按钮的卡片。再试一次“生成映射”并让输入框留空：也能发送。
4. 点“应用到映射”：宿主页面弹出差异对比；点“应用”后 Mapping 编辑器被填入，卡片显示“已应用”，Run 按钮的校验提示“先 Run”重新出现（`isRun` 被复位）。
5. 再生成一次，在弹窗里点取消：编辑器不变，卡片显示“未应用”。
6. 把规则类型切到 Jinja 再应用一份 Python 提案：弹窗里有“规则类型将从…切换为…”，确认后类型和内容一起变。
7. 刷新宿主页面，回到聊天标签页（获得焦点）：快捷方式回来；切到别的页面再回来，快捷方式消失。
8. 选中“修改当前映射”，输入框留空就发送：聊天顶部提示“请先在输入框里写下要怎么改”，消息不发出，快捷方式仍然选中。再写上“把 clientId 也映射上”发送：模型基于页面此刻最新的映射和输入回答。在页面编辑器里手改几个字，再选中“修改当前映射”发送：模型看到的是改过的内容。没选快捷方式时直接发消息：发出去的就是输入的原文，不带任何页面数据。
9. 稳定性：用真实输入至少生成 3 次，记录模型输出的长脚本作为 `ProposeMapping` 参数时有没有出现 JSON 无效、被服务端语法检查拒绝的情况，以及重试后能否恢复。结果写进提交说明，决定是否需要“代码块”退路。
10. 子应用模式：宿主应用以 `start:dev:subapp` 方式运行时，`window.open` 和消息是否照常工作。

Expected: 以上 10 项全部符合；任何一项不符合，先记下现象，不要边做边改。

- [ ] **Step 5: 提交（等用户批准后）**

本仓库：`git add -u`，再显式 `git add` 新文件（`src/lgagent/mapping.py`、`tests/test_mapping.py`、`tests/test_example_skills.py`、`examples/`、`playground/src/core/{agentBridge,host}*.ts`、`playground/src/useHost.ts`、`playground/src/components/{ApplyCard,Composer}*.tsx`、`docs/host-bridge.md`、`docs/adr/0004-*.md`、`.scratch/mapping-apply/`）。

宿主应用：在 `feature/OSC-7951` 上单独提交，提交前先问用户这条分支是不是该放这些改动。

Expected: 提交说明用英文祈使句，例如 `Let the host page register shortcuts and apply Agent proposals`。

---

## 自查记录

- 决定覆盖：并存（约束 1，Task 8 不动 `AiMappingButton`）、选中快捷方式加 prompt 一起发送（约束 4，Task 5、7）、`window.open` + `postMessage`、不校验 origin/source（Task 3，约束 2）、Python + Jinja（Task 1、2、7）、不脱敏（Task 7 不截断）、差异对比后应用（Task 7、8）、规则类型切换（Task 7 的 `applyMapping` 一起写入）、不自己运行（约束 6）、只做测试阶段（约束 2、9）、Skill 先写薄（Task 2）、信封 `v` 和未知方法（Task 3）、发送方式可替换（Task 3 的 `createBridge(send)`）、卡片预览声明（Task 4、6）。
- 与之前对话不同的一处：聊天不认识工具名，所以宿主页面没连上时，历史里的提案**没有**灰色的“当前页面不能应用”按钮，只是普通工具调用（见 ADR 0004 的 Consequences）。
- “手输消息要不要带页面内容”：不自动带。用户选中快捷方式并发送时，页面把快捷方式的指令、用户的要求和页面此刻的数据拼成一条消息；没选快捷方式就只发用户的原文。选中是一次性的（发送成功后取消，失败保持）。
- 名字和签名在各任务间一致：`createBridge`、`connectWindow`、`Manifest`、`ActionDecl`、`hostActions`、`onApply`、`mapping.apply`、`shortcut.resolve`、`manifest.get`、`manifest.changed`、`ProposeMapping`、`rule_type`。
