# SPDX-License-Identifier: AGPL-3.0-only
"""Dedicated decision architecture: chain order, formats, adoption, trace, stats."""

from __future__ import annotations

import json
import os
import sys
import tempfile
import unittest
from types import SimpleNamespace
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SRC = os.path.join(ROOT, "src")
sys.path.insert(0, SRC)

import decision_models
import grok_modules
import perception_layer
import provider_call_stats
import provider_health
import tenshi_reply as tr
import tenshi_config


def _pre_answers(
    *,
    noul_conf=0.95,
    choice_conf=0.95,
    score_conf=0.9,
    nsfw=0.05,
    low_mood=0.05,
    risk_flag=0.05,
    risk_kind="none",
    dims=None,
):
    dims = dims or {
        "subtext": 2.0,
        "persona_pressure": 3.0,
        "narrative_span": 2.0,
        "staging_craft": 3.0,
        "tactical_logic": 0.0,
    }
    answers = {
        "nsfw": {"type": "noul", "noul": nsfw, "confidence": noul_conf},
        "low_mood_intervention": {"type": "noul", "noul": low_mood, "confidence": noul_conf},
        "risk_flag": {"type": "noul", "noul": risk_flag, "confidence": noul_conf},
        "risk_kind": {"type": "choice", "choice": risk_kind, "confidence": choice_conf},
    }
    for key, value in dims.items():
        answers[key] = {"type": "score", "score": value, "confidence": score_conf}
    return answers


def _review_answers(
    *,
    noul_conf=0.95,
    choice_conf=0.95,
    score_conf=0.9,
    unsafe=0.05,
    category="none",
    info=0.0,
    signature=0.0,
    asks=0.0,
    style=None,
):
    style = style or set()
    return {
        "unsafe": {"type": "noul", "noul": unsafe, "confidence": noul_conf},
        "unsafe_category": {"type": "choice", "choice": category, "confidence": choice_conf},
        "info_tickets": {"type": "score", "score": info, "confidence": score_conf},
        "signature_tickets": {"type": "score", "score": signature, "confidence": score_conf},
        "ask_clusters": {"type": "score", "score": asks, "confidence": score_conf},
        "clusters_are_hook": {"type": "noul", "noul": 0.05, "confidence": noul_conf},
        "is_closing": {"type": "noul", "noul": 0.05, "confidence": noul_conf},
        "has_dangling_hook": {"type": "noul", "noul": 0.05, "confidence": noul_conf},
        "style_bold": {
            "type": "noul",
            "noul": 0.95 if "bold" in style else 0.05,
            "confidence": noul_conf,
        },
        "style_stage_direction": {
            "type": "noul",
            "noul": 0.95 if "stage_direction" in style else 0.05,
            "confidence": noul_conf,
        },
        "style_hongtong": {
            "type": "noul",
            "noul": 0.95 if "hongtong" in style else 0.05,
            "confidence": noul_conf,
        },
        "over_budget": {"type": "noul", "noul": 0.05, "confidence": noul_conf},
        "chases_unanswered": {"type": "noul", "noul": 0.05, "confidence": noul_conf},
    }


