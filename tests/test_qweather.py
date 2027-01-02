# SPDX-License-Identifier: AGPL-3.0-only
"""QWeather JWT client and natural-language report tests (no live network)."""

from __future__ import annotations

import base64
import importlib.util
import json
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[1]
MODULE_PATH = ROOT / "src/rp_core/compat_runtime/src/qweather.py"


def _load_qweather():
    spec = importlib.util.spec_from_file_location("qweather_under_test", MODULE_PATH)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


qweather = _load_qweather()


def _decode_part(part: str) -> dict:
    padded = part + "=" * (-len(part) % 4)
    return json.loads(base64.urlsafe_b64decode(padded))


def _synthetic_keypair():
    pytest.importorskip("cryptography")
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric import ed25519

    private_key = ed25519.Ed25519PrivateKey.generate()
    private_pem = private_key.private_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PrivateFormat.PKCS8,
        encryption_algorithm=serialization.NoEncryption(),
    ).decode("ascii")
    public_key = private_key.public_key()
    return private_pem, public_key


def _config(private_pem: str, **overrides):
    values = {
        "api_host": "https://AbCxyz.qweatherapi.com/",
        "kid": "SYNTHETIC_KID",
        "project_id": "SYNTHETIC_PROJECT",
        "developer_id": "QSYNTHDEV1",
        "private_key": private_pem,
    }
    values.update(overrides)
    return qweather.QWeatherConfig(**values)


def _sample_bundle():
    hours = []
    for index in range(24):
        hour = (12 + index) % 24
        day = 18 if 12 + index < 24 else 19
        raining = 3 <= index <= 6
        hours.append(
            {
                "forecastTime": f"2026-12-{day:02d}T{hour:02d}:00+08:00",
                "condition": {"text": "小雨" if raining else "多云", "code": "305"},
                "temperature": {"value": 5.0 + index * 0.2, "unit": "°C"},
                "humidity": 0.55,
                "wind": {
                    "direction": {"degree": 315, "compass": "nw"},
                    "speed": {"value": 4.2, "unit": "m/s"},
                    "scale": 3,
                },
                "precipitation": {
                    "amount": {"value": 0.6 if raining else 0.0, "unit": "mm"},
                    "probability": 0.65 if raining else 0.05,
                    "type": "rain" if raining else "none",
                },
            }
        )
    days = []
    for index in range(7):
        days.append(
            {
                "forecastStartTime": f"2026-12-{18 + index:02d}T00:00+08:00",
                "forecastEndTime": f"2026-12-{19 + index:02d}T00:00+08:00",
                "temperatureMax": {"value": 8.2 + index, "unit": "°C"},
                "temperatureMin": {"value": -2.4 + index * 0.5, "unit": "°C"},
                "uvIndexMax": 4,
                "daytime": {
                    "condition": {"text": "晴", "code": "100"},
                    "wind": {
                        "direction": {"compass": "nw"},
                        "speed": {"value": 3.1, "unit": "m/s"},
                        "scale": 2,
                    },
                    "precipitation": {
                        "probability": 0.1,
                        "type": "none",
                        "amount": {"value": 0.0, "unit": "mm"},
                    },
                },
                "nighttime": {
                    "condition": {"text": "多云" if index == 0 else "晴", "code": "101"},
                    "precipitation": {"probability": 0.05, "type": "none"},
                },
            }
        )
    return {
        "current": {
            "validTime": "2026-12-18T17:00+08:00",
            "condition": {"text": "晴", "code": "100"},
            "temperature": {"value": 5.24, "unit": "°C"},
            "feelsLike": {"value": 2.1, "unit": "°C"},
            "humidity": 0.35,
            "wind": {
                "direction": {"degree": 315, "compass": "nw"},
                "speed": {"value": 4.2, "unit": "m/s"},
                "scale": 3,
            },
            "windGust": {"value": 6.8, "unit": "m/s"},
            "precipitation": {"amount": {"value": 0.0, "unit": "mm"}, "type": "none"},
            "pressure": {"value": 1021.4, "unit": "hPa"},
            "visibility": {"value": 25000, "unit": "m"},
            "cloudCover": 0.05,
            "uvIndex": 2,
        },
        "hourly": {"hours": hours},
        "daily": {"days": days},
        "air": {
            "indexes": [
                {
                    "code": "us-epa",
                    "name": "AQI (US)",
                    "aqi": 46,
                    "aqiDisplay": "46",
                    "level": "1",
                    "category": "Good",
                },
                {
                    "code": "cn-mee",
                    "name": "AQI (CN)",
                    "aqi": 78,
                    "aqiDisplay": "78",
                    "level": "2",
                    "category": "良",
                    "primaryPollutant": {"code": "pm2p5", "name": "PM2.5"},
                    "health": {
                        "effect": "空气质量可接受。",
                        "advice": {
                            "generalPopulation": "极少数异常敏感人群应减少户外活动。",
                            "sensitivePopulation": "极少数异常敏感人群应减少户外活动。",
                        },
                    },
                },
            ],
            "pollutants": [
                {"code": "pm2p5", "concentration": {"value": 32.0, "unit": "μg/m3"}},
                {"code": "pm10", "concentration": {"value": 48.0, "unit": "μg/m3"}},
                {"code": "o3", "concentration": {"value": 45.0, "unit": "μg/m3"}},
                {"code": "co", "concentration": {"value": 0.6, "unit": "mg/m3"}},
            ],
        },
        "alerts": {
            "metadata": {"zeroResult": False},
            "alerts": [
                {
                    "id": "synthetic-1",
                    "senderName": "北京市气象台",
                    "messageType": {"code": "update"},
                    "eventType": {"name": "大风", "code": "1006"},
                    "severity": "moderate",
                    "color": {"code": "blue"},
                    "effectiveTime": "2026-12-18T16:30+08:00",
                    "expireTime": "2026-12-19T16:30+08:00",
                    "headline": "北京市气象台更新大风蓝色预警信号",
                    "description": "预计未来24小时本市大部分地区有4级左右偏北风，阵风7级左右。",
                    "instruction": "1. 关好门窗。\n2. 行人注意尽量少骑自行车。",
                }
            ],
        },
    }


