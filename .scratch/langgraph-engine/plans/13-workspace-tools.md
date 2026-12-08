# 13: 工作区文件工具与受限命令（read_file、write_file、edit_file、list_dir、glob、grep、run_shell）

**Goal:** 让 Agent（和 Subagent）能在每个用户自己的工作区里读写、编辑、搜索文件，并运行管理员白名单里的命令。

**Architecture:** 一个新模块 `src/lgagent/workspace.py`，包含 `Workspace`（路径限制 + 六个文件操作）、`load_allowlist`（读 `global/shell.json`）和 `workspace_tools`（把它们包成 LangChain 工具）。`Catalog.toolset(user_id)` 在 `self._root` 存在且该用户有个人目录时，把这些工具追加进该用户的 `Toolset`，所以主 Agent 和 Subagent 看到同一组，且在 MCP 工具之前加入（重名时内置工具优先，沿用 `reserved` 机制）。

```
Catalog.toolset(user_id)
  └─ root 存在 且 _personal_dir(user_id) 不为 None
       └─ workspace_tools(<root>/users/<user_id>/workspace, load_allowlist(<root>/global/shell.json))
            ├─ read_file / write_file / edit_file / list_dir / glob / grep   （总是提供）
            └─ run_shell                                                    （白名单非空才提供）

每个路径参数 ──> Workspace.resolve()：拒绝绝对路径、盘符、`..`、符号链接/junction
run_shell ──> shlex.split ──> 第一个词必须在白名单 ──> create_subprocess_exec（不经过 shell）
              cwd = 工作区，环境变量最小集合，超时杀进程树，输出截断
```

**Tech Stack:** Python 3.12、LangChain `StructuredTool`、pydantic、asyncio 子进程；测试用 pytest + `FakeModel`。没有新依赖。

**Spec:** 本轮讨论（`/grill-with-plan`）：用户要求添加 `read_file`、`write_file`、`edit_file`、`list_dir`、`glob`、`grep`、`run_shell`，并给出 `run_shell` 的命令白名单；其余决定见下表。术语见 [CONTEXT.md](../../../CONTEXT.md) 的"工作区"和"命令白名单"。

**Ticket:** 无。

**Global Constraints:**

- 工具名固定为 `read_file`、`write_file`、`edit_file`、`list_dir`、`glob`、`grep`、`run_shell`；种类都是 `builtin`（不写 `metadata`，不新增 kind，`wire.py` 和 Playground 不改）。
- 工作区是 `<root>/users/<user_id>/workspace`，每个用户一个，该用户的所有 Session 共用，不随 Session 删除。
- 所有路径参数都相对工作区；绝对路径、盘符（路径里任何一段含 `:`）、`..`、符号链接和 junction 一律报 `Invalid path`，规则与 `skills.py` 的 `Skill._resolve` 一致。
- `Catalog._personal_dir(user_id)` 返回 `None`（大小写不同的用户名撞上别人的文件夹）时，不提供工作区工具。没有 `LG_ROOT`（`root=None`）时也不提供。
- 不要求用户确认；不做容器隔离；没有个人白名单；不支持管道和重定向。
- `run_shell` 不是沙箱：白名单里的命令参数里的路径不检查，`cat /etc/passwd` 能读到工作区之外。这一点必须写进 README。
- 白名单在 `<root>/global/shell.json`，格式 `{"allowlist": ["ls", "git"]}`。文件不存在、损坏或列表为空时不提供 `run_shell`；不合法的条目（不是单纯的命令名）跳过并记 warning。
- 限制（模块常量）：读取最多 2000 行或 64KB，单行超过 2000 字符截断；写入和编辑后的文件最多 1MB；`list_dir`、`glob` 最多 500 项；`grep` 最多 250 条，跳过二进制、非 UTF-8 和超过 1MB 的文件；`glob` 和 `grep` 忽略 `.git`、`node_modules`；`run_shell` 超时 60 秒（参数只能调低）、输出最多 30,000 字符、超时杀整棵进程树。
- 环境变量只传 `PATH`、`LANG`、`LC_ALL`、`TZ`、`SYSTEMROOT`、`COMSPEC`、`PATHEXT`、`TEMP`、`TMP`，另把 `HOME` 和 `USERPROFILE` 设为工作区；不继承 `DMXAPI_API_KEY` 等其他变量。
- 部署目标是 Linux；Windows 上只保证 `git`、`node` 这类真正的可执行文件可用。
- 仓库约定：工作区文件是 CRLF（新文件无所谓）、不要 BOM、注释用英文、README 用中文。

**Checks:** 项目没有配置类型检查，所以 Checks 只有测试命令：

- `uv run pytest -q <本任务触及的测试文件>`；最后一个任务跑全量 `uv run pytest -q`（约 2 分钟）。

## 已确认的决定

| 议题 | 决定 |
|---|---|
| 工作区范围 | 每个用户一个，所有 Session 共用 |
| 谁能用 | 主 Agent 和 Subagent 都有全部工具（共用一个 `Toolset`） |
| `run_shell` 开关 | 白名单非空才提供，不另设开关 |
| 白名单匹配 | `shlex` 切分后直接启动进程，不经过 shell |
| 白名单配置 | `agent-data/global/shell.json`，只有全局，用户给的列表写进 README 作示例，不内置 |
| 越界 | 接受 `run_shell` 能读到工作区之外，文档写明；不做参数路径检查 |
| `edit_file` | `old_string` 必须恰好出现一次，除非 `replace_all`；不要求先读 |
| `grep`/`glob` | 纯 Python，不依赖 `rg` |
| 确认 | 不做人工确认 |

我自己定的、请你在审批时一并看的细节：

1. **`HOME`/`USERPROFILE` 指向工作区**，这样 `git`、`npm` 不会去读写真实用户目录。代价是 `npm` 缓存会落在工作区里。
2. **`glob` 和 `grep` 的 `glob` 参数：** 不含 `/` 的模式匹配文件名（任意深度，`*.py` 命中 `a/b/c.py`），含 `/` 的模式匹配相对搜索目录的完整路径，`**` 跨目录。
3. **非零退出码不是错误结果：** `run_shell` 把输出和 `[exit code N]` 一起作为成功结果返回，模型才能读到失败原因。命令不在白名单、解析失败、找不到可执行文件才是错误结果。
4. **`workspace_tools` 会创建工作区目录**（`mkdir -p`），因为 `run_shell` 的 cwd 必须存在。

---

## Task 1: 路径限制、`read_file`、`write_file`

**Files:**

- Create: `src/lgagent/workspace.py`
- Create: `tests/test_workspace.py`

**Interfaces:**

- Consumes: `langchain_core.tools.StructuredTool`、`lgagent.tools.Toolset`、`lgagent.tools.call_tool`
- Produces:
  - `Workspace(folder: Path)`，方法 `resolve(path: str) -> Path`、`relative(path: Path) -> str`、`read_file(path, offset=1, limit=MAX_READ_LINES) -> str`、`write_file(path, content) -> str`
  - `workspace_tools(folder: Path, allowlist: Sequence[str] = ()) -> list[BaseTool]`
  - 常量 `WORKSPACE_DIR = "workspace"`

**Checks:**

- `uv run pytest -q tests/test_workspace.py`

