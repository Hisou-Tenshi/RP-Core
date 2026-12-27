# SPDX-License-Identifier: AGPL-3.0-only
import json
import logging
import math
import os
import re
import sys
import time
from datetime import datetime, timedelta, timezone

import requests

_SRC_DIR = os.path.dirname(os.path.abspath(__file__))
if _SRC_DIR not in sys.path:
    sys.path.insert(0, _SRC_DIR)

import qweather
import tenshi_config
from error_text import format_exception_inline

OWM_API_KEY = tenshi_config.OWM_API_KEY
AMAP_API_KEY = getattr(tenshi_config, "AMAP_API_KEY", None) or ""
TZ_OFFSET = tenshi_config.TIMEZONE_OFFSET
DEFAULT_LAT = getattr(tenshi_config, "WEATHER_DEFAULT_LAT", 0.0)
DEFAULT_LON = getattr(tenshi_config, "WEATHER_DEFAULT_LON", 0.0)
DEFAULT_PLACE_LABEL = getattr(tenshi_config, "WEATHER_DEFAULT_PLACE_LABEL", "未设置默认位置")
WEATHER_SNAPSHOT_SCHEMA_VERSION = 1
DEFAULT_WEATHER_SNAPSHOT_MAX_AGE_SECONDS = 3 * 3600

logger = logging.getLogger("TenshiWeather")


class WeatherNotConfigured(RuntimeError):
    """No weather provider credentials are configured for the resolved location."""


_LAT_LON_LINE_RE = re.compile(
    r"Lat:\s*([+-]?\d+\.?\d*)\s*,\s*Lon:\s*([+-]?\d+\.?\d*)",
    re.IGNORECASE,
)
_PAIR_RE = re.compile(
    r"([+-]?\d+\.?\d*)\s*[,，]\s*([+-]?\d+\.?\d*)",
)


def parse_lat_lon_from_text(text: str | None) -> tuple[float | None, float | None]:
    """
    从 Telegram 日志里常见的 location 字符串解析经纬度。
    支持：「Lat: x, Lon: y」、逗号分隔的两数字、以及含 latitude/longitude 的片段。
    """
    if not isinstance(text, str) or not text.strip():
        return None, None
    s = text.strip()
    if "（未提供）" in s or s == "（未提供）":
        return None, None

    m = _LAT_LON_LINE_RE.search(s)
    if m:
        try:
            return float(m.group(1)), float(m.group(2))
        except ValueError:
            pass

    for m in _PAIR_RE.finditer(s):
        try:
            a, b = float(m.group(1)), float(m.group(2))
        except ValueError:
            continue
        if 3 <= abs(a) <= 54 and 70 <= abs(b) <= 180:
            return a, b
        if 3 <= abs(b) <= 54 and 70 <= abs(a) <= 180:
            return b, a

    return None, None


def _is_mainland_china(lat: float, lon: float) -> bool:
    """粗略判断是否位于「中国大陆」范围（排除台港澳；东西/南北端点按国境收紧）。"""
    if lat < 17.5 or lat > 53.6 or lon < 73.4 or lon > 134.8:
        return False
    if 21.7 <= lat <= 25.6 and 119.2 <= lon <= 122.1:
        return False
    if 22.0 <= lat <= 22.65 and 113.7 <= lon <= 114.55:
        return False
    if 22.0 <= lat <= 22.35 and 113.45 <= lon <= 113.68:
        return False
    return True


