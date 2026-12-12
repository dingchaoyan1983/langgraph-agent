# 02: 通用评审工具 `ProposeContent`

**Goal:** 把只服务映射的 `ProposeMapping(rule_type, content, summary)` 换成通用的 `ProposeContent(content_type, content)`：聊天总是把它画成评审卡片，页面声明接收哪些内容类型才出现“应用”按钮，映射页继续经差异对比确认后写入。

**Architecture:**

```
别的工具产出内容 ──▶ 模型按 Skill 的要求，逐字调用 ProposeContent(content_type, content)
                       │  后端：python/jinja/json 查语法，其余类型原样放行；成功返回固定文字 SHOWN
                       ▼
        聊天（认工具名 ProposeContent）：已完成的调用画 ReviewCard = 内容类型 + 内容
                       │  页面清单里 review.contentTypes 含该类型 → 才有“应用”按钮
                       ▼ 点“应用”
        聊天调用 review.method，参数 { content_type, content }
                       ▼
        宿主页面（映射页：mapping.apply）：差异对比确认 → 写入 ruleType 与 mappingTemplate → { applied }
```

Agent 不接触外部系统和凭据；“应用之后做什么”由页面的方法决定。通道的信封和其余方法（`manifest.get`、`manifest.changed`、`shortcut.resolve`）不变，两个仓库的 `agentBridge.ts` 不用改。

**Tech Stack:** Python（LangChain `StructuredTool`、pydantic、jinja2、pytest）；React + vitest（playground）；React + antd + vitest（宿主仓库 `standard-api-frontend`）。

**Spec:** `CONTEXT.md`（**提案**、**内容类型**）、`docs/adr/0005-one-generic-review-tool-the-chat-knows-by-name.md`（修正 ADR 0004 的“聊天不认识工具名”）；起因是本次对话里的 grilling，共识已由用户确认。

**Ticket:** 无独立 ticket。

**前置条件：** 计划 01 的全部改动（本仓库与宿主仓库）已先提交，本计划在它之上改；宿主仓库分支以用户确认的为准（当前是 `feature/ai-agent-poc`）。

**Global Constraints:**

1. 工具入参只有 `content_type` 和 `content`；去掉 `summary` 与 `rule_type`。`content_type` 是小写自由字符串（`^[a-z0-9][a-z0-9._+-]*$`，≤ 50 字符），不设枚举；`content` ≤ 200000 字符。
2. 服务端只对 `python`（`ast.parse`）、`jinja`（`Environment().parse`）、`json`（`json.loads`）查语法，其余类型原样放行；任何类型都不执行内容。成功返回固定文字，不把用户的选择回传给模型。
3. 聊天认工具名 `ProposeContent`，只认“内容类型 + 内容”，不认识映射；评审卡片不依赖页面是否连上；只对 `status === "done"` 的调用画卡片。
4. “应用”按钮只在 `manifest.review.contentTypes` 含该内容类型时出现；点击调用 `review.method`，参数 `{ content_type, content }`，返回 `{ applied }`；这个调用无超时。
5. 页面清单里 `actions` 换成单项 `review?: { method, label, contentTypes }`；`contentTypes` 为空等于没有声明。聊天丢弃格式不对的条目。
6. 映射页：`contentTypes` 是 `["python", "jinja"]`，方法仍叫 `mapping.apply`；应用前必须弹差异对比，确认后写入 `ruleType` 与 `mappingTemplate`；页面对不认识的内容类型抛错。
7. 旧会话里的 `ProposeMapping` 调用只显示成普通工具调用，不迁移。模型仍不知道用户应用或放弃。
8. 不改历史文档：`docs/adr/0004-*.md`、`docs/research/`、`docs/specs/`、计划 01；不改 `agentBridge.ts`。
9. 注释用英文；带中文的文件只用 edit/write 工具改；不推送。

**Checks:**

- 后端：`uv run --no-sync pytest tests/test_review.py tests/test_users.py -q`；最后跑全量 `uv run --no-sync pytest -q`（约 4 分钟，用后台运行）。
- playground（在 `playground/` 下）：`pnpm typecheck`、`pnpm vitest run <文件>`、最后 `pnpm test`。
- 宿主仓库：`pnpm vitest run src/pages/ServiceAPI/components/DataMapping/components/AgentBridgeButton`、`pnpm vitest run src/utils src/pages/ServiceAPI`、`pnpm exec tsc --noEmit`（与 `C:\Users\daneding\AppData\Local\Temp\opencode\tsc-baseline.txt` 逐行比较，要求无新增）。

---

## Task 1: 后端工具 `ProposeContent`

**Files:**

- Create: `src/lgagent/review.py`、`tests/test_review.py`
- Modify: `src/lgagent/tools.py:9,12`、`tests/test_users.py:51`
- Delete: `src/lgagent/mapping.py`、`tests/test_mapping.py`、`examples/`（整个目录）、`tests/test_example_skills.py`

