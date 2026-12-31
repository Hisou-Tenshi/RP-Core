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


def sandbox(tmp_path):
    shutil.copytree(CODE / "src", tmp_path / "src")
    shutil.copytree(CODE / "scripts", tmp_path / "scripts")
    for name in ("model-config.json", "model-config.schema.json"):
        shutil.copy2(CODE / name, tmp_path / name)
    # Pin the route entries asserted below in the sandbox copy so console edits to
    # the production catalog (removing models or clearing proxy mappings) do not
    # break these route-rewriting tests.
    config_path = tmp_path / "model-config.json"
    config_data = json.loads(config_path.read_text(encoding="utf-8"))
    openrouter_routes = config_data.setdefault("provider_model_routes", {}).setdefault(
        "openrouter", {}
    )
    openrouter_routes.setdefault("deepseek-flash", "deepseek/deepseek-v4.1-flash-1017")
    openrouter_routes.setdefault("gemini-4-carbon", "google/gemini-4-carbon")
    config_path.write_text(json.dumps(config_data, ensure_ascii=False), encoding="utf-8")
    (tmp_path / "data").mkdir()
    (tmp_path / "logs").mkdir()
    card = {
        "id": "tenshi",
        "name": "synthetic",
        "instructions": "synthetic role for provider model route tests",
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
        }
    )
    return env


def run_script(env, script):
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


CONFIG_ROUTE_SCRIPT = r"""
import tenshi_config
import llm_routing

assert set(tenshi_config.PROVIDER_MODEL_ROUTES) >= {"openrouter", "mumu"}
mumu = tenshi_config.PROVIDER_MODEL_ROUTES["mumu"]
assert mumu["deepseek-flash"] == "deepseek-v4.1-flash"
assert mumu["deepseek-v4-pro"] == "deepseek-v4-pro"
assert mumu["gemini-4-carbon"] == "gemini-4-carbon-agy"
assert mumu["gemini-4-neon"] == "gemini-4-neon-agy"
assert mumu["gemini-helium"] == "gemini-4-helium-agy"
for native, target in mumu.items():
    assert tenshi_config.provider_model_name("mumu", native) == target
    assert tenshi_config.provider_model_name("mumu", native + "#tail") == target
assert tenshi_config.openrouter_fallback_slug("deepseek-flash") == "deepseek/deepseek-v4.1-flash-1017"
assert tenshi_config.openrouter_fallback_slug("gemini-4-carbon") == "google/gemini-4-carbon"
assert tenshi_config.provider_model_name("openrouter", "gemini-4-carbon") == "google/gemini-4-carbon"
assert tenshi_config.provider_model_name("mumu", "claude-opus-5-5") is None

names = [p["name"] for p in tenshi_config.GEMINI_PROXIES]
assert names[0] == "MUMU", names
assert tenshi_config.GEMINI_PROXIES[0]["model_route"] == "mumu"
assert tenshi_config.GEMINI_PROXIES[0]["base_url"] == "https://api.mutoken.vip"
assert tenshi_config.GEMINI_PROXIES[0]["api_key"] == "dummy-gemini-mumu-key"
dnames = [p["name"] for p in tenshi_config.DEEPSEEK_PROXIES]
assert dnames[0] == "MUMU", dnames
assert tenshi_config.DEEPSEEK_PROXIES[0]["model_route"] == "mumu"
assert tenshi_config.DEEPSEEK_PROXIES[0]["base_url"] == "https://api.mutoken.vip/v1"
assert tenshi_config.DEEPSEEK_PROXIES[0]["api_key"] == "dummy-deepseek-mumu-key"
assert tenshi_config.DEEPSEEK_PROXIES[0]["protocol"] == "openai"

gemini_paths = llm_routing.build_gemini_paths("dummy-gemini-key")
assert gemini_paths[0]["name"] == "MUMU", [p["name"] for p in gemini_paths]
assert gemini_paths[0]["model_route"] == "mumu"
deepseek_paths = llm_routing.build_deepseek_paths("dummy-deepseek-key", "https://api.deepseek.com")
assert deepseek_paths[0]["name"] == "MUMU", [p["name"] for p in deepseek_paths]
assert deepseek_paths[0]["model_route"] == "mumu"

import importlib.util
import pathlib
probe_spec = importlib.util.spec_from_file_location("probe_routes", pathlib.Path("scripts/probe_provider_paths.py"))
probe = importlib.util.module_from_spec(probe_spec)
probe_spec.loader.exec_module(probe)
assert probe._path_model_id("deepseek-flash", route="mumu") == "deepseek-v4.1-flash"
assert probe._path_model_id("gemini-helium", route="mumu") == "gemini-4-helium-agy"
assert probe._path_model_id("gemini-4-carbon", openrouter=True, vendor_prefix="google/") == "google/gemini-4-carbon"
probe_targets = probe.collect_targets(["gemini", "deepseek"])
gemini_mumu = next(t for t in probe_targets if t["provider"] == "gemini" and t["name"] == "MUMU")
deepseek_mumu = next(t for t in probe_targets if t["provider"] == "deepseek" and t["name"] == "MUMU")
assert gemini_mumu["path_models"]["gemini-helium"] == "gemini-4-helium-agy"
assert gemini_mumu["path_models"]["gemini-4-carbon"] == "gemini-4-carbon-agy"
assert gemini_mumu["path_models"]["gemini-4-neon"] == "gemini-4-neon-agy"
assert gemini_mumu["path_models"]["gemini-4-hydrogen"] == "gemini-4-hydrogen"
assert deepseek_mumu["path_models"]["deepseek-flash"] == "deepseek-v4.1-flash"
assert deepseek_mumu["path_models"]["deepseek-v4-pro"] == "deepseek-v4-pro"
assert dict(probe._probe_model_plan(gemini_mumu, True))["gemini-helium"] == "gemini-4-helium-agy"
assert dict(probe._probe_model_plan(deepseek_mumu, True))["deepseek-flash"] == "deepseek-v4.1-flash"
probe_seen = []
original_classify = probe.classify_model_list
def _fake_classify(probe_target, auth_result):
    probe_seen.append(probe_target["model"])
    return "ok", "fake"
probe.classify_model_list = _fake_classify
try:
    probe.probe_models(gemini_mumu, {"ok": True, "status": 200, "json": {"models": []}}, timeout=1.0, all_models=True)
    probe.probe_models(deepseek_mumu, {"ok": True, "status": 200, "json": {"data": []}}, timeout=1.0, all_models=True)
finally:
    probe.classify_model_list = original_classify
expected_probe_models = [gemini_mumu["path_models"][m] for m in gemini_mumu["models"]] + [
    deepseek_mumu["path_models"][m] for m in deepseek_mumu["models"]
]
assert probe_seen == expected_probe_models, probe_seen
assert "gemini-4-helium-agy" in probe_seen
assert "deepseek-v4.1-flash" in probe_seen
print("routes-ok")
"""


