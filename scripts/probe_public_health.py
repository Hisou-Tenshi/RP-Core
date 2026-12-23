# SPDX-License-Identifier: AGPL-3.0-only
"""Probe using this Actions environment; publish only allowlisted status data.

Only the single bounded private provider-call counter file is sparse-checked out;
no conversation, prompt, model response or database is read. No model generation
endpoint is used, and raw probe bodies exist only in a temporary directory.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import subprocess
import sys
import tempfile
from datetime import UTC, datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CODE = ROOT / "src/rp_core/compat_runtime"
CALL_HISTORY_LIMIT = 500
VERDICTS = {
    "ok",
    "not_configured",
    "dns_fail",
    "tcp_fail",
    "tls_fail",
    "tls_cert_invalid",
    "tls_cert_expiring",
    "auth_denied",
    "blocked",
    "model_not_found",
    "model_method_unsupported",
    "rate_limited",
    "quota_exhausted",
    "key_budget_exhausted",
    "bad_request",
    "upstream_error",
    "timeout",
    "http_error",
    "probe_endpoint_unsupported",
    "probe_request_rejected",
    "invalid_probe_response",
    "empty_model_list",
    "incomplete_model_list",
    "unexpected_redirect",
    "unknown",
}


def number(value):
    return value if type(value) in (float, int) and 0 <= value < 1_000_000 else None


def status(item):
    verdict = item.get("verdict")
    return {
        "ok": item.get("ok") if type(item.get("ok")) is bool else None,
        "verdict": verdict if verdict in VERDICTS else "unknown",
        "severity": item.get("severity")
        if item.get("severity") in {"green", "red", "warn", "not_configured", "unknown"}
        else "unknown",
        "status": number(item.get("status")),
        "latency_ms": number(item.get("latency_ms")),
    }


def sanitize(raw, instance, run_id, config_bytes):
    catalog = json.loads(config_bytes)
    ids = {m["id"] for m in catalog["models"]} | {catalog["embedding"]["model"]}
    providers = {}
    for provider in (p["key"] for p in catalog["providers"]):
        source = raw.get("providers", {}).get(provider)
        if not isinstance(source, dict):
            continue
        paths = {}
        for name, item in source.get("paths", {}).items():
            # Names are public routing labels, not hostnames or arbitrary upstream text.
            if not re.fullmatch(r"[A-Za-z0-9 _()/.-]{1,80}", name):
                raise ValueError("Unexpected public path label.")
            route_id = str(item.get("route_id") or "").strip()
            if route_id and not re.fullmatch(r"[a-z0-9_]{1,32}", route_id):
                raise ValueError("Unexpected public route id.")
            display_name = str(item.get("display_name") or name).strip()
            if display_name and not re.fullmatch(r"[A-Za-z0-9 _()/.-]{1,80}", display_name):
                raise ValueError("Unexpected public path display name.")
            entry = {
                **status(item),
                "models_total": number(item.get("models_total")),
                "models_ok": number(item.get("models_ok")),
                "checks": {
                    key: status(value)
                    for key, value in (item.get("checks") or {}).items()
                    if key in {"network", "auth", "model", "account"} and isinstance(value, dict)
                },
                "models": {
                    key: {
                        **status(value),
                        "method": value["method"]
                        if value.get("method")
                        in {"models_list", "count_tokens", "model_detail", "none"}
                        else None,
                    }
                    for key, value in (item.get("models") or {}).items()
                    if key in ids and isinstance(value, dict)
                },
            }
            if route_id:
                entry["route_id"] = route_id
            if display_name:
                entry["display_name"] = display_name
            paths[name] = entry
        providers[provider] = {
            "enabled": any(p["ok"] for p in paths.values()),
            "models_total": number(source.get("models_total")),
            "models_ok": number(source.get("models_ok")),
            "paths": paths,
        }
    if not providers:
        raise ValueError("Empty probe result; do not replace the previous snapshot.")
    return {
        "schema": 4,
        "generated_at_utc": datetime.now(UTC).isoformat(timespec="seconds"),
        "deployment": "rp-core",
        "instance_id": instance,
        "credential_source": f"rp-core-actions:{instance}",
        "probe_method": "official_non_call",
        "run_id": run_id if re.fullmatch(r"[0-9]{1,20}", run_id) else None,
        "config_sha256": hashlib.sha256(config_bytes).hexdigest(),
        "providers": providers,
    }


DECISION_DIMENSIONS = ("noul", "choice", "score")


def _decision_route_allowed(route: str) -> bool:
    try:
        config = json.loads(
            (
                Path(__file__).resolve().parents[1] / "src/rp_core/compat_runtime/model-config.json"
            ).read_text()
        )
        registered = {model["id"] for model in config["models"] if model.get("decision")}
    except (OSError, ValueError, KeyError):
        registered = set()
    return route in registered or bool(re.fullmatch(r"gpt-[A-Za-z0-9._-]{1,60}", route))


def sanitize_call_history(path: Path | None) -> dict:
    """Aggregate the latest 500 allowed attempts across all providers."""
    allowed = {
        "claude": {"dragon", "openrouter", "official"},
        "gemini": {"mumu", "dragon", "codeyu", "official", "openrouter"},
        "gpt": {"dragon", "openrouter", "official"},
        "grok": {"dragon", "codeyu", "openrouter", "official"},
        "deepseek": {"mumu", "official", "dragon", "fireworks_pro", "openrouter"},
        "glm": {"official", "dragon", "openrouter"},
        "kimi": {"dragon", "official"},
        "qwen": {"official"},
        "magmarouter": {"official"},
        "openrouter": {"native", "decisions"},
    }
    try:
        rows = json.loads(path.read_text(encoding="utf-8")) if path and path.is_file() else []
    except (OSError, ValueError):
        rows = []
    if not isinstance(rows, list):
        rows = []
    legacy = {
        "gemini": {"proxy1": "codeyu"},
        "openrouter": {"official": "native"},
    }
    counts = {}
    accepted = 0
    # The runtime appends in recording order. Apply the same global limit to older files.
    for row in reversed(rows):
        if not isinstance(row, dict):
            continue
        provider, route, outcome = row.get("provider"), row.get("route"), row.get("outcome")
        if not isinstance(provider, str) or not isinstance(route, str):
            continue
        if outcome not in ("success", "failure"):
            continue
        if provider == "decision":
            if not _decision_route_allowed(route):
                continue
            stats = counts.setdefault("decision", {}).setdefault(
                route,
                {
                    "calls": 0,
                    "success": 0,
                    "failure": 0,
                    "dimensions": {
                        dim: {"success": 0, "adopted": 0} for dim in DECISION_DIMENSIONS
                    },
                },
            )
            stats["calls"] += 1
            stats[outcome] += 1
            if outcome == "success":
                dims = row.get("dimensions")
                dims = dims if isinstance(dims, list) else []
                adopted = row.get("adopted") is True
                for dim in DECISION_DIMENSIONS:
                    if dim in dims:
                        stats["dimensions"][dim]["success"] += 1
                        if adopted:
                            stats["dimensions"][dim]["adopted"] += 1
            accepted += 1
            if accepted == CALL_HISTORY_LIMIT:
                break
            continue
        route = legacy.get(provider, {}).get(route, route)
        if provider not in allowed or route not in allowed[provider]:
            continue
        stats = counts.setdefault(provider, {}).setdefault(
            route, {"calls": 0, "success": 0, "failure": 0}
        )
        stats["calls"] += 1
        stats[outcome] += 1
        accepted += 1
        if accepted == CALL_HISTORY_LIMIT:
            break
    return {
        "schema": 1,
        "generated_at_utc": datetime.now(UTC).isoformat(timespec="seconds"),
        "window": CALL_HISTORY_LIMIT,
        "sample_size": accepted,
        "providers": counts,
    }


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--instance", required=True)
    parser.add_argument("--call-history", type=Path)
    args = parser.parse_args()
    if not re.fullmatch(r"[a-z0-9][a-z0-9-]{0,39}", args.instance):
        raise SystemExit("Invalid public instance ID.")
    with tempfile.TemporaryDirectory(prefix="rp-public-probe-") as temp:
        tmp = Path(temp)
        card = tmp / "character.json"
        card.write_text(
            json.dumps({"id": "probe", "name": "Example", "instructions": "Synthetic probe only."})
        )
        env = {
            **os.environ,
            "RP_RUNTIME_ROOT": str(CODE),
            "RP_CHARACTER_PATH": str(card),
            "PYTHONPATH": str(CODE / "src"),
            "RP_EXTERNAL_PERSISTENCE": "1",
            "PROVIDER_HEALTH_ENABLED": "0",
            "PYTHONDONTWRITEBYTECODE": "1",
        }
        output = tmp / "raw.json"
        try:
            result = subprocess.run(
                [
                    sys.executable,
                    str(CODE / "scripts/probe_provider_paths.py"),
                    "--timeout",
                    "8",
                    "--providers",
                    "claude,gemini,deepseek,gpt,glm,kimi,magmarouter,openrouter,grok,qwen",
                    "--json",
                    str(output),
                ],
                env=env,
                cwd=CODE,
                capture_output=True,
                timeout=1200,
            )
        except subprocess.TimeoutExpired:
            raise SystemExit("Probe timed out; raw diagnostics were not published.") from None
        if result.returncode or not output.is_file():
            raise SystemExit("Probe failed; raw diagnostics were not published.")
        report = sanitize(
            json.loads(output.read_text()),
            args.instance,
            os.getenv("GITHUB_RUN_ID", ""),
            (CODE / "model-config.json").read_bytes(),
        )
    directory = ROOT / "health" / args.instance
    directory.mkdir(parents=True, exist_ok=True)
    history_path = directory / "history.json"
    history = json.loads(history_path.read_text()) if history_path.exists() else []
    sample = {key: report[key] for key in ("generated_at_utc", "config_sha256", "run_id")}
    sample["providers"] = {
        provider: {
            "paths": {
                name: {
                    **{
                        key: path[key]
                        for key in (
                            "ok",
                            "verdict",
                            "severity",
                            "latency_ms",
                            "models_total",
                            "models_ok",
                        )
                    },
                    **{key: path[key] for key in ("route_id", "display_name") if key in path},
                }
                for name, path in item["paths"].items()
            }
        }
        for provider, item in report["providers"].items()
    }
    history = [*history[-119:], sample]
    calls = sanitize_call_history(args.call_history)
    for path, value in (
        (directory / "latest.json", report),
        (history_path, history),
        (directory / "calls.json", calls),
    ):
        path.write_text(json.dumps(value, ensure_ascii=False, indent=2) + chr(10))
    print(
        json.dumps(
            {
                "published": True,
                "instance": args.instance,
                "paths": sum(len(p["paths"]) for p in report["providers"].values()),
                "chat_messages_sent": 0,
                "provider_keys_from": "RP-Core Actions",
            }
        )
    )


if __name__ == "__main__":
    main()
