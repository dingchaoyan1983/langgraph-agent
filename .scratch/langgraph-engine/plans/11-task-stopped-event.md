# 11: 中断时引擎主动发出 `task.stopped`

**Goal:** 用户中断一个 Run 时，引擎为每个还在工作的 Subagent 发一个 `task.stopped {id}` 事件，让客户端不必靠“Run 结束了且没有结果”去推断 Subagent 被停了。

**Architecture:** Subagent 是 Run 里并行的 `task` 节点，中断取消的是整个 Run 的 asyncio 任务，`task` 节点自己没有机会发“我被停了”。所以由引擎替它说：

```
graph.py task 节点  --task.started / task.finished / task.failed-->  Run 的事件流（publish）
                                                                          │
_Run.publish 顺手记录                                                     ▼
   open_tasks = 已 started、还没 finished/failed 的 Subagent id（按开始顺序）
                                                                          │
engine._drive 收到 CancelledError 且 run.interrupted 为真                  │
   └─ 对 open_tasks 里每个 id 再 publish 一个 task.stopped  ──────────────┘
   └─ 然后 finish(RunInterrupted)，流以 run.interrupted 结束
wire.py：custom 事件原样转成 {"type": "task.stopped", "data": {"id": ...}}，不用改
```

- **只在中断时发**：进程关闭（`_shutdown`）、超时、出错不发。关闭等同于进程被杀，这是“中断”术语里就规定的；超时和出错有各自的 `run.error`，这次不扩。
- **事件来自引擎，不来自 `task` 节点**：节点被取消时来不及写事件；`_Run` 已经在 `publish` 里看得到每一个 `task.*`，记一份就够，不碰 `graph.py`。
- **存档不动、历史接口不动**：`resume` 靠“没有结果的 `Task` 调用”知道要重跑什么，所以不能往存档里补结果。刷新后的客户端仍看到“没有结果的调用 + `interrupted: true`”，自己推断（页面已经这样做）。
- **所有订阅者都收到**：事件进的是 Run 的缓冲，发消息的流、中途加入的 `events` 跟随者看到的一样。

**Tech Stack:** Python 3.12、pytest + `FakeModel`（测试只用它）；页面侧 TypeScript、vitest。没有新依赖。

**Spec:** 本轮讨论：你问“上次修复只改了 playground 的状态，没有修改 agent 的代码，能不能在 agent 停止的时候……”，我答“Subagent 已经会被一并取消，缺的是引擎没有告诉客户端”，你说“引擎主动发‘Subagent 已停止’的事件”。

**Ticket:** 无。

**前置：** 工作区里有一处未提交的页面修复（`playground/` 的 `Transcript.tsx`、`transcript.ts`、`transcript.test.ts`：停止后调用显示“已停止”，`flip` 函数）。本计划的页面部分建在它上面，所以两者要一起提交，或先提交那一处。

**Global Constraints:**

- 新事件只增不改：`task.stopped` 的 `data` 只有 `id`，和其他 `task.*` 事件一致；已有事件、历史接口、存档的格式都不变。
- 一个 Subagent 最多收到一个 `task.stopped`；自己已经结束的（`task.finished` 或 `task.failed`）不发。
- `task.stopped` 在对应的 `task.started` 之后、`run.interrupted` 之前。
- 中断之后 `resume` 照常工作（它不看这个事件）。
- 旧客户端：对不认识的事件类型本来就应忽略（页面的 reducer、CLI 的 `describe` 都是按事件名通用处理）。
- 测试只用 `FakeModel`；真实模型只在最后的手工回归里用。
- 仓库约定：工作区文件是 CRLF（新文件无所谓）、不要 BOM、注释用英文、README 和 CONTEXT.md 用中文；已知限制写 `shortcut:` 注释。

**Checks:**

- `uv run pytest -q <本任务触及的测试文件>`；最后一个任务跑全量 `uv run pytest -q`（约 2 分钟）。
- `cd playground; pnpm typecheck; pnpm test; pnpm build`。

## 已确认的决定

| 议题 | 决定 |
|---|---|
| 要做什么 | 引擎在中断时主动发 Subagent 已停止的事件（你说“引擎主动发‘Subagent 已停止’的事件”） |