- [ ] **Step 1: 写失败的测试**

创建 `tests/test_workspace.py`：

```python
import pytest

from lgagent.tools import Toolset, call_tool
from lgagent.workspace import MAX_WRITE_BYTES, workspace_tools

ESCAPES = ["../x", "/etc/passwd", "C:/x", "a/../../x", "a\\..\\..\\x"]


async def use(folder, name, **args):
    return await call_tool(Toolset(workspace_tools(folder)), {"id": "c1", "name": name, "args": args})


async def test_read_file_numbers_the_lines(tmp_path):
    (tmp_path / "a.txt").write_text("one\ntwo\n", encoding="utf-8")
    message = await use(tmp_path, "read_file", path="a.txt")
    assert (message.content, message.status) == ("     1\tone\n     2\ttwo", "success")


async def test_read_file_pages_with_offset_and_limit(tmp_path):
    (tmp_path / "a.txt").write_text("one\ntwo\nthree\n", encoding="utf-8")
    message = await use(tmp_path, "read_file", path="a.txt", offset=1, limit=2)
    assert message.content.endswith("[more lines; continue with offset=3]")
    message = await use(tmp_path, "read_file", path="a.txt", offset=3)
    assert message.content == "     3\tthree"
    message = await use(tmp_path, "read_file", path="a.txt", offset=9)
    assert "past the end" in message.content and "3 lines" in message.content


async def test_read_file_says_so_when_the_file_is_empty(tmp_path):
    (tmp_path / "e.txt").write_text("", encoding="utf-8")
    assert (await use(tmp_path, "read_file", path="e.txt")).content == "(empty file)"


async def test_read_file_refuses_a_missing_or_binary_file(tmp_path):
    (tmp_path / "b.bin").write_bytes(b"\x00\x01\xff")
    missing = await use(tmp_path, "read_file", path="nope.txt")
    binary = await use(tmp_path, "read_file", path="b.bin")
    assert (missing.status, missing.content) == ("error", "Tool failed: No such file: nope.txt")
    assert binary.status == "error" and "not a UTF-8 text file" in binary.content


async def test_write_file_creates_parent_folders_and_overwrites(tmp_path):
    created = await use(tmp_path, "write_file", path="a/b/c.txt", content="v1")
    assert created.content == "Created a/b/c.txt (2 bytes)"
    replaced = await use(tmp_path, "write_file", path="a/b/c.txt", content="v22")
    assert replaced.content == "Overwrote a/b/c.txt (3 bytes)"
    assert (tmp_path / "a" / "b" / "c.txt").read_text(encoding="utf-8") == "v22"


async def test_write_file_refuses_a_folder_and_a_file_over_the_limit(tmp_path):
    (tmp_path / "d").mkdir()
    folder = await use(tmp_path, "write_file", path="d", content="x")
    big = await use(tmp_path, "write_file", path="big.txt", content="x" * (MAX_WRITE_BYTES + 1))
    assert folder.status == "error" and "is a folder" in folder.content
    assert big.status == "error" and "1MB" in big.content and not (tmp_path / "big.txt").exists()


@pytest.mark.parametrize("path", ESCAPES)
async def test_paths_cannot_leave_the_workspace(tmp_path, path):
    folder = tmp_path / "ws"
    folder.mkdir()
    (tmp_path / "x").write_text("secret", encoding="utf-8")
    read = await use(folder, "read_file", path=path)
    write = await use(folder, "write_file", path=path, content="pwned")
    assert read.status == write.status == "error"
    assert "Invalid path" in read.content and "Invalid path" in write.content
    assert (tmp_path / "x").read_text(encoding="utf-8") == "secret"


async def test_a_link_inside_the_workspace_is_not_followed(tmp_path):
    outside, folder = tmp_path / "outside", tmp_path / "ws"
    outside.mkdir()
    folder.mkdir()
    (outside / "s.txt").write_text("secret", encoding="utf-8")
    try:
        (folder / "link").symlink_to(outside, target_is_directory=True)
    except OSError:
        pytest.skip("cannot create symlinks here")
    message = await use(folder, "read_file", path="link/s.txt")
    assert message.status == "error" and "secret" not in message.content
```

Expected: 文件创建成功，运行时因为 `lgagent.workspace` 不存在而整体 import 失败。

- [ ] **Step 2: 运行，确认是红的**

```bash
uv run pytest -q tests/test_workspace.py
```

Expected: 收集阶段 `ModuleNotFoundError: No module named 'lgagent.workspace'`。

- [ ] **Step 3: 写最小实现**

创建 `src/lgagent/workspace.py`：

```python
from collections.abc import Sequence
from pathlib import Path, PurePosixPath

from langchain_core.tools import BaseTool, StructuredTool
from pydantic import BaseModel, Field

WORKSPACE_DIR = "workspace"
MAX_READ_LINES = 2000
MAX_READ_CHARS = 64 * 1024
MAX_LINE_CHARS = 2000
MAX_WRITE_BYTES = 1024 * 1024


def _is_link(path: Path) -> bool:
    return path.is_symlink() or path.is_junction()


class Workspace:
    """One user's folder. Every path a tool is given is relative to it, and nothing outside it is reachable."""

    def __init__(self, folder: Path):
        self.folder = folder

    def resolve(self, path: str) -> Path:
        normalized = path.replace("\\", "/")
        parts = PurePosixPath(normalized).parts
        if normalized.startswith("/") or any(p == ".." or ":" in p or "\0" in p for p in parts):
            raise ValueError(f"Invalid path: {path}")
        target = self.folder
        for part in parts:
            target = target / part
            if _is_link(target):
                raise ValueError(f"Invalid path: {path}")
        return target

    def relative(self, path: Path) -> str:
        return path.relative_to(self.folder).as_posix()

    def _file(self, path: str) -> Path:
        file = self.resolve(path)
        if not file.is_file():
            raise ValueError(f"No such file: {path}")
        return file

    def read_file(self, path: str, offset: int = 1, limit: int = MAX_READ_LINES) -> str:
        file = self._file(path)
        lines: list[str] = []
        chars = total = 0
        more = False
        try:
            with file.open(encoding="utf-8") as handle:
                for number, line in enumerate(handle, 1):
                    if "\0" in line:
                        raise UnicodeDecodeError("utf-8", b"", 0, 1, "NUL")
                    total = number
                    if number < offset:
                        continue
                    text = line.rstrip("\r\n")
                    if len(text) > MAX_LINE_CHARS:
                        text = text[:MAX_LINE_CHARS] + " […]"
                    if lines and (len(lines) >= limit or chars + len(text) > MAX_READ_CHARS):
                        more = True
                        break
                    lines.append(f"{number:>6}\t{text}")
                    chars += len(text) + 1
        except UnicodeDecodeError:
            raise ValueError(f"{path} is not a UTF-8 text file") from None
        if not lines:
            return "(empty file)" if total == 0 else f"(offset {offset} is past the end; the file has {total} lines)"
        if more:
            lines.append(f"[more lines; continue with offset={offset + len(lines)}]")
        return "\n".join(lines)

    def write_file(self, path: str, content: str) -> str:
        data = content.encode("utf-8")
        if len(data) > MAX_WRITE_BYTES:
            raise ValueError("Content is over 1MB; write it in smaller files")
        file = self.resolve(path)
        if file == self.folder or file.is_dir():
            raise ValueError(f"{path} is a folder")
        existed = file.exists()
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_bytes(data)
        return f"{'Overwrote' if existed else 'Created'} {self.relative(file)} ({len(data)} bytes)"


class ReadFileArgs(BaseModel):
    path: str = Field(description="File path relative to the workspace")
    offset: int = Field(default=1, ge=1, description="Line number to start at, 1-based")
    limit: int = Field(default=MAX_READ_LINES, ge=1, le=MAX_READ_LINES, description="Maximum number of lines to return")


class WriteFileArgs(BaseModel):
    path: str = Field(description="File path relative to the workspace; missing folders are created")
    content: str = Field(description="The complete new content of the file")


def workspace_tools(folder: Path, allowlist: Sequence[str] = ()) -> list[BaseTool]:
    """The tools that work inside one user's workspace; the folder is created because commands run in it."""
    folder.mkdir(parents=True, exist_ok=True)
    workspace = Workspace(folder)
    return [
        StructuredTool.from_function(
            func=workspace.read_file,
            name="read_file",
            description="Read a text file in the workspace. Lines are numbered; long files are read in pages with `offset` and `limit`.",
            args_schema=ReadFileArgs,
        ),
        StructuredTool.from_function(
            func=workspace.write_file,
            name="write_file",
            description="Create a file in the workspace, or overwrite it completely. Use edit_file to change part of a file.",
            args_schema=WriteFileArgs,
        ),
    ]
```

