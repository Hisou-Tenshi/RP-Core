# SPDX-License-Identifier: AGPL-3.0-only
from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pytest

from rp_core import full_runtime as host
from rp_core import full_service as service
from rp_core.data_init import initialize_data
from rp_core.legacy import write_json
from rp_core.persona_export import export_persona
from rp_core.protocol import RPCError
from rp_core.settings import load_runtime


@pytest.fixture
def root(tmp_path):
    initialize_data(tmp_path, driver="tenshi-v1")
    write_json(
        tmp_path / "identity.json",
        {"allowed_user_ids": [1], "telegram": {"chat_id": 1, "allowed_chat_ids": [1]}},
    )
    return tmp_path


def test_full_config_is_public_and_has_maintenance():
    config = load_runtime(Path(__file__).parents[1] / "config/runtime/full.json")
    assert config["engine"] == "full"
    assert set(config["maintenance_seconds"]) == {
        "summary",
        "archive",
        "cleanup",
        "probe",
        "daily-backup",
        "weekly-backup",
    }


def test_prepare_keeps_existing_database_and_history(root):
    (root / "data").mkdir()
    database = root / "data/tenshi_memory.db"
    database.write_bytes(b"existing binary data: do not rebuild")
    history = root / "data/tenshi_log.json"
    history.write_text('[{"existing":true}]')
    before = database.read_bytes(), history.read_bytes()
    host.prepare(root)
    assert (database.read_bytes(), history.read_bytes()) == before
    assert not (root / ".rp").exists()


def test_full_layout_refuses_native_or_custom_binding(root):
    write_json(root / "io.json", {"schema_version": 1, "driver": "native"})
    with pytest.raises(RPCError, match="canonical"):
        host.validate_layout(root)
    write_json(
        root / "io.json",
        {"schema_version": 1, "driver": "tenshi-v1", "files": {"memory": "other.db"}},
    )
    with pytest.raises(RPCError, match="canonical"):
        host.validate_layout(root)


def test_view_uses_public_code_without_private_imports(root):
    (root / "src").mkdir()
    (root / "src/tenshi_reply.py").write_text('raise RuntimeError("private code must not run")')
    with host.view(root) as workspace:
        assert (workspace / "src").resolve() == (host.CODE / "src").resolve()
        assert (workspace / "data").resolve() == root / "data"
        assert not (workspace / ".env").exists()
        assert not (workspace / ".git").exists()
        (workspace / "new-notes").write_text('[{"id":"synthetic"}]')
        (workspace / "new-notes").replace(workspace / "Tenshi.json")
    assert json.loads((root / "Tenshi.json").read_text()) == [{"id": "synthetic"}]


def test_symlink_escape_is_rejected(root):
    (root / "logs").symlink_to(root.parent)
    with pytest.raises(RPCError):
        host.validate_layout(root)


def test_calling_aliases_and_schedule_payload(root, monkeypatch):
    monkeypatch.setenv("TG_TOKEN", "synthetic-telegram")
    monkeypatch.setenv("TENSHI_BOT_ACTION_TOKEN", "synthetic-repo-token")
    monkeypatch.setenv("GH_REPO", "example/private")
    env = host.environment(
        root,
        root,
        shadow=False,
        payload={
            "file_ids": [{"file_id": "synthetic"}],
            "reply_to": {"text": "quoted"},
            "scheduled_force": True,
            "note": "synthetic schedule",
            "schedule_id": "wake-1",
            "schedule_nsfw": True,
            "trigger_at_ms": 123,
        },
    )
    assert env["TELEGRAM_TOKEN"] == "synthetic-telegram"  # noqa: S105
    assert env["GITHUB_TOKEN"] == "synthetic-repo-token"  # noqa: S105
    assert env["REPO_NAME"] == "example/private"
    assert json.loads(env["MSG_FILE_IDS"])[0]["file_id"] == "synthetic"
    assert env["PERCEPTION_SCHEDULED_FORCE"] == "true"
    assert env["PERCEPTION_SCHEDULE_ID"] == "wake-1"
    assert env["PERCEPTION_SCHEDULE_NSFW"] == "true"
    assert env["PERCEPTION_SCHEDULE_NOTE"] == "synthetic schedule"
    assert env["ADMIN_ID"] == "1"


