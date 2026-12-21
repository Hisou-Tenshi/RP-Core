# SPDX-License-Identifier: AGPL-3.0-only
"""Regressions for first-text deadlines, provider idle budgets, path breakers and stream usage repair."""
from __future__ import annotations

import json
import threading
import time
from types import SimpleNamespace

import pytest

import llm_routing
import tenshi_reply as reply
from llm_routing import ProviderIdleBudget, ProviderIdleBudgetExceeded


class _HTTPError(Exception):
    def __init__(self, status_code: int, message: str = "synthetic"):
        super().__init__(message)
        self.status_code = status_code


def test_reply_timeout_defaults_are_45s_and_180s():
    assert reply.tenshi_config.REPLY_MODEL_CALL_TIMEOUT_SEC == 45.0
    assert reply.tenshi_config.REPLY_PROVIDER_IDLE_TIMEOUT_SEC == 180.0
    assert reply._provider_idle_limit_sec() == 180.0


def test_provider_idle_budget_counts_only_attempts_without_first_text():
    budget = ProviderIdleBudget(180.0)
    assert budget.active() and budget.remaining() == 180.0
    budget.record(120.0, False)
    assert budget.spent == 120.0 and not budget.exhausted()
    assert budget.remaining() == 60.0
    budget.record(60.0, False)
    assert budget.exhausted() and budget.remaining() == 0.0
    budget.record(999.0, True)
    assert budget.first_text_seen and not budget.active()
    assert budget.remaining() is None and not budget.exhausted()
    assert budget.spent == 180.0
    budget.record(500.0, False)
    assert budget.spent == 180.0


def test_provider_idle_budget_releases_on_first_text_even_before_limit():
    budget = ProviderIdleBudget(180.0)
    budget.record(50.0, True)
    assert budget.first_text_seen and not budget.active()
    assert budget.spent == 0.0 and not budget.exhausted()


def test_record_provider_idle_raises_only_when_exhausted_without_first_text():
    progress = threading.Event()
    budget = ProviderIdleBudget(1.0)
    with pytest.raises(ProviderIdleBudgetExceeded) as caught:
        reply._record_provider_idle(
            budget, "gemini", time.monotonic() - 2.0, progress
        )
    assert caught.value.provider == "gemini"
    assert caught.value.limit == 1.0
    assert caught.value.spent >= 1.0

    first_text_budget = ProviderIdleBudget(1.0)
    progress.set()
    reply._record_provider_idle(
        first_text_budget, "gemini", time.monotonic() - 2.0, progress
    )
    assert first_text_budget.first_text_seen
    assert first_text_budget.spent == 0.0

    text_budget = ProviderIdleBudget(1.0)
    reply._record_provider_idle(
        text_budget, "gemini", time.monotonic() - 2.0, None, got_text=True
    )
    assert text_budget.first_text_seen


def test_run_path_first_stops_provider_group_on_idle_budget_exceeded():
    calls = []

    def invoke(model_id, path):
        calls.append((model_id, path["name"]))
        raise ProviderIdleBudgetExceeded("gpt", 180.0, 180.0)

    with pytest.raises(ProviderIdleBudgetExceeded):
        llm_routing.run_path_first(
            ["m1", "m2"], [{"name": "Dragon"}, {"name": "Codeyu"}], invoke
        )
    assert calls == [("m1", "Dragon")]


def test_path_first_provider_with_exhausted_idle_budget_switches_provider(monkeypatch):
    budget = ProviderIdleBudget(180.0)
    budget.record(200.0, False)
    path = {"name": "Dragon", "api_key": "k", "base_url": "https://dragon.example"}
    monkeypatch.setattr(reply, "build_gpt_paths", lambda *a, **k: [path])
    monkeypatch.setattr(reply, "apply_provider_route_policy", lambda provider, paths: paths)
    monkeypatch.setattr(
        reply.provider_health, "filter_paths", lambda provider, paths, **k: paths
    )
    monkeypatch.setattr(reply.provider_health, "model_path_state", lambda *a, **k: None)
    called = []
    monkeypatch.setattr(reply, "call_gpt_with_tools_loop", lambda *a, **k: called.append(1))
    reply._reset_provider_breakers()
    with pytest.raises(ProviderIdleBudgetExceeded):
        reply._run_path_first_provider(
            "gpt", ["m1"], "sys", [], None, [], set(), idle_budget=budget
        )
    assert called == []


