# 01: 聊天端按快捷方式读取 review，恢复 Apply 按钮

**Goal:** 宿主页面把 `review` 挪到每个快捷方式下之后，聊天里的提案卡片仍然显示 Apply 按钮。

**Architecture:** `parseManifest` 改为从每个快捷方式里解析 `review`；新增 `reviewFor(manifest, contentType)`，按内容类型找第一个能接收它的快捷方式的 `review`；`Transcript` 的 `Actions.review` 换成 `Actions.reviewFor`，卡片自己按内容类型取。`ReviewCard` 不变。协议、`standard-api-frontend`、`CONTEXT.md`、ADR 都不动。

**Tech Stack:** TypeScript、React 19、Vitest、`@testing-library/react`（目录 `playground/`）。

**Spec:** 对话中已确认的范围（无单独 spec 文件）。根因：`standard-api-frontend/src/utils/agentShortcut.ts` 的 `toManifest` 输出 `shortcuts[].review`，顶层没有 `review`；`playground/src/core/host.ts` 的 `parseManifest` 只读顶层 `raw.review`。

**Ticket:** 无。

**Global Constraints:**

- 清单是别人的代码写的，格式不对的条目照旧丢弃；`review` 缺 `method`、`label` 或 `contentTypes` 为空，等于这个快捷方式没有 `review`，快捷方式本身保留。
- 聊天对每个已完成的 `ProposeContent` 都画评审卡片，不依赖页面是否连上；只有找到能接收该内容类型的 `review` 才有 Apply 按钮。
- 提案不带快捷方式 id，按内容类型取第一个匹配的快捷方式（Q1 选 A）；这个局限要用 `shortcut:` 注释写在代码里。
- 不改协议，不改 `standard-api-frontend`，不去掉页面里的 diff 确认对话框（Q2 选 A）。
- 术语沿用 `CONTEXT.md`：宿主页面、快捷方式、提案、内容类型。

**Checks:**

- 类型检查：`pnpm typecheck`（在 `playground/` 下）
- 聚焦测试：`pnpm vitest run src/core/host.test.ts src/components/Transcript.test.tsx src/components/ReviewCard.test.tsx`
- 全量：`pnpm test`（在 `playground/` 下）

## Task 1: 解析每个快捷方式的 review，并按内容类型取用

**Files:**

- Modify: `playground/src/core/host.ts:1-23`
- Test: `playground/src/core/host.test.ts`

**Interfaces:**

- Consumes: 页面发来的 `manifest.get` / `manifest.changed` 载荷，形如 `{ shortcuts: [{ id, label, review?: { method, label, contentTypes } }] }`
- Produces:
  - `type Shortcut = { id: string; label: string; review?: Review }`
  - `type Manifest = { shortcuts: Shortcut[] }`
  - `parseManifest(raw: unknown): Manifest`
  - `reviewFor(manifest: Manifest, contentType: string): Review | undefined`

**Checks:**

- `pnpm vitest run src/core/host.test.ts`

- [ ] **Step 1: 改写测试，让它们描述新形状**

把 `playground/src/core/host.test.ts` 的前三个用例和 import 改成：

```ts
import { expect, it } from "vitest";
import { EMPTY, NO_HOST, parseManifest, reviewFor } from "./host.ts";

const review = { method: "mapping.generate.apply", label: "应用到映射", contentTypes: ["python", "jinja"] };

it("keeps what the page declared", () => {
  const raw = { shortcuts: [{ id: "mapping.generate", label: "生成映射", review }] };
  expect(parseManifest(raw)).toEqual(raw);
});

it("drops what is malformed and does not trust the shape", () => {
  const raw = {
    shortcuts: [
      { id: "a", label: "A", review: { method: "m", label: "L", contentTypes: ["python", "", 3] } },
      { id: "", label: "x" },
      { id: "b" },
      "c",
      null,
    ],
  };
  expect(parseManifest(raw)).toEqual({ shortcuts: [{ id: "a", label: "A", review: { method: "m", label: "L", contentTypes: ["python"] } }] });
});

it("keeps a shortcut that declares no usable review, without a review", () => {
  const reviews = [{ label: "L", contentTypes: ["python"] }, { method: "m", contentTypes: ["python"] }, { method: "m", label: "L", contentTypes: [] }, "x"];
  for (const bad of reviews) expect(parseManifest({ shortcuts: [{ id: "a", label: "A", review: bad }] })).toEqual({ shortcuts: [{ id: "a", label: "A" }] });
});

it("finds the review of the first shortcut that takes the content type", () => {
  const manifest = parseManifest({
    shortcuts: [
      { id: "none", label: "N" },
      { id: "a", label: "A", review },
      { id: "b", label: "B", review: { method: "b.apply", label: "B", contentTypes: ["python"] } },
    ],
  });
  expect(reviewFor(manifest, "python")).toEqual(review);
  expect(reviewFor(manifest, "json")).toBeUndefined();
  expect(reviewFor(EMPTY, "python")).toBeUndefined();
});
```

