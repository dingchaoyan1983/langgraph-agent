# 01: 语音输入：聊天输入框录音，后端用 qwen3.8-omni-flash 转写，文字回填输入框

**Goal:** 用户点输入框里的麦克风说一段话（最长 60 秒），音频转成文字追加到输入框末尾，由用户确认后照常发送；音频不保存、不进附件。

**Architecture:** 前端 `MediaRecorder` 录音，`decodeAudioData` 解码后用 `OfflineAudioContext` 重采样成 16 kHz 单声道，自己编码成 WAV；峰值太低或不足 0.5 秒就不上传。`Api.transcribe` 把 WAV 原样 `POST /transcribe`。后端 `create_app` 多收一个可选的 `transcribe` 函数；路由复用 `_guarded`、`_read`、`_REFUSALS`；`stt.make_transcriber` 造出这个函数：先按文件头检查是 WAV，再用 `make_model(LG_STT_MODEL)` 发一次 `/chat/completions`，内容是写死的转写提示词加 `input_audio` 块，带 `reasoning_effort="none"`。`Composer` 多一个麦克风按钮，状态为 `idle → starting → recording → transcribing → idle`，在 `running`、`compacting`、`rule === false` 时禁用并丢弃进行中的录音或转写。

**Tech Stack:** Python 3.12、FastAPI、langchain-openai、pytest + pytest-asyncio；TypeScript、React 19、Vitest、`@testing-library/react`、lucide-react。

**Spec:** 对话里确认的范围（Q1–Q10 全部按推荐）。词汇见 `CONTEXT.md` 的“语音输入”；决策见 `docs/adr/0006-voice-input-transcribes-through-a-chat-model.md`；调研见 `docs/research/voice-input.md`。

**Ticket:** 无。

**Global Constraints:**

- 转写走 `{LG_BASE_URL}/chat/completions` 的 `input_audio` 块，不走 `/audio/transcriptions`（ADR 0006）。模型名来自 `LG_STT_MODEL`，默认 `qwen3.8-omni-flash`，沿用 `LG_BASE_URL`、`DMXAPI_API_KEY`、`LG_MODEL_TIMEOUT`。
- 转写请求必须带 `reasoning_effort="none"`（实测 DMXAPI 接受，思考内容为空）。转写提示词写死，用户的话和任何外部文字都不拼进去。
- 前端上传 16 kHz 单声道 16 位 WAV；后端只接受 WAV，按文件头（`RIFF….WAVE`）判断，不信 `Content-Type`；体积上限沿用 `engine.max_attachment_bytes`（默认 5 MB），超了 413。
- 前端在上传前挡掉没声音的录音：时长不足 0.5 秒或峰值低于 0.01 时不上传，提示“没听到声音，请重试”（实测 2 秒静音会被模型“转写”成一句话）。
- 交互：点一下开始、再点一下结束，最长 `MAX_SECONDS = 60` 秒自动结束。结果追加到 `textarea` 末尾，已有文字非空且不以空白结尾时先补一个空格，用 `setText(prev => …)` 写入；写入后聚焦输入框；**不自动发送**；模型返回空时提示“没识别到内容”，不改输入框。
- 禁用：麦克风按钮在 `running`、`compacting`、`rule === false` 时禁用；录音或转写进行中这些状态变成真，录音被取消、晚到的转写结果被丢弃。录音和转写期间发送按钮禁用，Enter 也不发送。
- 错误：非 WAV 400（文字 `not a WAV recording`）；体积超限 413；缺 `X-User-Id` 401；转写失败 502，文字固定为 `could not transcribe the audio`，不透出上游详情；未配置转写函数时 404（`voice input is not configured`）。前端把错误显示在输入框上方现有的 `role="alert"` 提示行。
- 隐私：音频只在内存里经过后端，不落盘；日志不记录音频和转写文字。
- 按钮只在浏览器有 `MediaRecorder` 和 `navigator.mediaDevices.getUserMedia` 时出现；不加能力探测接口。
- 本次不做：流式出字、自动发送、限流、选识别语言、iframe 麦克风权限、非 WAV 格式、输入法组合输入的专门处理（记为已知风险，真机验证后再定）。
- 测试里不调用真实 DMXAPI；只有第 8 个任务的浏览器验证会用 `.env` 里的 key 请求一次真实转写。
- 当前工作区有与本次无关的未跟踪文件（`.mcp.json`、`docs/research/open-source-knowledge-base.md`），提交时不要带上；`CONTEXT.md`、ADR 0006、`docs/research/voice-input.md` 属于本次，随这批提交。

**Checks:**

- 后端（仓库根目录）：`uv run pytest tests/test_stt.py tests/test_server_transcribe.py -q`；最后 `uv run pytest -q`
- 前端（`playground/`）：`pnpm typecheck`；`pnpm vitest run src/core/voice.test.ts src/core/api.test.ts src/components/Composer.test.tsx`；最后 `pnpm test`

---

## Task 1: 转写函数 `stt.py`

**Files:**

- Create: `src/lgagent/stt.py`
- Test: `tests/test_stt.py`

**Interfaces:**

- Consumes: `make_model(name: str | None) -> ReasoningChatOpenAI`（`src/lgagent/models.py:18`）；测试里的 `FakeModel`、`ai`（`tests/fakes.py`）。
- Produces:
  - `PROMPT: str`
  - `class InvalidAudio(Exception)`，`class TranscriptionFailed(Exception)`
  - `make_transcriber(model: BaseChatModel | None = None) -> Callable[[bytes], Awaitable[str]]`：入参是 WAV 字节，返回去掉首尾空白的文字；不是 WAV 抛 `InvalidAudio`；模型出错抛 `TranscriptionFailed`（文字只有异常类名）。

**Checks:**

- `uv run pytest tests/test_stt.py -q`

- [ ] **Step 1: 写失败的测试**

新建 `tests/test_stt.py`：

