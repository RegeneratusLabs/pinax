"""Domain skills: prose instructions a manifest may attach to its stage.

A skill is a Markdown file under a skills tree.  The reference in an agent
manifest is relative (``category/skill``) and resolves to ``<skills>/<ref>/SKILL.md``
inside ``PINAX_SKILLS_DIR`` (default ``<root>/skills``).  The text is prose,
register and routing only: it can never authorise a number or a claim.
"""
from __future__ import annotations

import os
import re
from pathlib import Path

from .artifacts import ArtifactError, safe_join

REF_RE = re.compile(r"^[a-z0-9][a-z0-9_-]*(/[a-z0-9][a-z0-9_-]*)?$")
MAX_SKILL_FILE_CHARS = 16_000
MAX_SKILL_INJECT_CHARS = 12_000


class SkillError(ValueError):
    """A skill reference is malformed or does not resolve to a SKILL.md."""


def skills_dir(root: Path) -> Path:
    """The skills tree for this checkout: ``PINAX_SKILLS_DIR`` or ``<root>/skills``."""
    env = os.environ.get("PINAX_SKILLS_DIR")
    if env:
        return Path(env).expanduser().resolve()
    return (Path(root) / "skills").resolve()


def resolve_skill(ref: str, root: Path) -> Path:
    """Resolve one manifest skill reference to its SKILL.md, or raise SkillError."""
    if not isinstance(ref, str) or not REF_RE.match(ref):
        raise SkillError(
            f"skill {ref!r} must look like 'skill' or 'category/skill' "
            "(lower-case letters, digits, underscore and hyphen)"
        )
    base = skills_dir(root)
    expected = base / ref / "SKILL.md"
    try:
        target = safe_join(base, f"{ref}/SKILL.md")
    except ArtifactError as exc:
        raise SkillError(f"skill {ref!r} escapes the skills directory ({expected}): {exc}") from exc
    if target.name != "SKILL.md" or not target.is_file():
        raise SkillError(f"skill {ref!r} does not resolve to {expected}")
    try:
        text = target.read_text(encoding="utf-8", errors="replace")
    except OSError as exc:
        raise SkillError(f"skill {ref!r} at {expected} could not be read: {exc}") from exc
    if len(text) > MAX_SKILL_FILE_CHARS:
        raise SkillError(
            f"skill {ref!r} at {expected} is {len(text)} characters, more than the "
            f"{MAX_SKILL_FILE_CHARS} character limit for a skill file"
        )
    return target


def read_skill(path: Path, limit: int = MAX_SKILL_INJECT_CHARS) -> str:
    """Read a skill's text, capped at ``limit`` characters for the prompt budget."""
    text = Path(path).read_text(encoding="utf-8", errors="replace")
    return text[:limit]