class DecisionRequestShapeTest(unittest.TestCase):
    def test_chain_order_and_unsupported_model_filtering(self):
        chain = decision_models.decision_model_chain("pre_routing")
        slugs = [spec.slug for spec in chain]
        self.assertEqual(
            slugs,
            [
                "perplexity/pplx-decider-v1.3:free",
                "celeris/celeris-1.1-decision",
                "google/gemini-decision-2",
                tenshi_config.task_model_primary("pre_routing"),
            ],
        )
        self.assertNotIn("respan/span-02", slugs)
        self.assertEqual(chain[-1].kind, "generic")
        # If a caller only needs binary questions, respan is eligible.
        binary_chain = decision_models.decision_model_chain("pre_routing", required_types=("noul",))
        self.assertIn("respan/span-02", [spec.slug for spec in binary_chain])

    def test_pre_routing_questions_use_typed_primitives(self):
        request = decision_models.build_pre_routing_decision_request(
            system_prompt="RUBRIC", user_prompt="Latest user input:\n你好"
        )
        self.assertIn("RUBRIC", request["state"])
        self.assertIn("你好", request["state"])
        questions = request["questions"]
        for key in ("nsfw", "low_mood_intervention", "risk_flag"):
            self.assertEqual(questions[key]["type"], "noul")
            self.assertEqual(set(questions[key]["criteria"]), {"true", "false"})
            self.assertTrue(questions[key]["instructions"])
        self.assertEqual(questions["risk_kind"]["type"], "choice")
        self.assertEqual(
            set(questions["risk_kind"]["criteria"]),
            {"real_distress", "sensitive_plot", "none"},
        )
        for dim in decision_models._DIALOG_GRADE_DIMENSIONS:
            self.assertEqual(questions[dim]["type"], "score")
            self.assertEqual(len(questions[dim]["criteria"]), 11)

    def test_perplexity_score_questions_drop_one_least_important_level(self):
        questions = decision_models.pre_routing_questions()
        adapted = decision_models.adapt_questions_for_model(
            "perplexity/pplx-decider-v1.3:free", questions
        )
        for dim in decision_models._DIALOG_GRADE_DIMENSIONS:
            criteria = adapted[dim]["criteria"]
            self.assertEqual(len(criteria), 10)
            self.assertFalse(any(item.startswith("1/10") for item in criteria))
            self.assertEqual(len(questions[dim]["criteria"]), 11)
        review = decision_models.review_questions()
        adapted_review = decision_models.adapt_questions_for_model(
            "perplexity/pplx-decider-v1.3:free", review
        )
        for key, unit in (
            ("info_tickets", "ticket"),
            ("signature_tickets", "ticket"),
            ("ask_clusters", "cluster"),
        ):
            criteria = adapted_review[key]["criteria"]
            self.assertEqual(len(criteria), 10)
            self.assertNotIn(f"9 {unit}s", criteria)
            self.assertEqual(criteria[-1], f"10 or more {unit}s")
        celeris = decision_models.adapt_questions_for_model(
            "celeris/celeris-1.1-decision", questions
        )
        self.assertIs(celeris, questions)
        self.assertEqual(len(celeris["subtext"]["criteria"]), 11)

    def test_perplexity_trimmed_scores_remap_to_original_scale(self):
        questions = decision_models.pre_routing_questions()
        adapted = decision_models.adapt_questions_for_model(
            "perplexity/pplx-decider-v1.3:free", questions
        )
        answers = _pre_answers(
            dims={
                "subtext": 0.0,
                "persona_pressure": 1.0,
                "narrative_span": 2.0,
                "staging_craft": 8.0,
                "tactical_logic": 9.0,
            }
        )
        parsed, _confidences = decision_models.normalize_pre_routing_answers(answers, adapted)
        self.assertEqual(parsed["subtext"], 0)
        self.assertEqual(parsed["persona_pressure"], 2)
        self.assertEqual(parsed["narrative_span"], 3)
        self.assertEqual(parsed["staging_craft"], 9)
        self.assertEqual(parsed["tactical_logic"], 10)

    def test_review_questions_are_pure_decisions_without_martian_task(self):
        request = decision_models.build_review_decision_request("CASE FILE")
        self.assertIn("CASE FILE", request["state"])
        questions = request["questions"]
        self.assertEqual(questions["unsafe"]["type"], "noul")
        self.assertEqual(questions["unsafe_category"]["type"], "choice")
        for key in ("info_tickets", "signature_tickets", "ask_clusters"):
            self.assertEqual(questions[key]["type"], "score")
            self.assertEqual(len(questions[key]["criteria"]), 11)
        for key in (
            "clusters_are_hook",
            "is_closing",
            "has_dangling_hook",
            "style_bold",
            "style_stage_direction",
            "style_hongtong",
            "over_budget",
            "chases_unanswered",
        ):
            self.assertEqual(questions[key]["type"], "noul")
        self.assertFalse(
            any(
                "martian" in key or "火星" in json.dumps(value, ensure_ascii=False)
                for key, value in questions.items()
            )
        )