def test_shadow_neutralizes_telegram_and_schedule_sync(root, monkeypatch):
    monkeypatch.setenv("TG_TOKEN", "never-use-this-token")
    monkeypatch.setenv("PERCEPTION_SCHEDULE_SYNC_URL", "https://example.invalid")
    env = host.environment(root, root, shadow=True)
    assert env["TELEGRAM_TOKEN"] != "never-use-this-token"  # noqa: S105
    assert not env["PERCEPTION_SCHEDULE_SYNC_URL"]
    assert env["RP_SHADOW"] == "1"


def test_live_default_is_disabled(root, monkeypatch):
    monkeypatch.delenv("RP_ALLOW_LIVE", raising=False)
    with pytest.raises(RPCError, match="cutover"):
        host.run_full(root, "reply")


def test_persona_export_never_executes_private_code(tmp_path):
    source = tmp_path / "persona.py"
    marker = tmp_path / "executed"
    source.write_text(
        'PERSONA_CARD = "Synthetic card"' + chr(10) + f'open({str(marker)!r}, "w").write("unsafe")'
    )
    assert export_persona(source)["instructions"] == "Synthetic card"
    assert not marker.exists()


def test_runtime_logs_redact_keys(root):
    (root / "logs").mkdir()
    log = root / "logs/test.log"
    log.write_text("before synthetic-secret-key after")
    host.sanitize_logs(root, {"MODEL_API_KEY": "synthetic-secret-key"})
    assert log.read_text() == "before [REDACTED] after"


def queue(root, identifier="a", message_id=1):
    write_json(
        root / f"inbox/{identifier}.json",
        {
            "full_task": "reply",
            "legacy_payload": {
                "text": "synthetic message",
                "user_id": 1,
                "chat_id": 1,
                "msg_id": message_id,
                "date": 1,
            },
        },
    )


def test_queue_processes_once_and_orders_numeric_messages(root, monkeypatch):
    monkeypatch.setenv("RP_ALLOW_LIVE", "1")
    queue(root, "a", 10)
    queue(root, "b", 2)
    calls = []
    monkeypatch.setattr(
        service,
        "run_full",
        lambda root, task, payload, **kwargs: calls.append(payload["msg_id"]) or {"status": "sent"},
    )
    config = {"persistence": {"driver": "local"}}
    assert service.run_queue(root, config)["processed"] == 2
    assert calls == [2, 10]
    assert service.run_queue(root, config)["processed"] == 0


def test_queue_prioritizes_reply_before_other_events(root, monkeypatch):
    monkeypatch.setenv("RP_ALLOW_LIVE", "1")
    queue(root, "reply", 10)
    write_json(
        root / "inbox/probe.json",
        {"full_task": "probe", "legacy_payload": {"date": 0, "msg_id": "1"}},
    )
    calls = []

    def run(root, task, payload, **kwargs):
        calls.append(task)
        return {"status": "sent" if task == "reply" else "completed"}

    monkeypatch.setattr(service, "run_full", run)
    result = service.run_queue(root, {"persistence": {"driver": "local"}})
    assert result["processed"] == 2
    assert calls == ["reply", "probe"]


