# SPDX-License-Identifier: AGPL-3.0-only
import hashlib
import io
import json
import zipfile
from datetime import datetime
from pathlib import Path

import pytest

from rp_core import full_runtime as host
from rp_core import maintenance, summary_digest
from rp_core.data_init import initialize_data
from rp_core.legacy import write_json
from rp_core.protocol import RPCError
from rp_core.storage import SYSTEM_FILES, migrate_system, system_dir


def test_migration_and_backup(tmp_path):
    root = tmp_path / "private"
    initialize_data(root, driver="tenshi-v1")
    assert system_dir(root) == root / "data"
    for name in SYSTEM_FILES:
        write_json(root / "data" / name, {"name": name})
    write_json(root / "data/knowledge_base.json", {"preserve": True})
    assert migrate_system(root) == len(SYSTEM_FILES)
    assert migrate_system(root) == 0
    assert (root / "data/knowledge_base.json").exists()
    assert system_dir(root) == root / "system"
    with host.view(root) as view:
        env = host.environment(root, view, shadow=True)
        assert Path(env["RP_SYSTEM_DIR"]) == root / "system"
        assert not (view / "system").exists()
        assert Path(env["PROVIDER_HEALTH_PATH"]) == root / "system/provider_health.json"
    assert summary_digest.snapshot(root)["summary_cursor"] == {"name": "summary_cursor.json"}
    maintenance.build_backup(root, tmp_path / "snapshot.zip")
    with zipfile.ZipFile(tmp_path / "snapshot.zip") as snapshot:
        for name in SYSTEM_FILES:
            assert not (root / "data" / name).exists()
            assert json.loads(snapshot.read("system/" + name)) == {"name": name}
    write_json(root / "data/summary_cursor.json", {"conflict": True})
    with pytest.raises(RPCError):
        migrate_system(root)
    (root / "system/escape").symlink_to(tmp_path)
    with pytest.raises(RPCError):
        host.validate_layout(root)


def test_archive_only_completed_with_stable_age_and_verified_private_asset(tmp_path, monkeypatch):
    root = tmp_path
    now = 1_800_000_000
    for key, status, stamp in [
        ("old", "completed", now - 7 * 86400),
        ("recent", "completed", now - 100),
        ("unknown", "completed", None),
        ("quarantine", "quarantined", 1),
        ("running", "running", 1),
        ("retry", "retryable_failure", 1),
        ("pending", None, None),
    ]:
        write_json(root / f"inbox/{key}.json", {"event": {"id": "id-" + key}})
        if status:
            receipt = hashlib.sha256(("id-" + key).encode()).hexdigest()
            write_json(
                root / ".rp/full-receipts" / (receipt + ".json"),
                {"task": "reply", "status": status, "updated_at": stamp, "event_id": "id-" + key},
            )
    write_json(root / "inbox/attachments.json", {"file": "downloads/1600000000_pending.png"})
    for name in ("1600000000_pending.png", "1799999999_new.jpg", "unknown.png"):
        write_json(root / "downloads" / name, {})
    old = root / "inbox/old.json"
    assert maintenance.archive_candidates(root, now) == [old]
    original = root / "downloads/1700000000_photo.jpg"
    original.write_bytes(b"photo")
    preview = original.with_name(original.name + ".vision.jpg")
    preview.write_bytes(b"generated")
    asset = {}
    uploads = []

    def github(env, path, *, method="GET", payload=None, **kwargs):
        if path == "repos/example/private":
            return {"private": env["private"], "full_name": "example/private"}
        if "/releases/tags/rp-media-2023-W46" in path:
            return {"id": 42, "tag_name": "rp-media-2023-W46", "assets": [asset]} if asset else None
        if path.endswith("/releases"):
            assert payload["tag_name"] == "rp-media-2023-W46"
            assert "永久保存" in payload["name"]
            return {"id": 42, **payload}
        assert method == "POST" and "releases/42/assets?name=" in path
        with zipfile.ZipFile(io.BytesIO(payload)) as z:
            assert z.namelist() == ["downloads/1700000000_photo.jpg", "manifest.json"]
            assert z.read(z.namelist()[0]) == original.read_bytes()
            assert json.loads(z.read("manifest.json"))["files"] == [
                {
                    "path": "downloads/1700000000_photo.jpg",
                    "size": 5,
                    "sha256": hashlib.sha256(b"photo").hexdigest(),
                }
            ]
        uploads.append(payload)
        asset.update(state="uploaded", size=len(payload), digest="wrong", name=path.split("=")[1])
        return asset

    monkeypatch.setattr(maintenance, "_github", github)
    env = {"REPO_NAME": "example/private", "private": False}
    with pytest.raises(RPCError, match="private"):
        maintenance.cleanup(root, env=env, now=now)
    assert not uploads
    env["private"] = True
    with pytest.raises(RPCError, match="verification"):
        maintenance.cleanup(root, env=env, now=now)
    assert old.exists() and original.exists() and preview.exists()
    asset["digest"] = "sha256:" + hashlib.sha256(uploads[0]).hexdigest()
    assert maintenance.cleanup(root, env=env, now=now)["events_removed"] == 1
    assert len(uploads) == 1 and not old.exists()
    assert not original.exists() and not preview.exists()
    assert len(list((root / ".rp/full-receipts").glob("*.json"))) == 6
    assert maintenance.cleanup(root, env=env, now=now)["events_removed"] == 0