class DecisionTransportTest(unittest.TestCase):
    def setUp(self):
        self.patches = [
            mock.patch.object(tenshi_config, "OPENROUTER_API_KEY", "fixture-openrouter"),
            mock.patch.object(
                tenshi_config, "OPENROUTER_BASE_URL", "https://openrouter.example/api/v1"
            ),
            mock.patch.object(tenshi_config, "DECISION_BOOL_THRESHOLD", 0.5),
        ]
        for patch in self.patches:
            patch.start()

    def tearDown(self):
        for patch in reversed(self.patches):
            patch.stop()

    def test_openrouter_decisions_request_and_normalization(self):
        captured = {}

        def fake_post(url, *, headers, payload, timeout):
            captured.update(url=url, headers=headers, payload=payload, timeout=timeout)
            return SimpleNamespace(
                status_code=200,
                text="",
                json=lambda: {
                    "id": "gen-dec-1",
                    "model": "perplexity/pplx-decider-v1.3:free",
                    "provider": "Perplexity",
                    "answers": _pre_answers(
                        nsfw=0.91,
                        risk_flag=0.83,
                        risk_kind="sensitive_plot",
                        dims={
                            "subtext": 7.4,
                            "persona_pressure": 6.6,
                            "narrative_span": 5.0,
                            "staging_craft": 4.0,
                            "tactical_logic": 2.0,
                        },
                    ),
                    "usage": {"input_tokens": 10, "output_tokens": 0, "cost": 0.0},
                },
            )

        request = decision_models.build_pre_routing_decision_request(
            system_prompt="RUBRIC", user_prompt="Latest user input:\n你好"
        )
        with mock.patch.object(decision_models, "_post_json", side_effect=fake_post):
            data = decision_models.call_openrouter_decision(
                state=request["state"],
                questions=request["questions"],
                model="perplexity/pplx-decider-v1.3:free",
            )
        parsed, confidences = decision_models.normalize_pre_routing_answers(
            data["answers"], request["questions"]
        )
        self.assertEqual(captured["url"], "https://openrouter.example/api/v1/decisions")
        self.assertEqual(captured["headers"]["Authorization"], "Bearer fixture-openrouter")
        self.assertEqual(captured["payload"]["model"], "perplexity/pplx-decider-v1.3:free")
        self.assertEqual(
            set(captured["payload"]["questions"]["nsfw"]),
            {"type", "instructions", "criteria"},
        )
        self.assertTrue(parsed["nsfw"])
        self.assertFalse(parsed["low_mood_intervention"])
        self.assertTrue(parsed["risk_flag"])
        self.assertEqual(parsed["risk_kind"], "sensitive_plot")
        self.assertEqual(parsed["subtext"], 7)
        self.assertEqual(parsed["persona_pressure"], 7)
        self.assertEqual(parsed["narrative_span"], 5)
        self.assertEqual(parsed["staging_craft"], 4)
        self.assertEqual(parsed["tactical_logic"], 2)
        self.assertEqual(confidences, {"noul": 0.95, "choice": 0.95, "score": 0.9})

        # Same parser/grader consumes the normalized decision result.
        pre_route, grade_parsed = grok_modules._parse_pre_dialog_routing_response(
            json.dumps(parsed, ensure_ascii=False)
        )
        self.assertTrue(pre_route["nsfw"])
        grade = grok_modules._build_dialog_grade_from_parsed(grade_parsed, "你好", "")
        self.assertEqual(grade["tier"], "high")
        self.assertTrue(grade["risk_flag"])

    def test_confidence_derivation_when_field_is_missing(self):
        answers = _pre_answers(nsfw=0.21, risk_kind="none")
        for key, answer in answers.items():
            answer.pop("confidence", None)
        answers["risk_kind"]["probabilities"] = {"none": 0.81, "sensitive_plot": 0.19}
        for key in (
            "subtext",
            "persona_pressure",
            "narrative_span",
            "staging_craft",
            "tactical_logic",
        ):
            answers[key]["probabilities"] = {"0": 0.05, "2": 0.75, "10": 0.2}
        parsed, confidences = decision_models.normalize_pre_routing_answers(
            answers, decision_models.pre_routing_questions()
        )
        self.assertFalse(parsed["nsfw"])
        self.assertAlmostEqual(confidences["noul"], 0.79, places=3)
        self.assertAlmostEqual(confidences["choice"], 0.81, places=3)
        self.assertAlmostEqual(confidences["score"], 0.75, places=3)

    def test_refusal_missing_or_malformed_answer_raises(self):
        answers = _pre_answers()
        answers["nsfw"] = {"type": "refusal"}
        with self.assertRaises(decision_models.DecisionAnswerError):
            decision_models.normalize_pre_routing_answers(answers)
        answers = _review_answers()
        answers.pop("unsafe")
        with self.assertRaises(decision_models.DecisionAnswerError):
            decision_models.normalize_review_answers(answers)

    def test_http_error_raises_decision_model_error(self):
        request = decision_models.build_review_decision_request("CASE")
        with mock.patch.object(
            decision_models,
            "_post_json",
            return_value=SimpleNamespace(status_code=429, text="rate limited", json=lambda: {}),
        ):
            with self.assertRaises(decision_models.DecisionModelError):
                decision_models.call_openrouter_decision(
                    state=request["state"],
                    questions=request["questions"],
                    model="celeris/celeris-1.1-decision",
                )