```python
import base64

import pytest

from fakes import FakeModel, ai
from lgagent.stt import PROMPT, InvalidAudio, TranscriptionFailed, make_transcriber

WAV = b"RIFF\x24\x00\x00\x00WAVEfmt "


class Hearing(FakeModel):
    """A FakeModel that also keeps the keyword arguments each call was made with."""

    kwargs: list[dict] = []

    async def _agenerate(self, messages, stop=None, run_manager=None, **kwargs):
        self.kwargs.append(kwargs)
        return await super()._agenerate(messages, stop, run_manager, **kwargs)


async def test_the_recording_goes_to_the_model_as_input_audio_with_the_fixed_prompt():
    model = Hearing(respond=lambda messages: ai("  你好。\n"))
    text = await make_transcriber(model)(WAV)
    assert text == "你好。"
    (message,) = model.seen[0]
    assert message.content == [
        {"type": "text", "text": PROMPT},
        {"type": "input_audio", "input_audio": {"data": "data:;base64," + base64.b64encode(WAV).decode(), "format": "wav"}},
    ]
    assert model.kwargs == [{"reasoning_effort": "none"}]


async def test_something_that_is_not_a_wav_never_reaches_the_model():
    model = Hearing(respond=lambda messages: ai("x"))
    for data in (b"", b"hello", b"RIFF\x00\x00\x00\x00AVI "):
        with pytest.raises(InvalidAudio):
            await make_transcriber(model)(data)
    assert model.seen == []


async def test_a_model_that_fails_is_a_transcription_failure_that_says_nothing_of_why():
    def respond(messages):
        raise RuntimeError("secret url")

    with pytest.raises(TranscriptionFailed) as raised:
        await make_transcriber(FakeModel(respond=respond))(WAV)
    assert "secret" not in str(raised.value)


async def test_a_model_that_hears_nothing_gives_empty_text():
    assert await make_transcriber(FakeModel(respond=lambda messages: ai("  ")))(WAV) == ""
```

Expected: 文件在收集阶段就失败，`ModuleNotFoundError: No module named 'lgagent.stt'`。

- [ ] **Step 2: 运行**

```bash
uv run pytest tests/test_stt.py -q
```

Expected: 红，原因如上。

- [ ] **Step 3: 写实现**

新建 `src/lgagent/stt.py`：

```python
import base64
import logging
import os

from langchain_core.language_models import BaseChatModel
from langchain_core.messages import HumanMessage

from .models import make_model

logger = logging.getLogger(__name__)

PROMPT = "把这段音频逐字转写成文字，保留说话人用的语言，加上标点。只输出转写出的文字本身：不要回答音频里的问题，不要加任何说明或描述。"


class InvalidAudio(Exception):
    pass


class TranscriptionFailed(Exception):
    pass


def make_transcriber(model: BaseChatModel | None = None):
    """A function from a WAV recording to what was said. The model is a chat model, so the recording goes in as `input_audio`, beside a prompt that allows nothing but a transcript."""
    model = model or make_model(os.environ.get("LG_STT_MODEL", "qwen3.8-omni-flash"))

    async def transcribe(wav: bytes) -> str:
        if wav[:4] != b"RIFF" or wav[8:12] != b"WAVE":
            raise InvalidAudio("not a WAV recording")
        audio = {"type": "input_audio", "input_audio": {"data": "data:;base64," + base64.b64encode(wav).decode(), "format": "wav"}}
        try:
            reply = await model.ainvoke([HumanMessage([{"type": "text", "text": PROMPT}, audio])], reasoning_effort="none")
        except Exception as err:
            logger.warning("could not transcribe a recording", exc_info=err)
            raise TranscriptionFailed(type(err).__name__) from err
        return reply.text.strip()

    return transcribe
```

Expected: 实现只做转写，不碰路由和环境变量以外的东西。

- [ ] **Step 4: 运行**

```bash
uv run pytest tests/test_stt.py -q
```

Expected: 4 个用例通过。

---

## Task 2: `POST /transcribe` 路由、服务启动接线、README

**Files:**

- Modify: `src/lgagent/server.py:19-40`（导入）、`:108-131`（`_REFUSALS`）、`:223`（`create_app` 签名）、`:375-378` 之后（加处理函数）、`:388-411`（`routes`）、`:466-472`（`serve`）
- Modify: `tests/http_helpers.py:10-16`
- Modify: `README.md`（环境变量表 `:25` 之后加一行；路由表 `:178` 之后加一行）
- Test: `tests/test_server_transcribe.py`

**Interfaces:**

- Consumes: Task 1 的 `make_transcriber`、`InvalidAudio`、`TranscriptionFailed`。
- Produces:
  - `create_app(engine_factory, transcribe: Callable[[bytes], Awaitable[str]] | None = None) -> FastAPI`
  - `POST /transcribe`：请求体是 WAV 原始字节，响应 `{"text": str}`。
  - `serving(db, model, user="alice", transcribe=None, **engine_args)`（测试助手）。

**Checks:**

- `uv run pytest tests/test_server_transcribe.py tests/test_server.py -q`

- [ ] **Step 1: 测试助手接受 `transcribe`**

改 `tests/http_helpers.py` 的 `serving`：

```python
@asynccontextmanager
async def serving(db, model, user="alice", transcribe=None, **engine_args):
    """An HTTP client for an app over a real Engine, and that Engine; requests carry `user` unless a test says otherwise."""
    app = create_app(lambda: Engine.open(db, model, **engine_args), transcribe=transcribe)
    async with app.router.lifespan_context(app):
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test", headers={"X-User-Id": user}) as http:
            yield http, app.state.engine
```

Expected: 这一步先不运行。`create_app` 还不认 `transcribe` 参数，所有用 `serving` 的用例在 Step 4 补上之前都会失败，Step 3 的红灯会同时包含它们。

- [ ] **Step 2: 写失败的测试**

新建 `tests/test_server_transcribe.py`：