def test_queue_failure_requires_reconciliation(root, monkeypatch):
    monkeypatch.setenv("RP_ALLOW_LIVE", "1")
    queue(root)

    def fail(*args, **kwargs):
        raise RuntimeError("synthetic failure after possible delivery")

    monkeypatch.setattr(service, "run_full", fail)
    config = {"persistence": {"driver": "local"}}
    assert service.run_queue(root, config)["quarantined"] == 1
    # The ambiguous event is isolated once, then only reported as skipped: the
    # same reconciliation debt must not fail every scheduled run forever.
    assert service.run_queue(root, config)["quarantined"] == 1
    receipt = next((root / ".rp/full-receipts").glob("*.json"))
    assert json.loads(receipt.read_text())["status"] == "quarantined"
    write_json(root / "inbox/probe.json", {"full_task": "probe", "legacy_payload": {}})
    calls = []

    def succeed(root, task, **kwargs):
        calls.append(task)
        return {"status": "completed"}

    monkeypatch.setattr(service, "run_full", succeed)
    config["maintenance_seconds"] = {"cleanup": 60}
    result = service.run_queue(root, config)
    assert result["processed"] == 1
    assert result["quarantined"] == 0
    assert result["skipped"] == 1
    assert calls == ["probe", "cleanup"]


@pytest.mark.parametrize(("configured", "expected"), [("1500", 750), ("300", 300), ("nan", 750)])
def test_summary_host_reserves_time_for_finalization(root, monkeypatch, configured, expected):
    host.prepare(root)
    monkeypatch.setenv("RP_ALLOW_LIVE", "1")
    monkeypatch.setenv("LOG_UPDATE_SOFT_TIMEOUT_SECONDS", configured)
    monkeypatch.setattr(host, "dependency_status", lambda: {"synthetic": True})

    class Process:
        def __init__(self, *args, env, **kwargs):
            assert float(env["LOG_UPDATE_SOFT_TIMEOUT_SECONDS"]) == expected

        def wait(self, *, timeout):
            assert timeout == 1500
            return host.SUMMARY_DEFERRED_EXIT

    monkeypatch.setattr(host.subprocess, "Popen", Process)
    assert host.run_full(root, "summary")["status"] == "deferred"


@pytest.mark.parametrize(("written", "expected"), [("true", True), ("false", False)])
def test_summary_archive_completed_comes_from_this_runs_cursor_output(
    root, monkeypatch, written, expected
):
    host.prepare(root)
    monkeypatch.setenv("RP_ALLOW_LIVE", "1")
    monkeypatch.setattr(host, "dependency_status", lambda: {"synthetic": True})
    # Stale output from an earlier wake must not make a pruning-only run look complete.
    outputs = root / "logs/runtime-outputs.txt"
    outputs.parent.mkdir(parents=True, exist_ok=True)
    outputs.write_text("updated=true\ncommitted=true\n", encoding="utf-8")

    class Process:
        def __init__(self, *args, env, **kwargs):
            self.env = env

        def wait(self, *, timeout):
            with open(self.env["GITHUB_OUTPUT"], "a", encoding="utf-8") as handle:
                handle.write(f"updated={written}\n")
            return 0

    monkeypatch.setattr(host.subprocess, "Popen", Process)
    result = host.run_full(root, "summary")
    assert result["status"] == "completed"
    assert result["archive_completed"] is expected


def test_maintenance_saves_summary_progress_without_advancing_its_schedule(root, monkeypatch):
    monkeypatch.setenv("RP_ALLOW_LIVE", "1")
    monkeypatch.setattr(service, "merge_staging", lambda root: None)
    monkeypatch.setattr(service, "overdue_tasks", lambda root, config: [])
    ledger = root / ".rp/maintenance.json"
    write_json(ledger, {"summary": 1})
    states = iter(["deferred", "skipped", "completed"])
    saved = []

    def run(root, task, **kwargs):
        if task == "summary":
            status = next(states)
            write_json(root / "data/summary_cursor.json", {"status": status})
            return {"status": status}
        return {"status": "completed"}

    def persist(root, branch, *, task, message=None):
        saved.append((task, json.loads(ledger.read_text())["summary"]))
        if task == "summary":
            assert (root / "data/summary_cursor.json").is_file()

    monkeypatch.setattr(service, "run_full", run)
    monkeypatch.setattr(service, "persist", persist)
    config = {
        "persistence": {"driver": "git"},
        "maintenance_seconds": {"summary": 10800, "cleanup": 86400},
    }
    result = service.run_queue(root, config)
    assert result["deferred"] == 1 and result["failed"] == 0
    assert saved == [("summary", 1), ("cleanup", 1)]
    assert service.run_queue(root, config)["skipped"] == 1
    assert saved[-1] == ("summary", 1)
    assert service.run_queue(root, config)["deferred"] == 0
    assert saved[-1][0] == "summary" and saved[-1][1] > 1


