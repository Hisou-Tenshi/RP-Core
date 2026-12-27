# SPDX-License-Identifier: AGPL-3.0-only
"""Weather snapshot, provider routing and refresh-task tests using an isolated sandbox."""

from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
import time
from pathlib import Path

import pytest

from rp_core import full_runtime as host
from rp_core import full_service as service
from rp_core import identity
from rp_core.data_init import initialize_data
from rp_core.legacy import write_json

ROOT = Path(__file__).resolve().parents[1]
COMPAT_SRC = ROOT / "src/rp_core/compat_runtime/src"


def _synthetic_private_key() -> str:
    pytest.importorskip("cryptography")
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric import ed25519

    key = ed25519.Ed25519PrivateKey.generate()
    return key.private_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PrivateFormat.PKCS8,
        encryption_algorithm=serialization.NoEncryption(),
    ).decode("ascii")


def _qweather_env(private_pem: str) -> dict[str, str]:
    return {
        "QWEATHER_API_HOST": "abcxyz.qweatherapi.com",
        "QWEATHER_KID": "SYNTHETIC_KID",
        "QWEATHER_PROJECT_ID": "SYNTHETIC_PROJECT",
        "QWEATHER_DEVELOPER_ID": "QSYNTHDEV1",
        "QWEATHER_PRIVATE_KEY": private_pem,
    }


def _write_sandbox(root: Path, *, kb: dict, weather_defaults: dict | None = None) -> bytes:
    (root / "data").mkdir(parents=True)
    (root / "logs").mkdir()
    card = {"id": "tenshi", "name": "天子", "instructions": "合成测试角色"}
    if weather_defaults is not None:
        card["weather_defaults"] = weather_defaults
    (root / "character.json").write_text(json.dumps(card, ensure_ascii=False), encoding="utf-8")
    (root / "Tenshi.json").write_text("[]", encoding="utf-8")
    (root / "data/tenshi_log.json").write_text("[]", encoding="utf-8")
    kb_bytes = json.dumps(kb, ensure_ascii=False).encode("utf-8")
    (root / "data/knowledge_base.json").write_bytes(kb_bytes)
    return kb_bytes


def _run_sandbox(
    root: Path, kb_bytes: bytes, script: str, extra_env: dict[str, str] | None = None
) -> subprocess.CompletedProcess:
    pytest.importorskip("requests")
    pytest.importorskip("cryptography")
    env = {
        key: value
        for key, value in os.environ.items()
        if not any(part in key.upper() for part in ("KEY", "TOKEN", "SECRET", "PASSWORD"))
    }
    env.update(
        {
            "RP_RUNTIME_ROOT": str(root),
            "RP_CHARACTER_PATH": str(root / "character.json"),
            "RP_EXTERNAL_PERSISTENCE": "1",
            "RP_KB_BASE_SHA": hashlib.sha256(kb_bytes).hexdigest(),
            "RP_SHADOW": "1",
            "RP_UNIT_TESTS": "1",
            "ADMIN_ID": "1",
            "PYTHONPATH": str(COMPAT_SRC),
            "PYTHONDONTWRITEBYTECODE": "1",
        }
    )
    if extra_env:
        env.update(extra_env)
    return subprocess.run(
        [sys.executable, "-c", script],
        cwd=root,
        env=env,
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )


def _assert_ok(result: subprocess.CompletedProcess) -> str:
    assert result.returncode == 0, result.stdout + "\n" + result.stderr
    return result.stdout


def test_weather_task_is_registered_with_unique_commit_identity():
    assert "weather" in service.TASKS
    assert identity.plan("weather") == ("system:maintenance", "天候", "天气快照已刷新")
    titles = set()
    for task in service.TASKS:
        _role, category, event = identity.plan(task)
        titles.add(f"{category}｜{event}")
    assert len(titles) == len(service.TASKS)