后面“takes anything that is not an object”和“has no host to call”两个用例保持不变。

Expected: 文件能被 Vitest 解析；`reviewFor` 尚未导出，所以整个文件在导入处失败。

- [ ] **Step 2: 运行聚焦测试，确认变红**

```bash
cd playground
pnpm vitest run src/core/host.test.ts
```

Expected: 红，原因是 `reviewFor` 不存在、`parseManifest` 还在读顶层 `review`。

- [ ] **Step 3: 改 `host.ts`**

把 `playground/src/core/host.ts` 第 1-4 行和第 15-23 行改成：

```ts
export type Review = { method: string; label: string; contentTypes: string[] };
export type Shortcut = { id: string; label: string; review?: Review };
export type Manifest = { shortcuts: Shortcut[] };
export type Host = { manifest: Manifest; call: (method: string, payload?: unknown, timeoutMs?: number) => Promise<unknown> };
```

```ts
function parseReview(r: unknown): Review | undefined {
  const contentTypes = isRecord(r) && Array.isArray(r.contentTypes) ? r.contentTypes.filter(isText) : [];
  if (!isRecord(r) || !isText(r.method) || !isText(r.label) || contentTypes.length === 0) return undefined;
  return { method: r.method, label: r.label, contentTypes };
}

/** What the host page said it can do, with whatever is malformed left out: the page is somebody else's code. */
export function parseManifest(raw: unknown): Manifest {
  if (!isRecord(raw)) return EMPTY;
  const shortcuts = (Array.isArray(raw.shortcuts) ? raw.shortcuts : []).flatMap((s): Shortcut[] =>
    isRecord(s) && isText(s.id) && isText(s.label) ? [{ id: s.id, label: s.label, review: parseReview(s.review) }] : [],
  );
  return { shortcuts };
}

// shortcut: the first shortcut that takes the content type wins, because a proposal does not say which shortcut it came from; carry the shortcut id in the proposal once two shortcuts take the same type but apply it differently.
export const reviewFor = (manifest: Manifest, contentType: string): Review | undefined =>
  manifest.shortcuts.find((s) => s.review?.contentTypes.includes(contentType))?.review;
```

注意原来 `Review` 类型在第 2 行，上面的第一段已经包含它，删掉旧的第 2、3 行，保留 `REVIEW_TOOL`、`EMPTY`、`NO_HOST`、`isText`、`isRecord` 原样。

Expected: 只改了类型和两个函数，其余常量不动。

- [ ] **Step 4: 运行聚焦测试**

```bash
pnpm vitest run src/core/host.test.ts
```

Expected: 全部通过。（`toEqual` 把值为 `undefined` 的属性当作缺失，所以“没有可用 review”的用例和 `{ id, label }` 相等。）

- [ ] **Step 5: 提交前不要单独跑 `typecheck`**

`Transcript.tsx` 和 `Conversation.tsx` 还在读 `manifest.review`，此时类型检查会失败，放到 Task 2 之后统一跑。

Expected: 无需执行命令。

## Task 2: 卡片按内容类型取 review

**Files:**

- Modify: `playground/src/components/Transcript.tsx:60-69,120-122`
- Modify: `playground/src/components/Conversation.tsx`（import 一行、`actions` 里 `review` 一行）
- Test: `playground/src/components/Transcript.test.tsx:23,39-64`

**Interfaces:**

- Consumes: `reviewFor(manifest: Manifest, contentType: string): Review | undefined`、`Review`，来自 `playground/src/core/host.ts`
- Produces: `Actions.reviewFor: (contentType: string) => Review | undefined`（取代 `Actions.review?: Review`）

**Checks:**

- `pnpm typecheck`
- `pnpm vitest run src/core/host.test.ts src/components/Transcript.test.tsx src/components/ReviewCard.test.tsx`

- [ ] **Step 1: 改写 Transcript 的测试**

`playground/src/components/Transcript.test.tsx`：

第 23 行的 `actions` 加一个默认的 `reviewFor`：

```tsx
const actions = { sessionId: "s1", busy: false, onReply: () => {}, onCancel: () => {}, onAuthorize: () => {}, onApply: async () => false, reviewFor: () => undefined };
```

第 39 行起，`review` 之后的用例里，`actions={{ ...actions, review }}` 全部改成 `actions={{ ...actions, reviewFor }}`，并在第 39 行下方定义：

```tsx
const review = { method: "mapping.generate.apply", label: "应用到映射", contentTypes: ["python", "jinja"] };
const reviewFor = (type: string) => (review.contentTypes.includes(type) ? review : undefined);
```

第 47-50 行的用例保持语义，只换 props：

