import asyncio
import functools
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

from langchain_core.tools import BaseTool, StructuredTool
from pydantic import BaseModel, Field

logger = logging.getLogger(__name__)

WORKSPACE_DIR = "workspace"
MAX_READ_LINES = 2000
MAX_READ_CHARS = 64 * 1024
MAX_LINE_CHARS = 2000
MAX_WRITE_BYTES = 1024 * 1024
MAX_RESULTS = 500
MAX_MATCHES = 250
MAX_GREP_FILE_BYTES = 1024 * 1024
MAX_MATCH_CHARS = 300
SHELL_TIMEOUT = 60.0
MAX_OUTPUT_CHARS = 30_000
ANY_COMMAND = "*"
COMMAND_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._+-]*")
ENV_KEPT = ("PATH", "LANG", "LC_ALL", "TZ", "SYSTEMROOT", "COMSPEC", "PATHEXT", "TEMP", "TMP")
IGNORED_DIRS = {".git", "node_modules"}


def _is_link(path: Path) -> bool:
    return path.is_symlink() or path.is_junction()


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


def _guarded(func: Callable[..., str]) -> Callable[..., str]:
    """Turn a file system error into one that does not carry the absolute path, which would reveal where the workspaces are."""

    @functools.wraps(func)
    def wrapper(*args, **kwargs) -> str:
        try:
            return func(*args, **kwargs)
        except OSError as err:
            raise ValueError(f"File system error: {err.strerror or type(err).__name__}") from None

    return wrapper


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
        logger.warning('shell allowlist ignored: expected {"allowlist": [...]}')
        return []
    valid = []
    for name in names:
        if isinstance(name, str) and (name == ANY_COMMAND or COMMAND_NAME.fullmatch(name)):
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
        if "\r\n" in text:
            # read_file shows line breaks as plain newlines, so the model writes them that way.
            old_string, new_string = (s.replace("\r\n", "\n").replace("\n", "\r\n") for s in (old_string, new_string))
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

    def list_dir(self, path: str = ".") -> str:
        entries = [p for p in self._directory(path).iterdir() if not _is_link(p)]
        entries.sort(key=lambda p: (not p.is_dir(), p.name))
        return _limited((p.name + ("/" if p.is_dir() else "") for p in entries), MAX_RESULTS, "(empty directory)")

    def glob(self, pattern: str, path: str = ".") -> str:
        base = self._directory(path)
        match = _matcher(pattern)
        found = []
        for file in self._files(base):
            if match(file.relative_to(base).as_posix()):
                try:
                    found.append((file.stat().st_mtime, file))
                except OSError:  # deleted since the walk
                    continue
        found.sort(key=lambda item: item[0], reverse=True)
        return _limited((self.relative(f) for _, f in found), MAX_RESULTS, "No files match")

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
        if "\0" in text:
            return None
        # Split the way read_file does: only \n, \r and \r\n end a line.
        lines = text.split("\n")
        return lines[:-1] if lines[-1] == "" else lines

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
        if ANY_COMMAND not in allowed and argv[0] not in allowed:
            raise ValueError(f"Command not allowed: {argv[0]}. Allowed: {', '.join(allowed)}")
        env = self.shell_env()
        executable = shutil.which(argv[0], path=env.get("PATH"))
        if executable is None:
            raise ValueError(f"Command not found on this machine: {argv[0]}")
        if sys.platform == "win32" and executable.lower().endswith((".cmd", ".bat")):
            raise ValueError(f"{argv[0]} is a batch script, which Windows runs through cmd.exe; only real executables can be run")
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


class ReadFileArgs(BaseModel):
    path: str = Field(description="File path relative to the workspace")
    offset: int = Field(default=1, ge=1, description="Line number to start at, 1-based")
    limit: int = Field(default=MAX_READ_LINES, ge=1, le=MAX_READ_LINES, description="Maximum number of lines to return")


class WriteFileArgs(BaseModel):
    path: str = Field(description="File path relative to the workspace; missing folders are created")
    content: str = Field(description="The complete new content of the file")


