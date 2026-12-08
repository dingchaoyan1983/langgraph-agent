import json
import os
import sys
from pathlib import Path

import pytest

from lgagent.tools import Toolset, call_tool
from lgagent.workspace import MAX_WRITE_BYTES, load_allowlist, workspace_tools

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


async def test_edit_file_replaces_a_unique_match(tmp_path):
    (tmp_path / "a.txt").write_bytes(b"alpha\r\nbeta\r\n")
    message = await use(tmp_path, "edit_file", path="a.txt", old_string="beta", new_string="gamma")
    assert message.content == "Edited a.txt: replaced 1 occurrence"
    assert (tmp_path / "a.txt").read_bytes() == b"alpha\r\ngamma\r\n"


async def test_edit_file_matches_multi_line_text_in_a_crlf_file(tmp_path):
    (tmp_path / "a.txt").write_bytes(b"a\r\nb\r\nc\r\n")
    message = await use(tmp_path, "edit_file", path="a.txt", old_string="a\nb", new_string="x\ny")
    assert message.status == "success"
    assert (tmp_path / "a.txt").read_bytes() == b"x\r\ny\r\nc\r\n"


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


async def test_grep_numbers_lines_the_way_read_file_does(tmp_path):
    (tmp_path / "a.txt").write_bytes(b"a\x0cb\r\nneedle\n")
    hit = await use(tmp_path, "grep", pattern="needle", output_mode="content")
    assert hit.content == "a.txt:2:needle"
    assert "     2\tneedle" in (await use(tmp_path, "read_file", path="a.txt")).content


async def test_a_file_system_error_does_not_reveal_where_the_workspace_is(tmp_path):
    (tmp_path / "a.txt").write_text("x", encoding="utf-8")
    message = await use(tmp_path, "write_file", path="a.txt/x", content="y")
    assert message.status == "error" and message.content.startswith("Tool failed: File system error")
    assert str(tmp_path) not in message.content and tmp_path.name not in message.content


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


async def test_a_star_in_the_allowlist_allows_any_command(tmp_path, python_allowed):
    file = tmp_path / "shell.json"
    file.write_text(json.dumps({"allowlist": ["*"]}), encoding="utf-8")
    message = await shell(tmp_path, 'python -c "print(1)"', allowlist=load_allowlist(file))
    assert message.status == "success" and message.content == "1"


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


@pytest.mark.skipif(sys.platform != "win32", reason="only Windows runs batch scripts through cmd.exe")
async def test_run_shell_refuses_a_batch_script_on_windows(tmp_path, monkeypatch):
    (tmp_path / "fake.cmd").write_text("@echo hi", encoding="utf-8")
    monkeypatch.setenv("PATH", f"{tmp_path}{os.pathsep}{os.environ['PATH']}")
    message = await shell(tmp_path, "fake", allowlist=("fake",))
    assert message.status == "error" and "batch script" in message.content


async def test_run_shell_cuts_long_output(tmp_path, python_allowed):
    message = await shell(tmp_path, "python -c \"print('x' * 40000)\"")
    assert message.content.startswith("x" * 30000 + "\n[output truncated") and len(message.content) < 30100


async def test_run_shell_kills_a_command_that_runs_too_long(tmp_path, python_allowed):
    message = await shell(tmp_path, 'python -c "import time; print(\'start\', flush=True); time.sleep(30)"', timeout_seconds=1)
    assert message.status == "success"
    assert message.content == "start\n[timed out after 1s and was killed]"