Expected: `allowlist` 参数此时还没用到，Task 5 才用；本步实现只满足本任务的行为。

- [ ] **Step 4: 运行测试**

```bash
uv run pytest -q tests/test_workspace.py
```

Expected: 全部通过（符号链接那条在不能建链接的机器上是 skipped）。

---

## Task 2: `edit_file`

**Files:**

- Modify: `src/lgagent/workspace.py`（`Workspace` 加 `edit_file`，加 `EditFileArgs`，`workspace_tools` 里注册）
- Test: `tests/test_workspace.py`

**Interfaces:**

- Consumes: `Workspace._file`、`MAX_WRITE_BYTES`（Task 1）
- Produces: `Workspace.edit_file(path: str, old_string: str, new_string: str, replace_all: bool = False) -> str`

**Checks:**

- `uv run pytest -q tests/test_workspace.py`

- [ ] **Step 1: 写失败的测试**

追加到 `tests/test_workspace.py`：

```python
async def test_edit_file_replaces_a_unique_match(tmp_path):
    (tmp_path / "a.txt").write_bytes(b"alpha\r\nbeta\r\n")
    message = await use(tmp_path, "edit_file", path="a.txt", old_string="beta", new_string="gamma")
    assert message.content == "Edited a.txt: replaced 1 occurrence"
    assert (tmp_path / "a.txt").read_bytes() == b"alpha\r\ngamma\r\n"


async def test_edit_file_needs_a_unique_match_unless_told_otherwise(tmp_path):
    (tmp_path / "a.txt").write_text("x x x", encoding="utf-8")
    ambiguous = await use(tmp_path, "edit_file", path="a.txt", old_string="x", new_string="y")
    assert ambiguous.status == "error" and "matches 3 places" in ambiguous.content
    assert (tmp_path / "a.txt").read_text(encoding="utf-8") == "x x x"
    everywhere = await use(tmp_path, "edit_file", path="a.txt", old_string="x", new_string="y", replace_all=True)
    assert everywhere.content == "Edited a.txt: replaced 3 occurrences"
    assert (tmp_path / "a.txt").read_text(encoding="utf-8") == "y y y"


async def test_edit_file_refuses_what_cannot_be_done(tmp_path):
    (tmp_path / "a.txt").write_text("abc", encoding="utf-8")
    absent = await use(tmp_path, "edit_file", path="a.txt", old_string="zzz", new_string="y")
    empty = await use(tmp_path, "edit_file", path="a.txt", old_string="", new_string="y")
    same = await use(tmp_path, "edit_file", path="a.txt", old_string="a", new_string="a")
    assert "not found" in absent.content and "must not be empty" in empty.content and "identical" in same.content
    assert absent.status == empty.status == same.status == "error"
```

Expected: 三条用例失败，因为 `edit_file` 工具不存在（结果是 `Unknown tool: edit_file`）。

- [ ] **Step 2: 运行，确认是红的**

```bash
uv run pytest -q tests/test_workspace.py -k edit_file
```

Expected: 3 failed，断言信息里是 `Unknown tool: edit_file`。

- [ ] **Step 3: 写最小实现**

在 `Workspace` 里 `write_file` 之后加：

```python
    def edit_file(self, path: str, old_string: str, new_string: str, replace_all: bool = False) -> str:
        if not old_string:
            raise ValueError("old_string must not be empty")
        if old_string == new_string:
            raise ValueError("old_string and new_string are identical")
        file = self._file(path)
        if file.stat().st_size > MAX_WRITE_BYTES:
            raise ValueError(f"{path} is over 1MB")
        try:
            text = file.read_bytes().decode("utf-8")
        except UnicodeDecodeError:
            raise ValueError(f"{path} is not a UTF-8 text file") from None
        count = text.count(old_string)
        if count == 0:
            raise ValueError(f"old_string not found in {path}")
        if count > 1 and not replace_all:
            raise ValueError(f"old_string matches {count} places in {path}; add more context to make it unique, or set replace_all=true")
        data = text.replace(old_string, new_string).encode("utf-8")
        if len(data) > MAX_WRITE_BYTES:
            raise ValueError("The result would be over 1MB")
        file.write_bytes(data)
        replaced = count if replace_all else 1
        return f"Edited {self.relative(file)}: replaced {replaced} occurrence{'' if replaced == 1 else 's'}"
```

在 `WriteFileArgs` 之后加：

```python
class EditFileArgs(BaseModel):
    path: str = Field(description="File path relative to the workspace")
    old_string: str = Field(description="The exact text to replace; it must occur exactly once unless replace_all is true")
    new_string: str = Field(description="The text to put in its place")
    replace_all: bool = Field(default=False, description="Replace every occurrence")
```

在 `workspace_tools` 返回的列表里 `write_file` 之后加：

```python
        StructuredTool.from_function(
            func=workspace.edit_file,
            name="edit_file",
            description="Replace text in an existing workspace file. `old_string` must match exactly once (include enough context), or pass replace_all=true.",
            args_schema=EditFileArgs,
        ),
```

Expected: 行尾（CRLF）原样保留，因为按字节读写。

- [ ] **Step 4: 运行测试**

```bash
uv run pytest -q tests/test_workspace.py
```

Expected: 全部通过。

---

## Task 3: `list_dir`、`glob`

**Files:**

- Modify: `src/lgagent/workspace.py`
- Test: `tests/test_workspace.py`

**Interfaces:**

- Consumes: `Workspace.resolve`、`_is_link`（Task 1）
- Produces:
  - `Workspace.list_dir(path: str = ".") -> str`
  - `Workspace.glob(pattern: str, path: str = ".") -> str`
  - 内部：`Workspace._directory(path) -> Path`、`Workspace._files(base: Path) -> Iterator[Path]`、模块函数 `_matcher(pattern: str) -> Callable[[str], bool]`、`_limited(items: Iterable[str], limit: int, empty: str) -> str`
  - 常量 `MAX_RESULTS = 500`、`IGNORED_DIRS = {".git", "node_modules"}`

