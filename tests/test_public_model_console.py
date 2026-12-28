# SPDX-License-Identifier: AGPL-3.0-only
from __future__ import annotations

import copy
import hashlib
import importlib.util
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import jsonschema
import pytest

ROOT = Path(__file__).resolve().parents[1]
CODE = ROOT / "src/rp_core/compat_runtime"


def module(path, name):
    spec = importlib.util.spec_from_file_location(name, path)
    result = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(result)
    return result


def test_schema_copy_matches_public_authority():
    assert (ROOT / "web/lib/model-config.schema.json").read_bytes() == (
        CODE / "model-config.schema.json"
    ).read_bytes()


def test_model_validation_rejects_invalid_references_and_pools():
    validator = module(CODE / "src/_rp_model_config.py", "model_config_test")
    current = json.loads((CODE / "model-config.json").read_text())
    validator.validate_config(current)
    invalid = copy.deepcopy(current)
    invalid["dialog_tiers"]["max"] = ["missing-model"]
    with pytest.raises(ValueError, match="registered"):
        validator.validate_config(invalid)
    invalid = copy.deepcopy(current)
    invalid["models"] = [
        m for m in invalid["models"] if not (m["provider"] == "gemini" and m["tier"] == "lite")
    ]
    with pytest.raises(ValueError, match="empty"):
        validator.validate_config(invalid)


def test_provider_model_name_routes_require_registered_models_and_required_suppliers():
    validator = module(CODE / "src/_rp_model_config.py", "model_config_routes_test")
    current = json.loads((CODE / "model-config.json").read_text())
    assert set(current["provider_model_routes"]) >= {"openrouter", "mumu"}
    invalid = copy.deepcopy(current)
    invalid["provider_model_routes"]["mumu"]["missing-model"] = "whatever"
    with pytest.raises(ValueError, match="registered"):
        validator.validate_config(invalid)
    invalid = copy.deepcopy(current)
    invalid["provider_model_routes"].pop("mumu")
    with pytest.raises(jsonschema.ValidationError):
        validator.validate_config(invalid)


def test_nsfw_task_model_accepts_only_its_three_ordinary_providers():
    validator = module(CODE / "src/_rp_model_config.py", "model_config_nsfw_test")
    current = json.loads((CODE / "model-config.json").read_text())
    for provider in ("magmarouter", "openrouter", "grok"):
        config = copy.deepcopy(current)
        model = next(m for m in config["models"] if m["provider"] == provider)
        config["task_models"]["nsfw"] = model["id"]
        validator.validate_config(config)
    for task, provider in (("nsfw", "gpt"), ("nsfw_rewrite", "grok")):
        config = copy.deepcopy(current)
        model = next(m for m in config["models"] if m["provider"] == provider)
        config["task_models"][task] = model["id"]
        with pytest.raises(ValueError, match=task):
            validator.validate_config(config)


def test_daily_summary_tasks_accept_only_their_provider_pools():
    validator = module(CODE / "src/_rp_model_config.py", "model_config_summary_test")
    current = json.loads((CODE / "model-config.json").read_text())
    for task in ("summary", "summary_merge"):
        config = copy.deepcopy(current)
        config["task_models"][task] = next(
            m["id"] for m in config["models"] if m["provider"] == "deepseek"
        )
        validator.validate_config(config)
        bad = copy.deepcopy(current)
        bad["task_models"][task] = next(m["id"] for m in bad["models"] if m["provider"] == "claude")
        with pytest.raises(ValueError, match=task):
            validator.validate_config(bad)
    config = copy.deepcopy(current)
    config["task_models"]["relationship"] = next(
        m["id"] for m in config["models"] if m["provider"] == "claude" and m["tier"] == "flash"
    )
    validator.validate_config(config)
    bad = copy.deepcopy(current)
    bad["task_models"]["relationship"] = next(
        m["id"] for m in bad["models"] if m["provider"] == "deepseek"
    )
    with pytest.raises(ValueError, match="relationship"):
        validator.validate_config(bad)


def test_shared_json_edits_reach_real_full_engine_without_private_code(tmp_path):
    sandbox = tmp_path / "runtime"
    shutil.copytree(CODE / "src", sandbox / "src")
    shutil.copy2(CODE / "model-config.schema.json", sandbox / "model-config.schema.json")
    config = json.loads((CODE / "model-config.json").read_text())
    for provider, tier, new_id in (
        ("claude", "flash", "claude-fixture-flash"),
        ("gemini", "flash", "gemini-fixture-flash"),
        ("claude", "pro", "claude-fixture-pro"),
    ):
        candidates = [
            m for m in config["models"] if m["provider"] == provider and m["tier"] == tier
        ]
        # Claude Flash has multiple generations; task defaults derive from the newest one.
        target = (
            max(candidates, key=lambda m: (m.get("generation") or 0, m["id"]))
            if provider == "claude" and tier == "flash"
            else candidates[0]
        )
        previous = target["id"]
        target["id"] = new_id
        for chain in [
            *config["dialog_tiers"].values(),
            config["low_tier_pool"],
        ]:
            chain[:] = [new_id if model == previous else model for model in chain]
        for mapping in config["provider_model_routes"].values():
            if previous in mapping:
                mapping[new_id] = mapping.pop(previous)
    config["dialog_tiers"]["medium"] = ["claude-fixture-flash"]
    config["low_tier_pool"] = ["gemini-fixture-flash"]
    config["environment"]["GPT_REASONING_EFFORT"] = "high"
    (sandbox / "model-config.json").write_text(json.dumps(config))
    card = sandbox / "character.json"
    card.write_text(
        json.dumps({"id": "synthetic", "name": "Example", "instructions": "Synthetic test."})
    )
    env = {
        "PATH": os.environ.get("PATH", ""),
        "PYTHONPATH": str(sandbox / "src"),
        "RP_RUNTIME_ROOT": str(sandbox),
        "RP_CHARACTER_PATH": str(card),
    }
    script = """
import json
from config import models, fixed
print(json.dumps({"medium":models.dialog_chain_from_tier("medium")[0],
 "low":models.low_tier_flash_models(), "summary":models.task_model_chain("summary"),
 "summary_merge":models.task_model_chain("summary_merge"),
 "relationship":models.task_model_chain("relationship")[0],
 "reasoning":fixed.GPT_REASONING_EFFORT}))
"""
    result = subprocess.run(
        [sys.executable, "-c", script], env=env, capture_output=True, text=True, check=True
    )
    assert json.loads(result.stdout) == {
        "medium": "claude-fixture-flash",
        "low": ["gemini-fixture-flash"],
        "summary": ["deepseek-v4-pro", "deepseek-flash"],
        "summary_merge": ["deepseek-flash", "deepseek-v4-pro"],
        "relationship": "claude-fixture-flash",
        "reasoning": "high",
    }