**Interfaces:**

- Consumes: `lgagent.tools.TOOLS`、`Toolset`、`call_tool`（不变）。
- Produces: `lgagent.review.propose_content: StructuredTool`（名字 `ProposeContent`），入参 `content_type: str`、`content: str`；`MAX_CONTENT_CHARS = 200_000`；`SHOWN: str`；成功返回 `SHOWN`，语法错误抛 `ValueError`（`call_tool` 把它变成给模型的错误结果）。`tools.TOOLS == [propose_content]`。

**Checks:**

- `uv run --no-sync pytest tests/test_review.py tests/test_users.py -q`

- [ ] **Step 1: 写失败的测试**

创建 `tests/test_review.py`：

```python
from lgagent.review import MAX_CONTENT_CHARS, SHOWN
from lgagent.tools import TOOLS, Toolset, call_tool


async def propose(**args):
    return await call_tool(Toolset(TOOLS), {"id": "c1", "name": "ProposeContent", "args": args})


async def test_valid_content_is_shown_not_applied():
    message = await propose(content_type="python", content="output = input")
    assert (message.status, message.content) == ("success", SHOWN)


async def test_valid_jinja_and_json_are_accepted():
    assert (await propose(content_type="jinja", content='{{ input.get("a") }}')).status == "success"
    assert (await propose(content_type="json", content='{"a": [1, 2]}')).status == "success"


async def test_a_python_syntax_error_is_told_to_the_model_with_its_line():
    message = await propose(content_type="python", content="x = 1\ndef (:")
    assert message.status == "error"
    assert "Python syntax error at line 2" in message.content


async def test_a_jinja_syntax_error_is_told_to_the_model_with_its_line():
    message = await propose(content_type="jinja", content="{{ input.get('a' }}")
    assert message.status == "error"
    assert "Jinja syntax error at line 1" in message.content


async def test_a_json_syntax_error_is_told_to_the_model_with_its_line():
    message = await propose(content_type="json", content='{"a": }')
    assert message.status == "error"
    assert "JSON syntax error at line 1" in message.content


async def test_a_type_without_a_checker_is_passed_through_unchecked():
    message = await propose(content_type="java", content="class {")
    assert message.status == "success"


async def test_the_content_type_must_be_lowercase():
    message = await propose(content_type="Python", content="x = 1")
    assert message.status == "error"
    assert "content_type" in message.content


async def test_oversized_content_is_refused():
    message = await propose(content_type="python", content="x" * (MAX_CONTENT_CHARS + 1))
    assert message.status == "error"
```

Expected: 文件存在，但 `lgagent.review` 还不存在。

- [ ] **Step 2: 运行，确认红**

```powershell
uv run --no-sync pytest tests/test_review.py -q
```

Expected: 收集阶段失败，`ModuleNotFoundError: No module named 'lgagent.review'`。

- [ ] **Step 3: 写实现**

创建 `src/lgagent/review.py`：

```python
import ast
import json

from jinja2 import Environment, TemplateSyntaxError
from langchain_core.tools import StructuredTool
from pydantic import BaseModel, Field

MAX_CONTENT_CHARS = 200_000
SHOWN = "Shown to the user for review. Nothing is changed until they accept it."


class ProposeContent(BaseModel):
    """Submit finished content for the user to review before it goes anywhere. It changes nothing by itself: the user decides whether to apply it.
    Use it for content the user should look over, including what other tools or a Skill produced. Send it verbatim and complete, never a fragment.
    Submit one proposal per reply."""

    content_type: str = Field(
        min_length=1,
        max_length=50,
        pattern=r"^[a-z0-9][a-z0-9._+-]*$",
        description="The format of the content, lowercase, for example python, jinja, json, java",
    )
    content: str = Field(max_length=MAX_CONTENT_CHARS, description="The complete content, exactly as it should be applied")


def check_syntax(content_type: str, content: str) -> None:
    """Raise a ValueError the model can read when the content does not even parse. Nothing is run; types without a checker pass."""
    if content_type == "python":
        try:
            ast.parse(content)
        except SyntaxError as err:
            raise ValueError(f"Python syntax error at line {err.lineno}: {err.msg}") from None
    elif content_type == "jinja":
        try:
            Environment().parse(content)
        except TemplateSyntaxError as err:
            raise ValueError(f"Jinja syntax error at line {err.lineno}: {err.message}") from None
    elif content_type == "json":
        try:
            json.loads(content)
        except json.JSONDecodeError as err:
            raise ValueError(f"JSON syntax error at line {err.lineno}: {err.msg}") from None


def _propose(content_type: str, content: str) -> str:
    check_syntax(content_type, content)
    return SHOWN


propose_content = StructuredTool.from_function(func=_propose, name="ProposeContent", description=ProposeContent.__doc__, args_schema=ProposeContent)
```