**Checks:**

- `uv run pytest -q tests/test_workspace.py`

- [ ] **Step 1: 写失败的测试**

追加到 `tests/test_workspace.py`：

```python
import os


def make_tree(root):
    for name, text in {
        "a.py": "print('a')",
        "src/b.py": "print('b')",
        "src/deep/c.py": "print('c')",
        "src/notes.md": "# notes",
        "node_modules/skip.py": "x",
        ".git/config": "x",
    }.items():
        file = root / name
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_text(text, encoding="utf-8")


async def test_list_dir_lists_one_level_with_folders_marked(tmp_path):
    make_tree(tmp_path)
    message = await use(tmp_path, "list_dir")
    assert message.content == ".git/\nnode_modules/\nsrc/\na.py"
    assert (await use(tmp_path, "list_dir", path="src")).content == "deep/\nb.py\nnotes.md"


async def test_list_dir_says_so_when_empty_and_refuses_a_file(tmp_path):
    (tmp_path / "e").mkdir()
    (tmp_path / "f.txt").write_text("x", encoding="utf-8")
    assert (await use(tmp_path, "list_dir", path="e")).content == "(empty directory)"
    message = await use(tmp_path, "list_dir", path="f.txt")
    assert (message.status, message.content) == ("error", "Tool failed: No such directory: f.txt")


async def test_glob_without_a_slash_matches_file_names_at_any_depth(tmp_path):
    make_tree(tmp_path)
    message = await use(tmp_path, "glob", pattern="*.py")
    assert set(message.content.splitlines()) == {"a.py", "src/b.py", "src/deep/c.py"}


async def test_glob_with_a_slash_matches_the_path_below_the_search_folder(tmp_path):
    make_tree(tmp_path)
    assert (await use(tmp_path, "glob", pattern="src/*.py")).content == "src/b.py"
    deep = await use(tmp_path, "glob", pattern="**/*.py", path="src")
    assert set(deep.content.splitlines()) == {"src/b.py", "src/deep/c.py"}
    assert (await use(tmp_path, "glob", pattern="*.rs")).content == "No files match"


async def test_glob_lists_the_most_recently_changed_files_first(tmp_path):
    make_tree(tmp_path)
    os.utime(tmp_path / "src" / "b.py", (1, 1))
    os.utime(tmp_path / "a.py", (2, 2))
    os.utime(tmp_path / "src" / "deep" / "c.py", (3, 3))
    assert (await use(tmp_path, "glob", pattern="*.py")).content.splitlines() == ["src/deep/c.py", "a.py", "src/b.py"]


async def test_results_stop_at_the_limit_and_say_so(tmp_path):
    for n in range(502):
        (tmp_path / f"f{n:03}.txt").write_text("x", encoding="utf-8")
    for name in ("list_dir", "glob"):
        lines = (await use(tmp_path, name, **({"pattern": "*.txt"} if name == "glob" else {}))).content.splitlines()
        assert len(lines) == 501 and lines[-1].startswith("[more results not shown")
```

Expected: 失败，`Unknown tool: list_dir` / `glob`。

- [ ] **Step 2: 运行，确认是红的**

```bash
uv run pytest -q tests/test_workspace.py -k "list_dir or glob or limit"
```

Expected: 这些用例红，原因是工具不存在。

- [ ] **Step 3: 写最小实现**

`workspace.py` 顶部 import 改为：

```python
import os
import re
from collections.abc import Callable, Iterable, Iterator, Sequence
from itertools import islice
from pathlib import Path, PurePosixPath
```

常量区加：

```python
MAX_RESULTS = 500
IGNORED_DIRS = {".git", "node_modules"}
```

在 `_is_link` 之后加三个模块函数：

```python
def _glob_regex(pattern: str) -> re.Pattern:
    out, i = [], 0
    while i < len(pattern):
        if pattern.startswith("**/", i):
            out.append("(?:.*/)?")
            i += 3
        elif pattern.startswith("**", i):
            out.append(".*")
            i += 2
        elif pattern[i] == "*":
            out.append("[^/]*")
            i += 1
        elif pattern[i] == "?":
            out.append("[^/]")
            i += 1
        else:
            out.append(re.escape(pattern[i]))
            i += 1
    return re.compile("".join(out))


def _matcher(pattern: str) -> Callable[[str], bool]:
    """A pattern without a slash matches file names at any depth; one with a slash matches the whole path below the search folder."""
    pattern = pattern.replace("\\", "/")
    regex, by_name = _glob_regex(pattern), "/" not in pattern
    return lambda relative: regex.fullmatch(PurePosixPath(relative).name if by_name else relative) is not None


def _limited(items: Iterable[str], limit: int, empty: str) -> str:
    shown = list(islice(items, limit + 1))
    if not shown:
        return empty
    note = [f"[more results not shown; narrow the search (limit {limit})]"] if len(shown) > limit else []
    return "\n".join([*shown[:limit], *note])
```

在 `Workspace` 里 `_file` 之后加：

```python
    def _directory(self, path: str) -> Path:
        folder = self.resolve(path)
        if not folder.is_dir():
            raise ValueError(f"No such directory: {path}")
        return folder

    def _files(self, base: Path) -> Iterator[Path]:
        """Every regular file under `base`; links are never followed and ignored folders are skipped."""
        if base.is_file():
            yield base
            return
        for dirpath, dirnames, filenames in os.walk(base):
            here = Path(dirpath)
            dirnames[:] = sorted(d for d in dirnames if d not in IGNORED_DIRS and not _is_link(here / d))
            for name in sorted(filenames):
                if not _is_link(here / name):
                    yield here / name
```

在 `edit_file` 之后加：

```python
    def list_dir(self, path: str = ".") -> str:
        entries = [p for p in self._directory(path).iterdir() if not _is_link(p)]
        entries.sort(key=lambda p: (not p.is_dir(), p.name))
        return _limited((p.name + ("/" if p.is_dir() else "") for p in entries), MAX_RESULTS, "(empty directory)")

    def glob(self, pattern: str, path: str = ".") -> str:
        base = self._directory(path)
        match = _matcher(pattern)
        found = [f for f in self._files(base) if match(f.relative_to(base).as_posix())]
        found.sort(key=lambda f: f.stat().st_mtime, reverse=True)
        return _limited((self.relative(f) for f in found), MAX_RESULTS, "No files match")
```

在 `EditFileArgs` 之后加：

```python
class ListDirArgs(BaseModel):
    path: str = Field(default=".", description="Folder path relative to the workspace")


class GlobArgs(BaseModel):
    pattern: str = Field(description="File name pattern like `*.py`, or a path pattern like `src/**/*.ts`; `**` spans folders")
    path: str = Field(default=".", description="Folder to search, relative to the workspace")
```

在 `workspace_tools` 的列表里加：

