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


def test_record_decision_and_sanitizer_publish_call_counts(tmp_path, monkeypatch):
    from rp_core.compat_runtime.src import provider_call_stats

    monkeypatch.setenv("RP_DATA_ROOT", str(tmp_path))
    provider_call_stats.record_decision("perplexity/pplx-decider-v1.3:free", success=True)
    provider_call_stats.record_decision("celeris/celeris-1.1-decision", success=True)
    provider_call_stats.record_decision("celeris/celeris-1.1-decision", success=False)
    provider_call_stats.record_decision("gpt-6.2-sol", success=True)
    provider_call_stats.record_decision("unknown/model", success=True)
    history = tmp_path / "data/provider_call_history.json"
    rows = json.loads(history.read_text())
    assert len(rows) == 4
    assert set(rows[0]) == {"ts", "provider", "route", "outcome"}
    assert rows[0]["provider"] == "decision"
    assert rows[0]["outcome"] == "success"
    assert "adopted" not in rows[0]
    assert "dimensions" not in rows[0]
    assert rows[2]["outcome"] == "failure"

    result = _probe().sanitize_call_history(history)
    decision = result["providers"]["decision"]
    pplx = decision["perplexity/pplx-decider-v1.3:free"]
    assert (pplx["calls"], pplx["success"], pplx["failure"]) == (1, 1, 0)
    assert "dimensions" not in pplx
    celeris = decision["celeris/celeris-1.1-decision"]
    assert (celeris["calls"], celeris["success"], celeris["failure"]) == (2, 1, 1)
    assert "dimensions" not in celeris
    gpt = decision["gpt-6.2-sol"]
    assert (gpt["calls"], gpt["success"], gpt["failure"]) == (1, 1, 0)
    assert "unknown/model" not in decision


def test_decision_calls_share_the_500_attempt_window(tmp_path):
    history = tmp_path / "history.json"
    rows = [
        {"provider": "gpt", "route": "official", "outcome": "success", "ts": index}
        for index in range(499)
    ]
    rows.extend(
        [
            {
                "provider": "decision",
                "route": "perplexity/pplx-decider-v1.3:free",
                "outcome": "failure",
                "ts": 499,
            },
            {
                "provider": "decision",
                "route": "celeris/celeris-1.1-decision",
                "outcome": "success",
                "ts": 500,
            },
            {"provider": "gemini", "route": "official", "outcome": "success", "ts": 501},
        ]
    )
    history.write_text(json.dumps(rows))

    result = _probe().sanitize_call_history(history)
    assert result["window"] == result["sample_size"] == 500
    assert result["providers"]["gpt"]["official"] == {
        "calls": 497,
        "success": 497,
        "failure": 0,
    }
    assert result["providers"]["gemini"]["official"] == {
        "calls": 1,
        "success": 1,
        "failure": 0,
    }
    decision = result["providers"]["decision"]
    assert decision["perplexity/pplx-decider-v1.3:free"] == {
        "calls": 1,
        "success": 0,
        "failure": 1,
    }
    assert decision["celeris/celeris-1.1-decision"] == {
        "calls": 1,
        "success": 1,
        "failure": 0,
    }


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