我自己定的、请你在审批时一并看的细节：

1. **事件名 `task.stopped`，数据只有 `{id}`。** 和 `task.finished` / `task.failed` 对齐。
2. **只在中断时发。** 超时、出错、进程关闭不发（理由见 Architecture）。超时和出错时仍会有没有结果的调用在页面上显示“运行中”，这是已知缺口，不在本计划里。
3. **只管 Subagent，不管普通工具。** 你只提了 Subagent；普通工具调用（比如慢的 MCP 工具）停止时仍靠客户端按“Run 已结束且没有结果”推断。
4. **历史接口不变。** 刷新后的客户端继续自己推断。
5. **页面继续保留自己的推断（`flip`）。** 页面对普通工具和刷新后的历史还需要它；`task.stopped` 只是让 Subagent 自己的状态和它内部没做完的调用有一个明确的来源。
6. **一处已知的小缺口，写成 `shortcut:` 注释：** 若 Subagent 的 `task.started` 已被写出、但还没被引擎读到时就中断，这个 Subagent 不会有 `task.stopped`（页面仍会靠推断显示“已停止”）。

---

## Task 1: 引擎在中断时发出 `task.stopped`

**Files:**

- Modify: `src/lgagent/events.py:5-12`
- Modify: `src/lgagent/engine.py`（`_Run` 的 `__init__` 和 `publish`、`_drive` 的 `except asyncio.CancelledError`、文件顶部的 import）
- Modify: `tests/fakes.py`（末尾加 `Staggered`、`three_subagents`）
- Test: `tests/test_interrupt.py`、`tests/test_events.py`、`tests/test_cli.py`

**Interfaces:**

- Produces: `TASK_STOPPED = "task.stopped"`（`lgagent.events`），并加入 `TASK_LIFECYCLE`；`_Run.open_tasks: dict[str, None]`；对订阅者可见的 `("custom", {"event": "task.stopped", "id": <subagent_id>})`。
- Produces（测试辅助）: `Staggered(FakeModel)`、`three_subagents() -> FakeModel`（`tests/fakes.py`）。

**Checks:**

- `uv run pytest -q tests/test_events.py tests/test_cli.py tests/test_interrupt.py`

- [ ] **Step 1: 写失败的测试**

`tests/fakes.py` 末尾追加（三个 Subagent：`t1` 的提示是 `quick` 立刻答完，`t2`、`t3` 是 `slow` 要 5 秒）：

```python
class Staggered(FakeModel):
    """A Subagent whose prompt is "slow" takes five seconds; the others answer at once."""

    async def _agenerate(self, messages, stop=None, run_manager=None, **kwargs):
        if is_subagent(messages) and messages[1].content == "slow":
            await asyncio.sleep(5)
        return self._generate(messages, stop, run_manager, **kwargs)


def three_subagents():
    def respond(messages):
        if is_subagent(messages):
            return ai("sub done")
        return calls(*[(f"t{i}", "Task", {"description": f"d{i}", "prompt": p}) for i, p in enumerate(["quick", "slow", "slow"], start=1)])

    return Staggered(respond=respond)
```

`tests/test_interrupt.py`：导入行改成

```python
from fakes import FakeModel, Staggered, ai, calls, is_subagent, three_subagents
```

并在 `test_interrupting_without_a_run_does_nothing` 之前加入：

