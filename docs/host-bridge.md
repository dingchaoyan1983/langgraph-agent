<!-- docs/host-bridge.md -->
# 宿主页面桥：契约

聊天（`playground`）和宿主页面（例如 `standard-api-frontend` 的映射详情页）之间的通道。决定和取舍见 `docs/adr/0004-host-page-registers-its-own-shortcuts-and-actions.md`，评审工具的部分见 `docs/adr/0005-one-generic-review-tool-the-chat-knows-by-name.md`。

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
| `shortcut.resolve` | 聊天 → 页面 | `{ id: string; prompt: string }`：选中的快捷方式，和用户在输入框里写的要求（可为空串） | `{ text: string }`：页面拼好的完整消息（快捷方式的指令、用户的要求、页面数据），聊天原样发给 Agent；页面不接受时抛错，错误文字显示在聊天里，消息不发出；快捷方式的 `needsPrompt` 为 `false` 时，聊天发来的 `prompt` 是空串，页面也会忽略它 |
| 清单里某个快捷方式的 `review.method`（映射页是 `mapping.generate.apply`、`mapping.revise.apply`，即 `<快捷方式 id>.apply`） | 聊天 → 页面 | `{ content_type: string; content: string }`：用户点“应用”的那份提案 | `{ applied: boolean }` |

```ts
type Manifest = {
  shortcuts: {
    id: string;
    label: string;
    // true: the user must write a request; false: the chat does not let the user write one; absent: optional
    needsPrompt?: boolean;
    // the content types this shortcut's proposals can be applied as; the chat shows an Apply button on a proposal of one of them
    review?: { method: string; label: string; contentTypes: string[] };
  }[];
};
```

聊天对每个已完成的 `ProposeContent` 调用画评审卡片（内容类型加内容），不依赖页面是否连上；只有某个快捷方式的 `review.contentTypes` 含该内容类型时才有“应用”按钮，点击调用那个快捷方式的 `review.method`。提案不带快捷方式 id，所以有多个快捷方式接收同一内容类型时，聊天取清单里第一个。清单里格式不对的条目被丢弃，`contentTypes` 为空等于这个快捷方式没有 `review`。

聊天按每个快捷方式的 `needsPrompt` 限制输入框：`true` 时输入框为空不能发送，`false` 时输入框禁用且已写的字不发送，没写时选填；不是布尔值的当作没写。

## 建立连接

页面用 `window.open(chatUrl, "lgagent-chat")` 打开聊天（不能带 `noopener`），聊天用 `window.opener` 通信。聊天在加载时、每次窗口获得焦点时调用 `manifest.get`；页面登记、离开或规则类型变化时发 `manifest.changed`。页面刷新后，聊天下一次联系它时页面把 `event.source` 记回来。

## 已知限制

- 手动打开的两个独立标签页互相拿不到对方的引用，不能用；宿主应用的 nginx 带 `Cross-Origin-Opener-Policy: same-origin`，部署环境不能用 `window.open`。
- POC 不校验 origin 和 source。
- 宿主页面没有连上时，评审卡片仍然显示，但没有“应用”按钮。

## 新增一个交互

1. Agent：不用加工具。别的工具产出、需要用户过目的内容，由 Skill 写明用 `ProposeContent(content_type, content)` 逐字提交。
2. 宿主页面：在要登记的快捷方式里声明 `review: { method, label, contentTypes }`，写这个方法（确认界面，写入页面或同步到页面对接的外部系统，返回 `{ applied }`）并实现 `shortcut.resolve`。
3. 聊天：不用改。
