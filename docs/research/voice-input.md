# 聊天输入框的语音输入：方案调研

> 后续决定：实际实现采用方案 B，但转写模型是 `qwen3.8-omni-flash` 这个对话模型，走 `/chat/completions` 的 `input_audio`，不走本文推荐的 `/audio/transcriptions`。见 `docs/adr/0006-voice-input-transcribes-through-a-chat-model.md`。本文保持调研时的原貌。

- 调研日期：2026-12-17（下文外部来源均在该日访问）
- 本仓库 commit：`dfe9027ea29bc4d5c52a8430238bf701b3f391bd`；行号均指该 commit 的工作区文件。工作区另有两个未跟踪文件（`.mcp.json`、`docs/research/open-source-knowledge-base.md`），与本文无关。
- 前端依赖：`ai@7.1.5`、`@ai-sdk/react@4.0.201`、`lucide-react ^1.89.0`（`playground/package.json:12-19`）。`lucide-react@1.89.0` 已含 `Mic`、`MicOff`、`LoaderCircle` 图标（本地 `node_modules` 的类型声明里查到）。
- 后端：Python FastAPI；模型经 OpenAI 兼容接口访问，默认 `https://www.dmxapi.cn/v1`（`src/lgagent/models.py:22-29`，`README.md:21-25`）。
- 标注：**未能确认** = 没查到一手来源或没有实测；**推断** = 由来源与代码推出，不是原文。「仅搜索摘要」= 页面本身抓取失败，只读到搜索结果里的摘录。本文不含任何代码改动，草图均为伪代码。
- 来源编号（如 [W3]）见第 8 节。

## 1. 结论摘要

**推荐：方案 B——前端 `MediaRecorder` 录一段音，`POST /transcribe` 到我们自己的后端转写，文字回填 `textarea`，由用户确认后再发送。** 转写后端做成一个可换的小函数，首选 OpenAI 兼容的 `/audio/transcriptions`（沿用 `LG_BASE_URL` 一类的配置），部署在 AWS 上时可换 Amazon Transcribe 同步 API。

理由：

1. **浏览器原生识别的"识别引擎"不是我们能选的，而且各浏览器不同。** Chrome 把音频发给 `https://www.google.com/speech-api/full-duplex/v1`（Chromium 源码 [W8]）；Edge 的实现用 Azure（Microsoft 策略文档 [W10]，仅搜索摘要）；Safari 用与 Siri 相同的引擎，且要求系统开启 Siri 或听写（WebKit [W6][W7]）。Firefox 桌面版 160 起只有本地识别（MDN [W13]）。中国大陆网络与企业内网下这些服务能否连通，**未能确认**（没有一手来源），只能在目标网络里实测。
2. **B 不依赖浏览器的识别引擎**：`MediaRecorder` 在 Safari 14.1 起可用（WebKit [W6]），产出的 `webm`/`mp4`/`ogg` 恰好都在 OpenAI 的输入格式列表（[O1]）和 Amazon Transcribe 同步 API 的格式列表（[A3]）里，前端不用转码。
3. **与本仓库约束相容**：附件只收图片和文本（`playground/src/core/attachments.ts:6-7`，`src/lgagent/attachments.py:11-12,70-93`），方案 B 不碰附件通道和 `CONTEXT.md` 的"附件"定义；文字回填输入框后，`shortcut`/`rule`/`running`/`compacting` 的现有禁用逻辑几乎原样适用。
4. **代价小**：后端一个路由（可复用 `_guarded`、`_read`，不必新增依赖）、前端一个 hook 和一个按钮。

何时换方案：

- 只在 Chrome/Edge/Safari 且能直连其识别服务、要实时出字、不想动后端：先上 **A**（第 5.1 节）。**未能确认** A 在目标网络可用，所以不作为主推。
- 要边说边出字（实时听写）：从 B 升级到流式（Transcribe streaming 等，第 4.3 节），仍是前端采集、后端转发。
- 要把原始音频留给模型（语气、非语言声音）：才考虑 **C**。它要改附件定义、校验、存储、压缩、话题检查，并且要有音频输入的模型，**未能确认** `DMXAPI` 上默认模型是否支持，代价最大。
- 音频不能离开用户机器：A 的 `processLocally`（Chrome 139+、Firefox 160+）或自建 `faster-whisper`；两者对中文的可用性都**未能确认**。

最重要的未确认项：**`DMXAPI`（`LG_BASE_URL`）是否提供可用的 `/v1/audio/transcriptions`、支持哪些模型和价格**——只在搜索摘要里看到 "基于 OpenAI Whisper 模型实现 … `https://www.dmxapi.cn/v1/audio/…`"，文档页抓取超时 [D1]。动手前先用 `curl` 实测一次。

## 2. 现状：本仓库已有机制与约束

### 2.1 输入框与发送

| 事实 | 位置 |
|---|---|
| `Composer` 的 props：`running`、`onSend`、`onStop`、`onCompact`、`canCompact`、`compacting`、`shortcuts` | `playground/src/components/Composer.tsx:7-25` |
| 要求规则：`rule = current?.needsPrompt`；`typed = rule === false ? "" : text.trim()`；`blocked = (!typed && files.length === 0 && !shortcut) \|\| (rule === true && !typed)` | `Composer.tsx:35-37` |
| `send()` 在 `blocked \|\| running \|\| compacting` 时直接返回；发送时 `rule !== false` 才清空并回填 `text` | `Composer.tsx:50-60` |
| Enter 发送，且排除输入法组合输入：`e.key === "Enter" && !e.shiftKey && !e.nativeEvent.isComposing` | `Composer.tsx:62-67` |
| `textarea`（`aria-label="消息"`）受控；`disabled={running \|\| compacting \|\| rule === false}` | `Composer.tsx:100-116`（禁用在 :115） |
| 底栏 `composer-bar`：附件按钮（`disabled={running}`）、"压缩"（`disabled={!canCompact \|\| running \|\| compacting}`）、发送/停止 | `Composer.tsx:117-134`（:119、:122） |
| 快捷方式按钮 `disabled={running \|\| compacting}` | `Composer.tsx:80` |
| `Conversation.send` 把文本与附件拼成 `parts`，调用 `sendMessage`；有快捷方式时先 `host.call("shortcut.resolve")` | `playground/src/components/Conversation.tsx:129-150` |
| `Composer` 只在 `Conversation` 里渲染，回调都靠 props 传入 | `Conversation.tsx:221` |
| `Api.request` 固定带 `X-User-Id`，有 body 时固定 `Content-Type: application/json`、`JSON.stringify` | `playground/src/core/api.ts:40-46` |
| 开发服务器只代理 `/health`、`/sessions`、`/mcp`、`/oauth` | `playground/vite.config.ts:10-15` |
| 页面语言 `zh-CN`（Web Speech 的 `lang` 未设时的默认来源，见 [W4]） | `playground/index.html:2` |

