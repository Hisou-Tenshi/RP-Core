# SPDX-License-Identifier: AGPL-3.0-only
"""Keep a shared window of up to 500 sanitized recent route attempts."""

from __future__ import annotations

import json
import os
from pathlib import Path
import re
import threading
import time

_LOCK = threading.Lock()
_HISTORY_LIMIT = 500
_PROVIDERS = {
    "claude",
    "gemini",
    "gpt",
    "grok",
    "deepseek",
    "glm",
    "kimi",
    "qwen",
    "magmarouter",
    "openrouter",
    "decision",
}
_ROUTES_BY_PROVIDER = {
    "claude": {"dragon", "openrouter", "official"},
    "gemini": {"codeyu", "dragon", "mumu", "openrouter", "official"},
    "gpt": {"dragon", "openrouter", "official"},
    "grok": {"codeyu", "dragon", "openrouter", "official"},
    "deepseek": {"official", "dragon", "fireworks_pro", "mumu", "openrouter"},
    "glm": {"official", "dragon", "openrouter"},
    "kimi": {"dragon", "official"},
    "qwen": {"official"},
    "magmarouter": {"official"},
    "openrouter": {"native", "decisions"},
}
_LEGACY_ROUTE_IDS = {
    "gemini": {"proxy1": "codeyu"},
}
_DECISION_DIMENSIONS = ("noul", "choice", "score")
_GPT_DECISION_MODEL_RE = re.compile(r"^gpt-[A-Za-z0-9._-]{1,60}$")


def decision_model_allowed(model: str) -> bool:
    slug = str(model or "").strip()
    configured = set()
    try:
        from config.models import DECISION_MODELS

        configured.update(DECISION_MODELS)
    except Exception:
        # The public runtime is also imported as ``rp_core.compat_runtime.src``
        # by local tests.  In that package form, the historical top-level
        # ``config`` import is unavailable, so read the same canonical catalog
        # directly instead of maintaining a second allowlist here.
        try:
            catalog = Path(__file__).resolve().parents[1] / "model-config.json"
            value = json.loads(catalog.read_text(encoding="utf-8"))
            configured.update(
                item["id"] for item in value.get("models", []) if item.get("decision")
            )
        except (OSError, ValueError, TypeError, KeyError):
            pass
    return slug in configured or bool(_GPT_DECISION_MODEL_RE.fullmatch(slug))


def route_id(provider: str, path: dict) -> str:
    explicit = path.get("route_id")
    allowed_routes = _ROUTES_BY_PROVIDER.get(provider, set())
    explicit = _LEGACY_ROUTE_IDS.get(provider, {}).get(explicit, explicit)
    if explicit in allowed_routes:
        return explicit
    name = str(path.get("name") or "").strip().lower()
    if provider == "openrouter" and (path.get("is_official") or name in ("official", "openrouter")):
        return "native"
    if (
        path.get("openrouter")
        or name == "openrouter"
        or "openrouter.ai" in str(path.get("base_url") or "")
    ):
        return "openrouter"
    if path.get("is_official") or name in ("official", "openai"):
        return "official"
    aliases = {
        "gemini": {
            "codeyu": "codeyu",
            "gemini proxy": "codeyu",
            "mumu": "mumu",
        },
        "grok": {
            "codeyu": "codeyu",
        },
        "deepseek": {
            "fireworks deepseek pro": "fireworks_pro",
            "mumu": "mumu",
        },
    }
    alias = aliases.get(provider, {}).get(name, "")
    return alias if alias in allowed_routes else ""


def _history_path() -> Path:
    data_root = Path(os.environ.get("RP_DATA_ROOT") or os.environ.get("RP_RUNTIME_ROOT") or ".")
    return data_root / "data" / "provider_call_history.json"


def _append_row(row: dict) -> None:
    target = _history_path()
    try:
        with _LOCK:
            target.parent.mkdir(parents=True, exist_ok=True)
            try:
                existing = json.loads(target.read_text(encoding="utf-8"))
            except FileNotFoundError:
                existing = []
            except (OSError, ValueError):
                existing = []
            if not isinstance(existing, list):
                existing = []
            existing.append(row)
            temporary = target.with_name(target.name + ".tmp")
            temporary.write_text(
                json.dumps(existing[-_HISTORY_LIMIT:], separators=(",", ":")) + "\n",
                encoding="utf-8",
            )
            temporary.replace(target)
    except OSError:
        return


def record_default(provider: str, *, success: bool) -> None:
    """Record a call that used the provider's own default (official) path."""
    record(provider, {"name": "official", "is_official": True}, success=success)


def record(provider: str, path: dict, *, success: bool) -> None:
    """Persist route metadata only; never store prompt, model output, host, or key."""
    provider = str(provider or "").lower()
    route = route_id(provider, path or {})
    if provider not in _PROVIDERS or route not in _ROUTES_BY_PROVIDER.get(provider, set()):
        return
    _append_row(
        {
            "ts": time.time(),
            "provider": provider,
            "route": route,
            "outcome": "success" if success else "failure",
        }
    )


def record_decision(
    model: str,
    *,
    success: bool,
    adopted: bool = False,
    dimensions: tuple[str, ...] | list[str] = (),
) -> None:
    """Persist one decision-model attempt (model slug + outcome + adoption)."""
    slug = str(model or "").strip()
    if not decision_model_allowed(slug):
        return
    dims = [dim for dim in _DECISION_DIMENSIONS if dim in {str(d) for d in (dimensions or ())}]
    _append_row(
        {
            "ts": time.time(),
            "provider": "decision",
            "route": slug,
            "outcome": "success" if success else "failure",
            "adopted": bool(success and adopted),
            "dimensions": dims if success else [],
        }
    )