在 `src/lgagent/tools.py` 里：把第 9 行 `from .mapping import propose_mapping` 改成 `from .review import propose_content`；把第 12 行 `TOOLS = [propose_mapping]` 改成 `TOOLS = [propose_content]`。

在 `tests/test_users.py` 第 51 行，把 `{"AskForm", "Task", "ProposeMapping"}` 改成 `{"AskForm", "Task", "ProposeContent"}`。

删除旧文件：

```powershell
Remove-Item src\lgagent\mapping.py, tests\test_mapping.py, tests\test_example_skills.py
Remove-Item examples -Recurse
```

Expected: 实现不改变 `call_tool` 和 `Toolset` 的任何行为。

- [ ] **Step 3b: 确认没有遗留引用**

```powershell
rg -n "lgagent.mapping|MAX_MAPPING_CHARS|propose_mapping|examples/skills" src tests
```

Expected: 无输出。

- [ ] **Step 4: 运行，确认绿**

```powershell
uv run --no-sync pytest tests/test_review.py tests/test_users.py -q
```

Expected: 全部通过（`test_review.py` 8 个用例，`test_users.py` 19 个）。

---

## Task 2: 聊天一侧：清单 `review`、评审卡片、接线

这一任务在最后一步前 `pnpm typecheck` 会因为 `Transcript.tsx` 仍引用旧类型而失败，所以只在 Step 9 跑类型检查。

**Files:**

- Modify: `playground/src/core/host.ts`、`playground/src/core/host.test.ts`、`playground/src/components/Transcript.tsx:5,7,66-68,94,120`、`playground/src/components/Transcript.test.tsx`、`playground/src/components/Conversation.tsx:173`、`docs/host-bridge.md`
- Create: `playground/src/components/ReviewCard.tsx`、`playground/src/components/ReviewCard.test.tsx`
- Delete: `playground/src/components/ApplyCard.tsx`、`playground/src/components/ApplyCard.test.tsx`

**Interfaces:**

- Consumes: `Host.manifest`、`useHost()`（不变）；`ToolCall.args: Record<string, unknown>`、`call.name`、`call.status`（不变）。
- Produces（`core/host.ts`）：
  - `type Review = { method: string; label: string; contentTypes: string[] }`
  - `type Manifest = { shortcuts: Shortcut[]; review?: Review }`
  - `const REVIEW_TOOL = "ProposeContent"`
  - `EMPTY: Manifest = { shortcuts: [] }`；`parseManifest(raw: unknown): Manifest`
- Produces（`ReviewCard.tsx`）：`ReviewCard({ contentType: string; content: string; review?: Review; onApply: (method: string, input: Record<string, unknown>) => Promise<boolean> })`
- Produces（`Transcript.tsx`）：`Actions` 里 `hostActions` 换成 `review?: Review`，`onApply` 不变。

**Checks:**

- `cd playground; pnpm typecheck`
- `pnpm vitest run src/core/host.test.ts src/components/ReviewCard.test.tsx src/components/Transcript.test.tsx`

- [ ] **Step 1: 写清单的失败测试**

用 write 工具整体替换 `playground/src/core/host.test.ts`：

```ts
import { expect, it } from "vitest";
import { EMPTY, NO_HOST, parseManifest } from "./host.ts";

it("keeps what the page declared", () => {
  const raw = {
    shortcuts: [{ id: "a", label: "A" }],
    review: { method: "mapping.apply", label: "应用", contentTypes: ["python", "jinja"] },
  };
  expect(parseManifest(raw)).toEqual(raw);
});

it("drops what is malformed and does not trust the shape", () => {
  const raw = {
    shortcuts: [{ id: "a", label: "A" }, { id: "", label: "x" }, { id: "b" }, "c", null],
    review: { method: "m", label: "L", contentTypes: ["python", "", 3] },
  };
  expect(parseManifest(raw)).toEqual({ shortcuts: [{ id: "a", label: "A" }], review: { method: "m", label: "L", contentTypes: ["python"] } });
});

it("declares no review without a method, a label or a content type", () => {
  const reviews = [{ label: "L", contentTypes: ["python"] }, { method: "m", contentTypes: ["python"] }, { method: "m", label: "L", contentTypes: [] }, "x"];
  for (const review of reviews) expect(parseManifest({ shortcuts: [], review })).toEqual({ shortcuts: [] });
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

- [ ] **Step 2: 运行，确认红**

```powershell
cd playground; pnpm vitest run src/core/host.test.ts
```

Expected: 前两个用例失败（旧实现返回 `actions` 而没有 `review`）。

- [ ] **Step 3: 改 `host.ts`**

用 write 工具整体替换 `playground/src/core/host.ts`：

```ts
export type Shortcut = { id: string; label: string };
export type Review = { method: string; label: string; contentTypes: string[] };
export type Manifest = { shortcuts: Shortcut[]; review?: Review };
export type Host = { manifest: Manifest; call: (method: string, payload?: unknown, timeoutMs?: number) => Promise<unknown> };