### 2.2 附件与后端是否接受音频

| 事实 | 位置 |
|---|---|
| 前端预检：最多 5 个、每个 ≤ 5 MB；类型只有图片（`.png .jpg .jpeg .webp .gif`）和文本类扩展名；注释写明这些是引擎默认值的拷贝，要同时改 | `attachments.ts:3-8,15-20` |
| 前端把文件读成 base64，放进 `data:` URL 的 `file` 部件发送 | `attachments.ts:22-27`；`Conversation.tsx:146-147` |
| 后端校验 `check()`：文本类必须是 UTF-8，图片类按文件头嗅探，其余一律 `is not a supported type` → **音频目前会被拒绝** | `src/lgagent/attachments.py:70-93` |
| 后端只认 `data:...;base64,` 形式的 `file` 部件 | `src/lgagent/ui_stream.py:244-252` |
| 发给模型时：文本内联，**其余一律当图片**（`image_url`）——新增音频类型必须先加分支，否则会被当成图片发出 | `attachments.py:137-154` |
| 同一个 `with_attachments` 还被压缩和话题检查读取 | `src/lgagent/compaction.py:10,60`；`src/lgagent/topics.py:13,102` |
| `/chat` 请求体上限 = `max_attachments × max_attachment_bytes × 4/3 + 64 KiB` | `src/lgagent/server.py:316` |
| 术语"附件"限定为"图片或文本类" | `CONTEXT.md:30-32` |

### 2.3 模型与宿主页面

- 模型是 `ChatOpenAI` 的子类，指向 `LG_BASE_URL`（默认 DMXAPI），默认模型 `deepseek-v4.1-flash-1017`（`models.py:6-29`）。该模型是否接受音频输入，**未能确认**。README 已要求话题检查模型"能看图"（`README.md:25,152`），音频方案会再加一个同类要求。
- 后端已有"整段读请求体并限长"的工具：`_read(request, limit)`（`server.py:143-155`）；用户头校验与错误映射在 `_guarded`（`server.py:199-211`）；路由登记在 `routes` 列表（`server.py:388-411`）；`SMALL_BODY` 等常量在 `server.py:218-220`。
- **宿主页面传输**：测试阶段是 `window.open(chatUrl, "lgagent-chat")`，聊天是独立的顶层窗口（`docs/host-bridge.md:46`）。宿主 nginx 带 `Cross-Origin-Opener-Policy: same-origin`，部署环境不能用 `window.open`；备选是 iframe，要改 CSP（`docs/host-bridge.md:50`；`docs/adr/0004-host-page-registers-its-own-shortcuts-and-actions.md:17`）。
  - 现在（独立窗口）：麦克风权限按聊天自己的 origin 申请，没有 iframe 权限问题。
  - 将来若改成 iframe：`getUserMedia` 只有顶层文档能申请，除非外层用 Permissions Policy 明确放行；`<iframe allow="microphone">` 是 MDN 给的写法，`Permissions-Policy: microphone` 的默认白名单是 `self`（[W15][W16]）。Web Speech 的 `start()` 同样要先"请求 microphone 权限"（规范 [W4]）。
- 后端依赖里没有 `boto3`；`.venv` 里有 `openai 3.63.0`、`httpx`、`python_multipart`（`pyproject.toml:6-17` 未直接声明，**推断**为 `langchain-openai` 等的传递依赖；以 `uv lock` 为准）。

## 3. 浏览器原生方案：Web Speech API（`SpeechRecognition`）

### 3.1 兼容性（以 MDN browser-compat-data `main` 为准；caniuse 的差异单列）

| 浏览器 | BCD 数据 [W3] | 补充 |
|---|---|---|
| Chrome（桌面） | 无前缀 139+；`webkit` 前缀 33+ | 前缀版本的备注：要通过 web 服务器访问才能识别（即不能 `file://`） |
| Chrome Android | 与桌面镜像；但 `continuous` "可设置但无效"（crbug 41297427）；`processLocally`/`available`/`install` 不支持 | |
| Edge | 镜像 Chrome（139+，前缀 79+） | **实际行为存疑**：BCD 仓库 issue #22126 里有人报告 Edge 不返回结果或报 `language-not-supported`；Edge 开发者在 2025-05/07 回复"ARM 设备上组件没有下发，正在重写"（[W12]，仍为 open）。caniuse 对 Edge 全版本标"不支持"（[W5]），与 BCD 冲突 |
| Firefox 桌面 | 160+（无前缀与 `webkit` 前缀都有） | MDN 发布说明：Firefox 160（2026-11-10 发布）起桌面端可用，**只有本地识别，没有云端识别**，40 种语言，Android 不支持（[W13]）。`speechstart`/`speechend` 事件"从不触发"、`phrases` 与 `unspokenPunctuation` 无效（[W3]）。caniuse 对 Firefox 22–165 仍标"默认禁用"（[W5]），与 MDN 冲突，**以 MDN 发布说明为准，未实测** |
| Safari / iOS | `webkit` 前缀，macOS 14.1+、iOS 14.5+；`continuous` 在 14.1–16 为"`false` 时仍返回多条结果"，17+ 正常；无 `processLocally` | 要求在系统里开启 Siri 或听写（[W6][W7]）；`SFSafariViewController` 和"添加到主屏幕"的 web app 里不可用（WebKit bug 225298，2021 年的回复，状态 RESOLVED LATER，**现状未能确认**）。caniuse 备注同样要 Siri（[W5]） |
| Electron | — | GitHub issue #46143：识别立刻报 `network` 错误；评论者推断依赖 Chrome/Edge 构建里的专有语音服务（用户评论，不是维护者结论）（[W14]）。**推断**：与 Chromium 源码里请求带 `google_apis::GetAPIKey()` 一致（[W8]） |