def test_queued_summary_can_resume_without_spending_failure_attempts(root, monkeypatch):
    monkeypatch.setenv("RP_ALLOW_LIVE", "1")
    monkeypatch.setattr(service, "overdue_tasks", lambda root, config: [])
    write_json(root / "inbox/summary.json", {"full_task": "summary"})
    outcomes = iter(["deferred"] * 4 + ["completed"])
    monkeypatch.setattr(service, "run_full", lambda *a, **kw: {"status": next(outcomes)})
    config = {"persistence": {"driver": "local"}, "maintenance_seconds": {"summary": 10800}}
    for _ in range(4):
        result = service.run_queue(root, config)
        assert result["deferred"] == 1 and result["failed"] == 0
    assert service.run_queue(root, config, event_id="summary")["processed"] == 1


def test_summary_skip_in_maintenance_does_not_count_as_failure(root, monkeypatch):
    monkeypatch.setenv("RP_ALLOW_LIVE", "1")
    monkeypatch.setattr(service, "overdue_tasks", lambda root, config: [])
    ledger = root / ".rp/maintenance.json"
    write_json(ledger, {"summary": 1})
    service.record_task_health(root, "summary", ok=False)
    outcomes = iter(["skipped", "skipped", "completed"])
    monkeypatch.setattr(service, "run_full", lambda *a, **kw: {"status": next(outcomes)})
    config = {"persistence": {"driver": "local"}, "maintenance_seconds": {"summary": 10800}}

    for _ in range(2):
        result = service.run_queue(root, config)
        assert result["skipped"] == 1 and result["failed"] == 0
        health = service.load_task_health(root)["summary"]
        assert health["consecutive_failures"] == 1
        assert json.loads(ledger.read_text())["summary"] == 1

    result = service.run_queue(root, config)
    assert result["skipped"] == 0 and result["failed"] == 0
    assert service.load_task_health(root)["summary"]["consecutive_failures"] == 0
    assert json.loads(ledger.read_text())["summary"] > 1


def test_forced_summary_skip_waits_for_allowed_wake_without_failure_alert(root, monkeypatch):
    monkeypatch.setenv("RP_ALLOW_LIVE", "1")
    service.record_task_health(root, "summary", ok=False)
    service.record_task_health(root, "summary", ok=False)
    alerts = []
    monkeypatch.setattr(service, "alert", lambda level, title, body: alerts.append((level, title)))
    outcomes = iter(["skipped", "completed"])
    calls = []

    def execute(root, task, payload, **kwargs):
        calls.append((task, kwargs))
        return {"status": next(outcomes)}

    monkeypatch.setattr(service, "execute", execute)
    config = {"persistence": {"driver": "local"}, "maintenance_seconds": {"summary": 10800}}

    first = service.run_queue(root, config)
    assert first["skipped"] == 1 and first["failed"] == 0
    assert calls == [("summary", {"remote": False, "branch": "main", "force": True})]
    assert service.load_task_health(root)["summary"]["consecutive_failures"] == 2
    assert all(title != "强制补跑未完成：summary" for _, title in alerts)
    assert ("warning", "任务连续两日未成功，开始强制补跑") in alerts

    second = service.run_queue(root, config)
    assert second["forced"] == ["summary"] and second["failed"] == 0
    assert calls[-1][1]["force"] is True
    assert service.load_task_health(root)["summary"]["consecutive_failures"] == 0