def test_deferred_archive_keeps_event_pending(tmp_path, monkeypatch):
    from rp_core import full_service

    initialize_data(tmp_path, driver="tenshi-v1")
    monkeypatch.setenv("RP_ALLOW_LIVE", "1")
    write_json(tmp_path / "inbox/test.json", {"full_task": "archive"})
    monkeypatch.setattr(full_service, "run_full", lambda *a, **kw: {"status": "deferred"})
    stats = full_service.run_queue(tmp_path, {"persistence": {"driver": "local"}}, event_id="test")
    assert stats["deferred"] == 1 and not stats["processed"]
    receipt = next((tmp_path / ".rp/full-receipts").glob("*.json"))
    value = json.loads(receipt.read_bytes())
    assert value["status"] == "deferred" and value["attempts"] == 0


def test_inbox_only_cleanup_never_creates_release(tmp_path, monkeypatch):
    write_json(tmp_path / "inbox/finished.json", {"full_task": "summary"})
    key = hashlib.sha256(b"finished").hexdigest()
    write_json(
        tmp_path / ".rp/full-receipts" / (key + ".json"),
        {
            "event_id": "finished",
            "task": "summary",
            "status": "completed",
            "updated_at": 1,
        },
    )
    monkeypatch.setattr(maintenance, "_github", lambda *a, **kw: pytest.fail("unexpected upload"))
    assert maintenance.cleanup(tmp_path, env={}, now=900000)["events_removed"] == 1
    assert not (tmp_path / "inbox/finished.json").exists()


def test_attachment_retention_rolls_at_beijing_monday_across_iso_year(tmp_path):
    last_monday = int(datetime.fromisoformat("2025-12-29T00:00:00+08:00").timestamp())
    this_monday = int(datetime.fromisoformat("2026-01-05T00:00:00+08:00").timestamp())
    downloads = tmp_path / "downloads"
    downloads.mkdir()
    older = downloads / f"{last_monday - 7 * 86400 - 1}_older.jpg"
    two_weeks_ago = downloads / f"{last_monday - 0.5}_two_weeks_ago.jpg"
    last_week = downloads / f"{last_monday}_last_week.jpg"
    this_week = downloads / f"{this_monday}_this_week.jpg"
    for path in (older, two_weeks_ago, last_week, this_week):
        path.touch()

    assert maintenance.archive_candidates(tmp_path, this_monday - 0.5) == [older]
    assert maintenance.archive_candidates(tmp_path, this_monday) == [older, two_weeks_ago]
    assert maintenance.archive_candidates(tmp_path, this_monday + 7 * 86400 - 0.5) == [
        older,
        two_weeks_ago,
    ]
    assert maintenance.archive_candidates(tmp_path, this_monday + 7 * 86400) == [
        older,
        two_weeks_ago,
        last_week,
    ]


