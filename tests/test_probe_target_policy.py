# SPDX-License-Identifier: AGPL-3.0-only
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CODE = ROOT / "src/rp_core/compat_runtime"


def test_collect_targets_skips_disabled_routes_and_includes_kimi_flash(tmp_path):
    shutil.copytree(CODE / "src", tmp_path / "src")
    shutil.copytree(CODE / "scripts", tmp_path / "scripts")
    for name in ("model-config.json", "model-config.schema.json"):
        shutil.copy2(CODE / name, tmp_path / name)
    (tmp_path / "data").mkdir()
    (tmp_path / "logs").mkdir()

    config_path = tmp_path / "model-config.json"
    catalog = json.loads(config_path.read_text(encoding="utf-8"))
    catalog["models"].append(
        {
            "id": "kimi-flash-probe-fixture",
            "provider": "kimi",
            "tier": "flash",
            "generation": 9.9,
            "note": "",
            "in_chain": True,
            "vision": False,
            "order": None,
            "decision": False,
            "decision_types": [],
        }
    )
    for provider in ("claude", "gpt"):
        catalog["path_policies"][provider] = {
            "order": ["dragon", "openrouter", "official"],
            "disabled": ["openrouter", "official"],
        }
    config_path.write_text(json.dumps(catalog, ensure_ascii=False), encoding="utf-8")

    card = {
        "id": "tenshi",
        "name": "synthetic",
        "instructions": "synthetic role for probe target policy tests",
        "role": {
            "ROLE_NAME_FULL": "synthetic",
            "ROLE_NAME_SHORT": "synthetic",
            "ROLE_NAME_EN": "Tenshi",
            "ROLE_SELF_REFERENCE": "synthetic",
            "ROLE_USER_REFERENCE": "user",
        },
    }
    card_path = tmp_path / "character.json"
    card_path.write_text(json.dumps(card, ensure_ascii=False), encoding="utf-8")

    env = {
        key: value
        for key, value in os.environ.items()
        if not any(part in key.upper() for part in ("KEY", "TOKEN", "SECRET", "PASSWORD"))
    }
    env.update(
        {
            "RP_RUNTIME_ROOT": str(tmp_path),
            "RP_CHARACTER_PATH": str(card_path),
            "PYTHONPATH": str(tmp_path / "src"),
            "PYTHONDONTWRITEBYTECODE": "1",
            "RP_EXTERNAL_PERSISTENCE": "1",
            "RP_SHADOW": "1",
            "RP_UNIT_TESTS": "1",
            "CLAUDE_DRAGON_API_KEY": "dummy-claude-dragon",
            "CLAUDE_API_KEY": "dummy-claude-official",
            "OPENROUTER_API_KEY": "dummy-openrouter",
            "GPT_DRAGON_API_KEY": "dummy-gpt-dragon",
            "GPT_API_KEY": "dummy-gpt-official",
            "KIMI_DRAGON_API_KEY": "dummy-kimi-dragon",
            "KIMI_API_KEY": "dummy-kimi-official",
        }
    )
    script = r"""
import importlib.util
import pathlib

spec = importlib.util.spec_from_file_location("probe_policy", pathlib.Path("scripts/probe_provider_paths.py"))
probe = importlib.util.module_from_spec(spec)
spec.loader.exec_module(probe)

targets = probe.collect_targets(["claude", "gpt", "kimi"])
claude_names = [t["name"] for t in targets if t["provider"] == "claude"]
gpt_names = [t["name"] for t in targets if t["provider"] == "gpt"]
assert "Dragon" in claude_names, claude_names
assert "OpenRouter" not in claude_names, claude_names
assert "Official" not in claude_names, claude_names
assert "Dragon" in gpt_names, gpt_names
assert "OpenRouter" not in gpt_names, gpt_names
assert "Official" not in gpt_names, gpt_names

kimi_dragon = next(t for t in targets if t["provider"] == "kimi" and t["name"] == "Dragon")
assert "kimi-flash-probe-fixture" in kimi_dragon["models"], kimi_dragon["models"]
assert kimi_dragon["path_models"]["kimi-flash-probe-fixture"] == "kimi-flash-probe-fixture"
print("probe-policy-ok")
"""
    result = subprocess.run(
        [sys.executable, "-c", script],
        cwd=tmp_path,
        env=env,
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert "probe-policy-ok" in result.stdout