def test_normalize_api_host_accepts_host_or_https_url_and_rejects_unsafe():
    assert qweather.normalize_api_host("abcxyz.qweatherapi.com") == "abcxyz.qweatherapi.com"
    assert qweather.normalize_api_host(" https://AbCxyz.qweatherapi.com/ ") == (
        "abcxyz.qweatherapi.com"
    )
    for bad in ("", "http://abc.qweatherapi.com", "abc.qweatherapi.com/path", "localhost", "a b"):
        with pytest.raises(qweather.QWeatherError):
            qweather.normalize_api_host(bad)


def test_config_requires_every_credential_field_and_accepts_kid_alias():
    env = {
        "QWEATHER_API_HOST": "abcxyz.qweatherapi.com",
        "QWEATHER_KID": "kid-1",
        "QWEATHER_PROJECT_ID": "project-1",
        "QWEATHER_DEVELOPER_ID": "QDEVELOPER",
        "QWEATHER_PRIVATE_KEY": "synthetic-pem",
    }
    config = qweather.load_config(env)
    assert config is not None
    assert config.kid == "kid-1"
    assert qweather.missing_config_fields(env) == []
    alias = dict(env)
    alias.pop("QWEATHER_KID")
    alias["QWEATHER_KEY_ID"] = "kid-alias"
    assert qweather.load_config(alias).kid == "kid-alias"
    missing = dict(env)
    missing.pop("QWEATHER_PRIVATE_KEY")
    assert qweather.load_config(missing) is None
    assert qweather.missing_config_fields(missing) == ["QWEATHER_PRIVATE_KEY"]


