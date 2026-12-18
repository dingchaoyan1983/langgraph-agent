# 02: 语音输入接入 Amazon Transcribe，同时保留对话模型转写

**Goal:** `LG_PROVIDER=bedrock` 时语音输入默认用 Amazon Transcribe 同步 API 转写；`LG_PROVIDER=openai` 时仍是现在的对话模型转写（`qwen3.8-omni-flash`），行为不变；同时修好合并后丢失的 `@_guarded`，让 `POST /transcribe` 恢复可用。

**Architecture:**

- `src/lgagent/stt.py` 里转写函数仍是 `async def transcribe(wav: bytes) -> str`，`server.py` 的路由、前端、`/transcribe` 的请求和响应都不变。
- 两种转写共用一层 `_transcriber(recognise)`：先校验 RIFF/WAVE 头（不是就 `InvalidAudio`，400），再调用具体的 `recognise(wav)`，任何异常都变成 `TranscriptionFailed(<异常类型名>)`（502，不暴露原因）。
- `_by_model(model)`：现有逻辑原样搬进来（`input_audio` + 固定提示词 + `reasoning_effort="none"`）。
- `_by_transcribe(client)`：`asyncio.to_thread(client.transcribe_audio, Media={"MediaBytes": wav}, Language=language)`，结果取 `TranscriptResponse.Results.Transcript`，再经 `tidy()` 去掉中文词之间的空格。
- `make_transcriber(model=None, *, client=None)`：传了 `client`（boto3 的 `transcribe` 客户端）或 `model` 就强制走对应方式（测试用）；都没传时由 `_provider()` 按环境变量决定。
- `_provider()`：`LG_STT_PROVIDER`（`model` / `transcribe`）没设时，`LG_PROVIDER=bedrock` 用 `transcribe`，否则用 `model`；`LG_PROVIDER=bedrock` 且显式选 `model` 启动即报错；取值不认识也报错。
- `_transcribe_client()`：延迟导入 `boto3`（openai 路径不加载它），区域取 `LG_STT_REGION`，没设时沿用标准的 AWS 区域查找；读超时 30 秒，总尝试 3 次。

**Tech Stack:** Python 3.12、FastAPI、boto3/botocore、langchain-openai、pytest + pytest-asyncio（`asyncio_mode = "auto"`）、botocore 的 `Stubber`。

**Spec:** 对话里确认的需求（Q1–Q6 全部按推荐）；调研见 `docs/research/amazon-transcribe-voice-input.md`；试验结果见本计划 Task 3 加进调研文档的“试验结果”一节；术语见 `CONTEXT.md` 的“语音输入”。

**Ticket:** 无。

**Global Constraints:**

- 选择方式：新增 `LG_STT_PROVIDER`（`model` | `transcribe`）；没设时跟随 `LG_PROVIDER`（`bedrock` → `transcribe`，其余 → `model`）；显式设置覆盖默认。
- `LG_PROVIDER=bedrock` 且 `LG_STT_PROVIDER=model`：不支持，启动报错并提示改用 `transcribe`（对话模型转写要 OpenAI 兼容的 `input_audio`，而 `make_model` 在 bedrock 下造的是 Converse 模型）。不让转写固定走 OpenAI 兼容服务。
- 语言：`LG_STT_LANGUAGE`，默认 `zh-CN`，只接受 `en es fr it de ja pt ko zh-CN zh-TW zh-HK`（注意不是 `zh`），写错启动即报错；不做语言自动识别。
- 区域：可选 `LG_STT_REGION`，没设时沿用 `AWS_REGION`。
- 结果清理：只对 Transcribe 的结果做，规则是“空格一侧是中文字符或中文标点，且两侧都不是英文字母，就删掉”；对话模型的结果不动；数字保持 Transcribe 的写法（“三点”→“3点”，“一千二百三十四元”→“1,234元”，API 的固定行为，无法关闭）。
- 错误：Transcribe 的任何错误都归为 `TranscriptionFailed`（502，只暴露异常类型名）；不是 WAV 仍是 `InvalidAudio`（400）；识别不出内容仍返回 200 加空文本；不保存音频，不写日志（只有异常，沿用现有做法）。
- 凭证：`TranscribeAudio` 只支持 IAM 签名，**不能用 Bedrock API Key**；调用身份要有 `transcribe:TranscribeAudio`；启动时不检查凭证。README 要写明。
- 依赖：在 `pyproject.toml` 里显式写 `boto3>=1.44.9`（现在只是 `langchain-aws` 的间接依赖），锁里的版本不变。
- 文档：README 的 `LG_STT_MODEL` 一行改写，新增 `LG_STT_PROVIDER`、`LG_STT_LANGUAGE`、`LG_STT_REGION` 三行，并在“使用 Amazon Bedrock”一节加一段“语音输入”；`.env.example` 补一节；`docs/adr/0006-voice-input-transcribes-through-a-chat-model.md` 顶部加一条“后续”说明（沿用 `docs/research/voice-input.md` 的写法），不新增 ADR；不改 `CONTEXT.md`（“语音输入”的定义没有提到转写用的模型）；调研文档补一节“试验结果”。
- 不做：流式转写、自定义词表、真人录音的准确率调优、语音播报（TTS）、保存音频。
- 基线（改动前，2026-12-18）：`uv run --no-sync pytest -q` 是 763 passed、2 skipped、**7 failed**；7 个失败都是 `tests/test_server_transcribe.py`，原因是合并丢了 `@_guarded`（`POST /transcribe` 返回 422），Task 1 修复。Task 1 之后应是 770 passed；本计划再新增 15 个测试，做完应是 **785 passed、2 skipped**。
- `uv run` 会先同步项目，若有 `lgagent serve` 在运行，会因 `lgagent.exe` 被占用而报错；下面的命令都用 `uv run --no-sync`。
- 改带中文的文件只用 edit 或 write 工具，不要用 PowerShell 管道给 Python 传中文。
- Windows 控制台是 GBK，脚本里打印中文会抛 `UnicodeEncodeError`，打印时用 `ascii(...)`。

