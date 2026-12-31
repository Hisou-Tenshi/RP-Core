# SPDX-License-Identifier: AGPL-3.0-only
"""Load RP-Core's flat ``prompts/`` directory without role-prompt dependencies."""

from __future__ import annotations

import json
from functools import lru_cache
from pathlib import Path

PROMPTS_DIR = Path(__file__).resolve().parent / "prompts"


@lru_cache(maxsize=128)
def _read_cached(path_str: str, modified_ns: int, size: int) -> str:
    path = Path(path_str)
    if path.suffix == ".md":
        return path.read_text(encoding="utf-8")
    data = json.loads(path.read_text(encoding="utf-8"))
    if isinstance(data, str):
        return data
    return str(data["text"])


def core_prompt(stem: str, default: str = "") -> str:
    """Read ``<PROMPTS_DIR>/<stem>.md`` or ``.json`` verbatim."""
    for suffix in (".md", ".json"):
        path = PROMPTS_DIR / f"{stem}{suffix}"
        if path.is_file():
            stat = path.stat()
            return _read_cached(str(path), stat.st_mtime_ns, stat.st_size)
    return default