def _maybe_override_timezone_from_latlon(lat: float, lon: float) -> None:
    """
    项目内所有时间统一为北京时间（UTC+8），不再根据定位漂移。

    历史上这里会「中国大陆 → +8，其他地区保持原配置（日本 +9）」；现在无论
    Telegram 定位落在哪个国家，都固定写回 8，保证运行时/落库时间口径唯一。
    函数名与签名保留，避免改动调用方。
    """
    try:
        new_offset = 8
        if not isinstance(new_offset, int):
            new_offset = int(new_offset)
    except Exception:
        return

    try:
        if hasattr(tenshi_config, "TIMEZONE_OFFSET") and tenshi_config.TIMEZONE_OFFSET != new_offset:
            tenshi_config.TIMEZONE_OFFSET = new_offset

        if hasattr(tenshi_config, "_default_tz_label"):
            label = os.getenv("TIMEZONE_LABEL") or tenshi_config._default_tz_label(new_offset)
            setattr(tenshi_config, "TIMEZONE_LABEL", label)
    except Exception:

        return


def reverse_geocode_amap(lon: float, lat: float) -> str | None:
    """高德逆地理；location 参数为「经度,纬度」。"""
    key = (AMAP_API_KEY or "").strip()
    if not key:
        return None
    try:
        url = "https://restapi.amap.com/v3/geocode/regeo"
        resp = requests.get(
            url,
            params={
                "key": key,
                "location": f"{lon:.6f},{lat:.6f}",
                "extensions": "base",
            },
            timeout=6,
        )
        if resp.status_code != 200:
            return None
        data = resp.json()
        if str(data.get("status")) != "1":
            return None
        regeo = data.get("regeocode") or {}
        addr = (regeo.get("formatted_address") or "").strip()
        return addr or None
    except Exception as e:
        logger.debug(f"Amap regeo failed: {format_exception_inline(e)}")
        return None


def reverse_geocode_geopy(lat: float, lon: float) -> str | None:
    try:
        from geopy.geocoders import Nominatim

        geolocator = Nominatim(user_agent="tenshi_perception_weather/1.0")
        loc = geolocator.reverse(f"{lat}, {lon}", language="zh", timeout=8)
        if not loc:
            return None
        return (loc.address or "").strip() or None
    except Exception as e:
        logger.debug(f"Geopy reverse failed: {format_exception_inline(e)}")
        return None


def reverse_geocode_label(lat: float, lon: float) -> str | None:
    """中国大陆优先高德，否则 Nominatim。"""
    if _is_mainland_china(lat, lon):
        label = reverse_geocode_amap(lon, lat)
        if label:
            return label
    return reverse_geocode_geopy(lat, lon)


def resolve_location_for_perception(user_id: str | int | None = None):
    """
    从 knowledge_base.json 的 user_location 解析观测点与行踪文案。
    返回 (lat, lon, place_label, location_line)。
    user_id 保留以兼容旧调用方，已不再使用。
    """
    from user_location import resolve_for_dialogue, resolve_for_weather

    lat, lon, place_label = resolve_for_weather()
    location_line = resolve_for_dialogue()
    return lat, lon, place_label, location_line


def _local_tz():
    return timezone(timedelta(hours=TZ_OFFSET))


def weather_snapshot_path() -> str:
    """私密仓库中的自然语言天气快照路径（data/weather_context.json）。"""
    configured = getattr(tenshi_config, "WEATHER_SNAPSHOT_FILE_PATH", "")
    if isinstance(configured, str) and configured.strip():
        return configured
    return os.path.join(os.path.dirname(tenshi_config.KB_FILE_PATH), "weather_context.json")


def _snapshot_max_age_seconds() -> int:
    raw = (os.getenv("WEATHER_SNAPSHOT_MAX_AGE_SECONDS") or "").strip()
    try:
        value = int(float(raw))
    except ValueError:
        return DEFAULT_WEATHER_SNAPSHOT_MAX_AGE_SECONDS
    return value if value > 0 else DEFAULT_WEATHER_SNAPSHOT_MAX_AGE_SECONDS


