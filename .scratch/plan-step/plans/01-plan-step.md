# 01: Agent 的计划步骤

**Goal:** 让顶层 Agent 在复杂任务里用一个内置工具 `UpdatePlan` 列出并更新步骤清单，聊天里以勾选清单显示。

**Architecture:** 新增内置工具 `UpdatePlan`（和 `ProposeContent` 一样放进 `TOOLS`，`StructuredTool`）。每次调用传入完整步骤列表，服务端校验后原样回一句确认；计划就是这条工具调用消息，已有的持久化与流式事件无需改动。前端在 `ToolCard` 里对该工具名渲染勾选清单。Subagent 的绑定列表里过滤掉它。提示词里写明何时使用。

**Tech Stack:** Python / LangChain tools / pydantic / pytest；React / vitest。

**Spec:** `CONTEXT.md` 术语「计划」（本次对话已确认）。

**Ticket:** 无（对话中确认的需求）。

**Global Constraints:**
- 是否列计划由模型判断，不强制，不暂停 Run，不需要用户批准。
- 每次调用整份覆盖；步骤状态只有 `pending` / `in_progress` / `completed`；同时最多一个 `in_progress`，超过则工具报错让模型重试。
- 只有顶层 Agent 能用，Subagent 不能。
- 计划随工具调用消息留在 Session，不新增存储。
- 界面上每次调用显示它自己那一刻的清单（older 调用是历史快照，不特殊处理）。

**Checks:**
- `uv run pytest tests/test_plan.py tests/test_users.py`
- `cd playground; npm run typecheck; npx vitest run src/components/Transcript.test.tsx`

## Task 1: `UpdatePlan` 工具（后端）

**Files:**
- Create: `src/lgagent/plan.py`
- Modify: `src/lgagent/tools.py:9-12`
- Modify: `tests/test_users.py:51`
- Test: `tests/test_plan.py`

**Interfaces:**
- Produces: `update_plan: StructuredTool`（名字 `UpdatePlan`），`PLAN_TOOL = "UpdatePlan"`，`PlanStep`，`UpdatePlan` 参数模型。
- Produces: `TOOLS = [propose_content, update_plan]`。

**Checks:**
- `uv run pytest tests/test_plan.py tests/test_users.py`

- [ ] **Step 1: 写失败的测试**

```python
from lgagent.plan import UPDATED
from lgagent.tools import TOOLS, Toolset, call_tool


async def plan(*steps):
    args = {"steps": [{"content": c, "status": s} for c, s in steps]}
    return await call_tool(Toolset(TOOLS), {"id": "c1", "name": "UpdatePlan", "args": args})


async def test_a_plan_is_accepted():
    message = await plan(("read code", "completed"), ("write fix", "in_progress"), ("run tests", "pending"))
    assert (message.status, message.content) == ("success", UPDATED)


async def test_two_steps_in_progress_is_told_to_the_model():
    message = await plan(("a", "in_progress"), ("b", "in_progress"))
    assert message.status == "error" and "one step" in message.content


async def test_an_empty_plan_or_blank_step_is_rejected():
    assert (await plan()).status == "error"
    assert (await plan(("  ", "pending"))).status == "error"
```

并把 `tests/test_users.py:51` 的期望改为 `{"AskForm", "Task", "ProposeContent", "UpdatePlan"}`。

Expected: 新用例因 `lgagent.plan` 不存在而失败。

- [ ] **Step 2: 运行**

```bash
uv run pytest tests/test_plan.py tests/test_users.py
```

Expected: red（ImportError / 工具集断言不符）。

- [ ] **Step 3: 实现**

`src/lgagent/plan.py`:

```python
from typing import Literal

from langchain_core.tools import StructuredTool
from pydantic import BaseModel, Field

PLAN_TOOL = "UpdatePlan"
UPDATED = "Plan updated and shown to the user."


class PlanStep(BaseModel):
    content: str = Field(min_length=1, pattern=r"\S", description="What this step does, one short sentence")
    status: Literal["pending", "in_progress", "completed"]


class UpdatePlan(BaseModel):
    """Write or update the step list of a complex task so the user can follow your progress. Send the complete list every time, not only the changed steps.
    Mark exactly one step in_progress while you work on it and completed as soon as it is done. Skip it for simple questions and one-step tasks."""

    steps: list[PlanStep] = Field(min_length=1, max_length=30)


def _update(steps: list[PlanStep]) -> str:
    if sum(s.status == "in_progress" for s in steps) > 1:
        raise ValueError("Only one step may be in_progress at a time.")
    return UPDATED


update_plan = StructuredTool.from_function(func=_update, name=PLAN_TOOL, description=UpdatePlan.__doc__, args_schema=UpdatePlan)
```

`src/lgagent/tools.py`:

```python
from .plan import update_plan
from .review import propose_content

TOOLS = [propose_content, update_plan]
```

Expected: 实现满足新行为，不影响其他工具。

- [ ] **Step 4: 运行**

```bash
uv run pytest tests/test_plan.py tests/test_users.py
```

Expected: 通过。

## Task 2: Subagent 看不到它，提示词说明用法

**Files:**
- Modify: `src/lgagent/subagent.py:23`
- Modify: `src/lgagent/graph.py:36-44`（`AGENT_PROMPT`）
- Test: `tests/test_plan.py`

**Interfaces:**
- Consumes: `PLAN_TOOL` from `src/lgagent/plan.py`。

