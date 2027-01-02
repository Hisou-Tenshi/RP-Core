# SPDX-License-Identifier: AGPL-3.0-only
"""Tests for flat functional-block prompt storage, loaders, and IO prompt bindings."""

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
from rp_core.prompt_loader import _SECTION_RE, PROMPTS_DIR, core_prompt
from rp_core.protocol import RPCError
from rp_core.settings import DEFAULT_FILES, load_io

REPO_ROOT = Path(__file__).resolve().parents[1]
COMPAT_SRC = REPO_ROOT / "src/rp_core/compat_runtime/src"
SIBLING_TENSHI = REPO_ROOT.parent / "Tenshi"


def _read_block_keys(directory: Path) -> dict[str, object]:
    """Parse flat block files and enforce globally unique keys and valid types."""
    entries = list(directory.iterdir())
    assert not any(entry.is_dir() for entry in entries), (
        "prompt folder must not nest subdirectories"
    )
    assert all(entry.suffix in {".md", ".json"} for entry in entries if entry.is_file())
    merged: dict[str, object] = {}
    for path in sorted(directory.iterdir()):
        if not path.is_file():
            continue
        if path.suffix == ".md":
            content = path.read_text(encoding="utf-8")
            sections = dict(_SECTION_RE.findall(content))
            if not sections:
                sections = {path.stem: content}
        else:
            data = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(data, dict) and set(data) == {"text"}:
                sections = {path.stem: data["text"]}
            elif isinstance(data, str):
                sections = {path.stem: data}
            else:
                assert isinstance(data, dict)
                sections = data
        for key, value in sections.items():
            assert key not in merged, f"duplicate prompt key {key}"
            assert isinstance(value, (str, dict))
            merged[key] = value
    return merged


@pytest.fixture
def root(tmp_path):
    initialize_data(tmp_path, driver="tenshi-v1")
    write_json(
        tmp_path / "identity.json",
        {"allowed_user_ids": [1], "telegram": {"chat_id": 1, "allowed_chat_ids": [1]}},
    )
    return tmp_path


def test_core_prompts_grouped_into_flat_functional_blocks():
    files = [p for p in PROMPTS_DIR.iterdir() if p.is_file()]
    assert 8 <= len(files) <= 15, "prompts should be grouped into a few functional blocks"
    keys = _read_block_keys(PROMPTS_DIR)
    assert len(keys) == 77
    assert not {
        "inner_boundary",
        "inner_cue",
        "inner_ordinary_pair",
        "inner_private_pair",
        "budget_preamble",
    }.intersection(keys)
    assert isinstance(keys["decision_question_nsfw"], dict)


def test_core_prompt_loader_reads_block_sections_and_plain_md():
    block_text = (PROMPTS_DIR / "native_engine.md").read_text(encoding="utf-8")
    first_key, expected = _SECTION_RE.findall(block_text)[0]
    assert core_prompt(first_key) == expected
    # Plain single-prompt .md without block markers still works (keyed by file stem).
    plain = (PROMPTS_DIR / "image_caption.md").read_text(encoding="utf-8")
    assert core_prompt("image_caption") == plain
    assert core_prompt("does_not_exist_prompt", "fallback") == "fallback"


