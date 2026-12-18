# 01: 知识库的 embedding 模型支持 Amazon Bedrock

**Goal:** `LG_PROVIDER=bedrock` 时，知识库用 Bedrock 的嵌入模型（如 `amazon.titan-embed-text-v2:0`）做 embedding，不再要求 `DMXAPI_API_KEY`；`openai` 路径行为不变。

**Architecture:**

- `src/lgagent/models.py` 新增一个很薄的 llama-index `BaseEmbedding` 子类 `BedrockEmbedding`，里面包装已装好的 `langchain_aws.BedrockEmbeddings`（它已经会说 Titan、Cohere、Nova 的请求格式，Cohere 的查询和文档分别用 `search_query` / `search_document`）。`knowledge.py`、`engine.py`、`server.py`、`cli.py` 都不改：它们只依赖 `BaseEmbedding`，创建点仍是 `make_embed_model()`。
- `make_embed_model()` 先看 `LG_EMBED_MODEL`（没设就是 `None`，没有知识库），再看 `LG_PROVIDER == "bedrock"`：是就走新分支，否则走原来的 `OpenAIEmbedding`。新分支里才导入 `boto3`/`langchain_aws`，所以 openai 路径不会加载它们（同 `_make_bedrock` 的做法）。
- 数据流：入库时 `Knowledge._ingest` 调 `aget_text_embedding_batch`（每批 10 段）→ llama-index 调适配器的 `_aget_text_embeddings` → `BedrockEmbeddings.aembed_documents`（Titan：每段一次并发请求；Cohere：一批一次请求）。检索时 `aretrieve(query)` → `_aget_query_embedding` → `aembed_query`。
- 适配器必须覆盖 `_aget_text_embeddings` 和 `_aget_query_embedding`：llama-index 的默认异步实现会直接调同步方法，会在事件循环里阻塞。

**Tech Stack:** Python 3.12，`llama-index-core`、`langchain-aws`（已有，不新增依赖）、`botocore`、pytest（`asyncio_mode = "auto"`）。

**Spec:** 无独立 spec，需求与决定来自对话（grilling 的结论见下面的 Global Constraints）。

**Ticket:** 无。

**Global Constraints:**

- 用 `LG_PROVIDER=bedrock` 切换，不新增 `LG_EMBED_PROVIDER`。设了 `LG_PROVIDER=bedrock`，对话、guard、嵌入模型一起走 Bedrock，不支持“对话用 Bedrock、嵌入用 DMXAPI”的混用。
- `LG_EMBED_MODEL` 直接当作 Bedrock 模型 ID 透传，没有默认值，不设白名单，不加 `LG_EMBED_DIMENSIONS`（用模型默认维度）；不设 `LG_EMBED_MODEL` 仍然表示没有知识库。
- Bedrock 路径不要求 `DMXAPI_API_KEY`；区域和凭证沿用 `AWS_REGION` 等标准变量，项目代码不读它们；调用身份只需要 `bedrock:InvokeModel`。
- 超时和重试与对话模型一致：读超时取 `LG_MODEL_TIMEOUT`（默认 60 秒），总尝试次数 3（对话模型的 `max_retries=2`）。
- 不做兼容：不记录“索引是用哪个模型建的”，不做指纹、不检测旧索引、不自动重建。换嵌入模型后，由使用者删除所有文档再重新上传；README 要写明，并说明要在界面里删文档（只删磁盘文件会留下 `sessions.db` 里 `documents` 表的旧记录）。
- 错误只对外暴露异常类型名（`knowledge.py` 已有的做法），不改。
- 向量相似度沿用 llama-index 默认的余弦相似度，所以不设 `normalize`。
- README 只把 `amazon.titan-embed-text-v2:0` 写成已验证示例；Cohere Embed 写成“可配置但未验证”，并提示 v3 的 512 token 上限和 Marketplace 订阅。
- 不新增 ADR（可随时回退），不改 `CONTEXT.md`（没有新术语）。
- 不处理 `/transcribe`：`tests/test_server_transcribe.py` 整个文件（7 个）在改动前就全部失败（合并后 `POST /transcribe` 返回 422），Bedrock 下语音输入本来也不可用，已确认跳过，不属于本次。
- 基线（改动前，2026-12-18）：`uv run --no-sync pytest -q --ignore=tests/test_server_transcribe.py` 是 **758 passed、2 skipped**。本计划新增 5 个测试，所以做完应是 **763 passed、2 skipped**；新增失败才算问题。
- `uv run` 会先同步项目，若有 `lgagent serve` 在运行，会因 `lgagent.exe` 被占用而报错；下面的命令都用 `uv run --no-sync`。
- 改带中文的文件只用 edit 或 write 工具，不要用 PowerShell 管道给 Python 传中文。
- Windows 控制台是 GBK，脚本里打印中文会抛 `UnicodeEncodeError`，打印时用 `ascii(...)`。