CALL_SITE_SCRIPT = r"""
import tenshi_reply
import deepseek_modules
from gemini_dual import DualGeminiClient

mumu_path = {"name": "MUMU", "model_route": "mumu", "protocol": "openai"}
openrouter_path = {"name": "OpenRouter", "openrouter": True, "vendor_prefix": "google/"}
native_path = {"name": "Dragon", "native_model_ids": True, "vendor_prefix": "models/"}

assert tenshi_reply._openrouter_model_id("deepseek-flash", mumu_path) == "deepseek-v4.1-flash"
assert tenshi_reply._openrouter_model_id("gemini-4-carbon", mumu_path) == "gemini-4-carbon-agy"
assert tenshi_reply._openrouter_model_id("gemini-4-carbon", openrouter_path) == "google/gemini-4-carbon"
assert tenshi_reply._openrouter_model_id("deepseek-flash", openrouter_path) == "deepseek/deepseek-v4.1-flash-1017"
assert tenshi_reply._openrouter_model_id("gemini-4-carbon", native_path) == "models/gemini-4-carbon"
assert tenshi_reply._openrouter_model_id("unmapped-model", openrouter_path) == "google/unmapped-model"

assert deepseek_modules._normalize_model_name_for_path("deepseek-flash", path=mumu_path) == "deepseek-v4.1-flash"
assert deepseek_modules._normalize_model_name_for_path("deepseek-flash#tail", path=mumu_path) == "deepseek-v4.1-flash"
assert deepseek_modules._normalize_model_name_for_path("deepseek-v4-pro", path=mumu_path) == "deepseek-v4-pro"
assert deepseek_modules._normalize_model_name_for_path("deepseek-flash", path=openrouter_path) == "deepseek/deepseek-v4.1-flash-1017"
assert deepseek_modules._normalize_model_name_for_path("deepseek-flash", base_url="https://api.deepseek.com") == "deepseek-flash"

seen = []
class _Models:
    def generate_content(self, **kwargs):
        seen.append(kwargs["model"])
        return "ok"
class _Client:
    models = _Models()
dual = DualGeminiClient([("MUMU", _Client())], {"MUMU": "mumu"})
assert dual.models.generate_content(model="gemini-helium", contents=[]) == "ok"
assert seen == ["gemini-4-helium-agy"]
dual_openrouter = DualGeminiClient([("OpenRouter", _Client())], {"OpenRouter": "openrouter"})
assert dual_openrouter.models.generate_content(model="gemini-4-carbon", contents=[]) == "ok"
assert seen[-1] == "google/gemini-4-carbon"
print("call-sites-ok")
"""