```tsx
it("offers Apply when the host page takes the content type", () => {
  const { getByRole } = render(<Transcript turns={[proposal("done")]} running={false} actions={{ ...actions, reviewFor }} />);
  expect(getByRole("button", { name: "应用到映射" })).toBeTruthy();
});
```

Expected: 文件改完后，类型检查会因 `Actions` 还没有 `reviewFor` 而报错；用例本身因为 `actions.review` 为 `undefined`，“offers Apply”那条会红。

- [ ] **Step 2: 运行聚焦测试，确认变红**

```bash
pnpm vitest run src/components/Transcript.test.tsx
```

Expected: “offers Apply when the host page takes the content type” 红，找不到名为“应用到映射”的按钮。

- [ ] **Step 3: 改 `Transcript.tsx`**

第 60-69 行的 `Actions` 里，把 `review` 两行换成：

```tsx
  /** The Apply review of the host page's shortcut that takes this content type, if there is one. */
  reviewFor: (contentType: string) => Review | undefined;
```

第 120-122 行的 `ReviewCard` 那行换成：

```tsx
        <ReviewCard contentType={type} content={content} review={actions.reviewFor(type)} onApply={actions.onApply} />
```

`Review` 的 import 保持不变（`Actions` 仍在用）。

Expected: 只动这两处。

- [ ] **Step 4: 改 `Conversation.tsx`**

找到从 `../core/host.ts` 导入的那一行，加上 `reviewFor`，然后把第 173 行：

```tsx
      review: host.manifest.review,
```

换成：

```tsx
      reviewFor: (type) => reviewFor(host.manifest, type),
```

依赖数组 `[session.id, running, host.manifest]` 保持不变。

Expected: `Composer` 的 `shortcuts={host.manifest.shortcuts}` 不用改，多出来的 `review` 字段它不读。

- [ ] **Step 5: 运行聚焦测试和类型检查**

```bash
pnpm vitest run src/core/host.test.ts src/components/Transcript.test.tsx src/components/ReviewCard.test.tsx
pnpm typecheck
```

Expected: 两条命令都通过。

## Task 3: 更新契约文档并跑全量测试

**Files:**

- Modify: `docs/host-bridge.md:25-35,45,50`

**Interfaces:**

- Consumes: Task 1 的 `Manifest` 形状
- Produces: 与 `standard-api-frontend/docs/host-bridge.md` 一致的契约描述

**Checks:**

- `pnpm typecheck`
- `pnpm test`

- [ ] **Step 1: 改方法表里的那一行（第 25 行）**

```md
| 清单里某个快捷方式的 `review.method`（映射页是 `mapping.generate.apply`、`mapping.revise.apply`，即 `<快捷方式 id>.apply`） | 聊天 → 页面 | `{ content_type: string; content: string }`：用户点“应用”的那份提案 | `{ applied: boolean }` |
```

Expected: 方法名不再写死 `mapping.apply`。

- [ ] **Step 2: 改 `Manifest` 代码块和其后一段（第 27-35 行）**

````md
```ts
type Manifest = {
  shortcuts: {
    id: string;
    label: string;
    // the content types this shortcut's proposals can be applied as; the chat shows an Apply button on a proposal of one of them
    review?: { method: string; label: string; contentTypes: string[] };
  }[];
};
```

聊天对每个已完成的 `ProposeContent` 调用画评审卡片（内容类型加内容），不依赖页面是否连上；只有某个快捷方式的 `review.contentTypes` 含该内容类型时才有“应用”按钮，点击调用那个快捷方式的 `review.method`。提案不带快捷方式 id，所以有多个快捷方式接收同一内容类型时，聊天取清单里第一个。清单里格式不对的条目被丢弃，`contentTypes` 为空等于这个快捷方式没有 `review`。
````

Expected: 描述与 `Manifest` 新形状一致。

- [ ] **Step 3: 改第 50 行**

```md
2. 宿主页面：在要登记的快捷方式里声明 `review: { method, label, contentTypes }`，写这个方法（确认界面，写入页面或同步到页面对接的外部系统，返回 `{ applied }`）并实现 `shortcut.resolve`。
```

Expected: 不再提 `manifest.review`。第 45 行“宿主页面没有连上时，评审卡片仍然显示，但没有‘应用’按钮”保持不变。

- [ ] **Step 4: 全量检查**

```bash
cd playground
pnpm typecheck
pnpm test
```

Expected: 类型检查和全部测试通过。

- [ ] **Step 5: 浏览器验证——跳过**

不加浏览器脚本：显示条件完全由 `parseManifest`、`reviewFor` 和 `Transcript` 的组件测试覆盖。如需真机复核，另行手动：启动 `standard-api-frontend` 打开映射详情页，从页面进入聊天，选“生成映射”，提案出来后确认出现“应用到映射”按钮。

Expected: 无需执行命令。
