# SPDX-License-Identifier: AGPL-3.0-only
"""File-backed prompt loader for public (RP-Core) and private (Tenshi) prompt folders.

Both folders are flat (no subdirectories) and store one prompt per file, either
``<stem>.md`` (verbatim text) or ``<stem>.json`` (``{"text": "..."}``, a bare JSON
string, or a structured question object).
"""

from __future__ import annotations

import json
import os
from copy import deepcopy
from functools import lru_cache
from pathlib import Path

from _rp_role import role_text


@lru_cache(maxsize=512)
def _read_cached(path_str: str, modified_ns: int, size: int, inode: int):
    path = Path(path_str)
    if path.suffix == ".md":
        return path.read_text(encoding="utf-8")
    return json.loads(path.read_text(encoding="utf-8"))


def _locate_file(directory: Path, stem: str) -> Path | None:
    for suffix in (".md", ".json"):
        candidate = directory / f"{stem}{suffix}"
        if candidate.is_file():
            return candidate
    return None


def _load_file(directory: Path, stem: str):
    path = _locate_file(directory, stem)
    if path is None:
        return None
    stat = path.stat()
    return _read_cached(str(path), stat.st_mtime_ns, stat.st_size, stat.st_ino)


def _safe_role_text(text: str) -> str:
    try:
        return role_text(text)
    except KeyError:
        return text


def _data_root_from_io(root: Path) -> Path:
    io_file = root / "io.json"
    if io_file.is_file():
        try:
            data = json.loads(io_file.read_text(encoding="utf-8"))
            relative = (data.get("files") or {}).get("prompts")
            if isinstance(relative, str) and relative.strip() and not Path(relative).is_absolute():
                resolved = (root / relative).resolve()
                if resolved.is_relative_to(root.resolve()) and ".git" not in Path(relative).parts:
                    return resolved
        except (OSError, ValueError):
            pass
    return root / "prompts"


def core_prompts_dir() -> Path:
    override = os.environ.get("RP_CORE_PROMPTS_DIR", "").strip()
    if override:
        return Path(override).resolve()
    here = Path(__file__).resolve()
    runtime_root = os.environ.get("RP_RUNTIME_ROOT", "").strip()
    candidates = [
        here.parents[2] / "prompts",  # <repo>/src/rp_core/prompts
        here.parents[1] / "prompts",  # sandbox sibling of src/
    ]
    if runtime_root:
        candidates.extend(
            [
                Path(runtime_root) / "prompts",
                Path(runtime_root) / "src/rp_core/prompts",
            ]
        )
    for candidate in candidates:
        if candidate.is_dir():
            return candidate
    return candidates[0]


def persona_prompts_dir() -> Path:
    override = os.environ.get("RP_PROMPTS_DIR", "").strip()
    if override:
        return Path(override).resolve()
    roots: list[Path] = []
    for key in ("RP_DATA_ROOT",):
        value = os.environ.get(key, "").strip()
        if value:
            roots.append(Path(value).resolve())
    char_path = os.environ.get("RP_CHARACTER_PATH", "").strip()
    if char_path:
        roots.append(Path(char_path).resolve().parent)
    runtime_root = os.environ.get("RP_RUNTIME_ROOT", "").strip()
    if runtime_root:
        roots.append(Path(runtime_root).resolve())
    seen = set()
    for root in roots:
        if root in seen:
            continue
        seen.add(root)
        candidate = _data_root_from_io(root)
        if candidate.is_dir():
            return candidate
    return roots[0] / "prompts" if roots else Path("prompts")


def core_prompt(stem: str, default: str = "") -> str:
    value = _load_file(core_prompts_dir(), stem)
    if value is None:
        return default
    if isinstance(value, dict):
        value = str(value.get("text") or "")
    return _safe_role_text(str(value))


def core_json(stem: str, default=None):
    value = _load_file(core_prompts_dir(), stem)
    if value is None:
        return deepcopy(default)
    return deepcopy(value)


def persona_prompt(stem: str, default: str = "") -> str:
    value = _load_file(persona_prompts_dir(), stem)
    if value is None:
        return default
    if isinstance(value, dict):
        value = str(value.get("text") or "")
    return _safe_role_text(str(value))
