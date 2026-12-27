# SPDX-License-Identifier: AGPL-3.0-only
"""QWeather (和风天气) JWT client and natural-language weather report builder.

Official references:
- Authentication (Ed25519 JWT, header ``alg=EdDSA`` / ``kid``, payload
  ``iss`` / ``sub`` / ``iat`` / ``exp``):
  https://dev.qweather.com/docs/configuration/authentication/
- API Host (per-account host such as ``abcxyz.qweatherapi.com``):
  https://dev.qweather.com/docs/configuration/api-host/
- Current weather:   GET /weather/v1/current/{latitude}/{longitude}
- Hourly forecast:   GET /weather/v1/hourly/{latitude}/{longitude}?hours=24
- Daily forecast:    GET /weather/v1/daily/{latitude}/{longitude}?days=7
- Air quality:       GET /airquality/v1/current/{latitude}/{longitude}
  (CN AQI uses the ``cn-mee`` index code)
- Weather alerts:    GET /weatheralert/v1/current/{latitude}/{longitude}

The module deliberately keeps credentials out of every exception message and
log line. Only the public, natural-language report leaves this module.
"""

from __future__ import annotations

import base64
import json
import math
import os
import re
import threading
import time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from typing import Any, Callable, Mapping

_DEFAULT_TZ_OFFSET = 8
_JWT_TTL_SECONDS = 900
_JWT_IAT_SKEW_SECONDS = 30
_HOST_RE = re.compile(r"^[A-Za-z0-9](?:[A-Za-z0-9.-]*[A-Za-z0-9])?(?::\d{1,5})?$")
_PEM_LABEL = "PRIVATE KEY"
_PEM_BEGIN = "-----BEGIN " + _PEM_LABEL + "-----"
_PEM_END = "-----END " + _PEM_LABEL + "-----"
_PEM_BLOCK_RE = re.compile(
    re.escape(_PEM_BEGIN) + r"\s*(.*?)\s*" + re.escape(_PEM_END),
    re.DOTALL,
)

_CONFIG_FIELDS = (
    ("api_host", ("QWEATHER_API_HOST",)),
    ("kid", ("QWEATHER_KID", "QWEATHER_KEY_ID", "QWEATHER_CREDENTIAL_ID")),
    ("project_id", ("QWEATHER_PROJECT_ID",)),
    ("developer_id", ("QWEATHER_DEVELOPER_ID",)),
    ("private_key", ("QWEATHER_PRIVATE_KEY",)),
)

_WIND_DIRECTIONS = {
    "n": "北风",
    "nne": "东北偏北风",
    "ne": "东北风",
    "ene": "东北偏东风",
    "e": "东风",
    "ese": "东南偏东风",
    "se": "东南风",
    "sse": "东南偏南风",
    "s": "南风",
    "ssw": "西南偏南风",
    "sw": "西南风",
    "wsw": "西南偏西风",
    "w": "西风",
    "wnw": "西北偏西风",
    "nw": "西北风",
    "nnw": "西北偏北风",
}

_PRECIP_TYPES = {
    "rain": "雨",
    "snow": "雪",
    "ice": "冰粒或冻雨",
    "mixed": "混合降水",
    "none": "无降水",
    "unknown": "未知",
}
_ACTIVE_PRECIP = ("rain", "snow", "ice", "mixed")

_AQI_CATEGORY_BY_LEVEL = {
    "1": "优",
    "2": "良",
    "3": "轻度污染",
    "4": "中度污染",
    "5": "重度污染",
    "6": "严重污染",
}
_AQI_CATEGORY_EN = {
    "good": "优",
    "moderate": "良",
    "unhealthy for sensitive groups": "轻度污染",
    "unhealthy": "中度污染",
    "very unhealthy": "重度污染",
    "hazardous": "严重污染",
}
_ALERT_COLORS = {
    "white": "白色",
    "gray": "灰色",
    "green": "绿色",
    "blue": "蓝色",
    "yellow": "黄色",
    "amber": "琥珀色",
    "orange": "橙色",
    "red": "红色",
    "purple": "紫色",
    "black": "黑色",
}
_ALERT_MESSAGE_TYPES = {"update": "更新", "cancel": "取消"}


class QWeatherError(RuntimeError):
    """Sanitized QWeather failure; messages never contain credentials."""


@dataclass(frozen=True)
class QWeatherConfig:
    api_host: str
    kid: str
    project_id: str
    developer_id: str
    private_key: str


def _first_value(env: Mapping[str, str], names: tuple[str, ...]) -> str:
    for name in names:
        value = env.get(name)
        if isinstance(value, str) and value.strip():
            return value.strip()
    return ""


def missing_config_fields(env: Mapping[str, str] | None = None) -> list[str]:
    source = os.environ if env is None else env
    return [
        names[0] for _field, names in _CONFIG_FIELDS if not _first_value(source, names)
    ]


def load_config(env: Mapping[str, str] | None = None) -> QWeatherConfig | None:
    source = os.environ if env is None else env
    if missing_config_fields(source):
        return None
    return QWeatherConfig(
        api_host=_first_value(source, ("QWEATHER_API_HOST",)),
        kid=_first_value(source, ("QWEATHER_KID", "QWEATHER_KEY_ID", "QWEATHER_CREDENTIAL_ID")),
        project_id=_first_value(source, ("QWEATHER_PROJECT_ID",)),
        developer_id=_first_value(source, ("QWEATHER_DEVELOPER_ID",)),
        private_key=_first_value(source, ("QWEATHER_PRIVATE_KEY",)),
    )


