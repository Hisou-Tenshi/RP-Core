# SPDX-License-Identifier: AGPL-3.0-only
import hashlib
import io
import json
import zipfile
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
    asset = {}
    uploads = []

    def github(env, path, *, method="GET", payload=None, **kwargs):
        if path == "repos/example/private":
            return {"private": env["private"], "full_name": "example/private"}
        if "/releases/tags/rp-core-archive-" in path:
            return {"id": 42, "assets": [asset]} if asset else None
        if path.endswith("/releases"):
            return {"id": 42}
        assert method == "POST" and "releases/42/assets?name=" in path
        with zipfile.ZipFile(io.BytesIO(payload)) as z:
            assert z.namelist() == ["inbox/old.json"]
            assert z.read("inbox/old.json") == old.read_bytes()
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
    assert old.exists()
    asset["digest"] = "sha256:" + hashlib.sha256(uploads[0]).hexdigest()
    assert maintenance.cleanup(root, env=env, now=now)["events_removed"] == 1
    assert len(uploads) == 1 and not old.exists()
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