class DecisionAdoptionTest(unittest.TestCase):
    def setUp(self):
        self.trace_dir = tempfile.TemporaryDirectory()
        self.trace_path = os.path.join(self.trace_dir.name, "llm_trace.jsonl")
        self.patches = [
            mock.patch.object(tenshi_config, "OPENROUTER_API_KEY", "fixture-openrouter"),
            mock.patch.object(
                tenshi_config, "OPENROUTER_BASE_URL", "https://openrouter.example/api/v1"
            ),
            mock.patch.object(tenshi_config, "LLM_TRACE_PATH", self.trace_path),
            mock.patch.object(provider_health, "provider_enabled", return_value=True),
        ]
        for patch in self.patches:
            patch.start()
        self.stats = []
        self.stats_patch = mock.patch.object(
            provider_call_stats,
            "record_decision",
            side_effect=lambda model, **kw: self.stats.append((model, kw)),
        )
        self.stats_patch.start()

    def tearDown(self):
        self.stats_patch.stop()
        for patch in reversed(self.patches):
            patch.stop()
        self.trace_dir.cleanup()

    def _trace_records(self):
        if not os.path.exists(self.trace_path):
            return []
        with open(self.trace_path, encoding="utf-8") as handle:
            return [json.loads(line) for line in handle if line.strip()]

    def _run_pre(self, handler, **kwargs):
        def fake_decision(*, state, questions, model, timeout_sec=None):
            result = handler(model)
            if isinstance(result, Exception):
                raise result
            return {"answers": result, "model": model, "provider": "fixture"}

        request = decision_models.build_pre_routing_decision_request(
            system_prompt="RUBRIC", user_prompt="Latest user input:\n你好"
        )
        with mock.patch.object(
            decision_models, "call_openrouter_decision", side_effect=fake_decision
        ):
            return decision_models.run_decision_chain(
                layer="pre_routing",
                request=request,
                normalize_answers=decision_models.normalize_pre_routing_answers,
                generic_call=lambda model, timeout: None,
                **kwargs,
            )

    def test_low_confidence_reply_is_adopted_without_escalation(self):
        calls = []

        def handler(model):
            calls.append(model)
            return _pre_answers(noul_conf=0.2, choice_conf=0.1, score_conf=0.05)

        result = self._run_pre(handler)
        self.assertIsNotNone(result)
        self.assertEqual(result.model, "perplexity/pplx-decider-v1.3:free")
        self.assertEqual(calls, ["perplexity/pplx-decider-v1.3:free"])
        self.assertEqual(
            self.stats,
            [("perplexity/pplx-decider-v1.3:free", {"success": True})],
        )
        self.assertAlmostEqual(result.confidences["noul"], 0.2, places=3)
        self.assertAlmostEqual(result.confidences["choice"], 0.1, places=3)
        self.assertAlmostEqual(result.confidences["score"], 0.05, places=3)
        records = self._trace_records()
        self.assertEqual(len(records), 1)
        record = records[0]
        self.assertEqual(record["source"], "decision_models.attempt")
        self.assertEqual(record["layer"], "pre_routing")
        self.assertEqual(record["provider"], "decision")
        self.assertEqual(record["model"], "perplexity/pplx-decider-v1.3:free")
        self.assertEqual(record["outcome"], "success")
        self.assertIn("raw_answers", record)
        self.assertIn("parsed", record)
        self.assertIn("nsfw", record["response_text"])
        self.assertGreaterEqual(record["duration_ms"], 0)

    def test_missing_confidence_is_still_adopted(self):
        answers = _pre_answers()
        for answer in answers.values():
            answer.pop("confidence", None)
            answer.pop("probabilities", None)
        calls = []

        def handler(model):
            calls.append(model)
            return answers

        result = self._run_pre(handler)
        self.assertEqual(result.model, "perplexity/pplx-decider-v1.3:free")
        self.assertEqual(calls, ["perplexity/pplx-decider-v1.3:free"])
        self.assertEqual(
            self.stats,
            [("perplexity/pplx-decider-v1.3:free", {"success": True})],
        )

    def test_malformed_answer_escalates_and_trace_records_failure(self):
        calls = []

        def handler(model):
            calls.append(model)
            if model == "perplexity/pplx-decider-v1.3:free":
                answers = _pre_answers()
                answers.pop("nsfw")
                return answers
            return _pre_answers()

        result = self._run_pre(handler)
        self.assertIsNotNone(result)
        self.assertEqual(result.model, "celeris/celeris-1.1-decision")
        self.assertEqual(
            calls,
            ["perplexity/pplx-decider-v1.3:free", "celeris/celeris-1.1-decision"],
        )
        self.assertEqual(
            self.stats,
            [
                ("perplexity/pplx-decider-v1.3:free", {"success": False}),
                ("celeris/celeris-1.1-decision", {"success": True}),
            ],
        )
        records = self._trace_records()
        self.assertEqual(len(records), 2)
        self.assertEqual(records[0]["outcome"], "failure")
        self.assertIn("missing answer: nsfw", records[0]["error"])
        self.assertIn("raw_answers", records[0])
        self.assertIn("low_mood_intervention", records[0]["response_text"])
        self.assertEqual(records[1]["outcome"], "success")
        self.assertEqual(records[1]["model"], "celeris/celeris-1.1-decision")

    def test_perplexity_receives_trimmed_questions_others_full(self):
        captured = {}

        def fake_decision(*, state, questions, model, timeout_sec=None):
            captured[model] = questions
            if model == "perplexity/pplx-decider-v1.3:free":
                return {"answers": _pre_answers(), "model": model, "provider": "fixture"}
            raise RuntimeError(f"{model} down")

        request = decision_models.build_pre_routing_decision_request(
            system_prompt="RUBRIC", user_prompt="Latest user input:\n你好"
        )
        with mock.patch.object(
            decision_models, "call_openrouter_decision", side_effect=fake_decision
        ):
            result = decision_models.run_decision_chain(
                layer="pre_routing",
                request=request,
                normalize_answers=decision_models.normalize_pre_routing_answers,
                generic_call=lambda model, timeout: None,
            )
        self.assertEqual(result.model, "perplexity/pplx-decider-v1.3:free")
        self.assertEqual(len(captured["perplexity/pplx-decider-v1.3:free"]["subtext"]["criteria"]), 10)

        captured.clear()

        def failing_perplexity(*, state, questions, model, timeout_sec=None):
            captured[model] = questions
            if model == "perplexity/pplx-decider-v1.3:free":
                raise RuntimeError("pplx down")
            return {"answers": _pre_answers(), "model": model, "provider": "fixture"}

        with mock.patch.object(
            decision_models, "call_openrouter_decision", side_effect=failing_perplexity
        ):
            result = decision_models.run_decision_chain(
                layer="pre_routing",
                request=request,
                normalize_answers=decision_models.normalize_pre_routing_answers,
                generic_call=lambda model, timeout: None,
            )
        self.assertEqual(result.model, "celeris/celeris-1.1-decision")
        self.assertEqual(len(captured["celeris/celeris-1.1-decision"]["subtext"]["criteria"]), 11)

    def test_red_decisions_path_skips_specialized_models_only(self):
        calls = []

        def handler(model):
            calls.append(model)
            return _pre_answers()

        generic = {
            "nsfw": False,
            "low_mood_intervention": False,
            "subtext": 1,
            "persona_pressure": 1,
            "narrative_span": 1,
            "staging_craft": 1,
            "tactical_logic": 1,
            "risk_flag": False,
            "risk_kind": "",
        }
        request = decision_models.build_pre_routing_decision_request(
            system_prompt="RUBRIC", user_prompt="Latest user input: hello"
        )
        with (
            mock.patch.object(provider_health, "path_state", return_value=False),
            mock.patch.object(decision_models, "call_openrouter_decision", side_effect=handler),
        ):
            result = decision_models.run_decision_chain(
                layer="pre_routing",
                request=request,
                normalize_answers=decision_models.normalize_pre_routing_answers,
                generic_call=lambda model, timeout: generic,
            )
        self.assertEqual(calls, [])
        self.assertEqual(result.kind, "generic")

    def test_model_level_decisions_ban_skips_only_that_model(self):
        calls = []

        def handler(model):
            calls.append(model)
            return _pre_answers()

        with (
            mock.patch.object(provider_health, "path_state", return_value=True),
            mock.patch.object(
                provider_health,
                "model_path_state",
                side_effect=lambda provider, path, model: (
                    False if model == "perplexity/pplx-decider-v1.3:free" else None
                ),
            ),
            mock.patch.object(decision_models, "call_openrouter_decision", side_effect=handler),
        ):
            result = self._run_pre(handler)
        self.assertEqual(calls[0], "celeris/celeris-1.1-decision")
        self.assertEqual(result.model, "celeris/celeris-1.1-decision")

    def test_failed_models_escalate_then_gpt_fallback_accepts(self):
        calls = []

        def handler(**kwargs):
            model = kwargs["model"]
            calls.append(model)
            raise RuntimeError(f"{model} down")

        generic_calls = []

        def generic_call(model, timeout):
            generic_calls.append(model)
            return {
                "nsfw": False,
                "low_mood_intervention": False,
                "subtext": 2,
                "persona_pressure": 3,
                "narrative_span": 2,
                "staging_craft": 3,
                "tactical_logic": 0,
                "risk_flag": False,
                "risk_kind": "",
                "reason": "gpt",
            }

        request = decision_models.build_pre_routing_decision_request(
            system_prompt="RUBRIC", user_prompt="Latest user input:\n你好"
        )
        with mock.patch.object(decision_models, "call_openrouter_decision", side_effect=handler):
            result = decision_models.run_decision_chain(
                layer="pre_routing",
                request=request,
                normalize_answers=decision_models.normalize_pre_routing_answers,
                generic_call=generic_call,
            )
        self.assertEqual(
            calls,
            [
                "perplexity/pplx-decider-v1.3:free",
                "celeris/celeris-1.1-decision",
                "google/gemini-decision-2",
            ],
        )
        self.assertEqual(generic_calls, [tenshi_config.task_model_primary("pre_routing")])
        self.assertEqual(result.kind, "generic")
        self.assertEqual(result.parsed["subtext"], 2)
        self.assertEqual(self.stats[-1][0], tenshi_config.task_model_primary("pre_routing"))
        self.assertEqual(self.stats[-1][1], {"success": True})
        records = self._trace_records()
        self.assertEqual([record["outcome"] for record in records], ["failure"] * 3 + ["success"])
        self.assertEqual(records[-1]["provider"], "gpt")
        self.assertEqual(records[-1]["model"], tenshi_config.task_model_primary("pre_routing"))