def test_weather_task_runs_refresh_script_without_full_dependency_extra(tmp_path, monkeypatch):
    pytest.importorskip("requests")
    pytest.importorskip("cryptography")
    root = tmp_path / "private"
    initialize_data(root, driver="tenshi-v1")
    monkeypatch.setenv("RP_ALLOW_LIVE", "1")
    monkeypatch.setattr(host, "dependency_status", lambda: {})
    captured = {}

    class Process:
        def __init__(self, command, *, env, **kwargs):
            captured["command"] = command
            captured["env"] = env

        def wait(self, *, timeout):
            assert timeout == 1500
            return 0

    monkeypatch.setattr(host.subprocess, "Popen", Process)
    result = host.run_full(root, "weather")
    assert result["status"] == "completed"
    assert captured["command"][-1].endswith("src/weather_refresh.py")
    assert captured["env"]["RP_ACTIVE_TASK"] == "weather"


def test_snapshot_is_persisted_and_served_without_live_requests(tmp_path):
    now = int(time.time())
    kb = {
        "user_location": {
            "latitude": 39.92,
            "longitude": 116.41,
            "place_name": "北京市朝阳区",
            "recorded_at": now - 600,
        }
    }
    kb_bytes = _write_sandbox(tmp_path, kb=kb)
    script = f"""
import json, os
from pathlib import Path
import qweather, weather_utils

now = {now}
assert weather_utils._preferred_provider(39.92, 116.41) == "qweather"
assert weather_utils._preferred_provider(34.8, 135.5) == "openweather"
assert weather_utils._preferred_provider(22.32, 114.17) == "openweather"
calls = []
def fake_fetch(lat, lon, label, **kwargs):
    calls.append((round(lat, 2), round(lon, 2), label))
    return "LIVE-QWEATHER-REPORT"
qweather.fetch_weather_report = fake_fetch

snapshot = weather_utils.refresh_weather_snapshot(now=now)
assert snapshot["provider"] == "qweather"
assert snapshot["mainland_china"] is True
assert snapshot["location"] == {{
    "latitude": 39.92,
    "longitude": 116.41,
    "place_label": "北京市朝阳区",
    "source": "knowledge_base.user_location",
    "recorded_at": {now - 600},
}}
path = Path(weather_utils.weather_snapshot_path())
assert path == Path(os.environ["RP_RUNTIME_ROOT"]) / "data/weather_context.json"
saved = json.loads(path.read_text(encoding="utf-8"))
assert saved["schema_version"] == 1
assert saved["report"] == "LIVE-QWEATHER-REPORT"
assert saved["generated_at"] == now
assert len(calls) == 1

# Both perception and reply layers read the same fresh snapshot; no new requests.
assert weather_utils.get_weather_report(39.92, 116.41, "北京市朝阳区") == "LIVE-QWEATHER-REPORT"
assert weather_utils.get_weather_report(39.92, 116.41, "北京市朝阳区") == "LIVE-QWEATHER-REPORT"
assert len(calls) == 1

# A moved observation point invalidates the snapshot and falls back to a live fetch.
assert weather_utils.get_weather_report(31.23, 121.47, "上海市") == "LIVE-QWEATHER-REPORT"
assert calls[-1] == (31.23, 121.47, "上海市")
assert len(calls) == 2

# A stale snapshot also falls back to a live fetch.
os.environ["WEATHER_SNAPSHOT_MAX_AGE_SECONDS"] = "60"
saved["generated_at"] = now - 120
path.write_text(json.dumps(saved, ensure_ascii=False), encoding="utf-8")
assert weather_utils.get_weather_report(39.92, 116.41, "北京市朝阳区") == "LIVE-QWEATHER-REPORT"
assert len(calls) == 3

# Non-mainland locations stay on OpenWeather and never call QWeather.
assert weather_utils.get_weather_report(34.8, 135.5, "大阪箕面市").startswith("（天气数据获取失败")
assert len(calls) == 3
print("snapshot-ok")
"""
    result = _run_sandbox(tmp_path, kb_bytes, script, _qweather_env(_synthetic_private_key()))
    assert "snapshot-ok" in _assert_ok(result)