**Checks:**
- `uv run pytest tests/test_plan.py tests/test_engine.py tests/test_tool_kinds.py`

- [ ] **Step 1: 写失败的测试**

参考 `tests/test_tool_kinds.py:171` 附近的 Subagent 测试写法（`FakeModel` 记录 `bound`）：

```python
async def test_a_subagent_is_not_offered_the_plan_tool(db):
    from tests.fakes import FakeModel, ai, calls
    from lgagent.engine import Engine

    def respond(messages):
        if messages[0].content.startswith("You are a subagent"):
            return ai("done")
        return ai("ok") if any(m.type == "tool" for m in messages) else calls(("t1", "Task", {"description": "d", "prompt": "p"}))

    model = FakeModel(respond=respond)
    async with Engine.open(db, model) as engine:
        async for _ in engine.send("s1", "go", user_id="u"):
            pass
    assert "UpdatePlan" in model.bound[0]
    assert all("UpdatePlan" not in b for b in model.bound[1:2])
```

（落地时按 `tests/fakes.py` 与 `tests/test_tool_kinds.py` 里实际的 `drain` / `FakeModel` 用法对齐名字；断言不变：第一次绑定含 `UpdatePlan`，Subagent 那次不含。）

Expected: Subagent 那次绑定仍含 `UpdatePlan`，断言失败。

- [ ] **Step 2: 运行**

```bash
uv run pytest tests/test_plan.py
```

Expected: red。

- [ ] **Step 3: 实现**

`src/lgagent/subagent.py`:

```python
from .plan import PLAN_TOOL
...
        bound = model.bind_tools([t for t in config["configurable"]["toolset"].tools if t.name != PLAN_TOOL])
```

`src/lgagent/graph.py` 的 `AGENT_PROMPT` 在 `Use Task ...` 之前加入：

```python
    "For a complex task with several steps, write the steps with UpdatePlan and keep it current as you work; do not use it for simple questions.\n"
```

Expected: Subagent 不再看到该工具；主 Agent 提示词包含用法。

- [ ] **Step 4: 运行**

```bash
uv run pytest tests/test_plan.py tests/test_engine.py tests/test_tool_kinds.py
```

Expected: 通过。

## Task 3: 聊天里显示勾选清单（前端）

**Files:**
- Modify: `playground/src/components/Transcript.tsx:88-125`
- Modify: `playground/src/core/host.ts`（旁边加 `PLAN_TOOL`，或直接在 Transcript 内常量）
- Test: `playground/src/components/Transcript.test.tsx`

**Interfaces:**
- Consumes: 工具调用 `call.name === "UpdatePlan"`，`call.args.steps: {content: string; status: "pending"|"in_progress"|"completed"}[]`。

**Checks:**
- `cd playground; npm run typecheck`
- `cd playground; npx vitest run src/components/Transcript.test.tsx`

- [ ] **Step 1: 写失败的测试**（追加到 `Transcript.test.tsx`，复用 `proposal` 辅助函数）

```tsx
it("shows the plan as a checklist with each step's state", () => {
  const steps = [
    { content: "read code", status: "completed" },
    { content: "write fix", status: "in_progress" },
    { content: "run tests", status: "pending" },
  ];
  const { getByText } = render(<Transcript turns={[proposal("done", { steps }, "UpdatePlan")]} running={false} actions={actions} />);
  expect(getByText("read code").closest("li")?.getAttribute("data-status")).toBe("completed");
  expect(getByText("write fix").closest("li")?.getAttribute("data-status")).toBe("in_progress");
  expect(getByText("run tests").closest("li")?.getAttribute("data-status")).toBe("pending");
});
```

Expected: 找不到清单项而失败。

- [ ] **Step 2: 运行**

```bash
cd playground; npx vitest run src/components/Transcript.test.tsx
```

Expected: red。

- [ ] **Step 3: 实现**

在 `ToolCard` 里，`<details>` 之后、`REVIEW_TOOL` 判断旁加入（清单在 `details` 之外，折叠时也可见）：

```tsx
const steps = call.name === "UpdatePlan" && Array.isArray(call.args.steps) ? (call.args.steps as { content: string; status: string }[]) : null;
...
{steps && (
  <ul className="plan">
    {steps.map((s, i) => (
      <li key={i} data-status={s.status}>
        {s.status === "completed" ? "☑" : s.status === "in_progress" ? "▶" : "☐"} {s.content}
      </li>
    ))}
  </ul>
)}
```

在样式文件里给 `.plan` 加最小样式（无列表圆点；`[data-status="completed"]` 文字置灰加删除线）。

Expected: 清单按状态显示。

- [ ] **Step 4: 运行**

```bash
cd playground; npm run typecheck
cd playground; npx vitest run src/components/Transcript.test.tsx
```

Expected: 通过。

浏览器验证：跳过。这是纯组件渲染，已由组件测试覆盖，没有路由、布局或前后端联动逻辑。

## Task 4: 全量检查

**Files:** 无新增。

**Checks:**
- `uv run pytest`
- `cd playground; npm run typecheck; npm test`

- [ ] **Step 1: 全量运行**

```bash
uv run pytest
cd playground; npm run typecheck; npm test
```

Expected: 全部通过；若有测试因工具集多了 `UpdatePlan` 而失败（如其他断言工具列表的用例），按新增的工具名更新期望。