### 3.2 与我们相关的行为

- **安全上下文**：`SpeechRecognition` 标了 `[SecureContext]`（规范 [W4]），即 HTTPS 或 `localhost`。本地开发 `http://localhost:5173` 可用；部署环境是否 HTTPS，仓库里**未能确认**。
- **权限与提示**：规范要求只在用户明确同意下开始，且浏览器要给出录音指示（[W4]）；没权限时触发 `error`，代码 `not-allowed`。Chrome 可用企业策略 `AudioCaptureAllowed`/`AudioCaptureAllowedUrls` 禁用（见 Chromium 源码里的 policy 注释 [W8]）；Edge 可用 `SpeechRecognitionEnabled` 禁用（[W10]）。**企业内网里这类策略是否开启，未能确认。**
- **云端依赖**：
  - Chrome：音频以 HTTP 流发往 `https://www.google.com/speech-api/full-duplex/v1`，流量注释写明 "destination: GOOGLE_OWNED_SERVICE"，不带 cookie（[W8]）。
  - Edge：`SpeechRecognitionEnabled` 策略文档写 "uses Azure Cognitive Services, so voice data leaves the machine"（[W10]，仅搜索摘要）；Edge 另有本地模型，需 Canary/Dev 150+ 并手动开 flag，支持语言 en-US/de-DE/it-IT/pt-PT/es-ES/ko-KR，**不含中文**（[W11]，页面更新于 2026-11-23）。
  - Safari：Siri 同款引擎（[W6]）；是否在设备上处理，**未能确认**。
  - 通用：规范明说 `processLocally` 为 `false`（默认）时"语音数据可能发往远端服务器"（[W4][W2]）。
- **`processLocally`**：Chrome/Edge 139+、Firefox 160+ 支持；Safari 不支持（[W3]）。需要语言包，`available()`/`install()` 检查与下载；没装语言包时 `start()` 触发 `service-not-allowed`（[W2]）。**中文（`zh-CN`）语言包在各浏览器是否提供，未能确认**（Edge 文档列表里没有；Firefox 只说 "40 种语言" 没列名单；Chrome 的列表没查到一手来源）。
- **中文**：`lang` 取 BCP 47 标签，未设时用文档根元素的 `lang`（规范 [W4]）；本仓库是 `zh-CN`（`index.html:2`）。MDN 建议显式设置 `lang`（[W2]）。云端识别对 `zh-CN` 的支持范围，没有找到各厂商一手列表，**未能确认**（WebKit 只写"50 多种语言和方言"[W6]）。
- **`continuous` / `interimResults`**（规范 [W4]）：`continuous=false` 时最多一个 final 结果，适合"一句话"；`true` 时可有多个 final 结果，适合听写。`interimResults=true` 才有 `isFinal=false` 的临时结果，且 `continuous` 不影响临时结果。Chromium 在 `continuous=false` 时给服务端加 `endpoint=1`，由服务端判句尾（[W8]）。**一次会话的最长时长和自动结束的静音阈值，未能确认**。
- **网络失败的表现**：Chromium 在上/下行流出错时报 `network`（`AbortWithError`），状态码里还有 `language-not-supported`、`service-not-allowed`（[W8]）。大陆/内网连不上时用户看到的就是 `network` 错误。

### 3.3 已知坑小结

1. 各浏览器的引擎和失败方式不同（Google / Azure / Apple / 本地），同一台机器换浏览器结果就变。
2. Safari 要用户先开 Siri/听写；PWA/`SFSafariViewController` 不可用。
3. Firefox 本地识别：事件不全（`speechstart/end` 不触发）、语言包可用性未确认。
4. Edge 在部分设备（如 ARM Mac）上不可用（[W12]）。
5. Electron/自编译 Chromium 没有 API Key，大概率报 `network`（见 3.1 的推断）。
6. 隐私：Chrome/Edge 默认把语音发到第三方云。

## 4. 录音 + 服务端转写

### 4.1 采集

- **API**：`navigator.mediaDevices.getUserMedia({ audio: true })` → `MediaRecorder`。`getUserMedia` 只在安全上下文可用，非安全上下文里 `navigator.mediaDevices` 是 `undefined`；每次都需用户授权；浏览器要显示录音指示（[W15]）。
- **格式**：`new MediaRecorder(stream, { mimeType })` 的 `mimeType` 默认空串，由浏览器自选容器和编码；用 `MediaRecorder.isTypeSupported()` 探测（[W17][W18]）。WebKit 只写"用平台默认编码"（[W6]）。**Chrome 默认产出 `audio/webm;codecs=opus`、Safari 默认产出 `audio/mp4` 的说法，本次没有一手来源，未能确认**；做法是按候选列表探测，并把 `recorder.mimeType`/`blob.type` 原样带给服务端。
- **上传方式**：`fetch` 以 `Blob` 作为请求体（`Content-Type` 取 `blob.type`）；本仓库已有的 `_read(request, limit)` 就是整段读体并限长（`server.py:143-155`），不需要 `multipart`。
- **大小**：Opus 码率这里没有一手数据，**未能确认**；按 5 MB（引擎现有上限 `max_attachment_bytes`，`engine.py:190-191`）与服务商的 25 MB 上限（见下）取小者即可，客户端同时限制最长录音时间（如 60 秒）。

### 4.2 服务端候选

