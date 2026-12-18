# 语音输入在 Bedrock 下改用 Amazon Transcribe：调研

- 调研日期：2026-12-18（下文外部来源均在该日访问）
- 背景：`LG_PROVIDER=bedrock` 时，语音输入（`src/lgagent/stt.py`，见 `docs/adr/0006-voice-input-transcribes-through-a-chat-model.md`）要把录音交给一个 Bedrock 里的模型转写。试过 Mistral Voxtral，效果不好；本文回答"还有没有别的 Bedrock 模型"，以及"改用 Amazon Transcribe 怎么开启、怎么接进代码"。
- 项目状态：`boto3`/`botocore` 1.45.3、`langchain-aws` 1.10.4（`pyproject.toml` 只声明了 `langchain-aws>=1.10.4`，`boto3` 是它的传递依赖）。前端已把录音转成 16 kHz 单声道 WAV，最长 60 秒（`playground/src/core/voice.ts`：`RATE = 16000`、`MAX_SECONDS = 60`）；后端 `POST /transcribe` 读入整段 WAV 后调用 `transcribe(wav) -> str`（`server.py:384-388`）。
- 标注约定：**已验证（本地）** = 我在本机用 boto3 的本地服务模型或 `Stubber` 验证过，没有调用任何 AWS 接口；**推断** = 由来源和代码推出，不是原文；**未核实** = 没查到一手来源。本文不含代码改动，第 4 节的代码是示意，**整体未运行**。
- 后续：已按本文接入，见 `.scratch/voice-input/plans/02-amazon-transcribe.md`；2026-12-18 的真实调用见下文“试验结果”。本文写作时只做调研，没有改动项目代码；第 4 节的选择方式已被取代，以实际实现为准：由 `LG_STT_PROVIDER` 决定，没设时 `LG_PROVIDER=bedrock` 用 Transcribe；`LG_PROVIDER=bedrock` 时显式选 `model` 会启动报错；`LG_STT_MODEL` 只在 `model` 方式下使用；区域依次取 `LG_STT_REGION`、`AWS_REGION`、boto3 自己的查找。

## 结论摘要

1. **Bedrock 上能用 Converse 收音频做转写的聊天模型，目前只有 Voxtral Mini 3B 和 Voxtral Small 24B**（S1、S2）。其余带语音的模型要么只能走双向流（Nova 2 / 2.5 Sonic，S3），要么只在 `bedrock-mantle` 上、参数量很小（Gemma 4 E2B，S4），要么模型列表里根本没有（Nova 2 Omni，S5）。换模型没有出路。
2. **推荐改用 Amazon Transcribe 的同步 API `TranscribeAudio`（2026-11-20 发布，S6、S7）。** 一次请求带整段音频、一次响应拿回全文；支持 `zh-CN`；内联音频最大 25 MB，0.5 秒到 1 小时；WAV 在支持的格式里；$0.0070/分钟，按秒计（S6、S7）。我们的录音最长 60 秒、约 1.9 MB，完全落在范围内。
3. **"开启"不需要申请模型访问**：文档里没有账号级的开关，前提只有三条：IAM 权限 `transcribe:TranscribeAudio`、SDK 版本含该操作、区域在支持列表里（S6）。
4. **有一个必须注意的坑：Bedrock API Key（`AWS_BEARER_TOKEN_BEDROCK`）不能用于 Transcribe。** 已验证（本地）：botocore 的 `transcribe` 服务只声明了 `aws.auth#sigv4`，而 `bedrock-runtime` 同时声明了 `smithy.api#httpBearerAuth`（S8）。README 里"Bedrock API Key"这一种认证方式在语音输入上不可用，要用 IAM 凭证（profile、环境变量密钥或角色）。
5. **接入很小**：`stt.py` 里加一个 `provider == bedrock` 的分支，用 `boto3` 的 `transcribe` 客户端调 `transcribe_audio`，用 `asyncio.to_thread` 包成异步；`server.py`、前端、`/transcribe` 的 HTTP 契约都不变（第 4 节）。不再需要提示词，也不会"回答音频里的问题"。
6. **三个风险**：① 同步 API 不在中国区（北京、宁夏）；② 默认会用处理过的内容改进服务，要退出得用 Organizations 策略（S6）；③ 它是 2026-11-20 才发布的新 API，中文准确率官方没有给数字，要用我们自己的录音实测。

## 1. 为什么不再找别的 Bedrock 模型