def _patch_gpt_plain_call(monkeypatch, paths, call_gpt):
    monkeypatch.setattr(reply, "build_gpt_paths", lambda *a, **k: paths)
    monkeypatch.setattr(
        reply.provider_health, "filter_paths", lambda provider, paths, **k: paths
    )
    monkeypatch.setattr(reply, "call_gpt", call_gpt)
    monkeypatch.setattr(reply.provider_call_stats, "record", lambda *a, **k: None)
    monkeypatch.setattr(reply, "_llm_deadline", lambda label, **k: None)
    monkeypatch.setattr(reply, "reply_deadline_remaining", lambda: None)
    monkeypatch.setattr(reply.tenshi_config, "REPLY_TYPING_TIMEOUT_SEC", 90.0)
    reply._reset_provider_breakers()


def test_path_breaker_skips_only_failed_path_not_whole_provider(monkeypatch):
    paths = [
        {"name": "Dragon", "api_key": "k1", "base_url": "https://dragon.example"},
        {"name": "Codeyu", "api_key": "k2", "base_url": "https://codeyu.example"},
    ]
    attempted = []

    def call_gpt(model_id, flat, messages, llm_path=None, **kwargs):
        attempted.append((model_id, llm_path["name"]))
        if llm_path["name"] == "Dragon":
            raise _HTTPError(400, "bad request")
        return ("ok", "", False)

    _patch_gpt_plain_call(monkeypatch, paths, call_gpt)
    text = reply._plain_text_call(
        "gpt", "gpt-6.2-sol", "sys", [{"role": "user", "content": "hi"}]
    )
    assert text == "ok"
    assert attempted == [("gpt-6.2-sol", "Dragon"), ("gpt-6.2-sol", "Codeyu")]
    assert reply._path_is_dead_this_round("gpt", "Dragon")
    assert not reply._path_is_dead_this_round("gpt", "Codeyu")
    assert not reply._provider_is_dead_this_round("gpt")


def test_non_breaker_error_allows_retry_and_next_model_restarts_from_first_path(monkeypatch):
    paths = [
        {"name": "Dragon", "api_key": "k1", "base_url": "https://dragon.example"},
        {"name": "Codeyu", "api_key": "k2", "base_url": "https://codeyu.example"},
    ]
    attempted = []

    def call_gpt(model_id, flat, messages, llm_path=None, **kwargs):
        attempted.append((model_id, llm_path["name"]))
        if llm_path["name"] == "Dragon":
            raise _HTTPError(503, "upstream unavailable")
        return ("ok", "", False)

    _patch_gpt_plain_call(monkeypatch, paths, call_gpt)
    assert (
        reply._plain_text_call(
            "gpt", "m1", "sys", [{"role": "user", "content": "hi"}]
        )
        == "ok"
    )
    assert attempted == [("m1", "Dragon"), ("m1", "Codeyu")]
    assert not reply._path_is_dead_this_round("gpt", "Dragon")

    attempted.clear()

    def next_model(model_id, flat, messages, llm_path=None, **kwargs):
        attempted.append((model_id, llm_path["name"]))
        return ("ok", "", False)

    monkeypatch.setattr(reply, "call_gpt", next_model)
    assert (
        reply._plain_text_call(
            "gpt", "m2", "sys", [{"role": "user", "content": "hi"}]
        )
        == "ok"
    )
    assert attempted == [("m2", "Dragon")]


