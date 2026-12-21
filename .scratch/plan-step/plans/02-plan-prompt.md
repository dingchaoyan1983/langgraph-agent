# 02: 让计划更稳定地出现

**Goal:** 多步骤任务都要列计划，而不是由模型随意判成“简单”而漏掉。

**Architecture:** 只改顶层 Agent 的系统提示词 `AGENT_PROMPT`，不加图节点、不强制工具调用。先观察漏列率，仍不够再考虑“每个 Run 先判断是否要列计划”的必经节点（本计划不做）。

**Tech Stack:** Python、pytest。

**Spec:** `CONTEXT.md` 术语「计划」（本次对话已确认并更新）。

**Ticket:** 无，来自对话“现在任务计划不是每次都有”。

**Global Constraints:**

- 多步骤任务都应列计划，简单问题不列。
- 任务变了就重列，没变就更新同一份。
- 每完成一步就调用 `UpdatePlan` 更新状态，结束前不留“待办”或“进行中”。
- 只有顶层 Agent 能列，Subagent 保持现状。
- 不改工具、图结构、前端。

**Checks:** `uv run pytest tests/test_plan.py tests/test_users.py`

## Task 1: 改写提示词

**Files:**

- Modify: `src/lgagent/graph.py:41`
- Test: `tests/test_plan.py`

**Interfaces:**

- Consumes: `AGENT_PROMPT` from `lgagent.graph`
- Produces: 同一个常量，第 41 行的文字改变，名字不变。

**Checks:**

- `uv run pytest tests/test_plan.py tests/test_users.py`
- `uv run pytest`

- [ ] **Step 1: 写失败的测试**

追加到 `tests/test_plan.py`：

```python
from lgagent.graph import AGENT_PROMPT


def test_the_prompt_asks_for_a_plan_on_every_multi_step_task():
    assert "UpdatePlan" in AGENT_PROMPT
    assert "any task with more than one step" in AGENT_PROMPT
    assert "mark each step completed as soon as it is done" in AGENT_PROMPT
```

Expected: 新用例失败，因为提示词里还没有这两句话。

- [ ] **Step 2: 跑测试确认红**

```bash
uv run pytest tests/test_plan.py
```

Expected: `test_the_prompt_asks_for_a_plan_on_every_multi_step_task` 失败。

- [ ] **Step 3: 改提示词**

把 `src/lgagent/graph.py` 第 41 行：

```python
    "For a complex task with several steps, write the steps with UpdatePlan and keep it current as you work; do not use it for simple questions.\n"
```

替换为：

```python
    "For any task with more than one step, call UpdatePlan before you start, even if it looks easy. "
    "Skip it only for a plain question you can answer directly. "
    "Update it as you work: mark each step completed as soon as it is done, and leave no step pending or in_progress when you finish. "
    "If the task changes, write a new plan; otherwise keep updating the same one.\n"
```

Expected: 提示词包含新文字，其余行不变。

- [ ] **Step 4: 跑测试和全量**

```bash
uv run pytest tests/test_plan.py tests/test_users.py
uv run pytest
```

Expected: 全部通过。

## 事后观察（不属于本计划代码）

上线后翻历史 Session，数“多步骤任务里没有 `UpdatePlan` 调用”的比例。仍明显偏高再另开计划做必经节点。