| 候选 | 中文 | 输入格式与上限 | 流式 | 价格 | 部署 / 备注 | 来源 |
|---|---|---|---|---|---|---|
| **OpenAI 兼容 `/audio/transcriptions`**（模型 `gpt-transcribe`） | 官方参数里有 `languages`（ISO-639-1）；**中文准确率官方数字未能确认** | `flac mp3 mp4 mpeg mpga m4a ogg wav webm`（[O1]）；文件 ≤ 25 MB（官方页面搜索摘要 [O3]，页面本身 403 未能抓取） | `stream=true` 走 SSE，但 `whisper-1` 不支持（[O1]） | **未能确认**官方价；第三方文章引用官方模型页写 $0.0045/分钟（二手，不作依据）（[O4]） | 与现有 `openai` 包和 OpenAI 兼容网关同形。⚠ `whisper-1`、`gpt-4o-transcribe`、`gpt-4o-mini-transcribe` 等旧模型"宣布 2027-02-26 停服"（[O1][O2]），**不要把旧模型名写死为默认值** | [O1][O2][O3][O4] |
| **DMXAPI 的 STT**（`LG_BASE_URL` 同一家） | **未能确认** | **未能确认** | **未能确认** | **未能确认** | 搜索摘要称"基于 OpenAI Whisper 模型，`https://www.dmxapi.cn/v1/audio/…`"，另有 `qwen3.8-omni-flash` 的音频理解（STT）页；页面抓取超时 | [D1] |
| **Amazon Transcribe 同步 API `TranscribeAudio`**（2026-11-20 发布） | `zh-CN`、`zh-TW`、`zh-HK` 在支持列表内；官方未给准确率 | `WAV MP3 FLAC M4A MP4 Ogg WebM AMR`；0.5 秒–1 小时；内联 ≤ 25 MB、S3 ≤ 500 MB | 否（整段进、整段出，"秒级"返回，**延迟数值未能确认**） | $0.0070/分钟，按秒计 | 区域列表不含中国区（含东京、新加坡等）；需要 `boto3`（本仓库没有）；博文明说默认可能用输入内容改进服务，可经 Organizations 策略退出 | [A3] |
| **Amazon Transcribe 流式** | `zh-CN` 流式支持；Ningxia（`cn-northwest-1`）区域的流式限制只对带 `*` 的语言写了，`zh-CN` 无星号 | **流式要求的编码未能确认**（本次没读） | 是 | 定价页示例：流式 $0.01/分钟、批量 $0.006/分钟（美东、第一档，有阶梯；表格本身未渲染，数字取自页面的示例） | HTTP/2 或 WebSocket；PCM 转码的需求**未能确认** | [A1][A2] |
| **Amazon Bedrock** | `AudioBlock` 有 `webm/ogg/mp4/opus…` 等格式（[A4]），但**哪些模型接受音频输入，未能确认**。Nova 1 的理解模型输入是文本/图/视频（[A5]）；Nova Sonic 是语音对话模型，语言不含中文（英/法/意/德/西）（[A5]）；Nova 2 Sonic 写"七种语言"但未列名单，**未能确认**。Bedrock Data Automation 有音频转写，但是异步、基于 S3 的作业（[A6]） | — | — | — | **结论：Bedrock 上没有找到一手来源证明有适合"短句转写"的直接入口；要在 AWS 上做，用 Transcribe** | [A4][A5][A6] |
| **自建 `faster-whisper`**（MIT） | Whisper 官方 README 有按语言的 WER/CER 图（`large-v3`、Common Voice 15 与 FLEURS），**图中中文的数值本次没读** | 解码用 PyAV，不用装 ffmpeg；`openai-whisper` 才需要 ffmpeg | 否（官方 README 的社区集成里有 WhisperLive 等"近实时"项目，未评估） | 自己出机器 | 官方基准（13 分钟音频）：`large-v2` fp16 在 RTX 3070 Ti 上 1m03s、4.5 GB 显存；`small` int8 在 i7-12700K CPU 上 1m42s、1.5 GB 内存。**推断**：折合约 0.08× 与 0.13× 实时；基准音频的语言未说明，不代表中文短句延迟；需要 GPU 驱动/模型分发，运维最重 | [L1][L2] |
| **阿里云百炼 Paraformer / Fun-ASR** | Paraformer 支持中文（普通话及多种方言）、英日韩德法俄 | 文档页未读到格式限制，**未能确认** | 有实时（WebSocket）与录音文件两种 | 定价页（仅搜索摘要）：`paraformer-v2` 文件 $0.000012/秒（约 $0.0007/分钟）；`paraformer-realtime-v2` $0.000035/秒（约 $0.0021/分钟）；`fun-asr-realtime`（国际站）$0.00009/秒（约 $0.0054/分钟）；每分钟数为**推断**（×60） | Paraformer 只在"中国（北京）"地域可用；要另建云账号和密钥 | [C1] |
| **讯飞语音听写（流式版）** | 中文普通话与英文 | `pcm`、`speex`、`speex-wb`、`mp3`（仅中文普通话与英文），采样率 16k/8k、16 bit、单声道；单次最长 60 秒 | 是（WebSocket） | **未能确认** | **推断**：浏览器的 `webm/opus`、`mp4` 不在列表内，前端要先解码并重采样成 PCM，改动明显更大 | [C2] |

> 延迟与中文准确率：本节没有任何一手的中文端到端延迟或 CER 数字（只有 Whisper README 的图和 faster-whisper 的英文量级基准），**不要据此做选型承诺，选型前用 20–30 条真实业务语料自测**。

### 4.3 流式与非流式

- 本场景的主形态是"按住/点一下说一两句 → 出字 → 编辑 → 发送"。Transcribe 的博文对这类场景给出的建议是：**用户一轮话说完再处理（push-to-talk、语音便签、轮流式助手）用同步 API；需要边说边反应（打断）才用流式**（[A3]）。
- 若要求"边说边出字"：浏览器 Web Speech 自带临时结果（`interimResults`），云端流式 ASR 则要前端把音频切块（`MediaRecorder.start(timeslice)`，[W17] 页面有 `requestData`/`timeslice`）经 WebSocket 转发，后端要保持长连接，工作量明显高于一次性上传。

## 5. 接入草图

共同点：语音只负责"往 `textarea` 里写字"，发送仍走现有 `send()`，所以附件、快捷方式、Run 的语义不变。下面按需要改的文件、依赖、禁用状态、IME、移动端、测试逐项列出。