def test_queued_summary_skip_stays_pending_without_recording_failure(root, monkeypatch):
    monkeypatch.setenv("RP_ALLOW_LIVE", "1")
    monkeypatch.setattr(service, "overdue_tasks", lambda root, config: [])
    write_json(root / "inbox/summary.json", {"full_task": "summary"})
    outcomes = iter(["skipped", "completed"])
    monkeypatch.setattr(service, "run_full", lambda *a, **kw: {"status": next(outcomes)})
    config = {"persistence": {"driver": "local"}, "maintenance_seconds": {"summary": 10800}}
    receipt = root / ".rp/full-receipts" / (hashlib.sha256(b"summary").hexdigest() + ".json")

    first = service.run_queue(root, config)
    assert first["deferred"] == 1 and first["processed"] == 0
    assert json.loads(receipt.read_text())["status"] == "deferred"
    assert json.loads(receipt.read_text())["attempts"] == 0
    assert "summary" not in service.load_task_health(root)

    second = service.run_queue(root, config)
    assert second["processed"] == 1
    assert json.loads(receipt.read_text())["status"] == "completed"


def test_unauthorized_event_never_reaches_model(root, monkeypatch):
    monkeypatch.setenv("RP_ALLOW_LIVE", "1")
    queue(root)
    write_json(root / "identity.json", {"allowed_user_ids": []})
    with pytest.raises(RPCError, match="authorize"):
        service.run_queue(root, {"persistence": {"driver": "local"}})


def test_public_source_manifest_matches_published_bytes():
    manifest = json.loads((host.CODE / "source-manifest.json").read_text())
    assert len(manifest["files"]) == 59
    for item in manifest["files"]:
        assert hashlib.sha256((host.CODE / item["path"]).read_bytes()).hexdigest() == item.get(
            "reviewed_sha256", item["published_sha256"]
        )


def test_legacy_cache_refuses_executable_pickle(tmp_path):
    import io

    from rp_core.compat_runtime.src._rp_cache import load

    # GLOBAL builtins.eval must be refused before any reducer is invoked.
    payload = b"cbuiltins" + bytes([10]) + b"eval" + bytes([10]) + b"."
    with pytest.raises(Exception, match="Non-data pickle"):
        load(io.BytesIO(payload))


def test_legacy_numpy_cache_roundtrips_without_reembedding():
    import io
    import pickle

    from rp_core.compat_runtime.src._rp_cache import load

    np = pytest.importorskip("numpy")
    cache = {
        "format": 2,
        "model": "synthetic",
        "dim": 2,
        "embeddings": {"sample": np.array([1, 2], dtype=np.float32)},
    }
    for protocol in (3, 4, 5):
        result = load(io.BytesIO(pickle.dumps(cache, protocol=protocol)))
        assert result["model"] == cache["model"]
        np.testing.assert_array_equal(result["embeddings"]["sample"], cache["embeddings"]["sample"])


def test_persistence_uses_private_recovery_branch_after_main_failure(root, monkeypatch):
    from types import SimpleNamespace

    (root / "data").mkdir(exist_ok=True)
    (root / "data/tenshi_log.json").write_text("[]", encoding="utf-8")
    commands = []

    def fake(command, **kwargs):
        commands.append(command)
        if command[:2] == ["git", "rev-parse"]:
            return SimpleNamespace(returncode=0, stdout=str(root).encode())
        if command[:3] == ["git", "status", "--porcelain=v1"]:
            return SimpleNamespace(returncode=0, stdout=b" M data/tenshi_log.json\0")
        if command[0] == "git":
            return SimpleNamespace(returncode=0, stdout=b"")
        tier = command[command.index("--tier") + 1]
        return SimpleNamespace(returncode=1 if tier == "reply" else 0)

    monkeypatch.setattr(service.subprocess, "run", fake)
    with pytest.raises(RPCError) as error:
        service.persist(root)
    assert error.value.code == "persistence_staged"
    assert commands[-1][commands[-1].index("--tier") + 1] == "edge"