**Checks:**

- 项目没有 Python 类型检查命令（开发依赖只有 pytest、pytest-asyncio），所以没有 typecheck 这一项。
- 聚焦测试：`uv run --no-sync pytest tests/test_stt.py tests/test_server_transcribe.py -q`
- 最后一个 Task：`uv run --no-sync pytest -q`

## Task 1: 补回 `transcribe_audio` 丢失的 `@_guarded`

**Files:**

- Modify: `src/lgagent/server.py:412-413`
- Test: `tests/test_server_transcribe.py`（现有 7 个测试，不改）

**Interfaces:**

- Consumes: `_guarded(handler)`（`server.py:209`），给处理函数注入 `user_id` 并把 `_REFUSALS` 里的异常变成错误响应。
- Produces: `POST /transcribe` 恢复可用（与 `feature/research` 的 `0f04a01` 一致）。

**Checks:**

- `uv run --no-sync pytest tests/test_server_transcribe.py -q`

- [ ] **Step 1: 确认 7 个测试现在是红的，原因是缺装饰器**

```bash
uv run --no-sync pytest tests/test_server_transcribe.py -q 2>&1 | tail -4
git show 0f04a01:src/lgagent/server.py | grep -n -B2 "async def transcribe_audio"
grep -n -B2 "async def transcribe_audio" src/lgagent/server.py
```

Expected: 7 failed（`POST /transcribe` 返回 422）；`0f04a01` 里 `transcribe_audio` 前一行是 `@_guarded`，当前文件里没有。

- [ ] **Step 2: 补上装饰器**

`src/lgagent/server.py` 里把

```python
        await engine_for(request).knowledge_delete(user_id, request.path_params["document_id"])
        return Response(status_code=204)
    async def transcribe_audio(request: Request, user_id: str) -> Response:
```

改成

```python
        await engine_for(request).knowledge_delete(user_id, request.path_params["document_id"])
        return Response(status_code=204)

    @_guarded
    async def transcribe_audio(request: Request, user_id: str) -> Response:
```

Expected: 只多了一个空行和一行 `@_guarded`。

- [ ] **Step 3: 运行，确认绿**

```bash
uv run --no-sync pytest tests/test_server_transcribe.py -q
```

Expected: 7 passed。

## Task 2: `stt.py` 的 Transcribe 路径、选择逻辑和结果清理

**Files:**

- Modify: `src/lgagent/stt.py`、`pyproject.toml`、`uv.lock`
- Modify: `tests/fakes.py`（加两个辅助函数）、`tests/test_stt.py`、`tests/test_server_transcribe.py`

**Interfaces:**

- Consumes: `make_model(name)`（`models.py`）；boto3 的 `transcribe` 客户端及其 `transcribe_audio(Media=, Language=)`。
- Produces:
  - `tidy(text: str) -> str`
  - `make_transcriber(model: BaseChatModel | None = None, *, client=None)`：返回 `async def transcribe(wav: bytes) -> str`，调用方式不变，`server.py` 不用改。
  - 模块私有：`_transcriber(recognise)`、`_by_model(model)`、`_by_transcribe(client)`、`_provider() -> str`、`_transcribe_client()`；常量 `LANGUAGES`。
  - `tests/fakes.py`：`transcribe_client() -> tuple[client, Stubber]`、`transcript(text) -> dict`。

**Checks:**

- `uv run --no-sync pytest tests/test_stt.py tests/test_server_transcribe.py -q`

- [ ] **Step 1: 加测试辅助函数**

`tests/fakes.py` 的导入改成下面这样（加 `boto3` 和 `Stubber`，其余不变）：

```python
import asyncio
from collections.abc import Callable

import boto3
from botocore.stub import Stubber
from langchain_core.language_models import BaseChatModel
```