```python
import pytest

from fakes import FakeModel, ai
from http_helpers import serving
from lgagent.stt import make_transcriber

WAV = b"RIFF\x24\x00\x00\x00WAVEfmt "
CHAT = FakeModel(respond=lambda messages: ai("unused"))


@pytest.fixture
def db(tmp_path):
    return str(tmp_path / "sessions.db")


def hearing(text="你好。"):
    return make_transcriber(FakeModel(respond=lambda messages: ai(text)))


async def test_a_recording_comes_back_as_text(db):
    async with serving(db, CHAT, transcribe=hearing()) as (http, _):
        said = await http.post("/transcribe", content=WAV, headers={"Content-Type": "audio/wav"})
        assert said.status_code == 200
        assert said.json() == {"text": "你好。"}


async def test_a_recording_with_nothing_in_it_is_still_a_200_with_empty_text(db):
    async with serving(db, CHAT, transcribe=hearing(" ")) as (http, _):
        assert (await http.post("/transcribe", content=WAV)).json() == {"text": ""}


async def test_it_needs_to_know_the_user(db):
    async with serving(db, CHAT, transcribe=hearing()) as (http, _):
        assert (await http.post("/transcribe", content=WAV, headers={"X-User-Id": ""})).status_code == 401


async def test_something_that_is_not_a_wav_is_a_400(db):
    async with serving(db, CHAT, transcribe=hearing()) as (http, _):
        refused = await http.post("/transcribe", content=b"hello")
        assert refused.status_code == 400
        assert refused.json() == {"error": "not a WAV recording"}


async def test_a_recording_over_the_attachment_limit_is_a_413(db):
    async with serving(db, CHAT, transcribe=hearing(), max_attachment_bytes=64) as (http, _):
        refused = await http.post("/transcribe", content=WAV + b"0" * 100)
        assert refused.status_code == 413
        assert refused.json() == {"error": "the body is too large"}


async def test_a_model_that_fails_is_a_502_that_says_nothing_of_why(db):
    def respond(messages):
        raise RuntimeError("secret url")

    async with serving(db, CHAT, transcribe=make_transcriber(FakeModel(respond=respond))) as (http, _):
        failed = await http.post("/transcribe", content=WAV)
        assert failed.status_code == 502
        assert failed.json() == {"error": "could not transcribe the audio"}


async def test_without_a_transcriber_there_is_nothing_to_call(db):
    async with serving(db, CHAT) as (http, _):
        missing = await http.post("/transcribe", content=WAV)
        assert missing.status_code == 404
        assert missing.json() == {"error": "voice input is not configured"}
```

Expected: 新用例和用到 `serving` 的旧用例都因 `create_app() got an unexpected keyword argument 'transcribe'` 失败。

- [ ] **Step 3: 运行**

```bash
uv run pytest tests/test_server_transcribe.py -q
```

Expected: 新增的 7 个用例全红，原因如上；其他用 `serving` 的测试文件同样会红，原因相同。

- [ ] **Step 4: 改 `server.py`**

导入处（`from .sessions import InvalidCursor` 之后）加：

```python
from .stt import InvalidAudio, TranscriptionFailed, make_transcriber
```

`_REFUSALS` 里 `AuthFailed` 那行之后加：

```python
    InvalidAudio: (400, None),  # its text is ours
    TranscriptionFailed: (502, "could not transcribe the audio"),
```

`create_app` 签名改为：

```python
def create_app(engine_factory, transcribe=None) -> FastAPI:
    """The HTTP face of an Engine. It trusts `X-User-Id` and does no authentication: run it behind something that does. `transcribe` turns a WAV recording into text; without it there is no voice input."""
```

在 `cancel_authorization` 之后、`oauth_callback` 之前加：

```python
    @_guarded
    async def transcribe_audio(request: Request, user_id: str) -> Response:
        if transcribe is None:
            return _error(404, "voice input is not configured")
        audio = await _read(request, engine_for(request).max_attachment_bytes)
        return JSONResponse({"text": await transcribe(audio)})
```

`routes` 里 `("/mcp/{name}/authorize/complete", ...)` 之后加：

```python
        ("/transcribe", transcribe_audio, ["POST"], None),
```

`serve()` 里最后一行 `create_app(engine_factory)` 改为：

```python
    config = uvicorn.Config(create_app(engine_factory, transcribe=make_transcriber()), host=args.host, port=args.port, timeout_graceful_shutdown=5)
```

Expected: 其余路由不变；`make_transcriber()` 在 `serve()` 开始时就要 `DMXAPI_API_KEY`，和主模型一样。

- [ ] **Step 5: README**

环境变量表 `LG_GUARD_MODEL` 那行之后加：

```markdown
| `LG_STT_MODEL` | `qwen3.8-omni-flash` | 语音输入的转写模型；走 `LG_BASE_URL` 的 `/chat/completions`，要能接收 `input_audio`。 |
```

路由表 `POST /sessions/{id}/compact` 那行之后加：

```markdown
| `POST /transcribe` | 语音输入：请求体是 16 kHz 单声道 WAV 的原始字节，返回 `{"text": "…"}`（模型没听出内容时是空串）。不是 WAV 时 400，超过单个附件上限时 413，转写失败时 502（`could not transcribe the audio`）；音频不保存、不记日志 |
```

Expected: 表格列数与相邻行一致。

- [ ] **Step 6: 运行**

```bash
uv run pytest tests/test_server_transcribe.py tests/test_stt.py tests/test_server.py -q
```

Expected: 全部通过。

---

## Task 3: 前端纯函数 `core/voice.ts`

**Files:**

- Create: `playground/src/core/voice.ts`
- Test: `playground/src/core/voice.test.ts`

**Interfaces:**

- Produces:
  - `RATE = 16000`、`MAX_SECONDS = 60`
  - `type Clip = { wav: Blob; seconds: number; peak: number }`
  - `type Recording = { stop(): Promise<Clip>; cancel(): void }`
  - `type Voice = { start(): Promise<Recording>; transcribe(wav: Blob): Promise<string> }`
  - `peakOf(samples: Float32Array): number`
  - `heard(clip: Pick<Clip, "seconds" | "peak">): boolean`
  - `wavBytes(samples: Float32Array, rate: number): ArrayBuffer`

**Checks:**

- `pnpm typecheck`
- `pnpm vitest run src/core/voice.test.ts`

- [ ] **Step 1: 写失败的测试**

新建 `playground/src/core/voice.test.ts`：