def test_real_shallow_private_git_persistence(root, monkeypatch):
    import subprocess

    monkeypatch.setenv("GIT_TERMINAL_PROMPT", "0")

    def git(*args, cwd=root):
        return subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True).stdout

    remote = root.parent / (root.name + "-origin.git")
    git("init", "--bare", str(remote))
    git("init", "-b", "main")
    git("config", "user.name", "Synthetic author")
    git("config", "user.email", "synthetic@example.invalid")
    git("add", ".")
    git("commit", "-m", "Synthetic data")
    git("remote", "add", "origin", str(remote))
    git("push", "origin", "main")
    shallow = root.parent / (root.name + "-shallow")
    git("clone", "--depth", "1", "--branch", "main", remote.as_uri(), str(shallow))
    assert git("rev-parse", "--is-shallow-repository", cwd=shallow).strip() == b"true"
    write_json(shallow / ".rp/synthetic.json", {"preserved": True})
    service.persist(shallow)
    stored = git("--git-dir", str(remote), "show", "main:.rp/synthetic.json")
    assert json.loads(stored) == {"preserved": True}


@pytest.fixture
def private_remote(root, monkeypatch):
    import subprocess

    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(root.parent / (root.name + ".gitconfig")))
    monkeypatch.setenv("GIT_TERMINAL_PROMPT", "0")
    monkeypatch.setenv("RP_ALLOW_LIVE", "1")
    remote = root.parent / (root.name + ".git")

    def git(*args, cwd=root):
        return subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True).stdout

    git("init", "--bare", "-b", "main", str(remote))
    git("init", "-b", "main")
    git("config", "user.name", "Synthetic writer")
    git("config", "user.email", "writer@example.invalid")
    git("remote", "add", "origin", remote.as_uri())
    (root / "logs").mkdir(exist_ok=True)
    for filename in (
        "git-sync.log",
        "merge-staging.log",
        "runtime-outputs.txt",
        "full-process.log",
    ):
        (root / "logs" / filename).write_text("base\n")
    git("add", ".")
    git("commit", "-m", "base")
    git("push", "origin", "main")
    runner = root.parent / (root.name + "-runner")
    git("clone", "--depth", "1", remote.as_uri(), str(runner))
    return git, runner


def test_weather_persist_rebases_without_dirty_sync_outputs(root, private_remote):
    git, runner = private_remote
    write_json(runner / "data/weather_context.json", {"fresh": True})
    (runner / "logs/full-process.log").write_text("base\nweather\n")
    write_json(root / "inbox/queued.json", {"new": True})
    for filename in ("git-sync.log", "runtime-outputs.txt", "full-process.log"):
        (root / "logs" / filename).write_text("base\nreply\n")
    git("add", ".")
    git("commit", "-m", "reply")
    git("push", "origin", "main")
    service.persist(runner, task="weather")
    git("fetch", "origin", "main")
    assert json.loads(git("show", "origin/main:data/weather_context.json")) == {"fresh": True}
    assert json.loads(git("show", "origin/main:inbox/queued.json")) == {"new": True}
    assert git("show", "origin/main:logs/full-process.log") == b"base\nreply\nweather\n"
    assert git("show", "origin/main:logs/runtime-outputs.txt") == b"base\nreply\n"
    assert not git("ls-files", "-u", cwd=runner)
    assert not git("stash", "list", cwd=runner)
    assert not git("ls-remote", "origin", "bot-staging/*")