def test_refresh_keeps_old_location_record_without_expiry(tmp_path):
    now = int(time.time())
    recorded_at = now - 30 * 86400
    kb = {
        "user_location": {
            "latitude": 39.92,
            "longitude": 116.41,
            "place_name": "北京市朝阳区",
            "recorded_at": recorded_at,
        }
    }
    defaults = {
        "WEATHER_DEFAULT_LAT": 31.23,
        "WEATHER_DEFAULT_LON": 121.47,
        "WEATHER_DEFAULT_PLACE_LABEL": "上海市（默认）",
    }
    kb_bytes = _write_sandbox(tmp_path, kb=kb, weather_defaults=defaults)
    script = f"""
import qweather, weather_utils
calls = []
def fake_fetch(lat, lon, label, **kwargs):
    calls.append((lat, lon, label))
    return "OLD-LOCATION-REPORT"
qweather.fetch_weather_report = fake_fetch
snapshot = weather_utils.refresh_weather_snapshot(now={now})
assert snapshot["provider"] == "qweather"
assert snapshot["location"]["latitude"] == 39.92
assert snapshot["location"]["longitude"] == 116.41
assert snapshot["location"]["place_label"] == "北京市朝阳区"
assert snapshot["location"]["source"] == "knowledge_base.user_location"
assert snapshot["location"]["recorded_at"] == {recorded_at}
assert calls == [(39.92, 116.41, "北京市朝阳区")]
print("old-location-ok")
"""
    result = _run_sandbox(tmp_path, kb_bytes, script, _qweather_env(_synthetic_private_key()))
    assert "old-location-ok" in _assert_ok(result)


def test_refresh_uses_character_weather_defaults_when_no_location_record(tmp_path):
    now = int(time.time())
    defaults = {
        "WEATHER_DEFAULT_LAT": 39.92,
        "WEATHER_DEFAULT_LON": 116.41,
        "WEATHER_DEFAULT_PLACE_LABEL": "北京市朝阳区",
    }
    kb_bytes = _write_sandbox(tmp_path, kb={}, weather_defaults=defaults)
    script = f"""
import qweather, weather_utils, user_location
calls = []
def fake_fetch(lat, lon, label, **kwargs):
    calls.append((lat, lon, label))
    return "观测点：北京市朝阳区（经纬度 39.9200, 116.4100）\\n【当前天气】晴。"
qweather.fetch_weather_report = fake_fetch
assert user_location.resolve_for_dialogue() == "（未提供）"
snapshot = weather_utils.refresh_weather_snapshot(now={now})
assert snapshot["location"]["latitude"] == 39.92
assert snapshot["location"]["longitude"] == 116.41
assert snapshot["location"]["place_label"] == "北京市朝阳区"
assert snapshot["location"]["source"] == "character.weather_defaults"
assert snapshot["location"]["recorded_at"] is None
assert calls == [(39.92, 116.41, "北京市朝阳区")]
report = weather_utils.get_weather_report(39.92, 116.41, "北京市朝阳区")
assert "定位更新于" not in report.splitlines()[0]
print("defaults-ok")
"""
    result = _run_sandbox(tmp_path, kb_bytes, script, _qweather_env(_synthetic_private_key()))
    assert "defaults-ok" in _assert_ok(result)