**Checks:**

- 项目没有 Python 类型检查命令（`pyproject.toml` 的开发依赖只有 pytest、pytest-asyncio），所以没有 typecheck 这一项。
- 聚焦测试：`uv run --no-sync pytest tests/test_embed_model.py tests/test_knowledge.py tests/test_knowledge_engine.py -q`
- 最后一个 Task：`uv run --no-sync pytest -q --ignore=tests/test_server_transcribe.py`

## Task 1: `BedrockEmbedding` 适配器和 `make_embed_model` 的 Bedrock 分支

**Files:**

- Modify: `src/lgagent/models.py:1-5`（导入）、`src/lgagent/models.py:59-73`（`make_embed_model`，并在它前面加适配器和 `_make_bedrock_embed`）
- Test: `tests/test_embed_model.py`

**Interfaces:**

- Consumes: `langchain_aws.BedrockEmbeddings(model_id=, client=, region_name=, config=)`，它提供 `embed_query`、`aembed_query`、`embed_documents`、`aembed_documents`。
- Produces:
  - `class BedrockEmbedding(BaseEmbedding)`，构造 `BedrockEmbedding(embeddings: Any, model_name: str)`；`model_name` 是 pydantic 字段，`_embeddings` 是私有属性。
  - `make_embed_model() -> BaseEmbedding | None`（返回类型从 `OpenAIEmbedding | None` 放宽；现有测试用 `isinstance(model, OpenAIEmbedding)` 断言，不受影响）。

**Checks:**

- `uv run --no-sync pytest tests/test_embed_model.py -q`

- [ ] **Step 1: 写适配器行为的失败测试（Titan）**

把 `tests/test_embed_model.py` 的开头改成下面这样（在原有两行导入的基础上加了 `io`、`json`、`MagicMock`、`BedrockEmbeddings`、`BedrockEmbedding`），并在文件末尾追加辅助函数和第一个测试：

```python
import io
import json
from unittest.mock import MagicMock

import pytest
from langchain_aws import BedrockEmbeddings
from llama_index.embeddings.openai import OpenAIEmbedding

from lgagent.models import BedrockEmbedding, make_embed_model
```

```python
def fake_bedrock(model_id):
    """A `BedrockEmbedding` over a client that records each request body and answers `[len(text), 1.0]` for every text."""
    requests = []

    def invoke_model(body, modelId, accept, contentType):
        request = json.loads(body)
        requests.append(request)
        if "texts" in request:  # Cohere takes a list of texts
            reply = {"embeddings": [[float(len(text)), 1.0] for text in request["texts"]]}
        else:  # Titan takes one text
            reply = {"embedding": [float(len(request["inputText"])), 1.0]}
        return {"body": io.BytesIO(json.dumps(reply).encode())}

    client = MagicMock()
    client.invoke_model.side_effect = invoke_model
    return BedrockEmbedding(BedrockEmbeddings(model_id=model_id, client=client, region_name="us-east-1"), model_id), requests


async def test_a_titan_batch_is_one_request_per_text_and_comes_back_in_order():
    model, requests = fake_bedrock("amazon.titan-embed-text-v2:0")
    assert await model.aget_text_embedding_batch(["ab", "cde", "f"]) == [[2.0, 1.0], [3.0, 1.0], [1.0, 1.0]]
    assert sorted(request["inputText"] for request in requests) == ["ab", "cde", "f"]
    assert await model.aget_query_embedding("hello") == [5.0, 1.0]
```