（原来的 `from langchain_core.language_models import BaseChatModel` 那一行保留，只在它之前插入 `import boto3` 和 `from botocore.stub import Stubber` 两行。）在文件末尾追加：

```python
def transcribe_client():
    """A boto3 `transcribe` client that never leaves the process, and the `Stubber` that answers its calls."""
    client = boto3.client("transcribe", region_name="us-east-1", aws_access_key_id="k", aws_secret_access_key="s")
    return client, Stubber(client)


def transcript(text):
    """The reply of `TranscribeAudio` with just this transcript."""
    return {"TranscriptResponse": {"Results": {"Transcript": text, "Items": []}}}
```

Expected: `uv run --no-sync pytest tests/test_stt.py -q` 仍是 4 passed（只是多了函数，没有用到）。

- [ ] **Step 2: 写 `tidy` 的失败测试**

`tests/test_stt.py` 的导入改成：

```python
import base64

import pytest

from fakes import FakeModel, ai, transcribe_client, transcript
from lgagent import stt
from lgagent.models import make_model
from lgagent.stt import PROMPT, InvalidAudio, TranscriptionFailed, make_transcriber, tidy
```

文件末尾追加：

```python
@pytest.fixture(autouse=True)
def no_voice_environment(monkeypatch):
    for name in ("LG_PROVIDER", "LG_STT_PROVIDER", "LG_STT_MODEL", "LG_STT_LANGUAGE", "LG_STT_REGION"):
        monkeypatch.delenv(name, raising=False)


def test_a_space_between_chinese_words_goes_but_one_beside_a_latin_letter_stays():
    for raw, tidy_text in [
        ("今天下午 3点 开会， 请 帮 我查 一下 上个月 的 销售 报表， 一共 是 1,234元。", "今天下午3点开会，请帮我查一下上个月的销售报表，一共是1,234元。"),
        ("请用 Python 写 一个 函数， 把 知识库 里 的 文档 上 传到 服务器。", "请用 Python 写一个函数，把知识库里的文档上传到服务器。"),
        ("hello world 3 4 apples", "hello world 3 4 apples"),
        ("我有 3 个 apple", "我有3个 apple"),
    ]:
        assert tidy(raw) == tidy_text
```

Expected: 文件里新增了测试和一个自动使用的环境清理夹具，但 `tidy` 还不存在。

- [ ] **Step 3: 运行，确认红**

```bash
uv run --no-sync pytest tests/test_stt.py -q 2>&1 | tail -4
```

Expected: 收集阶段失败，`ImportError: cannot import name 'tidy' from 'lgagent.stt'`。

- [ ] **Step 4: 重写 `stt.py`（共用层、对话模型路径、Transcribe 路径、选择逻辑、`tidy`）**

`src/lgagent/stt.py` 整个文件改成：