def test_location_age_annotation_is_dynamic_in_dialogue_and_weather(tmp_path):
    now = int(time.time())
    recorded_at = now - 63 * 86400
    kb = {
        "user_location": {
            "latitude": 39.92,
            "longitude": 116.41,
            "place_name": "北京市朝阳区",
            "recorded_at": recorded_at,
        }
    }
    kb_bytes = _write_sandbox(tmp_path, kb=kb)
    script = f"""
import json, os, time
from datetime import datetime, timedelta, timezone
from pathlib import Path
import qweather, weather_utils, user_location

now = {now}
recorded_at = {recorded_at}
fixed_now = datetime(2026, 12, 18, 17, 0, 0, tzinfo=timezone(timedelta(hours=8)))
stamp = fixed_now.timestamp()
cases = [
    (30, "刚刚"),
    (300, "不到 1 小时前"),
    (3 * 3600, "3 小时前"),
    (2 * 86400, "2 天前"),
    (10 * 86400, "1 周前"),
    (63 * 86400, "2 个月前"),
    (400 * 86400, "1 年前"),
    (800 * 86400, "2 年前"),
]
for seconds, expected in cases:
    actual = user_location.format_location_age(stamp - seconds, now=fixed_now)
    assert actual == expected, (seconds, actual, expected)

loc = user_location.load_user_location()
assert loc is not None
assert user_location.is_weather_location_active(loc) is True
assert user_location.is_dialogue_location_active(loc) is True
lat, lon, label = user_location.resolve_for_weather()
assert (round(lat, 2), round(lon, 2)) == (39.92, 116.41)
assert label == "北京市朝阳区"
assert user_location.resolve_for_dialogue() == "北京市朝阳区（定位更新于 2 个月前）"

qweather.fetch_weather_report = (
    lambda *a, **k: "观测点：北京市朝阳区（经纬度 39.9200, 116.4100）\\n【当前天气】晴。"
)
snapshot = weather_utils.refresh_weather_snapshot(now=now)
assert snapshot["location"]["source"] == "knowledge_base.user_location"
assert snapshot["location"]["recorded_at"] == recorded_at
stored = json.loads(Path(weather_utils.weather_snapshot_path()).read_text(encoding="utf-8"))
assert "定位更新于" not in stored["report"]
report = weather_utils.get_weather_report(39.92, 116.41, "北京市朝阳区")
assert report.splitlines()[0] == "观测点：北京市朝阳区（经纬度 39.9200, 116.4100；定位更新于 2 个月前）", report

kb_path = Path(os.environ["RP_RUNTIME_ROOT"]) / "data/knowledge_base.json"
kb = json.loads(kb_path.read_text(encoding="utf-8"))
kb["user_location"]["recorded_at"] = int(time.time()) - 3 * 3600
kb_path.write_text(json.dumps(kb, ensure_ascii=False), encoding="utf-8")
report2 = weather_utils.get_weather_report(39.92, 116.41, "北京市朝阳区")
assert report2.splitlines()[0] == "观测点：北京市朝阳区（经纬度 39.9200, 116.4100；定位更新于 3 小时前）", report2
lat2, lon2, label2, location_line = weather_utils.resolve_location_for_perception("1")
assert (round(lat2, 2), round(lon2, 2), label2) == (39.92, 116.41, "北京市朝阳区")
assert location_line == "北京市朝阳区（定位更新于 3 小时前）"
print("age-ok")
"""
    result = _run_sandbox(tmp_path, kb_bytes, script, _qweather_env(_synthetic_private_key()))
    assert "age-ok" in _assert_ok(result)


def test_refresh_outside_mainland_persists_openweather_snapshot(tmp_path):
    now = int(time.time())
    kb = {
        "user_location": {
            "latitude": 34.8,
            "longitude": 135.5,
            "place_name": "大阪箕面市",
            "recorded_at": now - 60,
        }
    }
    kb_bytes = _write_sandbox(tmp_path, kb=kb)
    script = f"""
import weather_utils
calls = []
def fake_openweather(lat, lon, label):
    calls.append((lat, lon, label))
    return "LIVE-OWM-REPORT"
weather_utils._get_openweather_report = fake_openweather
snapshot = weather_utils.refresh_weather_snapshot(now={now})
assert snapshot["provider"] == "openweather"
assert snapshot["mainland_china"] is False
assert snapshot["location"]["source"] == "knowledge_base.user_location"
assert len(calls) == 1
assert weather_utils.get_weather_report(34.8, 135.5, "大阪箕面市") == "LIVE-OWM-REPORT"
assert len(calls) == 1
print("owm-ok")
"""
    result = _run_sandbox(tmp_path, kb_bytes, script, {"OWM_API_KEY": "synthetic-owm"})
    assert "owm-ok" in _assert_ok(result)


