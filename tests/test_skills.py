import os
import subprocess

import pytest

from lgagent.skills import MAX_FILE_BYTES, load_skills, skill_tool


def make_skill(root, name, *, description="Does a thing.", body="Instructions.", files=None, header_name=None):
    folder = root / name
    folder.mkdir(parents=True)
    header = f"---\nname: {header_name or name}\ndescription: {description}\n---\n"
    (folder / "SKILL.md").write_text(header + body, encoding="utf-8")
    for rel, text in (files or {}).items():
        path = folder / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    return folder


def test_loads_a_valid_skill(tmp_path):
    make_skill(tmp_path, "antd", description="Ant Design\n  reference.")
    skills = load_skills(tmp_path)
    assert list(skills) == ["antd"]
    assert skills["antd"].description == "Ant Design reference."


def test_a_later_root_overrides_an_earlier_one(tmp_path):
    make_skill(tmp_path / "global", "antd", body="global")
    make_skill(tmp_path / "personal", "antd", body="personal")
    make_skill(tmp_path / "global", "other")
    skills = load_skills(tmp_path / "global", tmp_path / "personal")
    assert sorted(skills) == ["antd", "other"]
    assert skills["antd"].read() == "personal"


def test_a_missing_root_is_fine(tmp_path):
    assert load_skills(tmp_path / "nope") == {}


def invalid_cases():
    yield "Bad_Name", lambda r: make_skill(r, "Bad_Name")
    yield "name mismatch", lambda r: make_skill(r, "one", header_name="two")
    yield "no description", lambda r: make_skill(r, "one", description="''")
    yield "no frontmatter", lambda r: (r / "one").mkdir() or (r / "one" / "SKILL.md").write_text("just text")
    yield "no SKILL.md", lambda r: (r / "one").mkdir()
    yield "big SKILL.md", lambda r: make_skill(r, "one", body="x" * (MAX_FILE_BYTES + 1))
    yield "too many files", lambda r: make_skill(r, "one", files={f"f{i}.md": "" for i in range(501)})
    yield "too big", lambda r: make_skill(r, "one", files={f"f{i}.md": "x" * 70_000 for i in range(31)})


@pytest.mark.parametrize("build", [c[1] for c in invalid_cases()], ids=[c[0] for c in invalid_cases()])
def test_an_invalid_skill_is_skipped_and_the_rest_still_load(tmp_path, build, caplog):
    build(tmp_path)
    make_skill(tmp_path, "good")
    assert list(load_skills(tmp_path)) == ["good"]
    assert any("skipped" in r.getMessage() for r in caplog.records)


def test_a_skill_with_many_reference_files_loads(tmp_path):
    make_skill(tmp_path, "antd", files={f"references/c{i}.md": "card" for i in range(74)})
    assert list(load_skills(tmp_path)) == ["antd"]


def test_reading_the_skill_gives_the_body_without_frontmatter_and_lists_other_files(tmp_path):
    make_skill(tmp_path, "antd", body="Read the index.", files={"references/index.md": "i", "scripts/run.py": "print()"})
    text = load_skills(tmp_path)["antd"].read()
    assert text.startswith("Read the index.")
    assert "---" not in text
    assert "- references/index.md" in text and "- scripts/run.py" in text
    assert "SKILL.md" not in text.split("Other files", 1)[1]


def test_a_skill_without_other_files_lists_none(tmp_path):
    make_skill(tmp_path, "plain", body="Only this.")
    assert load_skills(tmp_path)["plain"].read() == "Only this."


def test_reads_a_file_inside_the_skill(tmp_path):
    make_skill(tmp_path, "antd", files={"references/table.md": "table card"})
    skill = load_skills(tmp_path)["antd"]
    assert skill.read("references/table.md") == "table card"
    assert skill.read("references\\table.md") == "table card"


