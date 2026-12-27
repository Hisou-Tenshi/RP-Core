# SPDX-License-Identifier: AGPL-3.0-only
"""NSFW 话题淡出隔离状态机。

状态流转（每个真实回复回合调用一次 ``resolve_turn``）：

* 前置路由判定 NSFW                 -> NSFW 链路（``nsfw``）
* 上一轮处于 NSFW 话题、本轮判定 SFW -> 仍走完整 NSFW 链路（``nsfw_fade_isolation``）
* 连续第二次判定 SFW                 -> 恢复 SFW 主链（``sfw_main``）
* 隔离期间再次判定 NSFW              -> 回到 ``nsfw``，连续 SFW 计数清零

感知层只读 ``load_state``，绝不调用 ``resolve_turn`` / ``save_state``，因此感知层
触发不会推进或改变淡出进度。
"""

from __future__ import annotations

import json
import logging
import os
from datetime import datetime, timedelta, timezone

import tenshi_config
from error_text import format_exception_inline
from tenshi_utils import FileLock, ensure_tenshi_log_newest_first

logger = logging.getLogger(__name__)

PHASE_NSFW = "nsfw"
PHASE_ISOLATION = "nsfw_fade_isolation"
PHASE_SFW = "sfw_main"

# 连续两次 SFW 判定才结束 NSFW 话题（含第一次隔离带回合）。
SFW_CONFIRM_TURNS = 2


def state_file_path() -> str:
    """NSFW 话题状态文件路径（可在测试里 monkeypatch tenshi_config 覆盖）。"""
    return getattr(
        tenshi_config,
        "NSFW_TOPIC_STATE_FILE_PATH",
        os.path.join(tenshi_config.PROJECT_ROOT, "data", "nsfw_topic_state.json"),
    )


def _default_state() -> dict:
    return {
        "nsfw_active": False,
        "consecutive_sfw": 0,
        "phase": PHASE_SFW,
        "last_routed_nsfw": False,
        "last_effective_nsfw": False,
        "last_turn_id": "",
        "updated_at": "",
    }


def _normalize_state(raw) -> dict | None:
    if not isinstance(raw, dict):
        return None
    active = bool(raw.get("nsfw_active", raw.get("active", False)))
    try:
        streak = int(raw.get("consecutive_sfw", raw.get("sfw_streak", 0)) or 0)
    except (TypeError, ValueError):
        streak = 0
    if not active:
        streak = 0
    else:
        streak = 1 if streak >= 1 else 0
    phase = str(raw.get("phase") or "").strip()
    if phase not in (PHASE_NSFW, PHASE_ISOLATION, PHASE_SFW):
        if not active:
            phase = PHASE_SFW
        elif streak >= 1:
            phase = PHASE_ISOLATION
        else:
            phase = PHASE_NSFW
    state = _default_state()
    state.update(
        {
            "nsfw_active": active,
            "consecutive_sfw": streak,
            "phase": phase,
            "last_routed_nsfw": bool(raw.get("last_routed_nsfw", False)),
            "last_effective_nsfw": bool(raw.get("last_effective_nsfw", active)),
            "last_turn_id": str(raw.get("last_turn_id") or ""),
            "updated_at": str(raw.get("updated_at") or ""),
        }
    )
    return state


def transition(state: dict | None, routed_nsfw: bool) -> dict:
    """纯状态转移：根据上一状态与本轮前置路由判定，返回新状态。

    返回字段包含 ``nsfw_active`` / ``consecutive_sfw`` / ``phase`` /
    ``last_effective_nsfw``；调用方可直接用 ``last_effective_nsfw`` 决定是否走
    NSFW 链路。
    """
    base = _normalize_state(state) or _default_state()
    routed = bool(routed_nsfw)
    active = bool(base.get("nsfw_active"))
    streak = int(base.get("consecutive_sfw") or 0)

    if routed:
        new_active = True
        new_streak = 0
        phase = PHASE_NSFW
        effective = True
    elif active:
        new_streak = streak + 1
        if new_streak >= SFW_CONFIRM_TURNS:
            new_active = False
            new_streak = 0
            phase = PHASE_SFW
            effective = False
        else:
            new_active = True
            phase = PHASE_ISOLATION
            effective = True
    else:
        new_active = False
        new_streak = 0
        phase = PHASE_SFW
        effective = False

    updated = dict(base)
    updated.update(
        {
            "nsfw_active": new_active,
            "consecutive_sfw": new_streak,
            "phase": phase,
            "last_routed_nsfw": routed,
            "last_effective_nsfw": effective,
        }
    )
    return updated


