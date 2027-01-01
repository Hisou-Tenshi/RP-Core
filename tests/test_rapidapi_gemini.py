# SPDX-License-Identifier: AGPL-3.0-only
"""RapidAPI.cc Gemini 第一顺位与 Dragon Google 原生协议通路回归测试。"""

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


def _sandbox(tmp_path: Path, overrides: dict[str, str] | None = None) -> dict[str, str]:
    shutil.copytree(CODE / "src", tmp_path / "src")
    shutil.copytree(CODE / "scripts", tmp_path / "scripts")
    for name in ("model-config.json", "model-config.schema.json"):
        shutil.copy2(CODE / name, tmp_path / name)
    (tmp_path / "data").mkdir()
    (tmp_path / "logs").mkdir()
    card = {
        "id": "tenshi",
        "name": "synthetic",
        "instructions": "synthetic role for rapidapi routing tests",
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
            "GEMINI_RAPIDAPI_API_KEY": "dummy-rapidapi-key",
            "GEMINI_DRAGON_API_KEY": "dummy-dragon-key",
            "GEMINI_MUMU_API_KEY": "dummy-mumu-key",
            "GEMINI_CODEYU_API_KEY": "dummy-codeyu-key",
            "GEMINI_API_KEY": "dummy-official-key",
        }
    )
    env.update(overrides or {})
    return env