2026-12-18 逐个读了 Bedrock 模型卡（S1–S5、S9），输入模态里有音频或语音的只有这些：

| 模型 | Bedrock 模型 ID | 接口 | 结论 |
|---|---|---|---|
| Voxtral Mini 3B | `mistral.voxtral-mini-3b-2507` | bedrock-runtime（Invoke、Converse）、bedrock-mantle | 可用，已试，效果不佳。状态为 Legacy，Legacy 日期 2026-09-30，EOL 2027-03-30（S1） |
| Voxtral Small 24B | `mistral.voxtral-small-24b-2507` | 同上 | 同上（S2） |
| Gemma 4 E2B | `google.gemma-4-e2b` | 只有 bedrock-mantle（`/openai/v1`），没有 Converse | 有效参数 2.3B；模型卡正文写"文本和图像"，表格却标音频为 Yes，两处不一致；不建议指望它比 Voxtral Small 好（S4） |
| Nova 2 Sonic、Nova 2.5 Sonic | `amazon.nova-2-sonic-v1:0`、`amazon.nova-2-5-sonic` | 只有 `InvokeModelWithBidirectionalStream`，Converse 和 Invoke 都不支持 | 是实时语音对话模型，不适合"上传一段 WAV 换文字"（S3） |
| Nova 2 Omni | — | — | Nova 2 的请求格式文档说音频块"仅 Nova 2 Omni 和 Sonic"（S5），但当前 Bedrock 模型列表里没有它（S9）；一篇二手博客称在其账号里 Nova 2 Pro / Omni 完全解析不到 |

其余模型（Nova Pro / Lite / 2 Lite、Claude 5.x、GPT-6 / 5.x、Grok、Kimi、Qwen3 VL、Mistral Large 3、Nemotron 等）模型卡里输入模态没有音频（S9）。

Voxtral 效果差的可能原因：**据我所知** Voxtral 官方支持的语言不含中文。这是凭记忆，**未核实**，没有去读 Mistral 的一手文档；动手前如果要确认，读 `https://docs.mistral.ai/` 的 Voxtral 页。

## 2. Amazon Transcribe 同步 API 是什么

来源 S6（AWS 博客）、S7（API 参考）。

- 三种 API 的分工：**同步**（有完整音频，要立刻出字）、**批量**（超过 1 小时或批量处理，要先上传 S3、启动作业、轮询）、**流式**（边说边出字，要保持连接）。博客对"一轮话说完再处理"的场景（push-to-talk、语音便签、轮流式助手）明确建议用同步 API；我们的语音输入就是这个形态。
- 必填：`Media`（`MediaBytes` 内联字节，或 `MediaFileUri` 指向 S3）和 `Language`、`LanguageDetectionMode` 二选一。
- 语言：`Language` 的取值为 `en | es | fr | it | de | ja | pt | ko | zh-CN | zh-TW | zh-HK`（S7；已验证（本地）：botocore 的服务模型枚举与此一致）。中文用 `zh-CN`，不是 `zh`。
- 格式与限制：WAV、MP3、FLAC、M4A、MP4、Ogg、WebM、AMR；0.5 秒–1 小时；内联 ≤25 MB，S3 ≤500 MB。博客建议"尽量用无损格式，如 FLAC 或 16 位 PCM WAV"（S6）——我们的前端产出的正是 16 kHz 单声道 16 位 WAV。
- 智能格式化（数字、日期等写成常见书写形式）**始终开启，无法关闭**（S7）。
- 响应：`TranscriptResponse.Results.Transcript` 是全文；`Items` 里有逐词时间戳；`Metadata` 里有格式、采样率等（S6、S7）。
- 错误：`BadRequestException`（带 `Reason`：`audioTooLong`、`audioTooShort`、`audioFileTooLarge`、`unsupportedAudioFormat`、`unsupportedChannelCount`、`invalidAudio`、`mediaDownloadFailed`）、`LimitExceededException`、`InternalFailureException`（S7）。已验证（本地）：botocore 里 `TranscribeAudio` 的错误形状正是这三个。
- 价格：$0.0070/分钟，按秒计（S6）。**估算**：一段 10 秒的录音约 $0.0012，最长 60 秒约 $0.007。
- 限额：默认请求配额见 `https://docs.aws.amazon.com/general/latest/gr/transcribe.html`（S6 的指引）；本次没能抓到该页，**同步 API 的默认每秒请求数未核实**，上线前去看一眼。
- 数据：默认 Transcribe 可以用处理过的内容改进服务，可用 Organizations 退出策略关闭（S6）。