def test_review_plain_call_does_not_split_timeout_across_paths(monkeypatch):
    paths = [
        {"name": name, "api_key": "k", "base_url": f"https://{name.lower()}.example"}
        for name in ("Dragon", "Codeyu", "OpenRouter", "Official")
    ]
    monkeypatch.setattr(reply, "build_gpt_paths", lambda *a, **k: paths)
    monkeypatch.setattr(
        reply.provider_health, "filter_paths", lambda provider, paths, **k: paths
    )
    monkeypatch.setattr(reply.provider_call_stats, "record", lambda *a, **k: None)
    monkeypatch.setattr(reply, "_llm_deadline", lambda label, **k: None)
    monkeypatch.setattr(reply, "reply_deadline_remaining", lambda: None)
    monkeypatch.setattr(reply.tenshi_config, "REPLY_TYPING_TIMEOUT_SEC", 150.0)
    monkeypatch.setattr(reply, "time", SimpleNamespace(monotonic=lambda: 0.0))
    captured = []

    def fake_deadline(fn, **kwargs):
        captured.append(kwargs["timeout_sec"])
        raise RuntimeError("synthetic")

    monkeypatch.setattr(reply, "call_with_deadline", fake_deadline)
    reply._reset_provider_breakers()
    with pytest.raises(RuntimeError):
        reply._plain_text_call(
            "gpt",
            "gpt-6.2-sol",
            "sys",
            [{"role": "user", "content": "hi"}],
            max_sec=120.0,
            split_paths=False,
        )
    assert captured == [120.0, 120.0, 120.0, 120.0]

    captured.clear()
    reply._reset_provider_breakers()
    with pytest.raises(RuntimeError):
        reply._plain_text_call(
            "gpt",
            "gpt-6.2-sol",
            "sys",
            [{"role": "user", "content": "hi"}],
            max_sec=120.0,
        )
    assert captured == [30.0, 40.0, 60.0, 120.0]


def test_review_prompt_requests_unsplit_path_timeout(monkeypatch):
    verdict = {
        "unsafe": False,
        "reason": "",
        "info_tickets": 0,
        "signature_tickets": 0,
        "ask_clusters": 0,
        "clusters_are_hook": False,
        "is_closing": False,
        "has_dangling_hook": False,
        "style_violations": [],
        "over_budget": False,
        "chases_unanswered": False,
        "notes": "ok",
        "martian": False,
        "martian_fix": "",
    }
    calls = []

    def fake_plain(*args, **kwargs):
        calls.append(kwargs)
        return json.dumps(verdict)

    monkeypatch.setattr(reply, "_plain_text_call", fake_plain)
    result = reply.review_outgoing_reply(
        user_query="synthetic", budget=None, reply_text="synthetic safe"
    )
    assert result["unsafe"] is False
    assert calls and calls[0]["split_paths"] is False


def test_claude_stream_guard_repairs_null_usage_for_dragon():
    pytest.importorskip("anthropic.types")
    from anthropic.lib.streaming._messages import accumulate_event
    from anthropic.types import (
        Message,
        MessageDeltaEvent,
        MessageDeltaUsage,
        MessageStartEvent,
        Usage,
    )

    def start_event(usage):
        message = Message.model_construct(
            id="msg_synthetic",
            type="message",
            role="assistant",
            model="claude-sonnet-5-5",
            content=[],
            stop_reason=None,
            stop_sequence=None,
            usage=usage,
        )
        return MessageStartEvent.model_construct(type="message_start", message=message)

    def delta_event():
        delta = SimpleNamespace(
            stop_reason="end_turn",
            stop_sequence=None,
            stop_details=None,
            container=None,
        )
        return MessageDeltaEvent.model_construct(
            type="message_delta", delta=delta, usage=None
        )

    stream = SimpleNamespace(
        _raw_stream=iter([start_event(None), delta_event()])
    )
    reply._sanitize_claude_stream_usage(stream)
    events = list(stream._raw_stream)
    assert isinstance(events[0].message.usage, Usage)
    assert isinstance(events[1].usage, MessageDeltaUsage)
    snapshot = accumulate_event(event=events[0], current_snapshot=None, json_bufs={})
    snapshot = accumulate_event(event=events[1], current_snapshot=snapshot, json_bufs={})
    assert snapshot.usage is not None
    assert snapshot.usage.output_tokens == 0

    stream_with_counts = SimpleNamespace(
        _raw_stream=iter(
            [
                start_event(Usage(input_tokens=3, output_tokens=7)),
                delta_event(),
            ]
        )
    )
    reply._sanitize_claude_stream_usage(stream_with_counts)
    counted = list(stream_with_counts._raw_stream)
    snapshot = accumulate_event(event=counted[0], current_snapshot=None, json_bufs={})
    snapshot = accumulate_event(event=counted[1], current_snapshot=snapshot, json_bufs={})
    assert snapshot.usage.output_tokens == 7