### 5.1 方案 A：纯前端 Web Speech，填入 `textarea`

```
// playground/src/core/speech.ts
const Ctor = window.SpeechRecognition ?? window.webkitSpeechRecognition   // 无则整个功能不显示
export const speechSupported = () => !!Ctor

// useDictation(onText, { lang: "zh-CN" })
rec = new Ctor(); rec.lang = "zh-CN"; rec.continuous = false; rec.interimResults = true
rec.onresult = e => {
  for (i = e.resultIndex; i < e.results.length; i++)
    e.results[i].isFinal ? commit(e.results[i][0].transcript) : setInterim(e.results[i][0].transcript)
}
rec.onerror = e => setProblem(messageOf(e.error))      // not-allowed / network / service-not-allowed / language-not-supported
rec.onend  = () => setListening(false)

// Composer: 麦克风按钮 onClick = listening ? rec.stop() : rec.start()
commit(t) => setText(prev => prev + t)
```

| 项 | 内容 |
|---|---|
| 要改的文件 | `Composer.tsx`（加按钮与 `useDictation`，约 +30 行）；新增 `core/speech.ts`；`styles.css`（按钮沿用 `.composer-button`，`:526`）；`Composer.test.tsx` 加用例 |
| 新依赖 | 无（`Mic`/`MicOff` 图标 `lucide-react` 已有） |
| 后端 | 无改动 |
| 禁用状态 | 按钮 `disabled={running \|\| compacting \|\| rule === false}`，与 `textarea`（`Composer.tsx:115`）一致，因为语音写入的就是它。组件里监听这个条件：变为 true 时调用 `rec.abort()` 丢弃（`resume`、压缩可能在录音时开始，见 `Conversation.tsx:152-155,179-189`）。`rule === true` 时 `blocked` 仍要求有文字（`:37`），语音填入即满足 |
| 发送与录音 | 录音中点发送/按 Enter：先 `rec.stop()` 等 final 再发，或录音中禁用发送。**临时结果不要写进 `text`**，另放一个只读的提示行，否则 `blocked`（`:37`）会基于未确认文字 |
| IME | `Composer.tsx:63` 只处理键盘 Enter。语音结果经 `setText` 写入，若此时用户正在用输入法组合输入，受控 `value` 被改写**可能**打断组合（**推断**，未实测）。做法：给 `textarea` 加 `onCompositionStart/End` 记录状态，组合期间缓存识别结果、`compositionend` 后再写入 |
| 移动端 | `.composer textarea { font-size: 16px }` 在 `styles.css:538`；按钮不是输入控件，不受影响。`.composer-bar` 是 `space-between`（`:525`），第 4 个子元素会改变排布，应把麦克风与附件按钮包在同一个左侧容器里。Chrome Android 的 `continuous` 无效（[W3]），所以统一用 `continuous=false` 一句一次；Safari 的 PWA/主屏 web app 不可用，要隐藏按钮并给提示 |
| 可测试性 | jsdom 31.0.1 的 `lib` 里没有 `SpeechRecognition`/`MediaRecorder`/`getUserMedia`（本地 grep 验证，2026-12-17）。把识别器做成 `useDictation(factory)`，`Composer` 通过 prop（默认 `() => new Ctor()`）注入；测试里传入 FakeRecognition，手动调用 `onresult`/`onerror`/`onend`，不必全局 stub。不支持时断言 `queryByRole("button", { name: "语音输入" })` 为空。测试文件沿用 `// @vitest-environment jsdom`（`Composer.test.tsx:1`；`vite.config.ts:17` 默认环境是 node） |
| 风险 | 第 3 节的全部：引擎因浏览器而异、大陆/内网连通性未能确认、Chrome/Edge 默认走第三方云、无法控制中文准确率 |

### 5.2 方案 B：前端录音 → `POST /transcribe` → 文字回填 `textarea`（推荐）

```
// 前端 playground/src/core/recorder.ts
pickMime() = ["audio/webm;codecs=opus", "audio/mp4", "audio/ogg;codecs=opus"].find(MediaRecorder.isTypeSupported)   // 都不支持就不显示按钮
record() -> { stop(): Promise<Blob>, cancel() }       // getUserMedia → MediaRecorder；60 秒到点自动 stop；结束后 track.stop() 释放麦克风

// Api（api.ts）
transcribe(blob): fetch("/transcribe", { method: "POST", headers: { "X-User-Id": user(), "Content-Type": blob.type }, body: blob }) -> { text }
//   现有 request() 固定 JSON（api.ts:40-46），需放宽 body 类型，或单独写一个方法并复用 errorText/HttpError

// Composer 的麦克风按钮：idle → recording → transcribing → idle
onStop: blob = await recorder.stop(); setState("transcribing")
        { text: t } = await props.onTranscribe(blob)          // onTranscribe 经 Conversation 从 App 传下来
        setText(prev => join(prev, t)); textarea.focus()
```

```python
# 后端 src/lgagent/server.py（示意）
@_guarded
async def transcribe(request: Request, user_id: str) -> Response:
    audio = await _read(request, engine.max_attachment_bytes)      # 复用整段读体 + 限长，超限 → BodyTooLarge
    kind = sniff_audio(audio)                                       # 看文件头，不信 Content-Type（对应 attachments.sniff_image 的做法）
    if kind is None: raise BadRequest("not a supported audio format")
    text = await stt(audio, kind)                                   # 可换的一个函数：OpenAI 兼容 / Transcribe / faster-whisper
    return JSONResponse({"text": text})
# routes 增加: ("/transcribe", transcribe, ["POST"], None)           # server.py:388-411
```