def load_weather_snapshot() -> dict | None:
    path = weather_snapshot_path()
    try:
        with open(path, encoding="utf-8") as handle:
            data = json.load(handle)
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict) or data.get("schema_version") != WEATHER_SNAPSHOT_SCHEMA_VERSION:
        return None
    if data.get("provider") not in ("qweather", "openweather"):
        return None
    location = data.get("location")
    report = data.get("report")
    if not isinstance(location, dict) or not isinstance(report, str) or not report.strip():
        return None
    try:
        float(location["latitude"])
        float(location["longitude"])
        int(data["generated_at"])
    except (KeyError, TypeError, ValueError):
        return None
    return data


def save_weather_snapshot(snapshot: dict) -> bool:
    path = weather_snapshot_path()
    temporary = path + ".tmp"
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(temporary, "w", encoding="utf-8") as handle:
            json.dump(snapshot, handle, ensure_ascii=False, indent=2)
            handle.write("\n")
        os.replace(temporary, path)
        return True
    except OSError as error:
        logger.error("写入天气快照失败：%s", format_exception_inline(error))
        try:
            if os.path.exists(temporary):
                os.remove(temporary)
        except OSError:
            pass
        return False


def snapshot_is_usable(
    snapshot: dict | None,
    lat: float,
    lon: float,
    provider: str,
    now: float | None = None,
) -> bool:
    if not isinstance(snapshot, dict) or snapshot.get("provider") != provider:
        return False
    now_ts = float(time.time() if now is None else now)
    try:
        generated_at = float(snapshot.get("generated_at") or 0)
        location = snapshot.get("location") or {}
        snap_lat = float(location.get("latitude"))
        snap_lon = float(location.get("longitude"))
    except (TypeError, ValueError):
        return False
    if generated_at <= 0 or generated_at > now_ts + 300:
        return False
    if now_ts - generated_at > _snapshot_max_age_seconds():
        return False
    return round(snap_lat, 2) == round(float(lat), 2) and round(snap_lon, 2) == round(float(lon), 2)


def _qweather_configured() -> bool:
    return qweather.load_config() is not None


def _preferred_provider(lat: float, lon: float) -> str:
    """中国内地且和风天气凭据齐全时走和风天气；其余情况保持 OpenWeather。"""
    if _is_mainland_china(lat, lon) and _qweather_configured():
        return "qweather"
    return "openweather"


def _fmt_ts(ts: int) -> str:
    return datetime.fromtimestamp(ts, _local_tz()).strftime("%H:%M")


def _fmt_number(value, digits: int = 0) -> str:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return ""
    if number != number:
        return ""
    factor = 10 ** digits
    scaled = number * factor
    rounded = math.floor(scaled + 0.5) if scaled >= 0 else -math.floor(-scaled + 0.5)
    text = f"{rounded / factor:.{digits}f}"
    if "." in text:
        text = text.rstrip("0").rstrip(".")
    return "0" if text in ("", "-0", "+0") else text


def _shorten_sentence(text: str, limit: int = 100) -> str:
    """把一段说明压到 limit 字以内，尽量保留完整句子。"""
    cleaned = " ".join(str(text or "").split())
    if len(cleaned) <= limit:
        return cleaned
    kept = ""
    for sentence in re.split(r"(?<=[。！？!?])", cleaned):
        if len(kept) + len(sentence) > limit:
            break
        kept += sentence
    if len(kept) >= 40:
        return kept
    return cleaned[:limit].rstrip("，、；;,. ") + "…"


