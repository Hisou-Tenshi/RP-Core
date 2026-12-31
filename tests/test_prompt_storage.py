# SPDX-License-Identifier: AGPL-3.0-only
"""Tests for flat per-prompt storage, the prompt loaders, and IO prompt bindings."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from rp_core import full_runtime as host
from rp_core.data_init import initialize_data
from rp_core.legacy import write_json
from rp_core.prompt_loader import PROMPTS_DIR, core_prompt
from rp_core.protocol import RPCError
from rp_core.settings import DEFAULT_FILES, load_io

REPO_ROOT = Path(__file__).resolve().parents[1]
COMPAT_SRC = REPO_ROOT / "src/rp_core/compat_runtime/src"
SIBLING_TENSHI = REPO_ROOT.parent / "Tenshi"


def _assert_flat_prompt_dir(directory: Path, minimum: int) -> list[Path]:
    assert directory.is_dir(), f"missing prompt directory: {directory}"
    entries = list(directory.iterdir())
    assert not any(entry.is_dir() for entry in entries), (
        "prompt folder must not nest subdirectories"
    )
    files = [entry for entry in entries if entry.is_file()]
    assert len(files) >= minimum
    assert all(entry.suffix in {".md", ".json"} for entry in files)
    return sorted(files)


@pytest.fixture
def root(tmp_path):
    initialize_data(tmp_path, driver="tenshi-v1")
    write_json(
        tmp_path / "identity.json",
        {"allowed_user_ids": [1], "telegram": {"chat_id": 1, "allowed_chat_ids": [1]}},
    )
    return tmp_path


def test_core_prompts_are_flat_md_or_json_one_per_file():
    files = _assert_flat_prompt_dir(PROMPTS_DIR, 70)
    for path in files:
        if path.suffix == ".md":
            assert path.read_text(encoding="utf-8").strip()
        else:
            data = json.loads(path.read_text(encoding="utf-8"))
            assert isinstance(data, (str, dict))


def test_core_prompt_loader_reads_verbatim_and_defaults():
    md_file = next(PROMPTS_DIR.glob("*.md"))
    assert core_prompt(md_file.stem) == md_file.read_text(encoding="utf-8")
    question_file = PROMPTS_DIR / "decision_question_nsfw.json"
    assert json.loads(question_file.read_text(encoding="utf-8"))["type"] == "noul"
    assert core_prompt("does_not_exist_prompt", "fallback") == "fallback"


def test_persona_config_loads_custom_prompt_folder(root, tmp_path):
    custom = root / "custom-prompts"
    custom.mkdir()
    (custom / "typing_protocol.md").write_text(
        "# 自定义打字\n{medium}\n【打算】{no_reply_rule}\n", encoding="utf-8"
    )
    (custom / "typing_no_reply_clause.json").write_text(
        json.dumps({"text": "测试不回规则"}, ensure_ascii=False), encoding="utf-8"
    )
    script = (
        "import json, config.persona as p, tenshi_config as t;"
        "print(json.dumps({'typing': p.TYPING_PROTOCOL, 'clause': p.TYPING_NO_REPLY_CLAUSE,"
        " 'template': t.SYSTEM_PROMPT_TEMPLATE}))"
    )
    env = dict(os.environ)
    env.update(
        {
            "PYTHONPATH": str(COMPAT_SRC),
            "RP_RUNTIME_ROOT": str(tmp_path),
            "RP_CHARACTER_PATH": str(root / "character.json"),
            "RP_PROMPTS_DIR": str(custom),
        }
    )
    env.pop("RP_DATA_ROOT", None)
    result = subprocess.run(
        [sys.executable, "-c", script], capture_output=True, text=True, env=env, check=True
    )
    values = json.loads(result.stdout)
    assert values["typing"] == "# 自定义打字\n{medium}\n【打算】{no_reply_rule}\n"
    assert values["clause"] == "测试不回规则"
    assert "{no_reply_rule}" not in values["clause"]


def test_io_prompts_binding_drives_layout_environment_and_view(root):
    # Canonical layout without a prompts folder still validates; preflight reports absence.
    layout = host.validate_layout(root)
    assert layout["files"]["prompts"] == DEFAULT_FILES["prompts"]
    assert host.preflight(root)["prompts_present"] is False
    (root / "prompts").mkdir()
    assert host.preflight(root)["prompts_present"] is True

    # Custom relative prompts binding is honored by layout, env, view, and loader.
    prompts_dir = root / "role-prompts"
    prompts_dir.mkdir()
    (prompts_dir / "medium_telegram.md").write_text("自定义媒介说明", encoding="utf-8")
    write_json(
        root / "io.json",
        {"schema_version": 1, "driver": "tenshi-v1", "files": {"prompts": "role-prompts"}},
    )
    host.validate_layout(root)
    assert load_io(root)["files"]["prompts"] == "role-prompts"
    env = host.environment(root, root, shadow=True)
    assert env["RP_PROMPTS_DIR"] == str(prompts_dir)
    assert Path(env["RP_CORE_PROMPTS_DIR"]) == PROMPTS_DIR
    with host.view(root) as workspace:
        assert (workspace / "prompts").is_symlink()
        assert (workspace / "prompts" / "medium_telegram.md").read_text(
            encoding="utf-8"
        ) == "自定义媒介说明"


def test_io_prompts_binding_rejects_escape_and_symlinks(root):
    outside = root.parent / f"{root.name}-outside-prompts"
    outside.mkdir()
    write_json(
        root / "io.json",
        {"schema_version": 1, "driver": "tenshi-v1", "files": {"prompts": "../escape-prompts"}},
    )
    with pytest.raises(RPCError):
        host.validate_layout(root)

    write_json(
        root / "io.json",
        {"schema_version": 1, "driver": "tenshi-v1", "files": {"prompts": str(outside)}},
    )
    with pytest.raises(RPCError):
        host.validate_layout(root)

    write_json(
        root / "io.json",
        {"schema_version": 1, "driver": "tenshi-v1", "files": {"prompts": "linked-prompts"}},
    )
    (root / "linked-prompts").symlink_to(outside, target_is_directory=True)
    with pytest.raises(RPCError, match="inside"):
        host.validate_layout(root)
    (root / "linked-prompts").unlink()

    (root / "linked-prompts").mkdir()
    (root / "linked-prompts" / "inner.md").symlink_to(outside / "x.md")
    with pytest.raises(RPCError, match="Symlinks"):
        host.validate_layout(root)


@pytest.mark.skipif(
    not (SIBLING_TENSHI / "io.json").is_file() or not (SIBLING_TENSHI / "prompts").is_dir(),
    reason="Sibling private Tenshi repository is not checked out",
)
def test_sibling_tenshi_prompts_flat_and_loadable():
    _assert_flat_prompt_dir(SIBLING_TENSHI / "prompts", 40)
    io = json.loads((SIBLING_TENSHI / "io.json").read_text(encoding="utf-8"))
    assert io["files"]["prompts"] == "prompts"

    script = (
        "import pathlib, tenshi_config as t, config.persona as p;"
        "from _rp_prompts import persona_prompts_dir;"
        "from _rp_role import role_text;"
        "pd = persona_prompts_dir();"
        "assert pd.name == 'prompts';"
        "assert p.PERSONA_TOOLS == role_text((pd / 'persona_tools.md').read_text(encoding='utf-8'));"
        "assert p.SYSTEM_PROMPT_TEMPLATE == t.PERSONA_CARD + chr(10) + p.PERSONA_TOOLS + chr(10) + p.PERSONA_DYNAMIC;"
        "assert '{skill_catalog}' not in t.SYSTEM_PROMPT_STATIC_CORE;"
        "assert '# 此刻' in t.SYSTEM_PROMPT_DYNAMIC_TEMPLATE;"
        "print(len(list(pd.iterdir())))"
    )
    env = dict(os.environ)
    env.update(
        {
            "PYTHONPATH": str(COMPAT_SRC),
            "RP_RUNTIME_ROOT": str(SIBLING_TENSHI),
            "RP_DATA_ROOT": str(SIBLING_TENSHI),
            "RP_CHARACTER_PATH": str(SIBLING_TENSHI / "character.json"),
            "RP_PROMPTS_DIR": str(SIBLING_TENSHI / "prompts"),
        }
    )
    result = subprocess.run(
        [sys.executable, "-c", script], capture_output=True, text=True, env=env, check=True
    )
    assert int(result.stdout.strip()) >= 40
