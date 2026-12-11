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