## 3. 怎么开启

文档里没有"在控制台开通 Transcribe"这一步；先决条件（S6）：

1. **IAM 权限 `transcribe:TranscribeAudio`**（S6、S10）。最小策略示意：
   ```json
   {
     "Version": "2012-10-17",
     "Statement": [{
       "Effect": "Allow",
       "Action": "transcribe:TranscribeAudio",
       "Resource": "*"
     }]
   }
   ```
   IAM 参考里这个动作可选的资源类型只有 `vocabulary` 和 `vocabularyfilter`（S10）。我们不用自定义词表，`Resource` 写 `*` 是**推断**，没有实测。用内联字节输入时不需要任何 S3 权限；只有用 `MediaFileUri` 或 `OutputConfiguration` 才需要 `s3:GetObject`、`s3:PutObject`（S6）。
2. **IAM 凭证，不是 Bedrock API Key**（见结论 4）。可用：profile（含 SSO、临时密钥）、`AWS_ACCESS_KEY_ID` 等环境变量、部署在 AWS 上时的实例或容器角色。README 里列的四种认证方式中，"Bedrock API Key"这一种只够调模型，转写还要另备一套 IAM 凭证。
3. **区域在支持列表里**（S6）：us-east-1、us-east-2、us-west-2、ap-south-1（孟买）、ap-northeast-2（首尔）、ap-southeast-1（新加坡）、ap-southeast-2（悉尼）、ap-northeast-1（东京）、ca-central-1、eu-central-1、eu-west-1、eu-west-2、sa-east-1。README 里 Bedrock 的示例区域 `ap-southeast-2` 在列表里。**列表里没有中国区。**
4. **SDK 要含该操作**：已验证（本地）：本机 `boto3` 1.45.3 有 `transcribe_audio`；官方文档里最早能查到的文档版本是 boto3 1.44.9（S11）。锁文件里是 1.45.3，不用升级。
5. **（可选）先用一段真实录音验证**，见第 5 节的脚本。

## 4. 怎么接进我们的代码

现状（`src/lgagent/stt.py`）：`make_transcriber(model)` 返回 `async def transcribe(wav: bytes) -> str`；先校验 RIFF/WAVE 头，不是就抛 `InvalidAudio`；调用失败抛 `TranscriptionFailed`（`server.py:133` 把它映射成 502，且不暴露原因）。`create_app(..., transcribe=make_transcriber())` 在 `server.py:482`。

**只改一个地方：`stt.py` 在 `LG_PROVIDER=bedrock` 时返回一个调 Transcribe 的函数。** 示意（**未运行**）：

```python
def _make_transcribe_transcriber():
    import boto3  # imported here so the OpenAI path does not load boto3
    from botocore.config import Config

    client = boto3.client(
        "transcribe",
        region_name=os.environ.get("LG_STT_REGION") or None,  # falls back to AWS_REGION / the profile
        config=Config(read_timeout=30, retries={"max_attempts": 2}),
    )
    language = os.environ.get("LG_STT_LANGUAGE", "zh-CN")

    async def transcribe(wav: bytes) -> str:
        if wav[:4] != b"RIFF" or wav[8:12] != b"WAVE":
            raise InvalidAudio("not a WAV recording")
        try:
            reply = await asyncio.to_thread(client.transcribe_audio, Media={"MediaBytes": wav}, Language=language)
        except Exception as err:
            logger.warning("could not transcribe a recording", exc_info=err)
            raise TranscriptionFailed(type(err).__name__) from err
        return reply["TranscriptResponse"]["Results"]["Transcript"].strip()

    return transcribe
```

和 `make_transcriber` 的关系：`make_transcriber(model=None)` 里，`model is None` 且 `LG_PROVIDER == "bedrock"` 时返回上面这个函数；其余路径（OpenAI 兼容、测试里注入假模型）完全不变。

要点：

