# SPDX-License-Identifier: AGPL-3.0-only
"""Public queue, authorization and persistence for the complete roleplay engine."""

from __future__ import annotations

import hashlib
import os
import shutil
import subprocess
import sys
import tempfile
import time
import uuid
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path

from rp_core import identity, summary_digest
from rp_core.full_runtime import CODE, environment, run_full, sanitize_logs, validate_layout
from rp_core.legacy import write_json
from rp_core.mail import cf_mail_address, cf_mail_configured, send_cf_email
from rp_core.protocol import EVENT, RPCError, validate
from rp_core.settings import IDENTITY_SCHEMA, load_io, read_json

TASKS = (
    "reply",
    "perception",
    "force-perception",
    "summary",
    "archive",
    "cleanup",
    "probe",
    "daily-backup",
    "weekly-backup",
    "weather",
)

# Escalation: after two missed cycles a task runs first, ignores its quiet-window
# gate, gets the full process timeout and may resolve a Git conflict by force.
PRIORITY = {
    "summary": 0,
    "archive": 1,
    "weekly-backup": 2,
    "daily-backup": 3,
    "cleanup": 4,
    "probe": 5,
}
ESCALATION_SECONDS = {
    "summary": 2 * 86400,
    "archive": 21 * 86400,
    "weekly-backup": 21 * 86400,
    "daily-backup": 3 * 86400,
    "cleanup": 3 * 86400,
    "probe": 3 * 86400,
}
FORCED_TIMEOUT = 5400  # 90 minutes; the worker's cron slots are hours apart.


def maintenance_due(task: str, interval: int, last: float, now: float) -> bool:
    """Match the standard backup tag period even when a scheduled wake runs late."""
    if (task, interval) in (("daily-backup", 86400), ("weekly-backup", 604800)):
        pattern = "%G-W%V" if task == "weekly-backup" else "%Y-%m-%d"
        return datetime.fromtimestamp(last, UTC).strftime(pattern) != datetime.fromtimestamp(
            now, UTC
        ).strftime(pattern)
    return now - last >= interval


def _porcelain_paths(status: bytes) -> list[str]:
    """Decode changed paths from Git's NUL-delimited porcelain-v1 output."""
    records = status.split(b"\0")
    paths = []
    index = 0
    while index < len(records):
        record = records[index]
        index += 1
        if len(record) < 4:
            continue
        state = record[:2].decode("ascii", errors="ignore")
        paths.append(record[3:].decode("utf-8", errors="surrogateescape"))
        if "R" in state or "C" in state:
            if index < len(records) and records[index]:
                paths.append(records[index].decode("utf-8", errors="surrogateescape"))
            index += 1
    return paths


def _logs_only(paths: list[str]) -> bool:
    return bool(paths) and all(path == "logs" or path.startswith("logs/") for path in paths)


def _task_health_path(root: Path) -> Path:
    return root / ".rp/task-health.json"


def load_task_health(root: Path) -> dict:
    value = read_json(_task_health_path(root), {})
    return value if isinstance(value, dict) else {}


def record_task_health(root: Path, task: str, *, ok: bool):
    health = load_task_health(root)
    entry = health.get(task) if isinstance(health.get(task), dict) else {}
    entry["last_success" if ok else "last_failure"] = time.time()
    entry["consecutive_failures"] = 0 if ok else int(entry.get("consecutive_failures", 0)) + 1
    entry["updated_at"] = time.time()
    health[task] = entry
    write_json(_task_health_path(root), health)


def overdue_tasks(root: Path, config: dict) -> list[str]:
    """Tasks with two consecutive unsuccessful cycles, highest priority first.

    Two rounds rather than two calendar days: with the Cloudflare scheduler the
    wake cadence is fixed, so "two missed wakes" is the reliable signal that a
    task needs the unconditional third-round catch-up.
    """
    health = load_task_health(root)
    due = []
    for task in config.get("maintenance_seconds", {}):
        if task not in ESCALATION_SECONDS:
            continue
        entry = health.get(task) if isinstance(health.get(task), dict) else {}
        if int(entry.get("consecutive_failures", 0)) >= 2:
            due.append(task)
    return sorted(due, key=lambda task: PRIORITY.get(task, 99))