def _precipitation_hints(minutely: list | None, hourly: list | None, current: dict) -> list[str]:
    """基于 minutely 与 hourly 生成降水开始/停止推测（若不可得则省略）。"""
    hints: list[str] = []
    thr = 0.08
    now = int(datetime.now(_local_tz()).timestamp())

    cur_w = (current.get("weather") or [{}])[0].get("main") or ""
    cur_rain = float((current.get("rain") or {}).get("1h") or 0)
    cur_snow = float((current.get("snow") or {}).get("1h") or 0)
    now_raining = cur_w in ("Rain", "Drizzle", "Thunderstorm") or cur_rain > 0.05 or cur_snow > 0.05

    if minutely and isinstance(minutely, list) and len(minutely) > 0:
        rates = [float(m.get("precipitation") or 0) for m in minutely]
        times = [int(m.get("dt") or 0) for m in minutely]
        if rates and times:
            if now_raining:
                stop_idx = next((i for i, r in enumerate(rates) if r <= thr), None)
                if stop_idx is not None and times[stop_idx] >= now:
                    hints.append(f"预计降水在 {_fmt_ts(times[stop_idx])} 前后减弱或停止")
            else:
                for i, r in enumerate(rates):
                    if r > thr and times[i] >= now:
                        hints.append(f"预计降水在 {_fmt_ts(times[i])} 前后开始")
                        break

    if hourly and isinstance(hourly, list) and len(hourly) >= 1:
        if not hints:
            for h in hourly[:18]:
                ts = int(h.get("dt") or 0)
                if ts < now:
                    continue
                pop = float(h.get("pop") or 0)
                wmain = (h.get("weather") or [{}])[0].get("main") or ""
                rain_h = float((h.get("rain") or {}).get("1h") or 0)
                if pop >= 0.4 or wmain in ("Rain", "Drizzle", "Thunderstorm") or rain_h > 0.05:
                    hints.append(f"预计 {_fmt_ts(ts)} 前后开始可能降水（概率约 {pop:.0%}）")
                    break
        need_stop = now_raining and not any(
            "停止" in x or "减弱" in x for x in hints
        )
        if need_stop and hourly:
            started = False
            for h in hourly[:24]:
                ts = int(h.get("dt") or 0)
                if ts < now:
                    continue
                pop = float(h.get("pop") or 0)
                wmain = (h.get("weather") or [{}])[0].get("main") or ""
                rain_h = float((h.get("rain") or {}).get("1h") or 0)
                if wmain in ("Rain", "Drizzle", "Thunderstorm") or rain_h > 0.05 or pop >= 0.35:
                    started = True
                    continue
                if started and pop < 0.25 and wmain not in ("Rain", "Drizzle", "Thunderstorm") and rain_h < 0.05:
                    hints.append(f"预计降水在 {_fmt_ts(ts)} 前后停止或明显减弱")
                    break

    return hints[:2]


def _onecall_url(lat: float, lon: float) -> str:

    return (
        f"https://api.openweathermap.org/data/2.5/onecall?lat={lat}&lon={lon}"
        f"&appid={OWM_API_KEY}&units=metric&lang=zh_cn"
    )


def _onecall_url_v3(lat: float, lon: float) -> str:
    return (
        f"https://api.openweathermap.org/data/3.0/onecall?lat={lat}&lon={lon}"
        f"&appid={OWM_API_KEY}&units=metric&lang=zh_cn"
    )


def _get_qweather_report_live(lat: float, lon: float, label: str) -> str:
    try:
        return qweather.fetch_weather_report(lat, lon, label, tz_offset=TZ_OFFSET)
    except Exception as e:
        logger.warning("和风天气获取失败：%s", format_exception_inline(e))
        if OWM_API_KEY and str(OWM_API_KEY).strip():
            fallback = _get_openweather_report(lat, lon, label)
            if not fallback.startswith(("（天气数据获取失败", "（天气数据完全获取失败")):
                logger.info("已回退到 OpenWeather 天气报告。")
                return fallback
        return "（天气数据获取失败：和风天气请求异常，请稍后重试）"