class EditFileArgs(BaseModel):
    path: str = Field(description="File path relative to the workspace")
    old_string: str = Field(description="The exact text to replace; it must occur exactly once unless replace_all is true")
    new_string: str = Field(description="The text to put in its place")
    replace_all: bool = Field(default=False, description="Replace every occurrence")


class ListDirArgs(BaseModel):
    path: str = Field(default=".", description="Folder path relative to the workspace")


class GlobArgs(BaseModel):
    pattern: str = Field(description="File name pattern like `*.py`, or a path pattern like `src/**/*.ts`; `**` spans folders")
    path: str = Field(default=".", description="Folder to search, relative to the workspace")


class GrepArgs(BaseModel):
    pattern: str = Field(description="Regular expression (Python syntax) to search for")
    path: str = Field(default=".", description="File or folder to search, relative to the workspace")
    glob: str | None = Field(default=None, description="Only search files matching this pattern, e.g. `*.py` or `src/**/*.ts`")
    output_mode: Literal["files_with_matches", "content", "count"] = Field(
        default="files_with_matches", description="files_with_matches lists file paths, content lists `path:line:text`, count lists `path:number`"
    )
    ignore_case: bool = Field(default=False, description="Match regardless of letter case")


class RunShellArgs(BaseModel):
    command: str = Field(description="One command with its arguments, e.g. `git status`. It runs without a shell, so pipes, redirects, `&&` and `$(...)` do not work.")
    timeout_seconds: float | None = Field(default=None, gt=0, description="Give up after this many seconds (at most 60)")


def workspace_tools(folder: Path, allowlist: Sequence[str] = ()) -> list[BaseTool]:
    """The tools that work inside one user's workspace; the folder is created because commands run in it."""
    folder.mkdir(parents=True, exist_ok=True)
    workspace = Workspace(folder)
    tools: list[BaseTool] = [
        StructuredTool.from_function(
            func=_guarded(workspace.read_file),
            name="read_file",
            description="Read a text file in the workspace. Lines are numbered; long files are read in pages with `offset` and `limit`.",
            args_schema=ReadFileArgs,
        ),
        StructuredTool.from_function(
            func=_guarded(workspace.write_file),
            name="write_file",
            description="Create a file in the workspace, or overwrite it completely. Use edit_file to change part of a file.",
            args_schema=WriteFileArgs,
        ),
        StructuredTool.from_function(
            func=_guarded(workspace.edit_file),
            name="edit_file",
            description="Replace text in an existing workspace file. `old_string` must match exactly once (include enough context), or pass replace_all=true.",
            args_schema=EditFileArgs,
        ),
        StructuredTool.from_function(
            func=_guarded(workspace.list_dir),
            name="list_dir",
            description="List one level of a workspace folder; folders end with `/`.",
            args_schema=ListDirArgs,
        ),
        StructuredTool.from_function(
            func=_guarded(workspace.glob),
            name="glob",
            description=(
                "Find files in the workspace by pattern, most recently changed first. "
                "A pattern without `/` matches file names at any depth; with `/` it matches the path below `path`. `.git` and `node_modules` are skipped."
            ),
            args_schema=GlobArgs,
        ),
        StructuredTool.from_function(
            func=_guarded(workspace.grep),
            name="grep",
            description="Search file contents in the workspace with a regular expression. Binary files, files over 1MB, `.git` and `node_modules` are skipped.",
            args_schema=GrepArgs,
        ),
    ]
    if allowlist:
        allowed = list(allowlist)

        async def run_shell(command: str, timeout_seconds: float | None = None) -> str:
            return await workspace.run_shell(allowed, command, timeout_seconds)

        tools.append(
            StructuredTool.from_function(
                coroutine=run_shell,
                name="run_shell",
                description=(
                    "Run one command in the workspace and get its output. "
                    f"{'Any command is allowed' if ANY_COMMAND in allowed else 'Only these commands are allowed: ' + ', '.join(allowed)}. There is no shell: pipes, redirects, `&&`, `;` and `$(...)` do not work. "
                    "A command that runs over 60 seconds is killed; long output is cut."
                ),
                args_schema=RunShellArgs,
            )
        )
    return tools