```ts
import { describe, expect, it } from "vitest";
import { heard, peakOf, wavBytes } from "./voice.ts";

describe("wavBytes", () => {
  it("writes the samples as 16-bit mono PCM under a WAV header", () => {
    const bytes = wavBytes(Float32Array.of(0, 0.25, -0.25, 1, -1, 2), 16000);
    const view = new DataView(bytes);
    const tag = (at: number) => String.fromCharCode(...new Uint8Array(bytes, at, 4));
    expect([tag(0), tag(8), tag(12), tag(36)]).toEqual(["RIFF", "WAVE", "fmt ", "data"]);
    expect(bytes.byteLength).toBe(44 + 6 * 2);
    expect(view.getUint32(4, true)).toBe(36 + 12);
    expect([view.getUint16(20, true), view.getUint16(22, true), view.getUint32(24, true), view.getUint16(34, true)]).toEqual([1, 1, 16000, 16]);
    expect(view.getUint32(40, true)).toBe(12);
    expect([0, 1, 2, 3, 4, 5].map((i) => view.getInt16(44 + i * 2, true))).toEqual([0, 8192, -8192, 32767, -32767, 32767]);
  });
});

describe("peakOf", () => {
  it("is the loudest sample, whichever way it points", () => {
    expect(peakOf(Float32Array.of(0.1, -0.4, 0.2))).toBeCloseTo(0.4);
    expect(peakOf(new Float32Array(0))).toBe(0);
  });
});

describe("heard", () => {
  it("takes a clip that is long and loud enough, and not one that is short or flat", () => {
    expect(heard({ seconds: 2, peak: 0.2 })).toBe(true);
    expect(heard({ seconds: 0.2, peak: 0.2 })).toBe(false);
    expect(heard({ seconds: 2, peak: 0.005 })).toBe(false);
  });
});
```

Expected: 文件因找不到 `./voice.ts` 而失败。

- [ ] **Step 2: 运行**

```bash
cd playground && pnpm vitest run src/core/voice.test.ts
```

Expected: 红，`Failed to resolve import "./voice.ts"`。

- [ ] **Step 3: 写实现**

新建 `playground/src/core/voice.ts`：

```ts
/** What the model gets: 16 kHz is plenty for speech, and a minute of it is under 2 MB. */
export const RATE = 16000;
export const MAX_SECONDS = 60;
const MIN_SECONDS = 0.5;
// shortcut: one fixed floor for every microphone; tune it when a real one is too quiet or too noisy.
const MIN_PEAK = 0.01;

export type Clip = { wav: Blob; seconds: number; peak: number };
/** A recording under way; `stop` ends it and gives the clip, `cancel` throws it away. */
export type Recording = { stop(): Promise<Clip>; cancel(): void };
export type Voice = { start(): Promise<Recording>; transcribe(wav: Blob): Promise<string> };

export function peakOf(samples: Float32Array): number {
  let peak = 0;
  for (const s of samples) peak = Math.max(peak, Math.abs(s));
  return peak;
}

/** Whether there is anything to send: a model asked to transcribe silence makes up a sentence. */
export const heard = (clip: Pick<Clip, "seconds" | "peak">): boolean => clip.seconds >= MIN_SECONDS && clip.peak >= MIN_PEAK;

export function wavBytes(samples: Float32Array, rate: number): ArrayBuffer {
  const bytes = samples.length * 2;
  const out = new ArrayBuffer(44 + bytes);
  const view = new DataView(out);
  const tag = (at: number, text: string) => [...text].forEach((c, i) => view.setUint8(at + i, c.charCodeAt(0)));
  tag(0, "RIFF");
  view.setUint32(4, 36 + bytes, true);
  tag(8, "WAVE");
  tag(12, "fmt ");
  view.setUint32(16, 16, true);
  view.setUint16(20, 1, true); // PCM
  view.setUint16(22, 1, true); // mono
  view.setUint32(24, rate, true);
  view.setUint32(28, rate * 2, true);
  view.setUint16(32, 2, true);
  view.setUint16(34, 16, true);
  tag(36, "data");
  view.setUint32(40, bytes, true);
  samples.forEach((s, i) => view.setInt16(44 + i * 2, Math.round(Math.max(-1, Math.min(1, s)) * 32767), true));
  return out;
}
```

Expected: 实现只含纯函数和类型。

- [ ] **Step 4: 运行**

```bash
cd playground && pnpm vitest run src/core/voice.test.ts && pnpm typecheck
```

Expected: 3 个用例通过，类型检查通过。

---

## Task 4: `Api.transcribe` 与开发服务器代理

**Files:**

- Modify: `playground/src/core/api.ts:40-46`（`request`）、`:79-81` 之后（加 `transcribe`）
- Modify: `playground/vite.config.ts:10-15`
- Test: `playground/src/core/api.test.ts`（在 `"asks the engine to compress a session"` 之后加一个用例）

**Interfaces:**

- Consumes: `HttpError`、`errorText`（同文件）。
- Produces: `Api.transcribe(wav: Blob): Promise<string>`；`request` 的 `body` 是 `Blob` 时原样发送，`Content-Type` 取 `blob.type`。

**Checks:**

- `pnpm typecheck`
- `pnpm vitest run src/core/api.test.ts`

- [ ] **Step 1: 写失败的测试**

在 `api.test.ts` 的 `"asks the engine to compress a session"` 用例之后加：

```ts
  it("sends a recording as it is, and reads what was said", async () => {
    const { api, calls } = fakeFetch(() => json({ text: "你好。" }));
    const wav = new Blob(["RIFF"], { type: "audio/wav" });
    expect(await api.transcribe(wav)).toBe("你好。");
    expect(calls[0]).toMatchObject({ url: "/transcribe", method: "POST", headers: { "X-User-Id": "alice", "Content-Type": "audio/wav" } });
    expect(calls[0].body).toBe(wav);
  });

  it("turns a refused recording into an HttpError with the server's words", async () => {
    const { api } = fakeFetch(() => json({ error: "could not transcribe the audio" }, 502));
    await expect(api.transcribe(new Blob(["x"], { type: "audio/wav" }))).rejects.toMatchObject({ status: 502, message: "could not transcribe the audio" });
  });
```

Expected: 两个用例因 `api.transcribe is not a function` 失败。

- [ ] **Step 2: 运行**

```bash
cd playground && pnpm vitest run src/core/api.test.ts
```

Expected: 新增两个红，原有用例通过。

- [ ] **Step 3: 改 `api.ts`**

`request` 里把头和 body 的两行改为：