def test_health_publisher_drops_credentials_urls_bodies_and_freeform_errors():
    publisher = module(ROOT / "scripts/probe_public_health.py", "health_publisher_test")
    config = (CODE / "model-config.json").read_bytes()
    model_id = json.loads(config)["models"][0]["id"]
    raw = {
        "providers": {
            "claude": {
                "models_total": 1,
                "models_ok": 1,
                "paths": {
                    "Official": {
                        "route_id": "official",
                        "display_name": "Official",
                        "ok": True,
                        "severity": "green",
                        "verdict": "ok",
                        "status": 200,
                        "latency_ms": 5,
                        "base_url": "https://sensitive.example/secret-path",
                        "key_masked": "not-for-publication",
                        "verdict_text": "upstream body and diagnostic errors",
                        "models": {
                            model_id: {
                                "ok": None,
                                "verdict": "probe_endpoint_unsupported",
                                "severity": "unknown",
                                "method": "model_detail",
                                "error": "sensitive details",
                            }
                        },
                        "checks": {
                            "auth": {"ok": True, "verdict": "ok", "body": "sensitive body"},
                            "account": {
                                "ok": True,
                                "verdict": "key_budget_exhausted",
                                "severity": "warn",
                                "limit_remaining": 0,
                            },
                        },
                    }
                },
            }
        }
    }
    result = publisher.sanitize(raw, "example", "123", config)
    text = json.dumps(result)
    for forbidden in (
        "sensitive",
        "base_url",
        "key_masked",
        "verdict_text",
        "upstream",
        "body",
        "limit_remaining",
    ):
        assert forbidden not in text
    assert result["credential_source"] == "rp-core-actions:example"
    assert result["config_sha256"] == hashlib.sha256(config).hexdigest()
    path = result["providers"]["claude"]["paths"]["Official"]
    assert path["route_id"] == "official"
    assert path["display_name"] == "Official"
    assert path["checks"]["account"]["verdict"] == "key_budget_exhausted"
    model = path["models"][model_id]
    assert model["ok"] is None
    assert model["verdict"] == "probe_endpoint_unsupported"
    assert model["severity"] == "unknown"
    assert model["method"] == "model_detail"


def test_public_probe_reads_only_private_call_counters_without_telegram_credentials():
    text = (ROOT / ".github/workflows/provider-health.yml").read_text()
    assert "repository: ${{ env.RP_DATA_REPOSITORY }}" in text
    assert (
        "sparse-checkout: |\n            /system/provider_call_history.json\n            /data/provider_call_history.json"
        in text
    )
    assert "persist-credentials: false" in text
    assert 'gh api "repos/$RP_DATA_REPOSITORY" --jq .private' in text
    assert 'test "$private" = true' in text
    assert "tenshi_log.json" not in text
    assert "TG_TOKEN" not in text
    assert "GH_TOKEN: ${{ env.RP_DATA_TOKEN }}" in text
    assert "environment: ${{ matrix.environment }}" in text
    assert (
        "GEMINI_CODEYU_BASE_URL"
        in json.loads((CODE / "model-config.json").read_text())["environment"]
    )


def test_model_validation_keeps_openrouter_roles_separate():
    validator = module(CODE / "src/_rp_model_config.py", "model_config_or_roles_test")
    current = json.loads((CODE / "model-config.json").read_text())
    decision_id = next(m["id"] for m in current["models"] if m.get("decision"))
    native_id = next(
        m["id"]
        for m in current["models"]
        if m["provider"] == "openrouter" and not m.get("decision")
    )

    invalid = copy.deepcopy(current)
    invalid["dialog_tiers"]["low"].append(decision_id)
    with pytest.raises(ValueError, match="Decision models"):
        validator.validate_config(invalid)

    invalid = copy.deepcopy(current)
    invalid["provider_model_routes"]["openrouter"][native_id] = native_id
    with pytest.raises(ValueError, match="Native OpenRouter"):
        validator.validate_config(invalid)

    invalid = copy.deepcopy(current)
    next(m for m in invalid["models"] if m["id"] == decision_id)["vision"] = True
    with pytest.raises(ValueError, match="vision"):
        validator.validate_config(invalid)

    invalid = copy.deepcopy(current)
    invalid["models"] = [
        m
        for m in invalid["models"]
        if not (m["provider"] == "openrouter" and not m.get("decision"))
    ]
    with pytest.raises(ValueError, match="Required runtime pool is empty: openrouter"):
        validator.validate_config(invalid)