| 项 | 内容 |
|---|---|
| 要改的文件 | 前端：新增 `core/recorder.ts`；`core/api.ts`（`transcribe`、放宽 `request` 的 body）；`Composer.tsx`（按钮、状态、新 prop `onTranscribe`）；`Conversation.tsx:221`（透传）；`App.tsx` 或 `useChat.ts`（把 `api.transcribe` 接到 `Conversation`）；`vite.config.ts:10-15`（代理加 `/transcribe`，否则开发服务器不转发）；`styles.css`。后端：`server.py`（路由与处理函数）；新增 `src/lgagent/stt.py`（转写函数与音频嗅探）；`README.md`（环境变量表 `:21-25` 加 STT 配置） |
| 新依赖 | 前端无。后端：OpenAI 兼容路线用已有的 `openai`/`httpx`（**推断**为传递依赖，建议在 `pyproject.toml:6-17` 里显式声明）；Transcribe 路线加 `boto3`；`faster-whisper` 路线加它和模型文件 |
| 配置 | 例如 `LG_STT_BASE_URL`、`LG_STT_API_KEY`、`LG_STT_MODEL`（缺省取 `LG_BASE_URL`/`DMXAPI_API_KEY`）。**模型名不写死 `whisper-1`**（旧模型 2027-02-26 停服 [O1]）；未配置时路由返回 404/501，前端据此隐藏按钮（也可由 `/health` 或单独的能力接口告知，须再加一个读接口） |
| 禁用状态 | 同 A：`disabled={running \|\| compacting \|\| rule === false}`；上述条件在录音/转写中变为 true 时 `cancel()` 并丢弃结果（转写返回后再检查一次，避免旧结果写入已禁用的输入框）。`transcribing` 状态下发送按钮禁用或先等待，避免"文字尚未回填就发送" |
| 直接发送 | 默认**只回填、不自动发**，让用户确认。若要"说完直接发"：仅在没选快捷方式时，转写完成后调用 `send(text)`；注意现有 `send()` 读的是闭包里的 `text`（`Composer.tsx:50-52`），要改成可传参，否则会发出旧值 |
| IME | 同 A，写入点是 `setText`（异步，在 `await` 之后）。组合期间缓存、`compositionend` 后再写；`Enter` 逻辑不变（`:63`） |
| 移动端 | 同 A。iOS/Android 浏览器都要在用户点击的回调里同步发起 `getUserMedia`（即点击后直接调用，不要先 `await` 其它请求）；这一点**未能在一手来源确认**，写在这里作为实现注意事项并在真机验证。录音期间按钮变为"停止"，触控区沿用 `.composer-button` 的 38×38（`styles.css:526`） |
| 可测试性 | 前端：`recorder` 做成可注入的工厂（同 A），测试里 FakeRecorder 返回固定 `Blob`；或 `vi.stubGlobal("MediaRecorder", Fake)` 加 `Object.defineProperty(navigator, "mediaDevices", { value: { getUserMedia: vi.fn() } })`（jsdom 都没有）。转写走 `Api` 的 `fetcher` 注入点（`api.ts:37`，已有同类测试的做法）。后端：沿用 `tests/http_helpers.py:15` 的 `httpx.ASGITransport` 方式，`stt` 用假函数替换，覆盖：无 `X-User-Id` → 401、超限 → 413（`_REFUSALS`，`server.py:119-121`）、非音频 → 400、成功 → `{text}` |
| 隐私/合规 | 音频先到我们的后端，再到转写服务商。要在界面上说明；日志里不要记录音频或转写全文；不落盘（本草图没有存储，与 `AttachmentStore` 无关） |

### 5.3 方案 C：音频作为附件，直接发给支持音频输入的模型

```
前端: IMAGE_EXTENSIONS/TEXT_EXTENSIONS 旁加 AUDIO_EXTENSIONS；录音 → File("voice.webm") → 走现有 readFile/附件 chip
Conversation.send: 附件 parts 的 mediaType 对音频要正确（mimeOf 现在只会给 image/* 或 text/plain，attachments.ts:32-35）
后端: attachments.check(): 加音频分支（扩展名 + 文件头嗅探）；StoredAttachment.mime = "audio/webm" 等
      with_attachments(): 新增音频分支，按所选模型的格式发送（OpenAI 兼容 chat 的音频内容块格式未核实）；否则现在会落到 else 当成 image_url（attachments.py:152-154）
      compaction.py:60 与 topics.py:102 也读附件 → 这两处的模型也要能处理音频，或把音频降级成占位文字
CONTEXT.md: "附件"改为含音频；前后端的限额拷贝要同时改（attachments.ts:3-5 的注释）
```

| 项 | 内容 |
|---|---|
| 要改的文件 | 前端：`attachments.ts`、`Composer.tsx`、`Conversation.tsx:146`；后端：`attachments.py`（`check`、`with_attachments`）、可能还有 `compaction.py`、`topics.py`；`CONTEXT.md`；`tests/test_attachments.py` 等 |
| 新依赖 | 无，但需要**支持音频输入的模型**。默认模型是否支持**未能确认**；Bedrock `AudioBlock` 有格式列表，但哪些模型接受**未能确认**（[A4]） |
| 禁用状态 | 与附件一致：附件按钮 `disabled={running}`（`Composer.tsx:119`）。语音附件不受 `rule === false` 影响的话要另行决定（`rule === false` 时附件仍可发，`:36-37`） |
| IME | 不涉及（不写入 `textarea`） |
| 移动端 | 同 B 的录音注意事项 |
| 测试 | 前端同 B；后端要补音频的校验、存储、`with_attachments`、压缩与话题检查的用例 |
| 风险 | 音频进入检查点之外的 `attachments` 表（`attachments.py:15-25`），随 Session 保存；5 MB 上限与 base64 膨胀（`server.py:316`）；模型每次读到这条消息都要重新处理音频，成本与延迟随历史累积（`CONTEXT.md:30-32`："模型每次读到这条消息时才看到文件内容"）；转写文字用户看不到、改不了 |

### 5.4 三个方案对比