```python
        StructuredTool.from_function(
            func=workspace.list_dir,
            name="list_dir",
            description="List one level of a workspace folder; folders end with `/`.",
            args_schema=ListDirArgs,
        ),
        StructuredTool.from_function(
            func=workspace.glob,
            name="glob",
            description=(
                "Find files in the workspace by pattern, most recently changed first. "
                "A pattern without `/` matches file names at any depth; with `/` it matches the path below `path`. `.git` and `node_modules` are skipped."
            ),
            args_schema=GlobArgs,
        ),
```

Expected: `Workspace.glob` 是方法名而不是模块名，不和 `glob` 标准库冲突（本模块没有 import 它）。

- [ ] **Step 4: 运行测试**

```bash
uv run pytest -q tests/test_workspace.py
```

Expected: 全部通过。

---

## Task 4: `grep`

**Files:**

- Modify: `src/lgagent/workspace.py`
- Test: `tests/test_workspace.py`

**Interfaces:**

- Consumes: `Workspace._files`、`_matcher`、`_limited`、`MAX_RESULTS`（Task 3）
- Produces: `Workspace.grep(pattern: str, path: str = ".", glob: str | None = None, output_mode: Literal["files_with_matches", "content", "count"] = "files_with_matches", ignore_case: bool = False) -> str`；常量 `MAX_MATCHES = 250`、`MAX_GREP_FILE_BYTES = 1024 * 1024`、`MAX_MATCH_CHARS = 300`

**Checks:**

- `uv run pytest -q tests/test_workspace.py`

- [ ] **Step 1: 写失败的测试**

追加到 `tests/test_workspace.py`：

```python
async def test_grep_lists_the_files_that_match(tmp_path):
    make_tree(tmp_path)
    message = await use(tmp_path, "grep", pattern=r"print\('[bc]'\)")
    assert message.content.splitlines() == ["src/b.py", "src/deep/c.py"]
    assert (await use(tmp_path, "grep", pattern="nothing here")).content == "No matches"


async def test_grep_content_mode_gives_line_numbers(tmp_path):
    (tmp_path / "a.txt").write_text("alpha\nBeta\nbeta again\n", encoding="utf-8")
    message = await use(tmp_path, "grep", pattern="beta", output_mode="content", ignore_case=True)
    assert message.content.splitlines() == ["a.txt:2:Beta", "a.txt:3:beta again"]
    case = await use(tmp_path, "grep", pattern="beta", output_mode="content")
    assert case.content == "a.txt:3:beta again"


async def test_grep_count_mode_and_the_glob_filter(tmp_path):
    make_tree(tmp_path)
    (tmp_path / "src" / "b.py").write_text("x\nx\n", encoding="utf-8")
    (tmp_path / "src" / "notes.md").write_text("x\n", encoding="utf-8")
    counts = await use(tmp_path, "grep", pattern="x", output_mode="count", glob="*.py", path="src")
    assert counts.content == "src/b.py:2"


async def test_grep_can_search_one_file_and_skips_what_is_not_text(tmp_path):
    (tmp_path / "t.txt").write_text("needle", encoding="utf-8")
    (tmp_path / "b.bin").write_bytes(b"needle\x00\xff")
    assert (await use(tmp_path, "grep", pattern="needle", path="t.txt")).content == "t.txt"
    assert (await use(tmp_path, "grep", pattern="needle")).content == "t.txt"


async def test_grep_refuses_a_bad_regex_and_stops_at_the_limit(tmp_path):
    bad = await use(tmp_path, "grep", pattern="(")
    assert bad.status == "error" and bad.content.startswith("Tool failed: Invalid regex")
    (tmp_path / "many.txt").write_text("hit\n" * 300, encoding="utf-8")
    lines = (await use(tmp_path, "grep", pattern="hit", output_mode="content")).content.splitlines()
    assert len(lines) == 251 and lines[-1].startswith("[more results not shown")


@pytest.mark.parametrize("path", ESCAPES)
async def test_no_tool_takes_a_path_out_of_the_workspace(tmp_path, path):
    folder = tmp_path / "ws"
    folder.mkdir()
    for name, args in [
        ("read_file", {}),
        ("write_file", {"content": "x"}),
        ("edit_file", {"old_string": "a", "new_string": "b"}),
        ("list_dir", {}),
        ("glob", {"pattern": "*"}),
        ("grep", {"pattern": "x"}),
    ]:
        message = await use(folder, name, path=path, **args)
        assert message.status == "error" and "Invalid path" in message.content, name
```

Expected: grep 的用例失败（`Unknown tool: grep`）；最后一条因为 grep 不存在也失败。

- [ ] **Step 2: 运行，确认是红的**

```bash
uv run pytest -q tests/test_workspace.py -k "grep or no_tool"
```

Expected: 失败的原因是 `Unknown tool: grep`。

- [ ] **Step 3: 写最小实现**

import 里加 `from typing import Literal`；常量区加：

```python
MAX_MATCHES = 250
MAX_GREP_FILE_BYTES = 1024 * 1024
MAX_MATCH_CHARS = 300
```

在 `Workspace` 里 `glob` 之后加：

```python
    def grep(
        self,
        pattern: str,
        path: str = ".",
        glob: str | None = None,
        output_mode: Literal["files_with_matches", "content", "count"] = "files_with_matches",
        ignore_case: bool = False,
    ) -> str:
        try:
            regex = re.compile(pattern, re.IGNORECASE if ignore_case else 0)
        except re.error as err:
            raise ValueError(f"Invalid regex: {err}") from None
        base = self.resolve(path)
        if not base.exists():
            raise ValueError(f"No such file or folder: {path}")
        root = base if base.is_dir() else base.parent
        match = _matcher(glob) if glob else None

        def results() -> Iterator[str]:
            for file in self._files(base):
                if match and not match(file.relative_to(root).as_posix()):
                    continue
                lines = self._text_lines(file)
                hits = [(n, line) for n, line in enumerate(lines or [], 1) if regex.search(line)]
                if not hits:
                    continue
                name = self.relative(file)
                if output_mode == "files_with_matches":
                    yield name
                elif output_mode == "count":
                    yield f"{name}:{len(hits)}"
                else:
                    for n, line in hits:
                        yield f"{name}:{n}:{line[:MAX_MATCH_CHARS]}"

        return _limited(results(), MAX_MATCHES, "No matches")

    @staticmethod
    def _text_lines(file: Path) -> list[str] | None:
        """The file's lines, or None when it is too big, not UTF-8 or binary."""
        try:
            if file.stat().st_size > MAX_GREP_FILE_BYTES:
                return None
            text = file.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            return None
        return None if "\0" in text else text.splitlines()
```

在 `GlobArgs` 之后加：

```python
class GrepArgs(BaseModel):
    pattern: str = Field(description="Regular expression (Python syntax) to search for")
    path: str = Field(default=".", description="File or folder to search, relative to the workspace")
    glob: str | None = Field(default=None, description="Only search files matching this pattern, e.g. `*.py` or `src/**/*.ts`")
    output_mode: Literal["files_with_matches", "content", "count"] = Field(
        default="files_with_matches", description="files_with_matches lists file paths, content lists `path:line:text`, count lists `path:number`"
    )
    ignore_case: bool = Field(default=False, description="Match regardless of letter case")
```

在 `workspace_tools` 的列表里加：

```python
        StructuredTool.from_function(
            func=workspace.grep,
            name="grep",
            description="Search file contents in the workspace with a regular expression. Binary files, files over 1MB, `.git` and `node_modules` are skipped.",
            args_schema=GrepArgs,
        ),
```