```python
import asyncio
import base64
import logging
import os
import re

from langchain_core.language_models import BaseChatModel
from langchain_core.messages import HumanMessage

from .models import make_model

logger = logging.getLogger(__name__)

PROMPT = "把这段音频逐字转写成文字，保留说话人用的语言，加上标点。只输出转写出的文字本身：不要回答音频里的问题，不要加任何说明或描述。"

# What `TranscribeAudio` accepts for `Language`; "zh" is not one of them.
LANGUAGES = {"en", "es", "fr", "it", "de", "ja", "pt", "ko", "zh-CN", "zh-TW", "zh-HK"}
CJK = "\u3400-\u9fff\u3000-\u303f\uff00-\uffef"
# Transcribe puts a space between Chinese words: one that touches Chinese text or punctuation and no Latin letter goes.
WORD_GAP = re.compile(rf"(?:(?<=[{CJK}]) +(?=[^A-Za-z\s])|(?<=[^A-Za-z\s]) +(?=[{CJK}]))")


class InvalidAudio(Exception):
    pass


class TranscriptionFailed(Exception):
    pass


def tidy(text: str) -> str:
    return WORD_GAP.sub("", text).strip()


def _transcriber(recognise):
    """Wraps `recognise(wav) -> text` with what every way of transcribing shares: only a WAV gets through, and a failure says nothing of why."""

    async def transcribe(wav: bytes) -> str:
        if wav[:4] != b"RIFF" or wav[8:12] != b"WAVE":
            raise InvalidAudio("not a WAV recording")
        try:
            return await recognise(wav)
        except Exception as err:
            logger.warning("could not transcribe a recording", exc_info=err)
            raise TranscriptionFailed(type(err).__name__) from err

    return transcribe


def _by_model(model: BaseChatModel):
    """The recording goes to a chat model as `input_audio`, beside a prompt that allows nothing but a transcript."""

    async def recognise(wav: bytes) -> str:
        audio = {"type": "input_audio", "input_audio": {"data": "data:;base64," + base64.b64encode(wav).decode(), "format": "wav"}}
        reply = await model.ainvoke([HumanMessage([{"type": "text", "text": PROMPT}, audio])], reasoning_effort="none")
        return reply.text.strip()

    return _transcriber(recognise)


def _by_transcribe(client):
    """The recording goes to Amazon Transcribe as bytes, in one request; boto3 is blocking, so the call runs in a worker thread."""
    language = os.environ.get("LG_STT_LANGUAGE", "zh-CN")
    if language not in LANGUAGES:
        raise SystemExit(f"LG_STT_LANGUAGE must be one of {', '.join(sorted(LANGUAGES))}")

    async def recognise(wav: bytes) -> str:
        reply = await asyncio.to_thread(client.transcribe_audio, Media={"MediaBytes": wav}, Language=language)
        return tidy(reply["TranscriptResponse"]["Results"]["Transcript"])

    return _transcriber(recognise)


def _provider() -> str:
    chat = os.environ.get("LG_PROVIDER", "openai")
    provider = os.environ.get("LG_STT_PROVIDER") or ("transcribe" if chat == "bedrock" else "model")
    if provider not in ("model", "transcribe"):
        raise SystemExit("LG_STT_PROVIDER must be model or transcribe")
    if provider == "model" and chat == "bedrock":
        raise SystemExit("LG_STT_PROVIDER=model needs LG_PROVIDER=openai: the chat model takes the recording as OpenAI input_audio; use LG_STT_PROVIDER=transcribe")
    return provider


def _transcribe_client():
    import boto3  # imported here so the OpenAI path does not load boto3
    from botocore.config import Config

    # Signed with IAM credentials: a Bedrock API key does not work here.
    return boto3.client("transcribe", region_name=os.environ.get("LG_STT_REGION") or None, config=Config(read_timeout=30, retries={"total_max_attempts": 3}))


def make_transcriber(model: BaseChatModel | None = None, *, client=None):
    """A function from a WAV recording to what was said. A `client` (boto3 `transcribe`) or a `model` forces that way of transcribing; otherwise `LG_STT_PROVIDER` and `LG_PROVIDER` decide."""
    if client is not None:
        return _by_transcribe(client)
    if model is not None:
        return _by_model(model)
    if _provider() == "transcribe":
        return _by_transcribe(_transcribe_client())
    return _by_model(make_model(os.environ.get("LG_STT_MODEL", "qwen3.8-omni-flash")))
```

Expected: 文件一次写完；`make_transcriber(model)` 对现有测试的行为不变。

- [ ] **Step 5: 运行，确认 `tidy` 的测试绿，现有 4 个测试不受影响**

```bash
uv run --no-sync pytest tests/test_stt.py -q
```

Expected: 5 passed（原有 4 个 + `tidy` 1 个）。

- [ ] **Step 6: 写 Transcribe 路径的测试（Stubber）**

`tests/test_stt.py` 末尾追加：

```python
async def test_the_recording_goes_to_amazon_transcribe_as_bytes_and_the_words_come_back_closed_up():
    client, stubber = transcribe_client()
    stubber.add_response("transcribe_audio", transcript("请用 Python 写 一个 函数。"), {"Media": {"MediaBytes": WAV}, "Language": "zh-CN"})
    with stubber:
        assert await make_transcriber(client=client)(WAV) == "请用 Python 写一个函数。"
    stubber.assert_no_pending_responses()


async def test_the_language_is_the_configured_one(monkeypatch):
    monkeypatch.setenv("LG_STT_LANGUAGE", "en")
    client, stubber = transcribe_client()
    stubber.add_response("transcribe_audio", transcript("hello"), {"Media": {"MediaBytes": WAV}, "Language": "en"})
    with stubber:
        assert await make_transcriber(client=client)(WAV) == "hello"
    stubber.assert_no_pending_responses()


async def test_something_that_is_not_a_wav_never_reaches_amazon_transcribe():
    client, stubber = transcribe_client()
    with stubber:  # no answer is queued: a call would fail
        for data in (b"", b"hello", b"RIFF\x00\x00\x00\x00AVI "):
            with pytest.raises(InvalidAudio):
                await make_transcriber(client=client)(data)
    stubber.assert_no_pending_responses()


async def test_a_failure_of_amazon_transcribe_is_a_transcription_failure_that_says_nothing_of_why():
    client, stubber = transcribe_client()
    stubber.add_client_error("transcribe_audio", "BadRequestException", service_message="secret url", http_status_code=400)
    with stubber:
        with pytest.raises(TranscriptionFailed) as raised:
            await make_transcriber(client=client)(WAV)
    assert str(raised.value) == "BadRequestException" and "secret" not in str(raised.value)


async def test_amazon_transcribe_hearing_nothing_gives_empty_text():
    client, stubber = transcribe_client()
    stubber.add_response("transcribe_audio", transcript(""))
    with stubber:
        assert await make_transcriber(client=client)(WAV) == ""
```

