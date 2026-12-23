# SPDX-License-Identifier: AGPL-3.0-only
from __future__ import annotations

import importlib.util
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def _probe():
    spec = importlib.util.spec_from_file_location(
        "decision_stats_probe", ROOT / "scripts/probe_public_health.py"
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_record_decision_and_sanitizer_publish_adoption_rates(tmp_path, monkeypatch):
    from rp_core.compat_runtime.src import provider_call_stats

    monkeypatch.setenv("RP_DATA_ROOT", str(tmp_path))
    provider_call_stats.record_decision(
        "perplexity/pplx-decider-v1.3:free",
        success=True,
        adopted=False,
        dimensions=("noul", "choice", "score"),
    )
    provider_call_stats.record_decision(
        "celeris/celeris-1.1-decision",
        success=True,
        adopted=True,
        dimensions=("noul", "choice", "score"),
    )
    provider_call_stats.record_decision(
        "celeris/celeris-1.1-decision",
        success=True,
        adopted=True,
        dimensions=("noul", "score"),
    )
    provider_call_stats.record_decision(
        "celeris/celeris-1.1-decision",
        success=False,
    )
    provider_call_stats.record_decision(
        "unknown/model",
        success=True,
        adopted=True,
        dimensions=("noul",),
    )
    history = tmp_path / "data/provider_call_history.json"
    rows = json.loads(history.read_text())
    assert len(rows) == 4
    assert rows[0]["provider"] == "decision"
    assert rows[0]["adopted"] is False
    assert rows[0]["dimensions"] == ["noul", "choice", "score"]
    assert rows[-1]["outcome"] == "failure"
    assert rows[-1]["dimensions"] == []

    result = _probe().sanitize_call_history(history)
    decision = result["providers"]["decision"]
    pplx = decision["perplexity/pplx-decider-v1.3:free"]
    assert (pplx["calls"], pplx["success"], pplx["failure"]) == (1, 1, 0)
    assert pplx["dimensions"] == {
        "noul": {"success": 1, "adopted": 0},
        "choice": {"success": 1, "adopted": 0},
        "score": {"success": 1, "adopted": 0},
    }
    celeris = decision["celeris/celeris-1.1-decision"]
    assert (celeris["calls"], celeris["success"], celeris["failure"]) == (3, 2, 1)
    assert celeris["dimensions"]["noul"] == {"success": 2, "adopted": 2}
    assert celeris["dimensions"]["choice"] == {"success": 1, "adopted": 1}
    assert celeris["dimensions"]["score"] == {"success": 2, "adopted": 2}
    assert "unknown/model" not in decision


def test_openrouter_native_and_decisions_call_routes_are_published(tmp_path, monkeypatch):
    from rp_core.compat_runtime.src import provider_call_stats

    monkeypatch.setenv("RP_DATA_ROOT", str(tmp_path))
    provider_call_stats.record(
        "openrouter",
        {"name": "OpenRouter Native", "route_id": "native", "is_official": True},
        success=True,
    )
    provider_call_stats.record(
        "openrouter",
        {"name": "OpenRouter Decisions", "route_id": "decisions"},
        success=False,
    )
    history = tmp_path / "data/provider_call_history.json"
    rows = json.loads(history.read_text())
    rows.append(
        {
            "ts": 0,
            "provider": "openrouter",
            "route": "official",
            "outcome": "success",
        }
    )
    history.write_text(json.dumps(rows))

    result = _probe().sanitize_call_history(history)
    native = result["providers"]["openrouter"]["native"]
    decisions = result["providers"]["openrouter"]["decisions"]
    assert (native["calls"], native["success"], native["failure"]) == (2, 2, 0)
    assert (decisions["calls"], decisions["success"], decisions["failure"]) == (1, 0, 1)