```python
async def collect(stream):
    """What a subscriber saw before the stream ended, including when it ended with the interrupt."""
    items = []
    try:
        async for item in stream:
            items.append(item)
    except RunInterrupted:
        pass
    return items


def lifecycle(items):
    return [(c["event"], c["id"]) for m, c in items if m == "custom" and c["event"] in ("task.started", "task.finished", "task.stopped")]


async def test_interrupting_stops_the_subagents_that_are_still_working_and_says_so(db):
    async with Engine.open(db, three_subagents()) as engine:
        sender = asyncio.create_task(collect(engine.send("s1", "go", user_id=USER)))
        await asyncio.sleep(0.5)
        follower = asyncio.create_task(collect(engine.subscribe("s1", user_id=USER)))
        await asyncio.sleep(0.1)
        await engine.interrupt("s1", user_id=USER)
        for items in await asyncio.gather(sender, follower):
            events = lifecycle(items)
            assert sorted(e for e in events if e[0] == "task.stopped") == [("task.stopped", "t2"), ("task.stopped", "t3")]
            assert ("task.finished", "t1") in events and ("task.stopped", "t1") not in events
            # each stop comes after its start, and a Subagent is stopped once
            for subagent in ("t2", "t3"):
                assert events.index(("task.started", subagent)) < events.index(("task.stopped", subagent))


async def test_an_interrupt_with_no_subagent_working_publishes_no_task_event(db):
    async with Engine.open(db, slow()) as engine:
        sender = asyncio.create_task(collect(engine.send("s1", "go", user_id=USER)))
        await asyncio.sleep(0.2)
        await engine.interrupt("s1", user_id=USER)
        assert lifecycle(await sender) == []


async def test_a_resumed_run_still_finishes_what_an_interrupt_stopped(db):
    async with Engine.open(db, three_subagents()) as engine:
        sender = asyncio.create_task(collect(engine.send("s1", "go", user_id=USER)))
        await asyncio.sleep(0.5)
        await engine.interrupt("s1", user_id=USER)
        await sender
    quick = Staggered(respond=lambda m: ai("sub done") if is_subagent(m) else ai("all done"))
    async with Engine.open(db, quick) as engine:
        assert await engine.interrupted("s1", user_id=USER)
        await drain(engine.resume("s1", user_id=USER))
        assert (await engine.messages("s1", user_id=USER))[-1].text == "all done"
```

`tests/test_events.py`：把参数列表改成

```python
@pytest.mark.parametrize("event", ["task.started", "task.finished", "task.failed", "task.stopped"])
```

`tests/test_cli.py`：在 `test_describes_subagent_events_with_their_id` 的参数里，`task.finished` 那行后加

```python
        ({"event": "task.stopped", "id": "t1"}, "[task.stopped t1]"),
```

Expected: 文件能被导入（辅助函数已在 `tests/fakes.py`）。

- [ ] **Step 2: 跑测试，确认红**

```powershell
uv run pytest -q tests/test_events.py tests/test_cli.py tests/test_interrupt.py
```

Expected: `test_lifecycle_events_are_the_ones_shown_by_default[task.stopped]` 和 `test_interrupting_stops_the_subagents_that_are_still_working_and_says_so` 红（前者因 `task.stopped` 不在 `TASK_LIFECYCLE`，后者因没有 `task.stopped` 事件）；`test_describes_subagent_events_with_their_id[...task.stopped...]` 本来就绿（`describe` 按事件名通用输出）；另外两条新测试（没有 Subagent 时不发、中断后续跑）也本来就绿，它们是防回归。

- [ ] **Step 3: 加最小实现**

`src/lgagent/events.py`：

```python
TASK_FAILED = "task.failed"
TASK_STOPPED = "task.stopped"  # published by the engine, not by the task: an interrupt cancels the task before it could say so

TASK_LIFECYCLE = {TASK_STARTED, TASK_FINISHED, TASK_FAILED, TASK_STOPPED}
```

`src/lgagent/engine.py`：在 `from .catalog import Catalog, McpStatus` 之后加

```python
from .events import TASK_FAILED, TASK_FINISHED, TASK_STARTED, TASK_STOPPED, task_event
```

`_Run.__init__` 里 `self.interrupted = False` 之后加

```python
        # Subagents that have started and not ended, in the order they started.
        self.open_tasks: dict[str, None] = {}
```

`_Run.publish` 改成

```python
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
```

`_drive` 里：

```python
        except asyncio.CancelledError:
            if not run.interrupted:  # the engine is closing
                raise
            error = RunInterrupted(session_id)
            # shortcut: a Subagent whose start was written but not yet read from the stream when the task was cancelled gets no event.
            for subagent_id in run.open_tasks:
                await run.publish(("custom", task_event(TASK_STOPPED, subagent_id)))
```

Expected: 实现只在“被中断”的分支多发事件；进程关闭（`run.interrupted` 为假）的分支不变，仍然直接 `raise`。