Expected: 这 5 个测试一加上就通过（Step 4 的实现已经具备），它们锁住行为：请求只带 `Media` 和 `Language`、清理只作用在 Transcribe 的结果上、非 WAV 在到达服务前被拒绝、失败不暴露原因、空结果是空文本。如果有失败，回到 Step 4 修实现，不要改测试迁就。

- [ ] **Step 7: 运行**

```bash
uv run --no-sync pytest tests/test_stt.py -q
```

Expected: 10 passed。

- [ ] **Step 8: 写选择逻辑的失败测试**

`tests/test_stt.py` 末尾追加：

```python
@pytest.mark.parametrize(
    "env, expected",
    [
        ({}, "model"),
        ({"LG_PROVIDER": "bedrock"}, "transcribe"),
        ({"LG_PROVIDER": "bedrock", "LG_STT_PROVIDER": "transcribe"}, "transcribe"),
        ({"LG_PROVIDER": "openai", "LG_STT_PROVIDER": "transcribe"}, "transcribe"),
        ({"LG_STT_PROVIDER": "model"}, "model"),
    ],
)
def test_transcription_follows_the_chat_provider_unless_told_otherwise(monkeypatch, env, expected):
    for name, value in env.items():
        monkeypatch.setenv(name, value)
    assert stt._provider() == expected


@pytest.mark.parametrize(
    "env, message",
    [
        ({"LG_PROVIDER": "bedrock", "LG_STT_PROVIDER": "model"}, "needs LG_PROVIDER=openai"),
        ({"LG_STT_PROVIDER": "whisper"}, "must be model or transcribe"),
    ],
)
def test_a_way_of_transcribing_that_cannot_work_stops_the_start(monkeypatch, env, message):
    for name, value in env.items():
        monkeypatch.setenv(name, value)
    with pytest.raises(SystemExit, match=message):
        make_transcriber()


def test_a_language_amazon_transcribe_does_not_know_stops_the_start(monkeypatch):
    monkeypatch.setenv("LG_STT_LANGUAGE", "zh")
    with pytest.raises(SystemExit, match="LG_STT_LANGUAGE"):
        make_transcriber(client=transcribe_client()[0])
```

Expected: Step 4 已经实现了 `_provider()` 和语言校验，所以这些测试一加上就通过；它们锁住选择规则。如果失败，回到 Step 4 修实现。

- [ ] **Step 9: 运行**

```bash
uv run --no-sync pytest tests/test_stt.py -q
```

Expected: 18 passed（原有 4 + `tidy` 1 + Transcribe 路径 5 + 选择 5 + 启动报错 2 + 语言 1）。

- [ ] **Step 10: 写 HTTP 层的测试（经 `/transcribe` 走 Transcribe）**

`tests/test_server_transcribe.py` 的导入改成：

```python
import pytest

from fakes import FakeModel, ai, transcribe_client, transcript
from http_helpers import serving
from lgagent.stt import make_transcriber
```

文件末尾追加：

```python
async def test_a_recording_is_transcribed_by_amazon_transcribe(db, monkeypatch):
    monkeypatch.delenv("LG_STT_LANGUAGE", raising=False)
    client, stubber = transcribe_client()
    stubber.add_response("transcribe_audio", transcript("你好 世界。"))
    with stubber:
        async with serving(db, CHAT, transcribe=make_transcriber(client=client)) as (http, _):
            said = await http.post("/transcribe", content=WAV, headers={"Content-Type": "audio/wav"})
    assert (said.status_code, said.json()) == (200, {"text": "你好世界。"})
```

Expected: 通过（Task 1 已经让路由可用）；它锁住“请求经过 HTTP 层 → Transcribe → 清理 → JSON”的整条链路。

- [ ] **Step 11: 显式声明 `boto3` 并重新生成锁**

`pyproject.toml` 的 `dependencies` 里，在 `"langchain-aws>=1.10.4",` 之后加一行：

```toml
    "boto3>=1.44.9",
```

```bash
uv lock
git diff --stat -- uv.lock
uv lock --check
```

Expected: `uv lock` 打印 `Resolved 134 packages`（包数量和版本不变）；`uv.lock` 的 diff 只有 `lgagent` 这一项的依赖列表多一行 `boto3`（和一条 `requires-dist` 记录）；`uv lock --check` 通过。如果 uv 升级了其他包，说明解析出了问题，停下来看，不要接受。

- [ ] **Step 12: 运行聚焦测试**

```bash
uv run --no-sync pytest tests/test_stt.py tests/test_server_transcribe.py -q
```

Expected: 26 passed（`test_stt.py` 18 + `test_server_transcribe.py` 8）。

## Task 3: 文档

**Files:**

- Modify: `README.md:31`（`LG_STT_MODEL` 一行）和“使用 Amazon Bedrock”一节
- Modify: `.env.example`
- Modify: `docs/adr/0006-voice-input-transcribes-through-a-chat-model.md`（顶部加一条）
- Modify: `docs/research/amazon-transcribe-voice-input.md`（顶部加一条“后续”，加“试验结果”一节）