Expected: 文件导入失败（`ImportError: cannot import name 'BedrockEmbedding' from 'lgagent.models'`），所有用例都因此报错。

- [ ] **Step 2: 运行，确认红**

```bash
uv run --no-sync pytest tests/test_embed_model.py -q
```

Expected: 收集阶段就失败，原因是上面的 `ImportError`，不是别的。

- [ ] **Step 3: 加适配器（最小实现）**

`src/lgagent/models.py` 的导入改成：

```python
import os
from typing import Any

from langchain_core.language_models import BaseChatModel
from langchain_openai import ChatOpenAI
from llama_index.core.base.embeddings.base import BaseEmbedding
from llama_index.embeddings.openai import OpenAIEmbedding
from pydantic import PrivateAttr
```

在 `make_guard_model` 之后、`make_embed_model` 之前加：

```python
class BedrockEmbedding(BaseEmbedding):
    """A llama-index embedding model over `langchain_aws.BedrockEmbeddings`, which already speaks the Titan, Cohere and Nova request shapes and sends a Cohere query and a Cohere document as different input types.

    The async methods are overridden because llama-index's defaults call the blocking ones on the event loop; `BedrockEmbeddings` runs its calls in worker threads.
    """

    _embeddings: Any = PrivateAttr()

    def __init__(self, embeddings: Any, model_name: str):
        super().__init__(model_name=model_name)
        self._embeddings = embeddings

    def _get_query_embedding(self, query: str) -> list[float]:
        return self._embeddings.embed_query(query)

    async def _aget_query_embedding(self, query: str) -> list[float]:
        return await self._embeddings.aembed_query(query)

    def _get_text_embedding(self, text: str) -> list[float]:
        return self._embeddings.embed_documents([text])[0]

    def _get_text_embeddings(self, texts: list[str]) -> list[list[float]]:
        return self._embeddings.embed_documents(texts)

    async def _aget_text_embeddings(self, texts: list[str]) -> list[list[float]]:
        return await self._embeddings.aembed_documents(texts)
```

Expected: 适配器满足 Titan 的批量和查询行为，没有改动其他代码。

- [ ] **Step 4: 运行，确认绿**

```bash
uv run --no-sync pytest tests/test_embed_model.py -q
```

Expected: 新测试和原有 3 个测试都通过（4 passed）。

- [ ] **Step 5: 写工厂的失败测试**

在 `tests/test_embed_model.py` 末尾追加：

```python
def test_bedrock_provider_builds_a_bedrock_embedding_without_the_openai_key_and_with_the_chat_models_timeout_and_retry_cap(monkeypatch):
    monkeypatch.setenv("LG_PROVIDER", "bedrock")
    monkeypatch.setenv("LG_EMBED_MODEL", "amazon.titan-embed-text-v2:0")
    monkeypatch.setenv("AWS_DEFAULT_REGION", "us-east-1")
    monkeypatch.setenv("AWS_BEARER_TOKEN_BEDROCK", "k")
    monkeypatch.delenv("DMXAPI_API_KEY", raising=False)
    model = make_embed_model()
    assert isinstance(model, BedrockEmbedding) and model.model_name == "amazon.titan-embed-text-v2:0"
    config = model._embeddings.client.meta.config
    assert config.read_timeout == 60
    assert config.retries["total_max_attempts"] == 3


def test_bedrock_provider_without_an_embedding_model_means_no_knowledge_base(monkeypatch):
    monkeypatch.setenv("LG_PROVIDER", "bedrock")
    monkeypatch.delenv("LG_EMBED_MODEL", raising=False)
    assert make_embed_model() is None
```

Expected: 第一个新测试失败：`make_embed_model()` 在没有 `DMXAPI_API_KEY` 时抛 `SystemExit: DMXAPI_API_KEY is not set`；第二个新测试已经通过（`None` 分支在 provider 判断之前），它是用来锁住这个行为的。

- [ ] **Step 6: 运行，确认红**

```bash
uv run --no-sync pytest tests/test_embed_model.py -q
```

Expected: 1 failed（`SystemExit ... DMXAPI_API_KEY is not set`），其余通过。

- [ ] **Step 7: 加工厂的 Bedrock 分支**