def test_weather_refresh_skips_cleanly_when_no_provider_is_configured(tmp_path):
    kb = {
        "user_location": {
            "latitude": 39.92,
            "longitude": 116.41,
            "place_name": "北京市朝阳区",
            "recorded_at": int(time.time()) - 60,
        }
    }
    kb_bytes = _write_sandbox(tmp_path, kb=kb)
    script = """
import weather_refresh
raise SystemExit(weather_refresh.main())
"""
    result = _run_sandbox(tmp_path, kb_bytes, script)
    output = _assert_ok(result)
    assert '"status": "skipped"' in output
    assert not (tmp_path / "data/weather_context.json").exists()


def test_refresh_reports_missing_qweather_credentials_inside_mainland(tmp_path):
    now = int(time.time())
    kb = {
        "user_location": {
            "latitude": 39.92,
            "longitude": 116.41,
            "place_name": "北京市朝阳区",
            "recorded_at": now - 60,
        }
    }
    kb_bytes = _write_sandbox(tmp_path, kb=kb)
    script = f"""
import weather_utils
try:
    weather_utils.refresh_weather_snapshot(now={now})
except weather_utils.WeatherNotConfigured as error:
    message = str(error)
    assert "QWEATHER_API_HOST" in message
    assert "QWEATHER_PRIVATE_KEY" in message
    assert "OWM_API_KEY" in message
else:
    raise AssertionError("expected WeatherNotConfigured")
print("missing-ok")
"""
    result = _run_sandbox(tmp_path, kb_bytes, script)
    assert "missing-ok" in _assert_ok(result)