def _cf_mail_address(value: str, default_name: str) -> dict:
    """Cloudflare Email Sending REST API 的地址对象：``{"address": ..., "name": ...}``。"""
    return cf_mail_address(value, default_name)


def _alert_email(level: str, subject: str, body: str):
    if not cf_mail_configured():
        return
    sender_name = (os.environ.get(f"CF_EMAIL_FROM_NAME_{level.upper()}") or "").strip() or (
        "天子·严重" if level == "critical" else "天子·警告"
    )
    send_cf_email(from_name=sender_name, subject=subject, body=body, to_name="大小姐")


def _summary_before(root: Path, task: str) -> dict | None:
    if task != "summary":
        return None
    try:
        return summary_digest.snapshot(root)
    except Exception as error:
        print(f"::warning title=卷宗摘要快照失败::{type(error).__name__}: {error}", flush=True)
        return None


def _summary_commit_title(task: str) -> str | None:
    if task != "summary":
        return None
    _, category, event = identity.plan(task)
    return identity.title(category, event)


def _summary_prepare(
    root: Path, task: str, before: dict | None, result, *, commit_title: str | None = None
):
    if task != "summary" or before is None or not isinstance(result, dict):
        return None
    try:
        return summary_digest.prepare(root, before, result, commit_title=commit_title)
    except Exception as error:
        print(f"::warning title=卷宗摘要邮件生成失败::{type(error).__name__}: {error}", flush=True)
        return None


def _summary_send(root: Path, task: str, ticket) -> None:
    if task != "summary" or not ticket:
        return
    try:
        outcome = summary_digest.deliver(ticket)
        if outcome.get("sent"):
            print(f"[summary-digest] 已发送：{outcome.get('subject')}", flush=True)
    except Exception as error:
        print(f"::warning title=卷宗摘要邮件发送失败::{type(error).__name__}: {error}", flush=True)


def alert(level: str, title: str, body: str):
    """Surface a failure in the Actions log and push it to the owner by mail."""
    annotation = "error" if level == "critical" else "warning"
    print(f"::{annotation} title={title}::{body}", flush=True)
    try:
        _alert_email(level, f"[天子·{'严重' if level == 'critical' else '警告'}] {title}", body)
    except Exception as error:
        print(f"::warning title=RP 邮件告警发送失败::{error}", flush=True)


@contextmanager
def _sync_log(root: Path, env: dict, filename: str):
    # Git can replace any tracked log during checkout, merge or rebase. Writing
    # to one mid-sync also makes autostash replay our own diagnostics as edits.
    # Only the runtime task needs GITHUB_OUTPUT, never its persistence helper.
    env.pop("GITHUB_OUTPUT", None)
    with tempfile.TemporaryFile() as buffer:
        try:
            yield buffer
        finally:
            buffer.seek(0)
            with (root / "logs" / filename).open("ab") as output:
                shutil.copyfileobj(buffer, output)
            sanitize_logs(root, env)