def _annotate_weather_report_location(
    report: str, lat: float, lon: float, label: str
) -> str:
    """在天气报告首行标注观测点与上次定位更新时间（按读取时刻动态计算）。"""
    if not isinstance(report, str) or not report:
        return report
    lines = report.splitlines()
    if not lines or not lines[0].startswith("观测点："):
        return report
    from user_location import load_user_location, location_age_text

    age_text = ""
    location = load_user_location()
    if location:
        try:
            same_place = round(float(location["latitude"]), 2) == round(float(lat), 2) and round(
                float(location["longitude"]), 2
            ) == round(float(lon), 2)
        except (KeyError, TypeError, ValueError):
            same_place = False
        if same_place:
            age_text = location_age_text(location)
    suffix = f"；定位更新于 {age_text}" if age_text else ""
    lines[0] = f"观测点：{label}（经纬度 {float(lat):.4f}, {float(lon):.4f}{suffix}）"
    return "\n".join(lines)


def get_weather_report(
    lat: float | None = None, lon: float | None = None, place_label: str | None = None
):
    """
    统一天气入口：优先读取私密仓中由定时任务持久化的自然语言快照；
    快照缺失、过期或观测点变化时再实时获取（中国内地走和风天气，其他地区走 OpenWeather）。
    返回前按当前时刻为观测点标注定位更新时间。
    """
    use_lat = float(lat) if lat is not None else float(DEFAULT_LAT)
    use_lon = float(lon) if lon is not None else float(DEFAULT_LON)
    label = (place_label or "").strip() or DEFAULT_PLACE_LABEL
    provider = _preferred_provider(use_lat, use_lon)

    snapshot = load_weather_snapshot()
    if snapshot_is_usable(snapshot, use_lat, use_lon, provider):
        return _annotate_weather_report_location(snapshot["report"], use_lat, use_lon, label)

    if provider == "qweather":
        report = _get_qweather_report_live(use_lat, use_lon, label)
    else:
        report = _get_openweather_report(use_lat, use_lon, label)
    return _annotate_weather_report_location(report, use_lat, use_lon, label)


def refresh_weather_snapshot(now: float | None = None) -> dict:
    """定时刷新私密仓天气快照；没有可用凭据时抛出 WeatherNotConfigured。"""
    from user_location import load_user_location, resolve_for_weather

    lat, lon, label = resolve_for_weather()
    location = load_user_location()
    if location:
        location_source = "knowledge_base.user_location"
        recorded_at = int(location["recorded_at"])
    else:
        location_source = "character.weather_defaults"
        recorded_at = None

    mainland = _is_mainland_china(lat, lon)
    qweather_missing = qweather.missing_config_fields()
    if mainland and not qweather_missing:
        provider = "qweather"
        report = qweather.fetch_weather_report(lat, lon, label, tz_offset=TZ_OFFSET)
    else:
        provider = "openweather"
        if not OWM_API_KEY or not str(OWM_API_KEY).strip():
            if mainland:
                raise WeatherNotConfigured(
                    "和风天气凭据未配置（缺少 " + "、".join(qweather_missing) + "），且未配置 OWM_API_KEY"
                )
            raise WeatherNotConfigured("未配置 OWM_API_KEY，无法刷新天气快照")
        report = _get_openweather_report(lat, lon, label)
        if report.startswith(("（天气数据获取失败", "（天气数据完全获取失败")):
            raise qweather.QWeatherError("OpenWeather 天气快照刷新失败")

    generated_at = int(time.time() if now is None else now)
    snapshot = {
        "schema_version": WEATHER_SNAPSHOT_SCHEMA_VERSION,
        "provider": provider,
        "generated_at": generated_at,
        "generated_at_iso": datetime.fromtimestamp(generated_at, _local_tz()).isoformat(
            timespec="seconds"
        ),
        "mainland_china": mainland,
        "location": {
            "latitude": round(float(lat), 2),
            "longitude": round(float(lon), 2),
            "place_label": label,
            "source": location_source,
            "recorded_at": recorded_at,
        },
        "report": report,
    }
    if not save_weather_snapshot(snapshot):
        raise qweather.QWeatherError("天气快照写入失败")
    return snapshot