def test_private_key_accepts_pasted_jwt_block_escaped_newlines_and_json():
    private_pem, _public = _synthetic_keypair()
    expected = qweather.normalize_private_key(private_pem)
    variants = [
        private_pem,
        "PrivateKey:\n "
        + private_pem.replace("\n", "\n ")
        + "\n\nPublicKey:\n -----BEGIN PUBLIC KEY-----\nAAAA\n-----END PUBLIC KEY-----",
        private_pem.replace("\n", "\\n"),
        json.dumps({"PrivateKey": private_pem}),
    ]
    for raw in variants:
        assert qweather.normalize_private_key(raw) == expected
    with pytest.raises(qweather.QWeatherError):
        qweather.normalize_private_key(
            "-----BEGIN "
            + "OPENSSH PRIVATE KEY"
            + "-----\nAAAA\n-----END "
            + "OPENSSH PRIVATE KEY"
            + "-----"
        )
    with pytest.raises(qweather.QWeatherError):
        qweather.normalize_private_key("")


def test_jwt_header_payload_and_ed25519_signature_match_qweather_spec():
    private_pem, public_key = _synthetic_keypair()
    config = _config(private_pem)
    token = qweather.build_jwt(config, now=1_700_000_000)
    header_part, payload_part, signature_part = token.split(".")
    assert "=" not in token
    assert _decode_part(header_part) == {"alg": "EdDSA", "kid": "SYNTHETIC_KID"}
    assert _decode_part(payload_part) == {
        "iss": "QSYNTHDEV1",
        "sub": "SYNTHETIC_PROJECT",
        "iat": 1_699_999_970,
        "exp": 1_700_000_870,
    }
    signature = base64.urlsafe_b64decode(signature_part + "=" * (-len(signature_part) % 4))
    public_key.verify(signature, f"{header_part}.{payload_part}".encode("ascii"))
    with pytest.raises(qweather.QWeatherError):
        qweather.build_jwt(config, now=1_700_000_000, ttl_seconds=86_401)


def test_fetch_bundle_calls_v1_endpoints_with_jwt_and_handles_partial_failure():
    private_pem, _public = _synthetic_keypair()
    config = _config(private_pem)
    calls = []

    def fake_get(url, **kwargs):
        calls.append((url, kwargs))
        path = url.split("qweatherapi.com", 1)[1]
        if path.startswith("/weather/v1/current/"):
            return SimpleNamespace(status_code=200, json=lambda: {"condition": {"text": "晴"}})
        if path.startswith("/weather/v1/hourly/"):
            return SimpleNamespace(status_code=200, json=lambda: {"hours": []})
        if path.startswith("/weather/v1/daily/"):
            return SimpleNamespace(status_code=200, json=lambda: {"days": []})
        if path.startswith("/airquality/v1/current/"):
            return SimpleNamespace(
                status_code=400,
                json=lambda: {
                    "error": {
                        "status": 400,
                        "title": "Data Not Available",
                        "detail": "No air quality data.",
                    }
                },
            )
        return SimpleNamespace(status_code=200, json=lambda: {"alerts": []})

    client = qweather.QWeatherClient(config, http_get=fake_get, now_fn=lambda: 1_700_000_000)
    bundle = client.fetch_bundle(39.9234, 116.4123)
    assert set(bundle["data"]) == {"current", "hourly", "daily", "alerts"}
    assert "air" in bundle["errors"] and "HTTP 400" in bundle["errors"]["air"]
    by_path = {url.split("qweatherapi.com", 1)[1].split("?")[0]: kwargs for url, kwargs in calls}
    assert set(by_path) == {
        "/weather/v1/current/39.92/116.41",
        "/weather/v1/hourly/39.92/116.41",
        "/weather/v1/daily/39.92/116.41",
        "/airquality/v1/current/39.92/116.41",
        "/weatheralert/v1/current/39.92/116.41",
    }
    for _path, kwargs in by_path.items():
        assert kwargs["headers"]["Authorization"].startswith("Bearer ")
        assert kwargs["headers"]["Accept-Encoding"] == "gzip"
    assert by_path["/weather/v1/hourly/39.92/116.41"]["params"]["hours"] == "24"
    assert by_path["/weather/v1/daily/39.92/116.41"]["params"]["days"] == "7"
    assert by_path["/weather/v1/current/39.92/116.41"]["params"]["localTime"] == "true"
    assert by_path["/airquality/v1/current/39.92/116.41"]["params"] == {"lang": "zh"}


