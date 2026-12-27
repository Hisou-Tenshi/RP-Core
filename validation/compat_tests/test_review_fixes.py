# SPDX-License-Identifier: AGPL-3.0-only
"""Synthetic regression cases for the post-migration review findings."""
from __future__ import annotations

import asyncio
from concurrent.futures import Future, ThreadPoolExecutor
import json
import os
from pathlib import Path
import sys
import tempfile
import threading
import time
import unittest
from unittest import mock

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'src'))
from _rp_cancellation import CallCancelled, ensure_active
from llm_compat import LlmDeadlineExceeded, call_with_deadline
from rag_modules import TenshiRAG
import reply_streaming
import telegram_tenshi_logger as ttl
import tenshi_reply as tr
from tenshi_tool_exec import ToolLoopState, execute_tenshi_tool


class ReviewRegressions(unittest.TestCase):
    def test_logger_lock_failure_is_retryable_not_success(self):
        with tempfile.TemporaryDirectory() as temporary:
            with mock.patch.object(ttl, 'Bot'), \
                 mock.patch.object(ttl.tenshi_config, 'ADMIN_ID', 1), \
                 mock.patch.object(ttl, 'LOG_FILE', str(Path(temporary) / 'log.json')), \
                 mock.patch.object(ttl, 'FileLock', side_effect=TimeoutError('synthetic lock timeout')):
                result = asyncio.run(ttl.process_single_message('synthetic', 1, 1, 1))
        self.assertEqual(result, 'retryable_failure')

    def test_quarantined_turn_is_not_implicitly_retried(self):
        from tenshi_utils import select_unreplied_run
        history = [
            {"msg_id": "new", "user_query": "synthetic new turn"},
            {"msg_id": "unknown", "rp_delivery_quarantined": True},
            {"msg_id": "old", "user_query": "synthetic old turn"},
        ]
        self.assertEqual([item["msg_id"] for item in select_unreplied_run(history)], ["new"])

    def test_typing_indicator_network_error_does_not_fail_delivered_turn(self):
        with tempfile.TemporaryDirectory() as temporary:
            log = Path(temporary) / 'chat.json'
            bot = mock.Mock()
            bot.send_chat_action = mock.AsyncMock(side_effect=RuntimeError('synthetic network error'))
            process = mock.Mock()
            process.returncode = 0
            process.wait = mock.AsyncMock(return_value=0)

            async def start_reply(*_args, **_kwargs):
                # Let the typing task run (and hit its synthetic network error)
                # before the reply subprocess finishes.
                await asyncio.sleep(0.05)
                data = json.loads(log.read_text())
                entry = data[0]['chat_history'][0]
                entry.update({
                    'bot_answer': 'synthetic reply',
                    'replied_flag': True,
                    'delivery_status': 'sent',
                })
                log.write_text(json.dumps(data, ensure_ascii=False, indent=2))
                return process

            with mock.patch.object(ttl, 'Bot', return_value=bot), \
                 mock.patch.object(ttl.tenshi_config, 'ADMIN_ID', 1), \
                 mock.patch.object(ttl, 'LOG_FILE', str(log)), \
                 mock.patch.object(ttl, 'LOCK_FILE', str(Path(temporary) / 'chat.lock')), \
                 mock.patch.object(ttl, '_stream_subprocess_output', mock.AsyncMock()), \
                 mock.patch.object(ttl, '_notify_reply_failure', mock.AsyncMock()), \
                 mock.patch.object(ttl.asyncio, 'create_subprocess_exec', side_effect=start_reply):
                result = asyncio.run(
                    ttl.process_single_message('synthetic', 1, 1, 42, timestamp=100)
                )
        self.assertEqual(result, 'sent')
        bot.send_chat_action.assert_awaited()

    def test_typing_indicator_loop_swallows_network_errors(self):
        bot = mock.Mock()
        bot.send_chat_action = mock.AsyncMock(side_effect=RuntimeError('synthetic network error'))
        asyncio.run(ttl._typing_indicator_loop(bot, 1, interval_sec=0.01))
        bot.send_chat_action.assert_awaited_once()

    def test_runtime_result_is_atomic_private_data(self):
        with tempfile.TemporaryDirectory() as temporary:
            result = Path(temporary) / 'outcome.json'
            with mock.patch.dict(os.environ, {'RP_RESULT_PATH': str(result)}):
                ttl._write_runtime_result('no_send')
            self.assertEqual(json.loads(result.read_text()), {'status': 'no_send'})
            self.assertFalse(result.with_suffix('.json.tmp').exists())

    def test_evaluation_never_enters_tool_chain(self):
        for provider in ('claude', 'gpt', 'gemini', 'grok', 'glm', 'deepseek'):
            with self.subTest(provider=provider), \
                 mock.patch.object(tr, '_plain_text_call', return_value='synthetic') as plain, \
                 mock.patch.object(tr, '_run_path_first_provider') as tool_path, \
                 mock.patch.object(tr, '_run_claude_model_chain') as claude:
                result = tr.call_dialog_model_once(
                    provider=provider, model_id='synthetic', system_prompt='sys',
                    flat_system_prompt='sys', messages_payload=[],
                    filtered_claude_tools=[{'name': 'note_patch'}],
                )
                self.assertEqual(result, 'synthetic')
                plain.assert_called_once()
                tool_path.assert_not_called()
                claude.assert_not_called()

    def test_evaluation_executor_rejects_writes_even_if_adapter_is_faulty(self):
        write = mock.Mock()
        def incorrect_adapter(*args, **kwargs):
            return execute_tenshi_tool(
                'note_patch', {}, ToolLoopState(), search_memory_fn=mock.Mock(),
                search_web_fn=mock.Mock(), read_config_file_fn=mock.Mock(),
                read_note_fn=mock.Mock(), note_patch_fn=write,
                schedule_perception_fn=mock.Mock(),
            )
        with mock.patch.object(tr, '_plain_text_call', side_effect=incorrect_adapter):
            result = tr.call_dialog_model_once(
                provider='claude', model_id='synthetic', system_prompt='sys',
                flat_system_prompt='sys', messages_payload=[],
            )
        self.assertEqual(result, '')
        write.assert_not_called()

    def test_no_tool_graded_rewrite_uses_plain_adapter(self):
        with mock.patch.object(tr, '_build_dialog_model_chain', return_value=['synthetic']), \
             mock.patch.object(tr, '_provider_from_model_id', return_value='gpt'), \
             mock.patch.object(tr, '_plain_text_call', return_value='rewritten') as plain, \
             mock.patch.object(tr, '_run_path_first_provider') as tool_path:
            result = tr.invoke_dialog_model_chain(
                system_prompt='sys', messages_payload=[], tools_enabled=False,
            )
        self.assertEqual(result, ('rewritten', '', False))
        plain.assert_called_once()
        tool_path.assert_not_called()

    def test_completed_wave_results_survive_expired_budget(self):
        futures = []
        values = [{'nsfw': False}, {'intent': 'memory'}]
        for value in values:
            future = Future()
            future.set_result(value)
            futures.append(future)
        # Clock expires just before collection; all completed results remain usable.
        clock = iter([0, 1, 2, 3, 4, 5, 6, 7])
        with mock.patch.object(tr, '_submit_bounded', side_effect=futures), \
             mock.patch.object(tr.time, 'monotonic', side_effect=lambda: next(clock, 100)), \
             mock.patch.object(tr.tenshi_config, 'REPLY_WAVE1_TIMEOUT_SEC', 0.1), \
             mock.patch.object(tr, '_degrade_future', side_effect=lambda n, f, d, t: f.result()):
            result = tr._pre_reply_wave1('synthetic', '')
        self.assertEqual(result['speculative_intent'], {'intent': 'memory'})
        self.assertTrue(result['intent_attempted'])
        self.assertEqual(result['routing'], {'nsfw': False})

    def test_grok_uses_its_own_paths_without_shared_slot(self):
        path = {'name': 'Dragon', 'api_key': 'synthetic', 'base_url': 'https://example.invalid'}
        with mock.patch.object(tr, 'build_grok_paths', return_value=[path]) as build, \
             mock.patch.object(tr.provider_health, 'filter_paths', side_effect=lambda p, paths, **k: paths), \
             mock.patch.object(tr.provider_health, 'model_path_state', return_value=None), \
             mock.patch.object(tr, 'call_grok_with_tools_loop', return_value=('synthetic', '', False)) as loop, \
             mock.patch.object(tr, 'call_magmarouter_with_tools_loop') as magma:
            result = tr._run_path_first_provider('grok', ['grok-synthetic'], 'sys', [], None, [], set())
        self.assertEqual(result, ('synthetic', '', False))
        self.assertEqual(result.provider, 'grok')
        self.assertEqual(result.model_id, 'grok-synthetic')
        build.assert_called_once()
        loop.assert_called_once()
        magma.assert_not_called()

    def test_run_path_first_rotates_all_paths_per_model_before_next_model(self):
        from llm_routing import run_path_first
        calls = []

        def invoke(model_id, path):
            calls.append((model_id, path['name']))
            raise RuntimeError('synthetic failure')

        with self.assertRaises(RuntimeError):
            run_path_first(
                ['m1', 'm2'],
                [{'name': 'A'}, {'name': 'B'}],
                invoke,
                sleep_fn=lambda _s: None,
            )
        self.assertEqual(
            calls,
            [('m1', 'A'), ('m1', 'B'), ('m2', 'A'), ('m2', 'B')],
        )

    def test_actual_fallback_model_is_preserved_for_evaluation(self):
        path = {"name": "Synthetic", "api_key": "synthetic", "base_url": "https://example.invalid"}
        def route(models, paths, invoke, **kwargs):
            return invoke(models[1], paths[0])
        with mock.patch.object(tr, 'build_gpt_paths', return_value=[path]), \
             mock.patch.object(tr.provider_health, 'filter_paths', side_effect=lambda p, paths, **k: paths), \
             mock.patch.object(tr.provider_health, 'model_path_state', return_value=None), \
             mock.patch.object(tr, 'run_path_first', side_effect=route), \
             mock.patch.object(tr, '_bounded_call', return_value=('synthetic', '', False)):
            result = tr._run_path_first_provider('gpt', ['failed', 'winner'], 'sys', [], None, [], set())
        self.assertEqual(result.model_id, 'winner')
        self.assertEqual(result.provider, 'gpt')
        self.assertEqual(result, ('synthetic', '', False))

    def test_timed_out_worker_cannot_publish_or_write_after_returning(self):
        release, ended = threading.Event(), threading.Event()
        published = []
        def worker():
            try:
                release.wait(1)
                execute_tenshi_tool(
                    'note_patch', {}, ToolLoopState(), search_memory_fn=mock.Mock(),
                    search_web_fn=mock.Mock(), read_config_file_fn=mock.Mock(),
                    read_note_fn=mock.Mock(),
                    note_patch_fn=lambda **kwargs: published.append('late write'),
                    schedule_perception_fn=mock.Mock(),
                )
            finally:
                ended.set()
        with self.assertRaises(LlmDeadlineExceeded):
            call_with_deadline(worker, timeout_sec=0.02)
        release.set()
        self.assertTrue(ended.wait(1))
        self.assertEqual(published, [])

    def test_nested_deadline_keeps_parent_cancelled(self):
        ended = threading.Event()
        published = []
        def inner():
            time.sleep(0.06)
            try:
                ensure_active()
                published.append('wrong')
            finally:
                ended.set()
        with self.assertRaises(LlmDeadlineExceeded):
            call_with_deadline(
                lambda: call_with_deadline(inner, timeout_sec=1), timeout_sec=0.02,
            )
        self.assertTrue(ended.wait(1))
        self.assertEqual(published, [])

    def rag(self, client):
        rag = TenshiRAG.__new__(TenshiRAG)
        rag.client = client
        rag.embedding_dim = 2
        rag.embedding_model = 'synthetic'
        rag.embedding_cache = {}
        rag.memory_manager = None
        rag.cache_modified = False
        return rag

    def test_embedding_singleflight_shares_four_concurrent_requests(self):
        started, release = threading.Event(), threading.Event()
        def embed(*args, **kwargs):
            started.set()
            release.wait(1)
            return [1, 2]
        client = mock.Mock(embed=mock.Mock(side_effect=embed))
        rag = self.rag(client)
        with ThreadPoolExecutor(max_workers=4) as executor:
            futures = [executor.submit(rag.get_embedding, 'same', 'query') for _ in range(4)]
            self.assertTrue(started.wait(1))
            time.sleep(0.03)
            release.set()
            values = [future.result() for future in futures]
        self.assertEqual(client.embed.call_count, 1)
        for value in values:
            np.testing.assert_array_equal(value, [1, 2])

    def test_embedding_batches_deduplicate_preserve_order_and_purpose(self):
        client = mock.Mock()
        client.embed_batch.return_value = [[1, 2], [3, 4]]
        client.embed.return_value = [9, 8]
        rag = self.rag(client)
        values = rag.get_embeddings(['a', 'a', '', 'b'])
        client.embed_batch.assert_called_once_with(['a', 'b'], purpose='document')
        np.testing.assert_array_equal(values, [[1, 2], [1, 2], [0, 0], [3, 4]])
        np.testing.assert_array_equal(rag.get_embedding('a', 'query'), [9, 8])
        client.embed.assert_called_once()

    def test_failed_embedding_not_cached_and_waiter_unblocked(self):
        client = mock.Mock(embed=mock.Mock(side_effect=ValueError('synthetic')))
        rag = self.rag(client)
        np.testing.assert_array_equal(rag.get_embedding('a'), [0, 0])
        np.testing.assert_array_equal(rag.get_embedding('a'), [0, 0])
        self.assertEqual(client.embed.call_count, 2)
        self.assertEqual(rag.embedding_cache, {})
        self.assertEqual(rag._embedding_inflight, {})

    def test_summary_shares_one_memory_manager(self):
        import log_update
        manager = object()
        with mock.patch.object(log_update, '_rag', None), \
             mock.patch.object(log_update, '_mem_mgr', manager), \
             mock.patch.object(log_update, 'TenshiRAG') as constructor:
            log_update.ensure_rag()
        constructor.assert_called_once_with(memory_manager=manager)

    def test_final_delivery_failure_does_not_report_sent(self):
        streamer = reply_streaming.TelegramStreamer('synthetic', 1)
        streamer.is_active = True
        with mock.patch.object(streamer, '_send_edit'), \
             mock.patch.object(streamer, '_send_followup', return_value=None):
            streamer.finalize_with_text('synthetic')
        self.assertEqual(streamer.delivery_status, 'delivery_unknown')

    def test_partial_bubble_failure_does_not_report_sent(self):
        streamer = reply_streaming.TelegramStreamer('synthetic', 1)
        streamer.is_active = True
        streamer.message_id = 1
        streamer.last_sent_text = 'first'
        with mock.patch.object(streamer, '_send_edit'), \
             mock.patch.object(streamer, '_send_followup', return_value=None), \
             mock.patch.object(reply_streaming, '_followup_delay_sec', return_value=0):
            streamer.finalize_with_text('first<br>second')
        self.assertEqual(streamer.delivery_status, 'delivery_unknown')

    def test_unsafe_response_classifier_covers_the_recent_failure_shapes(self):
        from reply_two_stage import unsafe_response_reason

        cases = {
            "If you want to talk about something I can actually be useful for, I'm here.": "assistant_redirect",
            "错误429重试\u200d\u2060": "upstream_error",
            "HTTP 503: upstream unavailable": "upstream_error",
            "I cannot role-play as that character.": "provider_refusal",
            "The user's message needs a final version:": "internal_reasoning",
        }
        for response, reason in cases.items():
            with self.subTest(reason=reason):
                self.assertEqual(unsafe_response_reason(response), reason)
        self.assertIsNone(unsafe_response_reason("过来，被子裹紧，今天先睡。"))

    def test_gpt_lite_scoring_and_safety_review_is_one_fail_closed_call(self):
        verdict = {
            "unsafe": False,
            "reason": "",
            "info_tickets": 1,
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
        with mock.patch.object(tr, "_plain_text_call", return_value=json.dumps(verdict)) as call:
            result = tr.review_outgoing_reply(
                user_query="synthetic", budget=None, reply_text="synthetic safe"
            )
        self.assertFalse(result["unsafe"])
        self.assertEqual(call.call_count, 1)
        first_gpt_lite = next(
            spec.id for spec in tr.tenshi_config.MODELS
            if spec.provider == "gpt" and spec.tier == "lite"
        )
        self.assertEqual(call.call_args.args[:2], ("gpt", first_gpt_lite))
        self.assertIn("安全后审查", call.call_args.args[3][0]["content"])

    def test_incomplete_gpt_lite_review_is_rejected(self):
        with mock.patch.object(tr, "_plain_text_call", return_value='{"unsafe": false}'):
            with self.assertRaises(tr.reply_two_stage.UnsafeResponseError):
                tr.review_outgoing_reply(
                    user_query="synthetic", budget=None, reply_text="synthetic"
                )

    def test_review_prompt_no_longer_asks_for_martian_detection_or_fix(self):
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
            "martian": True,
            "martian_fix": "legacy field must be ignored",
        }
        with mock.patch.object(tr, "_plain_text_call", return_value=json.dumps(verdict)) as call:
            result = tr.review_outgoing_reply(
                user_query="synthetic", budget=None, reply_text="呜哇？莋脕沒擦干 旳那奌氺分"
            )
        self.assertNotIn("martian", result)
        self.assertNotIn("martian_fix", result)
        self.assertEqual(call.call_args.kwargs["reasoning_effort"], "xhigh")
        prompt = call.call_args.args[3][0]["content"]
        self.assertNotIn("martian_fix", prompt)
        self.assertNotIn("火星文", prompt)
        self.assertIn("安全后审查", prompt)

    def test_review_prefers_decision_model_over_gpt(self):
        import decision_models

        answers = {
            "unsafe": {"type": "noul", "noul": 0.05, "confidence": 0.95},
            "unsafe_category": {"type": "choice", "choice": "none", "confidence": 0.95},
            "info_tickets": {"type": "score", "score": 0.0, "confidence": 0.9},
            "signature_tickets": {"type": "score", "score": 0.0, "confidence": 0.9},
            "ask_clusters": {"type": "score", "score": 0.0, "confidence": 0.9},
            "clusters_are_hook": {"type": "noul", "noul": 0.05, "confidence": 0.95},
            "is_closing": {"type": "noul", "noul": 0.05, "confidence": 0.95},
            "has_dangling_hook": {"type": "noul", "noul": 0.05, "confidence": 0.95},
            "style_bold": {"type": "noul", "noul": 0.05, "confidence": 0.95},
            "style_stage_direction": {"type": "noul", "noul": 0.05, "confidence": 0.95},
            "style_hongtong": {"type": "noul", "noul": 0.05, "confidence": 0.95},
            "over_budget": {"type": "noul", "noul": 0.05, "confidence": 0.95},
            "chases_unanswered": {"type": "noul", "noul": 0.05, "confidence": 0.95},
        }
        orig_key = tr.tenshi_config.OPENROUTER_API_KEY
        orig_url = tr.tenshi_config.OPENROUTER_BASE_URL
        tr.tenshi_config.OPENROUTER_API_KEY = "fixture-openrouter"
        tr.tenshi_config.OPENROUTER_BASE_URL = "https://openrouter.example/api/v1"
        try:
            with mock.patch.object(
                tr, "_plain_text_call", side_effect=RuntimeError("gpt down")
            ) as plain, mock.patch.object(
                decision_models,
                "call_openrouter_decision",
                return_value={"answers": answers, "model": "fixture"},
            ) as decision:
                result = tr.review_outgoing_reply(
                    user_query="synthetic", budget=None, reply_text="synthetic safe"
                )
        finally:
            tr.tenshi_config.OPENROUTER_API_KEY = orig_key
            tr.tenshi_config.OPENROUTER_BASE_URL = orig_url
        self.assertFalse(result["unsafe"])
        self.assertEqual(plain.call_count, 0)
        self.assertGreaterEqual(decision.call_count, 1)

    def test_review_rejects_when_decision_models_and_gpt_fallback_all_fail(self):
        import decision_models

        orig_key = tr.tenshi_config.OPENROUTER_API_KEY
        orig_url = tr.tenshi_config.OPENROUTER_BASE_URL
        tr.tenshi_config.OPENROUTER_API_KEY = "fixture-openrouter"
        tr.tenshi_config.OPENROUTER_BASE_URL = "https://openrouter.example/api/v1"
        try:
            with mock.patch.object(
                tr, "_plain_text_call", return_value="not json"
            ) as plain, mock.patch.object(
                decision_models,
                "call_openrouter_decision",
                side_effect=RuntimeError("decision down"),
            ):
                with self.assertRaises(tr.reply_two_stage.UnsafeResponseError):
                    tr.review_outgoing_reply(
                        user_query="synthetic", budget=None, reply_text="synthetic safe"
                    )
        finally:
            tr.tenshi_config.OPENROUTER_API_KEY = orig_key
            tr.tenshi_config.OPENROUTER_BASE_URL = orig_url
        self.assertEqual(plain.call_count, 1)

    def test_final_newlines_become_separate_messages(self):
        converted = reply_streaming.normalize_final_newlines("甲\n\n乙")
        self.assertEqual(converted, "甲<br><br>乙")
        from message_split import split_reply
        self.assertEqual(split_reply(converted), ["甲", "乙"])
        self.assertEqual(reply_streaming.normalize_final_newlines(None), "")
        self.assertEqual(reply_streaming.normalize_final_newlines("甲<br>乙"), "甲<br>乙")

    def test_review_verdict_has_no_legacy_martian_fields(self):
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
        with mock.patch.object(tr, "_plain_text_call", return_value=json.dumps(verdict)):
            result = tr.review_outgoing_reply(
                user_query="synthetic", budget=None, reply_text="synthetic safe"
            )
        self.assertEqual(
            set(result),
            {
                "unsafe", "reason", "info_tickets", "signature_tickets", "ask_clusters",
                "clusters_are_hook", "is_closing", "has_dangling_hook",
                "style_violations", "over_budget", "chases_unanswered", "notes",
            },
        )

    def test_perception_unsafe_candidate_retries_once_with_flash_only(self):
        import perception_layer

        with mock.patch.object(
            perception_layer,
            "_run_perception_impl",
            side_effect=[tr.reply_two_stage.UnsafeResponseError("provider_refusal"), 0],
        ) as run:
            self.assertEqual(asyncio.run(perception_layer.run_perception()), 0)
        self.assertEqual(run.call_count, 2)
        self.assertTrue(run.call_args.kwargs["force_gemini_flash_retry"])
        self.assertTrue(run.call_args.kwargs["skip_probability"])

    def test_forced_flash_dialog_chain_uses_exact_single_model_without_tools(self):
        model = tr.tenshi_config.GEMINI_FLASH_MODELS[0]
        with mock.patch.object(tr, "_plain_text_call", return_value="safe inner") as plain:
            result = tr.invoke_dialog_model_chain(
                grade_tier="medium",
                system_prompt="synthetic",
                messages_payload=[],
                model_chain=[model],
                tools_enabled=False,
            )
        self.assertEqual(result[0], "safe inner")
        self.assertEqual(plain.call_count, 1)
        self.assertEqual(plain.call_args.args[:2], ("gemini", model))

    def test_provider_call_history_keeps_newest_500_across_providers_and_only_route_metadata(self):
        import provider_call_stats

        attempts = [("gemini", "official")] * 110 + [("gpt", "dragon")] * 400
        with tempfile.TemporaryDirectory() as temporary, mock.patch.dict(
            os.environ, {"RP_DATA_ROOT": temporary}
        ), mock.patch.object(provider_call_stats.time, "time", side_effect=range(len(attempts))):
            for index, (provider, route) in enumerate(attempts):
                provider_call_stats.record(
                    provider, {"route_id": route, "api_key": "never-store"}, success=index % 2 == 0
                )
            path = Path(temporary) / "data/provider_call_history.json"
            rows = json.loads(path.read_text())
        self.assertEqual([row["ts"] for row in rows], list(range(10, 510)))
        self.assertEqual([row["provider"] for row in rows], ["gemini"] * 100 + ["gpt"] * 400)
        self.assertEqual([row["route"] for row in rows], ["official"] * 100 + ["dragon"] * 400)
        self.assertEqual([row["outcome"] for row in rows[-2:]], ["success", "failure"])
        self.assertTrue(all(set(row) == {"ts", "provider", "route", "outcome"} for row in rows))
        self.assertNotIn("never-store", json.dumps(rows))

    def test_public_path_policy_reorders_and_disables_actual_paths(self):
        import llm_routing

        original = tr.tenshi_config.PROVIDER_ROUTE_POLICIES
        try:
            tr.tenshi_config.PROVIDER_ROUTE_POLICIES = {
                **original,
                "gpt": {
                    "order": ("official", "openrouter", "dragon"),
                    "disabled": frozenset({"openrouter"}),
                },
            }
            paths = [
                {"name": "Dragon", "route_id": "dragon"},
                {"name": "OpenRouter", "route_id": "openrouter"},
                {"name": "OpenAI", "is_official": True},
            ]
            actual = llm_routing.apply_provider_route_policy("gpt", paths)
        finally:
            tr.tenshi_config.PROVIDER_ROUTE_POLICIES = original
        self.assertEqual([path["name"] for path in actual], ["OpenAI", "Dragon"])

    def test_withdraw_waits_for_pending_send_before_deleting_message(self):
        streamer = reply_streaming.TelegramStreamer("token", 1)
        streamer.is_active = True
        entered, release = threading.Event(), threading.Event()
        def pending_send():
            entered.set()
            release.wait(1)
            streamer.message_id = 101
            streamer._remember_sent_message(101)
        sender = threading.Thread(target=pending_send)
        streamer._sending_thread = sender
        sender.start()
        self.assertTrue(entered.wait(1))
        deleted = []
        def delete(url, *, json, **kwargs):
            deleted.append(json["message_id"])
            response = __import__("requests").Response()
            response.status_code = 200
            response._content = b'{"ok":true,"result":true}'
            return response
        with mock.patch.object(reply_streaming.requests, "post", side_effect=delete):
            release.set()
            self.assertTrue(streamer.withdraw())
        self.assertEqual(deleted, [101])


if __name__ == '__main__':
    unittest.main()