def normalize_api_host(raw: str | None) -> str:
    value = (raw or "").strip()
    if not value:
        raise QWeatherError("缺少 QWEATHER_API_HOST")
    if "://" in value:
        scheme, rest = value.split("://", 1)
        if scheme.strip().lower() != "https":
            raise QWeatherError("QWEATHER_API_HOST 仅支持 https")
        value = rest
    value = value.strip().rstrip("/").lower()
    if not value or "/" in value or "?" in value or "#" in value or "@" in value:
        raise QWeatherError("QWEATHER_API_HOST 只能填写主机名（例如 abcxyz.qweatherapi.com）")
    if not _HOST_RE.fullmatch(value) or "." not in value:
        raise QWeatherError("QWEATHER_API_HOST 格式无效")
    return value


def normalize_private_key(raw: str | None) -> str:
    """Accept a raw PEM, a pasted ``PrivateKey:`` block, escaped ``\\n`` or JSON."""
    text = (raw or "").strip()
    if not text:
        raise QWeatherError("缺少 QWEATHER_PRIVATE_KEY")
    if text.startswith("{"):
        try:
            payload = json.loads(text)
        except json.JSONDecodeError as exc:
            raise QWeatherError("QWEATHER_PRIVATE_KEY 不是有效的 JSON") from exc
        candidate = None
        if isinstance(payload, dict):
            for key in ("PrivateKey", "privateKey", "private_key", "key"):
                value = payload.get(key)
                if isinstance(value, str) and value.strip():
                    candidate = value
                    break
        if candidate is None:
            raise QWeatherError("QWEATHER_PRIVATE_KEY 的 JSON 中缺少 PrivateKey")
        text = candidate
    text = text.replace("\\r\\n", "\n").replace("\\n", "\n")
    match = _PEM_BLOCK_RE.search(text)
    if not match:
        raise QWeatherError("QWEATHER_PRIVATE_KEY 必须是 PKCS#8 Ed25519 PEM 私钥")
    body = re.sub(r"\s+", "", match.group(1))
    if not body:
        raise QWeatherError("QWEATHER_PRIVATE_KEY 内容为空")
    try:
        raw_bytes = base64.b64decode(body, validate=True)
    except Exception:
        raise QWeatherError("QWEATHER_PRIVATE_KEY 的 Base64 内容无效") from None
    encoded = base64.b64encode(raw_bytes).decode("ascii")
    wrapped = "\n".join(encoded[index : index + 64] for index in range(0, len(encoded), 64))
    return f"{_PEM_BEGIN}\n{wrapped}\n{_PEM_END}"