def merge_staging(root: Path):
    root = root.resolve()
    if os.environ.get("RP_ALLOW_LIVE") != "1":
        raise RPCError("live_disabled", "Staging reconciliation requires explicit live enablement.")
    validate_layout(root)
    (root / "logs").mkdir(exist_ok=True)
    dirty = subprocess.run(
        ["git", "status", "--porcelain=v1", "--untracked-files=no"],
        cwd=root,
        capture_output=True,
        check=False,
    )
    if dirty.stdout.strip():
        # Merge protection: uncommitted private state from a crashed wake must be
        # committed before merge-staging fast-forwards main, or it is lost.
        persist(root, "main", task="reply", message="天子上朝：崩落前的残卷已封存")
    env = environment(root, root, shadow=False)
    with _sync_log(root, env, "merge-staging.log") as log:
        shallow = subprocess.run(
            ["git", "rev-parse", "--is-shallow-repository"],
            cwd=root,
            capture_output=True,
            check=False,
        )
        pending = subprocess.run(
            ["git", "ls-remote", "--heads", "origin", "bot-staging/*"],
            cwd=root,
            capture_output=True,
            check=False,
        )
        if shallow.stdout.strip() == b"true" and pending.returncode == 0 and pending.stdout.strip():
            # Fetch ancestry only when needed; retain the partial clone's blob filter.
            history = subprocess.run(
                ["git", "fetch", "--unshallow", "--filter=blob:none", "origin", "main"],
                cwd=root,
                stdout=log,
                stderr=subprocess.STDOUT,
                timeout=600,
                check=False,
            )
            if history.returncode:
                raise RPCError("persistence_failed", "Recovery ancestry could not be fetched.")
        merge_name, merge_email = identity.resolve(root, "system:sync")
        try:
            result = subprocess.run(
                [
                    sys.executable,
                    str(CODE / "scripts/tenshi_git_sync.py"),
                    "--repo",
                    str(root),
                    "--git-name",
                    merge_name,
                    "--git-email",
                    merge_email,
                    "merge-staging",
                ],
                cwd=root,
                env=env,
                stdout=log,
                stderr=subprocess.STDOUT,
                timeout=600,
                check=False,
            )
        except subprocess.TimeoutExpired:
            log.write(b"[tenshi-sync] ::error::merge-staging timed out after 600s\n")
            raise RPCError(
                "persistence_failed",
                "Private staging reconciliation timed out; inspect the private sync log before retrying.",
                retryable=True,
            ) from None
    if result.returncode:
        raise RPCError("persistence_failed", "Private staging reconciliation failed.")
    return {"reconciled": True}


def authorize(root: Path, payload: dict):
    identity = read_json(root / "identity.json")
    validate(identity, IDENTITY_SCHEMA)
    allowed = {str(value) for value in identity["allowed_user_ids"]}
    telegram = identity.get("telegram", {})
    chats = {str(value) for value in telegram.get("allowed_chat_ids", [])} or allowed
    if str(payload.get("user_id")) not in allowed or str(payload.get("chat_id")) not in chats:
        raise RPCError(
            "delivery_not_allowed", "The private identity does not authorize this event."
        )


def legacy_payload(item: dict) -> dict:
    if "legacy_payload" in item:
        if not isinstance(item["legacy_payload"], dict):
            raise RPCError("invalid_event", "Invalid full-runtime payload.")
        return item["legacy_payload"]
    event = item["event"]
    validate(event, EVENT)
    telegram = event.get("extensions", {}).get("telegram", {})
    content = event["content"]
    payload = {
        "text": chr(10).join(part["text"] for part in content if part["type"] == "text"),
        "chat_id": telegram.get("chat_id", event["session_id"]),
        "user_id": event["actor"]["id"],
        "msg_id": telegram.get("message_id", event["id"]),
        "date": int(
            datetime.fromisoformat(event["occurred_at"].replace("Z", "+00:00")).timestamp()
        ),
    }
    if any(part["type"] == "attachment" for part in content):
        raise RPCError(
            "full_payload_required", "Media events must preserve the complete Telegram payload."
        )
    for part in content:
        if part["type"] == "location":
            payload["location"] = {key: part[key] for key in ("latitude", "longitude")}
    return payload