- [ ] **Step 4: 跑测试，确认绿；做变异验证**

```powershell
uv run pytest -q tests/test_events.py tests/test_cli.py tests/test_interrupt.py
```

Expected: 全部通过。

变异：临时把 `await run.publish(("custom", task_event(TASK_STOPPED, subagent_id)))` 换成 `pass`，再跑 `tests/test_interrupt.py`，`test_interrupting_stops_the_subagents_that_are_still_working_and_says_so` 必须变红；还原后再绿。

---

## Task 2: HTTP 流里能看到它，并写进 README

**Files:**

- Modify: `tests/test_server_sessions.py`（导入行；`test_a_follower_sees_the_interrupt_too` 之前加一条）
- Modify: `README.md`（接口表 `interrupt` 那一行、SSE 事件说明那一段）
- Modify: `CONTEXT.md`（“中断”条目）

**Interfaces:**

- Consumes: Task 1 的 `task.stopped` 事件、`three_subagents()`
- Produces: SSE 帧 `{"type": "task.stopped", "data": {"id": ...}}`

**Checks:**

- `uv run pytest -q tests/test_server_sessions.py tests/test_interrupt.py`

- [ ] **Step 1: 写测试**

`tests/test_server_sessions.py` 导入行改成

```python
from fakes import FakeModel, ai, three_subagents
```

在 `test_a_follower_sees_the_interrupt_too` 之前加：

```python
async def test_interrupting_tells_the_client_which_subagents_were_stopped(db):
    async with serving(db, three_subagents()) as (http, _):
        running = asyncio.create_task(http.post("/sessions/s1/messages", json={"text": "go"}))
        await asyncio.sleep(0.5)
        await http.post("/sessions/s1/interrupt")
        sent = frames(await running)
        assert [f["type"] for f in sent][-3:] == ["task.stopped", "task.stopped", "run.interrupted"]
        assert sorted(f["data"]["id"] for f in sent if f["type"] == "task.stopped") == ["t2", "t3"]
```

- [ ] **Step 2: 跑测试**

```powershell
uv run pytest -q tests/test_server_sessions.py tests/test_interrupt.py
```

Expected: 通过（Task 1 做完后 `wire.py` 不用改，custom 事件原样转出）。

- [ ] **Step 3: 更新文档**

`README.md` 接口表里这一行

```
| `POST /sessions/{id}/interrupt` | 中断进行中的 Run，204（没有 Run 时什么也不做）；那条流以 `run.interrupted` 结束 |
```

改成

```
| `POST /sessions/{id}/interrupt` | 中断进行中的 Run，204（没有 Run 时什么也不做）；那条流先为每个还在工作的 Subagent 发一个 `task.stopped`，再以 `run.interrupted` 结束 |
```

SSE 事件说明里，把 `` `task.started` / `task.delta` / `task.tool_call` / `task.tool_result` / `task.finished` / `task.failed`（都带 Subagent 的 `id`）`` 改成 `` `task.started` / `task.delta` / `task.tool_call` / `task.tool_result` / `task.finished` / `task.failed` / `task.stopped`（都带 Subagent 的 `id`） ``，并在这一段末尾加一句：

```
中断时，每个还没结束的 Subagent 在 `run.interrupted` 之前收到一个 `task.stopped`（自己已经结束的不收）；历史接口没有这个信息，刷新之后看到的是没有结果的 `Task` 调用加 `interrupted: true`，客户端自己推断。
```

`CONTEXT.md` 的“中断”条目，在“待答 Form 不算进行中的 Run，用取消它来结束。”之前加一句：

```
进行中的 Subagent 随 Run 一起被停掉，引擎对外为每个发一个 `task.stopped` 事件。
```

Expected: `git diff --check` 无输出；README 和 CONTEXT.md 的表述与测试一致。

---

## Task 3: 页面认 `task.stopped`

**Files:**

- Modify: `playground/src/core/transcript.ts`（`apply` 里 `form.requested` 之前）
- Test: `playground/src/core/transcript.test.ts`

**Interfaces:**