- **`boto3` 的同步客户端用 `asyncio.to_thread` 包起来**，不要在事件循环里直接调用，否则一次转写会卡住整个服务（`ChatBedrockConverse` 也是在线程池里跑的，见 `docs/research/bedrock-model-integration.md`）。
- **客户端创建一次、复用**，不要每次请求都建；boto3 客户端是线程安全的（**推断**，本次没有读官方的线程安全说明）。
- **新增环境变量**（只在 bedrock 下有意义，要写进 README 的环境变量表）：`LG_STT_LANGUAGE`（默认 `zh-CN`）；`LG_STT_REGION`（可选，默认沿用 `AWS_REGION`）。`LG_STT_MODEL` 在 bedrock 下不再使用。
- **依赖**：`pyproject.toml` 建议把 `boto3` 显式写出来（现在只靠 `langchain-aws` 传递引入）。不需要加新包。
- **IAM**：运行服务的身份在原有的 `bedrock:InvokeModel*` 之外，再加 `transcribe:TranscribeAudio`。
- **不变的部分**：`server.py`、前端的录音与 WAV 转换、`/transcribe` 的请求与响应、`InvalidAudio` / `TranscriptionFailed` 的 HTTP 映射、音频不落盘、不写日志的原则（ADR 0006）。
- **可以删的部分**：Transcribe 路径不需要提示词 `PROMPT`，也不需要 `reasoning_effort`，也就不存在"模型回答问题而不是转写"的问题；纯静音返回什么**未验证**（ADR 0006 说对话模型会把静音"转写"成一句话，前端已在上传前判断有声音，这一条仍然保留）。

### 测试

- 单元测试：用 botocore 的 `Stubber` 给客户端打桩，断言发出的请求是 `{"Media": {"MediaBytes": wav}, "Language": "zh-CN"}`、返回值被 `.strip()`、失败时抛 `TranscriptionFailed` 且不含原始报错。已验证（本地）：`Stubber` 能校验 `Media` + `Language` 这组参数的形状，并返回桩响应。
- 真实验证：第 5 节。

## 5. 上线前的最小验证（需要真实凭证，本次未做）

1. 确认身份有权限、区域在列表里：用目标 profile 调一次下面的脚本，换成一段真实的中文录音（16 kHz 单声道 WAV）。
   ```python
   import boto3
   c = boto3.client("transcribe", region_name="ap-southeast-2")
   r = c.transcribe_audio(Media={"MediaBytes": open("sample.wav", "rb").read()}, Language="zh-CN")
   print(ascii(r["TranscriptResponse"]["Results"]["Transcript"]))
   ```
   - `AccessDeniedException`：缺 `transcribe:TranscribeAudio`。
   - 找不到 `transcribe_audio`：`boto3` 版本太旧。
   - 连接或证书错误：区域不对，或公司网络拦截 TLS（见 README "公司网络（TLS 拦截）"，设 `AWS_CA_BUNDLE`）。
2. 拿同一批真实录音（含口音、专业词、一两秒的短句、纯静音）对比 Voxtral 和 Transcribe 的输出，这是判断"效果是否真的更好"的唯一办法。
3. 测一次最短和最长（60 秒）的录音耗时，确认 `read_timeout=30` 够用。**同步 API 的延迟官方只说"秒级"，没有数字**（S6）。
4. 确认要不要通过 Organizations 退出策略关闭"用内容改进服务"。

## 6. 方案取舍

| | Voxtral（现状） | Transcribe 同步 API（推荐） | Transcribe 流式 |
|---|---|---|---|
| 中文 | 官方是否支持**未核实**，实测不佳 | `zh-CN` 在支持列表内（S7、S12） | `zh-CN` 流式支持（S12） |
| 生命周期 | Legacy，2027-03-30 EOL | 2026-11-20 新发布 | 成熟 |
| 请求形态 | 聊天模型 + 提示词 | 一次请求、一次响应，无提示词 | 需要保持连接，要流式 SDK |
| 认证 | 可用 Bedrock API Key | **只能用 IAM 凭证** | 同左（**推断**，未查流式的认证方式） |
| 前端改动 | 无 | 无 | 要改成边录边传 |
| 适合 | — | 现在的"录完再转写" | 以后要"边说边出字"才考虑 |

## 试验结果（2026-12-18）

用 `.env` 里的 profile（SSO 角色，`ap-southeast-2`）对两段 Windows 合成的中文语音（Microsoft Huihui，16 kHz 单声道 WAV）真实调用 `TranscribeAudio(Language="zh-CN")`。这是干净的合成语音，真人麦克风录音（噪声、口音、专业词）的准确率没有测。

| 录音 | 时长 | 耗时 | 返回 |
|---|---|---|---|
| 日常句子带数字 | 9.2 秒 | 3.2 秒 | `今天下午 3点 开会， 请 帮 我查 一下 上个月 的 销售 报表， 一共 是 1,234元。` |
| 带英文术语 | 6.5 秒 | 1.5 秒 | `请用 Python 写 一个 函数， 把 知识库 里 的 文档 上 传到 服务器。` |