```ts
  private async request(path: string, { method = "GET", body, signal }: Init = {}): Promise<Response> {
    const headers: Record<string, string> = { "X-User-Id": this.user() };
    const raw = body instanceof Blob;
    if (body !== undefined) headers["Content-Type"] = raw ? body.type : "application/json";
    const res = await this.fetcher(path, { method, headers, body: body === undefined ? undefined : raw ? body : JSON.stringify(body), signal });
    if (!res.ok) throw new HttpError(res.status, await errorText(res));
    return res;
  }
```

在 `compact` 之后加：

```ts
  /** What a 16 kHz mono WAV recording says. */
  async transcribe(wav: Blob): Promise<string> {
    return (await this.json<{ text: string }>("/transcribe", { method: "POST", body: wav })).text;
  }
```

- [ ] **Step 4: 开发服务器代理**

`vite.config.ts` 的 `proxy` 里加：

```ts
      "/transcribe": engine,
```

Expected: 没有这一行，开发服务器上的 `/transcribe` 会落到 Vite 自己的 404。

- [ ] **Step 5: 运行**

```bash
cd playground && pnpm vitest run src/core/api.test.ts && pnpm typecheck
```

Expected: 全部通过。

---

## Task 5: 浏览器录音 `core/recorder.ts`

**Files:**

- Create: `playground/src/core/recorder.ts`

**Interfaces:**

- Consumes: Task 3 的 `Clip`、`Recording`、`RATE`、`peakOf`、`wavBytes`。
- Produces: `canRecord(): boolean`；`startRecording(): Promise<Recording>`（拿不到麦克风时 reject）。

**Checks:**

- `pnpm typecheck`

jsdom 里没有 `MediaRecorder`、`getUserMedia`、`AudioContext`，所以这个文件不写单元测试，行为由 Task 8 的浏览器验证证明；`Composer` 通过注入的 `Voice` 在 Task 6 里用假实现测试。

- [ ] **Step 1: 写实现**

新建 `playground/src/core/recorder.ts`：

```ts
import { RATE, peakOf, wavBytes, type Clip, type Recording } from "./voice.ts";

const TYPES = ["audio/webm;codecs=opus", "audio/mp4", "audio/ogg;codecs=opus"];

export const canRecord = (): boolean => typeof MediaRecorder !== "undefined" && typeof navigator !== "undefined" && !!navigator.mediaDevices?.getUserMedia;

/** What the model can take: the recording decoded, mixed down and resampled to 16 kHz mono, written as WAV. */
async function toClip(recorded: Blob): Promise<Clip> {
  const context = new AudioContext();
  try {
    const decoded = await context.decodeAudioData(await recorded.arrayBuffer());
    const offline = new OfflineAudioContext(1, Math.max(1, Math.ceil(decoded.duration * RATE)), RATE);
    const source = offline.createBufferSource();
    source.buffer = decoded;
    source.connect(offline.destination);
    source.start();
    const samples = (await offline.startRendering()).getChannelData(0);
    return { wav: new Blob([wavBytes(samples, RATE)], { type: "audio/wav" }), seconds: decoded.duration, peak: peakOf(samples) };
  } finally {
    void context.close();
  }
}

/** Starts the microphone at once: a browser only asks for permission inside the click that began it. */
export async function startRecording(): Promise<Recording> {
  const stream = await navigator.mediaDevices.getUserMedia({ audio: true });
  const release = () => stream.getTracks().forEach((track) => track.stop());
  const mimeType = TYPES.find((type) => MediaRecorder.isTypeSupported(type));
  const recorder = new MediaRecorder(stream, mimeType ? { mimeType } : undefined);
  const chunks: Blob[] = [];
  recorder.ondataavailable = (e) => {
    if (e.data.size) chunks.push(e.data);
  };
  recorder.start();
  return {
    stop: () =>
      new Promise<Clip>((resolve, reject) => {
        recorder.onstop = () => {
          release();
          toClip(new Blob(chunks, { type: recorder.mimeType })).then(resolve, reject);
        };
        recorder.stop();
      }),
    cancel: () => {
      recorder.onstop = release;
      if (recorder.state === "inactive") release();
      else recorder.stop();
    },
  };
}
```

Expected: 返回的 `Recording.stop()` 在录音结束并解码完后 resolve。

- [ ] **Step 2: 类型检查**

```bash
cd playground && pnpm typecheck
```

Expected: 通过。

---

## Task 6: `Composer` 的麦克风按钮

**Files:**

- Modify: `playground/src/components/Composer.tsx`
- Modify: `playground/src/styles.css:525-526` 附近
- Test: `playground/src/components/Composer.test.tsx`

**Interfaces:**

- Consumes: Task 3 的 `Voice`、`Recording`、`MAX_SECONDS`、`heard`。
- Produces: `Composer` 多一个可选 prop `voice?: Voice`；没有它就不画按钮。按钮的可访问名：空闲 `语音输入`，录音中 `停止录音`，转写中 `转写中`。

**Checks:**

- `pnpm typecheck`
- `pnpm vitest run src/components/Composer.test.tsx`

- [ ] **Step 1: 写失败的测试**

在 `Composer.test.tsx` 顶部导入改为：

```tsx
import { act, cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";
import { Composer } from "./Composer.tsx";
import { MAX_SECONDS, type Clip, type Voice } from "../core/voice.ts";
```

文件末尾追加：