def test_authentication_failures_are_sanitized_and_never_leak_the_private_key():
    private_pem, _public = _synthetic_keypair()
    config = _config(private_pem)

    def fake_get(url, **kwargs):
        return SimpleNamespace(status_code=401, json=lambda: {"error": {"title": "Unauthorized"}})

    client = qweather.QWeatherClient(config, http_get=fake_get, now_fn=lambda: 1_700_000_000)
    with pytest.raises(qweather.QWeatherError) as error:
        client._get_json("/weather/v1/current/39.92/116.41")
    message = str(error.value)
    assert "HTTP 401" in message
    assert "BEGIN PRIVATE KEY" not in message
    assert "Bearer" not in message


def test_fetch_weather_report_raises_when_forecast_endpoints_all_fail():
    private_pem, _public = _synthetic_keypair()
    config = _config(private_pem)

    def fake_get(url, **kwargs):
        return SimpleNamespace(status_code=500, json=lambda: {"error": {"title": "Unknown Error"}})

    with pytest.raises(qweather.QWeatherError, match="天气预报接口均不可用"):
        qweather.fetch_weather_report(
            39.92,
            116.41,
            "北京",
            config=config,
            http_get=fake_get,
            now_fn=lambda: 1_700_000_000,
        )


def test_natural_report_covers_current_hourly_daily_cn_aqi_and_alerts():
    report = qweather.build_natural_report(
        "北京市朝阳区", 39.92, 116.41, _sample_bundle(), now=1_797_584_400
    )
    assert report.startswith("观测点：北京市朝阳区（经纬度 39.9200, 116.4100）")
    current_line = next(line for line in report.splitlines() if line.startswith("【当前天气】"))
    assert (
        current_line
        == "【当前天气】（17:00 观测）晴，气温 5°C（体感 2°C），湿度 35%，西北风 3 级，无降水。"
    )
    # 弱紫外线、正常能见度、气压、云量、小阵风都不进简报
    for noise in ("紫外线", "阵风", "能见度", "气压", "云量"):
        assert noise not in current_line
    assert "【未来24小时预报】气温 5~10°C" in report
    assert "最低在12时前后（5°C），最高在明天上午11时前后（10°C）" in report
    assert "降水概率最高 65%（15时前后，小雨）" in report
    assert "预计15时前后开始" in report
    assert "18时之后逐渐结束" in report
    assert "风向西北风，最大 3 级（12时前后）" in report
    assert (
        "走势：12时 多云 5°C（最低） → 15时 小雨 6°C → 19时 多云 6°C → 明天上午11时 多云 10°C（最高）。"
        in report
    )
    # 不再输出 24 条逐小时流水账，也不重复降水推测
    assert "逐小时：" not in report
    assert "【降水推测】" not in report
    assert "【未来7天预报】" in report
    assert "- 12-18（今天）：晴转多云，-2~8°C。" in report
    assert "- 12-19（明天）：晴，-2~9°C。" in report
    assert "【空气质量】良（AQI 78），首要污染物 PM2.5。" in report
    assert "PM2.5 32" not in report
    assert "健康提示" not in report
    assert "US" not in report
    assert (
        "【天气预警】大风蓝色预警（更新，北京市气象台，12-18 16:30 至 12-19 16:30）："
        "预计未来24小时本市大部分地区有4级左右偏北风，阵风7级左右。" in report
    )
    assert "防御指南" not in report
    assert "数据来源" not in report
    assert "以官方发布为准" not in report


