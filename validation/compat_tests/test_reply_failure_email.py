# SPDX-License-Identifier: AGPL-3.0-only
"""回复未能生成 / 抢救落盘时的邮件报错回归。"""

from __future__ import annotations

import asyncio
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

import telegram_tenshi_logger as ttl
import tenshi_utils


class _FakeResponse:
    def __init__(self, payload: bytes = b"{}"):
        self.payload = payload

    def read(self):
        return self.payload

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


class ReplyFailureEmailTests(unittest.TestCase):
    def test_email_body_contains_detailed_error_information(self):
        subject, body = tenshi_utils.format_reply_failure_email(
            reason="crash",
            msg_id="18220",
            partial_saved=True,
            partial_chars=128,
            return_code=1,
            detail="回复脚本崩溃（详见上方实时 stderr 输出）",
            log_excerpt="2026-12-19 - TenshiReply - ERROR - synthetic boom",
        )
        self.assertIn("回复脚本异常退出", subject)
        self.assertIn("msg_id=18220", subject)
        self.assertIn("错误代码：crash", body)
        self.assertIn("情况说明：回复脚本异常退出（退出码 1）", body)
        self.assertIn("关联消息 ID：18220", body)
        self.assertIn("已抢救落盘：是（约 128 字）", body)
        self.assertIn("子进程返回码：1", body)
        self.assertIn("回复脚本崩溃（详见上方实时 stderr 输出）", body)
        self.assertIn("synthetic boom", body)
        self.assertIn("logs/debug.log", body)

    def test_email_reads_recent_error_excerpt_from_debug_log(self):
        with tempfile.TemporaryDirectory() as temporary:
            log_path = Path(temporary) / "debug.log"
            log_path.write_text(
                "2026-12-19 10:00:00 - TenshiReply - INFO - normal line\n"
                "2026-12-19 10:00:01 - TenshiReply - ERROR - first failure\n"
                "2026-12-19 10:00:02 - TenshiReply - ERROR - second failure\n"
                "Traceback (most recent call last):\n"
                '  File "synthetic.py", line 1, in <module>\n'
                "RuntimeError: synthetic\n",
                encoding="utf-8",
            )
            with mock.patch.object(tenshi_utils.tenshi_config, "DEBUG_LOG_PATH", str(log_path)):
                _, body = tenshi_utils.format_reply_failure_email(reason="missing_answer")
            self.assertIn("second failure", body)
            self.assertIn("RuntimeError: synthetic", body)
            self.assertNotIn("normal line", body)

    def test_email_is_skipped_when_cloudflare_credentials_missing(self):
        env = {
            key: value
            for key, value in os.environ.items()
            if not key.startswith("CF_EMAIL_") and key != "CF_ACCOUNT_ID"
        }
        with (
            mock.patch.dict(os.environ, env, clear=True),
            mock.patch.object(tenshi_utils.urllib.request, "urlopen") as urlopen,
        ):
            sent = tenshi_utils.send_reply_failure_email(reason="timeout", msg_id="1")
        self.assertFalse(sent)
        urlopen.assert_not_called()

    def test_email_uses_cloudflare_sending_api(self):
        env = {
            "CF_ACCOUNT_ID": "account-id",
            "CF_EMAIL_TOKEN": "email-token",
            "CF_EMAIL_FROM": "bot@example.com",
            "CF_EMAIL_TO": "owner@example.com",
            "CF_EMAIL_FROM_NAME_CRITICAL": "天子·严重",
        }
        with (
            mock.patch.dict(os.environ, env, clear=False),
            mock.patch.object(
                tenshi_utils.urllib.request, "urlopen", return_value=_FakeResponse()
            ) as urlopen,
        ):
            sent = tenshi_utils.send_reply_failure_email(
                reason="incomplete",
                msg_id="42",
                partial_saved=True,
                partial_chars=9,
                detail="流式输出与最终结果不一致",
                log_excerpt="ERROR synthetic",
            )
        self.assertTrue(sent)
        request = urlopen.call_args.args[0]
        self.assertEqual(
            request.full_url,
            "https://api.cloudflare.com/client/v4/accounts/account-id/email/sending/send",
        )
        self.assertEqual(request.get_method(), "POST")
        self.assertEqual(request.get_header("Authorization"), "Bearer email-token")
        payload = json.loads(request.data.decode("utf-8"))
        self.assertEqual(payload["to"], {"address": "owner@example.com", "name": "大小姐"})
        self.assertEqual(payload["from"], {"address": "bot@example.com", "name": "天子·严重"})
        self.assertIn("回复生成未完成", payload["subject"])
        self.assertIn("流式输出与最终结果不一致", payload["text"])
        self.assertIn("已抢救落盘：是（约 9 字）", payload["text"])

    def test_notify_failure_sends_telegram_and_email(self):
        class _Bot:
            def __init__(self, fail=False):
                self.sent = []
                self.fail = fail

            async def send_message(self, **kwargs):
                if self.fail:
                    raise RuntimeError("telegram down")
                self.sent.append(kwargs)

        bot = _Bot(fail=True)
        email = mock.Mock(return_value=True)
        with mock.patch.object(ttl, "send_reply_failure_email", email):
            asyncio.run(
                ttl._notify_reply_failure(
                    bot,
                    100,
                    reason="timeout",
                    msg_id="7",
                    partial_saved=True,
                    partial_chars=12,
                )
            )
        email.assert_called_once_with(
            reason="timeout", msg_id="7", partial_saved=True, partial_chars=12
        )

    def test_notify_failure_survives_email_error(self):
        class _Bot:
            def __init__(self):
                self.sent = []

            async def send_message(self, **kwargs):
                self.sent.append(kwargs)

        bot = _Bot()
        with mock.patch.object(
            ttl, "send_reply_failure_email", side_effect=RuntimeError("cloudflare down")
        ):
            asyncio.run(ttl._notify_reply_failure(bot, 100, reason="missing_answer", msg_id="8"))
        self.assertEqual(len(bot.sent), 1)
        self.assertIn("未能正常完成", bot.sent[0]["text"])


if __name__ == "__main__":
    unittest.main()