```tsx
const clip = (over: Partial<Clip> = {}): Clip => ({ wav: new Blob(["RIFF"], { type: "audio/wav" }), seconds: 2, peak: 0.3, ...over });
function fakeVoice({ heard = clip(), said = "你好" }: { heard?: Clip; said?: string | Promise<string> } = {}) {
  const recording = { stop: vi.fn(async () => heard), cancel: vi.fn() };
  const voice: Voice = { start: vi.fn(async () => recording), transcribe: vi.fn(async () => said) };
  return { voice, recording };
}
const mic = (name = "语音输入") => screen.getByRole("button", { name }) as HTMLButtonElement;
const speak = async () => {
  fireEvent.click(mic());
  fireEvent.click(await screen.findByRole("button", { name: "停止录音" }));
};

it("shows no microphone when the page cannot record", () => {
  render(<Composer {...base} />);
  expect(screen.queryByRole("button", { name: "语音输入" })).toBeNull();
});

it("records on one click, and on the next writes what was said at the end of the text", async () => {
  const { voice } = fakeVoice({ said: "再看看日志" });
  render(<Composer {...base} voice={voice} />);
  type("帮我查一下");
  await speak();
  await waitFor(() => expect(box().value).toBe("帮我查一下 再看看日志"));
  expect(voice.transcribe).toHaveBeenCalledWith(expect.any(Blob));
  expect(mic().disabled).toBe(false);
});

it("does not add a space after text that already ends in one, nor before the first words", async () => {
  const { voice } = fakeVoice({ said: "好" });
  render(<Composer {...base} voice={voice} />);
  await speak();
  await waitFor(() => expect(box().value).toBe("好"));
  type("看看\n");
  await speak();
  await waitFor(() => expect(box().value).toBe("看看\n好"));
});

it("does not send a recording that has no sound, and says so", async () => {
  const { voice } = fakeVoice({ heard: clip({ peak: 0.001 }) });
  render(<Composer {...base} voice={voice} />);
  await speak();
  expect((await screen.findByRole("alert")).textContent).toBe("没听到声音，请重试");
  expect(voice.transcribe).not.toHaveBeenCalled();
  expect(box().value).toBe("");
});

it("leaves the text alone and says so when nothing was recognized", async () => {
  const { voice } = fakeVoice({ said: "  " });
  render(<Composer {...base} voice={voice} />);
  type("草稿");
  await speak();
  expect((await screen.findByRole("alert")).textContent).toBe("没识别到内容");
  expect(box().value).toBe("草稿");
});

it("shows the server's words when the transcription fails, and can be used again", async () => {
  const { voice } = fakeVoice();
  voice.transcribe = vi.fn().mockRejectedValue(new Error("could not transcribe the audio"));
  render(<Composer {...base} voice={voice} />);
  await speak();
  expect((await screen.findByRole("alert")).textContent).toBe("could not transcribe the audio");
  await waitFor(() => expect(mic().disabled).toBe(false));
});

it("says the microphone cannot be used when the browser refuses it", async () => {
  const { voice } = fakeVoice();
  voice.start = vi.fn().mockRejectedValue(new Error("denied"));
  render(<Composer {...base} voice={voice} />);
  fireEvent.click(mic());
  expect((await screen.findByRole("alert")).textContent).toBe("无法使用麦克风，请检查浏览器权限");
  expect(mic().disabled).toBe(false);
});

it("cannot be started while a Run is going, while compressing, or for a shortcut that takes no request", () => {
  const { voice } = fakeVoice();
  const { rerender } = render(<Composer {...base} voice={voice} running />);
  expect(mic().disabled).toBe(true);
  rerender(<Composer {...base} voice={voice} compacting />);
  expect(mic().disabled).toBe(true);
  rerender(<Composer {...base} voice={voice} shortcuts={ruled} />);
  expect(mic().disabled).toBe(false);
  fireEvent.click(screen.getByRole("button", { name: "无要求" }));
  expect(mic().disabled).toBe(true);
});

it("throws the recording away when a Run starts under it", async () => {
  const { voice, recording } = fakeVoice();
  const { rerender } = render(<Composer {...base} voice={voice} />);
  fireEvent.click(mic());
  await screen.findByRole("button", { name: "停止录音" });
  rerender(<Composer {...base} voice={voice} running />);
  expect(recording.cancel).toHaveBeenCalledTimes(1);
  expect(mic().disabled).toBe(true);
  expect(voice.transcribe).not.toHaveBeenCalled();
});

it("cannot send while a recording is being turned into text, and can afterwards", async () => {
  let done!: (text: string) => void;
  const { voice } = fakeVoice({ said: new Promise<string>((resolve) => (done = resolve)) });
  const onSend = vi.fn().mockResolvedValue(true);
  render(<Composer {...base} onSend={onSend} voice={voice} />);
  type("先写一句");
  await speak();
  await waitFor(() => expect(mic("转写中").disabled).toBe(true));
  expect(sendButton().disabled).toBe(true);
  fireEvent.keyDown(box(), { key: "Enter" });
  expect(onSend).not.toHaveBeenCalled();
  await act(async () => done("再补一句"));
  await waitFor(() => expect(box().value).toBe("先写一句 再补一句"));
  expect(sendButton().disabled).toBe(false);
});

it("drops a transcription that comes back after the recording was given up", async () => {
  let done!: (text: string) => void;
  const { voice } = fakeVoice({ said: new Promise<string>((resolve) => (done = resolve)) });
  const { rerender } = render(<Composer {...base} voice={voice} />);
  await speak();
  await waitFor(() => expect(voice.transcribe).toHaveBeenCalled());
  rerender(<Composer {...base} voice={voice} running />);
  await act(async () => done("晚到的话"));
  expect(box().value).toBe("");
});

it("stops by itself after the longest recording", async () => {
  vi.useFakeTimers({ toFake: ["setTimeout", "clearTimeout"] });
  try {
    const { voice, recording } = fakeVoice();
    render(<Composer {...base} voice={voice} />);
    fireEvent.click(mic());
    await act(async () => {});
    expect(recording.stop).not.toHaveBeenCalled();
    await act(async () => {
      await vi.advanceTimersByTimeAsync(MAX_SECONDS * 1000);
    });
    expect(recording.stop).toHaveBeenCalledTimes(1);
  } finally {
    vi.useRealTimers();
  }
});
```

Expected: 新增用例都因找不到“语音输入”按钮而失败（`Composer` 还不认 `voice`）。

- [ ] **Step 2: 运行**

```bash
cd playground && pnpm vitest run src/components/Composer.test.tsx
```

Expected: 原有用例通过，新增 12 个红。

- [ ] **Step 3: 改 `Composer.tsx`**

导入改为：

```tsx
import { ArrowUp, LoaderCircle, Mic, Paperclip, Square, X } from "lucide-react";
import { useEffect, useRef, useState, type ChangeEvent, type KeyboardEvent } from "react";
import { ACCEPT, LIMITS, checkFile, formatSize, readFile } from "../core/attachments.ts";
import type { Shortcut } from "../core/host.ts";
import type { OutgoingAttachment } from "../core/types.ts";
import { MAX_SECONDS, heard, type Recording, type Voice } from "../core/voice.ts";
```

