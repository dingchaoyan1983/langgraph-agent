import logging
import os
import re
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path, PurePosixPath

import yaml
from langchain_core.tools import StructuredTool
from pydantic import BaseModel, Field

from .tools import SKILL
logger = logging.getLogger(__name__)

NAME = re.compile(r"[a-z0-9-]{1,64}")
MAX_FILE_BYTES = 64 * 1024
MAX_SKILL_BYTES = 2 * 1024 * 1024
MAX_SKILL_FILES = 500
LISTED_DESCRIPTION_CHARS = 300


def _is_link(path: Path) -> bool:
    return path.is_symlink() or path.is_junction()


def _frontmatter(text: str) -> tuple[dict, str]:
    """Split a SKILL.md into its YAML header and its body."""
    if not text.startswith("---"):
        raise ValueError("SKILL.md has no frontmatter")
    _, header, body = text.split("---", 2)
    meta = yaml.safe_load(header)
    if not isinstance(meta, dict):
        raise ValueError("SKILL.md frontmatter is not a mapping")
    return meta, body.strip()


def _walk(directory: Path) -> Iterator[Path]:
    """Every regular file under the folder; links are never followed, so nothing outside it is reachable."""
    for dirpath, dirnames, filenames in os.walk(directory):
        here = Path(dirpath)
        dirnames[:] = [d for d in dirnames if not _is_link(here / d)]
        for name in filenames:
            if not _is_link(here / name):
                yield here / name


@dataclass(frozen=True)
class Skill:
    name: str
    description: str
    directory: Path

    def files(self) -> list[str]:
        relative = (p.relative_to(self.directory).as_posix() for p in _walk(self.directory))
        return sorted(f for f in relative if f != "SKILL.md")

    def read(self, file: str | None = None) -> str:
        """The skill's instructions, or one file inside its folder."""
        if file is not None:
            return self._text(self._resolve(file))
        _, body = _frontmatter(self._text(self.directory / "SKILL.md"))
        others = self.files()
        if not others:
            return body
        return body + "\n\nOther files in this skill (read one with the `file` argument):\n" + "\n".join(f"- {f}" for f in others)

    def _resolve(self, file: str) -> Path:
        normalized = file.replace("\\", "/")
        parts = PurePosixPath(normalized).parts
        if not parts or normalized.startswith("/") or any(p == ".." or ":" in p for p in parts):
            raise ValueError(f"Invalid file path: {file}")
        path = self.directory
        for part in parts:
            path = path / part
            if _is_link(path):
                raise ValueError(f"Invalid file path: {file}")
        if not path.is_file():
            raise ValueError(f"No such file in skill {self.name}: {file}")
        return path

    def _text(self, path: Path) -> str:
        if path.stat().st_size > MAX_FILE_BYTES:
            raise ValueError(f"{path.name} is over {MAX_FILE_BYTES // 1024}KB")
        try:
            return path.read_text(encoding="utf-8")
        except UnicodeDecodeError:
            raise ValueError(f"{path.name} is not a UTF-8 text file") from None


def _load(directory: Path) -> Skill | None:
    try:
        if not NAME.fullmatch(directory.name):
            raise ValueError("folder name must match [a-z0-9-]{1,64}")
        manifest = directory / "SKILL.md"
        if _is_link(manifest) or not manifest.is_file():
            raise ValueError("no SKILL.md")
        if manifest.stat().st_size > MAX_FILE_BYTES:
            raise ValueError("SKILL.md is over 64KB")
        meta, _ = _frontmatter(manifest.read_text(encoding="utf-8"))
        if meta.get("name") != directory.name:
            raise ValueError("frontmatter name must equal the folder name")
        description = meta.get("description")
        if not isinstance(description, str) or not description.strip():
            raise ValueError("frontmatter needs a description")
        files = list(_walk(directory))
        if len(files) > MAX_SKILL_FILES or sum(f.stat().st_size for f in files) > MAX_SKILL_BYTES:
            raise ValueError("over the 500 files / 2MB limit")
    except (ValueError, OSError, UnicodeDecodeError, yaml.YAMLError) as err:
        logger.warning("skill %s skipped: %s", directory.name, err)
        return None
    return Skill(directory.name, " ".join(description.split()), directory)


def load_skills(*roots: Path) -> dict[str, Skill]:
    """Skills found under each root, a later root overriding an earlier one by name."""
    skills: dict[str, Skill] = {}
    for root in roots:
        if not root.is_dir():
            continue
        for directory in sorted(root.iterdir()):
            if _is_link(directory):
                logger.warning("skill %s skipped: links are not followed", directory.name)
            elif directory.is_dir() and (skill := _load(directory)):
                skills[skill.name] = skill
    return skills


class SkillArgs(BaseModel):
    name: str = Field(description="Name of the skill to load")
    file: str | None = Field(
        default=None,
        description="Path of a file inside the skill, relative to its folder. Omit to read the skill's instructions.",
    )


def _shorten(text: str) -> str:
    return text if len(text) <= LISTED_DESCRIPTION_CHARS else text[: LISTED_DESCRIPTION_CHARS - 1] + "…"


def skill_tool(skills: dict[str, Skill]) -> StructuredTool:
    def load(name: str, file: str | None = None) -> str:
        skill = skills.get(name)
        if skill is None:
            raise ValueError(f"Unknown skill: {name}. Available: {', '.join(skills)}")
        return skill.read(file)

    listing = "\n".join(f"- {s.name}: {_shorten(s.description)}" for s in skills.values())
    return StructuredTool.from_function(
        func=load,
        name="Skill",
        description=(
            "Load a skill's instructions when its description matches the task. "
            "The result also lists the skill's other files; pass `file` to read one of them.\n"
            f"Available skills:\n{listing}"
        ),
        args_schema=SkillArgs,
        metadata=SKILL.as_dict(),
    )