**Interfaces:**

- Consumes: Task 2 的行为，以及 2026-12-18 的试验结果（样本、耗时、空格和数字写法）。
- Produces: 无。

**Checks:**

- `grep -n "LG_STT" README.md .env.example`

- [ ] **Step 1: 改 README 的环境变量表**

把 `README.md` 里这一行（目前在第 31 行）

```markdown
| `LG_STT_MODEL` | `qwen3.8-omni-flash` | 语音输入的转写模型；走 `LG_BASE_URL` 的 `/chat/completions`，要能接收 `input_audio`。 |
```

整行替换为四行：

```markdown
| `LG_STT_PROVIDER` | 跟随 `LG_PROVIDER` | 语音输入怎么转写：`model`（对话模型，走 `LG_BASE_URL` 的 `/chat/completions`）或 `transcribe`（Amazon Transcribe 同步 API）。没设时 `LG_PROVIDER=bedrock` 用 `transcribe`，否则用 `model`；`LG_PROVIDER=bedrock` 时不能选 `model`，启动会报错。 |
| `LG_STT_MODEL` | `qwen3.8-omni-flash` | 仅 `model`：转写用的对话模型；走 `LG_BASE_URL` 的 `/chat/completions`，要能接收 `input_audio`。 |
| `LG_STT_LANGUAGE` | `zh-CN` | 仅 `transcribe`：说话的语言，取值 `en`、`es`、`fr`、`it`、`de`、`ja`、`pt`、`ko`、`zh-CN`、`zh-TW`、`zh-HK`（不是 `zh`），写错启动会报错。 |
| `LG_STT_REGION` | 同 `AWS_REGION` | 仅 `transcribe`：Transcribe 的区域。它的同步 API 只在部分区域有（见下文“使用 Amazon Bedrock”），Bedrock 所在区域没有时用它另指。 |
```

Expected: 表格格式不变，每行一条。

- [ ] **Step 2: 在 README 的“使用 Amazon Bedrock”一节加“语音输入”一段**

在 `调用身份至少要有 \`bedrock:InvokeModel\` 和 \`bedrock:InvokeModelWithResponseStream\`，且账号已开通所选模型。` 这一行之后插入一个空行和下面这一段：

```markdown
**语音输入**：`LG_PROVIDER=bedrock` 时默认用 Amazon Transcribe 的同步 API（`TranscribeAudio`：一次请求带整段音频、一次响应拿回文字，音频不落盘）。它只支持 IAM 签名，**不能用 Bedrock API Key**（`AWS_BEARER_TOKEN_BEDROCK`），要另备 IAM 凭证（profile、环境变量密钥或角色）；调用身份要有 `transcribe:TranscribeAudio`。区域要在同步 API 的支持列表里：us-east-1、us-east-2、us-west-2、ap-south-1、ap-northeast-1、ap-northeast-2、ap-southeast-1、ap-southeast-2、ca-central-1、eu-central-1、eu-west-1、eu-west-2、sa-east-1，没有中国区。按转写的秒数计费（AWS 博客写 $0.0070/分钟，悉尼区的价格没有核实），账号第一次调用起每月前 60 分钟免费、共 12 个月。中文词之间会被 Transcribe 插入空格，后端已去掉；数字会写成阿拉伯数字（“三点”变成“3点”），这是 Transcribe 固定的行为，无法关闭。
```

Expected: 段落位于权限说明之后、“公司网络（TLS 拦截）”之前，不破坏其他段落。

- [ ] **Step 3: 改 `.env.example`**

在 `# ---- Data ----` 这一行之前插入：

```
# ---- Voice input ----
# How a recording becomes text: model (a chat model, only with LG_PROVIDER=openai) or transcribe (Amazon Transcribe).
# Default: transcribe when LG_PROVIDER=bedrock, otherwise model.
# LG_STT_PROVIDER=
# Chat model for the model way; it must accept OpenAI input_audio.
# LG_STT_MODEL=qwen3.8-omni-flash
# Language for the transcribe way: zh-CN zh-TW zh-HK en es fr it de ja pt ko (not "zh").
# LG_STT_LANGUAGE=zh-CN
# Region of Amazon Transcribe; default is AWS_REGION. It needs IAM credentials (a Bedrock API key does not work)
# and the transcribe:TranscribeAudio permission.
# LG_STT_REGION=

```

Expected: 注释行都以 `# ` 开头，`source` 之后这些变量保持未设置。

- [ ] **Step 4: 给 ADR 0006 加“后续”**

`docs/adr/0006-voice-input-transcribes-through-a-chat-model.md` 的第一行标题之后，空一行，插入下面这一行（再接一个空行，然后是原来的正文）：

