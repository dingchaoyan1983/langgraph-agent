# 01: 快捷方式的“要求规则”：聊天按 needsPrompt 限制输入框

**Goal:** 宿主页面快捷方式声明的 `needsPrompt` 真正生效：`false` 时聊天的输入框不能输入，`true` 时不写要求不能发送，不写时保持选填。

**Architecture:** 页面把每个快捷方式的 `needsPrompt` 放进清单（可选字段）；聊天的 `parseManifest` 读成 `Shortcut.needsPrompt?: boolean`；`Composer` 按选中快捷方式的值决定输入框是否禁用、发送是否放行、发送什么文字。页面的 `buildShortcutPrompt` 在 `needsPrompt === false` 时忽略传来的 `prompt`，作为兜底。协议向前向后兼容：旧聊天忽略新字段，新聊天遇到旧页面按“选填”处理。

**Tech Stack:** TypeScript、React 19、Vitest、`@testing-library/react`。聊天是 `langgraph-poc/playground`，宿主页面是 `standard-api-frontend`（`src/utils`）。

**Spec:** 对话里确认的范围（Q1-Q6 全部按推荐）。词汇见 `langgraph-poc/CONTEXT.md` 的“快捷方式”和“要求规则”。

**Ticket:** 无。

**Global Constraints:**

- 取值定义（Q1 选 A）：`needsPrompt: true` 必填，`false` 不允许输入，不写（`undefined`）选填，沿用现状。字段名和布尔类型不变。
- `mapping.generate` 保持不写（选填），`mapping.revise` 保持 `true`（Q2）。不改 `agentMapping.ts`。
- 不允许输入时（Q3 选 A）：文本框禁用，占位文字“这个快捷方式不需要补充要求”；已经写下的字留在框里，不发送，发送成功或失败都不动它；取消选中后恢复。附件不受影响。
- 必填时（Q4 选 A）：文本框为空（空白也算空）时发送按钮禁用，Enter 也不发送，占位文字“必填：请写下你的要求，Enter 发送”。页面一侧原有的“请先在输入框里写下你的要求”校验保留。
- 清单新增 `needsPrompt?: boolean`（Q5）。聊天对不是布尔的值按“没写”处理，不信任页面。`buildShortcutPrompt` 在 `needsPrompt === false` 时不抛错，只是不带“我的要求”。
- 两个仓库各自提交：`langgraph-poc`（聊天、`CONTEXT.md`、`docs/host-bridge.md`）和 `standard-api-frontend`（页面、它的 `docs/host-bridge.md` 和 `CONTEXT.md`）。`standard-api-frontend` 里 `craco.config.js` 有与本次无关的未提交改动，提交时不要带上。
- 上一批改动（Apply 按钮）已提交为 `05f99fb`，不在本批里。

**Checks:**

- 聊天（在 `langgraph-poc/playground/`）：`pnpm typecheck`；`pnpm vitest run src/core/host.test.ts src/components/Composer.test.tsx`；最后 `pnpm test`
- 页面（在 `standard-api-frontend/`）：`pnpm vitest run src/utils/agentShortcut.test.ts src/utils/agentHost.test.ts`；类型检查 `pnpm exec tsc --noEmit -p tsconfig.json 2>&1 | grep -E "^src/"`（`node_modules` 里 zod 的类型有已有报错，只看 `src/` 的行，空输出为通过）

## Task 1: 页面把 needsPrompt 放进清单，并在 false 时忽略 prompt

**Files:**

- Modify: `standard-api-frontend/src/utils/agentShortcut.ts:13-47`
- Test: `standard-api-frontend/src/utils/agentShortcut.test.ts`

**Interfaces:**

- Consumes: `AgentShortcut.needsPrompt?: boolean`
- Produces:
  - `Manifest.shortcuts[].needsPrompt?: boolean`（`toManifest` 原样带上）
  - `buildShortcutPrompt(shortcut, prompt?)`：`needsPrompt === false` 时忽略 `prompt`

**Checks:**

- `pnpm vitest run src/utils/agentShortcut.test.ts src/utils/agentHost.test.ts`
- `pnpm exec tsc --noEmit -p tsconfig.json 2>&1 | grep -E "^src/"`

- [ ] **Step 1: 写失败的测试**