- Consumes: SSE 事件 `task.stopped {id}`；已有的 `Task.status` 的 `"stopped"`、`TaskCall.status` 的 `"stopped"`
- Produces: 该 Subagent 的 `task.status === "stopped"`，它内部还在 `running` 的调用变 `stopped`

**Checks:**

- `cd playground; pnpm typecheck; pnpm vitest run src/core/transcript.test.ts`

- [ ] **Step 1: 写失败的测试**

在 `transcript.test.ts` 里 `it("runs again what was stopped once the run is resumed", ...)` 之前加：

```ts
  it("shows a Subagent as stopped when the engine says it was, with the calls it had not finished", () => {
    const turns = run([
      ev("tool.call", { id: "t1", name: "Task", args: {}, kind: "subagent" }),
      ev("task.started", { id: "t1", description: "write" }),
      ev("task.tool_call", { id: "t1", name: "search", args: {}, kind: "builtin" }),
      ev("task.stopped", { id: "t1" }),
    ]);
    const call = last(turns).blocks[0];
    expect(call.type === "tool" && [call.call.task?.status, call.call.task?.calls[0].status]).toEqual(["stopped", "stopped"]);
  });
```

- [ ] **Step 2: 跑测试，确认红**

```powershell
cd playground; pnpm vitest run src/core/transcript.test.ts
```

Expected: 新用例红（`task.stopped` 被忽略，状态仍是 `running`）。

- [ ] **Step 3: 加最小实现**

```ts
    case "task.stopped": {
      const task = own()?.task;
      if (task) {
        task.status = "stopped";
        for (const inner of task.calls) if (inner.status === "running") inner.status = "stopped";
      }
      break;
    }
```

Expected: 放在 `case "task.finished": case "task.failed":` 之后、`case "form.requested":` 之前。

- [ ] **Step 4: 跑测试和类型检查**

```powershell
cd playground; pnpm typecheck; pnpm vitest run src/core/transcript.test.ts
```

Expected: 都通过。

---

## Task 4: 全量检查和真实环境验证

**Files:** 无新增改动。

**Checks:**

- `uv run pytest -q`（全量，约 2 分钟）
- `cd playground; pnpm typecheck; pnpm test; pnpm build`
- `git diff --check`

- [ ] **Step 1: 全量测试**

```powershell
uv run pytest -q
cd playground; pnpm typecheck; pnpm test; pnpm build
cd ..; git diff --check
```

Expected: pytest 是 `502 passed, 1 skipped`（现有 496 + 本计划新增 6 条：事件 1、CLI 1、中断 3、HTTP 1）；`pnpm test` 是 `87 passed`（现有 86 + 1）；类型检查和构建干净；`git diff --check` 无输出。

- [ ] **Step 2: 用真实引擎和真实模型看事件**

重启 `uv run lgagent serve`（旧进程用的是旧代码，要先停掉），然后：

```powershell
@'
import http.client, json, time
H = {"X-User-Id": "p11", "Content-Type": "application/json"}
def call(method, path, body=None):
    c = http.client.HTTPConnection("127.0.0.1", 8000, timeout=60)
    c.request(method, path, body=json.dumps(body) if body is not None else None, headers=H)
    r = c.getresponse(); return r.status, r.read()
sid = json.loads(call("POST", "/sessions")[1])["session_id"]
c = http.client.HTTPConnection("127.0.0.1", 8000, timeout=120)
c.request("POST", f"/sessions/{sid}/messages", body=json.dumps({"text": "不要提问，直接在同一轮并行调用3次 Task 工具，分别写春、夏、秋三篇各6000字的散文，原样返回。", "attachments": []}), headers=H)
r = c.getresponse()
import threading
threading.Timer(15, lambda: call("POST", f"/sessions/{sid}/interrupt")).start()
frames = [json.loads(l[5:]) for l in r.read().decode("utf-8").splitlines() if l.startswith("data:")]
tail = [(f["type"], f["data"].get("id", "")[-6:]) for f in frames][-5:]
print(tail)
call("DELETE", f"/sessions/{sid}")
'@ | Set-Content $env:TEMP\p11_check.py -Encoding utf8
$env:PYTHONIOENCODING="utf-8"; uv run python $env:TEMP\p11_check.py
```