| | A：Web Speech | B：录音 + `/transcribe`（推荐） | C：音频附件 |
|---|---|---|---|
| 改动量 | 前端约 1 个 hook | 前端 hook + `api.ts` + 后端 1 路由 + 1 个转写函数 | 前后端附件链路全改 |
| 新依赖 | 无 | 无（或 `boto3`/`faster-whisper`） | 需要音频模型 |
| 浏览器覆盖 | Chrome/Edge/Safari/Firefox 各有限制（3.1） | 凡有 `MediaRecorder` 与 `getUserMedia` 的浏览器；Safari 14.1+（[W6]） | 同 B |
| 云端 | 由浏览器决定（Google/Azure/Apple/本地） | 由我们选 | 由模型服务商决定 |
| 实时出字 | 有（`interimResults`） | 无（说完再出字）；要实时需升级流式 | 无 |
| 中文准确率可控 | 否 | 可换服务商，自测 | 取决于模型 |
| 与现有禁用/规则的交互 | 同 B | 同 A | 走附件的规则 |
| 隐私 | 音频发往浏览器厂商的云 | 音频发往我们的后端和转写服务商 | 音频存进 SQLite 并发给模型 |

## 6. 推荐与升级路径

**推荐 B，第一版只做"点一下开始、再点一下结束 → 回填输入框"，不自动发送，不做流式。**

- 理由见第 1 节；补充一点：本仓库是 PoC，模型本来就经第三方网关访问（`models.py:24`），再加一个同类的转写调用，没有引入新的信任边界。
- **先做两个 30 分钟的实测再动手**：（1）用 `curl` 对 `LG_BASE_URL` 试 `/audio/transcriptions`；（2）在目标网络里用 Chrome/Edge 打开 MDN 的 speech color changer 示例（`https://mdn.github.io/dom-examples/web-speech-api/speech-color-changer/`）把 `lang` 改成 `zh-CN`，看是否出 `network` 错误。第 2 项如果通，方案 A 就是零后端成本的备选；不通，就确认只能走 B。
- **升级到流式**：用户明确要"边说边出字"。前端 `MediaRecorder.start(timeslice)` 切块，后端开 WebSocket 转发到流式 ASR；此时才值得评估 Transcribe 流式、Paraformer 实时等。
- **升级到 C**：确实需要让模型听到原始音频（语气、环境声、说话人），并且已确认主模型与话题检查模型都支持音频输入。
- **改走本地/自建**：合规要求音频不出内网。`faster-whisper` 部署在后端侧，`stt()` 换实现，前端不变；这是 B 的好处。
- **改为 A 为主**：用户群固定在能直连识别服务的 Chrome/Edge 上，且接受音频发往 Google/Microsoft，并要求零后端改动。

## 7. 风险与未确认项

风险：

- **麦克风权限与 iframe**：独立窗口时没有问题；将来改 iframe 要给 `allow="microphone"`，宿主 nginx 的 `Permissions-Policy` 不能禁用麦克风（默认白名单 `self`，[W16]）。
- **HTTPS**：非安全上下文里 `navigator.mediaDevices` 为 `undefined`（[W15]）。部署地址是 HTTP 的话 B 和 A 都不能用，要先确认。
- **音频隐私**：B 把用户语音交给后端与第三方；要在界面上提示，日志不要记录内容。
- **滥用与成本**：`/transcribe` 按调用计费，且不属于任何 Session，当前后端没有限流。至少限制单次时长/大小，**限流方案本调研没有展开**。
- **转写服务商的版本寿命**：OpenAI 旧转写模型 2027-02-26 停服（[O1][O2]）；模型名走配置。
- **输入法**：语音写入与输入法组合输入的冲突是推断，需要真机验证（Windows 微软拼音、macOS、iOS 键盘）。

未能确认：

1. **`DMXAPI` 是否提供可用的 STT 接口、模型、价格**（[D1] 只有搜索摘要，抓取超时）。
2. **OpenAI 官方价与 25 MB 上限的原页面**：`platform.openai.com`、`developers.openai.com`、`openai.com/api/pricing` 抓取均 403；价格只见于第三方转引（[O4]），上限只见于搜索摘要（[O3]）。
3. **Chrome/Edge/Safari/Firefox 对 `zh-CN` 的云端与本地识别支持**：没有一手语言列表；Edge 本地模型列表不含中文（[W11]）；Firefox "40 种语言"无名单（[W13]）。
4. **中国大陆网络、企业内网下 Chrome→Google、Edge→Azure、Safari→Apple 的连通性**。
5. **各浏览器 `MediaRecorder` 的默认 `mimeType`**（尤其 Safari 是否为 `audio/mp4`）。
6. **Web Speech 单次会话的最长时长与静音自动结束的阈值**。
7. **Safari 的"主屏 web app/`SFSafariViewController` 不可用"现状**：只有 2021 年的 WebKit 回复，bug 状态 RESOLVED LATER（[W7]）。
8. **Firefox 160 是否默认启用**：MDN 发布说明与 caniuse 冲突（[W13][W5]）。
9. **各 ASR 服务的中文准确率、端到端延迟**：没有一手数据。
10. **Amazon Transcribe 流式要求的音频编码；`TranscribeAudio` 在中国区是否可用**（博文区域列表不含）。
11. **Bedrock 上哪些模型能在 `Converse` 里接受 `AudioBlock`；默认模型 `deepseek-v4.1-flash-1017` 是否接受音频**。
12. **讯飞听写的价格；阿里云百炼各模型的输入格式限制**。
13. **本仓库部署环境是否 HTTPS、是否有 `Permissions-Policy`**。
14. 本调研没有安装或运行任何新代码，也没有在任何浏览器里实测录音或识别；所有结论基于文档、源码阅读，以及本地对 jsdom 的 grep。

## 8. 来源列表