/** The Agent's tool for content the user should review; the chat shows its finished calls as a review card. */
export const REVIEW_TOOL = "ProposeContent";

export const EMPTY: Manifest = { shortcuts: [] };
export const NO_HOST: Host = { manifest: EMPTY, call: () => Promise.reject(new Error("no host page is connected")) };

const isText = (x: unknown): x is string => typeof x === "string" && x !== "";
const isRecord = (x: unknown): x is Record<string, unknown> => typeof x === "object" && x !== null && !Array.isArray(x);

/** What the host page said it can do, with whatever is malformed left out: the page is somebody else's code. */
export function parseManifest(raw: unknown): Manifest {
  if (!isRecord(raw)) return EMPTY;
  const shortcuts = (Array.isArray(raw.shortcuts) ? raw.shortcuts : []).flatMap((s): Shortcut[] => (isRecord(s) && isText(s.id) && isText(s.label) ? [{ id: s.id, label: s.label }] : []));
  const r = raw.review;
  const contentTypes = isRecord(r) && Array.isArray(r.contentTypes) ? r.contentTypes.filter(isText) : [];
  if (!isRecord(r) || !isText(r.method) || !isText(r.label) || contentTypes.length === 0) return { shortcuts };
  return { shortcuts, review: { method: r.method, label: r.label, contentTypes } };
}
```

- [ ] **Step 4: 运行，确认绿**

```powershell
pnpm vitest run src/core/host.test.ts
```

Expected: 5 个用例全过。

- [ ] **Step 5: 写评审卡片的失败测试**

创建 `playground/src/components/ReviewCard.test.tsx`（同时删除 `ApplyCard.test.tsx`）：

```tsx
// @vitest-environment jsdom
import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";
import { ReviewCard } from "./ReviewCard.tsx";

afterEach(cleanup);

const review = { method: "mapping.apply", label: "应用到映射", contentTypes: ["python", "jinja"] };
const proposal = { contentType: "python", content: "output = input" };

it("shows the content type and the content", () => {
  render(<ReviewCard {...proposal} review={review} onApply={async () => true} />);
  expect(screen.getByText("python")).toBeTruthy();
  expect(screen.getByText("output = input")).toBeTruthy();
});

it("hands the content type and the content to the page's method and says it was applied", async () => {
  const onApply = vi.fn().mockResolvedValue(true);
  render(<ReviewCard {...proposal} review={review} onApply={onApply} />);
  fireEvent.click(screen.getByRole("button", { name: "应用到映射" }));
  expect(await screen.findByText("已应用")).toBeTruthy();
  expect(onApply).toHaveBeenCalledWith("mapping.apply", { content_type: "python", content: "output = input" });
});

it("offers no button when no page is connected or the page does not take this content type", () => {
  const { rerender } = render(<ReviewCard {...proposal} onApply={async () => true} />);
  expect(screen.queryByRole("button")).toBeNull();
  rerender(<ReviewCard contentType="json" content="{}" review={review} onApply={async () => true} />);
  expect(screen.queryByRole("button")).toBeNull();
  expect(screen.getByText("{}")).toBeTruthy();
});

it("says it was not applied when the user declined on the page", async () => {
  render(<ReviewCard {...proposal} review={review} onApply={async () => false} />);
  fireEvent.click(screen.getByRole("button", { name: "应用到映射" }));
  expect(await screen.findByText("未应用")).toBeTruthy();
});

it("says why when the page could not be reached", async () => {
  render(<ReviewCard {...proposal} review={review} onApply={() => Promise.reject(new Error("no host page is connected"))} />);
  fireEvent.click(screen.getByRole("button", { name: "应用到映射" }));
  expect(await screen.findByText("失败：no host page is connected")).toBeTruthy();
});
```

```powershell
Remove-Item src\components\ApplyCard.test.tsx
pnpm vitest run src/components/ReviewCard.test.tsx
```

Expected: 失败，找不到 `./ReviewCard.tsx`。

- [ ] **Step 6: 写 `ReviewCard.tsx`**

创建 `playground/src/components/ReviewCard.tsx`，删除 `ApplyCard.tsx`（样式类 `apply-card`、`apply-body`、`apply-bar` 沿用，`styles.css` 不改）：

```tsx
import { useState } from "react";
import type { Review } from "../core/host.ts";

type Outcome = "idle" | "applying" | "applied" | "declined" | "failed";