把 `make_embed_model` 整个替换为（`_make_bedrock_embed` 放在它前面）：

```python
def _make_bedrock_embed(name: str) -> BedrockEmbedding:
    from botocore.config import Config  # imported here so the OpenAI path does not load boto3
    from langchain_aws import BedrockEmbeddings

    # region and credentials come from the standard AWS environment variables / credential chain
    config = Config(read_timeout=int(float(os.environ.get("LG_MODEL_TIMEOUT", "60"))), retries={"total_max_attempts": 3})
    return BedrockEmbedding(BedrockEmbeddings(model_id=name, config=config), name)


def make_embed_model() -> BaseEmbedding | None:
    """The embedding model for the knowledge base when `LG_EMBED_MODEL` names one, called through the same service as the chat model (`LG_PROVIDER`); None means there is no knowledge base."""
    name = os.environ.get("LG_EMBED_MODEL")
    if not name:
        return None
    if os.environ.get("LG_PROVIDER", "openai") == "bedrock":
        return _make_bedrock_embed(name)
    api_key = os.environ.get("DMXAPI_API_KEY")
    if not api_key:
        raise SystemExit("DMXAPI_API_KEY is not set")
    return OpenAIEmbedding(
        model_name=name,
        api_base=os.environ.get("LG_BASE_URL", "https://www.dmxapi.cn/v1"),
        api_key=api_key,
        timeout=float(os.environ.get("LG_MODEL_TIMEOUT", "60")),
        max_retries=2,
    )
```

Expected: 只有 `LG_PROVIDER=bedrock` 且设了 `LG_EMBED_MODEL` 时走新分支；其余路径与原来逐行一致。

- [ ] **Step 8: 运行，确认绿**

```bash
uv run --no-sync pytest tests/test_embed_model.py -q
```

Expected: 6 passed（原有 3 个 + Titan 1 个 + 工厂 2 个）。

- [ ] **Step 9: 补 Cohere 和同步路径的测试（锁住行为）**

在 `tests/test_embed_model.py` 末尾追加：

```python
async def test_a_cohere_batch_is_one_request_and_a_query_is_sent_as_a_search_query():
    model, requests = fake_bedrock("cohere.embed-multilingual-v3")
    assert await model.aget_text_embedding_batch(["ab", "cde"]) == [[2.0, 1.0], [3.0, 1.0]]
    assert await model.aget_query_embedding("hello") == [5.0, 1.0]
    assert [(request["input_type"], request["texts"]) for request in requests] == [("search_document", ["ab", "cde"]), ("search_query", ["hello"])]


def test_the_blocking_calls_reach_the_same_model():
    model, requests = fake_bedrock("amazon.titan-embed-text-v2:0")
    assert model.get_text_embedding("ab") == [2.0, 1.0]
    assert model.get_query_embedding("hello") == [5.0, 1.0]
    assert model.get_text_embedding_batch(["ab", "cde"]) == [[2.0, 1.0], [3.0, 1.0]]
    assert len(requests) == 4
```

Expected: 这两个测试一加上就通过（行为由适配器加 `langchain-aws` 提供，上一步已经具备），它们的作用是锁住“Cohere 文档和查询用不同 `input_type`、一批只发一次请求”以及同步路径。如果有任何一个失败，说明适配器和 `BedrockEmbeddings` 的对接有问题，回到 Step 3 修，不要改测试迁就。

- [ ] **Step 10: 运行聚焦测试**

```bash
uv run --no-sync pytest tests/test_embed_model.py tests/test_knowledge.py tests/test_knowledge_engine.py -q
```

Expected: 全部通过（`test_embed_model.py` 8 passed，知识库相关的原有测试不受影响）。

## Task 2: 真实 Bedrock 验证（由我执行，用 `.env` 里的 profile）

**Files:**

- Create: `.scratch/bedrock-embedding/verify_live.py`

**Interfaces:**

- Consumes: Task 1 的 `make_embed_model()`；`Knowledge(store, embed_model, folder_of, max_documents=, max_document_bytes=)`、`Knowledge.add / documents / search / close`、`DocumentStore(conn, lock).setup()`。
- Produces: 无（验证脚本，不进应用代码）。

**Checks:**