在 `agentShortcut.test.ts` 的 `describe("buildShortcutPrompt")` 里、最后一个 `it` 后面加：

```ts
  it("leaves out the request when the shortcut takes none", () => {
    const text = buildShortcutPrompt(make({ needsPrompt: false }), "不该出现的要求");
    expect(text).not.toContain("我的要求");
    expect(text).not.toContain("不该出现的要求");
    expect(() => buildShortcutPrompt(make({ needsPrompt: false }))).not.toThrow();
  });
```

在 `describe("toManifest")` 里加：

```ts
  it("tells the chat window how the user may write a request, only when the shortcut says so", () => {
    const [free, must, none] = toManifest([make(), make({ id: "a", needsPrompt: true }), make({ id: "b", needsPrompt: false })]).shortcuts;
    expect(free).not.toHaveProperty("needsPrompt", expect.anything());
    expect(must.needsPrompt).toBe(true);
    expect(none.needsPrompt).toBe(false);
  });
```

Expected: 两个新用例在加代码前红：第一个因为 `prompt` 被带进消息，第二个因为清单里没有 `needsPrompt`。

- [ ] **Step 2: 运行，确认变红**

```bash
cd ../standard-api-frontend
pnpm vitest run src/utils/agentShortcut.test.ts
```

Expected: 2 个新用例失败，其余通过。

- [ ] **Step 3: 改 `agentShortcut.ts`**

第 17 行的 `needsPrompt` 改成：

```ts
  /** true: the user must type a request first; false: the user may not; absent: the user may. */
  needsPrompt?: boolean;
```

`Manifest` 类型（第 25-27 行）改成：

```ts
export type Manifest = {
  shortcuts: { id: string; label: string; needsPrompt?: boolean; review: { method: string; label: string; contentTypes: string[] } }[];
};
```

`toManifest` 里 `shortcuts.map` 改成：

```ts
  shortcuts: shortcuts.map(({ id, label, needsPrompt, review }) => ({
    id,
    label,
    needsPrompt,
    review: { method: applyMethod(id), label: review.label, contentTypes: review.contentTypes },
  })),
```

`buildShortcutPrompt` 里的 `const want = prompt.trim();` 改成：

```ts
  const want = shortcut.needsPrompt === false ? "" : prompt.trim();
```

Expected: 值为 `undefined` 的 `needsPrompt` 在 `JSON.stringify` 里消失，所以 `agentHost.ts` 里 `sync` 的“清单没变就不再通知”比较不受影响。

- [ ] **Step 4: 运行测试和类型检查**

```bash
pnpm vitest run src/utils/agentShortcut.test.ts src/utils/agentHost.test.ts
pnpm exec tsc --noEmit -p tsconfig.json 2>&1 | grep -E "^src/"
```

Expected: 测试全过；类型检查没有输出。

## Task 2: 聊天读取 needsPrompt

**Files:**

- Modify: `playground/src/core/host.ts`
- Test: `playground/src/core/host.test.ts`

**Interfaces:**

- Consumes: Task 1 的清单字段 `shortcuts[].needsPrompt?: boolean`
- Produces: `Shortcut = { id: string; label: string; needsPrompt?: boolean; review?: Review }`

**Checks:**

- `pnpm vitest run src/core/host.test.ts`

- [ ] **Step 1: 写失败的测试**

在 `playground/src/core/host.test.ts` 里、“drops what is malformed”用例之后加：

```ts
it("keeps a boolean needsPrompt and treats anything else as not declared", () => {
  const raw = { shortcuts: [{ id: "a", label: "A", needsPrompt: true }, { id: "b", label: "B", needsPrompt: false }, { id: "c", label: "C", needsPrompt: "yes" }, { id: "d", label: "D" }] };
  expect(parseManifest(raw).shortcuts.map((s) => s.needsPrompt)).toEqual([true, false, undefined, undefined]);
});
```

Expected: 用例红，`needsPrompt` 全是 `undefined`。

- [ ] **Step 2: 运行，确认变红**

```bash
cd ../langgraph-poc/playground
pnpm vitest run src/core/host.test.ts
```

Expected: 新用例失败，其余通过。

- [ ] **Step 3: 改 `host.ts`**

`Shortcut` 类型改成：

```ts
export type Shortcut = { id: string; label: string; needsPrompt?: boolean; review?: Review };
```