def _get_openweather_report(lat: float, lon: float, place_label: str):
    """
    从 OpenWeatherMap 获取天气：区分「当前」与「今日」日汇总，并附降水开始/停止推测（若接口提供）。
    """
    use_lat = float(lat)
    use_lon = float(lon)
    label = (place_label or "").strip() or DEFAULT_PLACE_LABEL

    try:
        if not OWM_API_KEY or not str(OWM_API_KEY).strip():
            return "（天气数据获取失败：未配置 OWM_API_KEY）"

        url = _onecall_url(use_lat, use_lon)
        try:
            resp = requests.get(url, timeout=8)
        except Exception as e:
            logger.error(f"天气请求失败：{format_exception_inline(e)}")
            return "（天气数据获取失败：网络错误）"

        data = None
        if resp.status_code == 200:
            data = resp.json()
        else:
            logger.warning(f"OneCall 2.5 失败（{resp.status_code}），尝试 3.0...")
            resp_3 = requests.get(_onecall_url_v3(use_lat, use_lon), timeout=8)
            if resp_3.status_code == 200:
                data = resp_3.json()
            else:
                logger.error(f"OneCall 3.0 失败（{resp_3.status_code}）。尝试旧版接口...")
                return _get_legacy_weather(use_lat, use_lon, label)

        if not data:
            return "（天气数据获取失败：API响应异常）"

        current = data.get("current", {})
        daily = data.get("daily", [])
        alerts = data.get("alerts", [])
        minutely = data.get("minutely")
        hourly = data.get("hourly")

        temp = current.get("temp", "N/A")
        feels = current.get("feels_like", "N/A")
        humidity = current.get("humidity", "N/A")
        wind = current.get("wind_speed", "N/A")
        uvi = current.get("uvi", "N/A")
        w0 = (current.get("weather") or [{}])[0]
        cur_desc = w0.get("description", "未知")

        report = f"观测点：{label}（经纬度 {use_lat:.4f}, {use_lon:.4f}）\n"
        cur_bits: list[str] = []
        temp_text = _fmt_number(temp, 0)
        feels_text = _fmt_number(feels, 0)
        if temp_text:
            try:
                show_feels = bool(feels_text) and abs(float(feels) - float(temp)) >= 1
            except (TypeError, ValueError):
                show_feels = bool(feels_text)
            cur_bits.append(f"气温 {temp_text}°C" + (f"（体感 {feels_text}°C）" if show_feels else ""))
        elif feels_text:
            cur_bits.append(f"体感 {feels_text}°C")
        humidity_text = _fmt_number(humidity, 0)
        if humidity_text:
            humidity_value = float(humidity)
            if humidity_value >= 75 or humidity_value <= 35:
                cur_bits.append(f"湿度 {humidity_text}%")
        wind_text = _fmt_number(wind, 1)
        if wind_text:
            cur_bits.append(f"风速 {wind_text} m/s")
        uvi_text = _fmt_number(uvi, 0)
        if uvi_text and float(uvi) >= 3:
            cur_bits.append(f"紫外线指数 {uvi_text}")
        report += f"【当前天气】{cur_desc}" + ("，" + "，".join(cur_bits) if cur_bits else "") + "。"

        day0 = daily[0] if daily else {}
        if day0:
            d0t = day0.get("temp", {})
            dmin = _fmt_number(d0t.get("min"), 0) or "?"
            dmax = _fmt_number(d0t.get("max"), 0) or "?"
            d_desc = (day0.get("weather") or [{}])[0].get("description", "")
            pop = float(day0.get("pop") or 0)
            today_bits = [bit for bit in (d_desc, f"{dmin}~{dmax}°C") if bit]
            if pop >= 0.3:
                today_bits.append(f"降水概率约 {pop:.0%}")
            report += "\n【今日天气】" + "，".join(today_bits) + "。"
        else:
            report += "\n【今日天气】暂无日级数据。"

        precip_hints = _precipitation_hints(minutely, hourly, current)
        if precip_hints:
            report += "\n【降水推测】" + "；".join(precip_hints) + "。"

        if daily and len(daily) > 1:
            try:
                day0_date = datetime.fromtimestamp(day0.get("dt", 0), _local_tz()).date()
            except (TypeError, ValueError, OSError):
                day0_date = None
            upcoming: list[str] = []
            for day in daily[1:3]:
                try:
                    dt = datetime.fromtimestamp(day["dt"], _local_tz())
                except (KeyError, TypeError, ValueError, OSError):
                    continue
                delta = (dt.date() - day0_date).days if day0_date else 0
                day_label = {1: "明天", 2: "后天"}.get(delta, dt.strftime("%m-%d"))
                d_temp = day.get("temp", {})
                d_min = _fmt_number(d_temp.get("min"), 0) or "?"
                d_max = _fmt_number(d_temp.get("max"), 0) or "?"
                d_desc = (day.get("weather") or [{}])[0].get("description", "")
                upcoming.append(f"{day_label} {d_desc} {d_min}~{d_max}°C".strip())
            if upcoming:
                report += "\n【未来两天】" + "；".join(upcoming) + "。"

        if alerts:
            alert_lines = []
            for alert in alerts[:3]:
                event = alert.get("event", "天气预警")
                description = _shorten_sentence(alert.get("description") or "", 100)
                alert_lines.append(f"- {event}：{description}" if description else f"- {event}")
            report += "\n【天气预警】\n" + "\n".join(alert_lines)

        return report

    except Exception as e:
        logger.error(f"天气获取异常：{format_exception_inline(e)}")
        return f"（天气数据获取异常：{format_exception_inline(e)}）"