- 无自动化测试；脚本自己断言。需要有效的 AWS 凭证（`.env` 里的 `AWS_PROFILE`，已用 `aws sts get-caller-identity` 确认能用）。每次运行大约 3 次短文本 embedding，费用可忽略。

- [ ] **Step 1: 写验证脚本**

`.scratch/bedrock-embedding/verify_live.py`：

```python
"""Live check of the Bedrock embedding model, alone and through the knowledge base.

Needs AWS credentials. Run from the repository root:
    LG_PROVIDER=bedrock LG_EMBED_MODEL=amazon.titan-embed-text-v2:0 uv run --no-sync python .scratch/bedrock-embedding/verify_live.py
"""

import asyncio
import tempfile
from pathlib import Path

import aiosqlite

from lgagent.documents import DocumentStore
from lgagent.knowledge import Knowledge
from lgagent.models import make_embed_model

USER = "alice"
FILES = {
    "apple.txt": "苹果是一种常见的水果，红色或绿色，味道酸甜。",
    "cat.txt": "猫是一种小型哺乳动物，喜欢睡觉和抓老鼠。",
    "banana.txt": "香蕉是黄色的热带水果，含有丰富的钾。",
}


async def main():
    embed = make_embed_model()
    if embed is None:
        raise SystemExit("LG_EMBED_MODEL is not set")
    print("model:", embed.model_name)
    print("dimension:", len(await embed.aget_query_embedding("你好")))
    with tempfile.TemporaryDirectory() as tmp:
        async with aiosqlite.connect(":memory:") as conn:
            store = DocumentStore(conn, asyncio.Lock())
            await store.setup()
            kb = Knowledge(store, embed, lambda user: Path(tmp) / "users" / user, max_documents=3, max_document_bytes=100_000)
            for name, text in FILES.items():
                await kb.add(USER, name, text.encode())
            async with asyncio.timeout(120):
                while any(doc.status not in ("ready", "failed") for doc in await kb.documents(USER)):
                    await asyncio.sleep(0.2)
            print("statuses:", {doc.name: (doc.status, doc.error) for doc in await kb.documents(USER)})
            found = await kb.search(USER, "苹果是什么")
            print("search:", ascii(found))
            await kb.close()
    assert found.startswith("[1] apple.txt"), "the apple document should rank first"
    print("OK")


asyncio.run(main())
```

Expected: 文件创建成功。

- [ ] **Step 2: 运行脚本**

脚本只断言搜索结果的第一条是 `apple.txt`；三个文档是否都 `ready` 看 `statuses:` 那一行的输出（只有 apple 没有入库成功时，搜索会返回 `The knowledge base has no documents.` 或别的文档，断言同样会失败）。运行：

```bash
set -a; . ./.env; set +a
export AWS_REGION="${AWS_REGION:-$(aws configure get region)}"
LG_PROVIDER=bedrock LG_EMBED_MODEL=amazon.titan-embed-text-v2:0 uv run --no-sync python .scratch/bedrock-embedding/verify_live.py
```

Expected: 依次打印 `model: amazon.titan-embed-text-v2:0`、`dimension: 1024`、三个文档都是 `('ready', None)`、`search:` 一行以 `[1] apple.txt (similarity` 开头，最后一行 `OK`。命令行里显式给出 `LG_PROVIDER` 和 `LG_EMBED_MODEL` 会覆盖 `.env` 里的 `LG_EMBED_MODEL=qwen3.7-text-embedding`，不改 `.env`。

- [ ] **Step 3: 失败时的处理**

若出现下面的错误，按这个对应关系排查，不要改应用代码来迁就：

- `AccessDeniedException`：身份缺 `bedrock:InvokeModel`，或账号没开通该模型的访问。
- `You must specify a region`：`AWS_REGION` 没设成，检查 `aws configure get region`。
- 文档 `failed`、`error` 是 `indexing failed: <异常类型>`：服务端日志里有细节（脚本没有配置日志，需要看的话在脚本开头加 `import logging; logging.basicConfig(level=logging.WARNING)`）。

Expected: 无需处理；这一步只在 Step 2 失败时才用。

## Task 3: 文档与全量测试

**Files:**