@pytest.mark.parametrize(
    "file",
    ["../secret.txt", "references/../../secret.txt", "..\\secret.txt", "/etc/passwd", "C:/secret.txt", "C:secret.txt", "", "references", "nope.md"],
)
def test_a_path_that_leaves_the_skill_or_misses_is_rejected(tmp_path, file):
    (tmp_path / "secret.txt").write_text("TOPSECRET")
    make_skill(tmp_path / "skills", "antd", files={"references/table.md": "t"})
    with pytest.raises(ValueError) as err:
        load_skills(tmp_path / "skills")["antd"].read(file)
    assert "TOPSECRET" not in str(err.value) and str(tmp_path) not in str(err.value)


def test_a_file_over_the_size_limit_or_not_utf8_is_rejected(tmp_path):
    make_skill(tmp_path, "antd", files={"big.md": "x" * (MAX_FILE_BYTES + 1)})
    (tmp_path / "antd" / "bin.dat").write_bytes(b"\xff\xfe\x00\x80")
    skill = load_skills(tmp_path)["antd"]
    for file in ("big.md", "bin.dat"):
        with pytest.raises(ValueError):
            skill.read(file)


def link_dir(link, target):
    """A symlink to a folder, or on Windows without the privilege for that, a junction."""
    try:
        os.symlink(target, link, target_is_directory=True)
    except OSError:
        if os.name != "nt":
            pytest.skip("cannot create symlinks here")
        subprocess.run(["cmd", "/c", "mklink", "/J", str(link), str(target)], check=True, capture_output=True)


def test_a_linked_folder_is_neither_listed_nor_readable(tmp_path):
    (tmp_path / "secret.txt").write_text("TOPSECRET")
    make_skill(tmp_path / "skills", "antd")
    link_dir(tmp_path / "skills" / "antd" / "linked-dir", tmp_path)
    skill = load_skills(tmp_path / "skills")["antd"]
    assert skill.read() == "Instructions."
    with pytest.raises(ValueError):
        skill.read("linked-dir/secret.txt")


def test_a_symlinked_file_is_neither_listed_nor_readable(tmp_path):
    (tmp_path / "secret.txt").write_text("TOPSECRET")
    make_skill(tmp_path / "skills", "antd")
    try:
        os.symlink(tmp_path / "secret.txt", tmp_path / "skills" / "antd" / "link.txt")
    except OSError:
        pytest.skip("cannot create symlinks here")
    skill = load_skills(tmp_path / "skills")["antd"]
    assert skill.read() == "Instructions."
    with pytest.raises(ValueError):
        skill.read("link.txt")


def test_the_tool_lists_skills_with_shortened_descriptions_and_loads_them(tmp_path):
    make_skill(tmp_path, "antd", description="word " * 100, body="antd body")
    make_skill(tmp_path, "tiny", description="short one")
    tool = skill_tool(load_skills(tmp_path))
    assert tool.name == "Skill"
    listing = [line for line in tool.description.splitlines() if line.startswith("- ")]
    assert listing[1] == "- tiny: short one"
    assert len(listing[0]) <= len("- antd: ") + 300 and listing[0].endswith("…")
    assert tool.invoke({"name": "antd"}) == "antd body"


def test_the_tool_rejects_an_unknown_skill_and_names_the_known_ones(tmp_path):
    make_skill(tmp_path, "antd")
    with pytest.raises(ValueError, match="Unknown skill: nope. Available: antd"):
        skill_tool(load_skills(tmp_path)).invoke({"name": "nope"})


def test_a_linked_skill_folder_is_skipped_with_a_warning(tmp_path, caplog):
    make_skill(tmp_path / "elsewhere", "real")
    (tmp_path / "skills").mkdir()
    link_dir(tmp_path / "skills" / "real", tmp_path / "elsewhere" / "real")
    assert load_skills(tmp_path / "skills") == {}
    assert any("skipped" in r.getMessage() for r in caplog.records)
