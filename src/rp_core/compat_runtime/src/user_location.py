# SPDX-License-Identifier: AGPL-3.0-only



from __future__ import annotations

import copy
import json
import logging
from datetime import datetime, timedelta, timezone
from typing import Any

import tenshi_config
from kb_storage import _write_json_atomic, load_kb_core
from weather_utils import _maybe_override_timezone_from_latlon, reverse_geocode_label

logger = logging.getLogger("TenshiUserLocation")


KB_TOP_LEVEL_KEY = "user_location"

DEFAULT_LAT = float(getattr(tenshi_config, "WEATHER_DEFAULT_LAT", 0.0))
DEFAULT_LON = float(getattr(tenshi_config, "WEATHER_DEFAULT_LON", 0.0))
DEFAULT_PLACE_LABEL = getattr(tenshi_config, "WEATHER_DEFAULT_PLACE_LABEL", "未设置默认位置")


def _local_tz():
    return timezone(timedelta(hours=tenshi_config.TIMEZONE_OFFSET))


def _now_local() -> datetime:
    return datetime.now(_local_tz())


def strip_user_location_from_kb(kb_data: dict[str, Any] | None) -> dict[str, Any]:
    """供 LLM 总结/合并使用的 KB 视图：去掉顶层 user_location，避免模型改写定位。"""
    if not isinstance(kb_data, dict):
        return {}
    out = copy.deepcopy(kb_data)
    out.pop(KB_TOP_LEVEL_KEY, None)
    return out


def load_user_location() -> dict[str, Any] | None:
    """从 knowledge_base.json 读取 user_location 对象。"""
    kb = load_kb_core()
    loc = kb.get(KB_TOP_LEVEL_KEY)
    if not isinstance(loc, dict):
        return None
    try:
        lat = float(loc["latitude"])
        lon = float(loc["longitude"])
        recorded_at = int(loc["recorded_at"])
    except (KeyError, TypeError, ValueError):
        return None
    place_name = loc.get("place_name")
    if not isinstance(place_name, str) or not place_name.strip():
        place_name = f"{lat:.4f},{lon:.4f}"
    return {
        "latitude": lat,
        "longitude": lon,
        "place_name": place_name.strip(),
        "recorded_at": recorded_at,
    }


def parse_telegram_location_payload(location_data) -> tuple[float, float] | None:
    """解析 Telegram / webhook 传入的 location JSON，返回 (lat, lon)。"""
    if not location_data:
        return None
    try:
        if isinstance(location_data, str):
            ld = json.loads(location_data)
        else:
            ld = location_data
    except (json.JSONDecodeError, TypeError):
        return None
    if not isinstance(ld, dict):
        return None
    lat = ld.get("latitude")
    lon = ld.get("longitude")
    if lat is None or lon is None:
        return None
    try:
        return float(lat), float(lon)
    except (TypeError, ValueError):
        return None


def save_user_location_from_coords(
    latitude: float,
    longitude: float,
    timestamp: int | None = None,
) -> dict[str, Any] | None:
    """逆地理后写入 knowledge_base.json 的 user_location。"""
    ts = int(timestamp or _now_local().timestamp())
    place_name = reverse_geocode_label(latitude, longitude) or f"{latitude:.4f},{longitude:.4f}"
    _maybe_override_timezone_from_latlon(latitude, longitude)

    record = {
        "latitude": latitude,
        "longitude": longitude,
        "place_name": place_name,
        "recorded_at": ts,
    }

    kb = load_kb_core()
    kb[KB_TOP_LEVEL_KEY] = record
    if not _write_json_atomic(tenshi_config.KB_FILE_PATH, kb):
        logger.error("写入 knowledge_base.json user_location 失败。")
        return None
    logger.info("已更新 KB %s：%s", KB_TOP_LEVEL_KEY, place_name)
    return record