- Modify: `README.md:30`（`LG_EMBED_MODEL` 一行）、`README.md:221` 之后（知识库一节“启用”之后新增“嵌入模型”和“更换嵌入模型”两条）
- Modify: `.env.example`（“Model provider”一节，`LG_MODEL_TIMEOUT` 之后）

**Interfaces:**

- Consumes: Task 1 的行为和 Task 2 的验证结论（README 里写“已验证”要以 Task 2 通过为前提）。
- Produces: 无。

**Checks:**

- `uv run --no-sync pytest -q --ignore=tests/test_server_transcribe.py`

- [ ] **Step 1: 改 README 的环境变量表**

把 `README.md:30` 的 `LG_EMBED_MODEL` 一行整行替换为：

```markdown
| `LG_EMBED_MODEL` | 无 | 知识库的 embedding 模型名，没有默认值；不设则没有知识库，见[知识库](#知识库)。`LG_PROVIDER=openai` 时是 `LG_BASE_URL` 服务上的模型（如 `qwen3.7-text-embedding`），经 `DMXAPI_API_KEY` 调用；`bedrock` 时是 Bedrock 嵌入模型 ID（如 `amazon.titan-embed-text-v2:0`），区域与凭证同对话模型，不需要 `DMXAPI_API_KEY`。 |
```

Expected: 表格格式不变，仍是一行。

- [ ] **Step 2: 在 README 的“知识库”一节加“嵌入模型”和“更换嵌入模型”两条**

在 `README.md:221`（“**启用**：…”那一条）之后插入：

```markdown
- **嵌入模型**：`LG_PROVIDER=bedrock` 时，`LG_EMBED_MODEL` 填 Bedrock 嵌入模型 ID，经 `langchain-aws` 的 `BedrockEmbeddings` 调用；调用身份要有 `bedrock:InvokeModel`。已验证的只有 `amazon.titan-embed-text-v2:0`：真实调用确认输出 1024 维，中文文档入库和检索可用；上下文 8K 来自 Bedrock 模型卡，没有单独验证。Cohere Embed（如 `cohere.embed-multilingual-v3`）可以配置但没有验证：它们走 AWS Marketplace 订阅，v3 的上下文只有 512 token，而我们的片段是 512 token 再加文件名等元数据，可能超长。
- **更换嵌入模型**：旧向量不再兼容，也不会被检测。先在界面里把所有文档逐个删除（删除不需要计算向量），再重新上传；只删磁盘文件会留下 `sessions.db` 的 `documents` 表里的旧记录。
```

Expected: 该条与上下文的条目格式一致（`- **名称**：…`）。

- [ ] **Step 3: 改 `.env.example`**

在 `.env.example` 的 `# LG_MODEL_TIMEOUT=60` 之后插入：

```
# Embedding model of the knowledge base; no default, unset means no knowledge base.
# LG_PROVIDER=openai: a model of the LG_BASE_URL service. LG_PROVIDER=bedrock: a Bedrock embedding model ID, e.g. amazon.titan-embed-text-v2:0
# After changing it, delete every document in the UI and upload them again: old vectors are not compatible.
# LG_EMBED_MODEL=
```

Expected: 注释行都以 `# ` 开头，不影响 `scripts/serve.sh` 用 `source` 读取。

- [ ] **Step 4: 检查文档改动**

```bash
grep -n "LG_EMBED_MODEL" README.md .env.example
git diff --stat
```

Expected: 改动过的 `README.md` 位置是环境变量表一行和知识库一节的“嵌入模型”条目（该文件里 `LG_EMBED_MODEL` 另有两处原有的提及，没有改动，共 4 行），`.env.example` 里有一处；`git diff --stat` 只列出 `src/lgagent/models.py`、`tests/test_embed_model.py`、`README.md`、`.env.example`（`.scratch/` 下的新文件是未跟踪文件，不在 diff 里）。

- [ ] **Step 5: 全量测试**

```bash
uv run --no-sync pytest -q --ignore=tests/test_server_transcribe.py
```

Expected: **763 passed、2 skipped**（基线 758 + 新增 5）；没有新增失败。`tests/test_server_transcribe.py` 被排除，它在改动前就整个失败，已确认不属于本次。