def test_persona_config_loads_custom_prompt_blocks(root, tmp_path):
    custom = root / "custom-prompts"
    custom.mkdir()
    (custom / "typing_custom.md").write_text(
        "<!-- prompt: typing_protocol -->\n# 自定义打字\n{medium}\n直接输出正文。{no_reply_rule}\n"
        "\n<!-- /prompt -->\n",
        encoding="utf-8",
    )
    (custom / "other.json").write_text(
        json.dumps(
            {
                "typing_no_reply_clause": "测试不回规则",
                "inner_boundary": "synthetic boundary",
                "inner_ordinary_pair": "synthetic ordinary",
                "inner_private_pair": "synthetic private",
                "inner_cue": "synthetic cue",
                "budget_preamble": "unused legacy",
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    (custom / "medium_plain.md").write_text("纯文本媒介说明\n", encoding="utf-8")
    script = (
        "import json, config.persona as p, tenshi_config as t;"
        "from _rp_prompts import persona_prompt;"
        "assert p.INNER_BOUNDARY == 'synthetic boundary' and p.INNER_CUE == 'synthetic cue';"
        "assert p.INNER_ORDINARY_PAIR == 'synthetic ordinary';"
        "assert p.INNER_PRIVATE_PAIR == 'synthetic private';"
        "assert not hasattr(t, 'BUDGET_PREAMBLE_TEMPLATE');"
        "print(json.dumps({'typing': p.TYPING_PROTOCOL, 'clause': p.TYPING_NO_REPLY_CLAUSE,"
        " 'medium': persona_prompt('medium_plain'), 'template': p.SYSTEM_PROMPT_TEMPLATE,"
        " 'card': t.PERSONA_CARD}))"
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
    assert values["typing"] == "# 自定义打字\n{medium}\n直接输出正文。{no_reply_rule}\n"
    assert values["clause"] == "测试不回规则"
    assert values["medium"] == "纯文本媒介说明\n"
    assert values["template"].startswith(values["card"] + "\n")


def test_io_prompts_binding_drives_layout_environment_and_view(root):
    layout = host.validate_layout(root)
    assert layout["files"]["prompts"] == DEFAULT_FILES["prompts"]
    assert host.preflight(root)["prompts_present"] is False
    (root / "prompts").mkdir()
    assert host.preflight(root)["prompts_present"] is True

    prompts_dir = root / "role-prompts"
    prompts_dir.mkdir()
    (prompts_dir / "medium_block.md").write_text(
        "<!-- prompt: medium_telegram -->\n自定义媒介说明\n<!-- /prompt -->\n", encoding="utf-8"
    )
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
        assert (workspace / "prompts" / "medium_block.md").read_text(encoding="utf-8") == (
            "<!-- prompt: medium_telegram -->\n自定义媒介说明\n<!-- /prompt -->\n"
        )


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
    block_files = [p for p in (SIBLING_TENSHI / "prompts").iterdir() if p.is_file()]
    has_private = (SIBLING_TENSHI / "prompts/private_inner.json").exists()
    assert len(block_files) == 7 + has_private
    keys = _read_block_keys(SIBLING_TENSHI / "prompts")
    assert "budget_preamble" not in keys
    assert {
        "inner_boundary",
        "inner_cue",
        "inner_ordinary_pair",
        "inner_private_pair",
        "style_rewrite",
    } <= keys.keys()
    assert all(tag not in keys["style_rewrite"] for tag in ("<reply>", "<budget>"))
    for key in (
        "typing_protocol",
        "typing_no_reply_clause",
        "typing_nsfw_protocol",
        "style_rewrite",
    ):
        assert not any(
            token in keys[key] for token in ("【打算", "第一部分", "第二部分", "输出两部分")
        )
    io = json.loads((SIBLING_TENSHI / "io.json").read_text(encoding="utf-8"))
    assert io["files"]["prompts"] == "prompts"

    script = (
        "import tenshi_config as t, config.persona as p;"
        "from _rp_prompts import persona_prompts_dir, _load_index, persona_prompt;"
        "from _rp_role import role_text;"
        "pd = persona_prompts_dir();"
        "idx = _load_index(pd);"
        "assert pd.name == 'prompts';"
        "assert p.PERSONA_TOOLS == role_text(idx['persona_tools']);"
        "assert not hasattr(t, 'BUDGET_PREAMBLE_TEMPLATE');"
        "assert p.INNER_BOUNDARY == role_text(idx['inner_boundary']);"
        "assert p.INNER_CUE == role_text(idx['inner_cue']);"
        "assert p.INNER_ORDINARY_PAIR == role_text(idx['inner_ordinary_pair']);"
        "assert p.INNER_PRIVATE_PAIR == role_text(idx['inner_private_pair']);"
        "assert p.STYLE_REWRITE_PROMPT_TEMPLATE == role_text(idx['style_rewrite']);"
        "assert all(persona_prompt(k) == role_text(v) for k, v in idx.items() if isinstance(v,str));"
        "import private_inner;"
        "cfg = private_inner.settings();"
        "assert cfg == idx.get('private_inner', {});"
        "assert not cfg or '待填写' not in private_inner.protocol(cfg);"
        "assert p.SYSTEM_PROMPT_TEMPLATE == t.PERSONA_CARD + chr(10) + p.PERSONA_TOOLS + chr(10) + p.PERSONA_DYNAMIC;"
        "assert '{skill_catalog}' not in t.SYSTEM_PROMPT_STATIC_CORE;"
        "print(len(idx))"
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
    assert int(result.stdout.strip()) == len(keys)