```markdown
> 后续决定：`LG_PROVIDER=bedrock` 时，语音输入改默认用 Amazon Transcribe 的同步 API（`LG_STT_PROVIDER=transcribe`），因为 Bedrock 里没有适合中文的转写模型；对话模型转写仍保留，`LG_PROVIDER=openai` 时的行为不变。见 `docs/research/amazon-transcribe-voice-input.md`。本文保持当时的原貌。

```

Expected: 标题和正文不动，只在标题后面多一段引用说明。

- [ ] **Step 5: 在调研文档里补“试验结果”**

`docs/research/amazon-transcribe-voice-input.md` 顶部“标注约定”那一条之后加一行：

```markdown
- 后续：已按本文接入，见 `.scratch/voice-input/plans/02-amazon-transcribe.md`；2026-12-18 的真实调用见下文“试验结果”。
```

并在“## 来源列表”之前加一节：

```markdown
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
```

Expected: 调研文档仍以中文为主，没有改动其他章节。

- [ ] **Step 6: 检查文档改动**

```bash
grep -n "LG_STT" README.md .env.example
bash -n .env.example && (set -a; . ./.env.example; echo "sourced; LG_STT_PROVIDER=[${LG_STT_PROVIDER-unset}]")
```

Expected: README 里有 `LG_STT_PROVIDER`、`LG_STT_MODEL`、`LG_STT_LANGUAGE`、`LG_STT_REGION` 四行表格；`.env.example` 的这几项都是注释；`source` 之后变量保持未设置。

## Task 4: 真实验证（由我执行）和全量测试

**Files:**

- Create: `.scratch/voice-input/transcribe/say.txt`、`.scratch/voice-input/transcribe/make_wav.ps1`、`.scratch/voice-input/transcribe/verify_http.py`

**Interfaces:**

- Consumes: Task 1–2 的 `POST /transcribe`（真实服务，`LG_PROVIDER=bedrock` 的默认 Transcribe 路径）。
- Produces: 无（验证脚本，不进应用代码）。

**Checks:**

- 真实验证脚本自己断言；全量：`uv run --no-sync pytest -q`

- [ ] **Step 1: 写样本文本和生成脚本**

`.scratch/voice-input/transcribe/say.txt`（UTF-8，两行）：

```
今天下午三点开会，请帮我查一下上个月的销售报表，一共是一千二百三十四元。
请用 Python 写一个函数，把知识库里的文档上传到服务器。
```

`.scratch/voice-input/transcribe/make_wav.ps1`：

```powershell
param([Parameter(Mandatory = $true)][string]$Out)
Add-Type -AssemblyName System.Speech
$lines = Get-Content -Encoding UTF8 "$PSScriptRoot\say.txt" | Where-Object { $_.Trim() -ne "" }
$fmt = New-Object System.Speech.AudioFormat.SpeechAudioFormatInfo(16000, [System.Speech.AudioFormat.AudioBitsPerSample]::Sixteen, [System.Speech.AudioFormat.AudioChannel]::Mono)
$i = 1
foreach ($line in $lines) {
    $synth = New-Object System.Speech.Synthesis.SpeechSynthesizer
    $synth.SelectVoice("Microsoft Huihui Desktop")
    $synth.SetOutputToWaveFile("$Out\sample$i.wav", $fmt)
    $synth.Speak($line)
    $synth.Dispose()
    "wrote sample$i.wav"
    $i++
}
```

Expected: 两个文件创建成功；录音输出到仓库之外的目录，不进提交。

- [ ] **Step 2: 写 HTTP 验证脚本**

`.scratch/voice-input/transcribe/verify_http.py`：

```python
"""Posts the two sample recordings to a running `lgagent serve` and checks what comes back.

    uv run --no-sync python .scratch/voice-input/transcribe/verify_http.py <port> <directory with sample1.wav and sample2.wav>
"""

import sys
from pathlib import Path

import httpx

EXPECTED = {
    "sample1.wav": "今天下午3点开会，请帮我查一下上个月的销售报表，一共是1,234元。",
    "sample2.wav": "请用 Python 写一个函数，把知识库里的文档上传到服务器。",
}

port, folder = sys.argv[1], Path(sys.argv[2])
failed = False
for name, want in EXPECTED.items():
    reply = httpx.post(
        f"http://127.0.0.1:{port}/transcribe",
        content=(folder / name).read_bytes(),
        headers={"X-User-Id": "verify", "Content-Type": "audio/wav"},
        timeout=60,
    )
    text = reply.json().get("text") if reply.status_code == 200 else None
    print(name, reply.status_code, "MATCH" if text == want else "DIFF", ascii(text))
    failed |= text != want
raise SystemExit(1 if failed else 0)
```

Expected: 文件创建成功。

- [ ] **Step 3: 生成录音、启动真实服务、验证、停止服务**