def _get_legacy_weather(lat: float, lon: float, place_label: str):
    """
    回退：/weather + /forecast；无 minutely，仅区分当前与预报片段。
    """
    try:
        url_cur = (
            f"https://api.openweathermap.org/data/2.5/weather?lat={lat}&lon={lon}"
            f"&appid={OWM_API_KEY}&units=metric&lang=zh_cn"
        )
        resp_cur = requests.get(url_cur, timeout=8)
        if resp_cur.status_code != 200:
            return "（天气数据完全获取失败）"

        cur = resp_cur.json()
        main = cur.get("main", {})
        weather = cur.get("weather", [{}])[0]
        cur_desc = weather.get("description", "未知")

        cur_bits = [f"气温 {_fmt_number(main.get('temp'), 0) or '?'}°C"]
        humidity_text = _fmt_number(main.get("humidity"), 0)
        if humidity_text:
            cur_bits.append(f"湿度 {humidity_text}%")
        report = (
            f"观测点：{place_label}\n"
            f"【当前天气】{cur_desc}，" + "，".join(cur_bits) + "。"
        )

        url_fore = (
            f"https://api.openweathermap.org/data/2.5/forecast?lat={lat}&lon={lon}"
            f"&appid={OWM_API_KEY}&units=metric&lang=zh_cn"
        )
        resp_fore = requests.get(url_fore, timeout=8)
        if resp_fore.status_code == 200:
            fore = resp_fore.json()
            compact: list[str] = []
            for item in fore.get("list", [])[:6]:
                try:
                    dt = datetime.fromtimestamp(item["dt"], _local_tz())
                except (KeyError, TypeError, ValueError, OSError):
                    continue
                d_desc = (item.get("weather") or [{}])[0].get("description", "")
                d_temp = _fmt_number(item.get("main", {}).get("temp"), 0)
                bits = [dt.strftime("%m-%d %H:%M"), d_desc, f"{d_temp}°C" if d_temp else ""]
                compact.append(" ".join(bit for bit in bits if bit))
            if compact:
                report += "\n【逐时预报】" + "；".join(compact) + "。"

        return report

    except Exception as e:
        logger.error(f"旧版接口天气获取失败：{format_exception_inline(e)}")
        return "（天气数据获取失败）"


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    print(get_weather_report())