Expected: `grep` 方法的参数 `glob` 遮住的只是它自己作用域里的名字，同类的方法 `Workspace.glob` 不受影响。

- [ ] **Step 4: 运行测试**

```bash
uv run pytest -q tests/test_workspace.py
```

Expected: 全部通过，包括 `ESCAPES` 对六个工具的跨工具用例。

---

## Task 5: 白名单与 `run_shell`

**Files:**

- Modify: `src/lgagent/workspace.py`
- Test: `tests/test_workspace.py`

**Interfaces:**

- Consumes: `workspace_tools(folder, allowlist)` 的 `allowlist` 参数（Task 1 已留好，之前没用）
- Produces:
  - `load_allowlist(path: Path) -> list[str]`
  - `workspace_tools` 在 `allowlist` 非空时多返回一个名为 `run_shell` 的工具，参数 `command: str`、`timeout_seconds: float | None`
  - 常量 `SHELL_TIMEOUT = 60.0`、`MAX_OUTPUT_CHARS = 30_000`

**Checks:**

- `uv run pytest -q tests/test_workspace.py`

- [ ] **Step 1: 写失败的测试**

追加到 `tests/test_workspace.py`（`import os` 已在 Task 3 加过；这里再加 `import json`、`import sys`、`from pathlib import Path`，并把 `from lgagent.workspace import ...` 改成含 `load_allowlist`）：

```python
import json
import sys
from pathlib import Path

from lgagent.workspace import load_allowlist


@pytest.fixture
def python_allowed(monkeypatch):
    """`python` on PATH, which is all the tests need from the machine."""
    monkeypatch.setenv("PATH", f"{Path(sys.executable).parent}{os.pathsep}{os.environ['PATH']}")


async def shell(folder, command, allowlist=("python",), **args):
    toolset = Toolset(workspace_tools(folder, allowlist))
    return await call_tool(toolset, {"id": "c1", "name": "run_shell", "args": {"command": command, **args}})


def test_the_allowlist_is_read_from_shell_json(tmp_path):
    file = tmp_path / "shell.json"
    file.write_text(json.dumps({"allowlist": ["ls", "git", "git", "rm -rf", "/bin/sh", 7]}), encoding="utf-8")
    assert load_allowlist(file) == ["ls", "git"]


@pytest.mark.parametrize("content", [None, "not json", "[]", '{"allowlist": "ls"}', '{"allowlist": []}'])
def test_a_missing_or_unusable_allowlist_is_empty(tmp_path, content):
    file = tmp_path / "shell.json"
    if content is not None:
        file.write_text(content, encoding="utf-8")
    assert load_allowlist(file) == []


def test_run_shell_exists_only_with_a_non_empty_allowlist(tmp_path):
    assert "run_shell" not in {t.name for t in workspace_tools(tmp_path)}
    assert "run_shell" in {t.name for t in workspace_tools(tmp_path, ["git"])}


async def test_run_shell_runs_an_allowed_command_in_the_workspace(tmp_path, python_allowed):
    message = await shell(tmp_path, 'python -c "import os; print(os.getcwd())"')
    assert message.status == "success" and Path(message.content).resolve() == tmp_path.resolve()


async def test_run_shell_refuses_a_command_that_is_not_on_the_list(tmp_path, python_allowed):
    message = await shell(tmp_path, "curl http://example.com")
    assert message.status == "error"
    assert message.content == "Tool failed: Command not allowed: curl. Allowed: python"


async def test_run_shell_does_not_interpret_shell_operators(tmp_path, python_allowed):
    message = await shell(tmp_path, "python -c \"print('a')\" && python -c \"print('b')\"")
    assert message.content == "a"


async def test_run_shell_reports_a_failing_command_with_its_output(tmp_path, python_allowed):
    message = await shell(tmp_path, 'python -c "import sys; print(\'bad\'); sys.exit(3)"')
    assert (message.status, message.content) == ("success", "bad\n[exit code 3]")


async def test_run_shell_refuses_what_cannot_be_started(tmp_path, python_allowed):
    unmatched = await shell(tmp_path, "python -c 'unclosed")
    missing = await shell(tmp_path, "no-such-command-here", allowlist=("no-such-command-here",))
    assert unmatched.status == "error" and "Cannot parse command" in unmatched.content
    assert missing.status == "error" and "not found" in missing.content


async def test_run_shell_does_not_pass_the_servers_secrets_on(tmp_path, python_allowed, monkeypatch):
    monkeypatch.setenv("DMXAPI_API_KEY", "secret")
    message = await shell(tmp_path, 'python -c "import os; print(os.environ.get(\'DMXAPI_API_KEY\'), os.environ.get(\'HOME\') == os.getcwd())"')
    assert message.content == "None True"


async def test_run_shell_cuts_long_output(tmp_path, python_allowed):
    message = await shell(tmp_path, "python -c \"print('x' * 40000)\"")
    assert message.content.startswith("x" * 30000 + "\n[output truncated") and len(message.content) < 30100


async def test_run_shell_kills_a_command_that_runs_too_long(tmp_path, python_allowed):
    message = await shell(tmp_path, 'python -c "import time; print(\'start\', flush=True); time.sleep(30)"', timeout_seconds=1)
    assert message.status == "success"
    assert message.content == "start\n[timed out after 1s and was killed]"
```

Expected: 失败（`load_allowlist` 导入失败；`run_shell` 不存在）。

- [ ] **Step 2: 运行，确认是红的**

```bash
uv run pytest -q tests/test_workspace.py
```

Expected: 收集阶段 `ImportError: cannot import name 'load_allowlist'`。

- [ ] **Step 3: 写最小实现**

import 区改成：

```python
import asyncio
import json
import logging
import os
import re
import shlex
import shutil
import signal
import subprocess
import sys
from collections.abc import Callable, Iterable, Iterator, Sequence
from itertools import islice
from pathlib import Path, PurePosixPath
from typing import Literal
```

并在 import 之后加 `logger = logging.getLogger(__name__)`。常量区加：

```python
SHELL_TIMEOUT = 60.0
MAX_OUTPUT_CHARS = 30_000
COMMAND_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._+-]*")
ENV_KEPT = ("PATH", "LANG", "LC_ALL", "TZ", "SYSTEMROOT", "COMSPEC", "PATHEXT", "TEMP", "TMP")
```

在 `_limited` 之后加：