/** A proposal for the user to review: its content type and content, and an Apply button when the host page said it takes this content type. The page asks the user before it changes anything. */
export function ReviewCard({ contentType, content, review, onApply }: { contentType: string; content: string; review?: Review; onApply: (method: string, input: Record<string, unknown>) => Promise<boolean> }) {
  const [outcome, setOutcome] = useState<Outcome>("idle");
  const [error, setError] = useState("");

  const apply = async () => {
    if (!review) return;
    setOutcome("applying");
    setError("");
    try {
      setOutcome((await onApply(review.method, { content_type: contentType, content })) ? "applied" : "declined");
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
      setOutcome("failed");
    }
  };

  return (
    <div className="apply-card">
      <p className="muted">
        <code>{contentType}</code>
      </p>
      <pre className="apply-body">{content}</pre>
      {review?.contentTypes.includes(contentType) && (
        <div className="apply-bar">
          <button type="button" className="primary" onClick={apply} disabled={outcome === "applying"}>
            {outcome === "applying" ? "等待页面确认…" : review.label}
          </button>
          {outcome === "applied" && <span className="status done">已应用</span>}
          {outcome === "declined" && <span className="muted">未应用</span>}
          {outcome === "failed" && <span className="status error">失败：{error}</span>}
        </div>
      )}
    </div>
  );
}
```

```powershell
Remove-Item src\components\ApplyCard.tsx
pnpm vitest run src/components/ReviewCard.test.tsx
```

Expected: 5 个用例全过。

- [ ] **Step 7: 写转录的失败测试**

用 write 工具整体替换 `playground/src/components/Transcript.test.tsx`（顺带修掉原来测试里被写成 `?????` 的按钮文字）：

```tsx
// @vitest-environment jsdom
import { cleanup, render } from "@testing-library/react";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import type { Turn } from "../core/transcript.ts";
import { Transcript } from "./Transcript.tsx";

const rendered = vi.hoisted(() => [] as string[]);
vi.mock("streamdown", async () => {
  const { createElement } = await import("react");
  return {
    Streamdown: ({ children }: { children: string }) => {
      rendered.push(children);
      return createElement("div", null, children);
    },
  };
});

beforeEach(() => {
  rendered.length = 0;
});
afterEach(cleanup);

const actions = { sessionId: "s1", busy: false, onReply: () => {}, onCancel: () => {}, onAuthorize: () => {}, onApply: async () => false };
const answer = (text: string): Turn => ({ type: "assistant", blocks: [{ type: "text", text }], needsAuth: [] });

it("leaves a turn alone when only a later turn changes", () => {
  const settled = answer("settled answer");
  const { rerender } = render(<Transcript turns={[settled, answer("live 1")]} running actions={actions} />);
  rerender(<Transcript turns={[settled, answer("live 2")]} running actions={actions} />);
  expect(rendered.filter((text) => text === "settled answer")).toHaveLength(1);
  expect(rendered).toContain("live 2");
});

const proposal = (status: "done" | "running", args: Record<string, unknown> = { content_type: "python", content: "output = input" }, name = "ProposeContent"): Turn => ({
  type: "assistant",
  needsAuth: [],
  blocks: [{ type: "tool", call: { id: "c1", name, args, status, result: "ok", kind: "builtin" } }],
});
const review = { method: "mapping.apply", label: "应用到映射", contentTypes: ["python", "jinja"] };

it("shows a finished proposal for review even when no host page is connected", () => {
  const { getByText, queryByRole } = render(<Transcript turns={[proposal("done")]} running={false} actions={actions} />);
  expect(getByText("output = input")).toBeTruthy();
  expect(queryByRole("button", { name: "应用到映射" })).toBeNull();
});

it("offers Apply when the host page takes the content type", () => {
  const { getByRole } = render(<Transcript turns={[proposal("done")]} running={false} actions={{ ...actions, review }} />);
  expect(getByRole("button", { name: "应用到映射" })).toBeTruthy();
});

it("offers no Apply for a content type the host page does not take", () => {
  const json = { content_type: "json", content: "{}" };
  const { getByText, queryByRole } = render(<Transcript turns={[proposal("done", json)]} running={false} actions={{ ...actions, review }} />);
  expect(getByText("{}")).toBeTruthy();
  expect(queryByRole("button", { name: "应用到映射" })).toBeNull();
});

it("shows nothing for a proposal still running, and nothing for another tool", () => {
  const { queryByText, rerender } = render(<Transcript turns={[proposal("running")]} running actions={{ ...actions, review }} />);
  expect(queryByText("output = input")).toBeNull();
  rerender(<Transcript turns={[proposal("done", undefined, "Skill")]} running={false} actions={{ ...actions, review }} />);
  expect(queryByText("output = input")).toBeNull();
});
```

```powershell
pnpm vitest run src/components/Transcript.test.tsx
```

Expected: 失败（`Transcript` 还不认 `ProposeContent`，也不认 `review`）。

- [ ] **Step 8: 改 `Transcript.tsx` 和 `Conversation.tsx`**

在 `playground/src/components/Transcript.tsx` 里做四处替换：

```tsx
// line 5
import { REVIEW_TOOL, type Review } from "../core/host.ts";
// line 7
import { ReviewCard } from "./ReviewCard.tsx";
```

`Actions` 里把这两行：

```tsx
  /** Tools whose finished calls the host page can apply, by tool name. */
  hostActions: Record<string, ActionDecl>;
```

换成：

```tsx
  /** What the host page applies, if it declared anything. */
  review?: Review;