Expected: 打印的最后几帧是若干个 `task.stopped`（三个 Subagent 各一个，除非有的已自己结束）接 `run.interrupted`。

- [ ] **Step 3: 页面里看一次**

浏览器打开 `http://localhost:5173/`，用一个新用户发“不要提问，直接在同一轮并行调用 3 次 Task 工具，……”，运行中点“停止”。

Expected: 3 个 Subagent 都从“运行中”变成“已停止”，没有转圈；点“继续”后又变回“运行中”；控制台零错误。浏览器验证不进测试：它依赖真实模型，且页面的单元测试已覆盖 reducer。

- [ ] **Step 4: 清理**

删掉验证用的会话和用户 `p11`，确认 `git status` 里只有本计划涉及的文件加不是我们的 `docs/research/`，删除 `.playwright-mcp/`（若有）。

---

## 修订记录

执行完 Task 1–4 后，两个评审子代理（Standards、Spec）各给了一份报告。Spec 评审没有发现缺失、越界或实现错误；Standards 评审有一条硬性问题。上面各任务里的代码是原型的原样，评审后只改了一处注释。

**已修：**

| # | 问题（谁发现） | 修正 |
|---|---|---|
| 1 | `_drive` 里的 `shortcut:` 注释只写了限制、没写“何时升级”，不符合仓库约定；而且它放在补发的循环上，限制其实来自 `publish` 只按已发布的事件记录（Standards） | 注释挪到 `_Run.open_tasks` 旁边，补上“让 `task` 节点自己登记”的升级条件 |
| 2 | 注释只写了一种竞态：`task.started` 已写出但还没被读到就中断，这个 Subagent 收不到 `task.stopped`。反过来的情况也存在：`task.finished` 已写出但还没被读到，已完成的 Subagent 会多收到一个 `task.stopped`（Spec） | 两种情况都写进同一条注释；行为不变 |

**评审提出、有意不改：**

- `_drive` 直接读 `run.open_tasks` 并发布，`_Run.publish` 兼管任务记录（Feature Envy / Divergent Change）：可以抽成 `_Run.stop_open_tasks()`，但批准的计划里就是这样，改了要动计划。
- `open_tasks` 当有序集合用的 `dict[str, None]`、`Staggered` 里写死的 5 秒和 `messages[1].content == "slow"`、`quick = Staggered(...)` 其实用普通 `FakeModel` 即可、`case "task.stopped"` 和 `flip` 里的内层循环重复、`flip` 的命名：都是小问题，影响测试和页面的可读性，不影响行为。
- 新增事件改了约九处（Shotgun Surgery，轻微）；“中断”（术语表）与 `task.stopped`、“已停止”（事件和界面）的用词差异没有写进术语表：属实，但两者在 CONTEXT.md 的“中断”条目里已经连在一起说了。
- 测试依赖 `asyncio.sleep(0.5)` 的时序（t1 要先完成、t2/t3 还在跑），现有的中断测试也是这样；本机上全量跑过两次都通过。
- `apply` 里 `stopped → running` 的恢复对任何非 `run.*` 事件都生效，包括 `mcp.needs_auth`：实际无害。
- 没有测试覆盖 `task.failed` 把 id 从 `open_tasks` 里移除（只测了 `finished`）：它和 `finished` 是同一个 `elif` 分支，造一个失败的 Subagent 要另起测试夹具，不值得。
- 计划文件是 LF（仓库约定写的是工作区文件 CRLF，新文件无所谓；`core.autocrlf` 会处理）。

**最终数字：** `uv run pytest -q` 是 `502 passed, 1 skipped`（原 496，新增 6 条：事件 1、CLI 1、中断 3、HTTP 1）；`pnpm test` 是 **87 passed**（原 86，新增 1 条）；类型检查、构建干净；`git diff --check` 无输出。真实模型下用 `lgagent serve` 新代码验证：3 个并行 Subagent 停止时各收到一个 `task.stopped`，并且都在 `run.interrupted` 之前；浏览器里停止后 0 个“运行中”，点“继续”后恢复，再停止又变成“已停止”，控制台零错误。