def test_openweather_report_is_compact_natural_language(tmp_path):
    now = int(time.time())
    kb = {
        "user_location": {
            "latitude": 34.8,
            "longitude": 135.5,
            "place_name": "大阪箕面市",
            "recorded_at": now - 60,
        }
    }
    kb_bytes = _write_sandbox(tmp_path, kb=kb)
    script = f"""
import weather_utils

class FakeResponse:
    def __init__(self, status_code, payload):
        self.status_code = status_code
        self._payload = payload
    def json(self):
        return self._payload

now = {now}

def fake_get(url, **kwargs):
    if "onecall" in url:
        return FakeResponse(200, {{
            "current": {{"temp": 18.4, "feels_like": 17.2, "humidity": 62, "wind_speed": 3.2, "uvi": 0, "weather": [{{"description": "晴", "main": "Clear"}}]}},
            "daily": [
                {{"dt": now, "temp": {{"min": 12.2, "max": 20.6}}, "weather": [{{"description": "晴"}}], "pop": 0.05}},
                {{"dt": now + 86400, "temp": {{"min": 10.1, "max": 19.4}}, "weather": [{{"description": "多云"}}], "pop": 0.35}},
                {{"dt": now + 2 * 86400, "temp": {{"min": 8.6, "max": 16.2}}, "weather": [{{"description": "小雨"}}], "pop": 0.7}},
            ],
            "minutely": [{{"dt": now + 600, "precipitation": 0.5}}, {{"dt": now + 1200, "precipitation": 0.0}}],
            "alerts": [{{"event": "大风蓝色预警", "description": "预计未来24小时本市大部分地区有4级左右偏北风，阵风7级左右。请注意防范。"}}],
        }})
    return FakeResponse(500, {{}})

weather_utils.requests.get = fake_get
weather_utils.OWM_API_KEY = "synthetic-owm"
report = weather_utils._get_openweather_report(34.8, 135.5, "大阪箕面市")
lines = report.splitlines()
assert lines[0] == "观测点：大阪箕面市（经纬度 34.8000, 135.5000）", lines
assert lines[1] == "【当前天气】晴，气温 18°C（体感 17°C），风速 3.2 m/s。", lines[1]
assert lines[2] == "【今日天气】晴，12~21°C。", lines[2]
assert lines[3].startswith("【降水推测】预计降水在 ") and "分钟级" not in lines[3], lines[3]
assert lines[4] == "【未来两天】明天 多云 10~19°C；后天 小雨 9~16°C。", lines[4]
assert lines[5] == "【天气预警】", lines[5]
assert lines[6] == "- 大风蓝色预警：预计未来24小时本市大部分地区有4级左右偏北风，阵风7级左右。请注意防范。", lines[6]
for noise in ("（实时）", "日汇总", "⚠️", "紫外线指数 0"):
    assert noise not in report, noise

def fake_legacy(url, **kwargs):
    if "/weather?" in url:
        return FakeResponse(200, {{"main": {{"temp": 18.4, "humidity": 62}}, "weather": [{{"description": "晴"}}]}})
    return FakeResponse(200, {{"list": [{{"dt": now + index * 10800, "weather": [{{"description": "多云"}}], "main": {{"temp": 18 - index}}}} for index in range(8)]}})

weather_utils.requests.get = fake_legacy
legacy = weather_utils._get_legacy_weather(34.8, 135.5, "大阪箕面市")
legacy_lines = legacy.splitlines()
assert legacy_lines[1] == "【当前天气】晴，气温 18°C，湿度 62%。", legacy_lines[1]
assert legacy_lines[2].startswith("【逐时预报】") and legacy_lines[2].count("；") == 5, legacy_lines[2]
assert "（3 小时粒度）" not in legacy
print("owm-compact-ok")
"""
    result = _run_sandbox(tmp_path, kb_bytes, script, {"OWM_API_KEY": "synthetic-owm"})
    assert "owm-compact-ok" in _assert_ok(result)


def test_weather_snapshot_persists_to_private_git_with_weather_title(tmp_path, monkeypatch):
    import subprocess as subprocess_module

    monkeypatch.setenv("GIT_TERMINAL_PROMPT", "0")

    def git(*args, cwd=None):
        return subprocess_module.run(
            ["git", *args], cwd=cwd, check=True, capture_output=True
        ).stdout

    root = tmp_path / "private"
    initialize_data(root, driver="tenshi-v1")
    write_json(
        root / "data/weather_context.json",
        {"schema_version": 1, "provider": "qweather", "generated_at": 1, "report": "合成天气"},
    )
    remote = tmp_path / "private-origin.git"
    git("init", "--bare", str(remote))
    git("init", "-b", "main", cwd=root)
    git("config", "user.name", "Synthetic author", cwd=root)
    git("config", "user.email", "synthetic@example.invalid", cwd=root)
    git("add", ".", cwd=root)
    git("commit", "-m", "Synthetic data", cwd=root)
    git("remote", "add", "origin", str(remote), cwd=root)
    git("push", "origin", "main", cwd=root)
    shallow = tmp_path / "private-shallow"
    git("clone", "--depth", "1", "--branch", "main", remote.as_uri(), str(shallow))
    write_json(
        shallow / "data/weather_context.json",
        {"schema_version": 1, "provider": "qweather", "generated_at": 2, "report": "新天气快照"},
    )
    service.persist(shallow, "main", task="weather")
    stored = git("--git-dir", str(remote), "show", "main:data/weather_context.json")
    assert json.loads(stored)["report"] == "新天气快照"
    log = subprocess_module.run(
        ["git", "--git-dir", str(remote), "log", "-1", "--pretty=%s", "main"],
        capture_output=True,
        check=False,
    )
    assert log.returncode == 0, log.stderr.decode()
    assert "天候｜天气快照已刷新" in log.stdout.decode()
