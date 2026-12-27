# SPDX-License-Identifier: AGPL-3.0-only
from __future__ import annotations

import json
import os
import sys
import time
import unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SRC = os.path.join(ROOT, "src")
sys.path.insert(0, SRC)


os.environ.setdefault("GEMINI_API_KEY", "dummy-for-tests")
os.environ.setdefault("DEEPSEEK_API_KEY", "dummy-for-tests")

IMPORT_ERROR: Exception | None = None
try:
    import decision_models
    import grok_modules
    import provider_health
    import tenshi_config
    from llm_compat import LlmDeadlineExceeded, call_with_deadline
except Exception as e:
    IMPORT_ERROR = e


def _good_answers():
    return {
        "nsfw": {"type": "noul", "noul": 0.05, "confidence": 0.95},
        "low_mood_intervention": {"type": "noul", "noul": 0.05, "confidence": 0.95},
        "risk_flag": {"type": "noul", "noul": 0.05, "confidence": 0.95},
        "risk_kind": {"type": "choice", "choice": "none", "confidence": 0.95},
        "subtext": {"type": "score", "score": 2.0, "confidence": 0.9},
        "persona_pressure": {"type": "score", "score": 3.0, "confidence": 0.9},
        "narrative_span": {"type": "score", "score": 2.0, "confidence": 0.9},
        "staging_craft": {"type": "score", "score": 3.0, "confidence": 0.9},
        "tactical_logic": {"type": "score", "score": 0.0, "confidence": 0.9},
    }


@unittest.skipIf(IMPORT_ERROR is not None, f"依赖不可用：{IMPORT_ERROR}")
class CallWithDeadlineTest(unittest.TestCase):
    """1) 单次调用上限：到点即抛，异常不吞。"""

    def test_fast_call_returns_value(self):
        self.assertEqual(call_with_deadline(lambda: 42, timeout_sec=5.0, label="t"), 42)

    def test_slow_call_raises_deadline_exceeded(self):
        started = time.monotonic()
        with self.assertRaises(LlmDeadlineExceeded):
            call_with_deadline(lambda: time.sleep(1.5), timeout_sec=0.2, label="slow")

        self.assertLess(time.monotonic() - started, 1.0)

    def test_callee_exception_is_reraised_as_is(self):
        def _boom():
            raise ValueError("upstream 500")

        with self.assertRaises(ValueError):
            call_with_deadline(_boom, timeout_sec=5.0, label="boom")

    def test_non_positive_timeout_runs_inline(self):
        """timeout<=0 = 关闭兜底：同线程同步执行（不套 daemon 线程）。"""
        import threading

        seen: dict = {}

        def _record():
            seen["thread"] = threading.current_thread().name
            return "ok"

        self.assertEqual(call_with_deadline(_record, timeout_sec=0, label="inline"), "ok")
        self.assertEqual(seen["thread"], threading.current_thread().name)