- 角色有 `transcribe:TranscribeAudio`，悉尼区可用；内容识别全对，包括英文词 `Python`。
- **中文词之间会被插入空格**，要在后端清理。规则：空格一侧是中文字符或中文标点、且两侧都不是英文字母，就删掉。
- **数字被写成阿拉伯数字**（“三点”→“3点”，“一千二百三十四元”→“1,234元”），智能格式化无法关闭。
- 定价页（`https://aws.amazon.com/transcribe/pricing/`）：按秒计费，无最低计费；账号第一次调用起每月前 60 分钟免费、共 12 个月，跨区域合并计算；价格随区域和用量分阶梯，同步 API 的价格表在页面里没有渲染出来，$0.0070/分钟来自 AWS 博客，悉尼区价格未核实。
- 没有验证：真人录音的准确率、纯静音或纯噪声的返回、60 秒录音的耗时。

## 来源列表

- [S1] Voxtral Mini 3B 模型卡：`https://docs.aws.amazon.com/bedrock/latest/userguide/model-card-mistral-ai-voxtral-mini-3b-2507.html`
- [S2] Voxtral Small 24B 模型卡：`https://docs.aws.amazon.com/bedrock/latest/userguide/model-card-mistral-ai-voxtral-small-24b-2507.html`
- [S3] Nova 2.5 Sonic 模型卡：`https://docs.aws.amazon.com/bedrock/latest/userguide/model-card-amazon-nova-2-5-sonic.html`（Nova 2 Sonic 同形，模型卡 `model-card-amazon-nova-2-sonic`，只核对了输入模态与接口两行）
- [S4] Gemma 4 E2B 模型卡：`https://docs.aws.amazon.com/bedrock/latest/userguide/model-card-google-gemma-4-e2b.html`
- [S5] Nova 2 请求与响应格式：`https://docs.aws.amazon.com/nova/latest/nova2-userguide/request-response-schema.html`
- [S6] AWS 博客《Get transcripts in seconds with the new Amazon Transcribe synchronous API》（2026-12-08；API 于 2026-11-20 发布）：`https://aws.amazon.com/blogs/machine-learning/get-transcripts-in-seconds-with-the-new-amazon-transcribe-synchronous-api/`
- [S7] `TranscribeAudio` API 参考：`https://docs.aws.amazon.com/transcribe/latest/APIReference/API_TranscribeAudio.html`
- [S8] 本地验证：`boto3`/`botocore` 1.45.3 的 `transcribe` 与 `bedrock-runtime` 服务模型（`service_model.metadata["auth"]`），无网络、无凭证
- [S9] Bedrock 模型总览：`https://docs.aws.amazon.com/bedrock/latest/userguide/conversation-inference-supported-models-features.html`；逐个模型卡为 `model-card-<provider>-<model>.html`
- [S10] Amazon Transcribe 的 IAM 操作、资源与条件键：`https://docs.aws.amazon.com/service-authorization/latest/reference/list_amazontranscribe.html`
- [S11] boto3 `transcribe_audio` 文档：`https://docs.aws.amazon.com/boto3/latest/reference/services/transcribe/client/transcribe_audio.html`（仅搜索摘要，页面本身没有抓取）
- [S12] Amazon Transcribe 支持的语言：`https://docs.aws.amazon.com/transcribe/latest/dg/supported-languages.html`
- 前文：`docs/research/voice-input.md`、`docs/research/bedrock-model-integration.md`、`docs/adr/0006-voice-input-transcribes-through-a-chat-model.md`

## 未核实 / 未验证事项汇总

- Voxtral 官方支持的语言是否不含中文（凭记忆）。
- Nova 2 Omni 目前是否在 Bedrock 上可用（模型列表里没有；有二手来源称有账号里解析不到）。
- `TranscribeAudio` 的默认请求配额（`general/latest/gr/transcribe.html` 没有抓到）、实际延迟。
- 无自定义词表时 IAM `Resource` 填 `*` 是否足够（推断）。
- boto3 客户端的线程安全（推断）；纯静音或纯噪声时 Transcribe 返回什么。
- Transcribe 对我们的中文录音的实际准确率。
- 价格页的阶梯与区域差异：只读了博客里写的 $0.0070/分钟，没读 `https://aws.amazon.com/transcribe/pricing/`。