def _route_env(tmp_path):
    env = sandbox(tmp_path)
    env.update(
        {
            "GEMINI_MUMU_API_KEY": "dummy-gemini-mumu-key",
            "DEEPSEEK_MUMU_API_KEY": "dummy-deepseek-mumu-key",
            "GEMINI_API_KEY": "dummy-gemini-key",
            "DEEPSEEK_API_KEY": "dummy-deepseek-key",
            "OPENROUTER_API_KEY": "dummy-openrouter-key",
        }
    )
    return env


def test_openrouter_and_mumu_model_names_are_rewritten_on_their_paths(tmp_path):
    env = _route_env(tmp_path)
    assert "routes-ok" in run_script(env, CONFIG_ROUTE_SCRIPT)


def test_call_sites_rewrite_openrouter_and_mumu_model_names(tmp_path):
    pytest.importorskip("httpx")
    pytest.importorskip("google.genai")
    env = _route_env(tmp_path)
    assert "call-sites-ok" in run_script(env, CALL_SITE_SCRIPT)


def test_mumu_paths_are_absent_without_their_credentials(tmp_path):
    env = sandbox(tmp_path)
    script = r"""
import tenshi_config
import llm_routing
assert "MUMU" not in [p["name"] for p in tenshi_config.GEMINI_PROXIES]
assert "MUMU" not in [p["name"] for p in tenshi_config.DEEPSEEK_PROXIES]
gemini_paths = llm_routing.build_gemini_paths("dummy-gemini-key")
deepseek_paths = llm_routing.build_deepseek_paths("dummy-deepseek-key", "https://api.deepseek.com")
assert "MUMU" not in [p["name"] for p in gemini_paths]
assert "MUMU" not in [p["name"] for p in deepseek_paths]
print("no-mumu-ok")
"""
    assert "no-mumu-ok" in run_script(env, script)


def test_gemini_and_deepseek_mumu_credentials_are_independent(tmp_path):
    env = sandbox(tmp_path)
    env.update(
        {
            "GEMINI_MUMU_API_KEY": "dummy-gemini-mumu-key",
            "GEMINI_API_KEY": "dummy-gemini-key",
            "DEEPSEEK_API_KEY": "dummy-deepseek-key",
        }
    )
    script = r"""
import tenshi_config
import llm_routing
assert [p["name"] for p in tenshi_config.GEMINI_PROXIES][0] == "MUMU"
assert "MUMU" not in [p["name"] for p in tenshi_config.DEEPSEEK_PROXIES]
assert llm_routing.build_gemini_paths("dummy-gemini-key")[0]["name"] == "MUMU"
assert "MUMU" not in [
    p["name"]
    for p in llm_routing.build_deepseek_paths("dummy-deepseek-key", "https://api.deepseek.com")
]
print("gemini-only-ok")
"""
    assert "gemini-only-ok" in run_script(env, script)

    env = sandbox(tmp_path / "deepseek-only")
    env.update(
        {
            "DEEPSEEK_MUMU_API_KEY": "dummy-deepseek-mumu-key",
            "GEMINI_API_KEY": "dummy-gemini-key",
            "DEEPSEEK_API_KEY": "dummy-deepseek-key",
        }
    )
    script = r"""
import tenshi_config
import llm_routing
assert [p["name"] for p in tenshi_config.DEEPSEEK_PROXIES][0] == "MUMU"
assert "MUMU" not in [p["name"] for p in tenshi_config.GEMINI_PROXIES]
assert llm_routing.build_deepseek_paths("dummy-deepseek-key", "https://api.deepseek.com")[0]["name"] == "MUMU"
assert "MUMU" not in [
    p["name"]
    for p in llm_routing.build_gemini_paths("dummy-gemini-key")
]
print("deepseek-only-ok")
"""
    assert "deepseek-only-ok" in run_script(env, script)