**本仓库（`C:\Users\daneding\projects\langgraph-poc\`）**

`playground/src/components/Composer.tsx`、`Conversation.tsx`、`Composer.test.tsx`；`playground/src/core/attachments.ts`、`api.ts`；`playground/src/styles.css`；`playground/index.html`；`playground/vite.config.ts`；`playground/package.json`；`src/lgagent/attachments.py`、`server.py`、`ui_stream.py`、`models.py`、`engine.py`、`compaction.py`、`topics.py`；`tests/http_helpers.py`；`README.md`；`CONTEXT.md`；`docs/host-bridge.md`；`docs/adr/0004-host-page-registers-its-own-shortcuts-and-actions.md`；`docs/research/side-panel-updates.md`（格式参考）。`playground/node_modules/jsdom@31.0.1`：对 `lib` 目录 grep `SpeechRecognition|MediaRecorder|getUserMedia`，无匹配。

**Web Speech 与浏览器（2026-12-17 访问）**

- [W1] MDN `SpeechRecognition`（页面最后修改 2026-11-16）：`https://developer.mozilla.org/en-US/docs/Web/API/SpeechRecognition`
- [W2] MDN Using the Web Speech API：`https://developer.mozilla.org/en-US/docs/Web/API/Web_Speech_API/Using_the_Web_Speech_API`（云端/本地、`processLocally`、`available`/`install`、`service-not-allowed`）
- [W3] MDN browser-compat-data `api/SpeechRecognition.json`（`main`）：`https://raw.githubusercontent.com/mdn/browser-compat-data/main/api/SpeechRecognition.json`
- [W4] Web Speech API 规范（Draft Community Group Report，2026-10-27）：`https://webaudio.github.io/web-speech-api/`（`[SecureContext]`、安全与隐私、`lang`/`continuous`/`interimResults`/`processLocally`、错误码、`start()` 请求 microphone 权限）
- [W5] caniuse Speech Recognition API：`https://caniuse.com/speech-recognition`
- [W6] WebKit 博客 Safari 14.1：`https://webkit.org/blog/11648/new-webkit-features-in-safari-14-1/`（Siri 同款引擎、需启用 Siri、50 多种语言、`MediaRecorder`）
- [W7] WebKit bug 225298：`https://bugs.webkit.org/show_bug.cgi?id=225298`
- [W8] Chromium 源码 `content/browser/speech/network_speech_recognition_engine_impl.cc`（`main`）：`https://raw.githubusercontent.com/chromium/chromium/main/content/browser/speech/network_speech_recognition_engine_impl.cc`（服务地址、流量注释、`endpoint`、错误映射、策略）
- [W9] Chrome 139 发布说明（仅搜索摘要）：`https://developer.chrome.com/blog/new-in-chrome-139`
- [W10] Microsoft Learn `SpeechRecognitionEnabled`（仅搜索摘要）：`https://learn.microsoft.com/en-us/deployedge/microsoft-edge-policies/speechrecognitionenabled`
- [W11] Microsoft Edge 文档 SpeechRecognition API 本地模型（更新于 2026-11-23）：`https://learn.microsoft.com/en-us/microsoft-edge/web-ai/speech-recognition-api`
- [W12] BCD issue #22126：`https://github.com/mdn/browser-compat-data/issues/22126`
- [W13] MDN Firefox 160 发布说明：`https://developer.mozilla.org/en-US/docs/Mozilla/Firefox/Releases/160`
- [W14] Electron issue #46143：`https://github.com/electron/electron/issues/46143`（仅搜索摘要）
- [W15] MDN `getUserMedia()` 源文：`https://raw.githubusercontent.com/mdn/content/main/files/en-us/web/api/mediadevices/getusermedia/index.md`
- [W16] MDN `Permissions-Policy: microphone` 源文：`https://raw.githubusercontent.com/mdn/content/main/files/en-us/web/http/reference/headers/permissions-policy/microphone/index.md`
- [W17] MDN `MediaRecorder()` 构造函数源文与接口页源文：`https://raw.githubusercontent.com/mdn/content/main/files/en-us/web/api/mediarecorder/mediarecorder/index.md`、`.../mediarecorder/index.md`
- [W18] MDN `MediaRecorder.isTypeSupported()` 源文：`https://raw.githubusercontent.com/mdn/content/main/files/en-us/web/api/mediarecorder/istypesupported_static/index.md`

**转写服务**

- [O1] `openai-python` 的 `transcription_create_params.py`（`main`）：`https://raw.githubusercontent.com/openai/openai-python/main/src/openai/types/audio/transcription_create_params.py`（输入格式、`gpt-transcribe`、`stream`、旧模型停服日期）
- [O2] 同仓库 `audio_model.py`：`https://raw.githubusercontent.com/openai/openai-python/main/src/openai/types/audio_model.py`
- [O3] OpenAI 文件转写指南（仅搜索摘要，页面 403）：`https://developers.openai.com/api/docs/guides/speech-to-text`
- [O4] 第三方转引的价格（仅作线索，**不作依据**）：`https://costgoat.com/pricing/openai-transcription`
- [A1] Amazon Transcribe 支持的语言：`https://docs.aws.amazon.com/transcribe/latest/dg/supported-languages.html`
- [A2] Amazon Transcribe 定价：`https://aws.amazon.com/transcribe/pricing/`
- [A3] AWS 博客 Transcribe 同步 API（2026-12-08；API 于 2026-11-20 发布）：`https://aws.amazon.com/blogs/machine-learning/get-transcripts-in-seconds-with-the-new-amazon-transcribe-synchronous-api/`
- [A4] Bedrock `AudioBlock`：`https://docs.aws.amazon.com/bedrock/latest/APIReference/API_runtime_AudioBlock.html`
- [A5] Amazon Nova（v1）用户指南：`https://docs.aws.amazon.com/nova/latest/userguide/what-is-nova.html`；Nova 2 新特性：`https://docs.aws.amazon.com/nova/latest/nova2-userguide/whats-new.html`
- [A6] Bedrock Data Automation 的音频：`https://docs.aws.amazon.com/bedrock/latest/userguide/audio-processing.html`
- [L1] faster-whisper README：`https://raw.githubusercontent.com/SYSTRAN/faster-whisper/master/README.md`
- [L2] openai/whisper README：`https://raw.githubusercontent.com/openai/whisper/main/README.md`
- [C1] 阿里云百炼语音识别概览与定价（仅搜索摘要）：`https://www.alibabacloud.com/help/en/model-studio/asr-model`、`https://www.alibabacloud.com/help/en/model-studio/model-pricing`
- [C2] 讯飞语音听写（流式版）WebAPI 文档（仅搜索摘要）：`https://www.xfyun.cn/doc/asr/voicedictation/API.html`
- [D1] DMXAPI STT 文档（仅搜索摘要，页面抓取超时）：`https://doc.dmxapi.com/whisper.html`
