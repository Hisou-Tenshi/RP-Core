# SPDX-License-Identifier: AGPL-3.0-only
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
CODE = ROOT / "src/rp_core/compat_runtime"


def _sandbox(tmp_path):
    shutil.copytree(CODE / "src", tmp_path / "src")
    shutil.copytree(CODE / "scripts", tmp_path / "scripts")
    for name in ("model-config.json", "model-config.schema.json"):
        shutil.copy2(CODE / name, tmp_path / name)
    (tmp_path / "data").mkdir()
    (tmp_path / "logs").mkdir()
    card = {
        "id": "tenshi",
        "name": "synthetic",
        "instructions": "synthetic role for provider path rotation tests",
        "role": {
            "ROLE_NAME_FULL": "synthetic",
            "ROLE_NAME_SHORT": "synthetic",
            "ROLE_NAME_EN": "Tenshi",
            "ROLE_SELF_REFERENCE": "synthetic",
            "ROLE_USER_REFERENCE": "user",
        },
    }
    (tmp_path / "character.json").write_text(json.dumps(card, ensure_ascii=False))
    env = {
        key: value
        for key, value in os.environ.items()
        if not any(part in key.upper() for part in ("KEY", "TOKEN", "SECRET", "PASSWORD"))
    }
    env.update(
        {
            "RP_RUNTIME_ROOT": str(tmp_path),
            "RP_CHARACTER_PATH": str(tmp_path / "character.json"),
            "PYTHONPATH": str(tmp_path / "src"),
            "PYTHONDONTWRITEBYTECODE": "1",
            "RP_EXTERNAL_PERSISTENCE": "1",
            "RP_SHADOW": "1",
            "RP_UNIT_TESTS": "1",
            "GEMINI_MUMU_API_KEY": "dummy-gemini-mumu-key",
            "DEEPSEEK_MUMU_API_KEY": "dummy-deepseek-mumu-key",
            "GEMINI_API_KEY": "dummy-gemini-key",
            "DEEPSEEK_API_KEY": "dummy-deepseek-key",
            "OPENROUTER_API_KEY": "dummy-openrouter-key",
        }
    )
    return env


def _run(env, script):
    result = subprocess.run(
        [sys.executable, "-c", script],
        cwd=env["RP_RUNTIME_ROOT"],
        env=env,
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    return result.stdout


ROTATION_SCRIPT = r"""
import json
import pathlib
import deepseek_modules
import llm_routing
import provider_call_stats

paths = llm_routing.resolve_provider_paths("deepseek", model="deepseek-flash")
names = [p["name"] for p in paths]
assert names[0] == "MUMU", names
assert "OpenRouter" not in names and "Fireworks" not in names, names
assert "Official" in names, names

# 控制台禁用的官方 GPT 通路（无代理 key 时）不应被任何调用回落使用
assert llm_routing.resolve_provider_paths("gpt", model="gpt-flash") == []
try:
    llm_routing.call_with_path_rotation("gpt", "gpt-flash", lambda path: "never")
except RuntimeError as exc:
    assert "没有可用通路" in str(exc), exc
else:
    raise AssertionError("expected no-path RuntimeError for disabled gpt paths")

orig = deepseek_modules._call_deepseek_once
calls = []

# 1) MUMU 成功 → 统计必须记为 mumu，而不是硬编码 official
def fake_ok(model_name, system_prompt, messages, llm_path, *, agent_complex=False):
    calls.append(llm_path["name"])
    return ("ok-mumu", "")

deepseek_modules._call_deepseek_once = fake_ok
try:
    out = deepseek_modules.call_deepseek(
        "deepseek-flash", "sys", [{"role": "user", "content": "hi"}]
    )
finally:
    deepseek_modules._call_deepseek_once = orig
assert out[0] == "ok-mumu", out
assert calls == ["MUMU"], calls
hist = json.loads(pathlib.Path("data/provider_call_history.json").read_text())
assert hist[-1]["provider"] == "deepseek", hist[-1]
assert hist[-1]["route"] == "mumu", hist[-1]
assert hist[-1]["outcome"] == "success", hist[-1]

# 2) MUMU 失败 → 自动换下一条通路，并分别记录真实 route
calls.clear()
def fake_fail_first(model_name, system_prompt, messages, llm_path, *, agent_complex=False):
    calls.append(llm_path["name"])
    if llm_path["name"] == "MUMU":
        raise RuntimeError("boom-mumu")
    return ("ok-next", "")

deepseek_modules._call_deepseek_once = fake_fail_first
try:
    out = deepseek_modules.call_deepseek(
        "deepseek-flash", "sys", [{"role": "user", "content": "hi"}]
    )
finally:
    deepseek_modules._call_deepseek_once = orig
assert out[0] == "ok-next", out
assert calls == ["MUMU", names[1]], (calls, names)
hist = json.loads(pathlib.Path("data/provider_call_history.json").read_text())
tail = hist[-2:]
assert tail[0]["route"] == "mumu" and tail[0]["outcome"] == "failure", tail
expected_route = provider_call_stats.route_id("deepseek", paths[1])
assert tail[1]["route"] == expected_route and tail[1]["outcome"] == "success", tail

# 3) 全部失败 → 抛出最后一次异常，且每条通路都记录 failure
calls.clear()
def fake_fail_all(model_name, system_prompt, messages, llm_path, *, agent_complex=False):
    calls.append(llm_path["name"])
    raise RuntimeError("boom-" + llm_path["name"])

deepseek_modules._call_deepseek_once = fake_fail_all
try:
    try:
        deepseek_modules.call_deepseek(
            "deepseek-flash", "sys", [{"role": "user", "content": "hi"}]
        )
    except RuntimeError as exc:
        assert str(exc) == "boom-" + names[-1], exc
    else:
        raise AssertionError("expected last error to be re-raised")
finally:
    deepseek_modules._call_deepseek_once = orig
assert calls == names, (calls, names)
hist = json.loads(pathlib.Path("data/provider_call_history.json").read_text())
tail = hist[-len(names):]
assert [entry["outcome"] for entry in tail] == ["failure"] * len(names), tail

# 4) 空响应（usable=False）也视为失败并换下一通路
seen = []
def invoke(path):
    seen.append(path["name"])
    if path["name"] == "MUMU":
        return "   "
    return "ok"

result = llm_routing.call_with_path_rotation(
    "deepseek", "deepseek-flash", invoke, usable=lambda value: bool((value or "").strip()),
    paths=paths,
)
assert result == "ok", result
assert seen == ["MUMU", names[1]], seen
print("rotation-ok")
"""


def test_low_level_calls_rotate_by_console_path_order_and_record_real_route(tmp_path):
    pytest.importorskip("httpx")
    env = _sandbox(tmp_path)
    assert "rotation-ok" in _run(env, ROTATION_SCRIPT)