def _b64url(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def build_jwt(
    config: QWeatherConfig,
    *,
    now: float | None = None,
    ttl_seconds: int = _JWT_TTL_SECONDS,
) -> str:
    """Build the EdDSA JWT described in QWeather's authentication guide."""
    if ttl_seconds <= 0 or ttl_seconds > 86400:
        raise QWeatherError("JWT 有效期必须在 1 秒到 24 小时之间")
    kid = (config.kid or "").strip()
    developer_id = (config.developer_id or "").strip()
    project_id = (config.project_id or "").strip()
    if not kid or not developer_id or not project_id:
        raise QWeatherError("和风天气 JWT 凭据不完整")
    issued_at = int(time.time() if now is None else now) - _JWT_IAT_SKEW_SECONDS
    header = {"alg": "EdDSA", "kid": kid}
    payload = {
        "iss": developer_id,
        "sub": project_id,
        "iat": issued_at,
        "exp": issued_at + ttl_seconds,
    }
    header_part = _b64url(
        json.dumps(header, separators=(",", ":"), ensure_ascii=True).encode("utf-8")
    )
    payload_part = _b64url(
        json.dumps(payload, separators=(",", ":"), ensure_ascii=True).encode("utf-8")
    )
    signing_input = f"{header_part}.{payload_part}"
    try:
        from cryptography.exceptions import UnsupportedAlgorithm
        from cryptography.hazmat.primitives import serialization
        from cryptography.hazmat.primitives.asymmetric import ed25519
    except ImportError as exc:
        raise QWeatherError("缺少 cryptography 依赖，无法生成和风天气 JWT") from exc
    try:
        private_key = serialization.load_pem_private_key(
            normalize_private_key(config.private_key).encode("utf-8"), password=None
        )
    except QWeatherError:
        raise
    except (ValueError, TypeError, UnsupportedAlgorithm) as exc:
        raise QWeatherError("QWEATHER_PRIVATE_KEY 无法解析为 Ed25519 私钥") from exc
    if not isinstance(private_key, ed25519.Ed25519PrivateKey):
        raise QWeatherError("QWEATHER_PRIVATE_KEY 不是 Ed25519 私钥")
    signature = private_key.sign(signing_input.encode("ascii"))
    return f"{signing_input}.{_b64url(signature)}"


def _default_http_get(url: str, **kwargs: Any) -> Any:
    import requests

    return requests.get(url, **kwargs)


def _response_error_detail(response: Any) -> str:
    try:
        data = response.json()
    except Exception:
        return ""
    if isinstance(data, dict):
        error = data.get("error")
        if isinstance(error, dict):
            parts = [str(error.get(key) or "").strip() for key in ("title", "detail")]
            detail = "；".join(part for part in parts if part)
            if detail:
                return detail[:160]
    return ""


def _coord_text(value: float, *, limit: float, name: str) -> str:
    try:
        number = float(value)
    except (TypeError, ValueError):
        raise QWeatherError(f"无效的{name}") from None
    if number != number or number < -limit or number > limit:
        raise QWeatherError(f"{name}超出范围")
    if abs(number) < 0.005:
        number = 0.0
    return f"{number:.2f}"


class QWeatherClient:
    def __init__(
        self,
        config: QWeatherConfig,
        *,
        http_get: Callable[..., Any] | None = None,
        now_fn: Callable[[], float] = time.time,
        timeout: float = 8.0,
    ):
        self._config = config
        self._host = normalize_api_host(config.api_host)
        self._http_get = http_get or _default_http_get
        self._now = now_fn
        self._timeout = timeout
        self._token = ""
        self._token_exp = 0.0
        self._lock = threading.Lock()

    def _authorization(self) -> str:
        with self._lock:
            now = float(self._now())
            if not self._token or now >= self._token_exp - 60:
                self._token = build_jwt(self._config, now=now)
                self._token_exp = now - _JWT_IAT_SKEW_SECONDS + _JWT_TTL_SECONDS
            return self._token

    def _get_json(self, path: str, params: Mapping[str, str] | None = None) -> dict[str, Any]:
        url = f"https://{self._host}{path}"
        try:
            response = self._http_get(
                url,
                params=dict(params or {}),
                headers={
                    "Authorization": f"Bearer {self._authorization()}",
                    "Accept": "application/json",
                    "Accept-Encoding": "gzip",
                    "User-Agent": "rp-core-weather/1.0",
                },
                timeout=self._timeout,
            )
        except Exception as exc:
            raise QWeatherError(f"网络错误（{type(exc).__name__}）") from exc
        status = int(getattr(response, "status_code", 0) or 0)
        if status == 200:
            try:
                data = response.json()
            except ValueError as exc:
                raise QWeatherError("响应不是有效 JSON") from exc
            if not isinstance(data, dict):
                raise QWeatherError("响应格式异常")
            return data
        if status == 401:
            raise QWeatherError(
                "HTTP 401：身份认证失败（请检查凭据 ID、项目 ID、开发者 ID、私钥与系统时间）"
            )
        detail = _response_error_detail(response)
        raise QWeatherError(f"HTTP {status}{('：' + detail) if detail else ''}")

    def fetch_bundle(self, latitude: float, longitude: float) -> dict[str, Any]:
        lat = _coord_text(latitude, limit=90.0, name="纬度")
        lon = _coord_text(longitude, limit=180.0, name="经度")
        specs = {
            "current": (f"/weather/v1/current/{lat}/{lon}", {"localTime": "true", "lang": "zh"}),
            "hourly": (
                f"/weather/v1/hourly/{lat}/{lon}",
                {"hours": "24", "localTime": "true", "lang": "zh"},
            ),
            "daily": (
                f"/weather/v1/daily/{lat}/{lon}",
                {"days": "7", "localTime": "true", "lang": "zh"},
            ),
            "air": (f"/airquality/v1/current/{lat}/{lon}", {"lang": "zh"}),
            "alerts": (
                f"/weatheralert/v1/current/{lat}/{lon}",
                {"localTime": "true", "lang": "zh"},
            ),
        }
        data: dict[str, Any] = {}
        errors: dict[str, str] = {}
        with ThreadPoolExecutor(max_workers=len(specs)) as pool:
            futures = {
                name: pool.submit(self._get_json, path, params)
                for name, (path, params) in specs.items()
            }
            for name, future in futures.items():
                try:
                    data[name] = future.result()
                except Exception as exc:
                    errors[name] = (
                        str(exc) if isinstance(exc, QWeatherError) else type(exc).__name__
                    )
        if not any(name in data for name in ("current", "hourly", "daily")):
            details = "；".join(f"{name}={message}" for name, message in errors.items())
            raise QWeatherError("天气预报接口均不可用" + (f"（{details}）" if details else ""))
        return {"data": data, "errors": errors}


def _tz(tz_offset: int) -> timezone:
    return timezone(timedelta(hours=tz_offset))


def _parse_dt(value: Any) -> datetime | None:
    if not isinstance(value, str) or not value.strip():
        return None
    text = value.strip()
    if text.endswith(("Z", "z")):
        text = text[:-1] + "+00:00"
    text = re.sub(r"([+-]\d{2})(\d{2})$", r"\1:\2", text)
    try:
        moment = datetime.fromisoformat(text)
    except ValueError:
        return None
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    return moment


def _to_local(value: Any, tz: timezone) -> datetime | None:
    moment = _parse_dt(value)
    return moment.astimezone(tz) if moment else None


def _fmt_hm(value: Any, tz: timezone) -> str:
    moment = _to_local(value, tz)
    return moment.strftime("%H:%M") if moment else ""


def _fmt_md_hm(value: Any, tz: timezone) -> str:
    moment = _to_local(value, tz)
    return moment.strftime("%m-%d %H:%M") if moment else ""


def _clock_label(value: Any, tz: timezone, base_date: date | None = None) -> str:
    """口语化的时刻标签：当天「14时」，次日「明天凌晨5时 / 明早8时 / 明天上午10时 / 明天晚上20时」。"""
    moment = _to_local(value, tz)
    if moment is None:
        return ""
    if base_date is None or moment.date() == base_date:
        return f"{moment.hour}时"
    delta = (moment.date() - base_date).days
    if delta == 1:
        hour = moment.hour
        if hour < 6:
            return f"明天凌晨{hour}时"
        if hour < 9:
            return f"明早{hour}时"
        if hour < 12:
            return f"明天上午{hour}时"
        if hour < 18:
            return f"明天{hour}时"
        if hour < 23:
            return f"明天晚上{hour}时"
        return "明天深夜23时"
    return f"{moment.strftime('%m-%d')} {moment.hour}时"


def _nested(value: Any, *keys: str, default: Any = None) -> Any:
    current = value
    for key in keys:
        if not isinstance(current, dict):
            return default
        current = current.get(key)
    return default if current is None else current


def _number(value: Any) -> float | None:
    if isinstance(value, bool) or value is None:
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    if number != number or number in (float("inf"), float("-inf")):
        return None
    return number


def _fmt_num(value: Any, digits: int = 1) -> str:
    number = _number(value)
    if number is None:
        return ""
    factor = 10 ** digits
    scaled = number * factor
    # 四舍五入（半数远离零），避免 Python 内置 round 的银行家舍入把 2.5 写成 2
    rounded = math.floor(scaled + 0.5) if scaled >= 0 else -math.floor(-scaled + 0.5)
    text = f"{rounded / factor:.{digits}f}"
    if "." in text:
        text = text.rstrip("0").rstrip(".")
    if text in ("", "-0", "+0"):
        return "0"
    return text


def _clean_text(value: Any, limit: int) -> str:
    if not isinstance(value, str):
        return ""
    text = re.sub(r"\s+", " ", value).strip()
    if len(text) > limit:
        text = text[:limit].rstrip() + "…"
    return text


def _wind_direction(wind: Any) -> str:
    compass = str(_nested(wind, "direction", "compass", default="") or "").strip().lower()
    return _WIND_DIRECTIONS.get(compass, "")


def _wind_text(wind: Any) -> str:
    if not isinstance(wind, dict):
        return ""
    direction = _wind_direction(wind) or "风向不定"
    scale = _number(wind.get("scale"))
    speed = _number(_nested(wind, "speed", "value"))
    if scale is not None:
        if scale <= 0:
            return "微风"
        return f"{direction} {_fmt_num(scale, 0)} 级"
    if speed is not None:
        return f"{direction} {_fmt_num(speed, 1)} m/s"
    return direction


def _uv_label(value: Any) -> str:
    number = _number(value)
    if number is None:
        return ""
    if number <= 2:
        return "弱"
    if number <= 5:
        return "中等"
    if number <= 7:
        return "强"
    if number <= 10:
        return "很强"
    return "极强"


def _format_current(current: dict[str, Any] | None, errors: Mapping[str, str], tz: timezone) -> str:
    if not isinstance(current, dict) or not current:
        detail = errors.get("current")
        return "【当前天气】暂不可用" + (f"（{detail}）" if detail else "") + "。"
    condition = str(_nested(current, "condition", "text", default="未知天气") or "未知天气")
    parts: list[str] = []
    temp_num = _number(_nested(current, "temperature", "value"))
    feels_num = _number(_nested(current, "feelsLike", "value"))
    temp = _fmt_num(temp_num, 0)
    feels = _fmt_num(feels_num, 0)
    if temp:
        if feels and temp_num is not None and feels_num is not None and abs(feels_num - temp_num) >= 1:
            parts.append(f"气温 {temp}°C（体感 {feels}°C）")
        elif feels and temp_num is None:
            parts.append(f"体感 {feels}°C")
        else:
            parts.append(f"气温 {temp}°C")
    elif feels:
        parts.append(f"体感 {feels}°C")
    humidity_num = _number(current.get("humidity"))
    if humidity_num is not None:
        humidity_pct = humidity_num * 100 if 0 <= humidity_num <= 1 else humidity_num
        if humidity_pct >= 75 or humidity_pct <= 35:
            parts.append(f"湿度 {_fmt_num(humidity_pct, 0)}%")
    wind = _wind_text(current.get("wind"))
    if wind:
        parts.append(wind)
    gust = _number(_nested(current, "windGust", "value"))
    if gust is not None and gust >= 8:
        parts.append(f"阵风 {_fmt_num(gust, 0)} m/s")
    precip = current.get("precipitation") if isinstance(current.get("precipitation"), dict) else {}
    precip_type = str(precip.get("type") or "none").strip().lower()
    amount = _fmt_num(_nested(precip, "amount", "value"), 1)
    if precip_type in _ACTIVE_PRECIP or (_number(_nested(precip, "amount", "value")) or 0) > 0:
        label = _PRECIP_TYPES.get(precip_type, "降水")
        parts.append(f"当前有{label}（{amount or '0'} mm）")
    else:
        parts.append("无降水")
    visibility = current.get("visibility") if isinstance(current.get("visibility"), dict) else {}
    visibility_num = _number(visibility.get("value"))
    if visibility_num is not None:
        visibility_unit = str(visibility.get("unit") or "m").strip()
        visibility_m = visibility_num * 1000 if visibility_unit == "km" else visibility_num
        if visibility_m < 5000:
            parts.append(f"能见度 {_fmt_num(visibility_m / 1000, 1)} km")
    uv = _number(current.get("uvIndex"))
    if uv is not None and uv >= 3:
        parts.append(f"紫外线指数 {_fmt_num(uv, 0)}（{_uv_label(uv)}）")
    observed = _fmt_hm(current.get("validTime"), tz)
    prefix = f"【当前天气】（{observed} 观测）" if observed else "【当前天气】"
    return prefix + condition + ("，" + "，".join(parts) if parts else "") + "。"


def _hour_condition(entry: dict[str, Any]) -> str:
    return str(_nested(entry, "condition", "text", default="") or "").strip()


def _hour_prob(entry: dict[str, Any]) -> float:
    return _number(_nested(entry, "precipitation", "probability")) or 0.0


def _hour_amount(entry: dict[str, Any]) -> float:
    return _number(_nested(entry, "precipitation", "amount", "value")) or 0.0


def _hour_precip_active(entry: dict[str, Any]) -> bool:
    precip_type = str(
        _nested(entry, "precipitation", "type", default="none") or "none"
    ).strip().lower()
    return precip_type in _ACTIVE_PRECIP or _hour_amount(entry) >= 0.1


def _is_currently_precipitating(current: dict[str, Any] | None) -> bool:
    if not isinstance(current, dict):
        return False
    precip_type = str(
        _nested(current, "precipitation", "type", default="none") or "none"
    ).strip().lower()
    if precip_type in _ACTIVE_PRECIP:
        return True
    if (_number(_nested(current, "precipitation", "amount", "value")) or 0) > 0.05:
        return True
    condition = str(_nested(current, "condition", "text", default="") or "")
    return any(word in condition for word in ("雨", "雪", "雷", "冰雹", "冻雨"))


_SKY_KEYWORDS = (
    ("雷", "thunder"),
    ("雨夹雪", "mixed"),
    ("冻雨", "mixed"),
    ("冰粒", "mixed"),
    ("雨", "rain"),
    ("雪", "snow"),
    ("雾", "fog"),
    ("霾", "haze"),
    ("沙", "dust"),
    ("尘", "dust"),
)


def _sky_family(condition: str) -> str:
    """把逐小时天气现象归并成大类，用于压缩走势里的短暂反复。"""
    text = condition or ""
    for keyword, family in _SKY_KEYWORDS:
        if keyword in text:
            return family
    if "晴间多云" in text or "多云" in text:
        return "cloudy"
    if "晴" in text or "少云" in text:
        return "clear"
    if "阴" in text:
        return "overcast"
    return text or "unknown"


def _hour_segments(entries: list[dict[str, Any]]) -> list[tuple[int, int]]:
    """按天气大类切分逐小时，并把不足 2 小时的短暂反复并入相邻段。"""
    spans: list[list[Any]] = []
    for index, entry in enumerate(entries):
        family = _sky_family(_hour_condition(entry))
        if spans and spans[-1][2] == family:
            spans[-1][1] = index
        else:
            spans.append([index, index, family])
    merged: list[list[Any]] = []
    for start, end, family in spans:
        if merged and end - start + 1 < 2:
            merged[-1][1] = end
            continue
        if merged and merged[-1][2] == family:
            merged[-1][1] = end
            continue
        merged.append([start, end, family])
    return [(int(start), int(end)) for start, end, _family in merged]


def _format_trajectory(
    entries: list[dict[str, Any]],
    tz: timezone,
    base_date: date | None,
    low_index: int | None,
    high_index: int | None,
) -> str:
    """把 24 条逐小时压成一条走势：各段起点 + 最低/最高点 + 末尾。"""
    points: list[tuple[int, str]] = [(start, "") for start, _end in _hour_segments(entries)]
    for index, tag in ((low_index, "最低"), (high_index, "最高")):
        if index is not None:
            points.append((index, tag))
    points.append((len(entries) - 1, ""))
    chosen: dict[int, str] = {}
    for index, tag in points:
        if tag:
            chosen[index] = tag
        elif index not in chosen:
            chosen[index] = ""
    ordered = sorted(chosen.items())
    if len(ordered) > 7:
        keep = {ordered[0][0], ordered[-1][0]}
        for index, tag in ordered:
            if tag:
                keep.add(index)
        for index, _tag in ordered:
            if len(keep) >= 7:
                break
            keep.add(index)
        ordered = [(index, chosen[index]) for index in sorted(keep)]
    bits: list[str] = []
    for index, tag in ordered:
        entry = entries[index]
        clock = _clock_label(entry.get("forecastTime"), tz, base_date) or "稍后"
        condition = _hour_condition(entry)
        temp = _fmt_num(_nested(entry, "temperature", "value"), 0)
        piece = " ".join(bit for bit in (clock, condition, f"{temp}°C" if temp else "") if bit)
        if tag:
            piece += f"（{tag}）"
        bits.append(piece)
    if len(bits) < 2:
        return ""
    return "走势：" + " → ".join(bits) + "。"


def _format_hourly(
    hourly: dict[str, Any] | None,
    current: dict[str, Any] | None,
    errors: Mapping[str, str],
    tz: timezone,
) -> str:
    hours = hourly.get("hours") if isinstance(hourly, dict) else None
    if not isinstance(hours, list) or not hours:
        detail = errors.get("hourly")
        return "【未来24小时预报】暂不可用" + (f"（{detail}）" if detail else "") + "。"
    entries = [item for item in hours[:24] if isinstance(item, dict)]
    if not entries:
        return "【未来24小时预报】暂无逐小时数据。"
    summary_parts: list[str] = []
    first_local = _to_local(entries[0].get("forecastTime"), tz)
    base_date = first_local.date() if first_local else None

    temp_points = []
    for index, entry in enumerate(entries):
        temp = _number(_nested(entry, "temperature", "value"))
        if temp is not None:
            temp_points.append((index, temp))
    low_index: int | None = None
    high_index: int | None = None
    if temp_points:
        low_index, low = min(temp_points, key=lambda pair: (pair[1], pair[0]))
        high_index, high = max(temp_points, key=lambda pair: (pair[1], pair[0]))
        low_clock = _clock_label(entries[low_index].get("forecastTime"), tz, base_date) or "稍后"
        high_clock = _clock_label(entries[high_index].get("forecastTime"), tz, base_date) or "稍后"
        summary_parts.append(
            f"气温 {_fmt_num(low, 0)}~{_fmt_num(high, 0)}°C，"
            f"最低在{low_clock}前后（{_fmt_num(low, 0)}°C），最高在{high_clock}前后（{_fmt_num(high, 0)}°C）"
        )

    precip_points = []
    for index, entry in enumerate(entries):
        probability = _hour_prob(entry)
        if probability >= 0.3 or _hour_precip_active(entry):
            precip_points.append((index, probability, entry))
    if precip_points:
        peak_index, peak_prob, peak_entry = max(
            precip_points, key=lambda item: (item[1], -item[0])
        )
        peak_clock = _clock_label(peak_entry.get("forecastTime"), tz, base_date) or "稍后"
        peak_cond = _hour_condition(peak_entry) or "降水"
        if peak_prob > 0:
            summary_parts.append(
                f"降水概率最高 {_fmt_num(peak_prob * 100, 0)}%"
                f"（{peak_clock}前后，{peak_cond}）"
            )
        else:
            summary_parts.append(f"{peak_clock}前后可能有{peak_cond}")
        first_index, _, first_entry = precip_points[0]
        last_index, _, last_entry = precip_points[-1]
        first_clock = _clock_label(first_entry.get("forecastTime"), tz, base_date) or "稍后"
        last_clock = _clock_label(last_entry.get("forecastTime"), tz, base_date) or "稍后"
        if first_index > 0 and not _is_currently_precipitating(current):
            summary_parts.append(f"预计{first_clock}前后开始")
        if last_index < len(entries) - 1:
            summary_parts.append(f"{last_clock}之后逐渐结束")
        else:
            summary_parts.append("可能持续到本轮预报末尾")
    else:
        summary_parts.append("未来24小时无明显降水")

    wind_entries = []
    directions: Counter[str] = Counter()
    for entry in entries:
        wind = entry.get("wind")
        if not isinstance(wind, dict):
            continue
        compass = str(_nested(wind, "direction", "compass", default="") or "").strip().lower()
        if compass in _WIND_DIRECTIONS:
            directions[compass] += 1
        scale = _number(wind.get("scale"))
        speed = _number(_nested(wind, "speed", "value"))
        if scale is not None or speed is not None:
            wind_entries.append((entry, scale or 0.0, speed or 0.0))
    if wind_entries:
        strongest_entry, strongest_scale, strongest_speed = max(
            wind_entries, key=lambda item: (item[1], item[2])
        )
        strong_clock = _clock_label(strongest_entry.get("forecastTime"), tz, base_date)
        wind_bits = []
        if directions:
            dominant = directions.most_common(1)[0][0]
            wind_bits.append(f"风向{_WIND_DIRECTIONS[dominant]}")
        if strongest_scale > 0:
            wind_bits.append(
                f"最大 {_fmt_num(strongest_scale, 0)} 级"
                + (f"（{strong_clock}前后）" if strong_clock else "")
            )
        elif strongest_speed > 0:
            wind_bits.append(
                f"最大风速 {_fmt_num(strongest_speed, 1)} m/s"
                + (f"（{strong_clock}前后）" if strong_clock else "")
            )
        if wind_bits:
            summary_parts.append("，".join(wind_bits))

    lines = ["【未来24小时预报】" + "；".join(summary_parts) + "。"]
    trajectory = _format_trajectory(entries, tz, base_date, low_index, high_index)
    if trajectory:
        lines.append(trajectory)
    return "\n".join(lines)


def _day_label(moment: datetime | None, now: datetime) -> str:
    if moment is None:
        return ""
    delta = (moment.date() - now.date()).days
    if delta == 0:
        return "今天"
    if delta == 1:
        return "明天"
    if delta == 2:
        return "后天"
    return ("周一", "周二", "周三", "周四", "周五", "周六", "周日")[moment.weekday()]


def _format_daily(
    daily: dict[str, Any] | None, errors: Mapping[str, str], now: datetime, tz: timezone
) -> str:
    days = daily.get("days") if isinstance(daily, dict) else None
    if not isinstance(days, list) or not days:
        detail = errors.get("daily")
        return "【未来7天预报】暂不可用" + (f"（{detail}）" if detail else "") + "。"
    lines = ["【未来7天预报】"]
    count = 0
    for day in days[:7]:
        if not isinstance(day, dict):
            continue
        count += 1
        start = _to_local(day.get("forecastStartTime"), tz)
        date_text = start.strftime("%m-%d") if start else f"第{count}天"
        label = _day_label(start, now)
        day_cond = str(_nested(day, "daytime", "condition", "text", default="") or "").strip()
        night_cond = str(_nested(day, "nighttime", "condition", "text", default="") or "").strip()
        if day_cond and night_cond and day_cond != night_cond:
            condition = f"{day_cond}转{night_cond}"
        else:
            condition = day_cond or night_cond or "未知天气"
        low = _fmt_num(_nested(day, "temperatureMin", "value"), 0)
        high = _fmt_num(_nested(day, "temperatureMax", "value"), 0)
        if low and high:
            temp_text = f"{low}~{high}°C"
        elif high:
            temp_text = f"最高 {high}°C"
        elif low:
            temp_text = f"最低 {low}°C"
        else:
            temp_text = ""
        day_prob = _number(_nested(day, "daytime", "precipitation", "probability")) or 0.0
        night_prob = _number(_nested(day, "nighttime", "precipitation", "probability")) or 0.0
        pop = max(day_prob, night_prob)
        bits = [condition]
        if temp_text:
            bits.append(temp_text)
        daytime = day.get("daytime") if isinstance(day.get("daytime"), dict) else {}
        wind_scale = _number(_nested(daytime, "wind", "scale"))
        wind = _wind_text(daytime.get("wind"))
        if wind and wind_scale is not None and wind_scale >= 5:
            bits.append(f"白天{wind}")
        if pop >= 0.3:
            bits.append(f"降水概率 {_fmt_num(pop * 100, 0)}%")
        uv = _number(day.get("uvIndexMax"))
        if uv is not None and uv >= 6:
            bits.append(f"紫外线指数 {_fmt_num(uv, 0)}（{_uv_label(uv)}）")
        prefix = f"- {date_text}" + (f"（{label}）" if label else "")
        lines.append(prefix + "：" + "，".join(bits) + "。")
    if count == 0:
        return "【未来7天预报】暂无日级数据。"
    return "\n".join(lines)


def _aqi_category(index: dict[str, Any]) -> str:
    category = str(index.get("category") or "").strip()
    if category and re.search(r"[\u4e00-\u9fff]", category):
        return category
    level = str(index.get("level") or "").strip()
    if level in _AQI_CATEGORY_BY_LEVEL:
        return _AQI_CATEGORY_BY_LEVEL[level]
    return _AQI_CATEGORY_EN.get(category.lower(), category or "未知等级")


def _format_air(air: dict[str, Any] | None, errors: Mapping[str, str]) -> str:
    indexes = air.get("indexes") if isinstance(air, dict) else None
    if not isinstance(indexes, list):
        detail = errors.get("air")
        return "【空气质量】CN AQI 暂不可用" + (f"（{detail}）" if detail else "") + "。"
    valid = [item for item in indexes if isinstance(item, dict)]
    chosen = next((item for item in valid if str(item.get("code") or "") == "cn-mee"), None)
    if chosen is None:
        chosen = next(
            (item for item in valid if str(item.get("code") or "") == "cn-mee-1h"), None
        )
    if chosen is None:
        return "【空气质量】暂无 CN AQI（中国生态环境部标准）数据。"
    aqi_display = chosen.get("aqiDisplay")
    if aqi_display is None or str(aqi_display).strip() == "":
        aqi_display = chosen.get("aqi")
    aqi_display = "" if aqi_display is None else str(aqi_display).strip()
    aqi_value = _number(chosen.get("aqi"))
    category = _aqi_category(chosen)
    line = f"【空气质量】{category}（AQI {aqi_display or '未知'}）"
    primary_name = str(
        _nested(chosen, "primaryPollutant", "name", default="")
        or _nested(chosen, "primaryPollutant", "code", default="")
        or ""
    ).strip()
    if primary_name and (aqi_value is None or aqi_value > 50):
        line += f"，首要污染物 {primary_name}"
    line += "。"
    if aqi_value is not None and aqi_value > 100:
        effect = _clean_text(_nested(chosen, "health", "effect"), 60).rstrip("。；; ")
        general = _clean_text(_nested(chosen, "health", "advice", "generalPopulation"), 60).rstrip(
            "。；; "
        )
        if effect:
            line += effect + "。"
        if general:
            line += f"建议：{general}。"
    return line


def _alert_summary(description: str, event_name: str, limit: int = 120) -> str:
    """压缩预警正文：去掉与标题重复的「某台某时发布某预警」首句，并按句截断。"""
    text = _clean_text(description, 400)
    if not text:
        return ""
    sentences = [part for part in re.split(r"(?<=[。！？!?])", text) if part.strip()]
    if (
        len(sentences) > 1
        and "发布" in sentences[0]
        and ("预警" in sentences[0] or event_name in sentences[0])
        and len(sentences[0]) <= 60
    ):
        sentences = sentences[1:]
    text = "".join(sentences).strip()
    if len(text) <= limit:
        return text
    # 尽量在完整句子处收尾，避免把一句话拦腰截断
    kept = ""
    for sentence in sentences:
        if len(kept) + len(sentence) > limit:
            break
        kept += sentence
    if len(kept) >= 40:
        return kept
    return text[:limit].rstrip("，、；;,. ") + "…"


def _format_alerts(
    alerts: dict[str, Any] | None, errors: Mapping[str, str], tz: timezone
) -> str:
    if not isinstance(alerts, dict):
        detail = errors.get("alerts")
        return "【天气预警】暂不可用" + (f"（{detail}）" if detail else "") + "。"
    items = alerts.get("alerts") if isinstance(alerts.get("alerts"), list) else []
    zero_result = bool(_nested(alerts, "metadata", "zeroResult", default=False))
    if zero_result or not items:
        return "【天气预警】当前没有生效中的天气预警。"
    rendered: list[str] = []
    for alert in items[:5]:
        if not isinstance(alert, dict):
            continue
        event_name = str(_nested(alert, "eventType", "name", default="") or "天气预警").strip()
        color_code = str(_nested(alert, "color", "code", default="") or "").strip().lower()
        color_name = _ALERT_COLORS.get(color_code, "")
        message_code = str(
            _nested(alert, "messageType", "code", default="") or ""
        ).strip().lower()
        message_label = _ALERT_MESSAGE_TYPES.get(message_code, "")
        sender = _clean_text(alert.get("senderName"), 40)
        effective = _fmt_md_hm(alert.get("effectiveTime"), tz)
        expire = _fmt_md_hm(alert.get("expireTime"), tz)
        title = f"{event_name}{color_name}预警" if color_name else f"{event_name}预警"
        meta_bits = []
        if message_label:
            meta_bits.append(message_label)
        if sender:
            meta_bits.append(sender)
        if effective or expire:
            meta_bits.append(f"{effective or '未知'} 至 {expire or '未知'}")
        line = "- " + title + (f"（{'，'.join(meta_bits)}）" if meta_bits else "")
        summary = _alert_summary(str(alert.get("description") or ""), event_name)
        if summary:
            line += "：" + summary
            if not summary.endswith(("。", "！", "？", "…")):
                line += "。"
        else:
            line += "。"
        rendered.append(line)
    if not rendered:
        return "【天气预警】当前没有生效中的天气预警。"
    extra = ""
    if len(items) > 5:
        extra = f"\n（另有 {len(items) - 5} 条未列出，以官方发布为准。）"
    if len(rendered) == 1:
        return "【天气预警】" + rendered[0].removeprefix("- ") + extra
    return f"【天气预警】当前有 {len(items)} 条生效中的天气预警：\n" + "\n".join(rendered) + extra


def build_natural_report(
    place_label: str,
    latitude: float,
    longitude: float,
    data: Mapping[str, Any],
    *,
    errors: Mapping[str, str] | None = None,
    now: float | None = None,
    tz_offset: int = _DEFAULT_TZ_OFFSET,
) -> str:
    tz = _tz(tz_offset)
    now_ts = float(time.time() if now is None else now)
    now_dt = datetime.fromtimestamp(now_ts, tz)
    error_map = {str(key): str(value) for key, value in (errors or {}).items()}
    label = (place_label or "").strip() or "未设置默认位置"
    current = data.get("current") if isinstance(data.get("current"), dict) else None
    sections = [
        f"观测点：{label}（经纬度 {float(latitude):.4f}, {float(longitude):.4f}）",
        _format_current(current, error_map, tz),
        _format_hourly(
            data.get("hourly") if isinstance(data.get("hourly"), dict) else None,
            current,
            error_map,
            tz,
        ),
        _format_daily(
            data.get("daily") if isinstance(data.get("daily"), dict) else None,
            error_map,
            now_dt,
            tz,
        ),
        _format_air(data.get("air") if isinstance(data.get("air"), dict) else None, error_map),
        _format_alerts(
            data.get("alerts") if isinstance(data.get("alerts"), dict) else None,
            error_map,
            tz,
        ),
        "（数据来源：和风天气 QWeather；预警信息可能存在延迟或信息过时，以官方发布为准。）",
    ]
    return "\n".join(section for section in sections if section)


def fetch_weather_report(
    latitude: float,
    longitude: float,
    place_label: str,
    *,
    config: QWeatherConfig | None = None,
    http_get: Callable[..., Any] | None = None,
    now_fn: Callable[[], float] = time.time,
    tz_offset: int = _DEFAULT_TZ_OFFSET,
) -> str:
    resolved = config or load_config()
    if resolved is None:
        missing = "、".join(missing_config_fields())
        raise QWeatherError(f"和风天气凭据未配置（缺少 {missing}）")
    client = QWeatherClient(resolved, http_get=http_get, now_fn=now_fn)
    bundle = client.fetch_bundle(latitude, longitude)
    return build_natural_report(
        place_label,
        latitude,
        longitude,
        bundle["data"],
        errors=bundle["errors"],
        now=float(now_fn()),
        tz_offset=tz_offset,
    )
