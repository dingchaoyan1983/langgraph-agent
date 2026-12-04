# 07 设计决定（草稿，写正式计划时替换）

计划 07「Session 管理与附件」建在计划 06 的代码之上（`server.py`、`wire.py`、`tests/http_helpers.py`），所以要等 06 执行并提交后，再写计划、做原型、请你审批。下面是已经确认的决定（"全部按推荐"）。

## 范围

给 Engine 加四项能力，并在 HTTP 层暴露：中断 Run、创建 Session、Session 列表与删除、附件。

## Session 登记

- 同一个 SQLite 里加 `sessions` 表：`id`、`user_id`、`title`、`created_at`、`updated_at`。
- `POST /sessions` 生成 uuid 并登记归属；第一次 `send` 时若没有登记，也补登记（CLI 和直接用 Engine 的调用方不必先创建）。
- 标题取第一条用户消息的前 80 个字符。
- 列表按 `updated_at` 倒序，`limit` + 游标分页；不做搜索和归档。
- 启动时把已有的旧 Session 回填进表（归属从检查点的状态里读，标题从第一条用户消息取），旧会话仍然可见。

## 中断 Run

- `Engine.interrupt(session_id, user_id=)`：取消进行中的 Run，返回是否真有 Run 在跑。
- 状态与进程被杀时相同：有未完成的工具调用时可以 `resume`，直接发新消息则放弃它们。
- 订阅者收到 `run.interrupted`，而不是 `run.done`。
- 待答 Form 不算进行中的 Run，仍然用 `form/cancel`。

## 删除

- `Engine.delete(session_id, user_id=)`：有 Run 进行中时拒绝（409）；否则删除检查点、所有 Subagent 线程、附件和登记行。
- 不存在的和别人的 Session 一律当作 404。

## 附件

- 类型与 bv-agent 一致：图片（png/jpg/jpeg/webp/gif，按文件头校验）和 UTF-8 文本类文件；其他类型拒绝。
- 默认每条消息最多 5 个、每个最多 5MB，可通过 `Engine.open` 调整。
- 字节存进同一个 SQLite 的 `attachments` 表；消息里只留引用（id、名字、类型），调模型时才读出来拼成内容块（图片用 `image_url`，文本内联）。这样每个检查点都不会带一份 base64。
- 提供下载和预览两个 GET 接口；随 Session 一起删除。
- 真实模型（`deepseek-v4.1-flash-1017`）实测能看图：纯红图回答 `Red`。

## 其他

- 事件格式沿用 06 的 `wire.py`，新增 `run.interrupted`。
- 这些接口依赖的 Engine 新方法，各自带单元测试；真实回归用真实模型看一张图、读一个文本附件。