def persist(
    root: Path,
    branch="main",
    *,
    task="reply",
    message: str | None = None,
    force: bool = False,
):
    """Stage only private state; the mature sync helper handles retry/merge.

    Each task commits as its own author with its own one-line title, so private
    history distinguishes a message from a reply, an observation or a sync.
    """
    if not branch or branch.startswith("-") or ".." in branch:
        raise RPCError("invalid_configuration", "Invalid data branch.")
    role, category, event = identity.plan(task)
    name, email = identity.resolve(root, role)
    title = message or identity.title(category, event)
    top = subprocess.run(
        ["git", "rev-parse", "--show-toplevel"], cwd=root, capture_output=True, check=False
    )
    if top.returncode or Path(top.stdout.decode().strip()).resolve() != root.resolve():
        raise RPCError("persistence_failed", "Data must be a separate private Git repository.")
    staged = subprocess.run(
        ["git", "diff", "--cached", "--quiet"], cwd=root, capture_output=True, check=False
    )
    if staged.returncode:
        raise RPCError(
            "persistence_failed", "Unexpected staged files require review before persistence."
        )
    prompts_rel = load_io(root)["files"]["prompts"] if (root / "io.json").is_file() else "prompts"
    files = [
        name
        for name in (
            "character.json",
            "identity.json",
            "io.json",
            "Tenshi.json",
            "data",
            "system",
            "logs",
            "downloads",
            ".rp",
            "inbox",
            prompts_rel,
        )
        if (root / name).exists()
    ]
    pending = subprocess.run(
        ["git", "status", "--porcelain=v1", "-z", "--untracked-files=all", "--", *files],
        cwd=root,
        capture_output=True,
        check=False,
    )
    if pending.returncode:
        raise RPCError("persistence_failed", "Private changes could not be inspected.")
    changed_paths = _porcelain_paths(pending.stdout)
    if not changed_paths:
        return {"persisted": False, "reason": "no_changes"}
    if _logs_only(changed_paths):
        # Debug, trace and process logs are disposable diagnostics. Leave them
        # in the current runner; do not make a private Git commit for logs alone.
        return {"persisted": False, "reason": "logs_only"}
    env = environment(root, root, shadow=False)
    (root / "logs").mkdir(exist_ok=True)
    with _sync_log(root, env, "git-sync.log") as log:
        try:
            result = subprocess.run(
                [
                    sys.executable,
                    str(CODE / "scripts/tenshi_git_sync.py"),
                    "--repo",
                    str(root),
                    "--git-name",
                    name,
                    "--git-email",
                    email,
                    "push",
                    "--tier",
                    "reply",
                    "--branch",
                    branch,
                    "--message",
                    title,
                    "--push-when-clean",
                    *(["--force-on-conflict"] if force else []),
                    "--files",
                    *files,
                ],
                env=env,
                cwd=root,
                stdout=log,
                stderr=subprocess.STDOUT,
                timeout=600,
                check=False,
            )
        except subprocess.TimeoutExpired:
            log.write(
                b"[tenshi-sync] ::error::git sync timed out after 600s; local changes remain unstaged\n"
            )
            raise RPCError(
                "persistence_failed",
                "Private persistence timed out; inspect the private sync log before retrying.",
                retryable=True,
            ) from None
    if result.returncode:
        recovery_name, recovery_email, recovery_title = identity.recovery(root)
        with _sync_log(root, env, "git-sync.log") as log:
            try:
                recovery = subprocess.run(
                    [
                        sys.executable,
                        str(CODE / "scripts/tenshi_git_sync.py"),
                        "--repo",
                        str(root),
                        "--git-name",
                        recovery_name,
                        "--git-email",
                        recovery_email,
                        "push",
                        "--tier",
                        "edge",
                        "--branch",
                        branch,
                        "--run-id",
                        uuid.uuid4().hex,
                        "--workflow",
                        "rp-core-recovery",
                        "--message",
                        recovery_title,
                        "--push-when-clean",
                        "--files",
                        *files,
                    ],
                    env=env,
                    cwd=root,
                    stdout=log,
                    stderr=subprocess.STDOUT,
                    timeout=600,
                    check=False,
                )
            except subprocess.TimeoutExpired:
                log.write(b"[tenshi-sync] ::error::recovery git sync timed out after 600s\n")
                raise RPCError(
                    "persistence_failed",
                    "Private persistence timed out; inspect the private sync log before retrying.",
                    retryable=True,
                ) from None
        if recovery.returncode == 0:
            raise RPCError(
                "persistence_staged",
                "State was preserved on a private recovery branch; reconcile before further delivery.",
                retryable=True,
            )
        raise RPCError(
            "persistence_failed",
            "Private persistence failed; inspect the private sync log before retrying.",
            retryable=True,
        )


