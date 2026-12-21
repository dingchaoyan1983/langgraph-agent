# 01: 把后端 `lgagent serve` 做成 Docker 容器

**Goal:** 提供 `Dockerfile`、`.dockerignore`、`docker-compose.yml` 和 README 一节，让后端能用 `docker compose up` 在本地跑起来，并且镜像不绑定任何编排平台。

**Architecture:** 一个镜像、一个 `api` 服务。镜像以 `python:3.12-slim` 为底，从 `node:22-slim` 拷入 Node（给 `npx` 启动的 stdio MCP 服务器和 agent 的工作区命令用），用 uv 按 `uv.lock` 装依赖。以非 root 用户运行，工作目录 `/data`，所以相对路径的 `sessions.db` 和 `LG_ROOT` 都落在同一个 volume。服务不做认证，只信任 gateway 注入的 `X-User-Id`，所以容器只在内网，compose 只把端口绑到 `127.0.0.1`。

**Tech Stack:** Docker、docker compose、uv 0.13、Python 3.12、Node 22。

**Spec:** 2026-12-21 的 grill 结论（对话内确认，没有单独的 spec 文件）。

**Ticket:** 无。

**Global Constraints:**

- 只容器化后端，不含 playground 前端。
- 不加 CI，不推镜像仓库，不绑定编排平台。
- 密钥不进镜像：模型凭证只通过环境变量（`env_file: .env`）传入。
- 数据只在一个命名 volume，挂到 `/data`；`sessions.db` 的路径写死在 `src/lgagent/cli.py` 的 `DB_PATH = "sessions.db"`，不改代码，靠 `WORKDIR /data`。
- 容器内监听 `0.0.0.0:8000`；compose 的端口映射是 `127.0.0.1:8000:8000`。
- 非 root 用户运行；agent 的命令不能以 root 执行。
- healthcheck 用 `/health`，它不要 `X-User-Id`。
- `LG_PUBLIC_URL` 由环境变量给，默认 `http://127.0.0.1:8000`；gateway 必须放行 `/oauth/callback`（不带登录态）。
- 不带 JDK。
- `pyproject.toml` 里的 `link-mode = "copy"` 要保留（nltk 不接受硬链接）。
- README 是中文，新增小节用中文；Dockerfile 和 compose 里的注释用英文，与仓库代码注释一致。

**Checks:** 本机没有 `docker`（已确认 `docker` 命令不存在），所以不能 `docker build`。用下面两项代替，最后一个任务写明没验证到的部分：

- 用与容器相同的启动命令在临时目录里跑 `lgagent serve`，用 curl 验证 `/health`、`X-User-Id` 的要求、`sessions.db` 落在工作目录。
- `uv build --wheel` 确认包能构建。
- 全量测试：`uv run pytest`（约 2.5 分钟，要给长超时）。

---

## Task 1: 在容器等价的条件下确认启动方式

先证明"在一个空工作目录里用 `--host 0.0.0.0` 启动"这件事本身成立，再写 Dockerfile，避免把一个不成立的启动命令写进去。

**Files:**

- 不改仓库文件。

**Interfaces:**

- Produces: 已确认的启动命令 `lgagent serve --host 0.0.0.0 --port 8000`，和"工作目录决定 `sessions.db` 位置"这一事实。

**Checks:**

- 下面的命令。

- [ ] **Step 1: 在临时目录启动服务**

```powershell
$d = Join-Path $env:TEMP "opencode\dockercheck"; Remove-Item $d -Recurse -Force -ErrorAction SilentlyContinue; New-Item -ItemType Directory $d | Out-Null
$env:LG_ROOT = "$d\agent-data"; $env:DMXAPI_API_KEY = "x"
$p = Start-Process -PassThru -WorkingDirectory $d -WindowStyle Hidden -FilePath "C:\Users\daneding\projects\langgraph-poc\.venv\Scripts\lgagent.exe" -ArgumentList "serve","--host","0.0.0.0","--port","8011"
Start-Sleep 8
```

