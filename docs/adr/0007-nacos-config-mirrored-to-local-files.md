# Nacos 中心配置镜像成本地文件，由官方 SDK 的推送监听驱动

引擎的全局配置（`mcp.json`、`shell.json`、`topics.md`、`refusal.md`）一直是 `agent-data/global` 下的文件，各加载器每次调用都现读。支持 Nacos 时，不改这些加载器：一个同步器在 HTTP 服务的 lifespan 里启动，按四个 `bv_agent_` 开头的 Data ID 取配置：三个镜像成这些文件（`bv_agent_config.json` 拆成 `mcp.json` 和 `shell.json`），之后一切照旧；`bv_agent_env.properties` 不写文件，在启动时写进进程环境变量。监听用官方 `nacos-sdk-python`（gRPC 推送），不自己轮询 HTTP Open API。设置了 `LG_NACOS_ADDR` 才启用，不设置时行为与以前完全一样。

## Considered Options

- **加载器直接读内存缓存**：不碰本地文件，但四处加载器都要改成“先查缓存再读文件”，Nacos 不可用时的回退也要另写一套。
- **HTTP Open API 加定时轮询**：零新依赖，2.5.5 和 3.3.1 都兼容；但 Nacos 的 HTTP Open API 没有监听接口，变更要晚一个轮询周期才生效。
- **镜像成文件 + SDK 监听（采用）**：加载器零改动，最后一次同步的文件就是 Nacos 不可用时的回退，变更推送即到。
- **环境变量放进 Nacos、启动时读一次（采用）**：按需重建模型来热更新改动大得多，不做。

## Consequences

- 启用后，这四个文件以 Nacos 为准：本地手改的同名文件会被覆盖。首次启动时 Nacos 里没有、本地有手写文件的，保持不动；只有“同步器写过、之后在 Nacos 被删”的文件才会被删除，所以同步器要记录自己管理的文件。
- Nacos 连不上时服务照常启动、沿用本地文件，后台每 30 秒重试创建连接；连上之后断线由 SDK 自己重连。账号密码被拒（401/403）要在日志里明确说是鉴权问题。
- 配置变更只影响之后开始的 Run，进行中的 Run 不受影响。
- SDK 走 gRPC，端口是 HTTP 端口加 1000（默认 9848），Docker 和安全组都要放行。依赖多出约 28 个包（grpcio、protobuf、aiohttp、alibabacloud_* 等）。
- SDK 的本地缓存和日志放在 `LG_ROOT/.nacos/` 下，随数据目录走。
- 只有 HTTP 服务连 Nacos；终端模式不连，直接读本地文件。
- 已在 2.5.5 和 3.3.1 上实测读取、推送、删除可用。SDK 在 2.x 上不把名字 `public` 当作公共命名空间，所以映射成空 ID；服务不可达时创建连接不抛异常，第一次读取才失败，启动最多多等约 9 秒。
- 环境变量只接受白名单里的键，真实环境变量优先，启动后的变化只告警。密钥在 Nacos 和 `LG_ROOT/.nacos/cache` 里是明文，这是接受了的取舍。
- `LG_EMBED_MODEL` 也在白名单里。换了 embedding 模型后旧向量不兼容，要在界面里删掉所有文档再重传，否则旧索引会悄悄检索不准。