```

`ToolCard` 里把 `const decl = actions?.hostActions[call.name];` 换成：

```tsx
  const { content_type: type, content } = call.args;
```

最后把渲染卡片的那一行：

```tsx
      {decl && actions && call.status === "done" && <ApplyCard decl={decl} args={call.args} onApply={actions.onApply} />}
```

换成：

```tsx
      {actions && call.name === REVIEW_TOOL && call.status === "done" && typeof type === "string" && typeof content === "string" && (
        <ReviewCard contentType={type} content={content} review={actions.review} onApply={actions.onApply} />
      )}
```

在 `playground/src/components/Conversation.tsx` 第 173 行，把 `hostActions: host.manifest.actions,` 换成 `review: host.manifest.review,`。

- [ ] **Step 9: 运行测试和类型检查**

```powershell
pnpm vitest run src/core/host.test.ts src/components/ReviewCard.test.tsx src/components/Transcript.test.tsx
pnpm typecheck
rg -n "ApplyCard|hostActions|ActionDecl|manifest\.actions" src
```

Expected: 测试全过；`pnpm typecheck` 无错误；`rg` 无输出。

- [ ] **Step 10: 更新契约文档**

在 `docs/host-bridge.md` 里用 edit 工具做五处替换：

1. 第 4 行末尾的 ADR 引用，改成“决定和取舍见 `docs/adr/0004-host-page-registers-its-own-shortcuts-and-actions.md`，评审工具的部分见 `docs/adr/0005-one-generic-review-tool-the-chat-knows-by-name.md`。”
2. 方法表第 25 行，换成：`| 清单里 `review.method` 声明的应用方法（映射页是 `mapping.apply`） | 聊天 → 页面 | `{ content_type: string; content: string }`：用户点“应用”的那份提案 | `{ applied: boolean }` |`
3. `Manifest` 代码块，换成：

```ts
type Manifest = {
  shortcuts: { id: string; label: string }[];
  // the content types the page can apply; the chat shows an Apply button on a proposal of one of them
  review?: { method: string; label: string; contentTypes: string[] };
};
```

4. 紧跟其后的说明段落（`preview.summary` 那一段），换成：“聊天对每个已完成的 `ProposeContent` 调用画评审卡片（内容类型加内容），不依赖页面是否连上；只有 `review.contentTypes` 含该内容类型时才有“应用”按钮。清单里格式不对的条目被丢弃，`contentTypes` 为空等于没有声明 `review`。”
5. “已知限制”最后一条，换成“宿主页面没有连上时，评审卡片仍然显示，但没有“应用”按钮。”；“新增一个交互”三条换成：
   1. Agent：不用加工具。别的工具产出、需要用户过目的内容，由 Skill 写明用 `ProposeContent(content_type, content)` 逐字提交。
   2. 宿主页面：在 `manifest.review` 里声明 `{ method, label, contentTypes }`，写这个方法（确认界面，写入页面或同步到页面对接的外部系统，返回 `{ applied }`）；需要时登记快捷方式并实现 `shortcut.resolve`。
   3. 聊天：不用改。

Expected: 文档里不再出现 `ProposeMapping`、`actions`、`preview`。

```powershell
cd ..; rg -n "ProposeMapping|preview|actions" docs/host-bridge.md
```

Expected: 无输出。

- [ ] **Step 11: 整体检查**

```powershell
cd playground; pnpm typecheck; pnpm test
```

Expected: 无类型错误；全部测试通过。

---

## Task 3: 宿主页面（`C:\Users\daneding\projects\standard-api-frontend`）

**Files:**

- Modify: `src/pages/ServiceAPI/components/DataMapping/components/AgentBridgeButton/agentMapping.ts`、`.../agentMapping.test.ts`、`.../index.tsx`

**Interfaces:**

- Consumes: 聊天按清单调用 `review.method`，payload `{ content_type: string; content: string }`。
- Produces（`agentMapping.ts`）：
  - `type Manifest = { shortcuts: { id: string; label: string }[]; review?: { method: string; label: string; contentTypes: string[] } }`
  - `EMPTY_MANIFEST: Manifest = { shortcuts: [] }`
  - `mappingManifest(ruleType)`：`review` 始终是 `{ method: "mapping.apply", label: "应用到映射", contentTypes: ["python", "jinja"] }`，`shortcuts` 规则不变
  - `applyMapping({ contentType, content }, { form, confirm }): Promise<{ applied: boolean }>`；不认识的内容类型抛 `unsupported content type: <类型>`
  - `buildShortcutMessage` 的指令文字改为要求用 `ProposeContent` 提交

**Checks:**

- `pnpm vitest run src/pages/ServiceAPI/components/DataMapping/components/AgentBridgeButton`
- `pnpm exec tsc --noEmit`（与基线逐行比较）

- [ ] **Step 1: 改测试（红）**

用 edit 工具改 `agentMapping.test.ts`：

第 15 行 `expect(text).toContain("ProposeMapping");` 改成：

```ts
    expect(text).toContain("ProposeContent");
    expect(text).toContain("content_type");