Expected: 进程在运行，没有立刻退出。

- [ ] **Step 2: 验证 `/health`、`X-User-Id` 的要求、`sessions.db` 的位置**

```powershell
curl.exe -s -o NUL -w "health %{http_code}`n" http://127.0.0.1:8011/health
curl.exe -s -o NUL -w "no-header %{http_code}`n" http://127.0.0.1:8011/sessions
curl.exe -s -o NUL -w "with-header %{http_code}`n" -H "X-User-Id: u1" http://127.0.0.1:8011/sessions
Test-Path "$d\sessions.db"
Stop-Process -Id $p.Id -Force
```

Expected: `health 200`、`no-header 401`、`with-header 200`，`Test-Path` 为 `True`。

---

## Task 2: Dockerfile 和 .dockerignore

**Files:**

- Create: `Dockerfile`
- Create: `.dockerignore`

**Interfaces:**

- Produces: 镜像，入口 `lgagent serve --host 0.0.0.0 --port 8000`；`WORKDIR /data`；`LG_ROOT=/data/agent-data`；用户 `app`（uid 10001）。
- Consumed by: Task 3 的 `docker-compose.yml`（`build: .`）。

**Checks:**

- `uv build --wheel`（确认包能构建）
- `docker build`（本机没有 docker，不能跑）

- [ ] **Step 1: 写 `.dockerignore`**

```
.git
.venv
.env
.scratch
.playwright-mcp
agent-data
*.db
*.db-wal
*.db-shm
__pycache__
.pytest_cache
node_modules
playground
tests
```

Expected: 凭证、数据库、前端、测试都不进构建上下文。

- [ ] **Step 2: 写 `Dockerfile`**

```dockerfile
FROM python:3.12-slim

# Node for stdio MCP servers (npx) and commands the agent runs in its workspace.
COPY --from=node:22-slim /usr/local/bin/node /usr/local/bin/node
COPY --from=node:22-slim /usr/local/lib/node_modules /usr/local/lib/node_modules
RUN ln -s ../lib/node_modules/npm/bin/npm-cli.js /usr/local/bin/npm \
 && ln -s ../lib/node_modules/npm/bin/npx-cli.js /usr/local/bin/npx

COPY --from=ghcr.io/astral-sh/uv:0.13.12 /uv /usr/local/bin/uv

ENV UV_LINK_MODE=copy UV_PROJECT_ENVIRONMENT=/app/.venv PATH="/app/.venv/bin:$PATH"

WORKDIR /app
COPY pyproject.toml uv.lock ./
RUN uv sync --frozen --no-dev --no-install-project
COPY src ./src
RUN uv sync --frozen --no-dev

# sessions.db is a path relative to the working directory, so /data holds it and LG_ROOT.
RUN useradd --create-home --uid 10001 app && mkdir /data && chown app /data
USER app
WORKDIR /data
ENV LG_ROOT=/data/agent-data
VOLUME /data

