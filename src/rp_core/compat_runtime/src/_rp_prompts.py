# SPDX-License-Identifier: AGPL-3.0-only
"""File-backed prompt loader for public (RP-Core) and private (Tenshi) prompt folders.

Both folders are flat (no subdirectories) and group prompts by functional block:
- ``*.md`` block files hold sections framed by ``<!-- prompt: key -->`` and
  ``<!-- /prompt -->`` (a plain ``.md`` without markers is keyed by file stem).
  Text inside each section is returned verbatim.
- ``*.json`` block files map ``key`` to prompt text (``{"text": ...}`` or a bare
  string) or to structured objects such as decision-model questions.
"""

from __future__ import annotations

import json
import os
import re
from copy import deepcopy
from functools import lru_cache
from pathlib import Path

from _rp_role import role_text


_SECTION_RE = re.compile(r"<!-- prompt: ([A-Za-z0-9_]+) -->\n(.*?)\n<!-- /prompt -->\n", re.DOTALL)


@lru_cache(maxsize=128)
def _read_block_cached(path_str: str, modified_ns: int, size: int, inode: int) -> dict:
    path = Path(path_str)
    if path.suffix == ".md":
        content = path.read_text(encoding="utf-8")
        sections = dict(_SECTION_RE.findall(content))
        return sections if sections else {path.stem: content}
    data = json.loads(path.read_text(encoding="utf-8"))
    if isinstance(data, dict) and set(data) == {"text"}:
        return {path.stem: data["text"]}
    if isinstance(data, str):
        return {path.stem: data}
    if isinstance(data, dict):
        return data
    raise ValueError(f"Unsupported prompt JSON shape in {path}")


@lru_cache(maxsize=32)
def _index_cached(directory_str: str, signature: tuple) -> dict:
    index: dict = {}
    for name, modified_ns, size, inode in signature:
        block = _read_block_cached(str(Path(directory_str) / name), modified_ns, size, inode)
        for key, value in block.items():
            if key in index:
                raise ValueError(f"Duplicate prompt key '{key}' in {directory_str}")
            index[key] = value
    return index


def _load_index(directory: Path) -> dict:
    signature = []
    if directory.is_dir():
        for path in directory.iterdir():
            if path.is_file() and path.suffix in (".md", ".json"):
                stat = path.stat()
                signature.append((path.name, stat.st_mtime_ns, stat.st_size, stat.st_ino))
    return _index_cached(str(directory), tuple(sorted(signature)))


def _unwrap_text(value) -> str:
    if isinstance(value, dict):
        return str(value.get("text") or "")
    return str(value)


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
    index = _load_index(core_prompts_dir())
    if stem not in index:
        return default
    return _safe_role_text(_unwrap_text(index[stem]))


def core_json(stem: str, default=None):
    index = _load_index(core_prompts_dir())
    if stem not in index:
        return deepcopy(default)
    return deepcopy(index[stem])


def persona_prompt(stem: str, default: str = "") -> str:
    index = _load_index(persona_prompts_dir())
    if stem not in index:
        return default
    return _safe_role_text(_unwrap_text(index[stem]))


def persona_json(stem: str, default=None):
    return deepcopy(_load_index(persona_prompts_dir()).get(stem, default))