def test_attachment_week_is_local_and_crosses_iso_year(tmp_path, monkeypatch):
    boundary = int(datetime.fromisoformat("2025-12-29T00:00:00+08:00").timestamp())
    (tmp_path / "downloads").mkdir()
    old = tmp_path / f"downloads/{boundary - 1}_a.mp4"
    new = tmp_path / f"downloads/{boundary}_b.jpg.vision.jpg"
    old.write_bytes(b"one")
    new.write_bytes(b"two")
    groups = {}

    def save(root, env, paths, week):
        groups[week] = paths
        if week == "2026-W01":
            raise RPCError("cleanup_failed", "stopped")

    monkeypatch.setattr(maintenance, "_upload_archive", save)
    with pytest.raises(RPCError, match="stopped"):
        maintenance.cleanup(tmp_path, env={}, now=boundary + 86400 * 14)
    assert groups == {"2025-W52": [old], "2026-W01": [new]}
    assert old.is_file() and new.is_file()


def test_rotation_retries_across_pages_and_never_touches_media(tmp_path, monkeypatch):
    asset = {
        "name": "rp-private-state.zip",
        "state": "uploaded",
        "size": 12,
        "digest": "sha256:" + "a" * 64,
    }
    deleted = []

    def github(env, path, *, method="GET", **kwargs):
        if method == "DELETE":
            deleted.append(path)
            return None
        if path == "repos/example/private":
            return {"private": True, "full_name": "example/private"}
        if "/releases/tags/" in path:
            return {"assets": [asset]}
        if "/git/ref/" in path:
            return {"object": {}}
        if path.endswith("&page=1"):
            return [{"tag_name": "rp-media-2025-W01", "assets": [asset], "id": 9}] * 100
        assert path.endswith("&page=2")
        return [
            {"tag_name": f"rp-core-weekly-2026-W0{w}", "assets": [asset], "id": w}
            for w in range(1, 6)
        ] + [
            {
                "tag_name": "rp-core-weekly-2025-W52",
                "assets": [asset, {"name": "permanent.zip"}],
                "id": 42,
            },
            {"tag_name": "rp-core-weekly-2026-W06", "assets": [], "id": 43},
            {"tag_name": "rp-core-daily-2025-01-01", "assets": [asset], "id": 44},
            {"tag_name": "rp-core-archive-2024-01-01", "assets": [asset], "id": 45},
        ]

    monkeypatch.setattr(maintenance, "_github", github)
    result = maintenance.backup(tmp_path, {"REPO_NAME": "example/private"}, weekly=True)
    assert result["status"] == "already_completed"
    assert deleted == [
        "repos/example/private/releases/1",
        "repos/example/private/git/refs/tags/rp-core-weekly-2026-W01",
    ]


def test_backup_wake_uses_the_tag_calendar_and_respects_custom_intervals():
    from rp_core.full_service import maintenance_due

    monday = datetime.fromisoformat("2025-12-29T00:00:00+00:00").timestamp()
    for task, seconds in (("daily-backup", 86400), ("weekly-backup", 604800)):
        assert maintenance_due(task, seconds, monday - 30, monday + 10)
        assert not maintenance_due(task, seconds, monday, monday + 10)
        assert not maintenance_due(task, 60, monday - 30, monday + 10)
    assert not maintenance_due("cleanup", 86400, monday - 30, monday + 10)


def test_bad_backup_digest_never_retires_a_prior_snapshot(tmp_path, monkeypatch):
    calls = []

    def github(env, path, *, method="GET", payload=None, **kw):
        calls.append((path, method))
        if path == "repos/example/private":
            return {"full_name": "example/private", "private": True}
        if "/releases/tags/" in path:
            return None
        if path.endswith("/releases"):
            assert "轮换日备" in payload["name"]
            return {"id": 12, "assets": []}
        if method == "POST":
            return {
                "state": "uploaded",
                "id": 55,
                "size": len(payload),
                "digest": "sha256:" + "0" * 64,
            }
        return None

    monkeypatch.setattr(maintenance, "_github", github)
    with pytest.raises(RPCError, match="confirmed"):
        maintenance.backup(tmp_path, {"REPO_NAME": "example/private"})
    assert [p for p, m in calls if m == "DELETE"] == ["repos/example/private/releases/assets/55"]