def _run_script(tmp_path: Path, script: str, overrides: dict[str, str] | None = None) -> str:
    result = subprocess.run(
        [sys.executable, "-c", script],
        cwd=tmp_path,
        env=_sandbox(tmp_path, overrides),
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    return result.stdout


def test_public_catalog_has_rapidapi_first_and_mapping():
    catalog = json.loads((CODE / "model-config.json").read_text())
    assert catalog["path_policies"]["gemini"]["order"][0] == "rapidapi"
    assert "rapidapi" not in catalog["path_policies"]["gemini"]["disabled"]
    assert catalog["path_policies"]["deepseek"]["order"][0] == "rapidapi"
    assert "rapidapi" not in catalog["path_policies"]["deepseek"]["disabled"]
    assert catalog["provider_model_routes"]["rapidapi"] == {
        "gemini-helium": "gemini-4-helium",
        "deepseek-flash": "deepseek-v4.1-flash",
        "deepseek-v4-pro": "deepseek-v4-pro",
    }
    assert catalog["environment"]["GEMINI_RAPIDAPI_BASE_URL"] == "https://rapidapi.cc"
    assert catalog["environment"]["DEEPSEEK_RAPIDAPI_BASE_URL"] == "https://rapidapi.cc/v1"


def test_rapidapi_and_dragon_use_google_protocol_and_av_group(tmp_path):
    script = r"""
import pathlib
import tenshi_config
from llm_routing import build_gemini_paths
from provider_call_stats import route_id

proxies = {p["name"]: p for p in tenshi_config.GEMINI_PROXIES}
rapid = proxies["RapidAPI.cc"]
assert rapid["route_id"] == "rapidapi"
assert rapid["base_url"] == "https://rapidapi.cc"
assert rapid.get("protocol") != "openai"
assert rapid["api_version"] == "v1beta"
assert rapid["model_route"] == "rapidapi"
assert route_id("gemini", rapid) == "rapidapi"

dragon = proxies["Dragon"]
assert dragon["base_url"] == "https://newapi.dragon3api.com"
assert dragon.get("protocol") != "openai"
assert dragon.get("api_version") == "v1beta"

codeyu = proxies["Codeyu"]
assert codeyu["base_url"] == "https://codeyu.shop"
assert "model_route" not in codeyu

paths = build_gemini_paths(tenshi_config.GEMINI_API_KEY, tenshi_config.GEMINI_PROXIES)
names = [p["name"] for p in paths]
assert names[0] == "RapidAPI.cc", names
assert names.index("MUMU") < names.index("Dragon") < names.index("Codeyu"), names

assert tenshi_config.provider_model_name("rapidapi", "gemini-helium") == "gemini-4-helium"

import importlib.util
root = pathlib.Path(__import__("os").environ["RP_RUNTIME_ROOT"])
spec = importlib.util.spec_from_file_location("probe", root / "scripts/probe_provider_paths.py")
probe = importlib.util.module_from_spec(spec)
spec.loader.exec_module(probe)
targets = [t for t in probe.collect_targets(["gemini"]) if t["provider"] == "gemini"]
t_by_name = {t["name"]: t for t in targets}
assert t_by_name["RapidAPI.cc"]["protocol"] == "gemini"
assert t_by_name["RapidAPI.cc"]["route_id"] == "rapidapi"
assert t_by_name["RapidAPI.cc"]["path_models"]["gemini-helium"] == "gemini-4-helium"
assert t_by_name["Dragon"]["protocol"] == "gemini"
assert t_by_name["Dragon"]["route_id"] == "dragon"
print("rapidapi-dragon-google-ok")
"""
    assert "rapidapi-dragon-google-ok" in _run_script(tmp_path, script)


def test_rapidapi_and_dragon_enter_native_av_group(tmp_path):
    pytest.importorskip("httpx")
    pytest.importorskip("google.genai")
    script = """
import tenshi_config
import tenshi_reply
from llm_routing import build_gemini_paths
proxies = {p["name"]: p for p in tenshi_config.GEMINI_PROXIES}
rapid, dragon = proxies["RapidAPI.cc"], proxies["Dragon"]
paths = build_gemini_paths(tenshi_config.GEMINI_API_KEY, tenshi_config.GEMINI_PROXIES)
av_names = [p["name"] for p in tenshi_reply._gemini_native_media_paths(paths)]
assert "RapidAPI.cc" in av_names and "Dragon" in av_names and "MUMU" in av_names, av_names
assert "OpenRouter" not in av_names
assert tenshi_reply._openrouter_model_id("gemini-helium", rapid) == "gemini-4-helium"
assert tenshi_reply._openrouter_model_id("gemini-4-carbon", rapid) == "gemini-4-carbon"
assert tenshi_reply._openrouter_model_id("gemini-helium", dragon) == "gemini-helium"
print("av-group-ok")
"""
    assert "av-group-ok" in _run_script(tmp_path, script)


def test_rapidapi_absent_without_key_and_disable_policy_respected(tmp_path):
    out = _run_script(
        tmp_path / "absent",
        "import tenshi_config; assert 'RapidAPI.cc' not in [p['name'] for p in tenshi_config.GEMINI_PROXIES]; print('absent-ok')",
        {"GEMINI_RAPIDAPI_API_KEY": ""},
    )
    assert "absent-ok" in out

    script = """
import tenshi_config
from llm_routing import build_gemini_paths
tenshi_config.PROVIDER_ROUTE_POLICIES["gemini"] = {
    "order": ("dragon",), "disabled": frozenset({"rapidapi"})
}
names = [p["name"] for p in build_gemini_paths(tenshi_config.GEMINI_API_KEY, tenshi_config.GEMINI_PROXIES)]
assert "RapidAPI.cc" not in names and names[0] == "Dragon", names
print("disable-ok")
"""
    assert "disable-ok" in _run_script(tmp_path / "disabled", script)


def test_public_call_stats_includes_rapidapi_route(tmp_path):
    import importlib.util
    import json

    script = Path(__file__).resolve().parents[1] / "scripts/probe_public_health.py"
    spec = importlib.util.spec_from_file_location("probe_public_health_rapidapi", script)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    history = tmp_path / "provider_call_history.json"
    history.write_text(
        json.dumps(
            [
                {"provider": "gemini", "route": "rapidapi", "outcome": "success"},
                {"provider": "gemini", "route": "rapidapi", "outcome": "failure"},
                {"provider": "gemini", "route": "mumu", "outcome": "success"},
            ]
        ),
        encoding="utf-8",
    )
    result = mod.sanitize_call_history(history)
    assert result["providers"]["gemini"]["rapidapi"] == {
        "calls": 2,
        "success": 1,
        "failure": 1,
    }