@unittest.skipIf(IMPORT_ERROR is not None, f"依赖不可用：{IMPORT_ERROR}")
class PreDialogRoutingTimeoutTest(unittest.TestCase):
    """2/3/4) 前置决策链：单模型超时 → 切下一个；总预算兜底。"""

    QUERY = "今天晚饭吃什么好呢？"

    GOOD_ROUTING_JSON = json.dumps(
        {
            "nsfw": False,
            "low_mood_intervention": False,
            "subtext": 2,
            "persona_pressure": 3,
            "narrative_span": 2,
            "staging_craft": 3,
            "tactical_logic": 0,
            "risk_flag": False,
            "reason": "unit-test",
        }
    )

    def setUp(self):
        self._orig_key = tenshi_config.OPENROUTER_API_KEY
        self._orig_url = tenshi_config.OPENROUTER_BASE_URL
        self._orig_per = tenshi_config.PRE_ROUTING_PROVIDER_TIMEOUT_SEC
        self._orig_total = tenshi_config.PRE_ROUTING_TOTAL_TIMEOUT_SEC
        self._orig_min = tenshi_config.PRE_ROUTING_MIN_ATTEMPT_SEC
        tenshi_config.OPENROUTER_API_KEY = "fixture-openrouter"
        tenshi_config.OPENROUTER_BASE_URL = "https://openrouter.example/api/v1"
        self.calls: list[str] = []
        self.health = mock.patch.object(provider_health, "provider_enabled", return_value=True)
        self.health.start()

    def tearDown(self):
        self.health.stop()
        tenshi_config.OPENROUTER_API_KEY = self._orig_key
        tenshi_config.OPENROUTER_BASE_URL = self._orig_url
        tenshi_config.PRE_ROUTING_PROVIDER_TIMEOUT_SEC = self._orig_per
        tenshi_config.PRE_ROUTING_TOTAL_TIMEOUT_SEC = self._orig_total
        tenshi_config.PRE_ROUTING_MIN_ATTEMPT_SEC = self._orig_min

    def _patch_decision(self, *, hang_models=(), fail_models=(), hang_sec=0.8):
        def fake_decision(*, state, questions, model, timeout_sec=None):
            self.calls.append(model)
            if model in fail_models:
                raise RuntimeError(f"{model} upstream 500")
            if model in hang_models:
                time.sleep(hang_sec)
            return {"answers": _good_answers(), "model": model, "provider": "fixture"}

        return mock.patch.object(
            decision_models, "call_openrouter_decision", side_effect=fake_decision
        )

    def _patch_gpt(self, *, text=None, hang_sec=0.0):
        def fake_gpt(model_name, system_prompt, messages):
            self.calls.append("gpt")
            if hang_sec:
                time.sleep(hang_sec)
            return (text if text is not None else self.GOOD_ROUTING_JSON), ""

        return mock.patch.object(grok_modules, "call_gpt", side_effect=fake_gpt)

    def test_hung_first_model_falls_through_to_next_model(self):
        """pplx 卡住 → 到点放弃 → 用 Celeris 的结果。"""
        tenshi_config.PRE_ROUTING_PROVIDER_TIMEOUT_SEC = 0.2
        tenshi_config.PRE_ROUTING_TOTAL_TIMEOUT_SEC = 30.0
        with self._patch_decision(hang_models={"perplexity/pplx-decider-v1.3:free"}):
            started = time.monotonic()
            result = grok_modules.run_pre_dialog_routing(self.QUERY)
            elapsed = time.monotonic() - started

        self.assertEqual(
            self.calls[:2],
            ["perplexity/pplx-decider-v1.3:free", "celeris/celeris-1.1-decision"],
        )
        self.assertFalse(result["nsfw"])
        self.assertEqual(result["dialog_grade"]["tier"], "low")
        self.assertLess(elapsed, 0.7)

    def test_all_models_hung_stops_at_total_budget(self):
        """整条链都卡死：总预算用尽即停，回退安全默认（不会逐个等满）。"""
        tenshi_config.PRE_ROUTING_PROVIDER_TIMEOUT_SEC = 0.2
        tenshi_config.PRE_ROUTING_TOTAL_TIMEOUT_SEC = 0.5
        hang = {
            "perplexity/pplx-decider-v1.3:free",
            "celeris/celeris-1.1-decision",
            "google/gemini-decision-2",
        }
        with self._patch_decision(hang_models=hang, hang_sec=1.2), self._patch_gpt(hang_sec=1.2):
            started = time.monotonic()
            result = grok_modules.run_pre_dialog_routing(self.QUERY)
            elapsed = time.monotonic() - started

        self.assertFalse(result["nsfw"])
        self.assertEqual(result["dialog_grade"]["tier"], "medium")
        self.assertEqual(result["dialog_grade"]["reason"], "routing fallback")
        self.assertLess(elapsed, 1.0)
        self.assertLessEqual(len(self.calls), 4)

    def test_total_budget_clamps_the_per_model_timeout(self):
        """总预算比单模型上限还小时，用剩余预算当该模型上限。"""
        tenshi_config.PRE_ROUTING_PROVIDER_TIMEOUT_SEC = 10.0
        tenshi_config.PRE_ROUTING_TOTAL_TIMEOUT_SEC = 0.4
        tenshi_config.PRE_ROUTING_MIN_ATTEMPT_SEC = 0.1
        hang = {
            "perplexity/pplx-decider-v1.3:free",
            "celeris/celeris-1.1-decision",
            "google/gemini-decision-2",
        }
        with self._patch_decision(hang_models=hang, hang_sec=1.5), self._patch_gpt(hang_sec=1.5):
            started = time.monotonic()
            result = grok_modules.run_pre_dialog_routing(self.QUERY)
            elapsed = time.monotonic() - started

        self.assertEqual(self.calls, ["perplexity/pplx-decider-v1.3:free"])
        self.assertLess(elapsed, 1.0)
        self.assertEqual(result["dialog_grade"]["reason"], "routing fallback")

    def test_min_attempt_slice_disabled_restores_old_behaviour(self):
        """把最小可用片关掉（<=0）时，回到「只看剩余是否 <= 0」的老行为。"""
        tenshi_config.PRE_ROUTING_PROVIDER_TIMEOUT_SEC = 10.0
        tenshi_config.PRE_ROUTING_TOTAL_TIMEOUT_SEC = 0.4
        tenshi_config.PRE_ROUTING_MIN_ATTEMPT_SEC = 0.0
        hang = {
            "perplexity/pplx-decider-v1.3:free",
            "celeris/celeris-1.1-decision",
            "google/gemini-decision-2",
        }
        with self._patch_decision(hang_models=hang, hang_sec=1.5), self._patch_gpt(hang_sec=1.5):
            result = grok_modules.run_pre_dialog_routing(self.QUERY)

        self.assertGreaterEqual(len(self.calls), 1)
        self.assertEqual(self.calls[0], "perplexity/pplx-decider-v1.3:free")
        self.assertEqual(result["dialog_grade"]["reason"], "routing fallback")

    def test_fast_failure_within_budget_still_uses_next_provider(self):
        """链首快速报错（不是挂起）时，预算内继续用下一个模型。"""
        tenshi_config.PRE_ROUTING_PROVIDER_TIMEOUT_SEC = 10.0
        tenshi_config.PRE_ROUTING_TOTAL_TIMEOUT_SEC = 5.0
        with self._patch_decision(
            fail_models={"perplexity/pplx-decider-v1.3:free"}
        ):
            result = grok_modules.run_pre_dialog_routing(self.QUERY)

        self.assertEqual(
            self.calls[:2],
            ["perplexity/pplx-decider-v1.3:free", "celeris/celeris-1.1-decision"],
        )
        self.assertFalse(result["nsfw"])

    def test_config_defaults_are_exposed(self):
        self.assertGreater(tenshi_config.PRE_ROUTING_PROVIDER_TIMEOUT_SEC, 0)
        self.assertGreater(tenshi_config.PRE_ROUTING_TOTAL_TIMEOUT_SEC, 0)
        per, total = grok_modules._pre_routing_deadlines()
        self.assertEqual(per, float(tenshi_config.PRE_ROUTING_PROVIDER_TIMEOUT_SEC))
        self.assertEqual(total, float(tenshi_config.PRE_ROUTING_TOTAL_TIMEOUT_SEC))


if __name__ == "__main__":
    unittest.main(verbosity=2)