EXPOSE 8000
CMD ["lgagent", "serve", "--host", "0.0.0.0", "--port", "8000"]
```

Expected: 依赖层只在 `pyproject.toml` 或 `uv.lock` 变化时重建；`/data` 归 `app`，命名 volume 首次挂载会继承这个属主。

- [ ] **Step 3: 确认包能构建**

```powershell
uv build --wheel --out-dir "$env:TEMP\opencode\wheel"
```

Expected: 生成 `lgagent-0.1.0-py3-none-any.whl`，没有报错。

---

## Task 3: docker-compose.yml

**Files:**

- Create: `docker-compose.yml`

**Interfaces:**

- Consumes: Task 2 的镜像。
- Produces: 服务 `api`，volume `lgagent-data`，宿主端口 `127.0.0.1:8000`。

**Checks:**

- 用 PyYAML 解析校验结构（本机没有 `docker compose config`）。

- [ ] **Step 1: 写 `docker-compose.yml`**

```yaml
services:
  api:
    build: .
    ports:
      # Bound to loopback: the service trusts X-User-Id and does no authentication.
      - "127.0.0.1:8000:8000"
    env_file:
      - path: .env
        required: false
    environment:
      # URL the browser reaches the service at; MCP OAuth callback is {url}/oauth/callback.
      LG_PUBLIC_URL: ${LG_PUBLIC_URL:-http://127.0.0.1:8000}
    volumes:
      - lgagent-data:/data
    healthcheck:
      test: ["CMD", "python", "-c", "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/health')"]
      interval: 30s
      timeout: 5s
      retries: 3
    restart: unless-stopped

volumes:
  lgagent-data:
```

Expected: `.env` 不存在时也能启动（用实例角色等凭证链的场景）。

- [ ] **Step 2: 校验结构**

```powershell
uv run python -c "import yaml; d = yaml.safe_load(open('docker-compose.yml')); s = d['services']['api']; assert s['ports'] == ['127.0.0.1:8000:8000']; assert s['volumes'] == ['lgagent-data:/data']; assert 'lgagent-data' in d['volumes']; print('ok')"
```

Expected: 输出 `ok`。

---

## Task 4: README 一节"用 Docker 运行"

**Files:**

- Modify: `README.md`，在 `## HTTP 服务` 之前插入一节（约第 235 行前）。

**Interfaces:**

- Consumes: Task 2、Task 3 的文件名和端口。

**Checks:**

- 目视核对命令与 compose 文件一致。

- [ ] **Step 1: 插入这一节**

```markdown
## 用 Docker 运行

```powershell
cp .env.example .env     # 填好模型凭证；compose 的 env_file 不是 Bash，值不要带 export，也不要写 `source` 才认的语法
docker compose up --build
curl http://127.0.0.1:8000/health
```

- 只容器化后端，不含 playground 前端。镜像带 Python 3.12 和 Node（给 `npx` 启动的 stdio MCP 服务器用），不带 JDK。
- 数据（`sessions.db`、`LG_ROOT` 下的配置、Skill、工作区、知识库）都在命名 volume `lgagent-data`，挂在容器内 `/data`；`docker compose down` 不会删它，`down -v` 会。
- 凭证只通过环境变量传入，不进镜像。上云后可以不放 `.env`，改用实例角色。
- 服务不做认证，只信任 `X-User-Id`，所以 compose 只把端口绑到 `127.0.0.1`。部署在内网，由 gateway 注入当前登录用户的 `X-User-Id`。
- MCP OAuth 的回调是 `{LG_PUBLIC_URL}/oauth/callback`：上云后把 `LG_PUBLIC_URL` 设成 gateway 的对外地址，并让 gateway 放行 `/oauth/callback`（不带登录态也能访问）。
- 容器以非 root 用户运行。用户之间在同一个容器里，隔离只靠每人一个工作区目录和命令的环境变量白名单，不是沙箱。
```

Expected: 命令、端口、volume 名与 `docker-compose.yml` 一致。

---

## Task 5: 全量检查和收尾

**Files:**

- 不新增文件。

**Checks:**

- `uv run pytest`
- `git diff --check`

- [ ] **Step 1: 全量测试**

```powershell
uv run pytest -q 2>&1 | Select-Object -Last 3
```

Expected: 全部通过，与改动前一致（改动没有碰任何代码，只是确认没引入意外）。

- [ ] **Step 2: 检查空白和文件清单**

```powershell
git diff --check; git status --short
```

Expected: 没有空白错误；新增 `Dockerfile`、`.dockerignore`、`docker-compose.yml`、`.scratch/docker-deploy/plans/01-docker.md`，修改 `README.md`。

- [ ] **Step 3: 在汇报里写明没验证到的部分**

本机没有 docker，所以这些没有验证：镜像是否真的能构建、`COPY --from=node` 拷出来的 `npm`/`npx` 软链是否有效、非 root 用户对命名 volume 的写权限、healthcheck 在容器里是否通过、`env_file` 的 `required: false` 写法所需的 compose 版本（2.24 以上）。需要你在有 docker 的机器上跑一次 `docker compose up --build`。