```

`mappingManifest` 的用例（第 45–50 行）整体换成：

```ts
  it("offers shortcuts only for Python and Jinja, and always declares Python and Jinja as applicable", () => {
    expect(mappingManifest(DataMappingRuleType.Python).shortcuts.map((s) => s.id)).toEqual(["mapping.generate", "mapping.revise"]);
    expect(mappingManifest(DataMappingRuleType.Jinja).shortcuts).toHaveLength(2);
    expect(mappingManifest(DataMappingRuleType.Declarative).shortcuts).toEqual([]);
    expect(mappingManifest(undefined).review).toEqual({ method: "mapping.apply", label: "应用到映射", contentTypes: ["python", "jinja"] });
  });
```

`applyMapping` 的三处调用改参数名：`{ ruleType: "python", content: "result = input" }` → `{ contentType: "python", content: "result = input" }`；`{ ruleType: "python", content: "new" }` → `{ contentType: "python", content: "new" }`；最后一个用例换成：

```ts
  it("rejects a content type it cannot write, including names that only exist on objects", async () => {
    const form = fakeForm({});
    const deps = { form, confirm: async () => true } as unknown as Deps;
    await expect(applyMapping({ contentType: "json", content: "{}" }, deps)).rejects.toThrow("unsupported content type: json");
    await expect(applyMapping({ contentType: "constructor", content: "x" }, deps)).rejects.toThrow("unsupported content type: constructor");
  });
```

```powershell
pnpm vitest run src/pages/ServiceAPI/components/DataMapping/components/AgentBridgeButton
```

Expected: 失败（旧实现返回 `actions`，参数名也不同）。

- [ ] **Step 2: 改 `agentMapping.ts`**

用 edit 工具做四处替换：

`Manifest` 和 `EMPTY_MANIFEST`（第 4–8 行）：

```ts
export type Manifest = {
  shortcuts: { id: string; label: string }[];
  review?: { method: string; label: string; contentTypes: string[] };
};
export const EMPTY_MANIFEST: Manifest = { shortcuts: [] };
```

`mappingManifest` 里的 `actions` 一行（第 31 行）换成：

```ts
  review: { method: "mapping.apply", label: "应用到映射", contentTypes: Object.keys(RULE_TYPE) },
```

两条指令（`mapping.generate` 与 `mapping.revise` 的 `ask`）换成：

```ts
      ? `请先加载 ${SKILL} Skill，再根据下面页面上的数据生成一份 ${rule} 映射（inputType 是 ${rule}），并用 ProposeContent 提交（content_type 填 ${rule}，content 放完整的脚本）。`
      : id === "mapping.revise"
        ? `请先加载 ${SKILL} Skill，再按我的要求修改下面页面上当前的 ${rule} 映射（inputType 是 ${rule}），并用 ProposeContent 提交完整的新版本（content_type 填 ${rule}）。`