@pytest.mark.parametrize("conflict", [False, True])
def test_shallow_recovery_fetches_unseen_branch_and_guards_state(root, private_remote, conflict):
    git, runner = private_remote
    branch = "bot-staging/recovery"
    write_json(root / "data/weather_context.json", {"fresh": True})
    (root / "logs/merge-staging.log").write_text("base\nweather\n")
    git("add", ".")
    git("commit", "-m", "recovery")
    tip = git("rev-parse", "HEAD").decode().strip()
    git("push", "origin", f"HEAD:refs/heads/{branch}")
    git("checkout", "-B", "main", "origin/main")
    write_json(root / "inbox/queued.json", {"new": True})
    if conflict:
        write_json(root / "data/weather_context.json", {"newer": True})
    (root / "logs/merge-staging.log").write_text("base\nreply\n")
    git("add", ".")
    git("commit", "-m", "reply")
    git("push", "origin", "main")
    assert not git("branch", "-r", "--list", f"origin/{branch}", cwd=runner)
    if conflict:
        with pytest.raises(RPCError, match="reconciliation failed"):
            service.merge_staging(runner)
        assert git("ls-remote", "origin", branch).startswith(tip.encode())
        assert not git("ls-files", "-u", cwd=runner)
        assert json.loads(git("show", "origin/main:data/weather_context.json")) == {"newer": True}
        return
    assert service.merge_staging(runner) == {"reconciled": True}
    git("fetch", "origin", "main")
    git("merge-base", "--is-ancestor", tip, "origin/main")
    assert json.loads(git("show", "origin/main:inbox/queued.json")) == {"new": True}
    assert git("show", "origin/main:logs/merge-staging.log") == b"base\nreply\nweather\n"
    assert not git("ls-remote", "origin", branch)


def test_persist_timeout_is_reported_as_persistence_failure(root, monkeypatch):
    import subprocess
    from types import SimpleNamespace

    (root / "data").mkdir(exist_ok=True)
    (root / "data/tenshi_log.json").write_text("[]", encoding="utf-8")

    def fake(command, **kwargs):
        if command[:2] == ["git", "rev-parse"]:
            return SimpleNamespace(returncode=0, stdout=str(root).encode())
        if command[:2] == ["git", "diff"]:
            return SimpleNamespace(returncode=0, stdout=b"")
        if command[:3] == ["git", "status", "--porcelain=v1"]:
            return SimpleNamespace(returncode=0, stdout=b" M data/tenshi_log.json\0")
        raise subprocess.TimeoutExpired(command, kwargs.get("timeout", 600))

    monkeypatch.setattr(service.subprocess, "run", fake)
    with pytest.raises(RPCError) as error:
        service.persist(root)
    assert error.value.code == "persistence_failed"
    assert error.value.retryable is True


def test_forced_catch_up_preserves_concurrent_inbox_events(tmp_path):
    import importlib.util
    import subprocess
    import sys

    spec = importlib.util.spec_from_file_location(
        "rp_git_sync_force_test", host.CODE / "scripts/tenshi_git_sync.py"
    )
    sync = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = sync
    spec.loader.exec_module(sync)

    def git(*args, cwd):
        return subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True).stdout

    remote = tmp_path / "origin.git"
    git("init", "--bare", str(remote), cwd=tmp_path)
    writer = tmp_path / "writer"
    writer.mkdir()
    git("init", "-b", "main", cwd=writer)
    git("config", "user.name", "Synthetic writer", cwd=writer)
    git("config", "user.email", "writer@example.invalid", cwd=writer)
    (writer / "inbox").mkdir()
    (writer / "data").mkdir()
    (writer / "data/summary.json").write_text('{"v":1}', encoding="utf-8")
    (writer / "inbox/old.json").write_text('{"id":"old"}', encoding="utf-8")
    git("add", ".", cwd=writer)
    git("commit", "-m", "base", cwd=writer)
    git("remote", "add", "origin", str(remote), cwd=writer)
    git("push", "origin", "main", cwd=writer)

    runner = tmp_path / "runner"
    git("clone", "--depth", "1", "--branch", "main", remote.as_uri(), str(runner), cwd=tmp_path)
    git("config", "user.name", "Synthetic runner", cwd=runner)
    git("config", "user.email", "runner@example.invalid", cwd=runner)
    (runner / "data/summary.json").write_text('{"v":2}', encoding="utf-8")
    git("add", "data/summary.json", cwd=runner)
    git("commit", "-m", "forced summary", cwd=runner)

    (writer / "inbox/event.json").write_text('{"id":"event"}', encoding="utf-8")
    git("add", "inbox/event.json", cwd=writer)
    git("commit", "-m", "queue event", cwd=writer)
    git("push", "origin", "main", cwd=writer)

    repo = sync._setup_repo(runner, identity=("Synthetic runner", "runner@example.invalid"))
    assert sync.push_direct(repo, "main", tier="reply", force=True)
    stored_event = git("--git-dir", str(remote), "show", "main:inbox/event.json", cwd=tmp_path)
    stored_summary = git("--git-dir", str(remote), "show", "main:data/summary.json", cwd=tmp_path)
    assert json.loads(stored_event) == {"id": "event"}
    assert json.loads(stored_summary) == {"v": 2}


