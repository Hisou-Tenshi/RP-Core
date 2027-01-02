# SPDX-License-Identifier: AGPL-3.0-only
"""Canonical full-runtime system files. Unmigrated repositories remain readable."""

from pathlib import Path

from rp_core.protocol import RPCError

SYSTEM_FILES = (
    "choice_layer_pilot_stats.json",
    "embedding_cache.pkl",
    "knowledge_base.json.bak",
    "nsfw_topic_state.json",
    "perception_schedule.json",
    "perception_silence.jsonl",
    "perception_state.json",
    "provider_call_history.json",
    "provider_health.json",
    "summary_cursor.json",
    "summary_cursor.json.bak",
    "tenshi_log.json.bak",
)


def system_dir(root: Path) -> Path:
    return root / ("system" if (root / "system").is_dir() else "data")


def migrate_system(root: Path) -> int:
    """Move known state only, without merging divergent copies or reading payloads."""
    from rp_core.full_runtime import validate_layout

    validate_layout(root)
    target = root / "system"
    sources = [root / "data" / name for name in SYSTEM_FILES if (root / "data" / name).exists()]
    if any(not path.is_file() or (target / path.name).exists() for path in sources):
        raise RPCError("invalid_data_io", "Resolve system file conflicts before migration.")
    target.mkdir(exist_ok=True)
    for path in sources:
        path.rename(target / path.name)
    if not any(target.iterdir()):
        (target / ".gitkeep").touch()
    return len(sources)