props 里 `shortcuts` 之后加：

```tsx
  /** What the page can do with a microphone; without it there is no voice input. */
  voice?: Voice;
```

解构参数里加 `voice,`。

在 `const picker = useRef<HTMLInputElement>(null);` 之后加：

```tsx
  const [phase, setPhase] = useState<"idle" | "starting" | "recording" | "transcribing">("idle");
  const recording = useRef<Recording | null>(null);
  const limit = useRef<ReturnType<typeof setTimeout> | undefined>(undefined);
  /** Counts the times what was under way was given up, so a recording or a transcription that comes back late is not written. */
  const epoch = useRef(0);
  const box = useRef<HTMLTextAreaElement>(null);
```

在 `blocked` 定义之后加：

```tsx
  const off = running || compacting || rule === false;

  const drop = () => {
    epoch.current++;
    clearTimeout(limit.current);
    recording.current?.cancel();
    recording.current = null;
    setPhase("idle");
  };
  useEffect(() => {
    if (off) drop();
  }, [off]);
  useEffect(() => drop, []);

  const finish = async () => {
    clearTimeout(limit.current);
    const taken = recording.current;
    if (!taken || !voice) return;
    recording.current = null;
    const mine = epoch.current;
    setPhase("transcribing");
    try {
      const clip = await taken.stop();
      if (mine !== epoch.current) return;
      if (!heard(clip)) return setProblem("没听到声音，请重试");
      const said = (await voice.transcribe(clip.wav)).trim();
      if (mine !== epoch.current) return;
      if (!said) return setProblem("没识别到内容");
      setText((t) => (t && !/\s$/.test(t) ? `${t} ` : t) + said);
      box.current?.focus();
    } catch (err) {
      if (mine === epoch.current) setProblem(err instanceof Error ? err.message : String(err));
    } finally {
      if (mine === epoch.current) setPhase("idle");
    }
  };

  const toggle = async () => {
    if (!voice) return;
    if (phase === "recording") return finish();
    if (phase !== "idle" || off) return;
    setProblem(null);
    setPhase("starting");
    const mine = epoch.current;
    let started: Recording;
    try {
      started = await voice.start();
    } catch {
      if (mine === epoch.current) {
        setPhase("idle");
        setProblem("无法使用麦克风，请检查浏览器权限");
      }
      return;
    }
    if (mine !== epoch.current) return started.cancel();
    recording.current = started;
    setPhase("recording");
    limit.current = setTimeout(() => void finish(), MAX_SECONDS * 1000);
  };
```

`send` 的第一行改为：

```tsx
    if (blocked || running || compacting || phase !== "idle") return;
```

`<textarea` 加 `ref={box}`。

底栏改为（把附件输入和按钮收进一组，再接麦克风）：

```tsx
      <div className="composer-bar">
        <div className="composer-tools">
          <input ref={picker} type="file" multiple hidden accept={ACCEPT} onChange={pick} aria-label="添加附件" />
          <button type="button" className="composer-button" aria-label="添加附件" title="添加附件" onClick={() => picker.current?.click()} disabled={running}>
            <Paperclip size={18} aria-hidden />
          </button>
          {voice && (
            <button
              type="button"
              className={`composer-button${phase === "recording" ? " recording" : ""}`}
              aria-label={phase === "recording" ? "停止录音" : phase === "transcribing" ? "转写中" : "语音输入"}
              title={phase === "recording" ? "停止录音" : phase === "transcribing" ? "转写中" : "语音输入"}
              onClick={() => void toggle()}
              disabled={phase === "recording" ? false : off || phase !== "idle"}
            >
              {phase === "transcribing" ? <LoaderCircle size={18} className="spin" aria-hidden /> : <Mic size={18} aria-hidden />}
            </button>
          )}
        </div>
        <button type="button" onClick={onCompact} disabled={!canCompact || running || compacting} title="把此前的对话压成摘要，模型之后只读摘要和新消息">
```

（“压缩”按钮及其后的发送/停止按钮保持原样。）发送按钮的 `disabled` 改为 `blocked || phase !== "idle"`。

- [ ] **Step 4: 样式**

`styles.css` 的 `.composer-button { … }` 那行之后加：

```css
.composer-tools { display: flex; gap: 4px; }
.composer-button.recording { border-color: var(--danger); background: var(--danger); color: #fff; }
.composer .spin { animation: composer-spin 1s linear infinite; }
@keyframes composer-spin { to { transform: rotate(360deg); } }
```

Expected: `.composer-bar` 仍是三个直接子元素（工具组、压缩、发送/停止），`space-between` 的排布不变。

- [ ] **Step 5: 运行**

```bash
cd playground && pnpm vitest run src/components/Composer.test.tsx && pnpm typecheck
```

Expected: 全部通过（原有用例加 12 个新用例）。

---

## Task 7: 把 `Voice` 接到页面

**Files:**

- Modify: `playground/src/useChat.ts:1-25`
- Modify: `playground/src/components/Conversation.tsx:17-37`（`Props` 与参数）、`:221`（`Composer`）
- Modify: `playground/src/App.tsx:6`、`:94-109`

**Interfaces:**

- Consumes: Task 4 的 `api.transcribe`；Task 5 的 `canRecord`、`startRecording`；Task 6 的 `Composer` 的 `voice` prop。
- Produces: `useChat.ts` 导出 `voice: Voice | undefined`；`Conversation` 多一个可选 prop `voice?: Voice`。

**Checks:**

- `pnpm typecheck`
- `pnpm vitest run src/components/Conversation.test.tsx src/components/Composer.test.tsx`

接线没有新逻辑：`Composer` 的行为已由 Task 6 证明，所以不另写测试；`Conversation.test.tsx` 不传 `voice`，用来证明没有这个 prop 时一切照旧。

- [ ] **Step 1: `useChat.ts`**

导入加：

```ts
import { canRecord, startRecording } from "./core/recorder.ts";
import type { Voice } from "./core/voice.ts";
```

`export const link = chatLink(api);` 之后加：

```ts
/** Only a browser that can record gets a microphone in the chat. */
export const voice: Voice | undefined = canRecord() ? { start: startRecording, transcribe: (wav) => api.transcribe(wav) } : undefined;
```