`parseManifest` 里的 `flatMap` 改成：

```ts
  const shortcuts = (Array.isArray(raw.shortcuts) ? raw.shortcuts : []).flatMap((s): Shortcut[] =>
    isRecord(s) && isText(s.id) && isText(s.label)
      ? [{ id: s.id, label: s.label, needsPrompt: typeof s.needsPrompt === "boolean" ? s.needsPrompt : undefined, review: parseReview(s.review) }]
      : [],
  );
```

Expected: 其余函数不动。

- [ ] **Step 4: 运行测试**

```bash
pnpm vitest run src/core/host.test.ts
```

Expected: 全部通过。

## Task 3: Composer 按要求规则限制输入和发送

**Files:**

- Modify: `playground/src/components/Composer.tsx:29-56,96,110`
- Test: `playground/src/components/Composer.test.tsx`

**Interfaces:**

- Consumes: `Shortcut.needsPrompt?: boolean`（Task 2）
- Produces: 无新接口，`Composer` 的 props 不变；`onSend(text, files, shortcut)` 在“不允许输入”时传 `text = ""`

**Checks:**

- `pnpm typecheck`
- `pnpm vitest run src/core/host.test.ts src/components/Composer.test.tsx`

- [ ] **Step 1: 写失败的测试**

在 `Composer.test.tsx` 的 `shortcuts` 常量后面加：

```tsx
const ruled = [
  { id: "x.none", label: "无要求", needsPrompt: false },
  { id: "x.must", label: "必填", needsPrompt: true },
];
const box = () => screen.getByLabelText("消息") as HTMLTextAreaElement;
```

文件末尾加：

```tsx
it("does not let a request be written for a shortcut that takes none, and keeps what was already written", async () => {
  const onSend = vi.fn().mockResolvedValue(true);
  render(<Composer {...base} onSend={onSend} shortcuts={ruled} />);
  type("草稿");
  fireEvent.click(screen.getByRole("button", { name: "无要求" }));
  expect(box().disabled).toBe(true);
  expect(box().value).toBe("草稿");
  fireEvent.click(sendButton());
  expect(onSend).toHaveBeenCalledWith("", [], "x.none");
  await waitFor(() => expect(box().disabled).toBe(false));
  expect(box().value).toBe("草稿");
});

it("cannot send a shortcut that needs a request until one is written", () => {
  const onSend = vi.fn().mockResolvedValue(true);
  render(<Composer {...base} onSend={onSend} shortcuts={ruled} />);
  fireEvent.click(screen.getByRole("button", { name: "必填" }));
  expect(sendButton().disabled).toBe(true);
  fireEvent.keyDown(box(), { key: "Enter" });
  expect(onSend).not.toHaveBeenCalled();
  type("   ");
  expect(sendButton().disabled).toBe(true);
  type("改一下");
  expect(sendButton().disabled).toBe(false);
});
```

Expected: 两个新用例红：第一个文本框没被禁用，第二个发送按钮是可点的。

- [ ] **Step 2: 运行，确认变红**

```bash
pnpm vitest run src/components/Composer.test.tsx
```

Expected: 2 个新用例失败，原有 6 个通过。

- [ ] **Step 3: 改 `Composer.tsx`**

第 29-32 行（`picked` 和 `shortcut`）改成：

```tsx
  const [picked, setPicked] = useState<string | null>(null);
  const picker = useRef<HTMLInputElement>(null);
  // A shortcut the page no longer offers (it was left) is as good as none.
  const chosen = shortcuts.find((s) => s.id === picked);
  const shortcut = chosen?.id ?? null;
  // The shortcut's rule for a request: true must be written, false may not be, otherwise it is up to the user.
  const rule = chosen?.needsPrompt;
  const typed = rule === false ? "" : text.trim();
  const blocked = (!typed && files.length === 0 && !shortcut) || (rule === true && !typed);
```

`send`（原第 45-56 行）改成：

```tsx
  const send = async () => {
    if (blocked || running || compacting) return;
    const sent = { text: typed, files, shortcut };
    if (rule !== false) setText("");
    setFiles([]);
    if (await onSend(sent.text, sent.files, sent.shortcut ?? undefined)) setPicked(null);
    else {
      if (rule !== false) setText(sent.text);
      setFiles(sent.files);
    }
  };
```