```python
def load_allowlist(path: Path) -> list[str]:
    """The command names an administrator allows, from `shell.json`. Nothing usable means no commands."""
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return []
    except (OSError, ValueError) as err:
        logger.warning("shell allowlist ignored: %s", err)
        return []
    names = data.get("allowlist") if isinstance(data, dict) else None
    if not isinstance(names, list):
        logger.warning("shell allowlist ignored: expected {\"allowlist\": [...]}")
        return []
    valid = []
    for name in names:
        if isinstance(name, str) and COMMAND_NAME.fullmatch(name):
            valid.append(name)
        else:
            logger.warning("shell allowlist entry %r skipped: not a plain command name", name)
    return list(dict.fromkeys(valid))


def _kill_tree(process: asyncio.subprocess.Process) -> None:
    try:
        if sys.platform == "win32":
            subprocess.run(["taskkill", "/F", "/T", "/PID", str(process.pid)], capture_output=True)
        else:
            os.killpg(process.pid, signal.SIGKILL)
    except OSError:
        pass


class _Capture:
    """The start of a command's output; the rest is read and thrown away so the command never blocks on a full pipe."""

    def __init__(self) -> None:
        self.data = bytearray()
        self.dropped = False

    async def read(self, stream: asyncio.StreamReader) -> None:
        room = MAX_OUTPUT_CHARS * 4
        while chunk := await stream.read(65536):
            take = room - len(self.data)
            if take > 0:
                self.data += chunk[:take]
            self.dropped = self.dropped or len(chunk) > take

    def text(self) -> tuple[str, bool]:
        text = self.data.decode("utf-8", errors="replace")
        return text[:MAX_OUTPUT_CHARS], self.dropped or len(text) > MAX_OUTPUT_CHARS
```

在 `Workspace` 里 `grep`/`_text_lines` 之后加：

```python
    def shell_env(self) -> dict[str, str]:
        env = {key: os.environ[key] for key in ENV_KEPT if key in os.environ}
        env["HOME"] = env["USERPROFILE"] = str(self.folder)
        return env

    async def run_shell(self, allowed: Sequence[str], command: str, timeout_seconds: float | None = None) -> str:
        try:
            argv = shlex.split(command)
        except ValueError as err:
            raise ValueError(f"Cannot parse command: {err}") from None
        if not argv:
            raise ValueError("Empty command")
        if argv[0] not in allowed:
            raise ValueError(f"Command not allowed: {argv[0]}. Allowed: {', '.join(allowed)}")
        env = self.shell_env()
        executable = shutil.which(argv[0], path=env.get("PATH"))
        if executable is None:
            raise ValueError(f"Command not found on this machine: {argv[0]}")
        limit = min(timeout_seconds or SHELL_TIMEOUT, SHELL_TIMEOUT)
        process = await asyncio.create_subprocess_exec(
            executable,
            *argv[1:],
            cwd=self.folder,
            env=env,
            stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.STDOUT,
            start_new_session=sys.platform != "win32",
        )
        capture, timed_out = _Capture(), False
        reader = asyncio.create_task(capture.read(process.stdout))
        try:
            await asyncio.wait_for(asyncio.gather(process.wait(), reader), limit)
        except TimeoutError:
            timed_out = True
        finally:
            # A command that left a child holding the pipe is cut off too, and a cancelled Run must not leave anything running.
            if timed_out or process.returncode is None or not reader.done():
                _kill_tree(process)
                await process.wait()
                reader.cancel()
        text, cut = capture.text()
        notes = []
        if cut:
            notes.append(f"[output truncated to {MAX_OUTPUT_CHARS} characters]")
        if timed_out:
            notes.append(f"[timed out after {limit:g}s and was killed]")
        elif process.returncode:
            notes.append(f"[exit code {process.returncode}]")
        return "\n".join(part for part in [text.rstrip("\r\n"), *notes] if part) or "(no output)"
```

在 `GrepArgs` 之后加：

```python
class RunShellArgs(BaseModel):
    command: str = Field(description="One command with its arguments, e.g. `git status`. It runs without a shell, so pipes, redirects, `&&` and `$(...)` do not work.")
    timeout_seconds: float | None = Field(default=None, gt=0, description="Give up after this many seconds (at most 60)")
```

`workspace_tools` 里，把 `    return [` 改成 `    tools: list[BaseTool] = [`（列表里六个 `StructuredTool.from_function(...)` 条目一字不改），并把列表后面的函数结尾替换成下面这段（`    ]` 之后）：

```python
    if allowlist:
        allowed = list(allowlist)

        async def run_shell(command: str, timeout_seconds: float | None = None) -> str:
            return await workspace.run_shell(allowed, command, timeout_seconds)

        tools.append(
            StructuredTool.from_function(
                coroutine=run_shell,
                name="run_shell",
                description=(
                    "Run one command in the workspace and get its output. Only these commands are allowed: "
                    f"{', '.join(allowed)}. There is no shell: pipes, redirects, `&&`, `;` and `$(...)` do not work. "
                    "A command that runs over 60 seconds is killed; long output is cut."
                ),
                args_schema=RunShellArgs,
            )
        )
    return tools
```

Expected: `workspace_tools` 的函数签名和前面任务里一致，只是返回方式变了。

- [ ] **Step 4: 运行测试**

```bash
uv run pytest -q tests/test_workspace.py
```

Expected: 全部通过。超时那条用例在约 1 秒内结束；如果它挂住，说明进程树没杀掉，先检查 `_kill_tree`。

---

## Task 6: 接进 `Catalog`，并在引擎层验证

**Files:**

- Modify: `src/lgagent/catalog.py:8-9,47-53`（import、`toolset`）
- Test: `tests/test_users.py`

**Interfaces:**

- Consumes: `workspace_tools`、`load_allowlist`、`WORKSPACE_DIR`（Tasks 1-5）
- Produces: `Catalog.toolset(user_id)` 在有 `root` 且该用户有个人目录时包含工作区工具；其余行为不变

**Checks:**

- `uv run pytest -q tests/test_users.py tests/test_workspace.py tests/test_tool_kinds.py`

- [ ] **Step 1: 写失败的测试**

追加到 `tests/test_users.py`：

```python
FILE_TOOLS = {"read_file", "write_file", "edit_file", "list_dir", "glob", "grep"}


def write_allowlist(root, names):
    (root / "global").mkdir(parents=True, exist_ok=True)
    (root / "global" / "shell.json").write_text(json.dumps({"allowlist": names}), encoding="utf-8")


async def test_with_a_root_the_model_gets_the_file_tools_and_only_an_allowed_shell(db, root):
    model = FakeModel(respond=lambda m: ai("hi"))
    async with Engine.open(db, model, root=root) as engine:
        await drain(engine.send("s1", "hi", user_id="alice"))
    assert FILE_TOOLS <= set(model.bound[0]) and "run_shell" not in model.bound[0]
    assert (root / "users" / "alice" / "workspace").is_dir()

    write_allowlist(root, ["git"])
    async with Engine.open(db, model, root=root) as engine:
        await drain(engine.send("s2", "hi", user_id="alice"))
    assert FILE_TOOLS | {"run_shell"} <= set(model.bound[-1])


async def test_each_user_has_their_own_workspace(db, root):
    async with Engine.open(db, calling("write_file", {"path": "notes.txt", "content": "alice's"}), root=root) as engine:
        assert (await answer(engine, "alice", "s1")).startswith("success:Created notes.txt")
    async with Engine.open(db, calling("read_file", {"path": "notes.txt"}), root=root) as engine:
        assert await answer(engine, "alice", "s2") == "success:     1\talice's"
        assert await answer(engine, "bob", "s3") == "error:Tool failed: No such file: notes.txt"


async def test_a_workspace_outlives_the_session_that_wrote_it(db, root):
    async with Engine.open(db, calling("write_file", {"path": "a.txt", "content": "kept"}), root=root) as engine:
        await answer(engine, "alice", "s1")
        await engine.delete_session("s1", user_id="alice")
    assert (root / "users" / "alice" / "workspace" / "a.txt").read_text(encoding="utf-8") == "kept"


async def test_a_subagent_can_use_the_users_workspace(db, root):
    folder = root / "users" / "alice" / "workspace"
    folder.mkdir(parents=True)
    (folder / "a.txt").write_text("from disk", encoding="utf-8")

    def respond(messages):
        if is_subagent(messages):
            if isinstance(messages[-1], ToolMessage):
                return ai(f"sub:{messages[-1].content}")
            return calls(("s1", "read_file", {"path": "a.txt"}))
        if isinstance(messages[-1], ToolMessage):
            return ai(messages[-1].content)
        return calls(("t1", "Task", {"description": "x", "prompt": "p"}))

    async with Engine.open(db, FakeModel(respond=respond), root=root) as engine:
        assert await answer(engine, "alice", "s1") == "sub:     1\tfrom disk"


async def test_a_user_id_that_differs_only_in_case_gets_no_workspace(db, root):
    (root / "users" / "alice" / "workspace").mkdir(parents=True)
    if not (root / "users" / "ALICE").exists():
        pytest.skip("the filesystem is case-sensitive")
    async with Engine.open(db, calling("read_file", {"path": "a.txt"}), root=root) as engine:
        # On a case-insensitive filesystem users/ALICE is the folder users/alice.
        assert await answer(engine, "ALICE", "s1") == "error:Unknown tool: read_file"
```