def test_natural_report_marks_zero_alerts_and_partial_unavailability():
    bundle = _sample_bundle()
    bundle["alerts"] = {"metadata": {"zeroResult": True}, "alerts": []}
    del bundle["air"]
    bundle["hourly"] = {"hours": []}
    report = qweather.build_natural_report(
        "北京市朝阳区",
        39.92,
        116.41,
        bundle,
        errors={"air": "HTTP 400：Data Not Available", "hourly": "HTTP 500"},
        now=1_797_584_400,
    )
    assert "【天气预警】当前没有生效中的天气预警。" in report
    assert "【空气质量】CN AQI 暂不可用（HTTP 400：Data Not Available）。" in report
    assert "【未来24小时预报】暂不可用（HTTP 500）。" in report


def test_natural_report_keeps_notable_conditions_compact():
    bundle = _sample_bundle()
    bundle["current"].update(
        {
            "condition": {"text": "中雨"},
            "temperature": {"value": -0.4, "unit": "°C"},
            "feelsLike": {"value": -3.6, "unit": "°C"},
            "humidity": 0.93,
            "uvIndex": 7,
            "visibility": {"value": 1800, "unit": "m"},
            "precipitation": {"amount": {"value": 4.2, "unit": "mm"}, "type": "rain"},
            "wind": {
                "direction": {"compass": "n"},
                "speed": {"value": 9.5, "unit": "m/s"},
                "scale": 5,
            },
            "windGust": {"value": 15.2, "unit": "m/s"},
        }
    )
    bundle["air"]["indexes"][1].update(
        {
            "aqi": 168,
            "aqiDisplay": "168",
            "level": "4",
            "category": "中度污染",
            "health": {
                "effect": "进一步加剧易感人群症状。",
                "advice": {"generalPopulation": "减少户外运动。"},
            },
        }
    )
    bundle["daily"]["days"][0]["daytime"]["wind"]["scale"] = 6
    bundle["daily"]["days"][0]["uvIndexMax"] = 8
    bundle["daily"]["days"][0]["daytime"]["precipitation"]["probability"] = 0.7
    report = qweather.build_natural_report("北京市朝阳区", 39.92, 116.41, bundle, now=1_797_584_400)
    assert (
        "【当前天气】（17:00 观测）中雨，气温 0°C（体感 -4°C），湿度 93%，北风 5 级，"
        "阵风 15 m/s，当前有雨（4.2 mm），能见度 1.8 km，紫外线指数 7（强）。" in report
    )
    assert (
        "【空气质量】中度污染（AQI 168），首要污染物 PM2.5。进一步加剧易感人群症状。建议：减少户外运动。"
        in report
    )
    assert (
        "- 12-18（今天）：晴转多云，-2~8°C，白天西北风 6 级，降水概率 70%，紫外线指数 8（很强）。"
        in report
    )


def test_alert_summary_drops_repeated_lead_and_truncates():
    bundle = _sample_bundle()
    bundle["alerts"]["alerts"][0].update(
        {
            "eventType": {"name": "低温", "code": "1005"},
            "color": {"code": "blue"},
            "messageType": {"code": "alert"},
            "headline": "安徽省气象台发布低温蓝色预警",
            "senderName": "安徽省气象台",
            "description": (
                "安徽省气象台2026年12月19日18时00分发布低温蓝色预警。"
                "受冷空气持续影响，预计20-22日全省大部分地区将出现持续低温天气，"
                "日最低气温较常年同期将偏低5～7℃，部分地区有道路结冰。"
            ),
            "instruction": "1. 政府及相关部门按照职责做好防御低温准备工作。2. 公众外出加强防寒保暖。",
        }
    )
    report = qweather.build_natural_report("安徽省合肥市", 31.82, 117.25, bundle, now=1_797_584_400)
    alert_line = next(line for line in report.splitlines() if line.startswith("【天气预警】"))
    assert alert_line.startswith(
        "【天气预警】低温蓝色预警（安徽省气象台，12-18 16:30 至 12-19 16:30）：受冷空气持续影响"
    )
    assert "安徽省气象台2026年" not in alert_line
    assert "防御指南" not in alert_line
    assert len(alert_line) < 200