第 96 行的 `<textarea ...>` 改成：

```tsx
      <textarea
        aria-label="消息"
        value={text}
        onChange={(e) => setText(e.target.value)}
        onKeyDown={key}
        rows={2}
        placeholder={
          rule === false
            ? "这个快捷方式不需要补充要求"
            : rule === true
              ? "必填：请写下你的要求，Enter 发送"
              : shortcut
                ? "补充要求（可留空），Enter 发送"
                : "输入消息，Enter 发送，Shift+Enter 换行"
        }
        disabled={running || compacting || rule === false}
      />
```

第 110 行发送按钮的 `disabled` 改成：

```tsx
disabled={blocked}
```

Expected: 其余（附件、压缩、停止）不动。

- [ ] **Step 4: 运行测试和类型检查**

```bash
pnpm vitest run src/core/host.test.ts src/components/Composer.test.tsx
pnpm typecheck
```

Expected: 全部通过。

## Task 4: 更新文档和词汇

**Files:**

- Modify: `docs/host-bridge.md`（`langgraph-poc`）
- Modify: `standard-api-frontend/docs/host-bridge.md`
- Modify: `standard-api-frontend/CONTEXT.md:109`
- 已完成，不再改：`langgraph-poc/CONTEXT.md` 的“快捷方式”和“要求规则”条目

**Interfaces:**

- Consumes: Task 1-3 的行为
- Produces: 两边文档对 `needsPrompt` 的描述一致

**Checks:**

- `pnpm test`（`langgraph-poc/playground/`，全量）
- `pnpm vitest run`（`standard-api-frontend/`，全量）

- [ ] **Step 1: 改 `langgraph-poc/docs/host-bridge.md`**

`Manifest` 代码块里 `label: string;` 下面加一行：

```ts
    // true: the user must write a request; false: the chat does not let the user write one; absent: optional
    needsPrompt?: boolean;
```

“方法”表里 `shortcut.resolve` 一行的 payload 说明末尾补一句：

```md
；快捷方式的 `needsPrompt` 为 `false` 时聊天发来的 `prompt` 为空串，页面也会忽略它
```

在 `Manifest` 代码块后面那段话末尾追加：

```md
聊天按每个快捷方式的 `needsPrompt` 限制输入框：`true` 时输入框为空不能发送，`false` 时输入框禁用且已写的字不发送，没写时选填；不是布尔值的当作没写。
```

Expected: 与 `CONTEXT.md` 的“要求规则”一致。

- [ ] **Step 2: 改 `standard-api-frontend/docs/host-bridge.md`**

协议段的 `Manifest` 类型改成：

```ts
type Manifest = {
  shortcuts: { id: string; label: string; needsPrompt?: boolean; review: { method: string; label: string; contentTypes: string[] } }[];
};
```

在“The chat app shows each Agent Shortcut as a command.”那条下面补一条：

```md
- `needsPrompt` tells the chat app how the user may write a request for the shortcut: `true` the request is required, `false` the input is disabled (and the page ignores any `prompt` it still gets), absent it is optional.
```

第 35 行示例里的注释改成：

```tsx
          needsPrompt: false,                 // true: the user must type a request first; false: the user may not; leave out: optional
```

Expected: 示例里 `needsPrompt: false` 与新语义一致。

- [ ] **Step 3: 改 `standard-api-frontend/CONTEXT.md:109`**

把 “whether the user has to type a request first” 改成 “whether the user must, may or may not type a request first”。

Expected: 其余文字不动。

- [ ] **Step 4: 全量检查**

```bash
cd ../langgraph-poc/playground && pnpm typecheck && pnpm test
cd ../../standard-api-frontend && pnpm vitest run
```

Expected: 全部通过。如果 `standard-api-frontend` 全量里有与本次无关的已有失败，记录是哪几个并在汇报里标明。

- [ ] **Step 5: 浏览器验证——跳过**

不加浏览器脚本：输入框是否禁用、发送是否放行由 `Composer` 的组件测试覆盖，清单字段由 `host.test.ts` 和 `agentShortcut.test.ts` 覆盖。执行完成后可用上次那个 Playwright 回路（harness 宿主页面加 mock 引擎）手动补一遍，只需在清单里加 `needsPrompt: false`。

Expected: 无需执行命令。
