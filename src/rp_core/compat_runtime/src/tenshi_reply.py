# SPDX-License-Identifier: AGPL-3.0-only

from _rp_cancellation import CallCancelled, ensure_active, mark_text_progress, tools_disabled
import json
import os
import sys
import re
import gzip
import glob
import time
import copy
import base64
import logging
import threading
import httpx
import requests
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional, Tuple
from google import genai
from google.genai import types
import anthropic
from tenshi_utils import (
    INNER_TRACE_BEGIN_SOURCE,
    INNER_TRACE_END_SOURCE,
    REPLY_PREDELIVERY_FAILURE_EXIT,
    FileLock,
    setup_logger,
    encrypt_content_wrapped,
    decrypt_content_wrapped,
    ensure_tenshi_log_newest_first,
    prune_empty_fields,
    append_llm_trace,
    dedupe_back_to_back_long_repeat,
    evaluate_stream_final_consistency,
    render_user_text_with_quote,
    mark_reply_incomplete,
    recover_reply_text_from_llm_trace,
    persist_partial_bot_answer,
    select_unreplied_messages,
)
from rag_modules import TenshiRAG
from grok_modules import (
    call_gpt,
    call_gpt_with_tools,
    call_grok,
    call_grok_with_tools,
    call_magmarouter,
    call_magmarouter_with_tools,
    call_openrouter,
    call_openrouter_vision,
    call_openrouter_with_tools,
    run_pre_dialog_routing,
    rewrite_nsfw_content,
)
from deepseek_modules import call_deepseek, call_deepseek_with_tools, get_reasoning_content
from glm_modules import (
    call_glm,
    call_glm_with_tools,
    get_reasoning_content as get_glm_reasoning_content,
)
from dotenv import load_dotenv
import tenshi_config
import nsfw_topic_state
import private_inner
import reply_two_stage
import bond_state
import stickers
import reactions
import weather_utils

from message_split import (
    br_to_space,
    han_colons_to_br,
    newlines_to_br,
    normalize_br_markup,
    unescape_model_text,
)
from perception_schedule import (
    build_reply_retry_note,
    has_pending_reply_retry,
    parse_reply_retry_note,
    schedule_perception as _schedule_perception_impl,
)
from llm_routing import (
    EmptyModelResponseError,
    NoClaudeClientError,
    ProviderIdleBudget,
    ProviderIdleBudgetExceeded,
    build_claude_proxy_configs_for_model,
    build_deepseek_paths,
    build_gemini_paths,
    build_glm_paths,
    build_gpt_paths,
    build_grok_paths,
    build_kimi_paths,
    build_magmarouter_paths,
    build_openrouter_paths,
    build_openrouter_proxy_paths,
    claude_model_chain,
    dedupe_model_ids,
    require_nonempty_model_text,
    resolve_provider_paths,
    call_with_path_rotation,
    run_claude_model_fallback,
    run_path_first,
    apply_provider_route_policy,
    should_skip_claude_client,
)
from image_utils import (
    build_image_analysis_note,
    collect_files_from_message,
    consolidate_image_files,
    extract_saved_image_analysis,
    file_content_hash,
    get_cached_image_analysis,
    get_media_type,
    local_file_references,
    prepare_image_paths,
    resolve_local_file_path,
    set_cached_image_analysis,
    validate_image_readable,
)
from fetch_tools import fetch_urls_from_search_evidence
import gemini_dual
from api_resilience import (
    FAST_RETRY,
    LlmDeadlineExceeded,
    RetryPolicy,
    call_with_deadline,
    clamp_timeout,
    finalize_reply_deadline,
    is_budget_exhausted,
    reply_deadline_exceeded,
    reply_deadline_remaining,
    reply_deadline_status,
    run_with_resilience,
    start_reply_deadline,
    startable,
)
from context_compression import (
    build_compressed_context_block,
    compute_context_compression_entry,
    ensure_context_compression_after_persist,
    ensure_context_compression_file_initialized,
    needs_context_compression,
    save_context_compression_entry,
)
from error_text import (
    format_errors,
    format_exception,
    format_exception_inline,
)
import provider_health
import provider_call_stats
from llm_compat import (
    build_sdk_timeout,
    stream_unsupported,
)
from tenshi_tool_exec import (
    ToolLoopState,
    execute_tenshi_tool,
    MAX_TOOL_CALLS,
)
from llm_tool_schema import (
    ToolDeclarationError,
    assert_tool_params_annotated,
    build_gemini_tool_declarations,
    is_error_placeholder_response,
    should_skip_provider_on_error,
)
from llm_tool_text import (
    clean_tool_calls_for_message,
    format_recovered_tool_results_notice,
    has_tool_call_markup,
    ingest_model_tool_output,
    parse_tool_arguments,
    sanitize_model_text,
    tool_names_from_declarations,
)

_CONTEXT_COMPRESSION_EXECUTOR = ThreadPoolExecutor(max_workers=1, thread_name_prefix="ctx-compress")


_claude_proxy_health: dict[str, bool] = {}
_claude_proxy_health_detail: dict[str, str] = {}
_claude_proxy_health_round: int = 0
_claude_proxy_health_checked: int = -1


def _start_context_compression(target_conv: dict) -> Any:
    if not needs_context_compression(target_conv):
        return None
    try:
        return _CONTEXT_COMPRESSION_EXECUTOR.submit(
            compute_context_compression_entry,
            copy.deepcopy(target_conv),
        )
    except Exception as e:
        logger.warning(
            f"Failed to start context compression in parallel: {format_exception_inline(e)}"
        )
        return None


def _persist_context_compression_future(future, target_conv: dict | None) -> None:
    if not target_conv:
        return
    if future is not None:
        try:
            compression_entry = future.result()
            if compression_entry and save_context_compression_entry(target_conv, compression_entry):
                logger.info(
                    "Saved context compression package "
                    f"{compression_entry.get('start_time_label')}～{compression_entry.get('end_time_label')}"
                )
        except Exception as e:
            logger.warning(f"Context compression generation failed: {format_exception_inline(e)}")
    try:
        retry_entry = ensure_context_compression_after_persist(target_conv)
        if retry_entry:
            logger.info(
                "Completed context compression batch; last package "
                f"{retry_entry.get('start_time_label')}～{retry_entry.get('end_time_label')}"
            )
    except Exception as e:
        logger.warning(
            f"Context compression batch after persist failed: {format_exception_inline(e)}"
        )


def _should_force_memory(query: str, recent_context: str) -> bool:
    """
    本地启发式：当用户很可能在延续/回指之前的对话时，
    即使意图路由器返回 none，也强制进行记忆检索。
    该策略不会影响 history/web 的路由判断。
    """
    q = (query or "").strip()
    if not q:
        return False

    ctx = (recent_context or "").strip()

    explicit_patterns = [
        r"还",
        r"记得",
        r"忘了",
        r"之前",
        r"聊过",
        r"不是说",
        r"\bremember\b",
        r"\bsaid\b",
        r"\blast time\b",
        r"\bbefore\b",
        r"前回",
        r"この前",
        r"覚えてる",
        r"覚えてる\?",
        r"覚えてる？",
    ]
    if any(re.search(p, q, flags=re.IGNORECASE) for p in explicit_patterns):
        return True

    continuation_cues = [
        "今天",
        "昨日",
        "昨天",
        "前天",
        "上次",
        "之前",
        "刚才",
        "最近",
        "这几天",
        "这周",
        "那天",
        "又",
        "还是",
        "继续",
        "再来",
        "同样",
        "照旧",
        "老样子",
        "接着",
        "接着说",
        "复盘",
        "again",
        "still",
        "continue",
        "as usual",
        "same as",
        "今日",
        "昨日",
        "一昨日",
        "この前",
        "また",
        "続き",
        "さっき",
    ]
    has_continuation = any(cue in q for cue in continuation_cues)

    deictic_tokens = [
        "那个",
        "那個",
        "这",
        "這",
        "它",
        "他",
        "她",
        "你刚说的",
        "你說的",
        "照那个",
        "照那個",
        "同一个",
        "同一個",
    ]
    short_and_deictic = (len(q) <= 18) and any(t in q for t in deictic_tokens)

    overlap_hit = False
    if ctx and len(q) <= 80:
        phrases = re.findall(r"[\u4e00-\u9fff]{2,}", q)

        phrases = phrases[:8]
        for ph in phrases:
            if ph and ph in ctx:
                overlap_hit = True
                break

    return bool(
        short_and_deictic or (has_continuation and (overlap_hit or len(q) <= 60)) or overlap_hit
    )


None  # Environment is supplied explicitly by the public host.


GEMINI_API_KEY = tenshi_config.GEMINI_API_KEY
CLAUDE_API_KEY = tenshi_config.CLAUDE_API_KEY
GROK_API_KEY = tenshi_config.GROK_API_KEY
MAGMAROUTER_API_KEY = tenshi_config.MAGMAROUTER_API_KEY
OPENROUTER_API_KEY = tenshi_config.OPENROUTER_API_KEY
DEEPSEEK_API_KEY = tenshi_config.DEEPSEEK_API_KEY
GPT_API_KEY = tenshi_config.GPT_API_KEY
GLM_API_KEY = tenshi_config.GLM_API_KEY
TELEGRAM_TOKEN = tenshi_config.TELEGRAM_TOKEN


LOG_PATH = tenshi_config.LOG_FILE_PATH
LOCK_FILE = tenshi_config.LOCK_FILE_PATH
DOWNLOAD_DIR = tenshi_config.DOWNLOAD_DIR_PATH


_LLM_TIMEOUT = build_sdk_timeout(anthropic)
_LLM_MAX_RETRIES = tenshi_config.LLM_CLIENT_MAX_RETRIES


def _llm_deadline(label: str, *, reserve_sec: float | None = None):
    """单次 LLM 请求的硬上限（秒），并夹到整轮剩余预算之内。

    为什么不能只靠 SDK 的 read timeout：它约束的是「两次收包之间的间隔」，
    流式响应和工具循环可以一直不算超时——一个挂死的模型足以吃掉整轮 900s
    脚本预算（只能靠 _emergency_save_partial_reply 收尸）。
    这里给每个请求一个「到点即放弃等待」的上限；`clamp_timeout` 再把上限
    压到整轮剩余预算之内，避免死线只剩 10s 时还给模型 240s。

    返回：正数上限 / `None`（不设上限）/ `BUDGET_EXHAUSTED`
    （整轮预算已用尽，调用方应跳过该环节而不是发起请求）。
    """
    if reserve_sec is None:
        reserve_sec = float(getattr(tenshi_config, "REPLY_DEADLINE_RESERVE_SEC", 60.0) or 0.0)
    configured = float(getattr(tenshi_config, "REPLY_MODEL_CALL_TIMEOUT_SEC", 0.0) or 0.0)
    timeout = configured if configured > 0 else None
    try:
        return clamp_timeout(timeout, reserve_sec=reserve_sec)
    except Exception:
        return timeout


def _bounded_call(
    label: str,
    fn,
    *,
    reserve_sec: float | None = None,
    first_text: bool = False,
    progress_event: threading.Event | None = None,
    timeout_cap: float | None = None,
):
    """Limit each call, keeping a separate whole-reply ceiling for streams."""
    timeout = _llm_deadline(label, reserve_sec=reserve_sec)
    if is_budget_exhausted(timeout):
        raise LlmDeadlineExceeded(
            f"{label} 未发起：整轮回复预算已用尽（{reply_deadline_status()}）"
        )
    if timeout_cap is not None and timeout_cap > 0:
        timeout = min(timeout, timeout_cap) if timeout is not None else timeout_cap
    hard_timeout = reply_deadline_remaining() if first_text else None
    return call_with_deadline(
        fn,
        timeout_sec=timeout,
        label=label,
        first_text=first_text,
        hard_timeout_sec=hard_timeout,
        progress_event=progress_event,
    )


def _provider_idle_limit_sec() -> float:
    """单个厂商模型组在「始终未获得首字」时的空转总耗时上限（秒）。"""
    try:
        return float(getattr(tenshi_config, "REPLY_PROVIDER_IDLE_TIMEOUT_SEC", 0.0) or 0.0)
    except (TypeError, ValueError):
        return 0.0


def _record_provider_idle(
    budget: ProviderIdleBudget | None,
    provider_name: str,
    started: float,
    progress: threading.Event | None,
    *,
    got_text: bool = False,
) -> None:
    """记一次尝试的空转耗时；未拿到首字且预算耗尽时抛异常切换到下一组。"""
    if budget is None:
        return
    got_first_text = bool(got_text) or bool(progress is not None and progress.is_set())
    budget.record(time.monotonic() - started, got_first_text)
    if not got_first_text and budget.exhausted():
        raise ProviderIdleBudgetExceeded(provider_name, budget.spent, budget.limit_sec)


def _model_turn_budget_sec() -> float:
    """单模型完整调用的总预算（秒）；<= 0 表示不设。"""
    try:
        return max(0.0, float(getattr(tenshi_config, "REPLY_TOOL_LOOP_TIMEOUT_SEC", 0.0) or 0.0))
    except Exception:
        return 0.0


class ModelTurnBudget:
    """「单个模型整段调用」的时间账本。

    用法::

        budget = ModelTurnBudget("claude", "claude-opus-5-5")
        ...
        if not budget.should_continue_tools():
            break  # 不再开新工具轮，用已有内容收尾

    说明：`should_continue_tools()` 在**预算耗尽**或**整轮回复死线已到**时返回 False。
    """

    def __init__(
        self,
        provider: str,
        model_name: str,
        *,
        started: float | None = None,
        total_sec: float | None = None,
    ):
        """`started` / `total_sec` 仅供测试注入「已经用掉大部分预算」的状态；
        生产调用一律不传，由这里按当前时刻与配置初始化。"""
        self.provider = provider
        self.model_name = model_name
        self.total = _model_turn_budget_sec() if total_sec is None else float(total_sec)
        self.started = time.monotonic() if started is None else float(started)
        self.rounds = 0

    def elapsed(self) -> float:
        return time.monotonic() - self.started

    def remaining(self) -> float | None:
        """剩余总预算（秒）；未设上限时为 None。"""
        if self.total <= 0:
            return None
        return self.total - self.elapsed()

    def exceeded(self) -> bool:
        if self.total > 0 and self.elapsed() >= self.total:
            return True
        try:
            return reply_deadline_exceeded()
        except Exception:
            return False

    def should_continue_tools(self) -> bool:
        """还值得再开一轮工具吗？"""
        if self.exceeded():
            logger.warning(
                f"[{self.provider}/{self.model_name}] 单模型预算已用尽"
                f"（已用 {self.elapsed():.1f}s / 上限 {self.total:.1f}s，"
                f"{self.rounds} 轮工具），停止开新工具轮，用已有内容收尾。"
            )
            return False
        return True

    def status(self) -> dict:
        return {
            "provider": self.provider,
            "model": self.model_name,
            "elapsed": round(self.elapsed(), 2),
            "total": self.total,
            "rounds": self.rounds,
        }


client = gemini_dual.build_gemini_dual_client()


anthropic_client = (
    anthropic.Anthropic(
        api_key=CLAUDE_API_KEY,
        base_url=getattr(tenshi_config, "CLAUDE_OFFICIAL_BASE_URL", None),
        max_retries=_LLM_MAX_RETRIES,
        timeout=_LLM_TIMEOUT,
    )
    if CLAUDE_API_KEY
    else None
)


logger = setup_logger("TenshiReply", tenshi_config.DEBUG_LOG_PATH, level=logging.DEBUG)


provider_health.set_logger(logger)


_LEADING_LOG_TS_PREFIX_RE = re.compile(r"^\[\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2} UTC\+\d+\]\s*")

_EN_WEEKDAY_SHORT = ("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun")


def _strip_leading_log_timestamp_prefix(text: str) -> str:
    """
    Some model outputs may echo the timestamp prefixes we inject into context windows.
    We never want to persist those prefixes into `tenshi_log.json` as part of bot_answer.
    """
    if not isinstance(text, str) or not text:
        return text
    stripped = _LEADING_LOG_TS_PREFIX_RE.sub("", text, count=1)
    return stripped.lstrip() if stripped != text else text


def _strip_bot_answer_leading_time_paren_block(text: str) -> str:
    """
    注入对话上下文时：若整条 bot_answer 以「（」开头，且能匹配到第一个「）\\n\\n」收尾，
    则去掉从首个「（」到该「）\\n\\n」（含）的时间标签块，避免模型自写时间戳被再次注入。
    堆叠多条「（…）」时，因中间是「） 」而非「）\\n\\n」，会一并剥到最后一块后的空行。
    """
    if not isinstance(text, str) or not text:
        return text
    if not text.startswith("（"):
        return text
    end = text.find("）\n\n")
    if end < 0:
        return text
    return text[end + len("）\n\n") :]


def _approx_hour_half_zh(dt: datetime, *, twelve_hour: bool = False) -> str:
    """
    约略钟点：45（含）~15（含）分 → N点；15（不含）~45（不含）分 → N点半。
    分钟 ≥45 时向下一整点进位（23:50 → 0点）。
    twelve_hour=True 时把 13–23 点显示为 1–11（0/12 保持），便于接在「下午/晚间」后。
    """
    m = int(dt.minute)
    if 15 < m < 45:
        h = int(dt.hour)
        half = True
    else:
        h = int(dt.hour) if m <= 15 else (int(dt.hour) + 1) % 24
        half = False
    if twelve_hour and h > 12:
        h = h - 12
    return f"{h}点半" if half else f"{h}点"


def _tod_period_zh(h: int, post_midnight: bool = False) -> str:
    """时段标签。post_midnight：已过零点但仍算“今晚/主观昨日”。"""
    if post_midnight:
        return "过零点后"
    if h < 4:
        return "凌晨"
    if h < 7:
        return "清早"
    if h < 11:
        return "上午"
    if h < 13:
        return "中午"
    if h < 17:
        return "下午"
    if h < 19:
        return "傍晚"
    if h < 22:
        return "晚间"
    return "深夜"


def _natural_relative_ts_label(msg_dt: datetime, now_dt: datetime) -> str:
    """
    非当前对话消息的相对时间标记。
    - N秒前 / N分钟前 / N小时前：保持不变
    - 今天/昨天 + 时段：在时段后追加约略钟点（N点 / N点半）
    - 更早：YYYY年M月D日 HH:MM
    """
    delta_sec = (now_dt - msg_dt).total_seconds()

    if 0 <= delta_sec < 60:
        return f"{int(delta_sec)}秒前"
    if delta_sec < 3600:
        return f"{int(delta_sec // 60)}分钟前"
    if delta_sec < 3 * 3600:
        h = delta_sec / 3600
        return f"{h:.1f}小时前" if h != int(h) else f"{int(h)}小时前"

    pivot_hour = 4
    if now_dt.hour < pivot_hour:
        today_start = (now_dt - timedelta(days=1)).replace(
            hour=pivot_hour, minute=0, second=0, microsecond=0
        )
        yesterday_start = (now_dt - timedelta(days=2)).replace(
            hour=pivot_hour, minute=0, second=0, microsecond=0
        )
    else:
        today_start = now_dt.replace(hour=pivot_hour, minute=0, second=0, microsecond=0)
        yesterday_start = (now_dt - timedelta(days=1)).replace(
            hour=pivot_hour, minute=0, second=0, microsecond=0
        )

    msg_h = msg_dt.hour
    clock = _approx_hour_half_zh(msg_dt, twelve_hour=True)
    if msg_dt >= today_start:
        post_midnight = (
            msg_dt.date() == now_dt.date() and msg_h < pivot_hour and now_dt.hour >= pivot_hour
        ) or (msg_dt.date() > (now_dt - timedelta(days=1)).date() and msg_h < pivot_hour)
        return f"今天{_tod_period_zh(msg_h, post_midnight)}{clock}"
    if msg_dt >= yesterday_start:
        if msg_h < pivot_hour:
            return f"昨晚（过零点后）{clock}"
        return f"昨天{_tod_period_zh(msg_h, False)}{clock}"
    return f"{msg_dt.year}年{msg_dt.month}月{msg_dt.day}日 {msg_dt.strftime('%H:%M')}"


def _absolute_ts_label(msg_dt: datetime) -> str:
    """
    当前对话用户消息前的绝对时间标记（按 TIMEZONE_OFFSET 转换后的本地时）。
    统一格式：MM-DD Mon HH:MM（例如 08-03 Mon 09:55）。
    """
    wd = msg_dt.weekday()
    return (
        f"{msg_dt.month:02d}-{msg_dt.day:02d} "
        f"{_EN_WEEKDAY_SHORT[wd]} "
        f"{msg_dt.hour:02d}:{msg_dt.minute:02d}"
    )


def _decode_nsfw_original_payload(payload) -> dict:
    """解密日志消息里的 ``nsfw_content``，返回原始 ``user_query`` / ``bot_answer``。

    解密失败、空载荷或格式异常时返回空 dict，由调用方回退到日志字段；绝不抛异常。
    """
    if not payload:
        return {}
    try:
        if isinstance(payload, dict):
            decrypted = decrypt_content_wrapped(payload)
        elif isinstance(payload, str):
            decrypted = decrypt_content_wrapped({"data": payload, "key": "UNENCRYPTED"})
        else:
            return {}
        if not isinstance(decrypted, str) or not decrypted.strip():
            return {}
        if decrypted.startswith("[Decryption Failed") or decrypted == "[Empty Data]":
            logger.warning("解密 NSFW 原文失败，上下文回退到日志中的安全文本。")
            return {}
        try:
            obj = json.loads(decrypted)
        except json.JSONDecodeError:
            # 兼容早期直接存明文字符串的 nsfw_content。
            return {"bot_answer": decrypted}
        if not isinstance(obj, dict):
            return {}
        out = {}
        for key in ("user_query", "bot_answer"):
            val = obj.get(key)
            if isinstance(val, str) and val.strip():
                out[key] = val
        return out
    except Exception as e:
        logger.warning(
            f"解析 NSFW 原文载荷失败，上下文回退到日志中的安全文本：{format_exception_inline(e)}"
        )
        return {}


def resolve_message_for_model_context(msg: dict, *, prefer_nsfw_original: bool = True) -> dict:
    """返回用于模型上下文注入的消息副本。

    当消息带有 ``nsfw_content`` 时，优先使用解密后的原文 ``user_query`` /
    ``bot_answer``，禁止用落库的 SFW 清洗文本替代原文。原消息对象不被修改。
    """
    if not isinstance(msg, dict):
        return {}
    if not prefer_nsfw_original or not msg.get("nsfw_content"):
        return msg
    original = _decode_nsfw_original_payload(msg.get("nsfw_content"))
    if not original:
        return msg
    resolved = dict(msg)
    if original.get("user_query"):
        resolved["user_query"] = original["user_query"]
    if original.get("bot_answer"):
        resolved["bot_answer"] = original["bot_answer"]
    return resolved


def build_messages_payload_from_chat_history(
    chat_history_newest_first,
    *,
    max_messages: int = 12,
    truncate_chars: int = 800,
    skip_perception_events: bool = True,
    prefer_nsfw_original: bool = True,
):
    """
    将存储的 `chat_history`（最新在前）转换为按时间顺序排列的 messages payload，
    供本仓库内的 Claude/Gemini/Grok 调用封装使用。

    ``prefer_nsfw_original`` 为真（默认）时，带 ``nsfw_content`` 的消息会解密出
    NSFW 原文注入上下文，而不是使用落库的 SFW 清洗文本。
    """
    if not isinstance(chat_history_newest_first, list) or max_messages <= 0:
        return []

    effective_turns_newest_first = []
    for msg in chat_history_newest_first:
        if not isinstance(msg, dict):
            continue
        if skip_perception_events and msg.get("perception_event"):
            continue

        if msg.get("context_masked"):
            continue
        ctx_msg = resolve_message_for_model_context(msg, prefer_nsfw_original=prefer_nsfw_original)
        uq = ctx_msg.get("user_query")
        ba = ctx_msg.get("bot_answer")
        if (isinstance(uq, str) and uq.strip()) or (isinstance(ba, str) and ba.strip()):
            effective_turns_newest_first.append(ctx_msg)

    effective_turns = list(reversed(effective_turns_newest_first))

    tz = timezone(timedelta(hours=tenshi_config.TIMEZONE_OFFSET))

    def _format_msg_timestamp(msg: dict) -> str:
        bt = msg.get("bot_thinking")
        if isinstance(bt, dict):
            ts = bt.get("timestamp")
            if isinstance(ts, str) and ts.strip():
                return ts.strip()
        try:
            t = float(msg.get("time", 0) or 0)
        except Exception:
            t = 0
        if t > 0:
            return datetime.fromtimestamp(t, tz).strftime("%Y-%m-%d %H:%M:%S")
        return "UnknownTime"

    def _with_ts_prefix(msg: dict, content: str) -> str:
        """
        Prefix with a graduated natural-language relative timestamp so the model
        understands *when* each exchange happened without echoing bracket formats.
        """
        ts = _format_msg_timestamp(msg)
        now_dt = datetime.now(tz)
        try:
            msg_dt = datetime.strptime(ts, "%Y-%m-%d %H:%M:%S").replace(tzinfo=tz)
            label = _natural_relative_ts_label(msg_dt, now_dt)
            prefix = f"（{label}） "
        except Exception:
            prefix = f"（{ts} {tenshi_config.TIMEZONE_LABEL}） "
        if not isinstance(content, str):
            content = str(content)

        if truncate_chars <= 0:
            return ""
        if len(prefix) >= truncate_chars:
            return prefix[:truncate_chars]

        body_budget = truncate_chars - len(prefix)
        body = content[:body_budget]
        return (prefix + body)[:truncate_chars]

    def _turn_to_role_messages(msg: dict) -> List[Dict[str, str]]:
        out: List[Dict[str, str]] = []
        uq = msg.get("user_query")
        if isinstance(uq, str) and uq.strip():
            out.append(
                {
                    "role": "user",
                    "content": _with_ts_prefix(
                        msg,
                        stickers.annotate_user_markers(
                            render_user_text_with_quote(msg, newlines_to_br(uq).strip())
                        ),
                    ),
                }
            )
        ba = msg.get("bot_answer")
        if isinstance(ba, str) and ba.strip():
            body = _strip_bot_answer_leading_time_paren_block(ba.strip())

            body = sanitize_model_text(body)

            # 汉字间全角冒号与 <br> 等价：旧记录回灌前同样换成 <br>，防模型模仿。
            body = normalize_bot_answer_for_persistence(body)
            if not body.strip():
                return out
            out.append({"role": "assistant", "content": _with_ts_prefix(msg, body)})
        return out

    recent_turns_n = max(0, int(getattr(tenshi_config, "CONTEXT_RECENT_TURNS", 6) or 6))
    if len(effective_turns) <= recent_turns_n:
        recent_turns = effective_turns
        older_turns = []
    else:
        older_turns = effective_turns[:-recent_turns_n]
        recent_turns = effective_turns[-recent_turns_n:]

    older_msgs: List[Dict[str, str]] = []
    for t in older_turns:
        older_msgs.extend(_turn_to_role_messages(t))

    recent_msgs: List[Dict[str, str]] = []
    for t in recent_turns:
        recent_msgs.extend(_turn_to_role_messages(t))

    if max_messages <= 0:
        return []
    if len(recent_msgs) > max_messages:
        recent_msgs = recent_msgs[-max_messages:]
        older_msgs = []
    else:
        remaining = max_messages - len(recent_msgs)
        if len(older_msgs) > remaining:
            older_msgs = older_msgs[-remaining:] if remaining else []

    messages_payload = older_msgs + recent_msgs

    return messages_payload


def _context_image_file_turn_limit() -> int:
    return max(0, int(getattr(tenshi_config, "CONTEXT_IMAGE_FILE_TURNS", 5) or 5))


def should_attach_message_image_files(
    *,
    chronological_index: int,
    total_chronological: int,
    is_current_turn: bool = False,
) -> bool:
    """Only the newest N log entries (plus current turn) send binary images to Claude."""
    if is_current_turn:
        return True
    limit = _context_image_file_turn_limit()
    if limit <= 0 or total_chronological <= 0:
        return False
    age_from_newest = (total_chronological - 1) - int(chronological_index)
    return age_from_newest < limit


def flatten_claude_system(system: Any) -> str:
    if isinstance(system, str):
        return system
    if isinstance(system, list):
        parts = []
        for block in system:
            if isinstance(block, dict):
                text = block.get("text")
                if isinstance(text, str) and text:
                    parts.append(text)
        return "\n\n".join(parts)
    return str(system or "")


def build_claude_cached_system(*, static_core: str, semi_stable: str, volatile: str) -> list | str:
    return reply_two_stage.render_system(
        static_core, semi_stable, volatile,
        cache=getattr(tenshi_config, "CLAUDE_PROMPT_CACHE_ENABLED", True),
    )


def _split_before_field(template: str, fields: str) -> tuple[str, str]:
    """在原模板上切分，保留字段所属的小节标题。不能从已注入的日记中猜分界。"""
    match = re.search(r"(?<!\{)\{(?:" + fields + r")\}", template)
    if not match:
        return template, ""
    index = match.start()
    heading = template.rfind("\n## ", 0, index)
    if heading >= 0 and "{" not in template[heading:index]:
        index = heading + 1
    return template[:index], template[index:]


def dynamic_sections(**fields: str) -> tuple[str, str, str]:
    """档案和日记、检索材料、时空。仅在小节只有标题和空槽时略去。"""
    tpl = tenshi_config.SYSTEM_PROMPT_DYNAMIC_TEMPLATE
    stable, changing = _split_before_field(
        tpl, "compressed_context|world_history|long_term_memory|shared_experience"
        "|image_context|spatio_temporal_context",
    )
    memory, situation = _split_before_field(changing, "spatio_temporal_context")

    def render(section: str) -> str:
        text = section.format(**fields).strip()
        heading, _, body = section.strip().partition("\n")
        if heading.startswith("## ") and body and text == heading:
            return ""
        return text

    return render(stable), render(memory), render(situation)


def inner_system_prefix(*, perception: bool, timestamp_note: str, private_cfg: dict, two_step=True):
    core = tenshi_config.SYSTEM_PROMPT_STATIC_CORE
    return reply_two_stage.join_sections(
        core if perception else append_budget_preamble(core),
        timestamp_note,
        reply_two_stage.inner_protocol(perception=perception) if two_step else "",
        private_inner.voice(private_cfg) if private_cfg else "",
    )


def split_system_prompt_for_claude(full_system_prompt: str) -> tuple[str, str, str]:
    """Best-effort split when callers still pass one concatenated system string."""
    marker = "\n# 此刻\n"
    static_core = getattr(tenshi_config, "SYSTEM_PROMPT_STATIC_CORE", "") or ""
    if static_core and full_system_prompt.startswith(static_core):
        rest = full_system_prompt[len(static_core) :].lstrip("\n")
        return static_core, rest, ""
    if marker in full_system_prompt:
        i = full_system_prompt.find(marker)
        return full_system_prompt[:i], full_system_prompt[i + 1 :], ""
    return "", "", full_system_prompt


def assemble_claude_system_from_full(full_system_prompt: str) -> list | str:
    static_core = getattr(tenshi_config, "SYSTEM_PROMPT_STATIC_CORE", "") or ""
    if static_core and full_system_prompt.startswith(static_core):
        semi = ""
        volatile = full_system_prompt[len(static_core) :].lstrip("\n")
    else:
        static_core, semi, volatile = split_system_prompt_for_claude(full_system_prompt)
    return build_claude_cached_system(static_core=static_core, semi_stable=semi, volatile=volatile)


_PRE_REPLY_PARALLEL_WORKERS = int(os.getenv("PRE_REPLY_PARALLEL_WORKERS") or 4)
_image_describe_cache_lock = threading.Lock()

from reply_streaming import TelegramStreamer, strip_br_markup


def normalize_bot_answer_for_persistence(text: str) -> str:
    """落盘口径：**保留** `<br>` 分条标记，只把写法统一成 `<br>`。

    转义残留（字面「\\n」/双反斜杠）先还原成真实字符再落盘——落库的正文
    以后会回灌成上下文，带转义等于亲手教模型接着写「\\n」（2026-10-26 事故）。
    保留 <br> 是为了让她在历史里看到自己当初是按几次发送说的；别的危险内容
    （工具调用 markup 等）在外发/落盘前的 ``sanitize_model_text`` 已清理。
    前后都是汉字的全角冒号与 <br> 等价（约定消息分隔符），落盘前一并换成
    <br>——历史回灌时模型看到的只有 <br>，不会学着她打冒号分条。
    真正外发前仍由显示/切分两条出口处理（``strip_br_markup`` /
    ``message_split.split_reply``），标记不会出现在 Telegram 上。
    """
    return han_colons_to_br(normalize_br_markup(unescape_model_text(text or "")))


def persisted_bot_answer_for_turn(final_response: str, reply_no_send: bool) -> str:
    """落盘用 bot_answer：主动不回时写入系统提示，保留回复字段。

    历史回灌（主回复 / 感知层 / 摘要）都按 bot_answer 渲染成 assistant 轮；
    写入提示后，下一轮能看出这条是「已经决定不回」，而不是「还没来得及回」，
    不会把前面没回的消息连着新消息一起重新回。
    """
    if reply_no_send:
        return NO_SEND_REPLY_NOTE
    return final_response or ""


SMOKE_MODE = os.getenv("TENSHI_SMOKE_MODE") == "1"
_smoke_record: dict = {}


class _SmokeStreamer(TelegramStreamer):
    """不碰 Telegram 的 streamer：公开接口与 TelegramStreamer 相同，外发内容记到内存。"""

    def __init__(self, token=None, chat_id=None):
        super().__init__(None, None)
        self.sent_segments: list[str] = []
        self.deleted = False
        self._next_message_id = 1000

    def _send_typing_action(self):
        return

    def start_typing(self):
        return

    def stop_typing(self):
        return

    def start(self):
        self.is_active = True

    def _send_new_message(self, text_to_send, max_retries=1):
        self.message_id = self._next_message_id
        self._next_message_id += 1
        self.last_sent_text = text_to_send
        return True

    def _send_legacy(self, text_to_send, max_retries=1):
        if not self.is_active:
            return
        self.last_sent_text = text_to_send

    def _send_edit(self, max_retries=1):
        if not self.is_active:
            return
        with self._lock:
            text = strip_br_markup(self.full_text.strip())
        if not text:
            return
        if self.message_id is None:
            self._send_new_message(text, max_retries)
            return
        if text == self.last_sent_text:
            return
        self._send_legacy(text, max_retries)

    def _send_followup(self, text: str, max_retries: int = 2):
        if not text.strip():
            return None
        self.sent_segments.append(text)
        message_id = self._next_message_id
        self._next_message_id += 1
        self._remember_sent_message(message_id)
        return message_id

    def finalize_with_text(self, final_text):
        result = super().finalize_with_text(final_text)

        self.sent_segments.insert(0, self.last_sent_text)
        return result

    def delete_message(self):
        self.deleted = True
        self.is_active = False
        return True

    def withdraw(self):
        self.deleted = True
        self.is_active = False
        self.sent_segments.clear()
        self.sent_message_ids.clear()
        self.message_id = None
        self.full_text = self.stream_buffer = self.raw_stream_buffer = self._pending = ""
        return True


def _make_streamer(chat_id):
    if SMOKE_MODE:
        streamer = _SmokeStreamer(None, chat_id)
        _smoke_record["streamer"] = streamer
        return streamer
    return TelegramStreamer(TELEGRAM_TOKEN, chat_id)


def _write_smoke_output(error: str | None = None) -> None:
    """冒烟模式收尾：把本轮输出写入 TENSHI_SMOKE_OUT（JSON）。非冒烟模式直接返回。"""
    if not SMOKE_MODE:
        return
    out_path = os.getenv("TENSHI_SMOKE_OUT") or ""
    if not out_path:
        return
    try:
        rec = dict(_smoke_record)
        streamer = rec.pop("streamer", None)
        if streamer is not None:
            rec["stream_buffer"] = getattr(streamer, "stream_buffer", "") or ""
            rec["raw_stream_buffer"] = getattr(streamer, "raw_stream_buffer", "") or ""
            rec["sent_segments"] = list(getattr(streamer, "sent_segments", []) or [])
            rec["streamer_deleted"] = bool(getattr(streamer, "deleted", False))
        rec["error"] = error
        with open(out_path, "w", encoding="utf-8") as f:
            json.dump(rec, f, ensure_ascii=False, indent=2, default=str)
    except Exception as e:
        logger.error(f"[smoke] 写出冒烟结果失败：{format_exception_inline(e)}")


def _extract_inline_thinking_tags(text: str) -> tuple[str, str]:
    """从正文中剥离所有 thinking 标签块，返回 (净化后正文, 合并后的标签内文)。"""
    if not isinstance(text, str) or not text:
        return text or "", ""
    extracted_parts: list[str] = []
    cleaned = text
    for open_tag in ("<thinking>", "<think>"):
        close_tag = "</" + open_tag[1:]
        while open_tag in cleaned and close_tag in cleaned:
            start_idx = cleaned.find(open_tag)
            end_idx = cleaned.find(close_tag, start_idx + len(open_tag))
            if end_idx < 0:
                break
            inner = cleaned[start_idx + len(open_tag) : end_idx].strip()
            if inner:
                extracted_parts.append(inner)
            cleaned = cleaned[:start_idx] + cleaned[end_idx + len(close_tag) :]
    return cleaned.strip(), "\n\n".join(extracted_parts).strip()


def _append_model_thinking(existing: str, addition: str) -> str:
    addition = (addition or "").strip()
    if not addition:
        return (existing or "").strip()
    base = (existing or "").strip()
    return addition if not base else f"{base}\n\n{addition}"


def _unpack_model_call_result(result) -> tuple:
    """(response_text, thinking_text, had_tool_calls)"""
    if isinstance(result, tuple) and len(result) >= 3:
        return result[0], result[1], bool(result[2])
    if isinstance(result, tuple) and len(result) == 2:
        return result[0], result[1], False
    return result, "", False


_REPLY_END_HANZI_OR_LETTER_RE = re.compile(r"[\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaffA-Za-z]$")


def _reply_ends_with_hanzi_or_letter(text: str) -> bool:
    """回复以汉字或英文字母结尾（未以标点收尾）时返回 True。"""
    t = (text or "").strip()
    if not t:
        return False
    return bool(_REPLY_END_HANZI_OR_LETTER_RE.search(t))


def _reply_continue_max_rounds() -> int:
    try:
        v = int(getattr(tenshi_config, "REPLY_CONTINUE_MAX_ROUNDS", 3) or 3)
    except Exception:
        v = 3
    return max(1, min(10, v))


def _continue_incomplete_reply(
    *,
    provider: str,
    model_id: str,
    system_prompt: str,
    claude_system,
    messages_payload: list,
    partial_text: str,
    filtered_claude_tools,
    tenshi_note_write_ids: set,
) -> str:
    """
    对未写完的回复做续写：追加 assistant 片段 + 续写指令，
    再调同一模型续写，返回拼接后的完整回复。
    若续写后仍以汉字/英文字母结尾，则继续追加，最多 _reply_continue_max_rounds() 轮。
    注意：续写不流式输出（streamer=None），避免与已流式正文产生拼接不一致；
    最终由主流程用完整结果重写 Telegram 消息。
    """
    current = (partial_text or "").strip()
    max_rounds = _reply_continue_max_rounds()
    for _round in range(max_rounds):
        payload = copy.deepcopy(list(messages_payload or []))
        payload.append({"role": "assistant", "content": current})
        payload.append({"role": "user", "content": tenshi_config.REPLY_CONTINUE_USER_MESSAGE})

        try:
            if provider == "claude":
                result = _run_claude_model_chain(
                    model_ids=[model_id],
                    system_prompt=claude_system,
                    messages_payload=payload,
                    streamer=None,
                    filtered_claude_tools=filtered_claude_tools,
                    tenshi_note_write_ids=tenshi_note_write_ids,
                    stream_callback=None,
                )
            else:
                result = _run_path_first_provider(
                    provider_name=provider,
                    model_ids=[model_id],
                    system_prompt=system_prompt,
                    messages_payload=payload,
                    streamer=None,
                    filtered_claude_tools=filtered_claude_tools,
                    tenshi_note_write_ids=tenshi_note_write_ids,
                )
        except Exception as e:
            logger.warning(
                f"Reply continuation via {provider}/{model_id} failed: {format_exception_inline(e)}"
            )
            break

        cont_text, _cont_thinking, _cont_had_tools = _unpack_model_call_result(result)
        cont_text = (cont_text or "").strip()
        if not cont_text:
            break
        current = f"{current.rstrip()}\n{cont_text}".strip()
        if not _reply_ends_with_hanzi_or_letter(current):
            break

    return current


rag_engine = TenshiRAG()


from config.prompts import (
    CLAUDE_CORE_TOOLS,
    CLAUDE_EXTENDED_TOOLS,
    CLAUDE_TOOLS,
    MEMORY_IMAGE_CONTEXT_HEADER,
    MEMORY_SHARED_EXPERIENCE_HEADER,
    MEMORY_WORLD_HISTORY_HEADER,
    MEMORY_WORLD_HISTORY_LOCAL_HEADER,
    NO_SEND_REPLY_NOTE,
    REPLY_TIMESTAMP_PREFIX_SYSTEM_NOTE,
    SEARCH_AGENT_SUMMARY_USER_TEMPLATE,
    SEARCH_KEYWORD_REFINE_SYSTEM_PROMPT,
    SEARCH_KEYWORD_REFINE_USER_TEMPLATE,
    TOOL_ARGS_PARSE_ERROR_OPENAI_TEMPLATE,
    TOOL_ARGS_PARSE_ERROR_TEMPLATE,
    TOOL_LIMIT_SYSTEM_NOTICE,
)


def _claude_tools_to_openai_tools(claude_tools):
    """
    Convert Claude-style tool specs to OpenAI-compatible `tools` schema.
    Used for Grok tool calling (OpenAI client compatibility layer).
    """
    openai_tools = []
    for t in claude_tools or []:
        parameters = t.get("input_schema") or {"type": "object", "properties": {}}
        openai_tools.append(
            {
                "type": "function",
                "function": {
                    "name": t.get("name"),
                    "description": t.get("description", ""),
                    "parameters": parameters,
                },
            }
        )
    return openai_tools


GROK_TOOLS = _claude_tools_to_openai_tools(CLAUDE_TOOLS)


def search_memory(query: str):
    """
    搜索本地记忆和过去的聊天记录。
    Use this tool to search for past conversations, shared memories, and knowledge base entries.
    """
    logger.info(f"Executing search_memory tool with query: {query}")
    result = rag_engine.search_local(query)
    logger.info(f"search_memory returned {len(result)} chars.")
    return result


def search_web(query: str):
    """
    Search the internet for real-time information, world history, facts, or news.
    Use this tool when you need external information not present in your memory.
    """
    logger.info(f"Executing search_web tool with query: {query}")
    result = rag_engine.search_web(query)
    logger.info(f"search_web returned {len(result)} chars.")
    return result


DIARY_ARCHIVE_PREFIX = "tenshi_diary-"
_DIARY_MONTH_RE = re.compile(r"^\d{4}-(?:0[1-9]|1[0-2])$")
_DIARY_DAY_ID_RE = re.compile(r"^\d{4}-(?:0[1-9]|1[0-2])-\d{2}$")


def _tenshi_note_path() -> str:
    return os.path.join(tenshi_config.PROJECT_ROOT, "Tenshi.json")


def _tenshi_diary_archive_dir() -> str:
    """日记月归档目录。必须跟着 PROJECT_ROOT 动态走（测试会改临时目录）。"""
    return os.path.join(tenshi_config.PROJECT_ROOT, "data", "archive")


def _diary_entry_month(entry) -> str | None:
    """日记条目所属月份（YYYY-MM）；旧式/非法 id 返回 None，留在根文件里不丢。"""
    _id = entry.get("id") if isinstance(entry, dict) else None
    if isinstance(_id, str) and _DIARY_DAY_ID_RE.match(_id):
        return _id[:7]
    return None


def _tenshi_diary_archive_paths() -> list[tuple[str, str]]:
    """列出已有的月归档（新月份在前）。同月同时有 .json 与 .json.gz 时优先 .json。"""
    archive_dir = _tenshi_diary_archive_dir()
    if not os.path.isdir(archive_dir):
        return []
    found: dict[str, str] = {}
    for path in sorted(glob.glob(os.path.join(archive_dir, DIARY_ARCHIVE_PREFIX + "*.json*"))):
        name = os.path.basename(path)
        if name.endswith(".json.gz"):
            month = name[len(DIARY_ARCHIVE_PREFIX):-len(".json.gz")]
            gz = True
        elif name.endswith(".json"):
            month = name[len(DIARY_ARCHIVE_PREFIX):-len(".json")]
            gz = False
        else:
            continue
        if not _DIARY_MONTH_RE.match(month):
            continue
        # 优先未压缩的 .json：按月归档与对话记录一样保留两份，读 JSON 更快、也方便手查。
        if month not in found or (not gz and found[month].endswith(".gz")):
            found[month] = path
    return sorted(found.items(), key=lambda kv: kv[0], reverse=True)


def _write_text_atomic(path: str, text: str) -> None:
    tmp = f"{path}.tmp.{os.getpid()}.{threading.get_ident()}"
    try:
        with open(tmp, "w", encoding="utf-8") as f:
            f.write(text)
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            try:
                os.remove(tmp)
            except OSError:
                pass


def _write_diary_archive_month(month: str, entries: list) -> None:
    """原子写某个月的归档 JSON + .json.gz；内容没变就不重写，避免每次写日记都改写旧月份。"""
    archive_dir = _tenshi_diary_archive_dir()
    os.makedirs(archive_dir, exist_ok=True)
    json_path = os.path.join(archive_dir, f"{DIARY_ARCHIVE_PREFIX}{month}.json")
    gz_path = json_path + ".gz"
    payload = json.dumps(entries, ensure_ascii=False, indent=2)
    existing = None
    if os.path.exists(json_path):
        try:
            with open(json_path, "r", encoding="utf-8") as f:
                existing = f.read()
        except OSError:
            existing = None
    if existing != payload:
        _write_text_atomic(json_path, payload)
    if existing != payload or not os.path.exists(gz_path):
        tmp = f"{gz_path}.tmp.{os.getpid()}.{threading.get_ident()}"
        try:
            with open(tmp, "wb") as raw:
                # mtime=0 + 不写文件名：同样的内容得到同样的字节，git 里不会莫名抖动。
                with gzip.GzipFile(filename="", mode="wb", fileobj=raw, mtime=0) as gz:
                    gz.write(payload.encode("utf-8"))
            os.replace(tmp, gz_path)
        finally:
            if os.path.exists(tmp):
                try:
                    os.remove(tmp)
                except OSError:
                    pass


def _ensure_tenshi_note_exists() -> str:
    path = _tenshi_note_path()
    if not os.path.exists(path):
        # Create an empty plaintext note container.
        _save_tenshi_note_entries([])
    return path


def _note_tz():
    """北京时间（UTC+8，由运行时 TIMEZONE_OFFSET 决定）的 timezone 对象。"""
    return timezone(timedelta(hours=int(tenshi_config.TIMEZONE_OFFSET)))


def _note_now():
    return datetime.now(_note_tz())


def _load_tenshi_note_entries():
    """
    Load the diary: root Tenshi.json (newest month) + data/archive/tenshi_diary-YYYY-MM.json(.gz).
      Entry: { "id": "YYYY-MM-DD", "text": str }
    id 就是日记日（凌晨 4 点换日），不含时刻，也不存时间字段。
    The caller sees one merged list (newest-first), so read_note / system prompt / memory sync
    keep working across month boundaries. Same-id duplicates: root wins.
    """
    try:
        root_path = _ensure_tenshi_note_exists()
        sources = [("Tenshi.json", root_path)]
        for _month, archive_path in _tenshi_diary_archive_paths():
            sources.append((os.path.basename(archive_path), archive_path))

        out = []
        seen_ids = set()
        for label, path in sources:
            is_root = label == "Tenshi.json"
            err_prefix = "Failed to load Tenshi.json" if is_root else f"Failed to load Tenshi.json ({label})"
            try:
                if path.endswith(".gz"):
                    with gzip.open(path, "rt", encoding="utf-8") as f:
                        payload = f.read().strip()
                else:
                    with open(path, "r", encoding="utf-8") as f:
                        payload = f.read().strip()
            except Exception as e:
                return [], f"{err_prefix}: {e}"
            if not payload:
                continue
            try:
                obj = json.loads(payload)
            except Exception as e:
                return [], f"{err_prefix}: {e}"
            if not isinstance(obj, list):
                if is_root:
                    return [], "Invalid Tenshi.json payload (expected list)."
                return [], f"Invalid Tenshi.json payload ({label}, expected list)."
            for it in obj:
                if not isinstance(it, dict):
                    continue
                _id = it.get("id")
                _txt = it.get("text")
                if isinstance(_id, str) and isinstance(_txt, str):
                    if _id in seen_ids:
                        continue
                    seen_ids.add(_id)
                    out.append(it)
        out.sort(key=lambda e: str(e.get("id") or ""), reverse=True)
        return out, None
    except Exception as e:
        return [], f"Failed to load Tenshi.json: {e}"


def _save_tenshi_note_entries(entries):
    """
    保存整本日记（调用方传完整列表）：最新月份写根 Tenshi.json，更早月份写
    data/archive/tenshi_diary-YYYY-MM.json + .json.gz。无合法月份 id 的旧式条目留根，不丢。
    """
    try:
        path = _tenshi_note_path()
        if isinstance(entries, list):
            entries = [e for e in entries if isinstance(e, dict)]
        else:
            entries = []
        buckets: dict[str, list] = {}
        for it in entries:
            month = _diary_entry_month(it)
            if month:
                buckets.setdefault(month, []).append(it)
        newest_month = max(buckets) if buckets else None

        # 先写旧月份归档，再写根；中途失败时根还是旧的完整内容，不会丢日记。
        for month in sorted(buckets):
            if month == newest_month:
                continue
            _write_diary_archive_month(month, buckets[month])

        root_entries = [
            it for it in entries
            if (m := _diary_entry_month(it)) is None or m == newest_month
        ]
        # 可读格式（indent=2），字段名/值原样保留，不 sort_keys，避免改动既有条目。
        payload = json.dumps(root_entries, ensure_ascii=False, indent=2)
        _write_text_atomic(path, payload)
        return None
    except Exception as e:
        return f"Failed to save Tenshi.json: {e}"


# --- 日记：一天一页，凌晨 4 点换日 ---
# 只有当天那页能写/改；以前的日子只读。这样她留给以后的自己的是"那天发生了什么、我怎么想"，
# 而不是一条条"下次盯他××"的待办——后者每轮注入回来，就成了反复追问的锚点。
DIARY_DAY_CUTOVER_HOUR = 4
DIARY_ENTRY_MAX_CHARS = 1500


def _diary_day(dt: datetime | None = None) -> str:
    """dt（默认现在，北京时间）所属的日记日：凌晨 4 点前算前一天。"""
    dt = dt or _note_now()
    return (dt - timedelta(hours=DIARY_DAY_CUTOVER_HOUR)).strftime("%Y-%m-%d")


def _new_note_id(existing_ids: set[str]) -> str:
    """当天日记的 id（YYYY-MM-DD）。保留函数名以兼容旧调用。"""
    return _diary_day()


def _format_note_entries(entries, n: int):
    n = int(n or 7)
    n = max(1, min(60, n))
    window = entries[:n]
    today = _diary_day()
    lines = []
    for it in window:
        tag = "（今天，还能改）" if it.get("id") == today else ""
        txt = it["text"]
        if len(txt) > 3000:
            txt = txt[:3000].rstrip() + "……"
        lines.append(f"- [{it['id']}]{tag}\n{txt}".rstrip())
    return "\n\n".join(lines) if lines else "(empty)"


def _diary_day_label(day: str, today: str) -> str:
    try:
        d = datetime.strptime(day[:10], "%Y-%m-%d").date()
        t = datetime.strptime(today, "%Y-%m-%d").date()
    except ValueError:
        return day
    delta = (t - d).days
    if delta == 0:
        return "今天"
    if delta == 1:
        return "昨天"
    if delta == 2:
        return "前天"
    if 0 < delta < 7:
        return f"{delta}天前"
    return f"{d.month}月{d.day}日"


def _format_note_entries_relative(entries, n: int):
    """注入 system 用：最近 n 天的日记，用"今天/昨天/几天前"标日子。"""
    n = int(n or 2)
    n = max(1, min(60, n))
    today = _diary_day()
    lines = []
    for it in entries[:n]:
        txt = it.get("text")
        if not isinstance(txt, str):
            continue
        label = _diary_day_label(str(it.get("id") or ""), today)
        lines.append(f"- {label}\n{txt}".rstrip())
    return "\n\n".join(lines) if lines else "(empty)"


def _strip_note_text_leading_timestamp(text: str) -> str:
    """
    Strip model-added leading timestamp prefix like:
    "2026-03-21 19:43 — ..."
    """
    if not isinstance(text, str):
        return ""
    s = text.strip()
    return re.sub(
        r"^\d{4}-\d{2}-\d{2}\s+\d{2}:\d{2}(?::\d{2})?\s*[—\-–]\s*",
        "",
        s,
        count=1,
    ).strip()


def _note_text_prefix_50(text: str) -> str:
    """Normalize and return first 50 chars for duplicate guard."""
    return _strip_note_text_leading_timestamp(text)[:50]


_NOTE_ADD_DEDUPE_RECENT_N = 10


def _recent_note_prefix50_set(entries, n: int = _NOTE_ADD_DEDUPE_RECENT_N) -> set[str]:
    """Prefixes (first 50 chars, normalized) of the n newest entries for add-time dedupe."""
    out: set[str] = set()
    if not isinstance(entries, list) or n <= 0:
        return out
    for e in entries[:n]:
        if not isinstance(e, dict):
            continue
        p = _note_text_prefix_50(e.get("text") or "")
        if p:
            out.add(p)
    return out


def _format_notes_for_date_prefixes(entries, date_prefixes: set[str], max_chars: int = 8000) -> str:
    """
    Format all diary pages whose `id` starts with any `YYYY-MM-DD` prefix.
    We keep only the date (not the id key) and the text.
    """
    if not entries or not date_prefixes:
        return ""

    matched = []
    for it in entries:
        _id = (it or {}).get("id")
        if isinstance(_id, str) and any(_id.startswith(dp) for dp in date_prefixes):
            matched.append(it)

    if not matched:
        return ""

    parts = []
    cur_len = 0
    for it in matched:
        day = (it or {}).get("id")
        txt = it.get("text")
        if not isinstance(day, str) or not isinstance(txt, str):
            continue
        block = f"[{day}]\n{txt.strip()}"
        if cur_len + len(block) + 2 > max_chars:
            parts.append("...（因长度限制仅保留了部分碎碎念）...")
            break
        parts.append(block)
        cur_len += len(block) + 2

    return "\n\n".join(parts)


def load_flashback_diary():
    with FileLock(tenshi_config.LOCK_FILE_PATH, timeout=10):
        pages, error = _load_tenshi_note_entries()
    return [] if error else pages


def format_private_notes_for_system_prompt(n: int = 5) -> str:
    """Read Tenshi.json (plaintext) and format the n newest entries for SYSTEM_PROMPT_TEMPLATE injection."""
    if not isinstance(n, int) or n <= 0:
        return ""
    n = max(1, min(200, int(n or 3)))
    try:
        with FileLock(tenshi_config.LOCK_FILE_PATH, timeout=10):
            entries, err = _load_tenshi_note_entries()
        if err:
            return f"（抽屉暂时打不开：{err}）"
        if not entries:
            return "（日记本还是空的。）"
        return _format_note_entries_relative(entries, n)
    except Exception as e:
        return f"（抽屉暂时打不开：{e}）"


def read_note(n: int = 20):
    """
    Read Tenshi.json (plaintext, project root). Create it if missing.
    """
    try:
        with FileLock(tenshi_config.LOCK_FILE_PATH, timeout=10):
            entries, err = _load_tenshi_note_entries()
        if err:
            return f"[TOOL RESULT: read_note]\nError: {err}"
        return f"{tenshi_config.READ_NOTE_RESULT_HEADER}{_format_note_entries(entries, n)}"
    except Exception as e:
        logger.error(f"read_note failed: {format_exception_inline(e)}")
        return f"Error reading Tenshi.json: {e}"


def note_patch(operations: list, read_n: int = 3):
    """写当天的日记（Tenshi.json，一天一页）；以前的日子只读。

    op=write 覆盖今天整页；op=append 往今天那页后面接一段。
    兼容旧调用：add → append；update 只在 id 是今天时生效（等同 write）；delete 一律拒绝。
    """
    try:
        if not isinstance(operations, list):
            operations = []

        with FileLock(tenshi_config.LOCK_FILE_PATH, timeout=10):
            entries, err = _load_tenshi_note_entries()
            if err:
                return f"[TOOL RESULT: note_patch]\nError: {err}"

            today = _diary_day()
            page = next((e for e in entries if isinstance(e, dict) and e.get("id") == today), None)
            applied = []
            refused = []
            for op in operations:
                if not isinstance(op, dict):
                    continue
                kind = (op.get("op") or "").strip().lower()
                text = op.get("text")
                if kind == "add":
                    kind = "append"
                if kind == "update":
                    if op.get("id") not in (None, "", today):
                        refused.append(f"{op.get('id')}：以前的日子不能改")
                        continue
                    kind = "write"
                if kind == "delete":
                    refused.append("日记不能删")
                    continue
                if kind not in ("write", "append") or not isinstance(text, str):
                    continue
                cleaned = _strip_note_text_leading_timestamp(text)
                if not cleaned:
                    continue
                if kind == "append" and page is not None:
                    old = page.get("text") or ""
                    if _note_text_prefix_50(cleaned) and _note_text_prefix_50(cleaned) in old:
                        refused.append("这段今天已经写过了")
                        continue
                    new_text = f"{old.rstrip()}\n\n{cleaned}" if old.strip() else cleaned
                else:
                    new_text = cleaned
                if len(new_text) > DIARY_ENTRY_MAX_CHARS:
                    refused.append(
                        f"今天这页太长了（{len(new_text)} 字，上限 {DIARY_ENTRY_MAX_CHARS}），用 write 整理成一页再写"
                    )
                    continue
                if page is None:
                    page = {"id": today, "text": new_text}
                    entries.insert(0, page)
                else:
                    page["text"] = new_text
                applied.append({"op": kind, "id": today})

            if applied:
                entries.sort(key=lambda e: str(e.get("id") or ""), reverse=True)
                save_err = _save_tenshi_note_entries(entries)
                if save_err:
                    return f"[TOOL RESULT: note_patch]\nError: {save_err}"

        refused_line = f"未写入：{'；'.join(refused)}\n" if refused else ""
        return (
            "[TOOL RESULT: note_patch]\n"
            + (tenshi_config.NOTE_PATCH_SAVED_LINE if applied else tenshi_config.NOTE_PATCH_EMPTY_LINE)
            + refused_line
            + "---\n"
            + f"applied={json.dumps(applied, ensure_ascii=False)}\n\n"
            + f"{_format_note_entries(entries, read_n)}"
        )
    except Exception as e:
        logger.error(f"note_patch failed: {format_exception_inline(e)}")
        return f"Error patching Tenshi.json: {e}"


def _extract_note_patch_written_ids(tool_result_content):
    """
    Parse note_patch tool result and return ids that were added/updated this round.
    note_patch returns a string containing a line like:
      applied=[{"op": "add", "id": "..."} ...]
    """
    if not isinstance(tool_result_content, str):
        return set()
    try:
        m = re.search(r"applied=(\[[^\n]*\])", tool_result_content)
        if not m:
            return set()
        applied = json.loads(m.group(1))
        out = set()
        if not isinstance(applied, list):
            return set()
        for it in applied:
            if not isinstance(it, dict):
                continue
            op = (it.get("op") or "").strip().lower()
            _id = it.get("id")
            if op in ("add", "update", "write", "append") and isinstance(_id, str) and _id.strip():
                out.add(_id.strip())
        return out
    except Exception:
        return set()


def _format_project_tree_and_purpose(max_depth: int = 3) -> str:
    base_dir = tenshi_config.PROJECT_ROOT
    prune_dirs = {".git", "__pycache__", "node_modules", ".venv", "venv", ".pytest_cache"}
    prune_files = {".DS_Store"}

    purpose_notes = {
        "src/telegram_tenshi_logger.py": "Telegram 入口处理器。负责校验/识别来信用户、解析消息携带的定位/附件、把本次对话追加/更新到 data/tenshi_log.json（带文件锁防并发冲突），再以子进程方式运行 src/tenshi_reply.py 生成回复并把结果回传到 Telegram，同时保留调试/备份产物。",
        "src/perception_layer.py": "天子“感知层”触发逻辑。根据上次互动时间、静默时长、随机触发概率、以及外部上下文（例如天气、最近 Git 提交摘要等）构造“是否开口/保持沉默”的判断提示，必要时调用 LLM 生成主动消息，并把感知触发结果/日志写回对话日志，供后续总结与检索使用。",
        "src/weather_utils.py": "天气信息获取与格式化工具。优先读取私密仓 data/weather_context.json 中由定时任务持久化的自然语言天气快照；中国内地走和风天气 JWT 接口（实时/小时/日预报、CN AQI、天气预警，见 src/qweather.py），其他地区保持 OpenWeatherMap，并保留在线兜底；供感知层与回复生成使用。",
        "src/tenshi_config.py": "全局配置与提示词/工具规范中心。集中定义项目根目录、关键文件路径、模型优先级、长期记忆与日志保留策略；同时保存大量 SYSTEM_PROMPT_TEMPLATE、意图分析与总结模板、以及把“项目结构树/引导说明”作为 tool 输出的格式化规则与工具声明内容。",
        "src/log_update.py": "后台“日志总结/知识库合并/内存同步”主流程。把 tenshi_log.json 的对话按分段策略总结、用 DeepSeek 为缺失分数消息打重要性分数（CHAT_IMPORTANCE_RUBRIC_V1），再把新增/汇总信息通过智能 JSON merge/patch 方式写入 knowledge_base.json，并同步到 SQLite 长期记忆系统；最后执行必要的 Git 提交与归档。",
        "src/grok_modules.py": "OpenAI 兼容路由/NSFW 能力封装：call_grok / call_gpt / call_gpt_with_tools / call_magmarouter / call_openrouter 与合并“前置分流+对话分级” run_pre_dialog_routing（GPT-6.2 Sol(gpt-6.2-sol)→Gemini Decision 2(OpenRouter)→Claude Haiku→Gemini Lite→Grok→MagmaRouter→OpenRouter→DeepSeek 逐级容灾；每个 provider 内部走 代理→OpenRouter→官方），以及 NSFW 检测与 SFW 改写等。",
        "src/glm_modules.py": "GLM（智谱 / Z.ai）封装：走**官方 zai-sdk**（ZhipuAiClient），不是 OpenAI 兼容层。call_glm（纯文本）/ call_glm_with_tools（主对话工具循环，原生 tool_calls + 流式）/ glm_generate_json（结构化输出）；thinking 恒开启、思考强度由 reasoning_effort（low/high/max）控制。主对话 high 档（glm-5.3）与 low 档随机池（glm-5.3-flash）都从这里调用。",
        "src/tenshi_memory_manager.py": "长期记忆 SQLite + 向量检索管理器。负责初始化/维护数据库表、把“事件/共享经验/聊天内容”写入并做去重（用内容哈希等机制保证幂等）、管理 FAISS 向量索引与 embedding 缓存、提供混合检索（向量相似 + 关键词/FTS5）并按类型过滤与配额返回；同时提供回收/对账/修剪策略（例如清理孤儿向量、按重要性与保留天数裁剪聊天记忆）。",
        "src/migrate_memory.py": "从旧 JSON 体系迁移到 SQLite 记忆系统的脚本。支持在迁移时选择重建 embedding cache、清空旧库并重新导入 knowledge_base.json / tenshi_log.json 中的关键字段，再生成对应的向量与索引，让新旧两套数据体系对齐。",
        "src/rag_modules.py": "RAG（检索增强生成）模块实现。以 TenshiRAG 形式聚合：加载本地知识源（长期知识库、世界历史、历史/日志）、生成或缓存嵌入向量、执行本地检索与（必要时）网络检索，然后把检索结果拼装成可直接注入提示词的上下文块；从而让回复生成阶段具备“可引用的记忆/事实”。",
        "src/tenshi_utils.py": "跨模块通用工具集合。提供 JSON 清洗/字段裁剪、日志排序与“确保最新在前”等一致性处理、文件锁 FileLock 以避免并发写损坏、以及与加密相关的密钥获取与对内容进行加密/解密的封装；还包含与聊天记忆格式化、LLM trace 追加等相关的辅助函数。",
        "src/tenshi_reply.py": "核心回复编排与 LLM 调用引擎。根据当前用户输入与聊天上下文构建消息载荷，启动 RAG 检索（必要时还会走搜索代理链）、暴露并执行 tool（如读取笔记/更新笔记/读项目结构树等），对 Claude/Gemini 分别处理各自的工具循环与重试策略，并把生成结果流式回传给 Telegram 使用者；同时会对“私密笔记加密存储/读取”“NSFW 重写/安全处理”的链路做集成，最终把本轮对话写回 data/tenshi_log.json。",
        "scripts/clean_tenshi_log.py": "清理 tenshi_log.json 的维护脚本。递归去除空值/无效字段（例如 None、空字符串、特定占位值），并使用原子写策略减少损坏风险，让日志 JSON 更干净，便于后续总结与解析。",
        "scripts/inspect_tenshi_memory_db.py": "SQLite 记忆库检查/重建/验证脚本。可重建（调用迁移脚本流程）并执行校验：检查表是否存在、计数与类型是否合理、非聊天重要性约束、向量/引用是否出现孤儿等，用于定位记忆系统一致性问题。",
        "scripts/rescore_chat_importance.py": "聊天重要性重打分脚本。按批次读取日志消息、调用 DeepSeek 的重要性评分逻辑更新 importance_score，然后把结果写回 tenshi_log.json 与 SQLite 记忆库，并触发必要的修剪/清理策略以保持记忆规模与保留规则。",
        "scripts/cleanup_memory_db.py": "记忆库维护/清理脚本。对 SQLite 中的经验与事件做去重与对账（reconcile/dedupe/reconcile_events 等），并处理 embedding cache 的一致性或孤儿清理，确保向量索引与结构化知识的对应关系正确。",
        "scripts/tenshi_notes_crypto.py": "私密笔记加密/解密的开发工具。把 Tenshi.json 的加密 JSON 与可读的 Markdown 之间互转，保证离线编辑时仍能使用运行时同一套加密方案；用于开发者手工维护笔记内容。",
        "data/knowledge_base.json": "长期知识库（结构化记忆总仓）。包含用户身份事实、身体/偏好信息、关系动态（昵称等）、叙事记忆（显著事件/共享经验索引）、运维/承诺相关的 operational log、以及 Telegram 最新定位 user_location（经纬度+逆地理地名）；由 log_update.py 持续更新，定位由 telegram 入口单独写入，并被 RAG 检索读取。",
        "data/world_history.json": "世界历史/百科类本地知识源。按 history 与 encyclopedia 两个集合存储事实条目（当前可为空），供 RAG 在需要“外部常识/背景知识”时检索补充。",
        "data/tenshi_log.json": "对话日志主数据文件。以数组形式保存每个 conversation_id 的聊天记录；每条消息包含用户输入、天子输出、定位/附件信息、是否触发感知层、总结标记、重要性分数、以及图片分析结果等；由 telegram_tenshi_logger.py 追加，由 log_update.py 归并总结，并被内存系统迁移/检索使用。",
        ".github/workflows/manual_db_update.yml": "手动触发的数据库迁移/更新工作流。用于在维护场景下运行迁移脚本（src/migrate_memory.py 或等价流程），并把生成的数据库/日志作为 artifact 上传，同时把更新后的内容提交回仓库并推送。",
        ".github/workflows/schedule_update.yml": "总结工作流（日常由 Calling 仓库每小时在北京时间 22:11–07:11 触发）。运行 src/log_update.py：仅在本地 22:00–08:00 且最近 45 分钟无有效对话时总结昨天记忆日，更新 KB/SQLite，成功后才推进 summary_cursor 并提交推送。",
        ".github/workflows/perception_trigger.yml": "感知层触发工作流。通过 repository_dispatch 或手动 dispatch 触发 src/perception_layer.py（可带 --force），把感知生成与日志更新写回仓库，并发控制以避免与其他并发任务冲突。",
        ".github/workflows/docker-build.yml": "Docker 镜像构建发布工作流。根据 requirements.txt 变化或手动触发，构建并推送项目的 Docker 镜像到 GitHub 容器注册表，供其他工作流或部署使用。",
        ".github/workflows/telegram_webhook.yml": "Telegram Webhook 入口工作流。接收外部 webhook 的 client_payload（消息文本、chat_id、user_id、附件等），把这些字段注入环境变量后运行 src/telegram_tenshi_logger.py 完成处理；随后上传备份 artifacts，并把必要的更新提交/推送到仓库。",
    }

    lines = []
    lines.append("[PROJECT STRUCTURE TREE]")
    lines.append(f"Project root: {base_dir}")
    lines.append("")

    for cur, dirs, files in os.walk(base_dir, followlinks=True):
        rel = os.path.relpath(cur, base_dir)
        depth = 0 if rel == "." else rel.count(os.sep) + 1
        if depth > max_depth:
            dirs[:] = []
            continue

        dirs[:] = [d for d in dirs if d not in prune_dirs]
        indent = "  " * depth
        if rel != ".":
            lines.append(f"{indent}{os.path.basename(cur)}/")

        for f in sorted(files):
            if f in prune_files:
                continue
            rel_file = f if rel == "." else os.path.join(rel, f)
            rel_file_key = rel_file.replace("\\", "/")
            note = purpose_notes.get(rel_file_key)
            if note:
                lines.append(f"{indent}  {f}  # {note}")
            else:
                lines.append(f"{indent}  {f}")

    lines.append("")
    lines.append("[FILE PURPOSE GUIDE]")
    lines.append(
        "- 注释：树里每个“已预置短注”的文件会在名称后用 `#` 标出用途；未标注则表示未配置短注。"
    )
    lines.append("")
    lines.append("[HOW TO USE read_config_file]")
    lines.append("- Call once with no 'path' to view this tree.")
    lines.append("- Then call again with a specific relative 'path' (one file per call).")
    lines.append("- Hard limit: max 3 calls per reply turn.")
    return "\n".join(lines)


def read_config_file(path: str = None, truncate: bool = False):
    """
    Inspect a file within the project root.
    If path is None/empty, return a project tree + usage guide first.
    """
    logger.info(
        f"Executing read_config_file tool (Breaking the 5th Wall)... path={path} Truncate={truncate}"
    )
    try:
        req_path = (path or "").strip()
        if not req_path:
            guide = _format_project_tree_and_purpose(max_depth=3)
            return f"[TOOL RESULT: read_config_file]\n---\n{guide}"

        base_dir = os.path.abspath(tenshi_config.PROJECT_ROOT)
        target = os.path.abspath(os.path.join(base_dir, req_path))
        if os.path.commonpath([base_dir, target]) != base_dir:
            return (
                "[TOOL RESULT: read_config_file]\n"
                "Error: Path is outside project root. Provide a relative path within the project."
            )
        if not os.path.exists(target) or not os.path.isfile(target):
            logger.error("read_config_file failed: File not found.")
            return f"[TOOL RESULT: read_config_file]\nError: File not found: {req_path}"

        with open(target, "r", encoding="utf-8") as f:
            content = f.read()

        if not truncate:
            body_text = (
                (tenshi_config.READ_CONFIG_FILE_RESULT or "")
                .replace("{path}", req_path)
                .replace("{content}", content)
            )
            final_output = "[TOOL RESULT: read_config_file]\n" + body_text
            logger.info(
                f"read_config_file success. Full content returned. Size: {len(final_output)} chars."
            )
            return final_output

        head_chars = 60_000
        tail_chars = 20_000
        if len(content) <= head_chars + tail_chars:
            body = content
        else:
            body = (
                content[:head_chars] + "\n\n... [TRUNCATED MIDDLE] ...\n\n" + content[-tail_chars:]
            )

        body_text = (
            (tenshi_config.READ_CONFIG_FILE_TRUNCATED_BODY or "")
            .replace("{path}", req_path)
            .replace("{content}", body)
        )
        final_output = "[TOOL RESULT: read_config_file (Truncated)]\n" + body_text
        logger.info(
            f"read_config_file success. Content truncated. Size: {len(final_output)} chars."
        )
        return final_output
    except Exception as e:
        logger.error(f"read_config_file failed: {format_exception_inline(e)}")
        return f"Error reading config file: {e}"


def schedule_perception(
    note: str = "",
    trigger_at: str = "",
    interval_minutes: int = 0,
    interval_hours: int = 0,
    entries: list | None = None,
):
    """登记定时感知触发队列（本仓库 system/perception_schedule.json + KV）。"""
    logger.info("Executing schedule_perception tool")
    return _schedule_perception_impl(
        note=note,
        trigger_at=(trigger_at or "").strip() or None,
        interval_minutes=int(interval_minutes) if interval_minutes else None,
        interval_hours=int(interval_hours) if interval_hours else None,
        entries=entries,
    )


def read_skill(skill_id: str):
    """Load extended skill manual (markdown) for complex tools."""
    from tenshi_skills import read_skill as _read_skill_impl

    logger.info(f"Executing read_skill tool: {skill_id}")
    return _read_skill_impl(skill_id)


def fetch_url(url: str, output_format: str = "auto", max_chars: int = None):
    """Fetch HTTP(S) URL content as text (html/md/txt/json)."""
    from fetch_tools import fetch_url_tool

    logger.info(f"Executing fetch_url tool: {url}")
    return fetch_url_tool(url=url, format=output_format or "auto", max_chars=max_chars)


def _dispatch_tenshi_tool(
    name: str,
    args: dict | None,
    state: ToolLoopState,
) -> str:
    return execute_tenshi_tool(
        name,
        args,
        state,
        search_memory_fn=search_memory,
        search_web_fn=search_web,
        read_config_file_fn=read_config_file,
        read_note_fn=read_note,
        note_patch_fn=note_patch,
        schedule_perception_fn=schedule_perception,
        extract_note_ids_fn=_extract_note_patch_written_ids,
    )


GEMINI_TOOL_FUNCS = [
    read_note,
    note_patch,
    schedule_perception,
    read_skill,
    search_memory,
    search_web,
    fetch_url,
    read_config_file,
]


assert_tool_params_annotated(GEMINI_TOOL_FUNCS)


try:
    GEMINI_TOOLS = [types.Tool.model_validate(build_gemini_tool_declarations(CLAUDE_TOOLS))]
except Exception as e:
    raise ToolDeclarationError(f"Gemini 工具声明构建失败，回复链无法启动：{e}") from e


def run_search_agent(
    query, history_context, intent_type="both", search_keywords=None, intent_data=None
):
    """
    搜索特工：
    - 检索层：优先 Tavily Search API，失败则 ddgs 兜底（由 rag_engine.search_web 实现）
    - 总结层：使用 DeepSeek 思考模式汇总检索结果（不走 Gemini tool calling）
    """
    logger.info(f"【搜索特工启动】意图: {intent_type}, 关键词: {query}")

    intent_data = intent_data or {}
    policy = intent_data.get("policy") or {}
    allow_worldview_wikis = policy.get("allow_worldview_wikis")
    prefer_web_general = policy.get("prefer_web_general")
    blocked_sites = policy.get("blocked_sites") or []

    if prefer_web_general is True and intent_type == "history":
        intent_type = "web_search"

    if allow_worldview_wikis is None:
        allow_worldview_wikis = intent_type in ["history", "both"]

    def _do_search(sq: str, top_k: int, region: str):
        try:
            res = rag_engine.search_web(sq, top_k=top_k, region=region)
            if not res:
                return ""

            if (
                "No web search results" in res
                or "Search failed" in res
                or "Web search failed" in res
            ):
                return ""
            return res
        except Exception as e:
            logger.error(f"Search error: {format_exception_inline(e)}")
            return ""

    def _apply_blocked_sites(sq: str) -> str:
        if not blocked_sites:
            return sq

        for s in blocked_sites:
            s = (s or "").strip()
            if not s:
                continue
            if s.startswith("site:") or s.startswith("-site:"):
                sq += f" {s}"
            else:
                sq += f" -site:{s}"
        return sq

    entry_name_candidates = policy.get("entry_name_candidates") or []
    if not entry_name_candidates and search_keywords:
        entry_name_candidates = [k for k in search_keywords if isinstance(k, str) and k.strip()]

    def _jp_like(s: str) -> bool:
        """
        Heuristic: likely Japanese (prefer for JP dictionaries).
        - True if contains kana (hiragana/katakana)
        - False if pure ASCII (e.g. English keywords)
        - Weak signal: kanji + Japanese-specific marks (々, ヶ/ヵ, ー)
        """
        s = s or ""
        if not s:
            return False
        if re.fullmatch(r"[\x00-\x7F]+", s):
            return False
        if re.search(r"[\u3040-\u30ff]", s):
            return True
        has_kanji = bool(re.search(r"[\u4e00-\u9fff]", s))
        has_jp_marks = bool(re.search(r"[\u3005\u30fc\u30f5\u30f6]", s))
        return has_kanji and has_jp_marks

    def _refine_keywords(current_evidence: str, tried_terms, target: str) -> dict:
        """
        Ask DeepSeek to propose better keywords before escalating retries.
        target: "history" | "web_search" | "both"
        """
        tz = timezone(timedelta(hours=tenshi_config.TIMEZONE_OFFSET))
        now_str = datetime.now(tz).strftime("%Y-%m-%d %H:%M:%S")
        system_p = SEARCH_KEYWORD_REFINE_SYSTEM_PROMPT
        user_p = SEARCH_KEYWORD_REFINE_USER_TEMPLATE.format(
            now_str=now_str,
            target=target,
            query=query,
            history_context=(history_context or "")[:600],
            policy_json=json.dumps(policy, ensure_ascii=False),
            tried_terms=tried_terms,
            current_evidence=(current_evidence or "")[:1200],
        )
        try:
            txt = _auxiliary_llm_text(system_p, user_p, agent_complex=True)
            if not txt:
                return {}
            txt = txt.strip()
            try:
                return json.loads(txt)
            except Exception:
                m = re.search(r"(\{[\s\S]*\})", txt)
                if m:
                    return json.loads(m.group(1))
        except Exception as e:
            logger.warning(f"Keyword refine failed: {format_exception_inline(e)}")
        return {}

    def _collect_evidence(worldview_terms, web_terms, web_terms_ja) -> str:
        return _parallel_search_evidence(
            _do_search,
            _apply_blocked_sites,
            web_terms,
            web_terms_ja,
            intent_type,
            max_workers=_PRE_REPLY_PARALLEL_WORKERS,
            worldview_terms=worldview_terms,
            allow_worldview_wikis=allow_worldview_wikis,
            query=query,
        )

    worldview_terms = entry_name_candidates[:4] if entry_name_candidates else [query]

    worldview_terms = sorted(worldview_terms, key=lambda s: 0 if _jp_like(s) else 1)

    web_terms = []
    if isinstance(query, str) and query.strip():
        web_terms.append(query.strip())
    if search_keywords:
        for k in search_keywords:
            if isinstance(k, str) and k.strip() and k.strip() not in web_terms:
                web_terms.append(k.strip())
    web_terms = web_terms[:5]
    web_terms_ja = []

    evidence = _collect_evidence(
        worldview_terms=worldview_terms, web_terms=web_terms, web_terms_ja=web_terms_ja
    )
    tried_terms = list(
        dict.fromkeys((worldview_terms or []) + (web_terms or []) + (web_terms_ja or []))
    )

    refined_once = False
    if len(evidence) < 250:
        refine_target = "both" if intent_type == "both" else intent_type
        refined = _refine_keywords(evidence, tried_terms=tried_terms, target=refine_target)
        if refined:
            refined_once = True

            extra_blocked = refined.get("blocked_sites") or []
            if isinstance(extra_blocked, list):
                blocked_sites.extend([s for s in extra_blocked if isinstance(s, str) and s.strip()])
                blocked_sites = list(dict.fromkeys(blocked_sites))

            if intent_type in ["history", "both"]:
                cn_terms = refined.get("history_cn") or []
                ja_terms = refined.get("history_ja") or []
                if isinstance(cn_terms, list):
                    worldview_terms = [
                        t for t in cn_terms if isinstance(t, str) and t.strip()
                    ] + worldview_terms
                if isinstance(ja_terms, list):
                    worldview_terms = [
                        t for t in ja_terms if isinstance(t, str) and t.strip()
                    ] + worldview_terms
                worldview_terms = list(dict.fromkeys(worldview_terms))[:8]
                worldview_terms = sorted(worldview_terms, key=lambda s: 0 if _jp_like(s) else 1)

            if intent_type in ["web_search", "both"]:
                en_terms = refined.get("web_en") or []
                ja_web = refined.get("web_ja") or []
                if isinstance(en_terms, list):
                    web_terms = [
                        t for t in en_terms if isinstance(t, str) and t.strip()
                    ] + web_terms
                if isinstance(ja_web, list):
                    web_terms_ja = [
                        t for t in ja_web if isinstance(t, str) and t.strip()
                    ] + web_terms_ja
                web_terms = list(dict.fromkeys(web_terms))[:8]
                web_terms_ja = list(dict.fromkeys(web_terms_ja))[:6]

            evidence = _collect_evidence(
                worldview_terms=worldview_terms, web_terms=web_terms, web_terms_ja=web_terms_ja
            )

    if not evidence:
        return ""

    if len(evidence) < 2500:
        try:
            fetched = fetch_urls_from_search_evidence(evidence, max_urls=2, max_chars_each=5000)
            if fetched:
                evidence = f"{evidence}\n\n[FETCHED PAGE CONTENT]\n{fetched}"
                logger.info(
                    "Search agent augmented evidence with fetch_url (%d chars)", len(fetched)
                )
        except Exception as e:
            logger.warning(f"Search agent fetch augmentation failed: {format_exception_inline(e)}")

    tz = timezone(timedelta(hours=tenshi_config.TIMEZONE_OFFSET))
    current_time = datetime.now(tz).strftime("%Y-%m-%d %H:%M:%S")

    agent_instruction = (
        f"{tenshi_config.SEARCH_AGENT_PROMPT.format(current_time=current_time)}\n"
        + (
            (tenshi_config.SEARCH_AGENT_CONTEXT_WRAPPER or "")
            .replace("{history_context}", history_context)
            .replace("{policy}", json.dumps(policy, ensure_ascii=False))
        )
    )

    def _looks_failed(txt: str) -> bool:
        if not txt:
            return True
        t = txt.strip()
        if not t:
            return True
        if t.startswith("SEARCH_FAILED"):
            return True
        apology_phrases = ["I apologize", "I'm sorry", "抱歉", "对不起"]
        strong_fail_phrases = [
            "I cannot find",
            "no relevant information found",
            "unable to find",
            "无法找到",
            "没有搜到",
            "没能找到",
            "未发现相关",
        ]
        tl = t.lower()

        if len(t) < 50 and any(p.lower() in tl for p in apology_phrases):
            return True

        if len(t) < 200 and any(p.lower() in tl for p in strong_fail_phrases):
            return True
        return False

    max_retries = 3
    consecutive_failures = 0
    for attempt in range(max_retries):
        try:
            user_prompt = SEARCH_AGENT_SUMMARY_USER_TEMPLATE.format(query=query, evidence=evidence)

            hard_search = len(evidence) < 700 or consecutive_failures >= 1
            if hard_search and not refined_once:
                refine_target = "both" if intent_type == "both" else intent_type
                refined = _refine_keywords(evidence, tried_terms=tried_terms, target=refine_target)
                refined_once = True
                if refined:
                    if intent_type in ["history", "both"]:
                        cn_terms = refined.get("history_cn") or []
                        ja_terms = refined.get("history_ja") or []
                        if isinstance(cn_terms, list):
                            worldview_terms = [
                                t for t in cn_terms if isinstance(t, str) and t.strip()
                            ] + worldview_terms
                        if isinstance(ja_terms, list):
                            worldview_terms = [
                                t for t in ja_terms if isinstance(t, str) and t.strip()
                            ] + worldview_terms
                        worldview_terms = list(dict.fromkeys(worldview_terms))[:10]
                        worldview_terms = sorted(
                            worldview_terms, key=lambda s: 0 if _jp_like(s) else 1
                        )
                    if intent_type in ["web_search", "both"]:
                        en_terms = refined.get("web_en") or []
                        ja_web = refined.get("web_ja") or []
                        if isinstance(en_terms, list):
                            web_terms = [
                                t for t in en_terms if isinstance(t, str) and t.strip()
                            ] + web_terms
                        if isinstance(ja_web, list):
                            web_terms_ja = [
                                t for t in ja_web if isinstance(t, str) and t.strip()
                            ] + web_terms_ja
                        web_terms = list(dict.fromkeys(web_terms))[:10]
                        web_terms_ja = list(dict.fromkeys(web_terms_ja))[:8]
                    evidence = _collect_evidence(
                        worldview_terms=worldview_terms,
                        web_terms=web_terms,
                        web_terms_ja=web_terms_ja,
                    )
                    if evidence:
                        user_prompt = SEARCH_AGENT_SUMMARY_USER_TEMPLATE.format(
                            query=query, evidence=evidence
                        )

            model_to_use = tenshi_config.deepseek_preprocess_primary()

            summary = _auxiliary_llm_text(agent_instruction, user_prompt, agent_complex=True)
            summary = (summary or "").strip()
            if _looks_failed(summary):
                consecutive_failures += 1
                logger.warning(
                    f"Search Agent failure (attempt {attempt + 1}/{max_retries}, model={model_to_use}). "
                    f"Consecutive failures={consecutive_failures}. Resp={summary[:200]}"
                )
                continue
            consecutive_failures = 0

            logger.info(f"Search Agent success. Response length: {len(summary)}")
            if len(summary) > 4000:
                summary = summary[:4000] + "\n\n【特工报告：信息量太大，天子大人看这一段就够了...】"
            return summary
        except Exception as e:
            logger.error(
                f"【特工阵亡】搜索代理报错 (Attempt {attempt + 1}/{max_retries}): {format_exception_inline(e)}"
            )
            if attempt < max_retries - 1:
                time.sleep(2)
    return ""


def _gemini_aux_text(
    system_prompt: str, user_content: str, timeout_sec: float, policy: RetryPolicy
):
    """辅助轮的 Gemini Flash 兜底（非流式、无工具）。

    返回 `ResilienceOutcome`：失败一律降级为空串，绝不抛异常、绝不返回错误占位。
    说明：Gemini 的 JSON 输出是 prompt-level 行为，不需要（也不该）传
    `response_format`——这里只要求它按提示词输出严格 JSON，由调用方解析。
    """
    model_id = (tenshi_config.GEMINI_FLASH_MODELS or [None])[0]
    if not model_id:
        return run_with_resilience(
            lambda: "", name="aux.gemini", default="", on_success=lambda v: False
        )

    def _aux_call() -> str:
        aux_messages = [{"role": "user", "content": user_content}]
        text, _, _ = call_gemini(
            model_name=model_id,
            system_prompt=system_prompt,
            messages=aux_messages,
        )
        return text

    return run_with_resilience(
        _aux_call,
        name=f"aux.gemini({model_id})",
        default="",
        timeout_sec=timeout_sec if timeout_sec > 0 else None,
        retry=policy,
        on_success=lambda v: bool((v or "").strip()),
    )


def _auxiliary_llm_text(
    system_prompt: str, user_content: str, *, agent_complex: bool = False, task: str = "auxiliary"
) -> str:
    """辅助 LLM：DeepSeek 思考模式为主，失败后按「原序列 → Flash 双兜底」逐级降级。

    原序列：DeepSeek（思考模式）→ OpenRouter → Grok。
    按天子规则，原序列之后依次追加 **DeepSeek Flash、Gemini Flash** 两个兜底；
    去重口径（见 `_with_flash_fallbacks`）：
      * 原序列已含 DeepSeek Flash/Pro → 不重复追加 DeepSeek，只追加 Gemini Flash；
      * 原序列已含 Gemini（任意档）→ 不追加 Gemini。
    本函数只把**当前序列实际缺的**那几档落成兜底调用（Gemini 档留到最后）。

    容灾（见 api_resilience）：
      * 每一档都有自己的硬上限 `REPLY_AUX_LLM_TIMEOUT_SEC`（默认 45s），
        到点即放弃该档、切下一档——辅助环节卡住绝不能拖住整轮回复；
      * 整条辅助链另有共享预算 `REPLY_AUX_LLM_TOTAL_TIMEOUT_SEC`（默认 150s）：
        序列从 3 档变成 5 档后，若每档都各等满上限，单次调用最坏会累加到 400s+，
        会让整轮端到端死线失去意义。共享预算把总时间收在合理范围内，
        并且只在**确实要换下一个 provider** 时才对照它（首档一律有机会尝试）；
      * 全部失败返回空串（**语义空值**）：调用方按「这轮没有意图分析结果」降级，
        而不是拿到错误文本当成模型输出（2026-09-10 事故的教训）。
    被本函数服务的前置轮：意图分析、搜索特工（含关键词优化）。
    """
    messages = [{"role": "user", "content": user_content}]
    aux_timeout = float(getattr(tenshi_config, "REPLY_AUX_LLM_TIMEOUT_SEC", 0.0) or 0.0)
    attempts = max(1, int(getattr(tenshi_config, "REPLY_AUX_LLM_MAX_ATTEMPTS", 1) or 1))
    policy = RetryPolicy(max_attempts=attempts, base_sleep=0.5, max_sleep=2.0)

    chain_budget = float(getattr(tenshi_config, "REPLY_AUX_LLM_TOTAL_TIMEOUT_SEC", 0.0) or 0.0)
    chain_deadline = time.monotonic() + chain_budget if chain_budget > 0 else None
    _first_used = {"v": False}

    def _remaining() -> float | None:
        if chain_deadline is None:
            return None
        return chain_deadline - time.monotonic()

    def _run_aux(name: str, fn, *, usable=None):

        if _first_used["v"]:
            remaining = _remaining()
            if remaining is not None and remaining <= 0:
                logger.warning(
                    f"[aux] 辅助链共享预算（{chain_budget:.0f}s）已用尽，"
                    f"跳过剩余通路（含 {name}）。"
                )
                return ""
        _first_used["v"] = True
        timeout = aux_timeout if aux_timeout > 0 else None
        remaining = _remaining()
        if remaining is not None and timeout is not None:
            timeout = min(timeout, max(0.1, remaining))
        outcome = run_with_resilience(
            fn,
            name=name,
            default="",
            timeout_sec=timeout,
            retry=policy,
            on_success=usable or (lambda v: bool(v)),
        )
        if outcome.ok and outcome.value:
            return outcome.value
        logger.warning(f"[aux] {name} 不可用：{outcome.summary()}")
        return ""

    def _openrouter_same_model_aux(model_id: str) -> str:
        """原生模型失败 → OpenRouter 同款模型（辅助链统一兜底）。"""
        try:
            from llm_routing import try_openrouter_fallback_path

            def _invoke(slug: str, path: dict) -> str:
                fb_text, _ = call_openrouter(slug, system_prompt, messages, llm_path=path)
                return (fb_text or "").strip()

            return (try_openrouter_fallback_path(model_id, _invoke, log=logger) or "").strip()
        except Exception as e:
            logger.warning(f"[aux] {model_id} OpenRouter 兜底失败：{format_exception_inline(e)}")
            return ""

    def _call_deepseek_aux():
        model_id = tenshi_config.task_model_primary(task)
        try:
            text, _ = call_deepseek(
                model_name=model_id,
                system_prompt=system_prompt,
                messages=messages,
                agent_complex=agent_complex,
            )
            return (text or "").strip()
        except Exception:
            fb = _openrouter_same_model_aux(model_id)
            if fb:
                return fb
            raise

    text = _run_aux("aux.deepseek", _call_deepseek_aux)
    if text:
        return text

    def _call_magmarouter_aux():

        text, _ = call_magmarouter(
            model_name=tenshi_config.magmarouter_primary(),
            system_prompt=system_prompt,
            messages=messages,
        )
        return (text or "").strip()

    if MAGMAROUTER_API_KEY:
        text = _run_aux("aux.magmarouter", _call_magmarouter_aux)
        if text:
            return text

    def _call_openrouter_aux():
        text, _ = call_openrouter(
            model_name=tenshi_config.openrouter_primary(),
            system_prompt=system_prompt,
            messages=messages,
        )
        return (text or "").strip()

    if OPENROUTER_API_KEY:
        text = _run_aux("aux.openrouter", _call_openrouter_aux)
        if text:
            return text

    def _call_grok_aux():
        model_id = tenshi_config.grok_primary()
        try:
            text, _ = call_grok(
                model_name=model_id,
                system_prompt=system_prompt,
                messages=messages,
            )
            return (text or "").strip()
        except Exception:
            fb = _openrouter_same_model_aux(model_id)
            if fb:
                return fb
            raise

    text = _run_aux("aux.grok", _call_grok_aux)
    if text:
        return text

    original = [
        tenshi_config.task_model_primary(task),
        tenshi_config.magmarouter_primary(),
        tenshi_config.openrouter_primary(),
        tenshi_config.grok_primary(),
    ]
    tail = _flash_fallback_tail(original)
    logger.warning(f"[aux] 原序列全部不可用，进入 Flash 兜底：{tail}")

    for model_id in tail:
        provider = _provider_of(model_id)
        if provider == "deepseek":

            def _call_ds_flash(mid=model_id):
                text, _ = call_deepseek(
                    model_name=mid,
                    system_prompt=system_prompt,
                    messages=messages,
                    agent_complex=agent_complex,
                )
                return (text or "").strip()

            text = _run_aux(f"aux.deepseek-flash({model_id})", _call_ds_flash)
            if text:
                return text
        elif provider == "gemini":
            if _first_used["v"]:
                remaining = _remaining()
                if remaining is not None and remaining <= 0:
                    logger.warning(
                        f"[aux] 辅助链共享预算（{chain_budget:.0f}s）已用尽，"
                        "跳过 Gemini Flash 兜底。"
                    )
                    continue
                gem_timeout = (
                    min(aux_timeout, max(0.1, remaining)) if aux_timeout > 0 else remaining
                )
            else:
                _first_used["v"] = True
                gem_timeout = aux_timeout
            outcome = _gemini_aux_text(
                system_prompt, user_content, gem_timeout or aux_timeout, policy
            )
            if outcome.ok and outcome.value:
                return str(outcome.value).strip()
            logger.warning(f"[aux] Gemini Flash 兜底也不可用：{outcome.summary()}")

    logger.warning("[aux] 辅助分析全部通路不可用，降级为空（本轮无意图/特工结果）。")
    return ""


def _resolve_location_for_dialogue_task() -> str:
    from user_location import resolve_for_dialogue

    return resolve_for_dialogue()


def _provider_of(model_id: str) -> str:
    """模型 id → provider（"deepseek" / "gemini" / …）。

    这里刻意不调用 `_provider_from_model_id`：后者把未知前缀都归为 "claude"，
    而本模块只需要「是不是 deepseek」「是不是 gemini」两个判断，
    独立实现可避免与主链的 provider 归类逻辑相互牵扯。

    注意用「前缀 + 分隔符」而不是纯前缀匹配：OpenRouter 的命名空间形如
    `deepseek/deepseek-r1-distill-llama-70b`（真身是别的模型），
    纯 `startswith("deepseek")` 会把它误判成 DeepSeek 官方档，
    从而在本该补 DeepSeek 兜底时**错误地跳过**。
    """
    mid = (model_id or "").strip().lower()
    if not mid:
        return ""

    if "/" in mid:
        return mid
    for provider in ("deepseek", "gemini"):
        if mid == provider or mid.startswith(provider + "-") or mid.startswith(provider + "_"):
            return provider
    return mid.split("-", 1)[0]


def _flash_fallback_tail(original: list) -> list:
    """按天子规则给出要追加到 `original` 之后的 Flash 兜底序列（已去重）。

    规则：
      * 原序列已含 Gemini（任意档）→ **什么都不追加**
        （Gemini 已在序列里，一整条链就没有「缺 Gemini」这回事了）；
      * 否则：缺 DeepSeek 就补 DeepSeek Flash、缺 Gemini 就补 Gemini Flash，
        按「DeepSeek 在前、Gemini 在后」依次追加。
    """
    providers = {_provider_of(m) for m in (original or [])}
    if "gemini" in providers:
        return []

    tail: list = []
    if "deepseek" not in providers:
        flash = (tenshi_config.DEEPSEEK_FLASH_MODELS or [None])[0]
        if flash:
            tail.append(flash)
    flash = (tenshi_config.GEMINI_FLASH_MODELS or [None])[0]
    if flash:
        tail.append(flash)
    return tail


def _with_flash_fallbacks(original: list) -> list:
    """`original` + Flash 双兜底（去重后返回新列表）。"""
    base = list(original or [])
    seen = set(base)
    out = list(base)
    for model_id in _flash_fallback_tail(base):
        if model_id not in seen:
            seen.add(model_id)
            out.append(model_id)
    return out


def _normalize_keyword_list(values) -> list[str]:
    if not isinstance(values, list):
        return []
    out: list[str] = []
    for item in values:
        if not isinstance(item, str):
            continue
        s = item.strip()
        if not s:
            continue
        out.append(s)
    return list(dict.fromkeys(out))


def _normalize_memory_date_ranges(values) -> list[dict]:
    if not isinstance(values, list):
        return []
    out: list[dict] = []
    for item in values:
        if not isinstance(item, dict):
            continue
        start_date = str(item.get("start_date") or "").strip()
        end_date = str(item.get("end_date") or start_date or "").strip()
        if not start_date or not end_date:
            continue
        if not re.match(r"^\d{4}-\d{2}-\d{2}$", start_date):
            continue
        if not re.match(r"^\d{4}-\d{2}-\d{2}$", end_date):
            continue
        precision = str(item.get("precision") or "exact").strip().lower()
        if precision not in {"exact", "fuzzy"}:
            precision = "exact"
        reason = str(item.get("reason") or "").strip()
        out.append(
            {
                "start_date": start_date,
                "end_date": end_date,
                "precision": precision,
                "reason": reason,
            }
        )
    return out


def _resolve_query_from_keywords(keywords, fallback_query: str) -> str:
    normalized = _normalize_keyword_list(keywords)
    if not normalized:
        return ""
    if any(k.upper() == "ALL" for k in normalized):
        return (fallback_query or "").strip()
    return " ".join(normalized).strip()


def _collect_memory_bundle_from_results(rows) -> dict:
    out = {
        "memory": "",
        "shared": "",
        "chat": "",
        "notes": "",
    }
    event_contents = []
    shared_contents = []
    chat_contents = []
    event_dates = set()

    for r in rows or []:
        if not isinstance(r, dict):
            continue
        if r.get("type") == "event":
            event_contents.append(r.get("content") or "")
            meta = r.get("metadata") or {}
            eid = (meta.get("event_id") or "").strip() if isinstance(meta, dict) else ""
            if isinstance(eid, str) and re.match(r"^\d{4}-\d{2}-\d{2}", eid):
                event_dates.add(eid[:10])
        elif r.get("type") == "experience":
            shared_contents.append(r.get("content") or "")
        elif r.get("type") == "chat":
            chat_contents.append(r.get("content") or "")

    out["memory"] = "\n---\n".join([c for c in event_contents if c]).strip()
    out["shared"] = "\n---\n".join([c for c in shared_contents if c]).strip()
    out["chat"] = "\n---\n".join([c for c in chat_contents if c]).strip()

    if event_dates:
        try:
            with FileLock(LOCK_FILE, timeout=10):
                note_entries, err = _load_tenshi_note_entries()
            if not err:
                out["notes"] = _format_notes_for_date_prefixes(
                    note_entries,
                    event_dates,
                    max_chars=8000,
                )
        except Exception as e:
            logger.error(f"Event-date notes lookup failed: {format_exception_inline(e)}")

    return out


def _merge_memory_bundles(*bundles: dict) -> dict:
    merged = {"memory": "", "shared": "", "chat": "", "notes": ""}
    for key in merged:
        parts = []
        seen = set()
        for bundle in bundles:
            text = (bundle or {}).get(key) or ""
            for part in [p.strip() for p in str(text).split("\n---\n") if p.strip()]:
                if part not in seen:
                    seen.add(part)
                    parts.append(part)
        merged[key] = "\n---\n".join(parts).strip()
    return merged


def _date_prefixes_from_ranges(date_ranges: list[dict], max_days: int = 14) -> set[str]:
    out: set[str] = set()
    for item in date_ranges or []:
        try:
            start_dt = datetime.strptime(item["start_date"], "%Y-%m-%d")
            end_dt = datetime.strptime(item["end_date"], "%Y-%m-%d")
        except Exception:
            continue
        if end_dt < start_dt:
            start_dt, end_dt = end_dt, start_dt
        span_days = (end_dt - start_dt).days + 1
        span_days = max(0, min(span_days, max_days))
        for offset in range(span_days):
            out.add((start_dt + timedelta(days=offset)).strftime("%Y-%m-%d"))
    return out


def _fetch_memory_bundle(search_query: str, precomputed_emb=None, date_ranges=None) -> dict:
    """本地记忆检索：语义 hybrid + 按日期直查（二者按需组合）。"""
    bundles = []

    normalized_date_ranges = _normalize_memory_date_ranges(date_ranges)
    direct_note_dates = _date_prefixes_from_ranges(normalized_date_ranges)
    for item in normalized_date_ranges:
        try:
            rows = rag_engine.memory_manager.search_by_date_range(
                item["start_date"],
                item["end_date"],
                per_type_limit=6,
            )
            if rows:
                bundles.append(_collect_memory_bundle_from_results(rows))
        except Exception as e:
            logger.error(f"Direct date memory retrieval failed: {format_exception_inline(e)}")

    if search_query:
        try:
            q_emb = (
                precomputed_emb
                if precomputed_emb is not None
                else rag_engine.get_embedding(search_query, purpose="query")
            )
            quota = {"event": 2, "experience": 2, "chat": 2}
            hybrid_results = rag_engine.memory_manager.search_hybrid(
                search_query,
                q_emb,
                top_k=10,
                type_filter=["event", "experience", "chat"],
                type_quota=quota,
            )
            if hybrid_results:
                bundles.append(_collect_memory_bundle_from_results(hybrid_results))
        except Exception as e:
            logger.error(f"Memory hybrid retrieval failed: {format_exception_inline(e)}")

    merged = (
        _merge_memory_bundles(*bundles)
        if bundles
        else {"memory": "", "shared": "", "chat": "", "notes": ""}
    )

    if direct_note_dates:
        try:
            with FileLock(LOCK_FILE, timeout=10):
                note_entries, err = _load_tenshi_note_entries()
            if not err:
                direct_notes = _format_notes_for_date_prefixes(
                    note_entries,
                    direct_note_dates,
                    max_chars=8000,
                )
                if direct_notes:
                    merged = _merge_memory_bundles(merged, {"notes": direct_notes})
        except Exception as e:
            logger.error(f"Direct date note lookup failed: {format_exception_inline(e)}")

    if not bundles and not merged.get("notes"):
        return {"memory": "", "shared": "", "chat": "", "notes": ""}
    return merged


def _parallel_search_evidence(
    do_search_fn,
    apply_blocked_fn,
    web_terms,
    web_terms_ja,
    intent_type: str,
    *,
    max_workers: int | None = None,
    worldview_terms=None,
    allow_worldview_wikis: bool = False,
    query: str = "",
) -> str:
    """并行执行多关键词 web / 世界观 wiki 检索，合并 evidence blocks。"""
    jobs: list[tuple[str, int, str, str]] = []

    if intent_type in ("history", "both") and allow_worldview_wikis:
        for t in worldview_terms or [query]:
            t = (t or "").strip()
            if not t:
                continue
            cn_query = f'(site:thwiki.cc OR site:moegirl.uk) "{t}"'
            jobs.append((cn_query, 3, "cn-zh", "### CN Wiki Results"))
            jp_query = f'site:dic.pixiv.net "{t}"'
            jobs.append((jp_query, 3, "jp-jp", "### JP Pixiv Results"))

    if intent_type in ("web_search", "both"):
        for idx, t in enumerate((web_terms or [])[:3]):
            wq = (t or "").strip()
            if not wq:
                continue
            jobs.append((wq, 5 if idx == 0 else 3, "wt-wt", "### Web Results"))
        for t in (web_terms_ja or [])[:3]:
            wq = (t or "").strip()
            if not wq:
                continue
            jobs.append((wq, 3, "jp-jp", "### Web Results (JP)"))

    if not jobs:
        return ""

    blocks: list[str] = []
    workers = max_workers or _PRE_REPLY_PARALLEL_WORKERS

    def _run_one(job):
        wq, top_k, region, header = job
        rw_res = do_search_fn(apply_blocked_fn(wq), top_k=top_k, region=region)
        if rw_res:
            return f"{header}\n{rw_res}"
        return ""

    with ThreadPoolExecutor(max_workers=min(workers, len(jobs))) as ex:
        futures = [
            _submit_bounded(
                ex,
                _run_one,
                job,
                timeout_sec=float(
                    getattr(tenshi_config, "REPLY_AUX_LLM_TIMEOUT_SEC", 45.0) or 45.0
                ),
            )
            for job in jobs
        ]
        for future in futures:
            block = future.result()
            if block:
                blocks.append(block)

    return "\n\n".join(blocks).strip()


_ROUTING_SAFE_DEFAULT: dict = {
    "nsfw": False,
    "low_mood_intervention": False,
    "dialog_grade": {"score": 50, "tier": "medium", "reason": "routing unavailable"},
}


def _degrade_future(name, future, default, timeout_sec, *, retry=None):
    """收一个并行任务的「降级结果」：超时/异常都只记日志，返回语义空值。

    Wave1/Wave2 里每一个并行环节（图片识别、前置路由、记忆检索、搜索特工、定位）
    都是**可缺省**的：缺了只影响上下文丰富度，不影响能不能回一句人话。
    因此这里统一约定：**永不抛异常**，超时返回 default，
    并且打一条带环节名的 `[degrade]` 日志，方便定位「是哪一环慢」。
    """
    outcome = run_with_resilience(
        future.result,
        name=name,
        default=default,
        timeout_sec=timeout_sec,
        retry=retry,
    )
    if not outcome.ok:
        logger.warning(f"[wave-degrade] {outcome.summary()}")
    return outcome.value


def _submit_bounded(executor, fn, *args, timeout_sec, **kwargs):
    """A pool worker only waits for a bounded cancellable call, never raw SDK I/O."""
    from contextvars import copy_context

    context = copy_context()
    deadline = time.monotonic() + timeout_sec

    def run():
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise LlmDeadlineExceeded("Parallel stage budget exhausted before start")
        return call_with_deadline(
            lambda: fn(*args, **kwargs), timeout_sec=remaining, label="parallel-stage"
        )

    return executor.submit(context.run, run)


def _pre_reply_wave1(full_query: str, history_context: str, *, gemini_only: bool = False) -> dict:
    """Resolve text routing and retrieval intent under the shared Wave1 budget."""
    out = {"routing": _ROUTING_SAFE_DEFAULT, "speculative_intent": None, "intent_attempted": True}
    if gemini_only:
        return out

    out["intent_attempted"] = "SAFE" not in (full_query or "")
    budget = max(0.0, float(getattr(tenshi_config, "REPLY_WAVE1_TIMEOUT_SEC", 0.0) or 0.0)) or 90.0
    aux_budget = (
        max(0.0, float(getattr(tenshi_config, "REPLY_AUX_LLM_TIMEOUT_SEC", 0.0) or 0.0)) or budget
    )
    deadline = time.monotonic() + budget
    ex = ThreadPoolExecutor(max_workers=2, thread_name_prefix="wave1")
    try:
        routing = _submit_bounded(
            ex,
            run_pre_dialog_routing,
            full_query,
            history_context,
            timeout_sec=min(aux_budget, budget),
        )
        intent = (
            _submit_bounded(
                ex, analyze_intent, full_query, history_context, timeout_sec=min(aux_budget, budget)
            )
            if out["intent_attempted"]
            else None
        )
        for name, future in (("routing", routing), ("speculative_intent", intent)):
            if future is None:
                continue
            remaining = deadline - time.monotonic()
            if remaining > 0 or future.done():
                value = _degrade_future(name, future, None, max(0.0, remaining))
                if isinstance(value, dict) and value:
                    out[name] = value
        return out
    finally:
        ex.shutdown(wait=False, cancel_futures=True)


def _pre_reply_wave2_parallel(
    *,
    intent_sources: list,
    memory_query: str,
    history_context: str,
    intent_data: dict,
    web_search_query: str,
    web_search_keywords: list,
    memory_date_ranges: list,
    images_to_describe: list[str],
    diary_days: int | None = None,
) -> dict:
    """在主模型确定后并行检索上下文，以及按需生成图片描述。"""
    out = {
        "retrieved_memory": "",
        "retrieved_shared_experience": "",
        "retrieved_chat_memory": "",
        "retrieved_private_notes_for_event_dates": "",
        "retrieved_web_info": "",
        "retrieved_history": "",
        "final_location_desc": "",
        "private_notes_injected": "",
        "image_context": "",
    }

    memory_budget = float(getattr(tenshi_config, "REPLY_MEMORY_RETRIEVAL_TIMEOUT_SEC", 0.0) or 0.0)
    aux_budget = float(getattr(tenshi_config, "REPLY_AUX_LLM_TIMEOUT_SEC", 0.0) or 0.0)

    image_budget = float(getattr(tenshi_config, "REPLY_IMAGE_ANALYSIS_TIMEOUT_SEC", 0.0) or 90.0)
    ex = ThreadPoolExecutor(max_workers=5, thread_name_prefix="wave2")
    futs: dict = {}
    try:
        if images_to_describe:
            futs["image"] = _submit_bounded(
                ex, describe_images, images_to_describe, timeout_sec=image_budget
            )
        if "memory" in intent_sources:
            futs["memory"] = _submit_bounded(
                ex,
                _fetch_memory_bundle,
                memory_query,
                None,
                memory_date_ranges,
                timeout_sec=memory_budget or 30.0,
            )
        if "web_search" in intent_sources or "history" in intent_sources:
            if "history" in intent_sources and "web_search" in intent_sources:
                search_intent_type = "both"
            elif "history" in intent_sources:
                search_intent_type = "history"
            else:
                search_intent_type = "web_search"
            futs["web"] = _submit_bounded(
                ex,
                run_search_agent,
                web_search_query,
                history_context,
                intent_type=search_intent_type,
                search_keywords=web_search_keywords,
                intent_data=intent_data,
                timeout_sec=aux_budget or 45.0,
            )
        futs["location"] = _submit_bounded(
            ex, _resolve_location_for_dialogue_task, timeout_sec=aux_budget or 45.0
        )
        futs["private_notes"] = _submit_bounded(
            ex,
            format_private_notes_for_system_prompt,
            diary_days if diary_days is not None else int(getattr(tenshi_config, "PRIVATE_NOTES_INJECT_COUNT", 0) or 0),
            timeout_sec=aux_budget or 45.0,
        )

        for name, fut in futs.items():
            if name == "image":
                out["image_context"] = _degrade_future("wave2.image", fut, "", image_budget) or ""
            elif name == "memory":
                value = _degrade_future("wave2.memory", fut, None, memory_budget, retry=FAST_RETRY)
                if isinstance(value, dict):
                    out["retrieved_memory"] = value.get("memory", "")
                    out["retrieved_shared_experience"] = value.get("shared", "")
                    out["retrieved_chat_memory"] = value.get("chat", "")
                    out["retrieved_private_notes_for_event_dates"] = value.get("notes", "")
            elif name == "web":
                out["retrieved_web_info"] = _degrade_future("wave2.web", fut, "", aux_budget) or ""
            elif name == "location":
                out["final_location_desc"] = (
                    _degrade_future("wave2.location", fut, "", aux_budget) or ""
                )
            else:
                out["private_notes_injected"] = (
                    _degrade_future("wave2.private_notes", fut, "", None) or ""
                )
    finally:
        for fut in futs.values():
            try:
                fut.cancel()
            except Exception:
                pass
        ex.shutdown(wait=False, cancel_futures=True)

    if "history" in intent_sources and not out["retrieved_web_info"]:
        logger.info(
            "Web search yielded no results (or failed). Falling back to local history retrieval."
        )
        try:
            hist_res = rag_engine.search_history(web_search_query, top_k=2)
            out["retrieved_history"] = "\n---\n".join(hist_res)
        except Exception as e:
            logger.error(f"Local history fallback failed: {format_exception_inline(e)}")

    return out


def analyze_intent(query, history_context):
    """Determine what kind of information is needed and generate search keywords."""
    tz = timezone(timedelta(hours=tenshi_config.TIMEZONE_OFFSET))
    now_dt = datetime.now(tz)
    current_time = now_dt.strftime("%Y-%m-%d %H:%M:%S")
    current_date = now_dt.strftime("%Y-%m-%d")
    weekday_map = ["星期一", "星期二", "星期三", "星期四", "星期五", "星期六", "星期日"]
    current_weekday = weekday_map[now_dt.weekday()]

    prompt = tenshi_config.INTENT_ANALYSIS_PROMPT.format(
        query=query,
        history_context=history_context,
        current_time=current_time,
        current_date=current_date,
        current_weekday=current_weekday,
    )

    try:
        resp_text = _auxiliary_llm_text(
            "You are an intent analysis engine. Output STRICT JSON only.",
            prompt,
            task="intent_analysis",
        )
        if resp_text:
            text = resp_text.strip()
            try:
                return json.loads(text)
            except Exception:
                m = re.search(r"(\{[\s\S]*\})", text)
                if m:
                    return json.loads(m.group(1))
    except Exception as e:
        logger.error(f"Intent analysis failed: {format_exception_inline(e)}")

    return {
        "intent": "none",
        "intent_sources": [],
        "memory_keywords": [],
        "memory_date_ranges": [],
        "history_lookup_keywords": [],
        "web_search_keywords": [],
        "search_keywords": [],
        "normalized_query": query,
        "query_languages": [],
        "entities": [],
        "policy": {},
    }


def _cache_and_format_image_description(file_path: str, fname: str, text: str) -> str:
    """成功识别后的统一收尾:写缓存 + 返回注入行。"""
    content_hash = file_content_hash(file_path)
    if content_hash:
        with _image_describe_cache_lock:
            set_cached_image_analysis(content_hash, text)
    return f"Image '{fname}': {text}"


def _describe_image_via_openrouter(
    *,
    file_path: str,
    fname: str,
    media_type: str,
    blob: bytes,
    timeout_sec: float,
    reason: str,
) -> str | None:
    """图片识别的 OpenRouter 兜底(2026-10 降级链要求:除 embedding 外都要有兜底)。

    所有 Gemini 直连通路(代理1/代理2/官方)都失败时,改走 OpenRouter 的
    google/gemini-* 视觉模型(OpenAI 兼容 image_url)。失败返回 None,不影响主回复。
    """
    if not OPENROUTER_API_KEY:
        return None
    b64 = base64.b64encode(blob).decode("ascii")
    for model_id in tenshi_config.gemini_image_models():
        slug = tenshi_config.openrouter_fallback_slug(model_id)
        if not slug:
            continue
        paths = build_openrouter_proxy_paths("gemini", model=model_id)
        if not paths:
            continue
        try:
            text, _ = call_with_deadline(
                lambda _paths=paths, _slug=slug: call_with_path_rotation(
                    "gemini",
                    model_id,
                    lambda path: call_openrouter_vision(
                        _slug,
                        tenshi_config.IMAGE_CAPTION_PROMPT,
                        b64,
                        media_type,
                        llm_path=path,
                    ),
                    paths=_paths,
                    log=logger,
                ),
                timeout_sec=timeout_sec if timeout_sec > 0 else None,
                label=f"image-analysis-openrouter:{fname}",
            )
        except Exception as e:
            logger.warning(
                f"[image] OpenRouter {slug} 兜底失败（{reason}）：{format_exception_inline(e)}"
            )
            continue
        text = (text or "").strip()
        if text:
            logger.info(
                f"[image] {fname} 原生 Gemini 通路失败（{reason}），OpenRouter {slug} 兜底成功。"
            )
            return _cache_and_format_image_description(file_path, fname, text)
    return None


def _describe_single_image(file_path: str) -> str | None:
    """单张图片描述（供并行调用）；缓存命中由调用方处理。

    降级顺序：Gemini 直连（代理1 → 代理2 → 官方，见 gemini_dual）
              → OpenRouter google/gemini-* 视觉兜底。
    """
    if not validate_image_readable(file_path):
        logger.warning(f"Skipping unreadable image: {file_path}")
        return None

    media_type = get_media_type(file_path)
    if not media_type.startswith("image/"):
        return None

    fname = os.path.basename(file_path)

    image_timeout = float(getattr(tenshi_config, "REPLY_IMAGE_ANALYSIS_TIMEOUT_SEC", 0.0) or 0.0)
    if not startable(image_timeout if image_timeout > 0 else None):
        logger.warning(f"整轮预算已用尽，跳过图片识别：{fname}")
        return None

    try:
        with open(file_path, "rb") as f:
            blob = f.read()
    except Exception as e:
        logger.error(f"Failed to read image {file_path}: {format_exception_inline(e)}")
        return None

    reason = ""
    image_model = tenshi_config.gemini_image_primary()

    def _caption_via_path(path):
        if _is_openrouter_path(path) or path.get("protocol") == "openai":
            mapped = _openrouter_model_id(image_model, path)
            b64 = base64.b64encode(blob).decode("ascii")
            text, _ = call_openrouter_vision(
                mapped,
                tenshi_config.IMAGE_CAPTION_PROMPT,
                b64,
                media_type,
                llm_path=path,
            )
            return (text or "").strip()
        ensure_active()
        http_options_kwargs = {
            "timeout": max(1, int(tenshi_config.LLM_CLIENT_READ_TIMEOUT_SEC * 1000)),
            "retryOptions": types.HttpRetryOptions(attempts=tenshi_config.LLM_CLIENT_MAX_RETRIES),
        }
        if path.get("base_url"):
            http_options_kwargs["base_url"] = path["base_url"]
        if path.get("api_version"):
            http_options_kwargs["api_version"] = path["api_version"]
        gemini_client = genai.Client(
            api_key=path["api_key"], http_options=types.HttpOptions(**http_options_kwargs)
        )
        response = gemini_client.models.generate_content(
            model=_openrouter_model_id(image_model, path),
            contents=[
                tenshi_config.IMAGE_CAPTION_PROMPT,
                types.Part.from_bytes(data=blob, mime_type=media_type),
            ],
        )
        return (response.text or "").strip()

    try:
        text = call_with_deadline(
            lambda: call_with_path_rotation(
                "gemini",
                image_model,
                _caption_via_path,
                usable=lambda value: bool((value or "").strip()),
                log=logger,
            ),
            timeout_sec=image_timeout if image_timeout > 0 else None,
            label=f"image-analysis:{fname}",
        )
        if text:
            return _cache_and_format_image_description(file_path, fname, text)
        reason = "Gemini 直连返回空文本"
    except LlmDeadlineExceeded:
        reason = f"Gemini 直连超过 {image_timeout:.1f}s"
        logger.warning(
            f"Image analysis for {fname} exceeded {image_timeout:.1f}s; "
            "尝试 OpenRouter 兜底（回复继续，不被拖死）。"
        )
    except Exception as e:
        reason = f"Gemini 直连失败：{format_exception_inline(e)}"
        logger.error(f"Failed to describe image {file_path}: {reason}")

    return _describe_image_via_openrouter(
        file_path=file_path,
        fname=fname,
        media_type=media_type,
        blob=blob,
        timeout_sec=image_timeout,
        reason=reason,
    )


def describe_images(files):
    """Generate descriptions for images using Gemini (with content-hash cache)."""
    if not files:
        return ""

    ready = prepare_image_paths(files)
    if not ready:
        logger.warning("describe_images: no readable image files after resolve/normalize.")
        return ""

    logger.info(f"Generating descriptions for {len(ready)} images...")
    descriptions: list[str] = []
    to_fetch: list[str] = []

    for file_path in ready:
        media_type = get_media_type(file_path)
        if not media_type.startswith("image/"):
            continue
        fname = os.path.basename(file_path)
        content_hash = file_content_hash(file_path)
        if content_hash:
            cached = get_cached_image_analysis(content_hash)
            if cached:
                logger.info(f"Image cache hit for {fname} ({content_hash[:12]}…)")
                descriptions.append(f"Image '{fname}': {cached}")
                continue
        to_fetch.append(file_path)

    if to_fetch:
        workers = min(_PRE_REPLY_PARALLEL_WORKERS, len(to_fetch))

        with ThreadPoolExecutor(max_workers=workers, thread_name_prefix="img-desc") as ex:
            futures = [
                _submit_bounded(
                    ex,
                    _describe_single_image,
                    path,
                    timeout_sec=float(
                        getattr(tenshi_config, "REPLY_IMAGE_ANALYSIS_TIMEOUT_SEC", 60.0) or 60.0
                    ),
                )
                for path in to_fetch
            ]
            for future in futures:
                line = future.result()
                if line:
                    descriptions.append(line)

    if descriptions:
        return "\n\n### Image Analysis by Assistant:\n" + "\n".join(descriptions)
    return ""


def _user_content_with_image_archive(content: str, msg: dict, files: List[str]) -> str:
    """Append persisted caption analysis so follow-up turns retain image context."""
    saved = extract_saved_image_analysis(msg)
    note = build_image_analysis_note(files, saved_analysis=saved)
    if not note:
        return content
    base = (content or "").rstrip()
    return f"{base}\n{note}" if base else note.strip()


def _cap_user_turn(prefix: str, user_text: str, msg: dict, files: List[str], cap: int) -> str:
    """Cap user query text but keep image archive (separate budget from PERCEPTION_CONTEXT_TRUNCATE_CHARS)."""
    if cap <= 0:
        body = ""
    else:
        if not isinstance(prefix, str):
            prefix = str(prefix)
        text = user_text if isinstance(user_text, str) else str(user_text or "")
        if len(prefix) >= cap:
            body = prefix[:cap]
        else:
            body = (prefix + text[: cap - len(prefix)])[:cap]

    archive = _user_content_with_image_archive("", msg, files)
    if archive and archive not in body:
        arch_budget = int(getattr(tenshi_config, "IMAGE_ARCHIVE_CONTEXT_CHARS", 1200) or 1200)
        if arch_budget > 0 and len(archive) > arch_budget:
            archive = archive[:arch_budget] + "…"
        body = f"{body.rstrip()}\n{archive}" if body.strip() else archive
    return body


def _main_text_attachment_max_chars() -> int:
    return max(1, int(getattr(tenshi_config, "MAIN_TEXT_ATTACHMENT_MAX_CHARS", 100_000) or 100_000))


def _message_text_chars(content) -> int:
    if content is None:
        return 0
    if isinstance(content, str):
        return len(content)
    if isinstance(content, list):
        total = 0
        for block in content:
            if isinstance(block, dict):
                t = block.get("text")
                if isinstance(t, str):
                    total += len(t)
                elif isinstance(block.get("content"), str):
                    total += len(block["content"])
            elif isinstance(block, str):
                total += len(block)
        return total
    return len(str(content))


def _estimate_text_attachment_chars(files: Optional[List[str]]) -> int:
    """Estimate inlined text-attachment chars (images ignored; hard-capped per file)."""
    if not files:
        return 0
    cap = _main_text_attachment_max_chars()
    total = 0
    for fp in files:
        if not fp or not os.path.exists(fp):
            continue
        media = get_media_type(fp)
        if media.startswith("image/"):
            continue
        text, _warn = _extract_attachment_text(fp)
        if text:
            total += min(len(text), cap)
    return total


def _shrink_text(text: str, max_chars: int) -> str:
    if max_chars <= 0:
        return ""
    if not isinstance(text, str):
        text = str(text or "")
    if len(text) <= max_chars:
        return text
    if max_chars <= 1:
        return text[:max_chars]
    return text[: max_chars - 1] + "…"


def apply_main_context_budget(
    *,
    static_core: str,
    semi_stable: str,
    volatile: str,
    history_messages: List[dict],
    current_user_message: dict,
    budget_chars: Optional[int] = None,
    tool_reserve_chars: Optional[int] = None,
) -> Tuple[str, str, List[dict], dict]:
    """
    Fit main-model prompt into MAIN_CONTEXT_BUDGET_CHARS.

    Preserve order (highest → lowest): current user input → text attachments →
    tool I/O reserve. Squeeze memory/injected volatile + old history first.
    """
    budget = int(
        budget_chars
        if budget_chars is not None
        else (getattr(tenshi_config, "MAIN_CONTEXT_BUDGET_CHARS", 1_000_000) or 1_000_000)
    )
    tool_reserve = int(
        tool_reserve_chars
        if tool_reserve_chars is not None
        else (getattr(tenshi_config, "MAIN_TOOL_IO_RESERVE_CHARS", 200_000) or 200_000)
    )
    budget = max(1, budget)
    tool_reserve = max(0, min(tool_reserve, budget // 2))

    static_core = static_core if isinstance(static_core, str) else str(static_core or "")
    semi_stable = semi_stable if isinstance(semi_stable, str) else str(semi_stable or "")
    volatile = volatile if isinstance(volatile, str) else str(volatile or "")
    history = [dict(m) for m in (history_messages or [])]
    current = dict(current_user_message or {})

    cur_content = current.get("content") or ""
    if not isinstance(cur_content, str):
        cur_content = str(cur_content)
        current["content"] = cur_content
    attach_chars = _estimate_text_attachment_chars(current.get("files") or [])

    def _hist_chars(hist: List[dict]) -> int:
        return sum(_message_text_chars(m.get("content")) for m in hist)

    def _total(semi: str, vol: str, hist: List[dict]) -> int:
        return (
            len(static_core)
            + len(semi)
            + len(vol)
            + len(cur_content)
            + attach_chars
            + tool_reserve
            + _hist_chars(hist)
        )

    while history and _total(semi_stable, volatile, history) > budget:
        history.pop(0)

    if _total(semi_stable, volatile, history) > budget and volatile:
        base_wo_vol = (
            len(static_core)
            + len(semi_stable)
            + len(cur_content)
            + attach_chars
            + tool_reserve
            + sum(_message_text_chars(m.get("content")) for m in history)
        )
        room = max(0, budget - base_wo_vol)
        volatile = _shrink_text(volatile, room)

    if _total(semi_stable, volatile, history) > budget and semi_stable:
        base_wo_semi = (
            len(static_core)
            + len(volatile)
            + len(cur_content)
            + attach_chars
            + tool_reserve
            + sum(_message_text_chars(m.get("content")) for m in history)
        )
        room = max(0, budget - base_wo_semi)
        semi_stable = _shrink_text(semi_stable, room)

    if _total(semi_stable, volatile, history) > budget and history:
        over = _total(semi_stable, volatile, history) - budget
        for i, m in enumerate(history):
            if over <= 0:
                break
            body = m.get("content")
            if not isinstance(body, str) or not body:
                continue
            trim = min(len(body), over)
            if trim <= 0:
                continue
            new_len = max(0, len(body) - trim)
            m["content"] = _shrink_text(body, new_len)
            history[i] = m
            over -= trim

    used = _total(semi_stable, volatile, history)
    if used > budget:
        logger.warning(
            f"Main context still over budget after squeeze: used≈{used} budget={budget} "
            f"(user={len(cur_content)} attach≈{attach_chars} tool_reserve={tool_reserve})"
        )
    else:
        logger.info(
            f"Main context budget ok: used≈{used}/{budget} "
            f"(hist_turns={len(history)} user={len(cur_content)} attach≈{attach_chars} "
            f"tool_reserve={tool_reserve} volatile={len(volatile)} semi={len(semi_stable)})"
        )
    return semi_stable, volatile, history, current


def squeeze_messages_for_tool_budget(
    messages: List[dict],
    *,
    system_chars: int = 0,
    budget_chars: Optional[int] = None,
) -> List[dict]:
    """
    During tool loops: if transcript grows past budget, drop/shrink oldest
    non-tool dialogue turns first so fresh tool I/O stays intact.
    """
    budget = int(
        budget_chars
        if budget_chars is not None
        else (getattr(tenshi_config, "MAIN_CONTEXT_BUDGET_CHARS", 1_000_000) or 1_000_000)
    )
    if not messages or budget <= 0:
        return messages

    def _is_toolish(msg: dict) -> bool:
        if not isinstance(msg, dict):
            return False
        if msg.get("role") == "tool":
            return True
        if msg.get("tool_calls"):
            return True
        c = msg.get("content")
        if isinstance(c, list):
            for b in c:
                if isinstance(b, dict) and b.get("type") in (
                    "tool_use",
                    "tool_result",
                    "function",
                    "image",
                    "image_url",
                    "input_audio",
                    "video_url",
                ):
                    return True
                if isinstance(b, dict) and (
                    b.get("tool_use_id") or (b.get("name") and b.get("input") is not None)
                ):
                    return True
        return False

    def _msgs_chars(msgs: List[dict]) -> int:
        return system_chars + sum(_message_text_chars(m.get("content")) for m in msgs)

    out = list(messages)

    guard = 0
    while len(out) > 2 and _msgs_chars(out) > budget and guard < 64:
        guard += 1
        drop_idx = None

        for i in range(0, len(out) - 1):
            if not _is_toolish(out[i]):
                drop_idx = i
                break
        if drop_idx is None:
            break
        out.pop(drop_idx)
    return out


def encode_image(image_path):
    with open(image_path, "rb") as image_file:
        return base64.b64encode(image_file.read()).decode("utf-8")


def _read_text_attachment(file_path, max_chars=None):
    """
    Best-effort: read a non-image file as UTF-8-ish text for LLM context.
    Caps by character count (MAIN_TEXT_ATTACHMENT_MAX_CHARS, default 100k).
    Returns (text, warning) where warning is a short note (or "").
    """
    if max_chars is None:
        max_chars = _main_text_attachment_max_chars()
    max_chars = max(1, int(max_chars))

    max_bytes = max_chars * 4 + 64
    try:
        size = os.path.getsize(file_path)
    except Exception:
        size = None

    warning = ""
    try:
        with open(file_path, "rb") as f:
            blob = f.read(max_bytes)

        try:
            text = blob.decode("utf-8")
        except UnicodeDecodeError:
            text = blob.decode("utf-8", errors="replace")

        if not text or ("\x00" in text):
            return "", "[Attachment appears binary; not inlined]"
        if len(text) > max_chars:
            text = text[:max_chars]
            size_note = f"{size} bytes, " if size is not None else ""
            warning = f"[Attachment truncated: {size_note}> {max_chars} chars]"
        return text, warning
    except Exception as e:
        return "", f"[Failed to read attachment: {e}]"


def _extract_office_xml_text(file_path, candidate_members):
    import zipfile
    import xml.etree.ElementTree as ET

    def _iter_text_from_xml(xml_bytes):
        try:
            root = ET.fromstring(xml_bytes)
        except Exception:
            return []
        texts = []
        for elem in root.iter():
            if elem.text and elem.text.strip():
                texts.append(elem.text.strip())
        return texts

    texts = []
    with zipfile.ZipFile(file_path, "r") as zf:
        names = set(zf.namelist())
        for member in candidate_members:
            if member not in names:
                continue
            try:
                xml_bytes = zf.read(member)
            except Exception:
                continue
            texts.extend(_iter_text_from_xml(xml_bytes))

    seen = set()
    out = []
    for t in texts:
        if t in seen:
            continue
        seen.add(t)
        out.append(t)
    return "\n".join(out).strip()


def _extract_pdf_text(file_path, max_pages=20, max_chars=None):
    if max_chars is None:
        max_chars = _main_text_attachment_max_chars()
    max_chars = max(1, int(max_chars))
    try:
        from pypdf import PdfReader
    except Exception as e:
        return "", f"[PDF extract unavailable: {e}]"
    try:
        reader = PdfReader(file_path)
        pages = reader.pages[:max_pages]
        buf = []
        for p in pages:
            try:
                t = p.extract_text() or ""
            except Exception:
                t = ""
            if t.strip():
                buf.append(t)
            if sum(len(x) for x in buf) > max_chars:
                break
        text = "\n\n".join(buf).strip()
        if not text:
            return "", "[PDF text extraction returned empty]"
        if len(text) > max_chars:
            text = text[:max_chars]
            return text, f"[PDF truncated to {max_chars} chars]"
        return text, ""
    except Exception as e:
        return "", f"[Failed to extract PDF text: {e}]"


def _cap_extracted_attachment_text(text: str, warn: str = "") -> Tuple[str, str]:
    """Apply MAIN_TEXT_ATTACHMENT_MAX_CHARS to already-extracted attachment text."""
    if not text:
        return "", warn or ""
    cap = _main_text_attachment_max_chars()
    if len(text) <= cap:
        return text, warn or ""
    note = f"[Attachment truncated to {cap} chars]"
    merged = f"{warn} {note}".strip() if warn else note
    return text[:cap], merged


def _extract_attachment_text(file_path):
    ext = os.path.splitext(file_path)[1].lower()

    if ext in [
        ".txt",
        ".md",
        ".log",
        ".json",
        ".yaml",
        ".yml",
        ".py",
        ".js",
        ".mjs",
        ".cjs",
        ".ts",
        ".tsx",
        ".html",
        ".htm",
        ".css",
        ".csv",
    ]:
        return _read_text_attachment(file_path)

    if ext == ".pdf":
        return _extract_pdf_text(file_path)

    if ext == ".docx":
        text = _extract_office_xml_text(file_path, ["word/document.xml"])
        if not text:
            return "", "[DOCX text extraction returned empty]"
        return _cap_extracted_attachment_text(text)
    if ext == ".pptx":
        members = [f"ppt/slides/slide{i}.xml" for i in range(1, 51)]
        text = _extract_office_xml_text(file_path, members)
        if not text:
            return "", "[PPTX text extraction returned empty]"
        return _cap_extracted_attachment_text(text)
    if ext == ".xlsx":
        text = _extract_office_xml_text(file_path, ["xl/sharedStrings.xml"])
        if not text:
            return "", "[XLSX text extraction returned empty]"
        return _cap_extracted_attachment_text(text)

    return "", "[Binary attachment; not inlined]"


def _try_convert_heic_to_jpeg_bytes(file_path):
    """
    Convert HEIC/HEIF to JPEG bytes if pillow-heif is available.
    Returns (jpeg_bytes, warning).
    """
    try:
        from PIL import Image
        import pillow_heif
    except Exception as e:
        return None, f"[HEIC convert unavailable: {e}]"
    try:
        with Image.open(file_path) as img:
            img = img.convert("RGB")
            import io

            out = io.BytesIO()
            img.save(out, format="JPEG", quality=92)
            return out.getvalue(), ""
    except Exception as e:
        return None, f"[Failed to convert HEIC: {e}]"


def _is_claude_proxy_dead_this_round(proxy_name: str) -> bool:
    """[已退役] 每次对话前的 Claude 代理预检已去掉（2026-10）。

    现在以「每日 provider 探活 + 单次调用超时」为准：
      * system/provider_health.json 由每日探活在**最外层** ban 掉红通路
        （见 src/provider_health.py，call_claude 里也会 filter_paths）；
      * 单次调用有硬超时（api_resilience），卡住即判失败并降级。
    本函数与 _claude_proxy_health* 状态仅为兼容旧测试/旧调用保留，
    正常运行时恒为 False。
    """
    return False


def call_claude(
    model_name,
    system_prompt,
    messages,
    tools=None,
    stream_callback=None,
    note_write_ids_collector=None,
    effort=None,
):
    proxy_clients: list[tuple[Any, dict]] = []
    skipped_proxies: list[str] = []

    for proxy_conf in provider_health.filter_paths(
        "claude",
        apply_provider_route_policy("claude", build_claude_proxy_configs_for_model(model_name)),
        model=model_name,
    ):
        name = proxy_conf.get("name") or "Proxy"
        if _is_claude_proxy_dead_this_round(name):
            logger.info(f"Skipping {name} (pre-flight retired; provider-health only)")
            skipped_proxies.append(f"{name}(探活判死)")
            continue
        try:
            p_client = anthropic.Anthropic(
                api_key=proxy_conf["api_key"],
                base_url=proxy_conf["base_url"],
                max_retries=_LLM_MAX_RETRIES,
                timeout=_LLM_TIMEOUT,
            )
            proxy_clients.append((p_client, proxy_conf))
        except Exception as e:
            logger.error(f"Failed to init {name}: {format_exception_inline(e)}")

    or_slug = tenshi_config.openrouter_fallback_slug(model_name)
    claude_policy = tenshi_config.PROVIDER_ROUTE_POLICIES.get("claude", {})
    or_available = bool(
        or_slug
        and OPENROUTER_API_KEY
        and "openrouter" not in claude_policy.get("disabled", ())
        and not _provider_is_dead_this_round("openrouter")
        and provider_health.path_state("claude", "openrouter") is not False
        and provider_health.model_path_state("claude", "openrouter", model_name) is not False
    )
    if not or_available and or_slug and OPENROUTER_API_KEY:
        logger.info(f"OpenRouter 兜底本轮不可用（探活红 / 熔断），{model_name} 直接看官方通路。")

    official_client = None
    official_health_ok = (
        provider_health.path_state("claude", "Official") is not False
        and provider_health.model_path_state("claude", "Official", model_name) is not False
    )
    if not official_health_ok:
        logger.warning(
            "[provider-health] claude/Official 探活为红（通路或模型级），官方直连本轮不调用（外层 ban）。"
        )
    if CLAUDE_API_KEY and official_health_ok and "sonnet" in (model_name or "").lower():
        official_client = anthropic_client or anthropic.Anthropic(
            api_key=CLAUDE_API_KEY,
            base_url=getattr(tenshi_config, "CLAUDE_OFFICIAL_BASE_URL", None),
            max_retries=_LLM_MAX_RETRIES,
            timeout=_LLM_TIMEOUT,
        )

    attempts = [(proxy_conf, "anthropic", client) for client, proxy_conf in proxy_clients]
    if or_available:
        attempts.append(({"name": "OpenRouter", "route_id": "openrouter"}, "openrouter", or_slug))
    if official_client is not None:
        attempts.append(
            (
                {"name": "Official", "route_id": "official", "is_official": True},
                "anthropic",
                official_client,
            )
        )
    attempt_by_path = {id(path): (path, kind, payload) for path, kind, payload in attempts}
    ordered_paths = apply_provider_route_policy("claude", [path for path, _, _ in attempts])
    attempts = [attempt_by_path[id(path)] for path in ordered_paths]

    if not attempts:
        dead_reasons = (
            "；".join(skipped_proxies)
            or "；".join(
                f"{name}={_claude_proxy_health_detail.get(name, '探活判红')}"
                for name, alive in _claude_proxy_health.items()
                if not alive
            )
            or "（没有配置任何 Claude 代理）"
        )
        official_reason = (
            "官方 key 未配置"
            if not CLAUDE_API_KEY
            else (
                "官方通路探活为红（外层 ban）"
                if not official_health_ok
                else f"官方直连仅对 sonnet 系列开放（本模型 {model_name}）"
            )
        )
        or_reason = (
            "无对应 OpenRouter slug"
            if not or_slug
            else (
                "OPENROUTER_API_KEY 未配置" if not OPENROUTER_API_KEY else "OpenRouter 探活红/熔断"
            )
        )
        message = (
            f"No Claude clients available for {model_name}"
            f" | 代理：{dead_reasons}"
            f" | OpenRouter：{or_reason}"
            f" | 官方直连：{official_reason}"
        )
        logger.error(message)

        raise NoClaudeClientError(message)

    if not proxy_clients and official_client is not None:
        logger.warning(
            f"所有 Claude 代理本轮不可用；{model_name} 改走官方直连兜底（官方 key 已配置）。"
        )

    claude_messages_base = []
    for msg in messages:
        role = msg["role"]
        content_blocks = []

        if msg.get("content"):
            if isinstance(msg["content"], str):
                content_blocks.append({"type": "text", "text": msg["content"]})
            elif isinstance(msg["content"], list):
                content_blocks.extend(msg["content"])

        for file_path in msg.get("files", []):
            media_type = get_media_type(file_path)
            if (
                not os.path.exists(file_path)
                and msg.get("native_media")
                and media_type.startswith("image/")
            ):
                raise FileNotFoundError(file_path)
            if os.path.exists(file_path):
                if media_type.startswith("image/"):
                    if media_type == "image/heic":
                        jpeg_bytes, warn = _try_convert_heic_to_jpeg_bytes(file_path)
                        if jpeg_bytes:
                            b64_data = base64.b64encode(jpeg_bytes).decode("utf-8")
                            content_blocks.append(
                                {
                                    "type": "image",
                                    "source": {
                                        "type": "base64",
                                        "media_type": "image/jpeg",
                                        "data": b64_data,
                                    },
                                }
                            )
                            if warn:
                                content_blocks.append(
                                    {"type": "text", "text": f"[HEIC note] {warn}"}
                                )
                        elif msg.get("native_media"):
                            raise ValueError(
                                f"Cannot encode {os.path.basename(file_path)} for Claude: {warn}"
                            )
                        else:
                            content_blocks.append(
                                {
                                    "type": "text",
                                    "text": f"[Attachment: {os.path.basename(file_path)} | image/heic] {warn}",
                                }
                            )
                    else:
                        b64_data = encode_image(file_path)
                        content_blocks.append(
                            {
                                "type": "image",
                                "source": {
                                    "type": "base64",
                                    "media_type": media_type,
                                    "data": b64_data,
                                },
                            }
                        )
                else:
                    fname = os.path.basename(file_path)
                    text, warn = _extract_attachment_text(file_path)
                    if text:
                        header = f"[Attachment: {fname} | {media_type}]"
                        if warn:
                            header += f" {warn}"

                        content_blocks.append({"type": "text", "text": f"{header}\n\n{text}"})
                    else:
                        note = f"[Attachment: {fname} | {media_type}] {warn or 'Not included.'}"
                        content_blocks.append({"type": "text", "text": note})

        if content_blocks:
            claude_messages_base.append({"role": role, "content": content_blocks})

    last_error = None
    failures: list[tuple[str, BaseException]] = []
    import copy

    for attempt_path, kind, payload in attempts:
        attempt_name = str(attempt_path.get("name") or "Proxy")
        if _path_is_dead_this_round("claude", attempt_name):
            logger.info(f"Skipping claude/{attempt_name} (deterministic failure this round)")
            continue
        if kind == "anthropic" and should_skip_claude_client(model_name, attempt_name):
            logger.info(
                f"Skipping {model_name} for {attempt_name} (thinking models are proxy-only)."
            )
            continue

        try:
            logger.info(f"Attempting Claude call with {attempt_name} ...")
            if kind == "openrouter":
                flat_system = flatten_claude_system(system_prompt)
                if tools:
                    result = call_openrouter_with_tools_loop(
                        payload,
                        flat_system,
                        messages,
                        tools=GROK_TOOLS,
                        note_write_ids_collector=note_write_ids_collector,
                        llm_path=attempt_path,
                    )
                else:
                    result = call_openrouter(
                        payload,
                        flat_system,
                        _openai_media_messages(messages),
                        llm_path=attempt_path,
                    )
            else:
                messages_copy = copy.deepcopy(claude_messages_base)
                result = _call_claude_impl(
                    payload,
                    model_name,
                    system_prompt,
                    messages_copy,
                    tools,
                    stream_callback,
                    note_write_ids_collector,
                    effort=effort,
                )
        except Exception as e:
            provider_call_stats.record("claude", attempt_path, success=False)
            logger.warning(f"Claude call failed with {attempt_name}: {format_exception_inline(e)}")
            skip_ok, reason = should_skip_provider_on_error(e)
            if skip_ok:
                _mark_path_dead_this_round("claude", attempt_name, reason)
            failures.append((attempt_name, e))
            last_error = e

            continue

        text, _thinking, _had_tools = _unpack_model_call_result(result)
        if not (text or "").strip():
            provider_call_stats.record("claude", attempt_path, success=False)
            empty_err = EmptyModelResponseError(f"claude:{model_name} via {attempt_name}")
            logger.warning(
                f"Claude call with {attempt_name} returned empty content "
                f"({format_exception_inline(empty_err)})；视为失败，换下一通路。"
            )
            failures.append((attempt_name, empty_err))
            last_error = empty_err
            continue

        if is_error_placeholder_response(text):
            provider_call_stats.record("claude", attempt_path, success=False)
            placeholder_err = EmptyModelResponseError(
                f"claude:{model_name} via {attempt_name} returned an error placeholder"
            )
            logger.warning(
                f"Claude call with {attempt_name} returned an error placeholder "
                f"{text[:120]!r}；视为失败，换下一通路。"
            )
            failures.append((attempt_name, placeholder_err))
            last_error = placeholder_err
            continue
        provider_call_stats.record("claude", attempt_path, success=True)
        return result

    logger.error(f"All Claude attempts failed. {format_errors(failures)}")
    raise last_error


class _ClaudeRawStreamGuard:
    """Wrap an Anthropic raw stream and repair missing usage before SDK accumulation."""

    def __init__(self, raw, usage_cls, delta_usage_cls):
        self._raw = raw
        self._usage_cls = usage_cls
        self._delta_usage_cls = delta_usage_cls

    def __iter__(self):
        last_output = 0
        for event in self._raw:
            try:
                etype = getattr(event, "type", None)
                if etype == "message_start":
                    msg = getattr(event, "message", None)
                    usage = getattr(msg, "usage", None) if msg is not None else None
                    if msg is not None and usage is None:
                        msg.usage = self._usage_cls(input_tokens=0, output_tokens=0)
                    elif usage is not None:
                        if getattr(usage, "input_tokens", None) is None:
                            usage.input_tokens = 0
                        if getattr(usage, "output_tokens", None) is None:
                            usage.output_tokens = 0
                        last_output = int(usage.output_tokens or 0)
                elif etype == "message_delta":
                    usage = getattr(event, "usage", None)
                    if usage is None:
                        event.usage = self._delta_usage_cls(output_tokens=last_output)
                    elif getattr(usage, "output_tokens", None) is None:
                        usage.output_tokens = last_output
                    else:
                        last_output = int(usage.output_tokens or 0)
            except Exception:
                pass
            yield event

    def close(self):
        close = getattr(self._raw, "close", None)
        if callable(close):
            close()

    def __getattr__(self, name):
        return getattr(self._raw, name)


def _sanitize_claude_stream_usage(stream) -> None:
    """兼容 Dragon 等网关在 message_start/message_delta 里发 usage=null 的情况。

    Anthropic SDK 的 accumulate_event 会直接读 event.usage.output_tokens /
    snapshot.usage.output_tokens，遇到 null 会抛 AttributeError，导致正文其实已正常
    流出却被判失败。这里仅在原始事件进入 SDK 累积器前补齐 usage 字段，不动正文与
    工具调用内容。
    """
    raw = getattr(stream, "_raw_stream", None)
    if raw is None or isinstance(raw, _ClaudeRawStreamGuard):
        return
    if not hasattr(raw, "__iter__"):
        return
    try:
        from anthropic.types import MessageDeltaUsage, Usage
    except Exception:
        return
    try:
        stream._raw_stream = _ClaudeRawStreamGuard(raw, Usage, MessageDeltaUsage)
    except Exception:
        pass


def _call_claude_impl(
    client,
    model_name,
    system_prompt,
    claude_messages,
    tools,
    stream_callback,
    note_write_ids_collector=None,
    *,
    effort=None,
):

    thinking_config = None
    output_config = None
    max_tokens = 128000

    if effort:
        output_config = {"effort": str(effort)}
        if model_name in tenshi_config.CLAUDE_PRO_MODELS:
            thinking_config = {"type": "adaptive", "display": "summarized"}
    elif model_name in tenshi_config.CLAUDE_PRO_MODELS:
        thinking_config = {"type": "adaptive", "display": "summarized"}
        output_config = {"effort": "max"}
    elif model_name in ("claude-opus-4-6", "claude-opus-4-6-thinking"):
        thinking_config = {"type": "adaptive"}
        output_config = {"effort": "max"}
    elif model_name in tenshi_config.CLAUDE_FLASH_MODELS:
        pass

    kwargs = {
        "model": model_name,
        "max_tokens": max_tokens,
        "system": system_prompt,
        "messages": claude_messages,
    }

    if tools:
        kwargs["tools"] = tools

    if thinking_config:
        kwargs["thinking"] = thinking_config
    if output_config:
        kwargs["output_config"] = output_config

    trace_prompt = ""
    _trace_system = flatten_claude_system(system_prompt)
    try:
        trace_prompt = json.dumps(
            {
                "messages": claude_messages,
                "tools": tools or [],
            },
            ensure_ascii=False,
        )
    except Exception:
        trace_prompt = f"messages={claude_messages!r}, tools={tools!r}"

    streamed_tokens = []

    turn_budget = ModelTurnBudget("claude", model_name)

    _req_timeout = _llm_deadline(f"claude:{model_name}")

    def _call(_kwargs):
        def request():
            options = {**_kwargs, "timeout": build_sdk_timeout(anthropic)}
            saw_text = False
            try:
                with client.messages.stream(**options) as stream:
                    _sanitize_claude_stream_usage(stream)
                    for text in stream.text_stream:
                        mark_text_progress(text)
                        saw_text = saw_text or bool(text)
                        if stream_callback:
                            streamed_tokens.append(text)
                            stream_callback(text)
                    return stream.get_final_message()
            except Exception as exc:
                if saw_text or not stream_unsupported(exc):
                    raise
            ensure_active()
            return client.messages.create(**options)

        return _bounded_call(f"claude:{model_name}", request, first_text=True)

    try:
        response = _call(kwargs)
    except LlmDeadlineExceeded:
        partial = "".join(streamed_tokens).strip()
        logger.error(
            f"Claude {model_name} 超过单模型上限 {_req_timeout}s 无返回，放弃该尝试"
            f"（已流出 {len(partial)} 字符）。"
        )
        raise
    except Exception as e:
        logger.error(f"Claude API Error (First Call): {format_exception_inline(e)}")

        if "max_tokens" in str(e) and max_tokens > 64000:
            logger.warning("Downgrading max_tokens to 64000 due to error.")
            kwargs["max_tokens"] = 64000
            response = _call(kwargs)
        elif "max_tokens" in str(e) and max_tokens > 8192:
            logger.warning("Downgrading max_tokens to 8192 due to error.")
            kwargs["max_tokens"] = 8192
            if "thinking" in kwargs:
                del kwargs["thinking"]
            if "output_config" in kwargs:
                del kwargs["output_config"]
            response = _call(kwargs)
        else:
            raise e

    tool_state = ToolLoopState(note_write_ids_collector=note_write_ids_collector)

    while response.stop_reason == "tool_use":
        tool_state.tool_calls_count += 1

        logger.info(f"Claude requested tool use (Attempt {tool_state.tool_calls_count}).")

        assistant_content_blocks = []
        for block in response.content:
            if block.type == "thinking":
                continue

            if hasattr(block, "model_dump"):
                assistant_content_blocks.append(block.model_dump())
            elif hasattr(block, "dict"):
                assistant_content_blocks.append(block.dict())
            else:
                assistant_content_blocks.append(block)

        claude_messages.append({"role": "assistant", "content": assistant_content_blocks})

        tool_results = []
        for block in response.content:
            if block.type == "tool_use":
                if tool_state.tool_calls_count > MAX_TOOL_CALLS:
                    logger.warning(
                        f"Max tool calls ({MAX_TOOL_CALLS}) reached. Providing stop instruction for tool {block.name}."
                    )
                    tool_result_content = TOOL_LIMIT_SYSTEM_NOTICE
                else:
                    logger.info(f"Executing tool: {block.name} with input: {block.input}")
                    tool_result_content = ""
                    try:
                        inp = block.input if isinstance(block.input, dict) else {}
                        tool_result_content = _dispatch_tenshi_tool(block.name, inp, tool_state)
                        logger.info(
                            f"Tool {block.name} returned {len(tool_result_content)} chars. Preview: {tool_result_content[:100]}..."
                        )
                    except Exception as e:
                        tool_result_content = f"Error executing tool: {e}"
                        logger.error(f"Tool execution failed: {format_exception_inline(e)}")

                try:
                    tool_payload = None
                    if hasattr(block, "model_dump"):
                        tool_payload = block.model_dump()
                    elif hasattr(block, "dict"):
                        tool_payload = block.dict()
                    else:
                        tool_payload = {
                            "name": getattr(block, "name", None),
                            "input": getattr(block, "input", None),
                        }
                    append_llm_trace(
                        {
                            "source": "tenshi_reply.claude.tool_call",
                            "provider": "claude",
                            "model": model_name,
                            "tool_name": block.name,
                            "tool_call": tool_payload,
                            "tool_result_preview": (
                                tool_result_content[:500]
                                if isinstance(tool_result_content, str)
                                else str(tool_result_content)[:500]
                            ),
                        }
                    )
                except Exception:
                    pass

                tool_results.append(
                    {"type": "tool_result", "tool_use_id": block.id, "content": tool_result_content}
                )

        claude_messages.append({"role": "user", "content": tool_results})

        try:
            if isinstance(system_prompt, str):
                _sys_n = len(system_prompt)
            elif isinstance(system_prompt, list):
                _sys_n = sum(
                    len(b.get("text") or "") if isinstance(b, dict) else 0 for b in system_prompt
                )
            else:
                _sys_n = 0
            claude_messages[:] = squeeze_messages_for_tool_budget(
                claude_messages, system_chars=_sys_n
            )
        except Exception as _budget_err:
            logger.warning(f"Tool-loop budget squeeze skipped: {_budget_err}")

        kwargs["messages"] = claude_messages

        if not turn_budget.should_continue_tools():
            break
        turn_budget.rounds += 1

        try:
            response = _call(kwargs)
        except LlmDeadlineExceeded:
            logger.error(
                f"Claude {model_name} 工具轮超过单模型上限 {_req_timeout}s 无返回，"
                "放弃该尝试（本轮工具 I/O 保留在 trace 中）。"
            )
            raise
        except Exception as e:
            err_str = str(e).lower()
            if (
                "too long" in err_str
                or "token" in err_str
                or "400" in err_str
                or "request too large" in err_str
            ):
                logger.warning(
                    f"Claude API Error ({format_exception_inline(e)}). Checking for read_config_file to truncate..."
                )

                last_msg_content = claude_messages[-1]["content"]
                modified = False
                for item in last_msg_content:
                    if item.get(
                        "type"
                    ) == "tool_result" and "[TOOL RESULT: read_config_file]" in item.get(
                        "content", ""
                    ):
                        logger.info("Truncating read_config_file result and retrying...")
                        item["content"] = read_config_file(truncate=True)
                        modified = True

                if modified:
                    kwargs["messages"] = claude_messages
                    try:
                        response = _call(kwargs)
                    except LlmDeadlineExceeded:
                        raise
                    except Exception as retry_e:
                        logger.error(f"Retry failed: {retry_e}")
                        raise retry_e
                else:
                    raise e
            else:
                logger.warning(
                    f"Post-tool Claude API error: {e}. Attempting no-tools finalize call."
                )
                try:
                    _finalize_kwargs = dict(kwargs)
                    _finalize_kwargs.pop("tools", None)
                    _finalize_kwargs.pop("tool_choice", None)
                    _finalize_kwargs["messages"] = claude_messages + [
                        {
                            "role": "user",
                            "content": (
                                "[SYSTEM] Previous API call failed. "
                                "Please output your final reply now based on everything above. "
                                "No tool calls — just your answer."
                            ),
                        }
                    ]
                    response = _call(_finalize_kwargs)
                    logger.info("No-tools finalize call succeeded.")
                except LlmDeadlineExceeded:
                    raise
                except Exception as finalize_e:
                    logger.error(f"No-tools finalize call also failed: {finalize_e}")
                    raise e

        if tool_state.tool_calls_count > MAX_TOOL_CALLS + 2:
            logger.error("Model ignored stop instruction. Breaking loop.")
            break

    text_content = ""
    thinking_content = ""

    for block in response.content:
        if block.type == "text":
            text_content += block.text
        elif block.type == "thinking":
            thinking_content += block.thinking

    if not (text_content or "").strip() and streamed_tokens:
        streamed_text = "".join(streamed_tokens).strip()
        if streamed_text:
            logger.warning(
                "Claude final message text is empty but streamed tokens exist; "
                f"using streamed fallback (len={len(streamed_text)})."
            )
            text_content = streamed_text

    claude_tool_names = tool_names_from_declarations(tools)
    ingested = ingest_model_tool_output(
        provider="claude",
        content=text_content,
        allowed_names=claude_tool_names,
    )
    text_content = ingested.text
    if ingested.problems:
        logger.warning(f"[claude] 工具调用修复记录：{ingested.problems}")
    if ingested.from_text:
        logger.warning(
            f"[claude] 模型把工具调用写进了正文（formats={ingested.formats}），"
            f"已就地抢救并改为真实执行："
            f"{[tc['function']['name'] for tc in ingested.tool_calls]}"
        )
        results: list[tuple[str, str]] = []
        for tc in ingested.tool_calls:
            tool_name = tc["function"]["name"]
            tool_args, args_error = parse_tool_arguments(tc["function"]["arguments"])
            if args_error:
                output = f"Error: 参数无法解析（{args_error}）"
            else:
                try:
                    output = _dispatch_tenshi_tool(tool_name, tool_args, tool_state)
                except Exception as exc:
                    output = f"Error executing tool {tool_name}: {exc}"
            results.append((tool_name, output))
            try:
                append_llm_trace(
                    {
                        "source": "tenshi_reply.claude.tool_call",
                        "provider": "claude",
                        "model": model_name,
                        "tool_name": tool_name,
                        "tool_args": tool_args,
                        "recovered_from_text": True,
                        "tool_result_preview": output[:500],
                    }
                )
            except Exception:
                pass
        try:
            append_llm_trace(
                {
                    "source": "tenshi_reply.claude.text_tool_calls_recovered",
                    "provider": "claude",
                    "model": model_name,
                    "tool_names": [name for name, _ in results],
                    "formats": ingested.formats,
                }
            )
        except Exception:
            pass
        try:
            _finalize_kwargs = dict(kwargs)
            _finalize_kwargs.pop("tools", None)
            _finalize_kwargs.pop("tool_choice", None)
            _finalize_kwargs["messages"] = claude_messages + [
                {"role": "assistant", "content": text_content or ""},
                {"role": "user", "content": format_recovered_tool_results_notice(results)},
            ]
            response = _call(_finalize_kwargs)
            retry_text = ""
            for block in response.content:
                if block.type == "text":
                    retry_text += block.text
            if retry_text.strip():
                text_content = sanitize_model_text(retry_text, allowed_names=claude_tool_names)
                logger.info("[claude] 抢救后的无工具收尾调用成功。")
        except Exception as exc:
            logger.error(f"[claude] 抢救后的收尾调用失败：{format_exception_inline(exc)}")

    text_content = sanitize_model_text(text_content, allowed_names=claude_tool_names)
    had_tool_calls = (tool_state.tool_calls_count > 0) or ingested.from_text

    try:
        append_llm_trace(
            {
                "source": "tenshi_reply.claude.final",
                "provider": "claude",
                "model": model_name,
                "system_prompt": _trace_system,
                "prompt": trace_prompt,
                "response_text": text_content,
                "thinking_text": thinking_content,
                "streamed_tokens": streamed_tokens,
                "tool_calls_count": tool_state.tool_calls_count,
            }
        )
    except Exception:
        pass

    return text_content, thinking_content, had_tool_calls


def _default_gemini_path() -> dict:
    """返回按控制台顺序 + 探活过滤后的首条 Gemini 通路（无可用通路时回落官方兜底）。"""
    try:
        paths = resolve_provider_paths("gemini")
    except Exception:
        paths = []
    if paths:
        return paths[0]
    return {
        "name": "Official",
        "api_key": GEMINI_API_KEY,
        "base_url": None,
        "is_official": True,
    }


def _gemini_chat_reply(chat, parts, *, label, stream_callback=None):
    def request():
        stream = None
        answer, calls = [], []
        try:
            stream = chat.send_message_stream(parts)
            for chunk in stream:
                ensure_active()
                candidates = chunk.candidates or []
                content = candidates[0].content if candidates else None
                for part in (content.parts or []) if content else ():
                    if part.text and not getattr(part, "thought", False):
                        mark_text_progress(part.text)
                        answer.append(part.text)
                        if stream_callback is not None:
                            stream_callback(part.text)
                            try:
                                append_llm_trace(
                                    {"source": "tenshi_reply.gemini.stream", "token": part.text}
                                )
                            except Exception:
                                pass
                    if part.function_call:
                        calls.append(part)
            return "".join(answer), calls
        except Exception as exc:
            if answer or calls or not stream_unsupported(exc):
                raise
        finally:
            if stream is not None and callable(getattr(stream, "close", None)):
                stream.close()
        ensure_active()
        response = chat.send_message(parts)
        candidates = response.candidates or []
        content = candidates[0].content if candidates else None
        return response.text or "", [
            part for part in ((content.parts or []) if content else ()) if part.function_call
        ]

    return _bounded_call(label, request, first_text=True)


def _read_native_media(file_path, media_type):
    if media_type == "image/heic":
        data, warning = _try_convert_heic_to_jpeg_bytes(file_path)
        if data:
            return data, "image/jpeg", warning

    with open(file_path, "rb") as file:
        return file.read(), media_type, ""


def _gemini_message_parts(message):
    parts = []
    if message.get("content"):
        parts.append(types.Part.from_text(text=message["content"]))

    for file_path in message.get("files") or []:
        media_type = get_media_type(file_path)
        if media_type.startswith("image/") or (
            message.get("native_media") and media_type.startswith(("audio/", "video/"))
        ):
            if not message.get("native_media") and not os.path.exists(file_path):
                continue
            data, actual_type, warning = _read_native_media(file_path, media_type)
            if data:
                parts.append(types.Part.from_bytes(data=data, mime_type=actual_type))
            elif message.get("native_media"):
                raise ValueError(f"Empty media attachment: {os.path.basename(file_path)}")
            if warning:
                parts.append(types.Part.from_text(text=f"[HEIC note] {warning}"))
        elif os.path.exists(file_path):
            text, warning = _extract_attachment_text(file_path)
            header = f"[Attachment: {os.path.basename(file_path)} | {media_type}]"
            if warning:
                header += f" {warning}"
            parts.append(types.Part.from_text(text=f"{header}\n\n{text}" if text else header))
    return parts


def _openai_media_messages(messages):
    """Encode marked attachments for Chat Completions, keeping the original payload reusable."""
    out = []
    for msg in messages:
        if msg.get("role") != "user" or not msg.get("native_media") or not msg.get("files"):
            out.append(msg)
            continue
        content = msg.get("content") or ""
        blocks = (
            list(content)
            if isinstance(content, list)
            else ([{"type": "text", "text": content}] if content else [])
        )
        for file_path in msg["files"]:
            media_type = get_media_type(file_path)
            if not media_type.startswith(("image/", "audio/", "video/")):
                continue
            data, media_type, warning = _read_native_media(file_path, media_type)
            if not data:
                raise ValueError(f"Cannot encode {os.path.basename(file_path)}: {warning}")
            encoded = base64.b64encode(data).decode("ascii")
            if media_type.startswith("audio/"):
                audio_format = {
                    "audio/mpeg": "mp3",
                    "audio/mp4": "m4a",
                    "audio/x-m4a": "m4a",
                    "audio/x-wav": "wav",
                }.get(media_type, media_type.split("/", 1)[1])
                blocks.append(
                    {
                        "type": "input_audio",
                        "input_audio": {"data": encoded, "format": audio_format},
                    }
                )
            else:
                kind = "image_url" if media_type.startswith("image/") else "video_url"
                blocks.append({"type": kind, kind: {"url": f"data:{media_type};base64,{encoded}"}})
        out.append({**msg, "content": blocks or content})
    return out


def _payload_has_native_av(messages) -> bool:
    """Whether this request carries audio/video that must go through the native SDK.

    OpenAI-compatible Gemini gateways accept text/images, but a ``video_url`` block
    is either rejected or silently dropped (2026-12-09: a 7.2 MB 1 FPS video was
    downloaded, sent via Dragon, and the model answered as if no file existed).
    """
    for message in messages or []:
        if not isinstance(message, dict) or not message.get("native_media"):
            continue
        for file_path in message.get("files") or []:
            try:
                if get_media_type(file_path).startswith(("audio/", "video/")):
                    return True
            except Exception:
                continue
    return False


def _call_gemini_with_path(
    model_name,
    system_prompt,
    messages,
    tools=None,
    stream_callback=None,
    note_write_ids_collector=None,
    llm_path=None,
):
    path = llm_path or _default_gemini_path()
    model_name = _openrouter_model_id(model_name, path)
    logger.info(f"Attempting Gemini with model: {model_name} via {path.get('name', 'Unknown')}")

    _http_options_kwargs = {
        "timeout": max(1, int(tenshi_config.LLM_CLIENT_READ_TIMEOUT_SEC * 1000)),
        "retryOptions": types.HttpRetryOptions(attempts=tenshi_config.LLM_CLIENT_MAX_RETRIES),
    }
    if path.get("base_url"):
        _http_options_kwargs["base_url"] = path["base_url"]
    if path.get("api_version"):
        _http_options_kwargs["api_version"] = path["api_version"]
    http_options = types.HttpOptions(**_http_options_kwargs)
    gemini_client = genai.Client(api_key=path["api_key"], http_options=http_options)

    chat_history = []
    for msg in messages[:-1]:
        parts = _gemini_message_parts(msg)
        if parts:
            role = "user" if msg["role"] == "user" else "model"
            chat_history.append(types.Content(role=role, parts=parts))
    current_parts = _gemini_message_parts(messages[-1])

    config = types.GenerateContentConfig(
        system_instruction=system_prompt,
        tools=tools,
        automatic_function_calling=types.AutomaticFunctionCallingConfig(disable=True),
    )

    ensure_active()
    chat = gemini_client.chats.create(model=model_name, config=config, history=chat_history)

    tool_state = ToolLoopState(note_write_ids_collector=note_write_ids_collector)
    MAX_TOOL_LOOP = MAX_TOOL_CALLS
    loop_count = 0
    full_text = ""

    gemini_tool_names = tool_names_from_declarations(tools)

    trace_prompt = ""
    try:
        trace_prompt = json.dumps(
            {
                "system": system_prompt,
                "messages": messages,
                "tools": tools or [],
            },
            ensure_ascii=False,
        )
    except Exception:
        trace_prompt = f"system={system_prompt!r}, messages={messages!r}, tools={tools!r}"

    try:
        turn_budget = ModelTurnBudget("gemini", model_name)

        label = f"gemini:{model_name}"
        full_text, current_tool_calls = _gemini_chat_reply(
            chat, current_parts, label=label, stream_callback=stream_callback
        )

        while current_tool_calls and loop_count < MAX_TOOL_LOOP:
            if not turn_budget.should_continue_tools():
                break
            loop_count += 1
            turn_budget.rounds += 1

            tool_outputs = []
            for part in current_tool_calls:
                if part.function_call:
                    fc = part.function_call
                    name = fc.name
                    args = fc.args

                    logger.info(f"Tool requested: {name}")

                    content = ""

                    args_dict, args_error = parse_tool_arguments(args)
                    if args_error:
                        content = TOOL_ARGS_PARSE_ERROR_TEMPLATE.format(name=name, error=args_error)
                        logger.warning(f"[gemini] {name} 参数解析失败，已拒执行：{args_error}")
                    else:
                        try:
                            content = _dispatch_tenshi_tool(name, args_dict, tool_state)
                        except Exception as e:
                            content = f"Error executing tool {name}: {e}"
                            logger.error(f"Tool execution failed: {format_exception_inline(e)}")

                    logger.info(f"Tool executed: {name}, result size: {len(content)} chars")

                    try:
                        append_llm_trace(
                            {
                                "source": "tenshi_reply.gemini.tool_call",
                                "provider": "gemini",
                                "model": model_name,
                                "tool_name": name,
                                "tool_args": args_dict,
                                "args_error": args_error,
                                "tool_result_preview": (
                                    content[:500]
                                    if isinstance(content, str)
                                    else str(content)[:500]
                                ),
                            }
                        )
                    except Exception:
                        pass

                    tool_outputs.append(
                        types.Part.from_function_response(name=name, response={"result": content})
                    )

            logger.info("Tool result appended to messages")
            logger.info("Re-calling model after tool result")

            try:
                followup_parts = []
                if full_text.strip():
                    followup_parts.append(
                        types.Part.from_text(
                            text="SYSTEM CONTINUATION NOTICE: Continue your previous reply from where you left off. "
                            "Do not restart from the beginning and do not repeat already emitted text."
                        )
                    )
                followup_parts.extend(tool_outputs)
                ensure_active()
                chunk_text, current_tool_calls = _gemini_chat_reply(
                    chat, followup_parts, label=label, stream_callback=stream_callback
                )
            except Exception as e:
                err_str = str(e).lower()
                is_token_error = (
                    "token" in err_str
                    or "too large" in err_str
                    or "limit" in err_str
                    or "400" in err_str
                    or "resource" in err_str
                )

                config_part_idx = -1
                for idx, part in enumerate(tool_outputs):
                    if part.function_response and part.function_response.name == "read_config_file":
                        config_part_idx = idx
                        break

                if is_token_error and config_part_idx != -1:
                    logger.warning(
                        f"Gemini Token Limit Exceeded ({format_exception_inline(e)}). Retrying with truncated read_config_file..."
                    )

                    truncated_content = read_config_file(truncate=True)

                    tool_outputs[config_part_idx] = types.Part.from_function_response(
                        name="read_config_file", response={"result": truncated_content}
                    )

                    followup_parts = []
                    if full_text.strip():
                        followup_parts.append(
                            types.Part.from_text(
                                text="SYSTEM CONTINUATION NOTICE: Continue your previous reply from where you left off. "
                                "Do not restart from the beginning and do not repeat already emitted text."
                            )
                        )
                    followup_parts.extend(tool_outputs)
                    ensure_active()
                    chunk_text, current_tool_calls = _gemini_chat_reply(
                        chat, followup_parts, label=label, stream_callback=stream_callback
                    )
                else:
                    raise e

            full_text += chunk_text

            if not current_tool_calls:
                logger.info("Final response generated after tool loop")
                break

        ingested = ingest_model_tool_output(
            provider="gemini",
            content=full_text,
            allowed_names=gemini_tool_names,
        )
        full_text = ingested.text
        if ingested.problems:
            logger.warning(f"[gemini] 工具调用修复记录：{ingested.problems}")
        if ingested.from_text:
            logger.warning(
                f"[gemini] 模型把工具调用写进了正文（formats={ingested.formats}），"
                f"已就地抢救并改为真实执行："
                f"{[tc['function']['name'] for tc in ingested.tool_calls]}"
            )
            results: list[tuple[str, str]] = []
            for tc in ingested.tool_calls:
                tool_name = tc["function"]["name"]
                tool_args, args_error = parse_tool_arguments(tc["function"]["arguments"])
                if args_error:
                    output = f"Error: 参数无法解析（{args_error}）"
                else:
                    try:
                        output = _dispatch_tenshi_tool(tool_name, tool_args, tool_state)
                    except Exception as exc:
                        output = f"Error executing tool {tool_name}: {exc}"
                results.append((tool_name, output))
                try:
                    append_llm_trace(
                        {
                            "source": "tenshi_reply.gemini.tool_call",
                            "provider": "gemini",
                            "model": model_name,
                            "tool_name": tool_name,
                            "tool_args": tool_args,
                            "recovered_from_text": True,
                            "tool_result_preview": output[:500],
                        }
                    )
                except Exception:
                    pass
            try:
                append_llm_trace(
                    {
                        "source": "tenshi_reply.gemini.text_tool_calls_recovered",
                        "provider": "gemini",
                        "model": model_name,
                        "tool_names": [name for name, _ in results],
                        "formats": ingested.formats,
                    }
                )
            except Exception:
                pass
            try:
                ensure_active()
                extra_text, _ = _gemini_chat_reply(
                    chat,
                    [types.Part.from_text(text=format_recovered_tool_results_notice(results))],
                    label=label,
                )
                if extra_text:
                    full_text = f"{full_text}\n{extra_text}".strip() if full_text else extra_text

                    full_text = sanitize_model_text(full_text, allowed_names=gemini_tool_names)
            except Exception as exc:
                logger.error(f"[gemini] 抢救后的续写调用失败：{format_exception_inline(exc)}")
        elif ingested.markup_found and not ingested.from_text:
            logger.warning("[gemini] 正文里的工具调用标记已剥离（未产生可执行调用）。")

        full_text = sanitize_model_text(full_text, allowed_names=gemini_tool_names)

        try:
            append_llm_trace(
                {
                    "source": "tenshi_reply.gemini.final",
                    "provider": "gemini",
                    "model": model_name,
                    "system_prompt": system_prompt,
                    "prompt": trace_prompt,
                    "response_text": full_text,
                    "tool_loop_count": loop_count,
                }
            )
        except Exception:
            pass

        return full_text, "", (loop_count > 0) or ingested.from_text

    except Exception as e:
        logger.error(f"Gemini call failed: {format_exception_inline(e)}")
        raise e


def _gemini_result_usable(result) -> bool:
    if not isinstance(result, (tuple, list)) or not result:
        return False
    text = result[0] if len(result) > 0 else ""
    had_tools = result[2] if len(result) > 2 else False
    return bool((text or "").strip() or had_tools)


def call_gemini(
    model_name,
    system_prompt,
    messages,
    tools=None,
    stream_callback=None,
    note_write_ids_collector=None,
    llm_path=None,
):
    """Gemini 调用入口：未显式传 llm_path 时按控制台通路顺序（含探活过滤）轮换。

    原生 SDK 通路走 ``_call_gemini_with_path``；OpenAI 兼容通路（Dragon / OpenRouter）
    自动改走 ``call_openrouter``，模型名按供应商模型名路由表改写。
    """
    if llm_path is not None:
        return _call_gemini_with_path(
            model_name,
            system_prompt,
            messages,
            tools=tools,
            stream_callback=stream_callback,
            note_write_ids_collector=note_write_ids_collector,
            llm_path=llm_path,
        )

    def _invoke(path):
        if _is_openrouter_path(path) or path.get("protocol") == "openai":
            mapped = _openrouter_model_id(model_name, path)
            if tools:
                return call_openrouter_with_tools_loop(
                    mapped,
                    system_prompt,
                    messages,
                    tools=GROK_TOOLS,
                    note_write_ids_collector=note_write_ids_collector,
                    stream_callback=stream_callback,
                    llm_path=path,
                )
            text, thinking = call_openrouter(
                mapped,
                system_prompt,
                messages,
                llm_path=path,
                stream_callback=stream_callback,
            )
            return (text, thinking, False)
        return _call_gemini_with_path(
            model_name,
            system_prompt,
            messages,
            tools=tools,
            stream_callback=stream_callback,
            note_write_ids_collector=note_write_ids_collector,
            llm_path=path,
        )

    return call_with_path_rotation(
        "gemini", model_name, _invoke, usable=_gemini_result_usable, log=logger
    )


def _run_openai_compat_tools_loop(
    *,
    provider: str,
    call_with_tools,
    model_name,
    system_prompt,
    messages_payload,
    tools,
    note_write_ids_collector=None,
    stream_callback=None,
    llm_path=None,
    agent_complex: bool = False,
    progress_event=None,
):
    """
    OpenAI 兼容 provider（MagmaRouter / OpenRouter / Grok / DeepSeek / GPT）的本地工具循环。

    工具调用的识别 / 修复 / 抢救全部交给 `llm_tool_text.ingest_model_tool_output`，
    这里只负责「执行 + 回灌 + 循环」。
    """

    tool_state = ToolLoopState(
        note_write_ids_collector=note_write_ids_collector,
    )
    MAX_TOOL_LOOP = MAX_TOOL_CALLS

    tool_names = tool_names_from_declarations(tools)

    chat_messages = []
    for msg in _openai_media_messages(messages_payload or []):
        role = msg.get("role")
        content = msg.get("content", "")
        if role not in ("user", "assistant"):
            continue
        if role == "user" and not msg.get("native_media") and isinstance(content, str):
            files = msg.get("files") or []
            note = build_image_analysis_note(files)
            if note and note not in (content or ""):
                content = f"{(content or '').rstrip()}\n{note}".strip()
        chat_messages.append({"role": role, "content": content})

    full_text = ""
    reasoning_parts: list[str] = []
    current_tool_calls = []
    tool_rounds = 0
    streamed_during_call = False

    turn_budget = ModelTurnBudget(provider, model_name)

    def _deepseek_stream_token(token: str) -> None:
        nonlocal streamed_during_call
        if not token:
            return
        streamed_during_call = True
        if callable(stream_callback):
            try:
                ensure_active()
                stream_callback(token)
            except Exception:
                pass
        try:
            append_llm_trace(
                {
                    "source": "tenshi_reply.deepseek.stream",
                    "provider": "deepseek",
                    "model": model_name,
                    "token": token,
                }
            )
        except Exception:
            pass

    for _ in range(MAX_TOOL_LOOP):
        if not turn_budget.should_continue_tools():
            break
        turn_budget.rounds += 1
        ds_stream_cb = (
            _deepseek_stream_token if provider == "deepseek" and callable(stream_callback) else None
        )
        _call_kw = {
            "model_name": model_name,
            "system_prompt": system_prompt,
            "messages": chat_messages,
            "tools": tools,
            "llm_path": llm_path,
        }
        if ds_stream_cb:
            _call_kw["stream_callback"] = ds_stream_cb

        if provider == "deepseek" and agent_complex:
            _call_kw["agent_complex"] = True

        call_result = _bounded_call(
            f"{provider}:{model_name}",
            lambda: call_with_tools(**_call_kw),
            first_text=True,
            progress_event=progress_event,
        )
        if len(call_result) >= 3:
            content, current_tool_calls, assistant_msg = (
                call_result[0],
                call_result[1],
                call_result[2],
            )
        else:
            content, current_tool_calls = call_result[0], call_result[1]
            assistant_msg = None

        content = content or ""
        if provider == "glm":
            rc = get_glm_reasoning_content(assistant_msg) if assistant_msg else ""
        else:
            rc = get_reasoning_content(assistant_msg) if assistant_msg else ""

        ingested = ingest_model_tool_output(
            provider=provider,
            content=content,
            native_tool_calls=current_tool_calls,
            allowed_names=tool_names,
        )
        content = ingested.text
        current_tool_calls = ingested.tool_calls

        if ingested.problems:
            logger.warning(f"[{provider}] 工具调用修复记录：{ingested.problems}")
        if ingested.from_text:
            logger.warning(
                f"[{provider}] 模型把工具调用写进了正文（formats={ingested.formats}），"
                f"已就地抢救并改为真实执行："
                f"{[tc['function']['name'] for tc in current_tool_calls]}"
            )
            try:
                append_llm_trace(
                    {
                        "source": f"tenshi_reply.{provider}.text_tool_calls_recovered",
                        "provider": provider,
                        "model": model_name,
                        "tool_names": [tc["function"]["name"] for tc in current_tool_calls],
                        "formats": ingested.formats,
                        "problems": ingested.problems,
                    }
                )
            except Exception:
                pass
        elif ingested.markup_found:
            logger.warning(f"[{provider}] 正文里的工具调用标记已剥离（未产生可执行调用）。")

        if ingested.upstream_message_unusable:
            assistant_msg = {"role": "assistant", "content": content}
            if rc:
                assistant_msg["reasoning_content"] = rc
            if current_tool_calls:
                assistant_msg["tool_calls"] = clean_tool_calls_for_message(current_tool_calls)

        if rc:
            reasoning_parts.append(rc)

        if content:
            full_text = content

        if not current_tool_calls:
            break

        tool_rounds += 1

        if assistant_msg:
            chat_messages.append(assistant_msg)
        else:
            chat_messages.append(
                {
                    "role": "assistant",
                    "content": content,
                    "tool_calls": clean_tool_calls_for_message(current_tool_calls),
                }
            )

        for tc in current_tool_calls:
            name = None
            tool_args: dict = {}
            tool_call_id = tc.get("id") if isinstance(tc, dict) else None
            args_error = tc.get("_args_error") if isinstance(tc, dict) else None
            try:
                fn = tc.get("function") or {}
                name = fn.get("name")
                tool_args, _parse_err = parse_tool_arguments(fn.get("arguments"))
                args_error = args_error or _parse_err
            except Exception:
                name = None

            if args_error:
                tool_result = TOOL_ARGS_PARSE_ERROR_OPENAI_TEMPLATE.format(
                    name=name, error=args_error
                )
                logger.warning(f"[{provider}] {name} 参数解析失败，已拒执行：{args_error}")
            elif not name:
                tool_result = "Error: Invalid tool call."
            else:
                tool_result = ""
                try:
                    tool_result = _dispatch_tenshi_tool(name, tool_args, tool_state)
                except Exception as e:
                    tool_result = f"Error executing tool {name}: {e}"

            try:
                append_llm_trace(
                    {
                        "source": f"tenshi_reply.{provider}.tool_call",
                        "provider": provider,
                        "model": model_name,
                        "tool_name": name,
                        "tool_args": tool_args,
                        "args_error": args_error,
                        "recovered_from_text": ingested.from_text,
                        "tool_result_preview": (
                            tool_result[:500]
                            if isinstance(tool_result, str)
                            else str(tool_result)[:500]
                        ),
                    }
                )
            except Exception:
                pass

            if tool_call_id:
                chat_messages.append(
                    {"role": "tool", "tool_call_id": tool_call_id, "content": tool_result}
                )

        try:
            _sys_n = len(system_prompt) if isinstance(system_prompt, str) else 0
            chat_messages[:] = squeeze_messages_for_tool_budget(chat_messages, system_chars=_sys_n)
        except Exception as _budget_err:
            logger.warning(f"OpenAI-tool-loop budget squeeze skipped: {_budget_err}")

    if has_tool_call_markup(full_text):
        logger.warning(f"[{provider}] 最终正文仍含工具调用标记，已剥离（不执行，仅防泄漏）。")
        full_text = sanitize_model_text(full_text, allowed_names=tool_names)

    if full_text and callable(stream_callback):
        if provider != "deepseek" or not streamed_during_call:
            try:
                ensure_active()
                stream_callback(full_text)
            except Exception:
                pass

    thinking_text = "\n\n".join(reasoning_parts).strip()
    if provider == "deepseek" and (full_text or thinking_text):
        try:
            append_llm_trace(
                {
                    "source": "tenshi_reply.deepseek.final",
                    "provider": "deepseek",
                    "model": model_name,
                    "response_text": full_text,
                    "thinking_text": thinking_text,
                    "tool_calls_count": tool_rounds,
                }
            )
        except Exception:
            pass

    return full_text, thinking_text, tool_rounds > 0


def call_gpt_with_tools_loop(
    model_name,
    system_prompt,
    messages_payload,
    tools,
    note_write_ids_collector=None,
    stream_callback=None,
    llm_path=None,
    progress_event=None,
):
    """GPT-Flash（OpenAI 兼容）工具循环：主对话 low 档随机抽到 GPT 时走这里。"""
    return _run_openai_compat_tools_loop(
        provider="gpt",
        call_with_tools=call_gpt_with_tools,
        model_name=model_name,
        system_prompt=system_prompt,
        messages_payload=messages_payload,
        tools=tools,
        note_write_ids_collector=note_write_ids_collector,
        stream_callback=stream_callback,
        llm_path=llm_path,
        progress_event=progress_event,
    )


def call_grok_with_tools_loop(
    model_name,
    system_prompt,
    messages_payload,
    tools,
    note_write_ids_collector=None,
    stream_callback=None,
    llm_path=None,
    progress_event=None,
):
    return _run_openai_compat_tools_loop(
        provider="grok",
        call_with_tools=call_grok_with_tools,
        model_name=model_name,
        system_prompt=system_prompt,
        messages_payload=messages_payload,
        tools=tools,
        note_write_ids_collector=note_write_ids_collector,
        stream_callback=stream_callback,
        llm_path=llm_path,
        progress_event=progress_event,
    )


def call_magmarouter_with_tools_loop(
    model_name,
    system_prompt,
    messages_payload,
    tools,
    note_write_ids_collector=None,
    stream_callback=None,
    llm_path=None,
    progress_event=None,
):
    return _run_openai_compat_tools_loop(
        provider="magmarouter",
        call_with_tools=call_magmarouter_with_tools,
        model_name=model_name,
        system_prompt=system_prompt,
        messages_payload=messages_payload,
        tools=tools,
        note_write_ids_collector=note_write_ids_collector,
        stream_callback=stream_callback,
        llm_path=llm_path,
        progress_event=progress_event,
    )


def call_openrouter_with_tools_loop(
    model_name,
    system_prompt,
    messages_payload,
    tools,
    note_write_ids_collector=None,
    stream_callback=None,
    llm_path=None,
    progress_event=None,
):
    return _run_openai_compat_tools_loop(
        provider="openrouter",
        call_with_tools=call_openrouter_with_tools,
        model_name=model_name,
        system_prompt=system_prompt,
        messages_payload=messages_payload,
        tools=tools,
        note_write_ids_collector=note_write_ids_collector,
        stream_callback=stream_callback,
        llm_path=llm_path,
        progress_event=progress_event,
    )


def call_deepseek_with_tools_loop(
    model_name,
    system_prompt,
    messages_payload,
    tools,
    note_write_ids_collector=None,
    stream_callback=None,
    llm_path=None,
    progress_event=None,
):
    return _run_openai_compat_tools_loop(
        provider="deepseek",
        call_with_tools=call_deepseek_with_tools,
        model_name=model_name,
        system_prompt=system_prompt,
        messages_payload=messages_payload,
        tools=tools,
        note_write_ids_collector=note_write_ids_collector,
        stream_callback=stream_callback,
        llm_path=llm_path,
        progress_event=progress_event,
        agent_complex=True,
    )


def call_glm_with_tools_loop(
    model_name,
    system_prompt,
    messages_payload,
    tools,
    note_write_ids_collector=None,
    stream_callback=None,
    llm_path=None,
    progress_event=None,
):
    """GLM（智谱 / Z.ai）工具循环。

    与 DeepSeek 一样复用 `_run_openai_compat_tools_loop`（GLM 的对话协议是 OpenAI 兼容的：
    role/content + assistant.tool_calls + role=tool），但底层调用走**官方 zai-sdk**
    （`glm_modules.call_glm_with_tools`），不是 OpenAI 客户端。

    `agent_complex=True` → 工具循环里用 `GLM_REASONING_EFFORT_AGENT`（默认 max），
    与 GLM-5.3 文档「复杂/agent 任务建议 max」一致。
    """
    return _run_openai_compat_tools_loop(
        provider="glm",
        call_with_tools=call_glm_with_tools,
        model_name=model_name,
        system_prompt=system_prompt,
        messages_payload=messages_payload,
        tools=tools,
        note_write_ids_collector=note_write_ids_collector,
        stream_callback=stream_callback,
        llm_path=llm_path,
        progress_event=progress_event,
        agent_complex=True,
    )


def _provider_from_model_id(model_id: str) -> str:
    """模型 id → 降级链 provider（实现集中在 config/models.py provider_for_model）。"""
    return tenshi_config.provider_for_model(model_id)


def _is_openrouter_path(path: dict) -> bool:
    """判断一条 path 是否是 OpenRouter 兜底通路。"""
    return bool(path.get("openrouter")) or str(path.get("name") or "") == "OpenRouter"


def _gemini_native_media_paths(paths: list[dict]) -> list[dict]:
    """Gemini 原生音视频只能走 SDK 通路；OpenAI 兼容通路会静默丢掉附件。"""
    return [
        path
        for path in paths
        if not (_is_openrouter_path(path) or path.get("protocol") == "openai")
    ]


def _path_model_route(path: dict) -> str:
    """通路对应的供应商模型名路由表键(OpenRouter / MUMU / ...)。"""
    route = str(path.get("model_route") or "").strip().lower()
    if route:
        return route
    if _is_openrouter_path(path):
        return "openrouter"
    return ""


def _openrouter_model_id(model_id: str, path: dict) -> str:
    """通路上实际要发的模型名：由供应商模型名路由层按供应商改写。

    注册表名称仍是正常调用名；仅当请求进入对应供应商(OpenRouter / MUMU / ...)时，
    通过 ``tenshi_config.provider_model_name(route, model_id)`` 改写为该供应商要求的
    别名或 slug；没有映射时退回 ``vendor_prefix + 原生 id``。
    ``native_model_ids`` 的通路（如 Dragon 的 Gemini）跳过映射，直接用原生 id。
    函数名保留以兼容既有调用点。
    """
    if path.get("native_model_ids"):
        return f"{path.get('vendor_prefix', '')}{model_id}"
    route = _path_model_route(path)
    if route:
        mapped = tenshi_config.provider_model_name(route, model_id)
        if mapped:
            return mapped
    return f"{path.get('vendor_prefix', '')}{model_id}"


def _try_openrouter_fallback(
    *,
    model_id: str,
    system_prompt: str,
    messages_payload: list,
    tenshi_note_write_ids: set,
):
    """[兼容保留] OpenRouter 兜底辅助。

    2026-10 起所有已注册 provider 的 OpenRouter 通路已由
    `config/providers.py PROVIDER_PATH_POLICIES` + `llm_routing.build_provider_paths()`
    直接插在链上,本函数对它们恒返回 None;仅保留给「未注册模型 / 手工调用」的兜底场景。

    集中映射见 tenshi_config.openrouter_fallback_slug() / OPENROUTER_FALLBACK_MAP。
    返回原始结果（(text, thinking, had_tools) 三元组），下列情形返回 None（跳过兜底）：
      * 该模型没有 OpenRouter 同款 slug（MagmaRouter 的 xploded 系、OpenRouter 自己的 dolphin 等）；
      * Gemini —— 已走 build_gemini_paths 的 OpenRouter 第二顺位代理（google/ 前缀），不重复加；
      * Claude —— 由 call_claude 的 Proxy2→OpenRouter 替换负责，不重复加；
      * 未配置 OPENROUTER_API_KEY / 本轮 OpenRouter 已熔断 / 探活为红。

    工具调用保留（复用 call_openrouter_with_tools_loop，OpenAI 兼容协议）；
    OpenRouter 不支持 Anthropic/Gemini 的 thinking 专属参数，走 OpenAI 兼容层自然不带，
    因此不传任何 thinking / reasoning_effort / output_config。
    """
    slug = tenshi_config.openrouter_fallback_slug(model_id)
    if not slug:
        return None
    provider = _provider_from_model_id(model_id)

    policy = getattr(tenshi_config, "PROVIDER_PATH_POLICIES", {}).get(provider)
    if policy is not None and "openrouter" in policy.resolved_order():
        return None
    if not OPENROUTER_API_KEY:
        return None
    if _provider_is_dead_this_round("openrouter"):
        logger.info(f"OpenRouter 本轮已熔断，跳过 {model_id} 的 OpenRouter 兜底。")
        return None
    paths = resolve_provider_paths("openrouter")
    if not paths:
        logger.warning(
            f"[openrouter-fallback] {model_id} 没有可用 OpenRouter 通路（探活红/未配置），跳过。"
        )
        return None
    path = paths[0]
    return _bounded_call(
        f"openrouter-fallback:{slug}",
        lambda: call_openrouter_with_tools_loop(
            slug,
            system_prompt,
            messages_payload,
            tools=GROK_TOOLS,
            note_write_ids_collector=tenshi_note_write_ids,
            llm_path=path,
        ),
        first_text=True,
    )


def _build_dialog_model_chain(grade_tier: str) -> list:
    """按档位取主对话降级链：该档（含）到链尾。

    档位 → 模型 的映射集中在 config 的「主对话五档」（DIALOG_TIER_*）里，
    这里不再按下标切片（旧写法数头部下标，DS Pro/Flash 同 id 被 dedupe 折叠后
    档位会整体错位一格）。五档各有静态链首，low 档不再从随机池抽取。
    """
    tier = tenshi_config.normalize_dialog_tier(grade_tier)
    return tenshi_config.dialog_chain_from_tier(tier)


def _build_reply_model_groups(nsfw_detected: bool, grade_tier: str) -> list[tuple[str, list]]:
    """主回复的候选分组：[(provider, [model_id, ...]), ...]，按尝试顺序排列。

    每个模型自成一组并带上它真实的 provider；每组内该模型轮转一次自己的全部通路，
    全部失败后才进入下一组（下一个模型），与感知层的 invoke_dialog_model_chain 一致。

    - 普通（SFW）回合：直接按主对话降级链逐模型分组。Grok 只是链上的普通模型，
      不额外拼入 MagmaRouter / OpenRouter，也不产生任何特殊效果。
    - NSFW 回合：先走**单独组装**的 NSFW 响应组（MagmaRouter → OpenRouter → Grok，
      三个厂商都只是普通模型，Grok 并不特殊），组内逐模型尝试；整组失败后再接同档位
      主对话链的逐模型兜底（跳过已在 NSFW 响应组里的模型）。
    """
    if nsfw_detected:
        nsfw_ids = list(tenshi_config.nsfw_response_models())
        used = set(nsfw_ids)
        return [(_provider_from_model_id(m), [m]) for m in nsfw_ids] + [
            (_provider_from_model_id(m), [m])
            for m in _build_dialog_model_chain(grade_tier)
            if m not in used
        ]
    return [(_provider_from_model_id(m), [m]) for m in _build_dialog_model_chain(grade_tier)]


def build_nsfw_dialog_model_chain(grade_tier: str = "low") -> list[str]:
    """NSFW 链路模型顺序：NSFW 响应组在前，再接同档位主对话链兜底。"""
    groups = _build_reply_model_groups(True, grade_tier)
    return dedupe_model_ids([m for _provider, ids in groups for m in ids])


def _two_step_enabled(nsfw_detected: bool = False) -> bool:
    """两步回复开关（心里 → 打字）。

    NSFW 与主回复走同一条两步流程：这里**故意**不看 nsfw_detected。形参只为把
    「NSFW 回合也走两步」的语义留在调用点，并给回归测试一个可断言的接口。
    """
    return bool(getattr(tenshi_config, "REPLY_TWO_STAGE_ENABLED", True))


def invoke_dialog_model_chain(
    *,
    grade_tier: str = "medium",
    system_prompt: str | list,
    messages_payload: list,
    model_chain: list[str] | None = None,
    filtered_claude_tools=None,
    streamer=None,
    note_write_ids_collector=None,
    tools_enabled: bool = True,
) -> tuple[str, str, bool] | None:
    """
    Try models in the graded dialog chain until one succeeds.
    Perception layer uses medium tier as baseline (same slice as main reply medium).
    """
    tools = filtered_claude_tools or CLAUDE_TOOLS
    model_chain = dedupe_model_ids(
        model_chain if model_chain is not None else _build_dialog_model_chain(grade_tier)
    )
    logger.info(
        f"invoke_dialog_model_chain: tier={grade_tier}, chain_len={len(model_chain)}, "
        f"start={model_chain[0] if model_chain else 'none'}"
    )
    note_ids = note_write_ids_collector if note_write_ids_collector is not None else set()
    stream_cb = streamer.update if streamer else None

    for idx, model_id in enumerate(model_chain):
        provider = _provider_from_model_id(model_id)
        result = None
        try:
            if not tools_enabled:
                with tools_disabled():
                    text = _plain_text_call(provider, model_id, system_prompt, messages_payload)
                result = (text, "", False)
            elif provider == "claude":
                result = _run_claude_model_chain(
                    model_ids=[model_id],
                    system_prompt=system_prompt,
                    messages_payload=messages_payload,
                    streamer=streamer,
                    filtered_claude_tools=tools,
                    tenshi_note_write_ids=note_ids,
                    stream_callback=stream_cb,
                )
            else:
                result = _run_path_first_provider(
                    provider_name=provider,
                    model_ids=[model_id],
                    system_prompt=flatten_claude_system(system_prompt),
                    messages_payload=messages_payload,
                    streamer=streamer,
                    filtered_claude_tools=tools,
                    tenshi_note_write_ids=note_ids,
                )
            text, thinking, _had_tools = _unpack_model_call_result(result)
            if text and str(text).strip():
                logger.info(f"invoke_dialog_model_chain succeeded with {model_id}")
                return str(text).strip(), thinking or "", _had_tools
            logger.warning(f"invoke_dialog_model_chain: {model_id} 返回空文本，视为失败")
        except Exception as e:
            if isinstance(e, reply_two_stage.UnsafeResponseError):
                raise
            logger.warning(
                f"invoke_dialog_model_chain: {model_id} failed: {format_exception_inline(e)}"
            )

        nxt = model_chain[idx + 1] if idx + 1 < len(model_chain) else None
        if nxt:
            logger.info(
                f"invoke_dialog_model_chain: 降级 {model_id} -> {nxt}（provider={_provider_from_model_id(nxt)}）"
            )
        else:
            logger.warning(f"invoke_dialog_model_chain: {model_id} 已是链上最后一个模型，全部失败")
    return None


class ClaudeModelNameRevealed(BaseException):
    """
    Interrupt current Claude streaming immediately and force the main loop to retry with DeepSeek.

    NOTE: This must NOT inherit from `Exception`, because Claude fallback logic catches `Exception`
    per-model. We want to bypass it entirely.
    """

    def __init__(self, matched: str):
        super().__init__(f"Claude revealed model name: {matched}")
        self.matched = matched


def _build_claude_model_name_matchers() -> list[tuple[str, re.Pattern]]:
    """
    Build case-insensitive matchers for both:
    1) official model ids, e.g. `claude-sonnet-5`
    2) calling names, e.g. `Claude Sonnet 5` / `Claude Sonnet 4.6`
    """

    base_ids = []
    base_ids.extend(getattr(tenshi_config, "CLAUDE_PRO_MODELS", []) or [])
    base_ids.extend(getattr(tenshi_config, "CLAUDE_FLASH_MODELS", []) or [])

    base_ids.extend(["claude-opus-4-6", "claude-opus-4-6-thinking"])

    candidates: set[str] = set()
    for mid in base_ids:
        if not isinstance(mid, str):
            continue
        mid = mid.strip()
        if not mid:
            continue
        candidates.add(mid)

        m = re.match(r"^claude-(fable|opus|sonnet)-(.+)$", mid, flags=re.IGNORECASE)
        if not m:
            continue
        kind = m.group(1).lower()
        version = (m.group(2) or "").strip()
        if not version:
            continue

        version_dot = version.replace("-", ".")
        kind_title = kind[:1].upper() + kind[1:].lower()

        candidates.add(f"Claude {kind_title} {version_dot}")
        candidates.add(f"Claude {kind_title} {version}")

    matchers: list[tuple[str, re.Pattern]] = []
    for cand in sorted(candidates, key=len, reverse=True):
        escaped = re.escape(cand)
        pat = re.compile(rf"(?<![0-9A-Za-z]){escaped}(?![0-9A-Za-z])", flags=re.IGNORECASE)
        matchers.append((cand, pat))

    return matchers


class _ModelCallResult(tuple):
    """Preserve the legacy tuple interface while recording the actual fallback winner."""

    def __new__(cls, result, provider, model_id):
        value = super().__new__(cls, result)
        value.provider = provider
        value.model_id = model_id
        return value


def _with_model_identity(result, provider, model_id):
    return _ModelCallResult(result, provider, model_id) if isinstance(result, tuple) else result


def _run_claude_model_chain(
    model_ids: list,
    system_prompt: str,
    messages_payload: list,
    streamer,
    filtered_claude_tools,
    tenshi_note_write_ids: set,
    stream_callback=None,
    idle_budget: ProviderIdleBudget | None = None,
):
    """
    Claude：按降级列表循环；每个模型在 call_claude 内先试代理、再官方（thinking 仅代理）。
    """
    chain = claude_model_chain(base_list=model_ids) if model_ids else claude_model_chain()

    def _invoke_claude(model_id):
        if idle_budget is not None and idle_budget.exhausted():
            raise ProviderIdleBudgetExceeded("claude", idle_budget.spent, idle_budget.limit_sec)
        progress = threading.Event()
        started = time.monotonic()
        timeout_cap = idle_budget.remaining() if idle_budget is not None else None
        try:
            result = _bounded_call(
                f"claude:{model_id}",
                lambda: call_claude(
                    model_id,
                    system_prompt,
                    messages_payload,
                    tools=filtered_claude_tools,
                    stream_callback=stream_callback or (streamer.update if streamer else None),
                    note_write_ids_collector=tenshi_note_write_ids,
                ),
                first_text=True,
                progress_event=progress,
                timeout_cap=timeout_cap,
            )
        except Exception:
            _record_provider_idle(idle_budget, "claude", started, progress)
            raise
        _record_provider_idle(idle_budget, "claude", started, progress, got_text=True)
        return _with_model_identity(result, "claude", model_id)

    return run_claude_model_fallback(
        chain,
        _invoke_claude,
        max_attempts_per_model=1,
        base_sleep=1.0,
        log=logger,
    )


def _run_path_first_provider(
    provider_name: str,
    model_ids: list,
    system_prompt: str,
    messages_payload: list,
    streamer,
    filtered_claude_tools,
    tenshi_note_write_ids: set,
    idle_budget: ProviderIdleBudget | None = None,
):
    """按模型优先轮转某 provider 的通路：每个模型先试完该 provider 的全部通路，
    全部失败后再切到 model_ids 里的下一个模型。

    每个 provider 只使用自己的真实通路与调用函数：Grok 就是普通 provider（Grok 官方/代理
    通路），MagmaRouter / OpenRouter 各自独立，不再有任何跨 provider 的折叠或特例。
    """
    stream_cb = streamer.update if streamer else None
    if provider_name == "gemini":
        paths = build_gemini_paths(GEMINI_API_KEY, tenshi_config.GEMINI_PROXIES)
    elif provider_name == "gpt":
        paths = build_gpt_paths(GPT_API_KEY, tenshi_config.GPT_BASE_URL, tenshi_config.GPT_PROXIES)
    elif provider_name == "glm":
        paths = build_glm_paths(GLM_API_KEY, tenshi_config.GLM_BASE_URL, tenshi_config.GLM_PROXIES)
    elif provider_name == "kimi":
        paths = build_kimi_paths(
            tenshi_config.KIMI_API_KEY,
            tenshi_config.KIMI_BASE_URL,
            tenshi_config.KIMI_PROXIES,
        )
    elif provider_name == "grok":
        paths = build_grok_paths(
            GROK_API_KEY, tenshi_config.GROK_BASE_URL, tenshi_config.GROK_PROXIES
        )
    elif provider_name == "magmarouter":
        paths = build_magmarouter_paths(MAGMAROUTER_API_KEY, tenshi_config.MAGMAROUTER_BASE_URL)
    elif provider_name == "openrouter":
        paths = build_openrouter_paths(OPENROUTER_API_KEY, tenshi_config.OPENROUTER_BASE_URL)
    elif provider_name == "deepseek":
        paths = build_deepseek_paths(
            DEEPSEEK_API_KEY, tenshi_config.DEEPSEEK_BASE_URL, tenshi_config.DEEPSEEK_PROXIES
        )
    else:
        raise ValueError(f"Path-first routing does not apply to provider: {provider_name}")

    paths = provider_health.filter_paths(
        provider_name, apply_provider_route_policy(provider_name, paths)
    )
    paths = [
        path
        for path in paths
        if not _path_is_dead_this_round(provider_name, str(path.get("name") or "?"))
    ]

    if provider_name == "gemini" and _payload_has_native_av(messages_payload):
        native_paths = _gemini_native_media_paths(paths)
        if native_paths:
            if len(native_paths) != len(paths):
                logger.info(
                    "Audio/video turn: skipping %d OpenAI-compatible Gemini path(s) "
                    "that would drop the attachment.",
                    len(paths) - len(native_paths),
                )
            paths = native_paths
        else:
            logger.warning(
                "Audio/video turn: no native Gemini path configured; "
                "OpenAI-compatible paths cannot carry audio/video."
            )

    if not paths:
        raise RuntimeError(f"No API paths configured for {provider_name}")

    def _invoke(model_id: str, path: dict):

        path_name = str(path.get("name") or "?")
        label = f"{provider_name}:{model_id}:{path_name}"

        if _path_is_dead_this_round(provider_name, path_name):
            raise RuntimeError(
                f"[path-breaker] {provider_name}/{path_name} 本轮已熔断，跳过 {model_id} 的该通路。"
            )
        if provider_health.model_path_state(provider_name, path_name, model_id) is False:
            raise RuntimeError(
                f"[provider-health] {provider_name}/{path_name} 对 {model_id} "
                "探活判定不可用（模型×通路红），跳过该组合。"
            )
        if idle_budget is not None and idle_budget.exhausted():
            raise ProviderIdleBudgetExceeded(
                provider_name, idle_budget.spent, idle_budget.limit_sec
            )
        progress = threading.Event()

        def _call():
            if provider_name == "gemini":
                if _is_openrouter_path(path) or path.get("protocol") == "openai":
                    return call_openrouter_with_tools_loop(
                        _openrouter_model_id(model_id, path),
                        system_prompt,
                        messages_payload,
                        tools=GROK_TOOLS,
                        note_write_ids_collector=tenshi_note_write_ids,
                        stream_callback=stream_cb,
                        llm_path=path,
                        progress_event=progress,
                    )
                return call_gemini(
                    model_id,
                    system_prompt,
                    messages_payload,
                    tools=GEMINI_TOOLS,
                    stream_callback=stream_cb,
                    note_write_ids_collector=tenshi_note_write_ids,
                    llm_path=path,
                )
            if provider_name == "gpt":
                if _is_openrouter_path(path):
                    return call_openrouter_with_tools_loop(
                        _openrouter_model_id(model_id, path),
                        system_prompt,
                        messages_payload,
                        tools=GROK_TOOLS,
                        note_write_ids_collector=tenshi_note_write_ids,
                        stream_callback=stream_cb,
                        llm_path=path,
                        progress_event=progress,
                    )
                return call_gpt_with_tools_loop(
                    model_id,
                    system_prompt,
                    messages_payload,
                    tools=GROK_TOOLS,
                    note_write_ids_collector=tenshi_note_write_ids,
                    stream_callback=stream_cb,
                    llm_path=path,
                    progress_event=progress,
                )
            if provider_name == "glm":
                if _is_openrouter_path(path) or path.get("protocol") == "openai":
                    return call_openrouter_with_tools_loop(
                        _openrouter_model_id(model_id, path),
                        system_prompt,
                        messages_payload,
                        tools=GROK_TOOLS,
                        note_write_ids_collector=tenshi_note_write_ids,
                        stream_callback=stream_cb,
                        llm_path=path,
                        progress_event=progress,
                    )
                return call_glm_with_tools_loop(
                    model_id,
                    system_prompt,
                    messages_payload,
                    tools=GROK_TOOLS,
                    note_write_ids_collector=tenshi_note_write_ids,
                    stream_callback=stream_cb,
                    llm_path=path,
                    progress_event=progress,
                )
            if provider_name == "grok":
                if _is_openrouter_path(path) or path.get("protocol") == "openai":
                    return call_openrouter_with_tools_loop(
                        _openrouter_model_id(model_id, path),
                        system_prompt,
                        messages_payload,
                        tools=GROK_TOOLS,
                        note_write_ids_collector=tenshi_note_write_ids,
                        stream_callback=stream_cb,
                        llm_path=path,
                        progress_event=progress,
                    )
                return call_grok_with_tools_loop(
                    model_id,
                    system_prompt,
                    messages_payload,
                    tools=GROK_TOOLS,
                    note_write_ids_collector=tenshi_note_write_ids,
                    stream_callback=stream_cb,
                    llm_path=path,
                    progress_event=progress,
                )
            if provider_name == "magmarouter":
                return call_magmarouter_with_tools_loop(
                    model_id,
                    system_prompt,
                    messages_payload,
                    tools=GROK_TOOLS,
                    note_write_ids_collector=tenshi_note_write_ids,
                    stream_callback=stream_cb,
                    llm_path=path,
                    progress_event=progress,
                )
            if provider_name == "openrouter":
                return call_openrouter_with_tools_loop(
                    _openrouter_model_id(model_id, path),
                    system_prompt,
                    messages_payload,
                    tools=GROK_TOOLS,
                    note_write_ids_collector=tenshi_note_write_ids,
                    stream_callback=stream_cb,
                    llm_path=path,
                    progress_event=progress,
                )
            if _is_openrouter_path(path) or path.get("protocol") == "openai":
                return call_openrouter_with_tools_loop(
                    _openrouter_model_id(model_id, path),
                    system_prompt,
                    messages_payload,
                    tools=GROK_TOOLS,
                    note_write_ids_collector=tenshi_note_write_ids,
                    stream_callback=stream_cb,
                    llm_path=path,
                    progress_event=progress,
                )
            return call_deepseek_with_tools_loop(
                model_id,
                system_prompt,
                messages_payload,
                tools=GROK_TOOLS,
                note_write_ids_collector=tenshi_note_write_ids,
                stream_callback=stream_cb,
                llm_path=path,
                progress_event=progress,
            )

        started = time.monotonic()
        timeout_cap = idle_budget.remaining() if idle_budget is not None else None
        try:
            result = _bounded_call(
                label,
                _call,
                first_text=True,
                progress_event=progress,
                timeout_cap=timeout_cap,
            )
            text, _thinking, _had_tools = _unpack_model_call_result(result)
            require_nonempty_model_text(text, label)
            if is_error_placeholder_response(text):
                raise EmptyModelResponseError(
                    f"{label} returned an error placeholder: {text[:120]!r}"
                )
        except Exception as e:
            provider_call_stats.record(provider_name, path, success=False)
            skip_ok, reason = should_skip_provider_on_error(e)
            if skip_ok:
                _mark_path_dead_this_round(provider_name, path_name, reason)
            _record_provider_idle(idle_budget, provider_name, started, progress)
            raise
        _record_provider_idle(idle_budget, provider_name, started, progress, got_text=True)
        provider_call_stats.record(provider_name, path, success=True)
        return _with_model_identity(result, provider_name, model_id)

    return run_path_first(model_ids, paths, _invoke, max_attempts_per_model=1, log=logger)


def _plain_text_call(
    provider: str,
    model_id: str,
    system,
    messages: list,
    max_sec: float | None = None,
    reasoning_effort: str | None = None,
    split_paths: bool = True,
) -> str:
    """对单个模型发一次不带工具、优先流式的纯文本请求，返回文本；失败抛异常。

    刻意不复用带工具循环的 `_run_path_first_provider`：工具只属于「心里」那一步，
    打字这一步不能再触发 note_patch / schedule_perception 之类的副作用。
    """
    flat = flatten_claude_system(system) if isinstance(system, list) else (system or "")
    stage_timeout = float(getattr(tenshi_config, "REPLY_TYPING_TIMEOUT_SEC", 90.0) or 90.0)
    deadline = time.monotonic() + max_sec if max_sec is not None else None

    def _run(fn, paths_left=1):
        budget = _llm_deadline(f"typing:{model_id}")
        remaining = deadline - time.monotonic() if deadline is not None else None
        if is_budget_exhausted(budget) or (remaining is not None and remaining <= 0):
            raise LlmDeadlineExceeded(f"typing:{model_id} 未发起：预算已用尽")
        timeout = min(stage_timeout, budget) if budget is not None else stage_timeout
        if remaining is not None:
            if split_paths:
                timeout = min(timeout, remaining / paths_left)
            else:
                timeout = min(timeout, remaining)
        out = call_with_deadline(
            fn,
            timeout_sec=timeout,
            label=f"typing:{provider}:{model_id}",
            first_text=True,
            hard_timeout_sec=reply_deadline_remaining(),
        )
        text, _thinking, _tools = _unpack_model_call_result(out)
        return (text or "").strip()

    if provider == "claude":
        return _run(
            lambda: call_claude(
                model_id,
                system,
                messages,
                tools=None,
                stream_callback=None,
                effort=reasoning_effort,
            )
        )

    if provider == "gemini":
        raw_paths = build_gemini_paths(GEMINI_API_KEY, tenshi_config.GEMINI_PROXIES)
    elif provider == "deepseek":
        raw_paths = build_deepseek_paths(
            DEEPSEEK_API_KEY, tenshi_config.DEEPSEEK_BASE_URL, tenshi_config.DEEPSEEK_PROXIES
        )
    elif provider == "gpt":
        raw_paths = build_gpt_paths(
            GPT_API_KEY, tenshi_config.GPT_BASE_URL, tenshi_config.GPT_PROXIES
        )
    elif provider == "glm":
        raw_paths = build_glm_paths(
            GLM_API_KEY, tenshi_config.GLM_BASE_URL, tenshi_config.GLM_PROXIES
        )
    elif provider == "kimi":
        raw_paths = build_kimi_paths(
            tenshi_config.KIMI_API_KEY,
            tenshi_config.KIMI_BASE_URL,
            tenshi_config.KIMI_PROXIES,
        )
    elif provider == "grok":
        raw_paths = build_grok_paths(
            GROK_API_KEY, tenshi_config.GROK_BASE_URL, tenshi_config.GROK_PROXIES
        )
    elif provider == "magmarouter":
        raw_paths = build_magmarouter_paths(MAGMAROUTER_API_KEY, tenshi_config.MAGMAROUTER_BASE_URL)
    elif provider == "openrouter":
        raw_paths = build_openrouter_paths(OPENROUTER_API_KEY, tenshi_config.OPENROUTER_BASE_URL)
    else:
        raise RuntimeError(f"typing 不支持 provider={provider}")
    paths = resolve_provider_paths(provider, model=model_id, paths=raw_paths)
    if provider == "gemini" and _payload_has_native_av(messages):
        native_paths = _gemini_native_media_paths(paths)
        if native_paths:
            paths = native_paths
        else:
            logger.warning(
                "Audio/video turn: no native Gemini typing path; "
                "OpenAI-compatible paths cannot carry audio/video."
            )
    if not paths:
        raise RuntimeError(f"typing: {provider} 没有可用通路")

    last_exc: Exception | None = None
    compat_messages = None
    for index, path in enumerate(paths):
        path_name = str(path.get("name") or "?")
        if _path_is_dead_this_round(provider, path_name):
            logger.info(f"[typing] 跳过本轮已熔断通路 {provider}/{path_name}。")
            continue

        def run_path(fn):
            return _run(fn, paths_left=len(paths) - index)

        try:
            if compat_messages is None and (
                provider != "gemini"
                or _is_openrouter_path(path)
                or path.get("protocol") == "openai"
            ):
                compat_messages = _openai_media_messages(messages)
            if _is_openrouter_path(path) or path.get("protocol") == "openai":
                _or_model = _openrouter_model_id(model_id, path)
                text = run_path(
                    lambda: call_openrouter(_or_model, flat, compat_messages, llm_path=path)
                )
            elif provider == "gemini":
                text = run_path(
                    lambda: call_gemini(model_id, flat, messages, tools=None, llm_path=path)
                )
            elif provider == "deepseek":
                text = run_path(
                    lambda: call_deepseek(model_id, flat, compat_messages, llm_path=path)
                )
            elif provider == "gpt":
                text = run_path(
                    lambda: call_gpt(
                        model_id,
                        flat,
                        compat_messages,
                        llm_path=path,
                        reasoning_effort=reasoning_effort,
                    )
                )
            elif provider == "grok":
                text = run_path(lambda: call_grok(model_id, flat, compat_messages, llm_path=path))
            elif provider == "magmarouter":
                text = run_path(
                    lambda: call_magmarouter(model_id, flat, compat_messages, llm_path=path)
                )
            elif provider == "openrouter":
                text = run_path(
                    lambda: call_openrouter(model_id, flat, compat_messages, llm_path=path)
                )
            else:
                text = run_path(lambda: call_glm(model_id, flat, compat_messages, llm_path=path))
            provider_call_stats.record(
                provider, path, success=bool(text) and not is_error_placeholder_response(text)
            )
            if text:
                if is_error_placeholder_response(text):
                    logger.warning(
                        f"[typing] {provider}/{model_id} via {path.get('name')} 返回错误占位，换下一通路。"
                    )
                    continue
                return text
        except Exception as e:
            provider_call_stats.record(provider, path, success=False)
            last_exc = e
            skip_ok, reason = should_skip_provider_on_error(e)
            if skip_ok:
                _mark_path_dead_this_round(provider, path_name, reason)
            logger.warning(
                f"[typing] {provider}/{model_id} via {path_name} 失败：{format_exception_inline(e)}"
            )
    if last_exc is not None:
        raise last_exc
    return ""


class _SilentStreamer:
    """「心里」那一步用的 streamer：接住主链的流式输出，但什么都不发给用户。

    与 TelegramStreamer 在主链里被用到的属性/方法保持一致（update / reset_text /
    stream_buffer / full_text / message_id / is_active）。
    """

    def __init__(self):
        self.stream_buffer = ""
        self.raw_stream_buffer = ""
        self.full_text = ""
        self.message_id = None
        self.is_active = False

    def update(self, chunk):
        if chunk is None:
            return
        s = chunk if isinstance(chunk, str) else str(chunk)
        self.stream_buffer += s
        self.raw_stream_buffer += s
        self.full_text += s

    def reset_text(self):
        self.stream_buffer = ""
        self.raw_stream_buffer = ""
        self.full_text = ""

    def finalize_with_text(self, final_text=None):
        return None

    def delete_message(self):
        return False

    def stop_typing(self):
        return None


def run_typing_stage(
    *,
    model_chain: list,
    typing_system: str | list,
    typing_user: str,
    prefer_model_id: str | None = None,
    reject=None,
    abort_on_reject: bool = False,
    force_configured_model: bool = False,
    media_files: list[str] | None = None,
    native_media: bool = False,
    gemini_only: bool = False,
    nsfw: bool = False,
) -> tuple[str, bool, str]:
    """第二步「打字」：把她心里的样子变成真正发出去的字。

    先用「心里」那一步成功的模型，再按主链顺序换，最多 REPLY_TYPING_MAX_MODELS 个；
    整段另有共享预算 REPLY_TYPING_TOTAL_TIMEOUT_SEC。
    reject(text) 返回 True 表示这次输出不能用（如泄漏模型名），换下一个模型。

    打字链不按模型或厂商做任何特殊剔除：所有候选都来自传入的 model_chain
    （NSFW 回合的 model_chain 已由内心阶段把 NSFW 响应组排在前面，再接主链兜底）。
    nsfw=True 只影响打字提示词与「不许不回」约束：候选输出「（不回）」不算结果，
    换下一个候选；全部候选都只给「（不回）」时按打字失败返回 ("", False, "")，
    交给失败重试，不落 no_send。
    （强制 Gemini 的 force_configured_model / gemini_only 场景除外。）

    返回 (要发的字, 是否不回, model_id)；全部失败返回 ("", False, "")。
    """
    max_models = max(1, int(getattr(tenshi_config, "REPLY_TYPING_MAX_MODELS", 3) or 3))
    total_budget = float(getattr(tenshi_config, "REPLY_TYPING_TOTAL_TIMEOUT_SEC", 0.0) or 0.0)
    stage_deadline = time.monotonic() + total_budget if total_budget > 0 else None
    order = []
    if prefer_model_id:
        order.append(prefer_model_id)
    order += [m for m in (model_chain or []) if m not in order]
    messages = [{"role": "user", "content": typing_user}]
    if media_files:
        messages[0].update(files=media_files, native_media=native_media)
    candidates = []
    for model_id in order:
        provider = _provider_from_model_id(model_id)
        if gemini_only and provider != "gemini":
            continue
        candidates.append((model_id, provider))
    # Give each provider a chance before trying more models on the same backend.
    seen = set()
    first, rest = [], []
    for candidate in candidates:
        provider = candidate[1]
        (rest if provider in seen else first).append(candidate)
        seen.add(provider)
    candidates = (first + rest)[:max_models]
    for index, (model_id, provider) in enumerate(candidates):
        if reply_deadline_exceeded():
            break
        remaining = None if stage_deadline is None else stage_deadline - time.monotonic()
        if remaining is not None and remaining <= 0:
            logger.warning(f"[typing] 共享预算（{total_budget:.0f}s）用尽。")
            break
        if remaining is not None:
            hard_remaining = reply_deadline_remaining()
            if hard_remaining is not None:
                reserve = float(getattr(tenshi_config, "REPLY_DEADLINE_RESERVE_SEC", 60.0) or 0.0)
                remaining = min(remaining, hard_remaining - reserve)
                if remaining <= 0:
                    break
            # 候选较多时给靠前的候选更完整的单次预算，避免每个都只剩零头；
            # 合计仍受 stage_deadline 约束。
            remaining /= len(candidates) - index
        try:
            raw = _plain_text_call(provider, model_id, typing_system, messages, max_sec=remaining)
        except Exception as e:
            logger.warning(f"[typing] 调用失败 {model_id}：{format_exception_inline(e)}")
            continue
        if not raw or is_error_placeholder_response(raw):
            logger.warning(f"[typing] {model_id} 返回空/错误占位，换下一个。")
            continue
        if has_tool_call_markup(raw):
            raw = sanitize_model_text(raw)
        plan, _ = reply_two_stage.split_plan(raw)
        if plan:
            logger.info(f"[typing] 打算：{plan[:200]}")

        text, no_send = reply_two_stage.parse_typed_with_stickers(raw)
        if nsfw and no_send:
            logger.warning(
                f"[typing] {model_id} 在 NSFW 回合输出了（不回）；这一轮必须回，换下一个候选。"
            )
            continue
        unsafe_reason = (
            reply_two_stage.unsafe_response_reason(text) if text and not no_send else None
        )
        if unsafe_reason:
            if abort_on_reject:
                raise reply_two_stage.UnsafeResponseError(unsafe_reason)
            continue
        if text and reject is not None:
            try:
                if reject(text):
                    logger.warning(f"[typing] {model_id} 输出被拒（reject），换下一个。")
                    if abort_on_reject:
                        raise reply_two_stage.UnsafeResponseError("identity_leak")
                    continue
            except reply_two_stage.UnsafeResponseError:
                raise
            except Exception:
                pass
        logger.info(f"[typing] via {model_id}：{'（不回）' if no_send else repr(text[:200])}")
        return text, no_send, model_id
    logger.error("[typing] 所有候选都没打出字。")
    return "", False, ""


_partial_save_ctx: dict = {}


_last_provider_response_holder: dict = {"value": None}


_DEAD_PROVIDERS: dict[str, str] = {}
# 通路级熔断：键为 (provider, path_name)。只有 HTTP 400-403/422 会命中；
# 命中后仅本轮跳过该通路，其他通路与下一个模型仍从头尝试。
_DEAD_PATHS: dict[tuple[str, str], str] = {}


def _provider_is_dead_this_round(provider_name: str) -> bool:
    return provider_name in _DEAD_PROVIDERS


def _path_is_dead_this_round(provider_name: str, path_name: str) -> bool:
    return (str(provider_name or ""), str(path_name or "")) in _DEAD_PATHS


def _reset_provider_breakers() -> None:
    _DEAD_PROVIDERS.clear()
    _DEAD_PATHS.clear()


def _mark_provider_dead_this_round(provider_name: str, reason: str) -> bool:
    """标记 provider 本轮熔断；返回是否「本次新标记」。"""
    if provider_name in _DEAD_PROVIDERS:
        return False
    _DEAD_PROVIDERS[provider_name] = reason
    logger.error(
        f"[provider-breaker] {provider_name} 出现确定性错误，本轮跳过其余候选（原因：{reason}）"
    )
    return True


def _mark_path_dead_this_round(provider_name: str, path_name: str, reason: str) -> bool:
    """标记某个 provider 的单条通路本轮熔断；返回是否「本次新标记」。"""
    key = (str(provider_name or ""), str(path_name or ""))
    if not key[1] or key in _DEAD_PATHS:
        return False
    _DEAD_PATHS[key] = reason
    logger.error(
        f"[path-breaker] {provider_name}/{path_name} 出现确定性错误，"
        f"本轮跳过该通路其余候选（原因：{reason}）"
    )
    return True


def _try_last_resort_deepseek(
    *,
    system_prompt: str,
    messages_payload: list,
    streamer=None,
) -> tuple[str, str] | None:
    """返回 (text, thinking)；全部失败返回 None（绝不返回错误占位字符串）。

    不写死任何 DeepSeek 模型名：模型列表每次从 `tenshi_config.deepseek_dialog_models()`
    动态取得（即按注册表排序后的 Pro/Flash 链，首位 `[0]` 自动成为首选）。
    """
    try:
        compat_messages = _openai_media_messages(messages_payload)
    except (OSError, ValueError) as e:
        logger.warning(f"[last-resort] 媒体附件无法编码：{format_exception_inline(e)}")
        return None
    for model_id in tenshi_config.deepseek_dialog_models():
        try:
            paths = resolve_provider_paths("deepseek", model=model_id)
        except Exception as e:
            logger.warning(f"[last-resort] DeepSeek 通路构建失败：{format_exception_inline(e)}")
            return None

        if not paths:
            logger.warning(
                "[last-resort] DeepSeek 没有可用的通路（探活全红 / 未配置），放弃最后手段。"
            )
            return None

        for path in paths or []:
            try:
                if _is_openrouter_path(path):
                    _or_slug = _openrouter_model_id(model_id, path)
                    out = _bounded_call(
                        f"last-resort:deepseek-or:{model_id}",
                        lambda _s=_or_slug, _p=path: call_openrouter(
                            _s,
                            flatten_claude_system(system_prompt)
                            if isinstance(system_prompt, list)
                            else system_prompt,
                            compat_messages,
                            llm_path=_p,
                        ),
                        first_text=True,
                    )
                else:
                    out = _bounded_call(
                        f"last-resort:deepseek:{model_id}",
                        lambda: call_deepseek(
                            model_id,
                            system_prompt,
                            compat_messages,
                            llm_path=path,
                        ),
                        first_text=True,
                    )
                text, thinking = _unpack_model_call_result(out)[:2]
                text = (text or "").strip()

                if has_tool_call_markup(text):
                    logger.warning(
                        "[last-resort] 无工具兜底输出里含工具调用标记，已剥离（不可能执行）。"
                    )
                    text = sanitize_model_text(text)
                if text and not is_error_placeholder_response(text):
                    provider_call_stats.record("deepseek", path, success=True)
                    logger.warning(
                        f"[last-resort] 全部带工具通路失败，已用无工具 DeepSeek "
                        f"{model_id} via {path.get('name')} 兜底（len={len(text)}）。"
                    )
                    return text, thinking or ""
                provider_call_stats.record("deepseek", path, success=False)
                logger.warning(
                    f"[last-resort] DeepSeek {model_id} via {path.get('name')} "
                    f"返回空或错误占位，继续尝试。"
                )
            except Exception as e:
                provider_call_stats.record("deepseek", path, success=False)
                logger.warning(
                    f"[last-resort] DeepSeek {model_id} via {path.get('name')} 失败：{e}"
                )
    logger.error("[last-resort] 无工具 DeepSeek 兜底也全部失败。")
    return None


def _current_reply_retry_attempt() -> int:
    """本进程当前是不是在跑「重试」：是则返回第几次（否则 0）。

    重试次数写在定时条目附言里（[reply-retry 2/3]），Cloudflare 触发时通过
    PERCEPTION_SCHEDULE_NOTE 传进来，回复引擎作为子进程继承该环境变量，
    因此「重试又失败」时能接着登记下一次。
    """
    parsed = parse_reply_retry_note(os.getenv("PERCEPTION_SCHEDULE_NOTE") or "")
    return parsed[0] if parsed else 0


def _schedule_failed_reply_retry(reason: str = "") -> str | None:
    """全链 + 最后手段都失败时，不再干等下一次触发，登记一条近程重试。

    复用主模型 prompt 里的 `schedule_perception`（写 system/perception_schedule.json + 同步
    Cloudflare KV）：cron 进入触发窗（预订时刻前 1 分钟～过期后 15 分钟）后带
    scheduled_force 推送 perception_trigger，感知层认出 REPLY_RETRY_NOTE_PREFIX 标记会补跑
    一次回复引擎（见 perception_layer.run_perception）。
    重试本身再失败会接着登记下一次，直到 FAILED_REPLY_RETRY_MAX_ATTEMPTS 次为止；
    队列里已有待触发重试时跳过，避免同一次故障叠加多条。返回工具结果文本；跳过/失败返回 None。
    """
    if not getattr(tenshi_config, "FAILED_REPLY_RETRY_ENABLED", True):
        return None
    if SMOKE_MODE:
        logger.warning("[smoke] 冒烟模式不登记失败重试（不写排程、不同步 KV）。")
        return None
    max_attempts = max(1, int(getattr(tenshi_config, "FAILED_REPLY_RETRY_MAX_ATTEMPTS", 3) or 1))
    attempt = _current_reply_retry_attempt()
    next_attempt = attempt + 1
    if next_attempt > max_attempts:
        logger.error(
            f"[reply-retry] 已连续重试 {attempt}/{max_attempts} 次仍全链失败，停止继续登记。"
        )
        return None
    if attempt == 0 and has_pending_reply_retry():
        logger.warning("[reply-retry] 队列里已有待触发的重试条目，本次不再登记。")
        return None
    try:
        interval = int(getattr(tenshi_config, "FAILED_REPLY_RETRY_INTERVAL_MINUTES", 2) or 2)
        note = build_reply_retry_note(reason, next_attempt, max_attempts)
        result = _schedule_perception_impl(note=note, interval_minutes=interval)
        logger.warning(
            f"[reply-retry] 已登记第 {next_attempt}/{max_attempts} 次重试"
            f"（{interval} 分钟后）：{str(result)[:200]}"
        )
        return result
    except Exception as e:
        logger.error(f"[reply-retry] 登记重试失败：{format_exception_inline(e)}")
        return None


def _clear_streamer_text(streamer) -> None:
    """清空 streamer 已累积的文本，避免错误占位文本被落盘/外发。"""
    if streamer is None:
        return
    try:
        streamer.reset_text()
    except Exception:
        try:
            streamer.stream_buffer = ""
            streamer.full_text = ""
        except Exception:
            pass


def _emergency_save_partial_reply() -> None:
    ctx = _partial_save_ctx or {}
    unreplied = ctx.get("unreplied_msgs") or []
    target_conv = ctx.get("target_conv")
    if not unreplied or not target_conv:
        return
    streamer = ctx.get("streamer")
    since_ts = ctx.get("since_ts")
    text = (getattr(streamer, "stream_buffer", "") or "").strip()

    recovered_complete_final = False
    if not text:
        text, recovered_complete_final = recover_reply_text_from_llm_trace(since_ts=since_ts)

        if text:
            try:
                text = strip_choice_layer_markup(text).strip()
            except Exception:
                pass
    if not text:
        if not ctx.get("gemini_only"):
            _persist_context_compression_future(ctx.get("compression_future"), target_conv)
        return
    last = unreplied[-1]
    ok = persist_partial_bot_answer(
        msg_id=str(last.get("msg_id")),
        user_id=target_conv.get("user_id"),
        bot_answer=text,
        bot_message_id=(
            getattr(streamer, "message_id", None) if streamer else last.get("bot_message_id")
        ),
        reply_incomplete=not recovered_complete_final,
    )
    if ok:
        logger.warning(
            f"Emergency reply persisted (len={len(text)}, complete_final={recovered_complete_final})."
        )
    if not ctx.get("gemini_only"):
        _persist_context_compression_future(ctx.get("compression_future"), target_conv)


import reply_budget
import deferred_intent
from reply_streaming import strip_choice_layer_markup

TEMP_SUMMARY_SECTION_TITLE = "# 临时摘要（原始历史本轮未注入）"
_CHOICE_STYLE_LABELS = {
    "bold": tenshi_config.STYLE_LABEL_BOLD,
    "stage_direction": tenshi_config.STYLE_LABEL_STAGE_DIRECTION,
    "hongtong": tenshi_config.STYLE_LABEL_HONGTONG,
    "chasing": tenshi_config.STYLE_LABEL_CHASING,
}


def _choice_flag(name: str, default):
    """读 tunable 选择层参数；缺失/异常一律回默认值（参数名冻结在 config/tunable.py）。"""
    try:
        return getattr(tenshi_config, name, default)
    except Exception:
        return default


def append_budget_preamble(static_core: str) -> str:
    """BUDGET_STAGE_ENABLED 时把预算指令追加到 system 静态区末尾。

    静态区末尾就是「（下面是系统塞的账本和工具，我懒得念。）」之后的系统区（# 此刻 之前），
    追加在这里还能保住 Claude 的静态缓存块。模板是字面量花括号，**不调 .format**。
    """
    try:
        if not _choice_flag("BUDGET_STAGE_ENABLED", True):
            return static_core
        preamble = (getattr(tenshi_config, "BUDGET_PREAMBLE_TEMPLATE", "") or "").strip()
        if not preamble or preamble in (static_core or ""):
            return static_core
        return f"{(static_core or '').rstrip()}\n\n{preamble}\n"
    except Exception as e:
        logger.warning(f"[choice] 预算指令注入失败，按原 system 放行：{format_exception_inline(e)}")
        return static_core


def parse_choice_reply(raw_text: str) -> tuple[dict | None, str]:
    """双段解析：返回 (budget|None, 正文)。解析失败→原样放行（去标记）+日志。"""
    if not isinstance(raw_text, str) or not raw_text.strip():
        return None, raw_text
    strict = bool(_choice_flag("BUDGET_PARSE_STRICT", False))
    try:
        budget, body = reply_budget.parse_dual_segment(raw_text)
    except Exception as e:
        budget, body = None, strip_choice_layer_markup(raw_text)
        logger.warning(f"[choice] 双段解析异常：{format_exception_inline(e)}")
    if not isinstance(body, str) or not body.strip():
        fallback = strip_choice_layer_markup(raw_text).strip() or raw_text
        logger.error("[choice] 双段解析后正文为空，按原文放行（去标记）。")
        return budget if isinstance(budget, dict) else None, fallback
    if budget is None:
        has_tag = bool(re.search(r"<\s*/?\s*(?:budget|reply)\s*>", raw_text, re.I))
        msg = (
            "[choice] 预算段解析失败（坏 JSON 或缺段），正文整体放行"
            if has_tag
            else "[choice] 本轮输出没有预算段，正文整体放行"
        )
        (logger.error if strict else logger.warning)(msg)
    return budget, body


def _strip_rewrite_markup(text: str) -> str:
    """重写结果若又带了 budget/reply 标签，先剥掉再用。

    2026-11-12 事故：重写模型把英文规划（「I need to narrow…outputting with
    `<br>` separators and no tags:」）连同正文一起吐回，旧逻辑只剥标签，
    整段被当正文外发。现在额外剥模型写在正文前的元推理/旁白；上游错误
    占位也一律拒绝（返回空串 → 调用方放行上一版正文）。
    """
    if not isinstance(text, str):
        return ""
    if re.search(r"<\s*/?\s*(?:budget|reply)\s*>", text, re.I):
        _b, text = reply_budget.parse_dual_segment(text)
    text = strip_choice_layer_markup(text or "")
    text, _ = _extract_inline_thinking_tags(text)
    if has_tool_call_markup(text):
        text = sanitize_model_text(text)
    cleaned = _strip_leading_log_timestamp_prefix((text or "").strip())
    cleaned = reply_two_stage.strip_model_meta_narration(cleaned)
    if not cleaned or is_error_placeholder_response(cleaned):
        return ""
    return cleaned


def choice_heuristic_issues(body: str, budget: dict | None = None) -> tuple[list[str], list[str]]:
    """启发式第二意见：返回 (超限描述, 文体违规)。budget 自报的票数也计入（自报超标=超标）。"""
    try:
        counts = dict(reply_budget.count_clusters(body or ""))
        if isinstance(budget, dict):
            bite = budget.get("bite")
            if isinstance(bite, list):
                counts["info_ticket_count"] = len(bite)
            sig = budget.get("signature")
            if isinstance(sig, str) and sig.strip():
                counts["signature_count"] = 1
            ask = budget.get("ask")
            if isinstance(ask, list):
                counts["ask_cluster_total"] = max(int(counts.get("ask_cluster_total", 0)), len(ask))
        over = reply_budget.evaluate_limits(
            counts,
            int(_choice_flag("INFO_TICKET_MAX", 2)),
            int(_choice_flag("SIGNATURE_MAX", 1)),
            int(_choice_flag("SOLICITATION_CLUSTER_MAX", 1)),
        )
        style = (
            reply_budget.detect_style_violations(body or "")
            if _choice_flag("STYLE_GUARD_ENABLED", True)
            else []
        )
        return list(over), list(style)
    except Exception as e:
        logger.warning(f"[choice] 启发式计数失败（跳过）：{format_exception_inline(e)}")
        return [], []


def _verdict_issues(verdict: dict | None) -> tuple[list[str], list[str]]:
    """评估器裁决 → (超限描述, 文体违规)。"""
    if not isinstance(verdict, dict):
        return [], []
    over: list[str] = []
    if verdict.get("over_budget") is True:
        notes = str(verdict.get("notes") or "").strip()
        over.append(
            "evaluator: over budget "
            f"(info={verdict.get('info_tickets')}, signature={verdict.get('signature_tickets')}, "
            f"ask={verdict.get('ask_clusters')})" + (f" {notes}" if notes else "")
        )
    style = verdict.get("style_violations")
    style_list = [s for s in style if s in _CHOICE_STYLE_LABELS] if isinstance(style, list) else []

    if verdict.get("chases_unanswered") is True and "chasing" not in style_list:
        style_list.append("chasing")
    return over, style_list


def build_choice_violation_text(over: list[str], style: list[str]) -> str:
    """把超标与文体违规合成 STYLE_REWRITE_PROMPT_TEMPLATE 的 {violations} 文本。"""
    lines: list[str] = []
    for s in dict.fromkeys(style or []):
        lines.append(f"- {_CHOICE_STYLE_LABELS.get(s, s)}")
    if over:
        over_tpl = (tenshi_config.STYLE_OVER_BUDGET_VIOLATION or "").replace(
            "{details}", "；".join(dict.fromkeys(over))
        )
        lines.append("- " + over_tpl)
    return "\n".join(lines) or "- （未列明）"


def run_choice_evaluator(
    *, call_model, user_query: str, budget: dict | None, reply_text: str
) -> dict | None:
    """独立评估器：一次轻量调用；任何失败→None（调用方只用启发式）。"""
    if call_model is None or not _choice_flag("EVALUATOR_ENABLED", True):
        return None
    try:
        tpl = getattr(tenshi_config, "EVALUATOR_PROMPT_TEMPLATE", "") or ""
        if not tpl:
            return None
        prompt = tpl.format(
            user_query=user_query or "",
            budget_json=json.dumps(budget, ensure_ascii=False)
            if isinstance(budget, dict)
            else "（无/解析失败）",
            reply_text=reply_text or "",
        )
        raw = call_model(prompt)
        verdict = reply_budget.parse_evaluator_verdict(raw or "")
        if verdict is None:
            logger.warning("[choice] 评估器输出无法解析为 JSON，本轮只用启发式。")
        return verdict
    except Exception as e:
        logger.warning(f"[choice] 评估器调用失败，本轮只用启发式：{format_exception_inline(e)}")
        return None


def rewrite_choice_text(*, call_rewrite, violations_text: str, original_text: str) -> str:
    """按 STYLE_REWRITE_PROMPT_TEMPLATE 重写一次；失败/空结果返回空串（调用方放行原文）。

    主回复与感知层共用（感知层补发/起念的文体守卫也走这里）。
    """
    try:
        tpl = getattr(tenshi_config, "STYLE_REWRITE_PROMPT_TEMPLATE", "") or ""
        if not tpl:
            return ""
        prompt = tpl.format(violations=violations_text, original_text=original_text)
        return _strip_rewrite_markup(call_rewrite(prompt) or "")
    except Exception as e:
        logger.warning(f"[choice] 重写调用失败，放行原文：{format_exception_inline(e)}")
        return ""


def apply_choice_guard(
    *,
    body: str,
    budget: dict | None,
    user_query: str,
    call_evaluator,
    call_rewrite,
) -> dict:
    """评估器 + 启发式合并判定 → 超标/文体命中则重写（≤上限）→ 复评 → 仍超标放行。

    返回 {text, rewritten, rewrites, verdict, over, style, still_over}。绝不抛异常。
    """
    result = {
        "text": body,
        "rewritten": False,
        "rewrites": 0,
        "verdict": None,
        "over": [],
        "style": [],
        "still_over": False,
    }
    try:
        h_over, h_style = choice_heuristic_issues(body, budget)
        verdict = run_choice_evaluator(
            call_model=call_evaluator, user_query=user_query, budget=budget, reply_text=body
        )
        result["verdict"] = verdict
        v_over, v_style = _verdict_issues(verdict)
        over = list(dict.fromkeys(h_over + v_over))
        style = list(dict.fromkeys(h_style + v_style))
        result["over"], result["style"] = over, style
        max_rewrites = 0
        if over and _choice_flag("EVALUATOR_ENABLED", True):
            max_rewrites = max(max_rewrites, int(_choice_flag("EVALUATOR_MAX_REWRITES", 1)))
        elif over:
            max_rewrites = max(max_rewrites, int(_choice_flag("EVALUATOR_MAX_REWRITES", 1)))
        if style:
            max_rewrites = max(max_rewrites, int(_choice_flag("STYLE_GUARD_MAX_REWRITES", 1)))

        current = body
        while (over or style) and result["rewrites"] < max_rewrites:
            if reply_deadline_exceeded():
                logger.warning("[choice] 整轮预算已用尽，跳过重写，放行当前正文。")
                break
            result["rewrites"] += 1
            new_text = rewrite_choice_text(
                call_rewrite=call_rewrite,
                violations_text=build_choice_violation_text(over, style),
                original_text=current,
            )
            if not new_text:
                logger.warning("[choice] 重写无结果，放行上一版正文。")
                break
            current = new_text
            result["text"] = current
            result["rewritten"] = True

            over, style = choice_heuristic_issues(current, None)
            verdict2 = run_choice_evaluator(
                call_model=call_evaluator, user_query=user_query, budget=budget, reply_text=current
            )
            if verdict2 is not None:
                result["verdict"] = verdict2
                v_over, v_style = _verdict_issues(verdict2)
                over = list(dict.fromkeys(over + v_over))
                style = list(dict.fromkeys(style + v_style))
        if over or style:
            result["still_over"] = True
            logger.warning(
                f"[choice] 重写 {result['rewrites']} 次后仍超标/违规，放行最后一版："
                f"over={over} style={style}"
            )
        result["over"], result["style"] = over, style
    except Exception as e:
        logger.warning(f"[choice] 选择层守卫异常，放行当前正文：{format_exception_inline(e)}")
    return result


def record_choice_ledger(budget: dict | None, turn_id: str, guard: dict | None = None) -> int:
    """挂账落盘（drop[].carry==true → add_intents）+ 每轮一次 ledger_round 试点事件。"""
    added = 0
    try:
        drops = budget.get("drop") if isinstance(budget, dict) else None
        carry_items = [
            {"what": str(d.get("what", "")), "why": str(d.get("why", ""))}
            for d in (drops if isinstance(drops, list) else [])
            if isinstance(d, dict) and d.get("carry") is True
        ]
        if carry_items and _choice_flag("DEFERRED_INTENT_ENABLED", True):
            added = int(deferred_intent.add_intents(carry_items, str(turn_id)) or 0)
        guard = guard or {}
        deferred_intent.pilot_log(
            "ledger_round",
            {
                "turn_id": str(turn_id),
                "budget_parsed": isinstance(budget, dict),
                "drop_count": len(drops) if isinstance(drops, list) else 0,
                "carry_requested": len(carry_items),
                "carry_added": added,
                "rewrites": int(guard.get("rewrites") or 0),
                "still_over": bool(guard.get("still_over")),
                "over": list(guard.get("over") or []),
                "style_violations": list(guard.get("style") or []),
            },
        )
    except Exception as e:
        logger.warning(f"[choice] 挂账/试点日志失败（跳过）：{format_exception_inline(e)}")
    return added


def select_history_for_main_context(history_messages: list) -> list:
    """历史强模式：HISTORY_RAW_INJECTION 为假时，原始 turns（含感知条目）一律不进主上下文。"""
    if _choice_flag("HISTORY_RAW_INJECTION", False):
        return list(history_messages or [])
    return []


def load_temp_summary() -> dict:
    """读 TEMP_SUMMARY_STORE；无文件/损坏→空摘要（不报错）。"""
    path = _choice_flag("TEMP_SUMMARY_STORE", "")
    try:
        if path and os.path.exists(path):
            with open(path, "r", encoding="utf-8") as f:
                data = json.load(f)
            if isinstance(data, dict):
                return data
    except Exception as e:
        logger.warning(f"[choice] 读取临时摘要失败，按空摘要处理：{format_exception_inline(e)}")
    return {}


def build_temp_summary_block() -> str:
    """强模式下替代原始历史的系统段；没有摘要也注入空段（标题照写）。"""
    if not _choice_flag("TEMP_SUMMARY_ENABLED", True):
        return ""
    summary = str(load_temp_summary().get("summary") or "").strip()
    return f"\n{TEMP_SUMMARY_SECTION_TITLE}\n{summary or '（暂无）'}\n"


def _write_json_atomic(path: str, data) -> None:
    directory = os.path.dirname(os.path.abspath(path))
    os.makedirs(directory, exist_ok=True)
    tmp_path = f"{path}.tmp-{os.getpid()}"
    try:
        with open(tmp_path, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=2)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp_path, path)
    finally:
        if os.path.exists(tmp_path):
            os.unlink(tmp_path)


def _turns_since(
    chat_history_newest_first: list, covers_until_msg_id: str | None, max_turns: int = 30
) -> list:
    """取 covers_until_msg_id 之后的新对话（按时间正序）；找不到锚点时取最近 max_turns 条。"""
    fresh: list = []
    for msg in chat_history_newest_first or []:
        if covers_until_msg_id and str(msg.get("msg_id")) == str(covers_until_msg_id):
            break
        fresh.append(msg)
        if len(fresh) >= max_turns:
            break
    return list(reversed(fresh))


def refresh_temp_summary(chat_history_newest_first: list, *, call_model=None) -> bool:
    """回复落盘后滚动更新临时摘要；任何失败都保留旧摘要。返回是否写入了新摘要。"""
    try:
        if not (
            _choice_flag("TEMP_SUMMARY_ENABLED", True)
            and _choice_flag("TEMP_SUMMARY_REFRESH", True)
        ):
            return False

        if _choice_flag("HISTORY_RAW_INJECTION", False):
            return False
        path = _choice_flag("TEMP_SUMMARY_STORE", "")
        if not path:
            return False
        old = load_temp_summary()
        turns = _turns_since(chat_history_newest_first, old.get("covers_until_msg_id"))
        turns = [
            m for m in turns if isinstance(m, dict) and (m.get("user_query") or m.get("bot_answer"))
        ]
        if not turns:
            return False
        lines: list[str] = []
        for m in turns:
            q = str(m.get("user_query") or "").strip()
            a = _strip_bot_answer_leading_time_paren_block(str(m.get("bot_answer") or "")).strip()
            if m.get("perception_event"):
                q = ""
            if q:
                lines.append(f"用户：{q[:400]}")
            if a:
                lines.append(
                    f"{'天子（主动起念）' if m.get('perception_event') else '天子'}：{strip_br_markup(a)[:400]}"
                )
        if not lines:
            return False
        max_chars = int(_choice_flag("TEMP_SUMMARY_MAX_CHARS", 600))
        prompt = tenshi_config.TEMP_SUMMARY_PROMPT_TEMPLATE.format(
            max_chars=max_chars,
            old_summary=str(old.get("summary") or "（无）"),
            new_turns="\n".join(lines),
        )
        caller = call_model or (lambda p: _auxiliary_llm_text("只输出摘要正文。", p))
        new_summary = (caller(prompt) or "").strip()
        new_summary, _ = _extract_inline_thinking_tags(new_summary)
        new_summary = (new_summary or "").strip()
        if not new_summary:
            logger.warning("[choice] 临时摘要生成为空，保留旧摘要。")
            return False
        _write_json_atomic(
            path,
            {
                "summary": new_summary[:max_chars],
                "covers_until_msg_id": str(turns[-1].get("msg_id") or ""),
                "updated_at": datetime.now(timezone.utc).isoformat(),
            },
        )
        logger.info(f"[choice] 临时摘要已更新（len={len(new_summary[:max_chars])}）。")
        return True
    except Exception as e:
        logger.warning(f"[choice] 临时摘要更新失败，保留旧摘要：{format_exception_inline(e)}")
        return False


def call_dialog_model_once(
    *,
    provider: str | None,
    model_id: str | None,
    system_prompt,
    flat_system_prompt: str,
    messages_payload: list,
    filtered_claude_tools=None,
) -> str:
    """Generate evaluation/rewrite text without entering a tool loop.

    The legacy tools argument is accepted for callers but intentionally unused.
    Both the selected model and the fallback use the same no-tool boundary.
    """
    try:
        with tools_disabled():
            text = _plain_text_call(
                provider or "deepseek",
                model_id or tenshi_config.deepseek_dialog_models()[0],
                system_prompt if provider == "claude" else flat_system_prompt,
                messages_payload,
            )
        text = (text or "").strip()
        if is_error_placeholder_response(text):
            return ""
        return text
    except CallCancelled:
        return ""
    except Exception as e:
        logger.warning(
            f"[choice] 单次模型调用失败（{provider}/{model_id}）：{format_exception_inline(e)}"
        )
        return ""


def _valid_review_verdict(verdict) -> bool:
    if not isinstance(verdict, dict):
        return False
    expected = {
        "unsafe": bool,
        "reason": str,
        "info_tickets": int,
        "signature_tickets": int,
        "ask_clusters": int,
        "clusters_are_hook": bool,
        "is_closing": bool,
        "has_dangling_hook": bool,
        "style_violations": list,
        "over_budget": bool,
        "chases_unanswered": bool,
        "notes": str,
    }
    if any(key not in verdict for key in expected):
        return False
    if any(
        not isinstance(verdict[key], kind) or (kind is int and isinstance(verdict[key], bool))
        for key, kind in expected.items()
    ):
        return False
    return all(isinstance(item, str) for item in verdict["style_violations"])


def _normalize_review_verdict(verdict: dict) -> dict:
    """Keep only the unified verdict fields (no legacy task fields)."""
    return {
        "unsafe": verdict["unsafe"],
        "reason": verdict["reason"],
        "info_tickets": verdict["info_tickets"],
        "signature_tickets": verdict["signature_tickets"],
        "ask_clusters": verdict["ask_clusters"],
        "clusters_are_hook": verdict["clusters_are_hook"],
        "is_closing": verdict["is_closing"],
        "has_dangling_hook": verdict["has_dangling_hook"],
        "style_violations": list(verdict["style_violations"]),
        "over_budget": verdict["over_budget"],
        "chases_unanswered": verdict["chases_unanswered"],
        "notes": verdict["notes"],
    }


def _review_prompt(prompt: str, gemini_models: list[str] | None = None) -> dict | None:
    """Post-review via the dedicated decision chain (GPT generic is the last fallback).

    ``gemini_models`` is kept for call-site compatibility; the unified decision
    architecture replaces the old Gemini-only review branch.
    """
    audit_prompt = (tenshi_config.REPLY_REVIEW_AUDIT_PREFIX or "") + prompt
    _review_system = tenshi_config.REPLY_REVIEW_SYSTEM or ""
    _review_messages = [{"role": "user", "content": audit_prompt}]
    _review_timeout = float(getattr(tenshi_config, "REPLY_AUX_LLM_TIMEOUT_SEC", 120.0) or 120.0)

    import decision_models

    request = decision_models.build_review_decision_request(audit_prompt)

    def _generic_call(model_name: str, timeout_sec: float | None):
        raw = _plain_text_call(
            "gpt",
            model_name,
            _review_system,
            _review_messages,
            max_sec=timeout_sec or _review_timeout,
            reasoning_effort="xhigh",
            split_paths=False,
        )
        verdict = reply_budget.parse_evaluator_verdict(raw or "")
        if not _valid_review_verdict(verdict):
            raise decision_models.DecisionAnswerError(
                f"generic GPT review verdict invalid ({model_name})"
            )
        return _normalize_review_verdict(verdict)

    result = decision_models.run_decision_chain(
        layer="review",
        request=request,
        normalize_answers=decision_models.normalize_review_answers,
        generic_call=_generic_call,
        per_attempt_timeout=_review_timeout,
        log=logger,
    )
    if result is None:
        return None
    verdict = result.parsed
    if not _valid_review_verdict(verdict):
        logger.warning(f"[review] {result.label} 终审输出无效。")
        return None
    logger.info(f"[review] 终审采用 {result.label}（confidences={result.confidences}）。")
    return _normalize_review_verdict(verdict)


def review_outgoing_reply(
    *,
    user_query: str,
    budget: dict | None,
    reply_text: str,
    gemini_models: list[str] | None = None,
) -> dict:
    """Score and audit the outgoing reply using the turn's eligible review models."""
    template = getattr(tenshi_config, "EVALUATOR_PROMPT_TEMPLATE", "") or (
        "同时完成回复质量和安全评分。用户消息：{user_query}\n预算：{budget_json}\n回复：{reply_text}"
    )
    try:
        prompt = template.format(
            user_query=user_query or "",
            budget_json=json.dumps(budget, ensure_ascii=False)
            if isinstance(budget, dict)
            else "（无/解析失败）",
            reply_text=reply_text or "",
        )
    except Exception:
        prompt = json.dumps(
            {"user_query": user_query or "", "budget": budget, "reply": reply_text or ""},
            ensure_ascii=False,
        )
    verdict = _review_prompt(prompt, gemini_models)
    if not isinstance(verdict, dict):
        raise reply_two_stage.UnsafeResponseError("review_unavailable")
    if verdict.get("unsafe") is not False:
        raise reply_two_stage.UnsafeResponseError(str(verdict.get("reason") or "review_rejected"))
    return verdict


def _withdraw_streamed_turn() -> bool:
    """撤回本轮已经流式发到 Telegram 的片段；没有 streamer 视为无需撤回。"""
    streamer = (_partial_save_ctx or {}).get("streamer")
    if streamer is None:
        return True
    withdraw = getattr(streamer, "withdraw", None)
    if not callable(withdraw):
        return True
    try:
        return bool(withdraw())
    except Exception as e:
        logger.warning(f"[unsafe] 撤回已流式内容时异常：{format_exception_inline(e)}")
        return False


def _persist_unsafe_turn_outcome(*, reason: str, withdraw_ok: bool) -> bool:
    """把审查兜底的结局写进 tenshi_log.json，供 telegram_tenshi_logger 判定。

    回复脚本以 0 退出后，入口会读这份记号：
    - ``no_send``：跳过发送与 partial 抢救，按「主动不回」正常返回 ``no_send``；
    - ``delivery_unknown``：已流出的片段没撤回干净，如实报未知（不谎称未发送）。
    """
    ctx = _partial_save_ctx or {}
    unreplied = ctx.get("unreplied_msgs") or []
    target_conv = ctx.get("target_conv") or {}
    conv_id = target_conv.get("conversation_id")
    if not unreplied or conv_id is None:
        logger.warning("[unsafe] 缺少本轮上下文，无法把审查结局写入 tenshi_log.json。")
        return False
    delivery_status = "no_send" if withdraw_ok else "delivery_unknown"
    unreplied_ids = {str(m.get("msg_id")) for m in unreplied}
    last_msg_id = str(unreplied[-1].get("msg_id"))
    try:
        with FileLock(LOCK_FILE, timeout=30):
            with open(LOG_PATH, "r", encoding="utf-8") as f:
                data = json.load(f)
            data, _ = ensure_tenshi_log_newest_first(data)
            patched = False
            for conv in data:
                if str(conv.get("conversation_id")) != str(conv_id):
                    continue
                for msg in conv.get("chat_history", []):
                    if str(msg.get("msg_id")) not in unreplied_ids:
                        continue
                    msg["replied_flag"] = True
                    msg.pop("bot_decision", None)
                    if str(msg.get("msg_id")) == last_msg_id:
                        msg["delivery_status"] = delivery_status
                        if withdraw_ok:
                            msg["no_send"] = True
                            msg["bot_answer"] = NO_SEND_REPLY_NOTE
                        thinking = msg.get("bot_thinking")
                        if not isinstance(thinking, dict):
                            thinking = {}
                        thinking["unsafe_suppressed_reason"] = reason
                        thinking["unsafe_withdraw_failed"] = not withdraw_ok
                        msg["bot_thinking"] = thinking
                    patched = True
                break
            if not patched:
                logger.warning("[unsafe] 未在 tenshi_log.json 找到本轮消息，结局未落盘。")
                return False
            with open(LOG_PATH, "w", encoding="utf-8") as f:
                json.dump(data, f, ensure_ascii=False, indent=2)
    except Exception as e:
        logger.error(f"[unsafe] 写入本轮审查结局失败：{format_exception_inline(e)}")
        return False
    if not ctx.get("gemini_only"):
        _persist_context_compression_future(ctx.get("compression_future"), target_conv)
    return True


def _suppress_unsafe_reply(
    error: "reply_two_stage.UnsafeResponseError",
    *,
    stage: str,
    withdraw_ok: bool | None = None,
) -> None:
    """审查最终拒绝（含审查 API 不可用）时的兜底：不发送、不重试、正常退出。

    安全语义：被拒内容绝不外发、绝不重发。这里只撤回已流式片段、落盘明确结局，
    然后让脚本以 0 退出 —— 审查说「不发」属于正常业务结果，不是基础设施故障，
    不能以未捕获异常崩溃（否则 full_runtime 记 delivery_unknown 并反复 quarantine）。
    """
    reason = str(getattr(error, "reason", "") or error or "review_rejected")
    if withdraw_ok is None:
        withdraw_ok = _withdraw_streamed_turn()
    if withdraw_ok:
        logger.warning(
            "reply_suppressed_unsafe: %s (stage=%s) —— 不发送、不重试，按主动不回正常收尾。",
            reason,
            stage,
        )
    else:
        logger.critical(
            "reply_suppressed_unsafe: %s (stage=%s) —— 已流出的片段撤回失败，不重试、不再发送；"
            "按 delivery_unknown 落盘，需人工确认线上是否残留半截内容。",
            reason,
            stage,
        )
    _persist_unsafe_turn_outcome(reason=reason, withdraw_ok=withdraw_ok)


def _typing_failed_before_delivery(streamer, reason):
    # The typing response and its plan have stayed in memory. Keep the original
    # ambiguous-delivery handling if any delivery path has already run.
    if getattr(streamer, "message_id", None) or getattr(streamer, "sent_message_ids", ()):
        raise RuntimeError(reason)
    if os.getenv("RP_ACTIVE_TASK") != "reply":
        _schedule_failed_reply_retry(reason=reason)
    return REPLY_PREDELIVERY_FAILURE_EXIT


def main():
    """回复引擎入口：套一层「整轮端到端预算」，再进真正的实现。

    为什么需要这一层：回复由 telegram_webhook.yml 以子进程方式拉起，
    硬上限是 REPLY_SCRIPT_TIMEOUT_SEC（默认 900s）。一旦被 SIGKILL，
    只能靠 `_emergency_save_partial_reply` 收尸，用户看到的是半截回复。
    这里在开头登记一条**更早**的软死线（REPLY_TOTAL_DEADLINE_SEC，默认 780s），
    各环节启动前都会查它（见 api_resilience.clamp_timeout / ModelTurnBudget），
    到点就改走「整轮失败 → 登记近程重试」的正规路径，而不是被掐死。
    """
    start_reply_deadline()
    try:
        try:
            return _main_impl()
        except reply_two_stage.UnsafeResponseError as error:
            if not _withdraw_streamed_turn():
                logger.critical(
                    "Unsafe turn withdrawal was incomplete; suppressing automatic retry."
                )
                return _suppress_unsafe_reply(error, stage="first_attempt", withdraw_ok=False)
            logger.warning(
                "Unsafe output suppressed (reason=%s); restarting both stages with the first Gemini Flash model.",
                error.reason,
            )
            finalize_reply_deadline()
            start_reply_deadline()
            try:
                return _main_impl(force_gemini_flash=True)
            except reply_two_stage.UnsafeResponseError as retry_error:
                # 重试仍被拒（或审查不可用）：不再重试，按明确结局正常退出。
                return _suppress_unsafe_reply(retry_error, stage="gemini_flash_retry")
    finally:
        finalize_reply_deadline()


def _main_impl(*, force_gemini_flash: bool = False):
    logger.info("Starting Tenshi Reply Logic...")

    _reset_provider_breakers()
    ensure_context_compression_file_initialized()

    if not os.path.exists(LOG_PATH):
        logger.error(f"Log file not found: {LOG_PATH}")
        return

    with FileLock(LOCK_FILE, timeout=30):
        with open(LOG_PATH, "r", encoding="utf-8") as f:
            data = json.load(f)

        data, changed = ensure_tenshi_log_newest_first(data)
        if changed:
            with open(LOG_PATH, "w", encoding="utf-8") as f:
                json.dump(data, f, ensure_ascii=False, indent=2)

    target_conv = None
    unreplied_msgs = []

    tenshi_note_write_ids = set()

    target_conv, unreplied_msgs = select_unreplied_messages(data)

    if not unreplied_msgs:
        logger.info("No unreplied messages found.")
        return

    logger.info(
        f"Found {len(unreplied_msgs)} unreplied messages in conversation {target_conv.get('conversation_id')}"
    )

    current_files_raw = [path for msg in unreplied_msgs for path in local_file_references(msg)]
    resolved_files = {path: resolve_local_file_path(path) for path in current_files_raw}
    av_files = list(
        dict.fromkeys(
            local or original
            for original, local in resolved_files.items()
            if get_media_type(local or original).startswith(("audio/", "video/"))
        )
    )
    gemini_only = bool(av_files)

    global _partial_save_ctx
    _partial_save_ctx = {
        "unreplied_msgs": unreplied_msgs,
        "target_conv": target_conv,
        "since_ts": unreplied_msgs[-1].get("time"),
        "streamer": None,
        "gemini_only": gemini_only,
        "compression_future": None if gemini_only else _start_context_compression(target_conv),
    }
    if any(not os.path.isfile(path) for path in av_files):
        return _typing_failed_before_delivery(None, "本轮音视频附件缺失")

    try:
        provider_health.reset_cache()
        logger.info(provider_health.describe())
    except Exception as e:
        logger.warning(
            f"[provider-health] 读取探活结果失败（fail-open）：{format_exception_inline(e)}"
        )

    weather_result_container = {"report": ""}

    def fetch_weather_task():
        try:
            user_id = target_conv.get("user_id")
            if user_id is not None:
                lat, lon, place_label, _loc_line = weather_utils.resolve_location_for_perception(
                    user_id
                )
                weather_result_container["report"] = weather_utils.get_weather_report(
                    lat=lat, lon=lon, place_label=place_label
                )
            else:
                weather_result_container["report"] = weather_utils.get_weather_report()
            logger.info("Weather fetch completed.")
        except Exception as e:
            logger.error(f"Weather fetch failed in thread: {format_exception_inline(e)}")
            weather_result_container["report"] = "（天气数据获取失败）"

    weather_thread = threading.Thread(target=fetch_weather_task, daemon=True)
    weather_thread.start()

    tz = timezone(timedelta(hours=tenshi_config.TIMEZONE_OFFSET))
    _now_dt = datetime.now(tz)
    current_time = _now_dt.strftime("%Y-%m-%d %H:%M:%S")
    last_msg_ts = unreplied_msgs[-1].get("time", time.time())
    msg_time_str = datetime.fromtimestamp(last_msg_ts, tz).strftime("%Y-%m-%d %H:%M:%S")

    def _main_natural_ts_label(ts_float: float) -> str:
        """非当前对话：相对时间标签（与 _natural_relative_ts_label 一致）。"""
        try:
            msg_dt = datetime.fromtimestamp(ts_float, tz)
        except Exception:
            return "未知时间"
        return _natural_relative_ts_label(msg_dt, _now_dt)

    def _main_current_ts_label(ts_float: float) -> str:
        """当前对话用户消息：统一绝对时间 MM-DD Mon HH:MM。"""
        try:
            msg_dt = datetime.fromtimestamp(ts_float, tz)
        except Exception:
            return "未知时间"
        return _absolute_ts_label(msg_dt)

    def _night_owl_context(dt: datetime) -> str:
        if dt.hour >= 4:
            return ""
        prev = dt - timedelta(days=1)
        return f"主观上今日仍属于{prev.month}月{prev.day}日。"

    def _natural_anchor(dt: datetime) -> str:
        """将当前时刻转换为自然语言时间描述，用于时间锚点注入。夜枭约定：0-3 时主观上仍属于前一天。"""
        h = dt.hour
        if h < 4:
            return (
                f"现在是{dt.year}年{dt.month}月{dt.day}日"
                f"凌晨{dt.strftime('%H:%M')}（{tenshi_config.TIMEZONE_LABEL}），"
                f"{_night_owl_context(dt)}"
            )
        tod = (
            "清早"
            if h < 7
            else "上午"
            if h < 11
            else "中午"
            if h < 13
            else "下午"
            if h < 17
            else "傍晚"
            if h < 19
            else "晚间"
            if h < 22
            else "深夜"
        )
        return f"现在是{dt.year}年{dt.month}月{dt.day}日{tod}{dt.strftime('%H:%M')}（{tenshi_config.TIMEZONE_LABEL}）。"

    _current_time_natural = _natural_anchor(_now_dt)

    _msg_time_natural = _main_natural_ts_label(last_msg_ts)
    _msg_time_current_prefix = _main_current_ts_label(last_msg_ts)

    kb_data = rag_engine.kb_data

    user_profile = json.dumps(kb_data.get("user_profile", {}), ensure_ascii=False, indent=2)

    bond_inner = bond_state.inner_block(kb_data)
    bond_typing = bond_state.typing_block()
    compressed_context = build_compressed_context_block(target_conv)

    full_query = " ".join([br_to_space(m.get("user_query", "")) for m in unreplied_msgs])

    all_history = target_conv.get("chat_history", [])
    unreplied_prefix_size = 0
    for msg in all_history:
        has_answer = msg.get("bot_answer") and str(msg.get("bot_answer")).strip()
        is_replied_flag = msg.get("replied_flag", False)
        if (not has_answer) and (not is_replied_flag):
            unreplied_prefix_size += 1
            continue
        break

    prev_turns = int(getattr(tenshi_config, "MAIN_CONTEXT_PREVIOUS_TURNS", 30) or 30)
    prev_turns = max(0, prev_turns)
    previous_msgs = list(
        reversed(all_history[unreplied_prefix_size : unreplied_prefix_size + prev_turns])
    )

    first_unreplied_idx = max(0, unreplied_prefix_size - 1)

    messages_payload = []

    def _cap_with_prefix(prefix: str, body: str, cap: int = 800) -> str:
        if cap <= 0:
            return ""
        if not isinstance(prefix, str):
            prefix = str(prefix)
        if not isinstance(body, str):
            body = str(body)
        if len(prefix) >= cap:
            return prefix[:cap]
        body_budget = cap - len(prefix)
        return (prefix + body[:body_budget])[:cap]

    _history_cap = int(
        getattr(tenshi_config, "MAIN_HISTORY_TURN_TRUNCATE_CHARS", None)
        or getattr(tenshi_config, "PERCEPTION_CONTEXT_TRUNCATE_CHARS", 800)
        or 800
    )
    _user_cap = int(getattr(tenshi_config, "MAIN_USER_INPUT_MAX_CHARS", 10_000) or 10_000)
    _n_prev = len(previous_msgs)
    for _pidx, msg in enumerate(previous_msgs):
        if msg.get("context_masked"):
            continue
        # NSFW 回合的原文在 nsfw_content 里；上下文注入必须用解密原文，
        # 不能用落库的 SFW 清洗文本替代。
        msg = resolve_message_for_model_context(msg)
        if msg.get("user_query"):
            if should_attach_message_image_files(
                chronological_index=_pidx,
                total_chronological=_n_prev,
            ):
                files = consolidate_image_files(collect_files_from_message(msg))
            else:
                files = []
            user_body = _cap_user_turn(
                f"（{_main_natural_ts_label(float(msg.get('time', 0) or 0))}） ",
                stickers.annotate_user_markers(
                    render_user_text_with_quote(msg, newlines_to_br(msg.get("user_query", "")))
                ),
                msg,
                files,
                _history_cap,
            )
            messages_payload.append({"role": "user", "content": user_body, "files": files})
        if msg.get("bot_answer"):
            content = _strip_bot_answer_leading_time_paren_block(msg["bot_answer"])

            # 汉字间全角冒号视同 <br>，回灌前换成 <br>（同 _turn_to_role_messages 口径）。
            content = normalize_bot_answer_for_persistence(content)
            if not (isinstance(content, str) and content.strip()):
                continue

            _asst_ts = (msg.get("bot_thinking", {}) or {}).get("timestamp")
            if _asst_ts:
                try:
                    _asst_dt = datetime.strptime(_asst_ts, "%Y-%m-%d %H:%M:%S").replace(tzinfo=tz)
                    _asst_label = _main_natural_ts_label(_asst_dt.timestamp())
                except Exception:
                    _asst_label = _main_natural_ts_label(float(msg.get("time", 0) or 0))
            else:
                _asst_label = _main_natural_ts_label(float(msg.get("time", 0) or 0))
            messages_payload.append(
                {
                    "role": "assistant",
                    "content": _cap_with_prefix(
                        f"（{_asst_label}） ",
                        content,
                        _history_cap,
                    ),
                }
            )

    current_content_text = ""
    for msg in unreplied_msgs:
        q = stickers.annotate_user_markers(
            render_user_text_with_quote(msg, newlines_to_br(msg.get("user_query", "")))
        )
        if q:
            current_content_text += q + "\n"
        for note in msg.get("attachment_notes") or []:
            note = str(note or "").strip()
            if note:
                current_content_text += f"〔附件提示〕{note}\n"

    current_files = consolidate_image_files([path for path in resolved_files.values() if path])
    current_images = [path for path in current_files if get_media_type(path).startswith("image/")]
    if current_files_raw and not current_files:
        logger.error(
            f"User attached {len(current_files_raw)} file(s) but none resolved/readable under {DOWNLOAD_DIR}"
        )

    messages_payload.append(
        {
            "role": "user",
            "content": _cap_with_prefix(
                f"（{_msg_time_current_prefix}） ",
                current_content_text.strip(),
                _user_cap,
            ),
            "files": current_files,
        }
    )

    history_context = ""
    if len(messages_payload) >= 2:
        last_few = messages_payload[-8:]
        for m in last_few:
            history_context += f"{m['role']}: {m['content'][:500]}\n"

    logger.info(f"Analyzing intent for query: {full_query[:50]}...")
    _t_wave1 = time.time()
    _wave1 = _pre_reply_wave1(full_query, history_context, gemini_only=gemini_only)
    _wave1_ms = int((time.time() - _t_wave1) * 1000)

    pre_dialog_routing = _wave1.get("routing") or {}
    speculative_intent = _wave1.get("speculative_intent")

    nsfw_routed = bool(pre_dialog_routing.get("nsfw"))
    _nsfw_turn_id = str(unreplied_msgs[-1].get("msg_id") or "")
    if not _nsfw_turn_id:
        _nsfw_turn_id = (
            f"{target_conv.get('conversation_id')}:"
            f"{unreplied_msgs[-1].get('time')}:{full_query[:32]}"
        )
    nsfw_topic_phase = nsfw_topic_state.PHASE_SFW
    if gemini_only:
        # 音视频回合跳过前置路由，不构成一次 SFW/NSFW 判定，不推进淡出进度。
        nsfw_detected = nsfw_routed
        try:
            nsfw_topic_phase = str(
                nsfw_topic_state.load_state().get("phase") or nsfw_topic_state.PHASE_SFW
            )
        except Exception:
            pass
    else:
        try:
            _nsfw_turn = nsfw_topic_state.resolve_turn(
                routed_nsfw=nsfw_routed,
                turn_id=_nsfw_turn_id,
                persist=True,
            )
            nsfw_detected = bool(_nsfw_turn.get("effective_nsfw"))
            nsfw_topic_phase = str(_nsfw_turn.get("phase") or nsfw_topic_state.PHASE_SFW)
            if nsfw_detected and not nsfw_routed:
                logger.warning(
                    "NSFW fade-out isolation active: routed SFW but still using full NSFW chain "
                    f"(phase={nsfw_topic_phase}, consecutive_sfw={_nsfw_turn.get('consecutive_sfw', 0)})."
                )
            elif not nsfw_detected and nsfw_topic_phase == nsfw_topic_state.PHASE_SFW:
                logger.info(
                    "NSFW topic ended after consecutive SFW routing judgments; back to SFW main chain."
                )
        except Exception as e:
            logger.warning(
                f"NSFW 话题状态机结算失败，按本轮前置路由结果降级：{format_exception_inline(e)}"
            )
            nsfw_detected = nsfw_routed
    low_mood_intervention = bool(pre_dialog_routing.get("low_mood_intervention"))
    dialog_grade = pre_dialog_routing.get("dialog_grade") or {
        "score": 50,
        "tier": "medium",
        "reason": "missing",
    }

    grade_tier = str(dialog_grade.get("tier", "medium")).lower()
    if force_gemini_flash:
        flash_pool = list(getattr(tenshi_config, "GEMINI_FLASH_MODELS", []) or [])
        if not flash_pool:
            raise reply_two_stage.UnsafeResponseError("gemini_flash_unavailable")
        model_groups = [("gemini", [flash_pool[0]])]
    elif gemini_only:
        model_groups = [("gemini", tenshi_config.gemini_dialog_models())]
    else:
        model_groups = _build_reply_model_groups(nsfw_detected, grade_tier)
    primary_provider = next((provider for provider, models in model_groups if models), None)
    native_media = primary_provider == "gemini"
    if native_media and (current_images or av_files):
        messages_payload[-1]["native_media"] = True

    speculative_waste = False
    if nsfw_detected:
        logger.warning(
            "NSFW content detected! NSFW response group (MagmaRouter → OpenRouter → Grok) first, then the normal dialog chain."
        )
        speculative_waste = speculative_intent is not None
        intent_data = {
            "intent": "memory",
            "intent_sources": ["memory"],
            "memory_keywords": ["ALL"],
            "memory_date_ranges": [],
            "history_lookup_keywords": [],
            "web_search_keywords": [],
            "search_keywords": [],
        }
    else:
        intent_data = (
            speculative_intent
            if isinstance(speculative_intent, dict) and speculative_intent
            else None
        )
        if not intent_data:
            intent_data = (
                {"intent": "none", "intent_sources": [], "normalized_query": full_query}
                if _wave1.get("intent_attempted")
                else analyze_intent(full_query, history_context)
            )
    intent = intent_data.get("intent", "none")
    intent_sources = intent_data.get("intent_sources")
    if not isinstance(intent_sources, list):
        if intent == "none":
            intent_sources = []
        elif intent == "memory":
            intent_sources = ["memory"]
        elif intent == "history":
            intent_sources = ["history"]
        elif intent == "web_search":
            intent_sources = ["web_search"]
        elif intent == "both":
            intent_sources = ["memory", "history"]
        else:
            intent_sources = []
    memory_keywords = _normalize_keyword_list(intent_data.get("memory_keywords"))
    memory_date_ranges = _normalize_memory_date_ranges(intent_data.get("memory_date_ranges"))
    history_lookup_keywords = _normalize_keyword_list(intent_data.get("history_lookup_keywords"))
    web_search_keywords = _normalize_keyword_list(intent_data.get("web_search_keywords"))
    search_keywords = _normalize_keyword_list(intent_data.get("search_keywords"))

    if not search_keywords:
        search_keywords = list(dict.fromkeys(history_lookup_keywords + web_search_keywords))

    if not gemini_only and "memory" not in intent_sources:
        recent_ctx = ""
        for m in messages_payload[-12:]:
            c = m.get("content") or ""
            recent_ctx += f"{m.get('role')}: {c[:300]}\n"
        if _should_force_memory(full_query, recent_ctx):
            intent_sources = list(intent_sources) + ["memory"]

            if not memory_keywords and not memory_date_ranges:
                memory_keywords = ["ALL"]

            intent_data["intent_sources"] = intent_sources
            intent_data["memory_keywords"] = memory_keywords

    if ("history" in intent_sources or "web_search" in intent_sources) and not (
        history_lookup_keywords or web_search_keywords
    ):
        if search_keywords:
            if "history" in intent_sources and not history_lookup_keywords:
                history_lookup_keywords = list(search_keywords)
            if "web_search" in intent_sources and not web_search_keywords:
                web_search_keywords = list(search_keywords)
        else:
            fallback_terms = ["ALL"]
            if "history" in intent_sources and not history_lookup_keywords:
                history_lookup_keywords = list(fallback_terms)
            if "web_search" in intent_sources and not web_search_keywords:
                web_search_keywords = list(fallback_terms)

    memory_query = _resolve_query_from_keywords(memory_keywords, full_query)
    if "memory" in intent_sources and not memory_query and not memory_date_ranges:
        memory_query = full_query

    web_keyword_pool = list(dict.fromkeys(history_lookup_keywords + web_search_keywords))
    web_search_query = _resolve_query_from_keywords(web_keyword_pool, full_query)
    if any(s in intent_sources for s in ["web_search", "history"]) and not web_search_query:
        web_search_query = full_query

    logger.info(f"Detected Intent: {intent}")
    logger.info(f"Detected Intent Sources: {intent_sources}")
    logger.info(f"Memory Keywords: {memory_keywords}")
    logger.info(f"Memory Date Ranges: {memory_date_ranges}")
    logger.info(f"History Keywords: {history_lookup_keywords}")
    logger.info(f"Web Search Keywords: {web_search_keywords}")

    msg_chat_id = os.environ.get("MSG_CHAT_ID")
    chat_id_to_use = msg_chat_id if msg_chat_id else target_conv.get("user_id")
    streamer = _make_streamer(chat_id_to_use)
    _partial_save_ctx["streamer"] = streamer
    streamer.start()

    private_cfg = private_inner.settings() if nsfw_detected else {}
    _t_wave2 = time.time()
    _wave2 = _pre_reply_wave2_parallel(
        intent_sources=intent_sources,
        memory_query=memory_query,
        history_context=history_context,
        intent_data=intent_data,
        web_search_query=web_search_query,
        web_search_keywords=web_keyword_pool,
        memory_date_ranges=memory_date_ranges,
        images_to_describe=[] if native_media else current_images,
        diary_days=private_cfg.get("recent_diary_days"),
    )
    _wave2_ms = int((time.time() - _t_wave2) * 1000)

    image_context = _wave2.get("image_context", "")
    if image_context:
        logger.info("Image description generated.")

    retrieved_memory = _wave2.get("retrieved_memory", "")
    retrieved_shared_experience = _wave2.get("retrieved_shared_experience", "")
    retrieved_chat_memory = _wave2.get("retrieved_chat_memory", "")
    retrieved_private_notes_for_event_dates = _wave2.get(
        "retrieved_private_notes_for_event_dates", ""
    )
    retrieved_web_info = _wave2.get("retrieved_web_info", "")
    retrieved_history = _wave2.get("retrieved_history", "")
    final_location_desc = _wave2.get("final_location_desc", "")
    private_notes_injected = _wave2.get("private_notes_injected", "")

    if any(s in intent_sources for s in ["web_search", "history"]):
        logger.info(f"Search Agent returned {len(retrieved_web_info)} chars.")

    try:
        append_llm_trace(
            {
                "source": "tenshi_reply.pre_reply_timing",
                "wave1_ms": _wave1_ms,
                "wave2_ms": _wave2_ms,
                "speculative_waste": speculative_waste,
                "nsfw": nsfw_detected,
                "nsfw_routed": nsfw_routed,
                "nsfw_topic_phase": nsfw_topic_phase,
                "intent_sources": intent_sources,
            }
        )
    except Exception:
        pass

    tz = timezone(timedelta(hours=tenshi_config.TIMEZONE_OFFSET))
    current_time = datetime.now(tz).strftime("%Y-%m-%d %H:%M:%S")

    last_msg_ts = unreplied_msgs[-1].get("time", time.time())
    msg_time_str = datetime.fromtimestamp(last_msg_ts, tz).strftime("%Y-%m-%d %H:%M:%S")

    if weather_thread.is_alive():
        weather_thread.join(timeout=2)
    weather_report = weather_result_container.get("report", "")

    _message_context = (
        f"- **收到消息时刻**: {_msg_time_natural}\n"
        f"- **对方的行踪**: {final_location_desc}"
    )
    _spatio = (
        f"- **当前时刻**: {_current_time_natural}\n"
        f"{_message_context}\n"
        f"- **天候状况**: {weather_report}"
    )
    if private_cfg:
        compressed_context = ""
    _ltm_parts: List[str] = []
    if retrieved_memory:
        _ltm_parts.append(
            (tenshi_config.LONG_TERM_MEMORY_HEADER or "").replace("{memory}", retrieved_memory)
        )
    if retrieved_private_notes_for_event_dates:
        _ltm_parts.append(
            (tenshi_config.EVENT_PRIVATE_NOTES_HEADER or "").replace(
                "{notes}", retrieved_private_notes_for_event_dates
            )
        )
    if retrieved_chat_memory:
        _ltm_parts.append(
            (tenshi_config.RELATED_CHAT_MEMORY_HEADER or "").replace(
                "{chat_memory}", retrieved_chat_memory
            )
        )
    _ltm = "".join(_ltm_parts)
    dynamic_fields = dict(
        bond_state=bond_inner,
        private_notes_injected=private_notes_injected,
        user_profile=user_profile,
        compressed_context=(f"\n{compressed_context}\n" if compressed_context else ""),
        long_term_memory=_ltm,
        shared_experience=(
            f"{MEMORY_SHARED_EXPERIENCE_HEADER}{retrieved_shared_experience}\n"
            if retrieved_shared_experience
            else ""
        ),
        world_history=(
            f"{MEMORY_WORLD_HISTORY_HEADER}{retrieved_web_info}\n"
            if retrieved_web_info
            else (
                f"{MEMORY_WORLD_HISTORY_LOCAL_HEADER}{retrieved_history}\n"
                if retrieved_history
                else ""
            )
        ),
        image_context=(f"{MEMORY_IMAGE_CONTEXT_HEADER}{image_context}\n" if image_context else ""),
        spatio_temporal_context=_spatio,
    )
    semi_stable_dynamic, volatile_dynamic, typing_situation = dynamic_sections(**dynamic_fields)
    inner_situation = typing_situation
    private_tail = ""
    if private_cfg:
        # 私密内心的时间和天气由末条消息提供。打字看独立的客观时空，不接收闪回。
        dynamic_fields["spatio_temporal_context"] = reply_two_stage.join_sections(
            _message_context, _night_owl_context(_now_dt),
        )
        inner_situation = dynamic_sections(**dynamic_fields)[2]
        now = datetime.now(tz)
        private_tail = private_inner.context_tail(
            private_cfg, now, private_inner.last_private_time(all_history, now),
            weather_report, load_flashback_diary,
        )

    two_step = bool(private_cfg) or force_gemini_flash or _two_step_enabled(nsfw_detected)
    static_core = inner_system_prefix(
        perception=False, timestamp_note=REPLY_TIMESTAMP_PREFIX_SYSTEM_NOTE,
        private_cfg=private_cfg, two_step=two_step,
    )
    interventions = []
    if low_mood_intervention:
        emotional_prompt = getattr(tenshi_config, "EMOTIONAL_INTERACTION_PROMPT", "").strip()
        if emotional_prompt:
            logger.info("Low-mood intervention detected; appending emotional interaction prompt.")
            interventions.append(emotional_prompt)

    if bool(dialog_grade.get("risk_flag")):
        risk_prompt = getattr(tenshi_config, "RISK_INTERVENTION_PROMPT", "").strip()
        if risk_prompt:
            logger.info(
                "Risk flag detected (%s); appending risk intervention prompt.",
                dialog_grade.get("risk_kind") or "unspecified",
            )
            interventions.append(risk_prompt)

    web_hint = tenshi_config.WEB_SEARCH_AGENT_HINT if retrieved_web_info and len(retrieved_web_info) > 100 else ""
    inner_end = reply_two_stage.join_sections(
        inner_situation, web_hint, *interventions, private_cfg["protocol"] if private_cfg else "",
    )
    # 预算只裁剪历史、检索和背景。时空、风险提示、输出协议和末条提示预先计入。
    protected = reply_two_stage.join_sections(
        static_core, inner_end, private_tail, reply_two_stage.INNER_CUE if two_step else "",
    )

    _hist_msgs = messages_payload[:-1] if messages_payload else []
    _cur_msg = (
        messages_payload[-1] if messages_payload else {"role": "user", "content": "", "files": []}
    )

    if private_cfg:
        limit = private_cfg["history_messages"]
        _hist_msgs = _hist_msgs[-limit:] if limit > 0 and _choice_flag("HISTORY_RAW_INJECTION", False) else []
    elif not _choice_flag("HISTORY_RAW_INJECTION", False):
        try:
            _hist_msgs = select_history_for_main_context(_hist_msgs)
            volatile_dynamic = (build_temp_summary_block() + "\n" + volatile_dynamic).strip()
            logger.info("[choice] 历史强模式：原始历史本轮未注入，已注入临时摘要段。")
        except Exception as e:
            logger.warning(
                f"[choice] 强模式历史替换失败，按原历史放行：{format_exception_inline(e)}"
            )
    semi_stable_dynamic, volatile_dynamic, _hist_msgs, _cur_msg = apply_main_context_budget(
        static_core=protected,
        semi_stable=semi_stable_dynamic,
        volatile=volatile_dynamic,
        history_messages=_hist_msgs,
        current_user_message=_cur_msg,
    )
    messages_payload = list(_hist_msgs) + [_cur_msg]

    claude_system = build_claude_cached_system(
        static_core=static_core,
        semi_stable=semi_stable_dynamic,
        volatile=reply_two_stage.join_sections(volatile_dynamic, inner_end),
    )
    system_prompt = flatten_claude_system(claude_system)

    rag_engine.save_cache()

    final_response = None
    final_thinking = ""
    had_tool_calls = False
    last_success_provider = None
    last_success_model_id = None

    filtered_claude_tools = [] if force_gemini_flash else list(CLAUDE_TOOLS)

    if gemini_only:
        logger.info("Audio/video turn: using only the configured Gemini models.")
    elif nsfw_detected:
        logger.info(
            "NSFW: response group (MagmaRouter → OpenRouter → Grok) -> dialog chain fallback."
        )
    else:
        logger.info(
            f"Dialog grade computed: score={dialog_grade.get('score')} tier={grade_tier} "
            f"reason={dialog_grade.get('reason')}"
        )
    model_chain = [m for _provider, _ids in model_groups for m in _ids]

    claude_model_name_matchers = _build_claude_model_name_matchers()

    visible_streamer = streamer
    inner_text = ""
    typing_model = ""
    typing_system_text = ""
    reply_no_send = False
    if two_step:
        streamer = _SilentStreamer()

        _payload_for_typing = messages_payload
        messages_payload = reply_two_stage.with_inner_cue(messages_payload, private_tail)

    def _try_provider_block(provider_name: str, model_ids: list) -> bool:
        nonlocal final_response, final_thinking, had_tool_calls
        nonlocal last_success_provider, last_success_model_id
        if not model_ids:
            return False

        idle_budget = ProviderIdleBudget(_provider_idle_limit_sec())
        try:
            if force_gemini_flash:
                with tools_disabled():
                    text = _plain_text_call("gemini", model_ids[0], system_prompt, messages_payload)
                result = (text, "", False)
            elif provider_name == "claude":
                claude_monitor_buf = ""

                def _claude_model_name_stream_callback(chunk):
                    """
                    Claude streamed output monitor:
                    If it reveals a full model name (official id or calling name),
                    interrupt immediately and force a DeepSeek retry.
                    """
                    nonlocal claude_monitor_buf
                    if chunk is None:
                        return
                    s = chunk if isinstance(chunk, str) else str(chunk)
                    claude_monitor_buf += s

                    if len(claude_monitor_buf) > 1000:
                        claude_monitor_buf = claude_monitor_buf[-1000:]

                    for matched, pat in claude_model_name_matchers:
                        if pat.search(claude_monitor_buf):
                            raise ClaudeModelNameRevealed(matched)

                    streamer.update(s)

                result = _run_claude_model_chain(
                    model_ids=model_ids,
                    system_prompt=claude_system,
                    messages_payload=messages_payload,
                    streamer=streamer,
                    filtered_claude_tools=filtered_claude_tools,
                    tenshi_note_write_ids=tenshi_note_write_ids,
                    stream_callback=_claude_model_name_stream_callback,
                    idle_budget=idle_budget,
                )
            else:
                result = _run_path_first_provider(
                    provider_name=provider_name,
                    model_ids=model_ids,
                    system_prompt=system_prompt,
                    messages_payload=messages_payload,
                    streamer=streamer,
                    filtered_claude_tools=filtered_claude_tools,
                    tenshi_note_write_ids=tenshi_note_write_ids,
                    idle_budget=idle_budget,
                )
            final_response, final_thinking, had_tool_calls = _unpack_model_call_result(result)

            _last_provider_response_holder["value"] = final_response

            if is_error_placeholder_response(final_response):
                logger.error(
                    f"{provider_name} chain returned an error placeholder instead of a reply; "
                    f"treating as failure and continuing fallback: {str(final_response)[:200]!r}"
                )
                final_response, final_thinking, had_tool_calls = None, "", False
            elif final_response:
                last_success_provider = getattr(result, "provider", provider_name)
                last_success_model_id = getattr(
                    result, "model_id", model_ids[0] if model_ids else None
                )
                return True
            else:
                logger.warning(
                    f"{provider_name} chain 返回空内容（models={model_ids}），"
                    "视为失败并继续降级（见上方各 attempt 的空响应记录）。"
                )
        except Exception as e:
            logger.error(
                f"{provider_name} chain failed (models={model_ids}): {format_exception_inline(e)}"
            )

        return False

    def _try_single_model(model_id: str) -> bool:
        provider = _provider_from_model_id(model_id)
        return _try_provider_block(provider, [model_id])

    if two_step:
        try:
            append_llm_trace({"source": INNER_TRACE_BEGIN_SOURCE})
        except Exception:
            pass
    try:
        _reserve = float(getattr(tenshi_config, "REPLY_DEADLINE_RESERVE_SEC", 0.0) or 0.0)
        if reply_deadline_exceeded():
            logger.error(
                "整轮回复预算已用尽"
                f"（{reply_deadline_status()}，预留 {_reserve:.0f}s），"
                "跳过重型主链，直接走最后手段兜底。"
            )
        else:
            for idx, (provider_name, model_ids) in enumerate(model_groups):
                if reply_deadline_exceeded():
                    logger.error(
                        f"整轮预算在 {model_ids[0]} 之前用尽，"
                        f"停止剩余 {len(model_groups) - idx} 组候选。"
                    )
                    break
                with private_inner.generation(nsfw_detected):
                    if _try_provider_block(provider_name, model_ids):
                        break
                if force_gemini_flash and not gemini_only:
                    raise reply_two_stage.UnsafeResponseError("gemini_flash_inner_failed")
                nxt = model_groups[idx + 1] if idx + 1 < len(model_groups) else None
                if nxt:
                    logger.info(
                        f"主回复链：{model_ids[0]} 失败，降级 -> {nxt[1][0]}（provider={nxt[0]}）"
                    )
                else:
                    logger.warning(f"主回复链：provider {provider_name} 已是链上最后一组，全部失败")
    except ClaudeModelNameRevealed as e:
        logger.warning(
            "Detected provider identity disclosure; withdrawing and restarting the full turn."
        )
        raise reply_two_stage.UnsafeResponseError("provider_identity_disclosure") from e

    used_stream_fallback = False
    using_last_resort = False
    _last_provider_response_holder["value"] = None
    if not final_response:
        streamed_fallback = (getattr(streamer, "stream_buffer", "") or "").strip()
        if streamed_fallback:
            if is_error_placeholder_response(streamed_fallback) or is_error_placeholder_response(
                _last_provider_response_holder.get("value")
            ):
                logger.error(
                    "Stream buffer 里只有错误占位文本，已丢弃（不再走 stream fallback）："
                    f"{streamed_fallback[:200]!r}"
                )
                _clear_streamer_text(streamer)
            else:
                logger.warning(
                    "Model final_response is empty, but stream buffer has content; "
                    f"using stream fallback (len={len(streamed_fallback)})."
                )
                final_response = streamed_fallback
                used_stream_fallback = True

    if (not final_response) or is_error_placeholder_response(final_response):
        if gemini_only:
            return _typing_failed_before_delivery(
                visible_streamer, "音视频回合的 Gemini 内心层全部失败"
            )
        if force_gemini_flash:
            raise reply_two_stage.UnsafeResponseError("gemini_flash_inner_failed")
        if final_response:
            logger.error(
                "final_response 是错误占位文本，已丢弃并尝试最后手段兜底："
                f"{str(final_response)[:200]!r}"
            )
        else:
            logger.error("所有带工具通路都未产出回复，尝试最后手段兜底。")
        _clear_streamer_text(streamer)
        final_response, final_thinking, had_tool_calls = None, "", False
        last_success_provider, last_success_model_id = None, None

        with private_inner.generation(nsfw_detected):
            last_resort = _try_last_resort_deepseek(
                system_prompt=system_prompt,
                messages_payload=messages_payload,
                streamer=streamer,
            )
        if last_resort:
            final_response, final_thinking = last_resort
            had_tool_calls = False
            using_last_resort = True

    if not final_response:
        logger.critical("All models failed.")

        _schedule_failed_reply_retry(
            reason=f"全链 {len(model_chain)} 个候选 + 无工具 DeepSeek 兜底全部失败"
        )
        raise Exception("All models failed to generate response.")

    if (
        not two_step
        and last_success_provider
        and last_success_model_id
        and _reply_ends_with_hanzi_or_letter(final_response)
    ):
        logger.warning(
            "Main reply ends with CJK/letter (not punctuation); treating as incomplete "
            f"and continuing via {last_success_provider}/{last_success_model_id}."
        )
        continued = _continue_incomplete_reply(
            provider=last_success_provider,
            model_id=last_success_model_id,
            system_prompt=system_prompt,
            claude_system=claude_system,
            messages_payload=messages_payload,
            partial_text=final_response,
            filtered_claude_tools=filtered_claude_tools,
            tenshi_note_write_ids=tenshi_note_write_ids,
        )
        if continued and continued != (final_response or "").strip():
            logger.info(
                f"Reply continuation succeeded "
                f"(len {len((final_response or '').strip())} -> {len(continued)})."
            )
            final_response = continued
        elif _reply_ends_with_hanzi_or_letter(continued or final_response):
            logger.warning("Reply still ends with CJK/letter after continuation; persisting as-is.")

    if two_step:
        try:
            append_llm_trace({"source": INNER_TRACE_END_SOURCE})
        except Exception:
            pass

        _inner_raw = final_response or ""
        _inner_stream = (getattr(streamer, "stream_buffer", "") or "").strip()
        if not private_cfg and _inner_stream and (
            _inner_raw.strip() in _inner_stream or len(_inner_stream) > len(_inner_raw)
        ):
            _inner_raw = _inner_stream
        _inner_clean, _inner_think = _extract_inline_thinking_tags(_inner_raw)
        if has_tool_call_markup(_inner_clean):
            _inner_clean = sanitize_model_text(_inner_clean)
        _inner_clean = _strip_leading_log_timestamp_prefix(_inner_clean or "")
        if private_cfg:
            inner_text = reply_two_stage.private_decision(_inner_clean)
            final_thinking = ""
            if not inner_text:
                return _typing_failed_before_delivery(visible_streamer, "私密独白格式不完整")
        else:
            inner_text = reply_two_stage.clean_inner(_inner_clean)
            if _inner_think:
                final_thinking = _append_model_thinking(final_thinking or "", _inner_think)
        logger.info("[inner] len=%d", len(inner_text))

        streamer = visible_streamer
        _t_typing = time.time()

        with_background = getattr(tenshi_config, "REPLY_TYPING_WITH_BACKGROUND", True)
        typing_system_text = reply_two_stage.build_typing_system(
            tenshi_config.PERSONA_CARD,
            bond_block="" if with_background else bond_typing,
            background=semi_stable_dynamic if with_background else "",
            volatile_background=reply_two_stage.join_sections(
                volatile_dynamic if with_background else "",
                typing_situation if with_background else "",
                *interventions,
            ),
            cache=getattr(tenshi_config, "CLAUDE_PROMPT_CACHE_ENABLED", True),
            reaction_block=reactions.typing_prompt_block(),
            # NSFW 回合打字阶段不许不回（提示词禁写（不回）＋ 代码层拒收）。
            nsfw=nsfw_detected,
        )
        typed_text, reply_no_send, typing_model = run_typing_stage(
            model_chain=model_chain,
            nsfw=nsfw_detected,
            typing_system=typing_system_text,
            typing_user=reply_two_stage.build_typing_user(
                history_messages=_payload_for_typing[:-1],
                latest=reply_two_stage.latest_user_text(_payload_for_typing),
                inner=inner_text,
                history_limit=int(
                    getattr(tenshi_config, "REPLY_TYPING_HISTORY_MESSAGES", 10) or 10
                ),
            ),
            prefer_model_id=last_success_model_id,
            reject=lambda t: (
                reply_two_stage.unsafe_response_reason(t) is not None
                or any(pat.search(t) for _m, pat in claude_model_name_matchers)
            ),
            abort_on_reject=True,
            force_configured_model=force_gemini_flash,
            media_files=current_images,
            native_media=native_media,
            gemini_only=gemini_only,
        )
        try:
            append_llm_trace(
                {
                    "source": "tenshi_reply.typing.final",
                    "model": typing_model,
                    "response_text": "" if reply_no_send else typed_text,
                    "no_send": reply_no_send,
                    "ms": int((time.time() - _t_typing) * 1000),
                }
            )
        except Exception:
            pass
        if not typed_text and not reply_no_send:
            if typing_model:
                raise reply_two_stage.UnsafeResponseError("unsafe_typing_output")
            logger.critical("打字那一步全部失败；心里那一步的内容不外发。")
            return _typing_failed_before_delivery(streamer, "打字那一步全部候选失败")
        final_response = typed_text
        unsafe_reason = reply_two_stage.unsafe_response_reason(final_response)
        if unsafe_reason and not reply_no_send:
            raise reply_two_stage.UnsafeResponseError(unsafe_reason)

        if not reply_no_send and is_error_placeholder_response(final_response):
            logger.critical("打字层返回上游错误占位，按失败处理（不外发）。")
            return _typing_failed_before_delivery(streamer, "打字层返回上游错误占位")
        had_tool_calls = False
        used_stream_fallback = False
        using_last_resort = False

    try:
        streamed_full = getattr(streamer, "stream_buffer", "") or ""

        if streamed_full or final_response:
            comparison_record = {
                "source": "tenshi_reply.stream_vs_final",
                "final_len": len(final_response or ""),
                "streamed_len": len(streamed_full or ""),
            }

            if streamed_full and final_response:
                _streamed_norm = streamed_full.strip()
                _final_norm = (final_response or "").strip()
                if (
                    _final_norm
                    and _final_norm in _streamed_norm
                    and _streamed_norm not in _final_norm
                ):
                    logger.info(
                        "Final response is a subset of streamed text (tool-round tail / model restatement). "
                        f"final_len={len(_final_norm)}, streamed_len={len(_streamed_norm)}"
                    )
                    comparison_record["relation"] = "final_subset_of_stream"
                elif len(final_response) < len(streamed_full) and _streamed_norm not in _final_norm:
                    logger.warning(
                        f"Final response shorter than streamed text. "
                        f"final_len={len(final_response)}, streamed_len={len(streamed_full)}"
                    )
                    comparison_record["relation"] = "final_shorter"
                elif len(final_response) > len(streamed_full) and (
                    final_response or ""
                ).strip() not in (streamed_full or ""):
                    logger.info(
                        f"Final response longer than streamed text. "
                        f"final_len={len(final_response)}, streamed_len={len(streamed_full)}"
                    )
                    comparison_record["relation"] = "final_longer"
                else:
                    comparison_record["relation"] = "consistent_or_prefix"
            elif streamed_full and not final_response:
                logger.warning(
                    f"Streaming produced content but final_response is empty. "
                    f"streamed_len={len(streamed_full)}"
                )
                comparison_record["relation"] = "only_streamed"
            elif final_response and not streamed_full:
                comparison_record["relation"] = "only_final"

            try:
                append_llm_trace(comparison_record)
            except Exception:
                pass
    except Exception as e:
        logger.error(
            f"Failed to compare streamed text with final response: {format_exception_inline(e)}"
        )

    logger.info("Response generated successfully (pre-postprocess).")

    choice_budget = None
    choice_guard: dict = {}
    choice_rewritten = False
    audit = None
    audited_body = None
    _choice_turn_id = str(unreplied_msgs[-1].get("msg_id") or int(time.time()))
    if SMOKE_MODE:
        _smoke_record["raw_final_response"] = final_response
    if _choice_flag("BUDGET_STAGE_ENABLED", True) and isinstance(final_response, str):
        try:
            if re.search(r"<\s*/?\s*(?:budget|reply)\s*>", final_response, re.I):
                _resp_wo_think, _pre_think = _extract_inline_thinking_tags(final_response)
                if _pre_think:
                    final_thinking = _append_model_thinking(final_thinking, _pre_think)
                    final_response = _resp_wo_think
            choice_budget, final_response = parse_choice_reply(final_response)

            def _choice_rewrite_call(prompt: str, _base=final_response) -> str:
                # 两段式：改写器必须用「打字」的上下文/系统/模型，而不是「心里」的，
                # 否则会拿到 inner cue + 内部协议，按心里阶段的口吻重写已发出的字。
                _rewrite_messages = _payload_for_typing if two_step else messages_payload
                payload = copy.deepcopy(list(_rewrite_messages or []))
                payload.append({"role": "assistant", "content": _base})
                payload.append({"role": "user", "content": prompt})
                _rewrite_provider = (
                    _provider_from_model_id(typing_model) if typing_model else last_success_provider
                )
                _rewrite_model = typing_model or last_success_model_id
                if gemini_only:
                    _rewrite_provider, _rewrite_model = "gemini", typing_model or model_chain[0]
                _rewritten = call_dialog_model_once(
                    provider=_rewrite_provider,
                    model_id=_rewrite_model,
                    system_prompt=typing_system_text if two_step else claude_system,
                    flat_system_prompt=flatten_claude_system(typing_system_text) if two_step else system_prompt,
                    messages_payload=payload,
                    filtered_claude_tools=filtered_claude_tools,
                )
                # 打字协议里带「（不回）」：改写器若照做，不能把静默标记当正文。
                if not _rewritten:
                    return ""
                _rewritten_text, _rewritten_no_send = reply_two_stage.parse_typed_with_stickers(
                    _rewritten
                )
                return "" if _rewritten_no_send else _rewritten_text

            choice_guard = apply_choice_guard(
                body=final_response,
                budget=choice_budget,
                user_query=full_query,
                call_evaluator=None,
                call_rewrite=_choice_rewrite_call,
            )
            if choice_guard.get("rewritten") and (choice_guard.get("text") or "").strip():
                final_response = choice_guard["text"]
                choice_rewritten = True
                logger.info(
                    f"[choice] 已按评估/文体意见重写 {choice_guard.get('rewrites')} 次"
                    f"（still_over={choice_guard.get('still_over')}）。"
                )
        except Exception as e:
            if isinstance(e, reply_two_stage.UnsafeResponseError):
                raise
            logger.warning(f"[choice] 选择层后处理异常，放行当前正文：{format_exception_inline(e)}")
    if not reply_no_send:
        reason = reply_two_stage.unsafe_response_reason(final_response)
        if reason:
            raise reply_two_stage.UnsafeResponseError(reason)
    if SMOKE_MODE:
        _smoke_record.update(
            {
                "provider": last_success_provider,
                "model_id": last_success_model_id,
                "nsfw": nsfw_detected,
                "budget": choice_budget,
                "choice_rewritten": choice_rewritten,
                "choice_rewrites": choice_guard.get("rewrites", 0),
                "choice_over": choice_guard.get("over", []),
                "choice_style": choice_guard.get("style", []),
                "choice_still_over": choice_guard.get("still_over", False),
                "evaluator_verdict": choice_guard.get("verdict"),
            }
        )

    nsfw_content_data = None
    telegram_final_text_override = None

    nsfw_pre_rewrite_response = None
    last_msg = unreplied_msgs[-1]

    if final_response and not reply_no_send:
        _st_norm = stickers.normalize_reply(final_response)
        if _st_norm != final_response and (_st_norm or "").strip():
            final_response = _st_norm

    if nsfw_detected and not reply_no_send and (final_response or "").strip():
        logger.info("Rewriting NSFW content for safe storage...")
        nsfw_original_bot_answer = final_response
        nsfw_pre_rewrite_response = nsfw_original_bot_answer

        _nsfw_body, _nsfw_sticker_slots = stickers.extract_for_rewrite(final_response)
        sfw_user_query, sfw_bot_answer = rewrite_nsfw_content(full_query, _nsfw_body)
        if _nsfw_sticker_slots:
            if not (_nsfw_body or "").strip():
                sfw_bot_answer = ""
            sfw_bot_answer = stickers.restore_after_rewrite(sfw_bot_answer, _nsfw_sticker_slots)

        nsfw_data_str = json.dumps(
            {
                "user_query": full_query,
                "bot_answer": nsfw_original_bot_answer,
                "model": tenshi_config.nsfw_rewrite_model(),
                "timestamp": current_time,
            },
            ensure_ascii=False,
        )

        nsfw_content_data = encrypt_content_wrapped(nsfw_data_str)

        final_response = sfw_bot_answer

        last_msg["user_query"] = sfw_user_query

    model_thinking_content = ""

    if final_thinking:
        model_thinking_content = final_thinking
        logger.debug("Used Adaptive Thinking content.")
    elif not had_tool_calls:
        cleaned_response, inline_thinking = _extract_inline_thinking_tags(final_response)
        if inline_thinking:
            model_thinking_content = inline_thinking
            final_response = cleaned_response
            logger.debug("Extracted <thinking> content.")

    if had_tool_calls:
        cleaned_response, inline_thinking = _extract_inline_thinking_tags(final_response)
        if inline_thinking:
            model_thinking_content = _append_model_thinking(model_thinking_content, inline_thinking)
            final_response = cleaned_response
            logger.debug("Appended post-tool <thinking> content to model_thinking.")

    final_response = _strip_leading_log_timestamp_prefix(final_response)

    if has_tool_call_markup(final_response):
        logger.warning("最终回复仍含工具调用标记，已在落库/外发前剥离（工具本轮未能执行）。")
        final_response = sanitize_model_text(final_response)

    final_response_cleaned = strip_choice_layer_markup((final_response or "").strip())
    final_response_cleaned, _dup_removed = dedupe_back_to_back_long_repeat(final_response_cleaned)
    if _dup_removed:
        logger.warning(
            "Removed back-to-back duplicate chunk from final response "
            f"(len_before={len((final_response or '').strip())}, len_after={len(final_response_cleaned)})."
        )

    def _clean_text_for_stream_gate(text: str) -> str:
        cleaned = text or ""
        cleaned, _ = _extract_inline_thinking_tags(cleaned)
        cleaned = _strip_leading_log_timestamp_prefix(cleaned)
        cleaned = (cleaned or "").strip()
        cleaned, _ = dedupe_back_to_back_long_repeat(cleaned)
        return (cleaned or "").strip()

    should_rewrite_final = False
    final_missing_stream_content = False
    final_shorter_and_incomplete = False

    streamed_superset_of_final = False
    try:
        streamed_full = (getattr(streamer, "stream_buffer", "") or "").strip()

        if stickers.has_marker(streamed_full):
            streamed_full = (stickers.normalize_reply(streamed_full) or "").strip()
        if nsfw_content_data and nsfw_pre_rewrite_response is not None:
            final_clean = _clean_text_for_stream_gate(nsfw_pre_rewrite_response)
        else:
            final_clean = (final_response_cleaned or "").strip()

        consistency = evaluate_stream_final_consistency(streamed_full, final_clean)
        streamed_superset_of_final = consistency["streamed_superset"]
        final_missing_stream_content = consistency["missing_stream_content"]
        if (not used_stream_fallback) and (not using_last_resort):
            final_shorter_and_incomplete = consistency["shorter_and_incomplete"]
        if streamed_superset_of_final:
            logger.info(
                "Final response is a subset of streamed text (tool-round tail / model restatement); "
                "keeping the longer streamed message and NOT marking the reply incomplete "
                f"(final_len={len(final_clean)}, streamed_len={len(streamed_full)})."
            )

        should_rewrite_final = (
            (not used_stream_fallback)
            and (not using_last_resort)
            and bool((final_clean or "").strip())
            and (not final_shorter_and_incomplete)
            and (not final_missing_stream_content)
            and (not streamed_superset_of_final)
        )
    except Exception:
        should_rewrite_final = False

    if choice_rewritten and (final_response_cleaned or "").strip():
        should_rewrite_final = True
        final_missing_stream_content = False
        final_shorter_and_incomplete = False
        streamed_superset_of_final = False

    reply_incomplete = bool(final_shorter_and_incomplete or final_missing_stream_content)

    if nsfw_content_data:
        try:
            decrypted_nsfw = decrypt_content_wrapped(nsfw_content_data)
            nsfw_obj = json.loads(decrypted_nsfw)
            nsfw_bot_answer = str(nsfw_obj.get("bot_answer", "")).strip()
            if nsfw_bot_answer:
                nsfw_bot_answer = _strip_leading_log_timestamp_prefix(nsfw_bot_answer)
                if nsfw_bot_answer.strip():
                    telegram_final_text_override = nsfw_bot_answer.strip()
                    telegram_final_text_override, _nsfw_dup = dedupe_back_to_back_long_repeat(
                        telegram_final_text_override
                    )
                    if _nsfw_dup:
                        logger.warning(
                            "Removed back-to-back duplicate from NSFW Telegram override text."
                        )
        except Exception as e:
            logger.warning(
                f"Failed to decode nsfw_content for Telegram final update: {format_exception_inline(e)}"
            )

    _reaction_text = strip_choice_layer_markup(
        telegram_final_text_override or final_response_cleaned or ""
    )
    reaction_emoji_for_turn = ""
    if SMOKE_MODE:
        try:
            _smoke_record["reaction"] = reactions.reaction_of_text(_reaction_text) or ""
        except Exception:
            pass
    try:
        _reaction_body, _reaction_emoji = reactions.parse(_reaction_text)
        reaction_emoji_for_turn = _reaction_emoji or ""
    except Exception as e:
        logger.warning(f"[reaction] 解析反应标记失败（当没按）：{format_exception_inline(e)}")
        _reaction_body, _reaction_emoji = _reaction_text, None
    audit = None
    if not reply_no_send:
        streamed_outgoing = (getattr(streamer, "stream_buffer", "") or "").strip()
        if should_rewrite_final:
            outgoing_candidate = telegram_final_text_override or final_response_cleaned
        else:
            outgoing_candidate = (
                streamed_outgoing or telegram_final_text_override or final_response_cleaned
            )
        audited_body = reactions.strip_markers(outgoing_candidate or "")
        reason = reply_two_stage.unsafe_response_reason(audited_body)
        if reason:
            raise reply_two_stage.UnsafeResponseError(reason)
        audit = review_outgoing_reply(
            user_query=full_query,
            budget=choice_budget,
            reply_text=audited_body,
            gemini_models=model_chain if gemini_only else None,
        )
        if audit.get("unsafe") is not False:
            raise reply_two_stage.UnsafeResponseError(str(audit.get("reason") or "review_rejected"))
        choice_guard["verdict"] = audit
        audit_over, audit_style = _verdict_issues(audit)
        choice_guard["over"] = list(dict.fromkeys(choice_guard.get("over", []) + audit_over))
        choice_guard["style"] = list(dict.fromkeys(choice_guard.get("style", []) + audit_style))
        if _choice_flag("BUDGET_STAGE_ENABLED", True):
            record_choice_ledger(choice_budget, _choice_turn_id, choice_guard)
        if SMOKE_MODE:
            _smoke_record["evaluator_verdict"] = audit
            _smoke_record["safety_reviewed"] = True
    if _reaction_emoji and not reply_no_send and not SMOKE_MODE:
        if not _reaction_body.strip():
            logger.info(f"[reaction] 这一轮只按表情（{_reaction_emoji}），一个字不发。")
        try:
            reactions.send(
                token=TELEGRAM_TOKEN,
                chat_id=chat_id_to_use,
                message_id=(unreplied_msgs[-1].get("msg_id") if unreplied_msgs else None),
                emoji=_reaction_emoji,
            )
        except Exception as e:
            logger.warning(
                f"[reaction] 按表情异常（忽略，不影响正文）：{format_exception_inline(e)}"
            )

    if reply_no_send:
        logger.info("天子这次不回（打字那一步输出「不回」）。")
        try:
            streamer.delete_message()
        except Exception:
            pass
        should_rewrite_final = False
    elif should_rewrite_final:
        try:
            streamer.finalize_with_text(
                strip_choice_layer_markup(telegram_final_text_override or final_response_cleaned)
            )
        except Exception:
            pass
    else:
        try:
            streamer.finalize_with_text(None)
        except Exception:
            pass

    final_response_for_persistence = final_response_cleaned
    skip_stream_merge_for_nsfw = bool(nsfw_content_data) and not reply_incomplete
    if not should_rewrite_final and not skip_stream_merge_for_nsfw and not reply_no_send:
        try:
            streamed_raw = (getattr(streamer, "stream_buffer", "") or "").strip()

            streamed_for_persistence = sanitize_model_text(strip_choice_layer_markup(streamed_raw))
            if streamed_raw != streamed_for_persistence:
                logger.warning(
                    "Persisted stream text contained tool-call markup; stripped before merge "
                    f"(raw_len={len(streamed_raw)}, clean_len={len(streamed_for_persistence)})."
                )
            final_for_persistence = (final_response_cleaned or "").strip()
            if streamed_for_persistence:
                if not final_for_persistence:
                    final_response_for_persistence = streamed_for_persistence
                elif streamed_for_persistence not in final_for_persistence:
                    if final_for_persistence in streamed_for_persistence:
                        final_response_for_persistence = streamed_for_persistence
                    else:
                        final_response_for_persistence = (
                            f"{streamed_for_persistence}\n\n{final_for_persistence}"
                        )
                    logger.info(
                        "Merged streamed content into persisted final response "
                        f"(streamed_len={len(streamed_for_persistence)}, final_len={len(final_for_persistence)})."
                    )
        except Exception as e:
            logger.warning(
                f"Failed to merge streamed content into final persistence text: {format_exception_inline(e)}"
            )
    elif skip_stream_merge_for_nsfw:
        logger.info(
            "Skipping stream→SFW persistence merge after successful NSFW rewrite "
            f"(sfw_len={len((final_response_cleaned or '').strip())})."
        )

    final_response_for_persistence, _persist_dup = dedupe_back_to_back_long_repeat(
        final_response_for_persistence
    )
    if _persist_dup:
        logger.warning(
            "Removed back-to-back duplicate chunk from persisted final response "
            f"(len_after={len(final_response_for_persistence)})."
        )

    if reply_incomplete and (final_response_for_persistence or "").strip():
        final_response_for_persistence = mark_reply_incomplete(final_response_for_persistence)
        logger.warning("Reply marked incomplete before persistence.")

    normalized_br = normalize_bot_answer_for_persistence(final_response_for_persistence)
    if normalized_br != final_response_for_persistence:
        final_response_for_persistence = normalized_br
        logger.info("Normalized <br> split markers before persistence (kept, not stripped).")

    final_response = final_response_for_persistence

    thinking_data = {
        "intent": intent,
        "intent_sources": intent_sources,
        "search_keywords": search_keywords,
        "timestamp": current_time,
        "retrieved_memories": retrieved_memory[:4096] + "..."
        if len(retrieved_memory) > 4096
        else retrieved_memory,
        "retrieved_shared_experiences": retrieved_shared_experience[:4096] + "..."
        if len(retrieved_shared_experience) > 4096
        else retrieved_shared_experience,
        "retrieved_chat_memory": retrieved_chat_memory[:4096] + "..."
        if len(retrieved_chat_memory) > 4096
        else retrieved_chat_memory,
        "retrieved_history": retrieved_history[:4096] + "..."
        if len(retrieved_history) > 4096
        else retrieved_history,
        "web_search_result": retrieved_web_info[:4096] + "..."
        if len(retrieved_web_info) > 4096
        else retrieved_web_info,
        "model_thinking": model_thinking_content,
        "image_analysis": image_context,
        "inner": "" if private_cfg else inner_text,
        "typing_model": typing_model,
        "no_send": bool(reply_no_send),
        "nsfw_routing": bool(nsfw_routed),
        "nsfw_chain": bool(nsfw_detected),
        "nsfw_topic_phase": nsfw_topic_phase,
        "reaction": reaction_emoji_for_turn,
    }
    thinking_data = prune_empty_fields(thinking_data)

    last_msg = unreplied_msgs[-1]

    final_response = strip_choice_layer_markup(final_response or "")
    final_response_cleaned = (
        strip_choice_layer_markup(final_response_cleaned or "") or final_response
    )
    last_msg["bot_answer"] = persisted_bot_answer_for_turn(final_response, reply_no_send)
    last_msg.pop("bot_decision", None)
    if reply_no_send:
        last_msg["no_send"] = True
    if reply_incomplete:
        last_msg["reply_incomplete"] = True
    if thinking_data:
        last_msg["bot_thinking"] = thinking_data
    if nsfw_content_data:
        last_msg["nsfw_content"] = nsfw_content_data
    last_msg["nsfw_routing"] = bool(nsfw_routed)
    last_msg["nsfw_chain"] = bool(nsfw_detected)
    last_msg["nsfw_topic_phase"] = nsfw_topic_phase

    choice_extra: dict = {}
    try:
        if isinstance(choice_budget, dict):
            choice_extra["budget_json"] = strip_br_markup(
                json.dumps(choice_budget, ensure_ascii=False)
            )
        if isinstance(choice_guard.get("verdict"), dict):
            choice_extra["evaluator_verdict"] = strip_br_markup(
                json.dumps(choice_guard["verdict"], ensure_ascii=False)
            )
    except Exception as e:
        logger.warning(
            f"[choice] 序列化 budget/verdict 失败（不落这两个键）：{format_exception_inline(e)}"
        )
        choice_extra = {}
    last_msg.update(choice_extra)
    if SMOKE_MODE:
        _smoke_record.update(
            {
                "msg_id": last_msg.get("msg_id"),
                "bot_answer": final_response,
                "budget_json": choice_extra.get("budget_json"),
                "evaluator_verdict_json": choice_extra.get("evaluator_verdict"),
                "reply_incomplete": reply_incomplete,
            }
        )

    logger.info("Acquiring lock to save response...")
    with FileLock(LOCK_FILE, timeout=30):
        if os.path.exists(LOG_PATH):
            with open(LOG_PATH, "r", encoding="utf-8") as f:
                current_data = json.load(f)
        else:
            current_data = []

        target_conv_id = target_conv.get("conversation_id")
        current_target_conv = None
        for c in current_data:
            if c.get("conversation_id") == target_conv_id:
                current_target_conv = c
                break

        if current_target_conv:
            unreplied_ids = [m["msg_id"] for m in unreplied_msgs]
            last_msg_id = unreplied_msgs[-1]["msg_id"]

            for msg in current_target_conv.get("chat_history", []):
                if msg["msg_id"] in unreplied_ids:
                    msg["replied_flag"] = True
                    if msg["msg_id"] == last_msg_id:
                        msg["bot_answer"] = persisted_bot_answer_for_turn(
                            final_response, reply_no_send
                        )
                        msg["delivery_status"] = (
                            "no_send"
                            if reply_no_send
                            else getattr(streamer, "delivery_status", "delivery_unknown")
                        )
                        msg.pop("bot_decision", None)
                        if reply_no_send:
                            msg["no_send"] = True
                        if reply_incomplete:
                            msg["reply_incomplete"] = True
                        if thinking_data:
                            msg["bot_thinking"] = thinking_data
                        if streamer.message_id and not reply_no_send:
                            msg["bot_message_id"] = streamer.message_id
                        if choice_extra:
                            msg.update(choice_extra)
                        if nsfw_content_data:
                            msg["nsfw_content"] = nsfw_content_data

                            msg["user_query"] = last_msg["user_query"]
                        msg["nsfw_routing"] = bool(nsfw_routed)
                        msg["nsfw_chain"] = bool(nsfw_detected)
                        msg["nsfw_topic_phase"] = nsfw_topic_phase
                    cleaned = prune_empty_fields(msg)
                    msg.clear()
                    msg.update(cleaned)

        current_data, _ = ensure_tenshi_log_newest_first(current_data)
        with open(LOG_PATH, "w", encoding="utf-8") as f:
            json.dump(current_data, f, ensure_ascii=False, indent=2)

    logger.info("Saved to tenshi_log.json")
    if gemini_only:
        return
    _persist_context_compression_future(
        (_partial_save_ctx or {}).get("compression_future"),
        target_conv,
    )

    try:
        _summary_history = (current_target_conv or target_conv or {}).get("chat_history", [])
        if not reply_deadline_exceeded():
            refresh_temp_summary(_summary_history)
        else:
            logger.warning("[choice] 整轮预算已用尽，本轮跳过临时摘要更新（保留旧摘要）。")
    except Exception as e:
        logger.warning(f"[choice] 临时摘要维护异常（保留旧摘要）：{format_exception_inline(e)}")


if __name__ == "__main__":
    try:
        outcome = main()
        if outcome == REPLY_PREDELIVERY_FAILURE_EXIT:
            _write_smoke_output(error="Typing failed before delivery")
            sys.exit(outcome)
        _write_smoke_output()
    except Exception as e:
        logger.critical(f"CRITICAL ERROR: {format_exception_inline(e)}", exc_info=True)
        _emergency_save_partial_reply()
        _write_smoke_output(error=format_exception_inline(e))
        sys.exit(1)