def execute(root, task, payload, *, remote=False, branch="main", force=False):
    if task not in TASKS:
        raise RPCError("invalid_params", "Unknown full-runtime task.")
    if task == "reply":
        authorize(root, payload)
    before = _summary_before(root, task)
    try:
        result = run_full(
            root,
            task,
            payload=payload,
            force=force,
            timeout=FORCED_TIMEOUT if force else 3600,
        )
    except Exception as error:
        if task == "reply" and not (
            isinstance(error, RPCError) and error.code == "reply_retryable_failure"
        ):
            quarantine_reply(root, payload)
        if remote:
            persist(root, branch, task=task, force=force)
        raise
    if task == "reply" and result.get("status") == "delivery_unknown":
        quarantine_reply(root, payload)
    if remote:
        commit_title = _summary_commit_title(task)
        ticket = _summary_prepare(root, task, before, result, commit_title=commit_title)
        persist(
            root,
            branch,
            task=task,
            force=force,
            **({"message": commit_title} if commit_title else {}),
        )
        _summary_send(root, task, ticket)
    return result


def quarantine_reply(root: Path, payload: dict) -> bool:
    """Prevent a later reply from implicitly re-consuming an ambiguous old turn."""
    path = root / "data/tenshi_log.json"
    history = read_json(path, [])
    changed = False
    for conversation in history:
        if str(conversation.get("user_id")) != str(payload.get("user_id")):
            continue
        for message in conversation.get("chat_history", []):
            if str(message.get("msg_id")) == str(payload.get("msg_id")):
                # 回复子进程已经确认送达（delivery_status=sent）的轮次不是歧义状态，
                # 不能被外层后处理异常（例如正在输入刷新失败）误标隔离。
                if message.get("delivery_status") == "sent":
                    continue
                if not message.get("rp_delivery_quarantined"):
                    message["rp_delivery_quarantined"] = True
                    changed = True
    if changed:
        # Private history is a human-readable Tenshi data file (2-space indent);
        # never compact it here, or a single quarantine rewrite looks like a wipe.
        write_json(path, history, indent=2)
    return changed