```

`applyMapping` 的签名和开头换成：

```ts
export async function applyMapping(
  { contentType, content }: { contentType: string; content: string },
  { form, confirm }: { form: Pick<FormInstance, "getFieldValue" | "setFieldsValue" | "validateFields">; confirm: (c: Confirmation) => Promise<boolean> },
): Promise<{ applied: boolean }> {
  // `hasOwnProperty`, not `Object.hasOwn`: the host's tsconfig targets es2015.
  const toType = Object.prototype.hasOwnProperty.call(RULE_TYPE, contentType) ? RULE_TYPE[contentType] : undefined;
  if (!toType) throw new Error(`unsupported content type: ${contentType}`);
```

- [ ] **Step 3: 改 `index.tsx`**

把 `"mapping.apply"` 那一行换成：

```tsx
    "mapping.apply": (input: { content_type: string; content: string }) => applyMapping({ contentType: input.content_type, content: input.content }, { form, confirm }),
```

- [ ] **Step 4: 运行测试与类型检查**

```powershell
pnpm vitest run src/pages/ServiceAPI/components/DataMapping/components/AgentBridgeButton
pnpm exec tsc --noEmit > C:\Users\daneding\AppData\Local\Temp\opencode\tsc-after.txt 2>&1
Compare-Object (Get-Content C:\Users\daneding\AppData\Local\Temp\opencode\tsc-baseline.txt) (Get-Content C:\Users\daneding\AppData\Local\Temp\opencode\tsc-after.txt)
```

Expected: 8 个测试全过（`agentMapping.test.ts`）；`Compare-Object` 无输出，说明没有新增类型错误。

---

## Task 4: Skill 与收尾检查

**Files:**

- Modify: `agent-data/global/skills/standardization-mapping-generation/SKILL.md`（被 `.gitignore` 忽略，不进提交，部署时要用户自己带上）

**Interfaces:**

- Consumes: `ProposeContent(content_type, content)`（Task 1）、页面消息里的 `inputType`（Task 3）。
- Produces: 一份只通过 `ProposeContent` 交付、不声称运行过代码、用 `AskForm` 提问的 Skill。

**Checks:**

- Skill 校验的脚本见 Step 2；最后跑全量检查。

- [ ] **Step 1: 改 Skill 的三处**

用 edit 工具，`SKILL.md` 里：

1. 第 32 行的 `call the \`question\` tool to get the mapping from the user` 改成 `call \`AskForm\` to get the mapping from the user`。
2. “## 5. Verify before delivering”这一节（含它下面的列表和最后一句“Deliver only after all checks pass.”）整体换成：

```markdown
## 5. Check before delivering

You cannot run code here. Read the script back against `outputSchema` (or the `output` sample) and check:

- Every required field of `outputSchema` is produced, with the right type.
- jinja: the rendered text would be one valid JSON document (commas, quotes, `tojson` on every value).
- python: `output` is assigned on every path and is JSON-serializable.
- When an `output` sample is given, every key in it is produced with the same value and type.

Fix anything that fails before delivering. Never claim the script was run.
```

3. “# Delivery”这一节（到“# Reference”之前）整体换成：

```markdown
# Delivery

Submit the script with `ProposeContent`, once per reply: `content_type` is `inputType` (`jinja` or `python`), `content` is the complete script, verbatim. Do not paste the script into your reply; `ProposeContent` shows it to the user, who decides whether to apply it. It changes nothing by itself: never say it was applied, tell the user to press the Apply button on the card.

If the tool reports a syntax error, fix the script and submit again.

In your reply, briefly report:

1. What the script does.
2. The result of the check in step 5.
3. Every assumption and derived rule you used.
```

- [ ] **Step 2: 确认 Skill 还能加载，并且旧说法没了**

```powershell
cd C:\Users\daneding\projects\langgraph-poc
uv run --no-sync python -c "from pathlib import Path; from lgagent.skills import load_skills; t = load_skills(Path('agent-data/global/skills'))['standardization-mapping-generation'].read(); print('ProposeContent' in t, 'AskForm' in t, '`question`' in t, 'Verify before' in t)"
```

Expected: `True True False False`。

- [ ] **Step 3: 确认没有遗留引用**

```powershell
rg -n "ProposeMapping" src tests playground/src docs --glob "!docs/adr/0004-*" --glob "!docs/research/**" --glob "!docs/specs/**"
rg -n "ProposeMapping" C:\Users\daneding\projects\standard-api-frontend\src
git diff --check
```

Expected: 前两条无输出（0004、research、specs、计划 01 里的历史提法保留）；`git diff --check` 只有 LF/CRLF 提示，无空白错误。

- [ ] **Step 4: 全量检查**

```powershell
uv run --no-sync pytest -q        # 后台运行，约 4 分钟
cd playground; pnpm typecheck; pnpm test
cd C:\Users\daneding\projects\standard-api-frontend
pnpm vitest run src/utils src/pages/ServiceAPI
pnpm exec tsc --noEmit > C:\Users\daneding\AppData\Local\Temp\opencode\tsc-after.txt 2>&1
Compare-Object (Get-Content C:\Users\daneding\AppData\Local\Temp\opencode\tsc-baseline.txt) (Get-Content C:\Users\daneding\AppData\Local\Temp\opencode\tsc-after.txt)
```

Expected: 后端全量无失败（只有既有的 skipped）；playground 无类型错误、测试全过；宿主 `vitest` 全过，`tsc` 与基线逐行相同。

- [ ] **Step 5: 真实联调（用户和我一起做）**

浏览器脚本替代不了这一步，因为它要两个不同的源、宿主登录、真实模型和 Monaco，单元测试覆盖不到。后端重启（工具名变了），`playground` 的 `pnpm dev`（5173），宿主 `pnpm start`（9051）。

1. 映射页选 Python，点“AI 助手（测试）”，聊天里出现“生成映射”“修改当前映射”。
2. 选“生成映射”，发送：聊天里出现 `Skill` 调用，随后是 `ProposeContent` 调用，下面是评审卡片，顶部是 `python`，下面是脚本，有“应用到映射”按钮。
3. 点按钮：宿主页面弹差异对比；点取消，页面不变，卡片显示“未应用”；再点一次，点“应用”，规则类型和映射写入，卡片显示“已应用”。
4. 让模型提交一份 `json`（例如“把当前输入数据整理成 JSON 给我过目”）：卡片显示 `json` 和内容，**没有**按钮。
5. 关掉宿主页面再看这条消息：卡片仍在，没有按钮。
6. 故意让模型提交带语法错误的 Python：工具调用显示错误，模型修正后再提交，卡片只出现在成功的那一次。
7. 观察模型把长脚本作为参数时是否稳定（参数被截断会看不到这次调用）。

Expected: 以上 7 项都符合；不符合的项记录下来再处理。
