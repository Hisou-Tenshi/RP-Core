# SPDX-License-Identifier: AGPL-3.0-only
"""Load RP-Core's flat functional-block ``prompts/`` directory without role dependencies."""

from __future__ import annotations

import json
import re
from functools import lru_cache
from pathlib import Path

PROMPTS_DIR = Path(__file__).resolve().parent / "prompts"

_SECTION_RE = re.compile(r"<!-- prompt: ([A-Za-z0-9_]+) -->\n(.*?)\n<!-- /prompt -->\n", re.DOTALL)


@lru_cache(maxsize=64)
def _read_block(path_str: str, modified_ns: int, size: int, inode: int) -> dict:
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
    return dict(data)


@lru_cache(maxsize=16)
def _index_cached(directory_str: str, signature: tuple) -> dict:
    index: dict = {}
    for name, modified_ns, size, inode in signature:
        block = _read_block(str(Path(directory_str) / name), modified_ns, size, inode)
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


def core_prompt(stem: str, default: str = "") -> str:
    """Read prompt ``stem`` from any functional block ``.md`` or ``.json`` in ``PROMPTS_DIR``."""
    value = _load_index(PROMPTS_DIR).get(stem)
    if value is None:
        return default
    if isinstance(value, dict):
        value = value.get("text") or ""
    return str(value)