def format_location_age(recorded_at: int | float | None, now: datetime | None = None) -> str:
    """把定位记录时间转成自然语言相对时长：几小时/天/周/月/年前。"""
    if recorded_at is None:
        return ""
    try:
        recorded_ts = float(recorded_at)
    except (TypeError, ValueError):
        return ""
    if recorded_ts <= 0:
        return ""
    moment = now or _now_local()
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=_local_tz())
    delta_seconds = moment.timestamp() - recorded_ts
    if delta_seconds < 60:
        return "刚刚"
    if delta_seconds < 3600:
        return "不到 1 小时前"
    hours = int(delta_seconds // 3600)
    if hours < 24:
        return f"{hours} 小时前"
    days = int(delta_seconds // 86400)
    if days < 7:
        return f"{days} 天前"
    if days < 30:
        return f"{days // 7} 周前"
    if days < 365:
        return f"{days // 30} 个月前"
    return f"{days // 365} 年前"


def location_age_text(loc: dict[str, Any] | None, now: datetime | None = None) -> str:
    if not isinstance(loc, dict):
        return ""
    return format_location_age(loc.get("recorded_at"), now=now)


def format_location_for_injection(loc: dict[str, Any] | None, now: datetime | None = None) -> str:
    """注入行踪/天气时使用的定位文案：地名 + 上次定位更新时间。"""
    if not isinstance(loc, dict):
        return "（未提供）"
    place_name = str(loc.get("place_name") or "").strip()
    if not place_name:
        try:
            place_name = f"{float(loc['latitude']):.4f},{float(loc['longitude']):.4f}"
        except (KeyError, TypeError, ValueError):
            place_name = "（未提供）"
    age = location_age_text(loc, now=now)
    if age:
        return f"{place_name}（定位更新于 {age}）"
    return place_name


def is_weather_location_active(loc: dict[str, Any], now: datetime | None = None) -> bool:
    """兼容旧调用：有可解析的定位记录即持续有效，不再按天数强制失效。"""
    if not isinstance(loc, dict):
        return False
    try:
        float(loc["latitude"])
        float(loc["longitude"])
        int(loc["recorded_at"])
    except (KeyError, TypeError, ValueError):
        return False
    return True


def is_dialogue_location_active(loc: dict[str, Any], now: datetime | None = None) -> bool:
    """兼容旧调用：有可解析的定位记录即持续有效，不再按次日凌晨隐藏。"""
    return is_weather_location_active(loc, now=now)


def resolve_for_weather() -> tuple[float, float, str]:
    """天气观测点：有 KB 定位记录就持续使用（不强制失效），从未记录时才回退默认位置。"""
    loc = load_user_location()
    if loc:
        label = loc.get("place_name") or DEFAULT_PLACE_LABEL
        return float(loc["latitude"]), float(loc["longitude"]), label
    return float(DEFAULT_LAT), float(DEFAULT_LON), DEFAULT_PLACE_LABEL


def resolve_for_dialogue() -> str:
    """对话/感知层行踪文案：有记录就返回地名并标注定位更新距今多久，否则（未提供）。"""
    loc = load_user_location()
    if loc:
        return format_location_for_injection(loc)
    return "（未提供）"


def strip_user_location_in_place(kb_data: dict[str, Any] | None) -> None:
    """从内存中的 KB 对象移除顶层 user_location（LLM 产出清洗）。"""
    if isinstance(kb_data, dict):
        kb_data.pop(KB_TOP_LEVEL_KEY, None)


def preserve_user_location_in_kb(kb_data: dict[str, Any]) -> dict[str, Any]:
    """log_update 写 KB 前：去掉 LLM 可能写入的 user_location，再恢复磁盘上的真实定位。"""
    strip_user_location_in_place(kb_data)
    prev = load_kb_core().get(KB_TOP_LEVEL_KEY)
    if isinstance(prev, dict) and prev.get("recorded_at") is not None:
        kb_data[KB_TOP_LEVEL_KEY] = copy.deepcopy(prev)
    else:
        kb_data.pop(KB_TOP_LEVEL_KEY, None)
    return kb_data
