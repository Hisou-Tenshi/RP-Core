# SPDX-License-Identifier: AGPL-3.0-only
"""One public, validated model catalog for the full runtime and console."""

from __future__ import annotations

import json
import os
import re
from pathlib import Path

from jsonschema import Draft7Validator

BASE = Path(__file__).resolve().parents[1]


def validate_config(value):
    schema = json.loads((BASE / "model-config.schema.json").read_text())
    Draft7Validator(schema).validate(value)
    if re.search(
        r"(?:sk-[A-Za-z0-9_-]{24,}|gh[pousr]_[A-Za-z0-9]{24,}|github_pat_[A-Za-z0-9_]{30,}|[0-9]{8,12}:[A-Za-z0-9_-]{30,})",
        json.dumps(value),
    ):
        raise ValueError("Credential-like values must not be stored in the public catalog.")
    providers = [p["key"] for p in value["providers"]]
    if len(set(providers)) != len(providers):
        raise ValueError("Provider keys must be unique.")
    ids = [m["id"] for m in value["models"]]
    for model in value["models"]:
        decision = bool(model.get("decision", False))
        if decision and (model["provider"] != "openrouter" or not model.get("decision_types")):
            raise ValueError(
                "Decision API models must be OpenRouter models with declared capabilities."
            )
        if not decision and model.get("decision_types"):
            raise ValueError("Only decision models can declare decision capabilities.")
        if decision and (model.get("in_chain") or model.get("vision")):
            raise ValueError("Decision API models cannot enter the dialog chain or vision pool.")
    if len(set(ids)) != len(ids):
        raise ValueError("Model IDs must be unique.")
    referenced = list(value["low_tier_pool"])
    for chain in value["dialog_tiers"].values():
        referenced += chain
    if any(model not in ids for model in referenced):
        raise ValueError("Routing chains must reference registered models.")
    by_id = {m["id"]: m for m in value["models"]}
    decision_ids = {m["id"] for m in value["models"] if m.get("decision")}
    required = {
        "claude": {"pro", "flash", "lite"},
        "gemini": {"pro", "flash", "lite"},
        "deepseek": {"pro", "flash"},
        "gpt": {None},
        "glm": {"pro", "flash"},
        "magmarouter": {None},
        "openrouter": {None},
        "grok": {None},
    }
    for provider, tiers in required.items():
        for tier in tiers:
            group = None if tier is None else ({"max", "pro"} if tier == "pro" else {tier})
            if not any(
                m["provider"] == provider
                and not m.get("decision")
                and (group is None or m["tier"] in group)
                for m in value["models"]
            ):
                raise ValueError(f"Required runtime pool is empty: {provider}/{tier}.")
    if not any(m["provider"] == "gemini" and m["vision"] for m in value["models"]):
        raise ValueError("A Gemini vision model is required by the full engine.")
    for route_provider, mapping in (value.get("provider_model_routes") or {}).items():
        unknown = [model_id for model_id in mapping if model_id not in ids]
        if unknown:
            raise ValueError(
                "Provider model name routes must reference registered models: " + route_provider
            )
        if route_provider == "openrouter" and any(
            by_id[model_id].get("provider") == "openrouter"
            for model_id in mapping
            if model_id in by_id
        ):
            raise ValueError("Native OpenRouter models cannot use vendor proxy mappings.")
        if any(model_id in decision_ids for model_id in mapping):
            raise ValueError("Decision models cannot use provider model-name proxy mappings.")
    task_models = value.get("task_models") or {}
    if any(model_id in decision_ids for model_id in value.get("low_tier_pool", ())):
        raise ValueError("Decision models cannot enter the low-tier dialog chain.")
    if any(
        model_id in decision_ids
        for chain in (value.get("dialog_tiers") or {}).values()
        for model_id in chain
    ):
        raise ValueError("Decision models cannot enter dialog tier chains.")
    if any(model_id in decision_ids for model_id in task_models.values()):
        raise ValueError("Decision models cannot be ordinary task models.")
    task_providers = {
        "pre_routing": {"gpt"},
        "review": {"gpt"},
        "image_description": {"gemini"},
        "perception": {"gemini"},
        "intent_analysis": {"deepseek"},
        "auxiliary": {"deepseek"},
        "scoring": {"deepseek"},
        "context_compression": {"deepseek"},
        "nsfw": {"magmarouter", "openrouter", "grok"},
        "nsfw_rewrite": {"magmarouter"},
        "summary": {"deepseek"},
        "summary_merge": {"deepseek"},
        "relationship": {"claude"},
    }
    for task, model_id in task_models.items():
        model = by_id.get(model_id)
        if model is None:
            raise ValueError(f"Task model must reference a registered model: {task}.")
        allowed = task_providers.get(task)
        if allowed and model["provider"] not in allowed:
            raise ValueError(
                f"Task model provider mismatch: {task} requires {'/'.join(sorted(allowed))}."
            )
    return value


CONFIG = validate_config(json.loads((BASE / "model-config.json").read_text()))
ROUTE_CATALOG = {
    "claude": {"dragon", "openrouter", "official"},
    "gemini": {"codeyu", "dragon", "mumu", "rapidapi", "openrouter", "official"},
    "gpt": {"dragon", "openrouter", "official"},
    "grok": {"codeyu", "dragon", "openrouter", "official"},
    "deepseek": {"rapidapi", "official", "dragon", "fireworks_pro", "mumu", "openrouter"},
    "glm": {"official", "dragon", "openrouter"},
    "kimi": {"dragon", "official"},
    "qwen": {"official"},
    "magmarouter": {"official"},
    "openrouter": {"native", "decisions"},
}
for provider, policy in CONFIG["path_policies"].items():
    if provider == "openrouter":
        policy["order"] = ["native" if item == "official" else item for item in policy["order"]]
        policy["disabled"] = [
            "native" if item == "official" else item for item in policy["disabled"]
        ]
    allowed = ROUTE_CATALOG[provider]
    if (
        len(policy["order"]) != len(set(policy["order"]))
        or len(policy["disabled"]) != len(set(policy["disabled"]))
        or not set(policy["order"] + policy["disabled"]).issubset(allowed)
    ):
        raise ValueError("Invalid provider path settings.")


def apply_environment():
    # These names are strictly allowlisted by the schema; credentials cannot be set here.
    # Explicit public settings override legacy environment defaults. Missing names keep them.
    for name, value in CONFIG["environment"].items():
        os.environ[name] = value
    os.environ["RP_PROVIDER_PATH_POLICIES"] = json.dumps(
        CONFIG["path_policies"], separators=(",", ":")
    )
    for name, key in (
        ("EMBEDDING_MODEL", "model"),
        ("EMBEDDING_DIM", "dimensions"),
        ("EMBEDDING_MAX_INPUT_CHARS", "max_input_chars"),
    ):
        os.environ[name] = str(CONFIG["embedding"][key])