```bash
OUT="C:/Users/daneding/AppData/Local/Temp/opencode"
powershell -NoProfile -ExecutionPolicy Bypass -File .scratch/voice-input/transcribe/make_wav.ps1 -Out "$OUT"

set -a; . ./.env; set +a
export AWS_REGION="${AWS_REGION:-$(aws configure get region)}"
.venv/Scripts/python.exe -c "import sys; sys.argv = ['lgagent', 'serve', '--port', '8765']; from lgagent.cli import run; run()" > "$OUT/serve.log" 2>&1 &
SERVER=$!
sleep 10
uv run --no-sync python .scratch/voice-input/transcribe/verify_http.py 8765 "$OUT"; STATUS=$?
kill $SERVER
echo "verify exit: $STATUS"
```

Expected: `.env` 里是 `LG_PROVIDER=bedrock` 且没设 `LG_STT_PROVIDER`，所以走 Transcribe。依次打印 `wrote sample1.wav`、`wrote sample2.wav`，然后两行 `sampleN.wav 200 MATCH '...'`，最后 `verify exit: 0`。服务会打开仓库目录下的 `sessions.db`（已被 `.gitignore` 忽略）。

- [ ] **Step 4: 失败时的处理**

按这个对应关系排查，不要改应用代码来迁就：

- `502` 加 `could not transcribe the audio`：看 `$OUT/serve.log` 里 `could not transcribe a recording` 后面的异常类型，`AccessDeniedException` 是缺 `transcribe:TranscribeAudio`，`NoCredentialsError` 或 `PartialCredentialsError` 是没有 IAM 凭证。
- `DIFF`：识别结果和预期有出入（ASR 有一定波动）：先看 `ascii(text)` 是否只是个别字不同，不是实现问题则把预期改成实际结果并在调研文档的“试验结果”里注明。
- 连接超时或证书错误：公司网络拦截 TLS，设 `AWS_CA_BUNDLE`（见 README）。

Expected: 无需处理；这一步只在 Step 3 失败时才用。

- [ ] **Step 5: 对话模型路径回归（`openai` 方式不变）**

对话模型路径已经由 `tests/test_stt.py` 原有的 4 个测试和 `tests/test_server_transcribe.py` 原有的 7 个测试覆盖，它们在 Task 2 之后都应保持通过。**不做**真实的 DMXAPI 调用（`.env` 是 `LG_PROVIDER=bedrock`，没有用 DMXAPI 的转写配置）。

```bash
uv run --no-sync pytest tests/test_stt.py tests/test_server_transcribe.py -q
```

Expected: 26 passed。

- [ ] **Step 6: 全量测试**

```bash
uv run --no-sync pytest -q
git diff --check
git status --short
```

Expected: **785 passed、2 skipped**（基线 763 + Task 1 修好的 7 + 新增 15）；`git diff --check` 无空白问题；`git status` 只有本计划涉及的文件：`src/lgagent/server.py`、`src/lgagent/stt.py`、`pyproject.toml`、`uv.lock`、`tests/fakes.py`、`tests/test_stt.py`、`tests/test_server_transcribe.py`、`README.md`、`.env.example`、两份文档（ADR 0006 和调研文档），以及 `.scratch/voice-input/` 下的计划和验证脚本。

## 修订记录（执行时）

提交前审查（Standards 和 Spec 两个并行审查）发现并做了下面这些修订，计划里的代码块以最终代码为准：

- **区域默认值（返工）**：计划写“没设 `LG_STT_REGION` 时沿用 `AWS_REGION`”，但 boto3 只读 `AWS_DEFAULT_REGION` 和 profile，不读 `AWS_REGION`，只设 `AWS_REGION` 时 `NoRegionError`（审查员和本人都复现了；之前的真实验证因 profile 带区域而没发现）。`_transcribe_client` 改成 `LG_STT_REGION` → `AWS_REGION` → boto3 自己的查找，新增 3 个测试（`test_the_region_of_amazon_transcribe_is_the_stt_one_then_aws_region_then_botocores_own`，先红后绿）。README 和 `.env.example` 的区域说明相应改写。
- **注释**：`tidy` 加 `shortcut:` 说明只处理中文（假名和谚文不在 `CJK` 里）；读超时固定 30 秒加 `shortcut:` 说明。
- **测试整理**：`no_voice_environment` 自动夹具挪到 `test_stt.py` 顶部；`tidy` 的测试改成参数化（4 个用例）；去掉一条冗余断言。因此新增测试数是 15 + 3（区域）+ 3（参数化多出的用例）= 21，全量预期 791 passed。
- **文档**：README 说明清理只对中文；调研文档“后续”一条补充“第 4 节的选择方式已被取代”；ADR 后续说明把“Bedrock 里没有适合中文的转写模型”改成与调研一致的说法（能收音频的对话模型只有 Voxtral 且效果不好，Nova Sonic 不支持中文）。
- **没有采纳的审查意见（判断题）**：重命名 `recognise`、`CJK`、`tidy`；`LG_PROVIDER == "bedrock"` 判断的重复；`_provider()` 的字符串返回值和测试里直接调私有函数。