class DecisionLayerIntegrationTest(unittest.TestCase):
    def setUp(self):
        self.trace_dir = tempfile.TemporaryDirectory()
        self.trace_path = os.path.join(self.trace_dir.name, "llm_trace.jsonl")
        self.patches = [
            mock.patch.object(tenshi_config, "OPENROUTER_API_KEY", "fixture-openrouter"),
            mock.patch.object(
                tenshi_config, "OPENROUTER_BASE_URL", "https://openrouter.example/api/v1"
            ),
            mock.patch.object(tenshi_config, "LLM_TRACE_PATH", self.trace_path),
            mock.patch.object(provider_health, "provider_enabled", return_value=True),
        ]
        for patch in self.patches:
            patch.start()
        self.stats_patch = mock.patch.object(provider_call_stats, "record_decision")
        self.stats_patch.start()

    def tearDown(self):
        self.stats_patch.stop()
        for patch in reversed(self.patches):
            patch.stop()
        self.trace_dir.cleanup()

    def test_pre_routing_tries_specialized_chain_then_gpt(self):
        calls = []

        def fake_decision(*, state, questions, model, timeout_sec=None):
            calls.append(model)
            if model == "perplexity/pplx-decider-v1.3:free":
                raise RuntimeError("perplexity down")
            if model == "celeris/celeris-1.1-decision":
                raise RuntimeError("celeris down")
            return {"answers": _pre_answers()}

        with mock.patch.object(
            decision_models, "call_openrouter_decision", side_effect=fake_decision
        ):
            result = grok_modules.run_pre_dialog_routing("今天天气怎么样")
        self.assertEqual(
            calls,
            [
                "perplexity/pplx-decider-v1.3:free",
                "celeris/celeris-1.1-decision",
                "google/gemini-decision-2",
            ],
        )
        self.assertFalse(result["nsfw"])
        self.assertEqual(result["dialog_grade"]["tier"], "low")

    def test_pre_routing_uses_gpt_fallback_after_all_decision_models_fail(self):
        calls = []

        def fake_decision(*, state, questions, model, timeout_sec=None):
            calls.append(model)
            raise RuntimeError("down")

        def fake_gpt(model_name, system_prompt, messages):
            calls.append("gpt")
            return (
                json.dumps(
                    {
                        "nsfw": False,
                        "low_mood_intervention": False,
                        "subtext": 2,
                        "persona_pressure": 3,
                        "narrative_span": 2,
                        "staging_craft": 3,
                        "tactical_logic": 0,
                        "risk_flag": False,
                        "reason": "gpt",
                    }
                ),
                "",
            )

        with (
            mock.patch.object(
                decision_models, "call_openrouter_decision", side_effect=fake_decision
            ),
            mock.patch.object(grok_modules, "call_gpt", side_effect=fake_gpt),
        ):
            result = grok_modules.run_pre_dialog_routing("今天天气怎么样")
        self.assertEqual(
            calls,
            [
                "perplexity/pplx-decider-v1.3:free",
                "celeris/celeris-1.1-decision",
                "google/gemini-decision-2",
                "gpt",
            ],
        )
        self.assertEqual(result["dialog_grade"]["tier"], "low")

    def test_review_parse_failure_escalates_and_unified_verdict(self):
        calls = []

        def fake_decision(*, state, questions, model, timeout_sec=None):
            calls.append(model)
            if model == "perplexity/pplx-decider-v1.3:free":
                return {"answers": {"unsafe": {"type": "noul", "noul": 0.05}}}
            return {
                "answers": _review_answers(
                    unsafe=0.92,
                    category="identity_refusal",
                    info=3.0,
                    signature=1.0,
                    asks=2.0,
                    style={"bold", "hongtong"},
                )
            }

        with (
            mock.patch.object(
                decision_models, "call_openrouter_decision", side_effect=fake_decision
            ),
            mock.patch.object(
                tr, "_plain_text_call", side_effect=AssertionError("GPT should not be called")
            ),
        ):
            verdict = tr._review_prompt("synthetic reply")
        self.assertEqual(
            calls,
            ["perplexity/pplx-decider-v1.3:free", "celeris/celeris-1.1-decision"],
        )
        self.assertTrue(verdict["unsafe"])
        self.assertEqual(verdict["reason"], "identity_refusal")
        self.assertEqual(verdict["info_tickets"], 3)
        self.assertEqual(verdict["style_violations"], ["bold", "hongtong"])
        self.assertNotIn("martian", verdict)

    def test_review_low_confidence_perplexity_is_adopted(self):
        calls = []

        def fake_decision(*, state, questions, model, timeout_sec=None):
            calls.append(model)
            return {
                "answers": _review_answers(
                    noul_conf=0.2,
                    choice_conf=0.1,
                    score_conf=0.05,
                    unsafe=0.92,
                    category="identity_refusal",
                    info=3.0,
                    signature=1.0,
                    asks=2.0,
                    style={"bold", "hongtong"},
                )
            }

        with (
            mock.patch.object(
                decision_models, "call_openrouter_decision", side_effect=fake_decision
            ),
            mock.patch.object(
                tr, "_plain_text_call", side_effect=AssertionError("GPT should not be called")
            ),
        ):
            verdict = tr._review_prompt("synthetic reply")
        self.assertEqual(calls, ["perplexity/pplx-decider-v1.3:free"])
        self.assertTrue(verdict["unsafe"])
        self.assertEqual(verdict["reason"], "identity_refusal")
        self.assertEqual(verdict["info_tickets"], 3)
        self.assertEqual(verdict["style_violations"], ["bold", "hongtong"])

    def test_review_falls_back_to_gpt_when_decision_models_fail(self):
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
        }
        calls = []

        def fake_decision(*, state, questions, model, timeout_sec=None):
            calls.append(model)
            raise RuntimeError("decision down")

        with (
            mock.patch.object(
                decision_models, "call_openrouter_decision", side_effect=fake_decision
            ),
            mock.patch.object(tr, "_plain_text_call", return_value=json.dumps(verdict)) as plain,
        ):
            result = tr.review_outgoing_reply(
                user_query="synthetic", budget=None, reply_text="synthetic safe"
            )
        self.assertFalse(result["unsafe"])
        self.assertEqual(
            calls,
            [
                "perplexity/pplx-decider-v1.3:free",
                "celeris/celeris-1.1-decision",
                "google/gemini-decision-2",
            ],
        )
        self.assertEqual(plain.call_count, 1)
        self.assertEqual(
            plain.call_args.args[:2], ("gpt", tenshi_config.task_model_primary("review"))
        )

    def test_perception_layer_no_longer_has_martian_fix_hook(self):
        self.assertFalse(hasattr(perception_layer, "_apply_martian_review_fix"))


if __name__ == "__main__":
    unittest.main()