- [ ] **Step 2: `Conversation.tsx`**

导入加 `import type { Voice } from "../core/voice.ts";`。`Props` 里 `host?: Host;` 之后加：

```tsx
  /** What the page can do with a microphone, for the Composer. */
  voice?: Voice;
```

函数参数解构里 `host = NO_HOST` 之后加 `voice`；`<Composer … shortcuts={host.manifest.shortcuts} />` 末尾加 ` voice={voice}`。

- [ ] **Step 3: `App.tsx`**

`import { api, chat, link, USER_ID, useChatState } from "./useChat.ts";` 改为带 `voice`：

```tsx
import { api, chat, link, USER_ID, useChatState, voice } from "./useChat.ts";
```

`<Conversation … host={host}` 之后加一行 `voice={voice}`。

- [ ] **Step 4: 运行**

```bash
cd playground && pnpm typecheck && pnpm vitest run src/components/Conversation.test.tsx src/components/Composer.test.tsx
```

Expected: 通过。

---

## Task 8: 浏览器验证与全量测试

**Files:**

- Create（临时，不提交）：`C:\Users\daneding\AppData\Local\Temp\opencode\voice\sample.wav`、`verify_voice.mjs`

**Checks:**

- `uv run pytest -q`
- `cd playground && pnpm typecheck && pnpm test`

录音、解码、重采样、上传、回填整条链用到真实的浏览器 API（`MediaRecorder`、`AudioContext`、麦克风权限）和真实后端，单元测试证明不了，所以这里跑一次真实浏览器；其余（按钮文案、禁用、错误提示）已被组件测试覆盖，不在这里重复。

- [ ] **Step 1: 准备一段中文语音**

```bash
mkdir -p /c/Users/daneding/AppData/Local/Temp/opencode/voice
uv run python - <<'EOF'
import httpx, truststore
truststore.inject_into_ssl()
url = "https://help-static-aliyun-doc.aliyuncs.com/file-manage-files/zh-CN/20240916/xvappi/装修噪音.wav"
open(r"C:\Users\daneding\AppData\Local\Temp\opencode\voice\sample.wav", "wb").write(httpx.get(url, timeout=30).content)
EOF
```

Expected: `sample.wav` 约 576 KB；内容是一句“哎呀，这样我还怎么安静工作啊”，带背景敲击声。

- [ ] **Step 2: 起后端和前端**

```bash
bash scripts/dev.sh
```

（后台运行；脚本读取 `.env`，后端在 `127.0.0.1:8000`，页面在 `http://127.0.0.1:5174`。）

Expected: 两个端口都能访问；`curl -s http://127.0.0.1:8000/health` 返回 `{"status":"ok"}`。

- [ ] **Step 3: 写并运行浏览器脚本**

`verify_voice.mjs`（用 Playwright 的 Chromium；假麦克风读 `sample.wav`，自动同意权限）：

```js
import { chromium } from "playwright";

const sample = "C:/Users/daneding/AppData/Local/Temp/opencode/voice/sample.wav";
const browser = await chromium.launch({
  args: ["--use-fake-ui-for-media-stream", "--use-fake-device-for-media-stream", `--use-file-for-fake-audio-capture=${sample}`],
});
const page = await (await browser.newContext({ permissions: ["microphone"] })).newPage();
const errors = [];
page.on("console", (m) => m.type() === "error" && errors.push(m.text()));
const transcribe = [];
page.on("response", (r) => r.url().endsWith("/transcribe") && transcribe.push(r.status()));

await page.goto("http://127.0.0.1:5174");
await page.getByLabel("消息").waitFor();
await page.getByRole("button", { name: "语音输入" }).click();
await page.getByRole("button", { name: "停止录音" }).waitFor();
await page.waitForTimeout(7000);
await page.getByRole("button", { name: "停止录音" }).click();
await page.waitForFunction(() => document.querySelector('textarea[aria-label="消息"]').value.includes("工作"), null, { timeout: 30000 });
console.log(JSON.stringify({ text: await page.getByLabel("消息").inputValue(), transcribe, errors }));
await browser.close();
```

```bash
cd /c/Users/daneding/AppData/Local/Temp/opencode/voice && npm i playwright && node verify_voice.mjs
```

Expected: 输出的 `text` 含“工作”（实测同一段音频转写为“哎呀，这样我还怎么安静工作啊。”）；`transcribe` 是 `[200]`；`errors` 是空数组。

若 `npm i playwright` 取不到 Chromium（公司网络），改用本机已装的 Playwright MCP，以同样的启动参数和同样的断言手动走一遍，结果照样写进验收记录。

- [ ] **Step 4: 清理**

停掉 `scripts/dev.sh` 起的进程；临时目录里的文件不提交。

Expected: `git status --short` 里没有 `.scratch` 之外多出来的临时文件。

- [ ] **Step 5: 全量测试**

```bash
uv run pytest -q
cd playground && pnpm typecheck && pnpm test
```

Expected: 后端、前端类型检查和前端测试全部通过。

---

## 自查记录

- Q1（WAV 方案）→ Task 3、5；Q2（交互、60 秒、禁用）→ Task 6；Q3（`LG_STT_MODEL`、按钮显示条件、无探测接口）→ Task 1、2、7；Q4（真实探测）→ 已做，结论写进 ADR 0006，Task 8 再验一次整条链；Q5（术语、音频不留存、ADR）→ 已保存，`Global Constraints` 写明；Q6（静音与非法音频）→ Task 2、3、6；Q7（错误与空结果）→ Task 2、6；Q8（追加位置、不处理输入法）→ Task 6；Q9（测试范围）→ Task 1–4、6、8；Q10（不做的事、README 一行）→ `Global Constraints`、Task 2。
- 名称一致：`make_transcriber`、`transcribe_audio`（路由处理函数）、`Api.transcribe`、`Voice.transcribe`、`Voice.start`、`Recording.stop/cancel`、`Clip`、`MAX_SECONDS`、`heard`、`peakOf`、`wavBytes`。
- 已知风险（计划外）：环境噪声下模型可能“转写”出废话；音频里的口令可能影响模型输出，但结果只进可编辑的输入框；输入法组合输入与语音写入的冲突未实测。