def run_queue(root: Path, config: dict, *, event_id=None, require_remote=False):
    root = root.resolve()
    validate_layout(root)
    if os.environ.get("RP_ALLOW_LIVE") != "1":
        raise RPCError("live_disabled", "Full-runtime execution has not been enabled.")
    remote = require_remote or config["persistence"]["driver"] == "git"
    branch = config["persistence"].get("branch", "main")
    if remote:
        merge_staging(root)
    receipts = root / ".rp/full-receipts"
    receipts.mkdir(parents=True, exist_ok=True)
    counts = {
        "engine": "full",
        "processed": 0,
        "replayed": 0,
        "quarantined": 0,
        "skipped": 0,
        "failed": 0,
        "deferred": 0,
    }
    overdue = overdue_tasks(root, config)
    forced_attempted: set[str] = set()
    if event_id is None and overdue:
        alert(
            "warning",
            "任务连续两日未成功，开始强制补跑",
            "强制补跑队列：" + "、".join(overdue),
        )
        done_ledger = read_json(root / ".rp/maintenance.json", {})
        if not isinstance(done_ledger, dict):
            done_ledger = {}
        for task in overdue:
            forced_attempted.add(task)
            before = _summary_before(root, task)
            try:
                result = execute(root, task, {}, remote=False, branch=branch, force=True)
            except Exception as error:
                record_task_health(root, task, ok=False)
                alert("critical", f"强制补跑失败：{task}", f"{type(error).__name__}: {error}")
                counts["failed"] += 1
                if remote:
                    persist(root, branch, task=task, force=True)
                continue
            status = result.get("status") if isinstance(result, dict) else None
            if task == "summary" and status == "skipped":
                # A closed execution/observation window is a wait, not a failure.
                # Keep the overdue health and retry on the next allowed wake.
                counts["skipped"] += 1
            elif status in {"failed", "deferred", "skipped", "error"}:
                record_task_health(root, task, ok=False)
                alert("critical", f"强制补跑未完成：{task}", f"返回状态 {status}")
                counts["failed"] += 1
            else:
                record_task_health(root, task, ok=True)
                done_ledger[task] = time.time()
                write_json(root / ".rp/maintenance.json", done_ledger)
                counts.setdefault("forced", []).append(task)
                if remote:
                    commit_title = _summary_commit_title(task)
                    ticket = _summary_prepare(root, task, before, result, commit_title=commit_title)
                    persist(
                        root,
                        branch,
                        task=task,
                        force=True,
                        **({"message": commit_title} if commit_title else {}),
                    )
                    _summary_send(root, task, ticket)
    items = []
    safe_tasks = {
        "probe",
        "summary",
        "archive",
        "cleanup",
        "daily-backup",
        "weekly-backup",
        "weather",
    }
    matched = False
    for path in (root / "inbox").glob("*.json"):
        item = read_json(path)
        identifier = item.get("event", {}).get("id", path.stem)
        if not isinstance(identifier, str):
            raise RPCError("invalid_event", "The event ID must be a string.")
        if event_id is not None and event_id != identifier:
            continue
        matched = True
        task = item.get("full_task", "reply")
        if task not in TASKS:
            raise RPCError("invalid_event", "Unknown queued full-runtime task.")
        receipt = receipts / (hashlib.sha256(identifier.encode()).hexdigest() + ".json")
        previous = read_json(receipt, {})
        if previous.get("status") == "completed":
            counts["replayed"] += 1
            continue
        attempts = int(previous.get("attempts", 0))
        if previous and previous.get("status") != "retryable_failure" and task not in safe_tasks:
            if previous.get("status") == "quarantined":
                # Already isolated, usually because one attempt died after it may
                # have delivered. Never resend it, and never re-alarm every run.
                counts["skipped"] += 1
                continue
            if task == "reply" and quarantine_reply(root, legacy_payload(item)) and remote:
                persist(root, branch, task=task)
            write_json(
                receipt,
                {
                    "event_id": identifier,
                    "task": task,
                    "status": "quarantined",
                    "attempts": attempts,
                    "updated_at": time.time(),
                },
            )
            counts["quarantined"] += 1
            continue
        if attempts >= 3:
            counts["failed"] += 1
            continue
        payload = legacy_payload(item) if task == "reply" else item.get("legacy_payload", {})
        items.append(
            (
                int(payload.get("date", 0)),
                str(payload.get("msg_id", "")).zfill(20),
                identifier,
                task,
                payload,
                receipt,
                attempts,
            )
        )

    def save_receipt(
        receipt, identifier, task, status, attempts, *, outcome=None, event_payload=None
    ):
        value = {
            "event_id": identifier,
            "task": task,
            "status": status,
            "attempts": attempts,
            "updated_at": time.time(),
        }
        if outcome:
            value["outcome"] = outcome
        if status == "delivery_unknown" and task == "reply":
            quarantine_reply(root, event_payload or {})
        write_json(receipt, value)
        if remote:
            persist(root, branch, task=task)

    summary_attempted = False
    # 回复事件优先级最高：先处理 reply，再按原有 (date, msg_id, event_id) 顺序处理其他任务。
    for _, _, identifier, task, payload, receipt, attempts in sorted(
        items, key=lambda row: (0 if row[3] == "reply" else 1, row[0], row[1], row[2])
    )[: config.get("max_events", 25)]:
        if task in forced_attempted:
            # Already handled at top priority above; never run twice in one wake.
            continue
        if task == "summary":
            if summary_attempted:
                continue
            summary_attempted = True
        if task == "reply":
            authorize(root, payload)
        attempts += 1
        # Persist the guard before launching any process capable of Telegram delivery.
        save_receipt(receipt, identifier, task, "running", attempts)
        forced = task in overdue
        before = _summary_before(root, task)
        try:
            result = run_full(
                root,
                task,
                payload=payload,
                force=forced,
                timeout=FORCED_TIMEOUT if forced else 3600,
            )
        except Exception as error:
            safe = task in safe_tasks or (
                isinstance(error, RPCError) and error.code == "reply_retryable_failure"
            )
            status = "retryable_failure" if safe else "delivery_unknown"
            save_receipt(receipt, identifier, task, status, attempts, event_payload=payload)
            counts["failed" if safe else "quarantined"] += 1
            continue
        outcome = result.get("status") if isinstance(result, dict) else None
        if task in ("summary", "archive") and outcome == "deferred":
            save_receipt(receipt, identifier, task, "deferred", attempts - 1)
            record_task_health(root, task, ok=False)
            counts["deferred"] += 1
            continue
        if task == "summary" and outcome == "skipped":
            # Keep the inbox item pending: the summary gate declined this wake
            # without attempting model work, so it is neither complete nor a failure.
            save_receipt(receipt, identifier, task, "deferred", attempts - 1)
            counts["deferred"] += 1
            continue
        if task == "reply" and outcome not in ("sent", "no_send", "already_completed"):
            status = "retryable_failure" if outcome == "retryable_failure" else "delivery_unknown"
            save_receipt(
                receipt, identifier, task, status, attempts, outcome=outcome, event_payload=payload
            )
            counts["failed" if status == "retryable_failure" else "quarantined"] += 1
            continue
        commit_title = _summary_commit_title(task) if remote else None
        ticket = (
            _summary_prepare(root, task, before, result, commit_title=commit_title)
            if remote
            else None
        )
        save_receipt(receipt, identifier, task, "completed", attempts, outcome=outcome)
        record_task_health(root, task, ok=True)
        counts["processed"] += 1
        if remote:
            _summary_send(root, task, ticket)
    if event_id is not None and not matched:
        raise RPCError(
            "event_not_found", "The selected private event was not found.", retryable=True
        )
    if event_id is None:
        ledger = root / ".rp/maintenance.json"
        done = read_json(ledger, {})
        for task, interval in config.get("maintenance_seconds", {}).items():
            if task not in TASKS or task == "reply":
                raise RPCError("invalid_configuration", "Invalid maintenance task.")
            if task in forced_attempted:
                continue
            if task == "summary" and summary_attempted:
                continue
            if not maintenance_due(task, interval, done.get(task, 0), time.time()):
                continue
            result = None
            before = _summary_before(root, task)
            try:
                result = execute(root, task, {}, remote=False, branch=branch)
            except Exception as error:
                counts["failed"] += 1
                counts.setdefault("maintenance_failed", []).append(task)
                record_task_health(root, task, ok=False)
                failures = load_task_health(root).get(task, {}).get("consecutive_failures", 0)
                if task in overdue or failures >= 2:
                    alert("critical", f"维护任务失败：{task}", f"连续失败 {failures} 次：{error}")
            else:
                status = result.get("status")
                if status in {"deferred", "skipped"} or (
                    task == "summary" and status in {"deferred", "skipped"}
                ):
                    # The remaining work stays due through closed execution windows.
                    counts[status if status in counts else "deferred"] += 1
                    if not (task == "summary" and status == "skipped"):
                        record_task_health(root, task, ok=False)
                else:
                    done[task] = time.time()
                    write_json(ledger, done)
                    record_task_health(root, task, ok=True)
            # Commit task data and the maintenance ledger together, also on failure.
            # Persistence failures remain fatal: no further delivery is safe then.
            if remote:
                commit_title = _summary_commit_title(task)
                ticket = _summary_prepare(root, task, before, result, commit_title=commit_title)
                persist(
                    root,
                    branch,
                    task=task,
                    **({"message": commit_title} if commit_title else {}),
                )
                _summary_send(root, task, ticket)
    return counts