Expected: 失败，因为 `Catalog` 还没有加这些工具（最后一条在大小写敏感的文件系统上被跳过，在 Windows 上会跑）。

- [ ] **Step 2: 运行，确认是红的**

```bash
uv run pytest -q tests/test_users.py -k "workspace or file_tools"
```

Expected: 失败，`model.bound[0]` 里没有 `read_file`；`Unknown tool: write_file`。

- [ ] **Step 3: 写最小实现**

`src/lgagent/catalog.py` 的 import 里加：

```python
from .workspace import WORKSPACE_DIR, load_allowlist, workspace_tools
```

`toolset` 里，在 `everyone, mine = ...` 之后、`skills = ...` 之前加：

```python
            if mine:
                tools += workspace_tools(mine / WORKSPACE_DIR, load_allowlist(everyone / "shell.json"))
```

整个 `toolset` 里 `reserved` 在它之后计算，所以 MCP 工具与工作区工具重名时 MCP 工具被跳过。

Expected: 已有的 `test_without_a_root_the_model_gets_the_built_in_tools` 仍通过（没有 root 就没有这些工具）。

- [ ] **Step 4: 运行测试**

```bash
uv run pytest -q tests/test_users.py tests/test_workspace.py tests/test_tool_kinds.py
```

Expected: 全部通过。

---

## Task 7: README，全量回归

**Files:**

- Modify: `README.md`（"用户、Skill 与 MCP"一节的目录树，之后新增"工作区与命令"一节）

**Interfaces:**

- Consumes: 全部前面任务
- Produces: 文档

**Checks:**

- `uv run pytest -q`（全量，约 2 分钟）

**浏览器验证：** 跳过。事件格式、`wire.py` 和 Playground 都没有改动，新工具的调用走已有的 `builtin` 徽标，单元和引擎层测试已经覆盖行为。

- [ ] **Step 1: 更新 README**

在目录树里加两行：

```
  global/shell.json                     run_shell 的命令白名单（可选）
  users/<user_id>/workspace/            该用户的工作区，工具读写的文件在这里
```

在"用户、Skill 与 MCP"一节之后加新的一节：

````markdown
## 工作区与命令

有 `LG_ROOT` 时，每个用户有一个工作区 `users/<user_id>/workspace/`，该用户所有 Session 共用，不随 Session 删除。Agent 和 Subagent 都有这些工具，种类是 `builtin`：

- `read_file`：读文本文件，带行号，大文件用 `offset`、`limit` 分页（最多 2000 行或 64KB）。
- `write_file`：创建或整体覆盖文件，自动建父目录，内容不超过 1MB。
- `edit_file`：把 `old_string` 换成 `new_string`；`old_string` 必须恰好出现一次，除非 `replace_all=true`。
- `list_dir`、`glob`、`grep`：列目录（一层）、按模式找文件（最近修改的在前）、用正则搜内容（可选 `glob` 过滤，`output_mode` 取 `files_with_matches`、`content`、`count`）。`glob` 和 `grep` 跳过 `.git` 和 `node_modules`；`grep` 跳过二进制、非 UTF-8 和超过 1MB 的文件。结果最多 500（`grep` 250）条，超出会说明。
- `run_shell`：运行一条命令，只在管理员配置了白名单时才有。

所有路径都相对工作区；绝对路径、盘符、`..`、符号链接和 junction 都会得到 `Invalid path`。不满足"用户 id 与已有文件夹大小写完全一致"的用户（见上一节）没有工作区。

**命令白名单**是 `global/shell.json`：

```json
{"allowlist": ["ls", "cat", "echo", "pwd", "find", "grep", "rg", "head", "tail", "wc", "node", "npm", "pnpm", "yarn", "npx", "tsc", "git"]}
```

文件不存在、损坏或列表为空时没有 `run_shell`。条目只能是命令名（不能带路径或空格），不合格的被跳过并记一条 warning。命令用 `shlex` 切分后直接启动，**不经过 shell**，所以管道、重定向、`&&`、`;`、`$(...)` 都不生效；第一个词不在白名单里得到错误结果，并列出可用的命令。命令的 cwd 是工作区，环境变量只有 `PATH`、`LANG`、`LC_ALL`、`TZ`、`SYSTEMROOT`、`COMSPEC`、`PATHEXT`、`TEMP`、`TMP`，另外 `HOME` 和 `USERPROFILE` 指向工作区，服务进程里的其他变量（比如模型的 API key）不会传给命令。超过 60 秒（模型可以调低）就杀掉整棵进程树，输出最多 30,000 字符。非零退出码不是错误结果：输出和 `[exit code N]` 一起返回。

**`run_shell` 不是沙箱。** 白名单只能挡住不在名单里的命令：名单里的 `node`、`npm`、`npx`、`git`、`find` 本来就能执行任意代码，`cat /etc/passwd` 或 `cat ../../bob/…` 这类参数里的路径也不检查，能读到工作区之外，包括别的用户的数据。它只适合可信的部署；需要隔离时要在容器里跑引擎。部署目标是 Linux；在 Windows 上只有真正的可执行文件（`git`、`node`）能用，`ls`、`cat` 这类要装 Git for Windows 或用 WSL。
````

Expected: README 里 `LG_ROOT` 和目录树两处对得上。

- [ ] **Step 2: 全量回归**

```bash
uv run pytest -q
```

Expected: 全部通过，没有因为 `users/<id>/` 下多出 `workspace/` 而失败的既有用例；如果有，先看它是不是列了 `users/` 目录内容，再决定改测试还是改实现。

- [ ] **Step 3: 清理**

```bash
git status --short
```

Expected: 只有 `CONTEXT.md`、`README.md`、`src/lgagent/workspace.py`、`src/lgagent/catalog.py`、`tests/test_workspace.py`、`tests/test_users.py` 和这份计划；没有测试遗留的 `agent-data/` 文件。