def test_shadow_reply_checks_nested_legacy_history(monkeypatch):
    def fake(root, task, **kwargs):
        write_json(
            root / "data/tenshi_log.json",
            [
                {
                    "conversation_id": "1",
                    "chat_history": [{"msg_id": "1", "bot_answer": "Synthetic reply"}],
                }
            ],
        )
        (root / "logs").mkdir(exist_ok=True)
        (root / "logs/shadow-delivery.jsonl").write_text('{"method":"send_message"}')
        return {"status": "completed"}

    monkeypatch.setattr(host, "run_full", fake)
    result = host.synthetic_shadow(task="reply")
    assert result["status"] == "completed"
    assert result["delivery_captured"] is True
    assert result["real_telegram_calls"] == 0


def test_shadow_diagnostics_never_return_private_log_excerpts(tmp_path):
    (tmp_path / "logs").mkdir()
    (tmp_path / "logs/process.log").write_text(
        "Synthetic private prompt and credential: keep-private; APITimeoutError"
    )
    result = host.shadow_diagnostics(tmp_path)
    assert result == ["APITimeoutError", "TimeoutError"]
    assert "keep-private" not in json.dumps(result)


def test_shadow_captures_direct_http_streaming_and_blocks_real_dns(tmp_path):
    import os
    import subprocess
    import sys

    pytest.importorskip("telegram")
    trace = tmp_path / "trace.jsonl"
    code = """
import json, requests, socket
r = requests.post('https://api.telegram.org/bot1:synthetic/sendMessage', json={'chat_id':1,'text':'synthetic'})
r.raise_for_status()
assert r.json()['ok'] is True
try:
    socket.getaddrinfo('api.telegram.org',443)
except OSError:
    blocked=True
else:
    blocked=False
print(json.dumps({'blocked':blocked, 'fake_url':r.url.startswith('https://shadow.invalid/')}))
"""
    result = subprocess.run(
        [sys.executable, "-c", code],
        env={
            **os.environ,
            "PYTHONPATH": str(host.CODE / "src"),
            "RP_SHADOW": "1",
            "RP_UNIT_TESTS": "1",
            "RP_SHADOW_TRACE": str(trace),
        },
        check=True,
        capture_output=True,
        text=True,
    )
    assert json.loads(result.stdout) == {"blocked": True, "fake_url": True}
    assert json.loads(trace.read_text())["method"] == "sendMessage"


def test_probe_summary_never_exposes_route_keys_or_urls(monkeypatch):
    def fake(root, task, **kwargs):
        write_json(
            root / "data/provider_health.json",
            {
                "providers": {
                    "claude": {
                        "enabled": True,
                        "paths": {
                            "private-route": {
                                "ok": True,
                                "key_masked": "keep-private",
                                "base_url": "keep-private",
                            }
                        },
                    },
                    "private-provider": {"enabled": True, "paths": {}},
                }
            },
        )
        return {"status": "completed"}

    monkeypatch.setattr(host, "run_full", fake)
    result = host.synthetic_shadow(task="probe")
    assert result["providers"] == {
        "claude": {"enabled": True, "available_paths": 1, "checked_paths": 1}
    }
    assert "keep-private" not in json.dumps(result)
    assert "private-provider" not in json.dumps(result)