def _read_state_file() -> dict | None:
    try:
        path = state_file_path()
        if not os.path.exists(path):
            return None
        with open(path, "r", encoding="utf-8") as f:
            raw = json.load(f)
        state = _normalize_state(raw)
        if state is None:
            return None
        # 只有显式带状态字段的文件才视为有效，避免空 JSON 覆盖日志回推。
        if isinstance(raw, dict) and not any(
            key in raw for key in ("nsfw_active", "active", "consecutive_sfw", "sfw_streak", "phase")
        ):
            return None
        return state
    except Exception as e:
        logger.warning(f"读取 NSFW 话题状态文件失败：{format_exception_inline(e)}")
        return None


def _derive_state_from_log() -> dict | None:
    """状态文件缺失时，从对话日志里记录的路由/链路字段只读回推。"""
    try:
        log_path = getattr(tenshi_config, "LOG_FILE_PATH", "")
        if not log_path or not os.path.exists(log_path):
            return None
        with open(log_path, "r", encoding="utf-8") as f:
            data = json.load(f)
        data, _ = ensure_tenshi_log_newest_first(data)
        if not isinstance(data, list) or not data:
            return None
        history = data[0].get("chat_history", [])
        if not isinstance(history, list) or not history:
            return None
        # chat_history 为新 -> 旧，回放时按时间正序。
        chronological = list(reversed(history))
        state = _default_state()
        seen_any = False
        for msg in chronological:
            if not isinstance(msg, dict) or msg.get("perception_event"):
                continue
            if "nsfw_routing" in msg:
                state = transition(state, bool(msg.get("nsfw_routing")))
                seen_any = True
            elif "nsfw_chain" in msg:
                effective = bool(msg.get("nsfw_chain"))
                state = transition(state, effective)
                seen_any = True
            elif msg.get("nsfw_content"):
                state = transition(state, True)
                seen_any = True
        return state if seen_any else None
    except Exception as e:
        logger.debug(f"从对话日志回推 NSFW 话题状态失败：{format_exception_inline(e)}")
        return None


def load_state(*, allow_log_fallback: bool = True) -> dict:
    """只读加载当前 NSFW 话题状态；不修改任何文件。"""
    state = _read_state_file()
    if state is not None:
        return state
    if allow_log_fallback:
        derived = _derive_state_from_log()
        if derived is not None:
            return derived
    return _default_state()


def save_state(state: dict) -> bool:
    """持久化状态（仅回复引擎调用；感知层不得调用）。"""
    normalized = _normalize_state(state) or _default_state()
    bj = timezone(timedelta(hours=int(getattr(tenshi_config, "TIMEZONE_OFFSET", 8) or 8)))
    normalized["updated_at"] = datetime.now(bj).strftime("%Y-%m-%d %H:%M:%S")
    try:
        path = state_file_path()
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with FileLock(path, timeout=15):
            with open(path, "w", encoding="utf-8") as f:
                json.dump(normalized, f, ensure_ascii=False, indent=2)
        return True
    except Exception as e:
        logger.error(f"写入 NSFW 话题状态文件失败：{format_exception_inline(e)}")
        return False


def resolve_turn(*, routed_nsfw: bool, turn_id: str = "", persist: bool = True) -> dict:
    """结算一个真实回复回合的路由状态，返回含 ``effective_nsfw`` 的结果。

    ``turn_id`` 用于同一回合的审查重试幂等：同一个 msg_id 重复进入时不会再次推进
    淡出计数，而是复用上一结果。
    """
    current = load_state(allow_log_fallback=True)
    tid = str(turn_id or "")
    if tid and current.get("last_turn_id") == tid:
        result = dict(current)
        result["effective_nsfw"] = bool(
            current.get("last_effective_nsfw", current.get("nsfw_active", False))
        )
        result["reused"] = True
        return result

    updated = transition(current, routed_nsfw)
    if tid:
        updated["last_turn_id"] = tid
    if persist:
        save_state(updated)
    result = dict(updated)
    result["effective_nsfw"] = bool(updated.get("last_effective_nsfw", updated.get("nsfw_active", False)))
    result["reused"] = False
    return result


def is_nsfw_chain_active(state: dict | None = None) -> bool:
    """当前是否仍处于 NSFW 链路覆盖期（含淡出隔离带）。只读。"""
    current = state if isinstance(state, dict) else load_state()
    return bool(current.get("nsfw_active"))
