# SPDX-License-Identifier: AGPL-3.0-only
"""Private runtime housekeeping and independent private GitHub Release backups."""

from __future__ import annotations

import gzip
import hashlib
import json
import math
import re
import shutil
import sqlite3
import tempfile
import time
import zipfile
from datetime import UTC, date, datetime, timedelta, timezone
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import quote
from urllib.request import HTTPRedirectHandler, Request, build_opener

from rp_core.protocol import RPCError
from rp_core.settings import load_io

MEDIA_ZONE = timezone(timedelta(hours=8))
MEDIA_LIMIT = 64 * 1024 * 1024
BACKUP_ASSET = "rp-private-state.zip"


def _attachment_references(root: Path, retained_events: list[dict]) -> set[Path]:
    """Protect active model inputs and pending events. Historical media moves to Releases."""
    references = set()

    def visit(value):
        if isinstance(value, dict):
            for item in value.values():
                visit(item)
        elif isinstance(value, list):
            for item in value:
                visit(item)
        elif isinstance(value, str):
            normalized = value.replace("\\", "/")
            name = normalized.split("downloads/", 1)[-1]
            if "downloads/" in normalized or re.match(r"^\d{10}(?:\.\d+)?_", name):
                references.add(root / "downloads" / name)
                references.add(root / "downloads" / Path(name).name)

    for event in retained_events:
        visit(event)
    for path in [root / "Tenshi.json", root / "character.json", *(root / "data").rglob("*")]:
        if (root / "data/archive") in path.parents:
            continue
        if not path.is_file() or not (
            path.name.endswith(".json") or path.name.endswith(".json.gz")
        ):
            continue
        try:
            opener = gzip.open if path.name.endswith(".gz") else open
            with opener(path, "rt", encoding="utf-8") as source:
                visit(json.load(source))
        except (OSError, ValueError):
            # An unreadable reference source cannot justify deleting attachments.
            raise RPCError("cleanup_failed", "Attachment references could not be read.") from None
    return references


def rotate_logs(root: Path, *, now: float | None = None, min_bytes=1) -> int:
    now = time.time() if now is None else now
    logs = root / "logs"
    logs.mkdir(parents=True, exist_ok=True)
    date = datetime.fromtimestamp(now, UTC).strftime("%Y-%m-%d")
    archive = logs / "archive" / date
    rotated = 0
    for path in logs.iterdir():
        if (
            path.is_file()
            and path.suffix in (".log", ".jsonl", ".txt")
            and path.stat().st_size >= min_bytes
        ):
            archive.mkdir(parents=True, exist_ok=True)
            # Multiple same-day runs do not overwrite an earlier archive.
            target = archive / f"{path.name}.{time.time_ns()}.gz"
            with path.open("rb") as source, gzip.open(target, "wb") as destination:
                shutil.copyfileobj(source, destination)
            path.write_bytes(b"")
            rotated += 1
    archive_root = logs / "archive"
    if archive_root.is_dir():
        dates = sorted(
            path
            for path in archive_root.iterdir()
            if path.is_dir() and re.fullmatch(r"\d{4}-\d{2}-\d{2}", path.name)
        )
        for old in dates[:-3]:
            shutil.rmtree(old)
    return rotated


def archive_candidates(root: Path, now: float) -> list[Path]:
    """Use durable event/attachment timestamps. Git checkouts reset filesystem mtimes."""
    expired = []
    retained = []
    for path in sorted((root / "inbox").glob("*.json")):
        event = json.loads(path.read_bytes())
        identifier = event.get("event", {}).get("id", path.stem)
        key = hashlib.sha256(identifier.encode()).hexdigest()
        receipt = root / ".rp/full-receipts" / (key + ".json")
        record = json.loads(receipt.read_bytes()) if receipt.is_file() else {}
        completed = record.get("updated_at")
        if (
            record.get("status") == "completed"
            and record.get("event_id") == identifier
            and record.get("task") == event.get("full_task", "reply")
            and type(completed) in (float, int)
            and math.isfinite(completed)
            and 0 < completed <= now - 7 * 86400
        ):
            expired.append(path)
        else:
            retained.append(event)

    # Keep the current and previous complete calendar weeks in Beijing time.
    local_now = datetime.fromtimestamp(now, MEDIA_ZONE)
    this_monday = local_now.replace(hour=0, minute=0, second=0, microsecond=0) - timedelta(
        days=local_now.weekday()
    )
    media_cutoff = (this_monday - timedelta(weeks=1)).timestamp()
    references = _attachment_references(root, retained)
    for path in sorted((root / "downloads").rglob("*")):
        stamp = re.match(r"^(\d{10}(?:\.\d+)?)_", path.name)
        if stamp and path.is_file() and float(stamp[1]) < media_cutoff and path not in references:
            expired.append(path)
    return expired


def media_week(timestamp: float) -> str:
    return datetime.fromtimestamp(timestamp, MEDIA_ZONE).strftime("%G-W%V")


def media_release(week: str, branch: str) -> dict:
    start = date.fromisoformat(week + "-1")
    end = start + timedelta(days=6)
    return {
        "tag_name": f"rp-media-{week}",
        "name": f"【永久保存 · 聊天附件】{week} ｜ {start:%m.%d}–{end:%m.%d}",
        "body": (
            f"按北京时间的下载周归档，{start} 至 {end}。永久保留，不参与日备或周备轮换。"
            "同一周可有多个独立 ZIP。按包内 manifest.json 核对文件名和 SHA-256，"
            "按需还原 downloads/ 下的原件。"
        ),
        "target_commitish": branch,
        "draft": False,
        "prerelease": False,
        "make_latest": "false",
    }


def media_batches(paths: list[Path]):
    batch = []
    size = 0
    for path in sorted(paths):
        length = path.stat().st_size
        if batch and size + length > MEDIA_LIMIT:
            yield batch
            batch, size = [], 0
        batch.append(path)
        size += length
    if batch:
        yield batch


def archive_bundle(root: Path, paths: list[Path], destination: Path, week: str) -> str:
    """Include only restorable chat files. Keep the ZIP deterministic across retries."""
    entries = []
    with zipfile.ZipFile(destination, "w") as archive:
        for path in sorted(paths):
            relative = path.relative_to(root)
            if (
                relative.parts[0] != "downloads"
                or ".." in relative.parts
                or path.is_symlink()
                or not path.resolve().is_relative_to((root / "downloads").resolve())
            ):
                raise RPCError("cleanup_failed", "Invalid attachment path.")
            info = zipfile.ZipInfo(relative.as_posix())
            info.compress_type = zipfile.ZIP_DEFLATED
            checksum = hashlib.sha256()
            with path.open("rb") as source, archive.open(info, "w") as target:
                while chunk := source.read(1024 * 1024):
                    checksum.update(chunk)
                    target.write(chunk)
            entries.append(
                {"path": info.filename, "size": info.file_size, "sha256": checksum.hexdigest()}
            )
        manifest = {"schema_version": 1, "week": week, "timezone": "UTC+08:00", "files": entries}
        archive.writestr(
            zipfile.ZipInfo("manifest.json"),
            json.dumps(manifest, ensure_ascii=False, indent=2).encode(),
        )
    with destination.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def _upload_archive(root: Path, env: dict, paths: list[Path], week: str):
    prefix = _private_repository(env)
    spec = media_release(week, env.get("RP_DATA_BRANCH") or "main")
    release = _github(env, prefix + "/releases/tags/" + spec["tag_name"])
    if release is None:
        release = _github(env, prefix + "/releases", method="POST", payload=spec)
    if not release or release.get("tag_name") != spec["tag_name"] or release.get("draft"):
        raise RPCError("cleanup_failed", "Permanent media release is unavailable.")
    with tempfile.TemporaryDirectory(prefix="rp-private-archive-") as temporary:
        bundle = Path(temporary) / "archive.zip"
        digest = archive_bundle(root, paths, bundle, week)
        name = f"media-{week}-{digest}.zip"
        asset = next((a for a in release.get("assets", []) if a.get("name") == name), None)
        if asset is None:
            asset = _github(
                env,
                prefix + f"/releases/{int(release['id'])}/assets?name=" + name,
                method="POST",
                payload=bundle.read_bytes(),
                content_type="application/zip",
            )
        if (
            not asset
            or asset.get("state") != "uploaded"
            or asset.get("size") != bundle.stat().st_size
            or asset.get("digest") != "sha256:" + digest
        ):
            raise RPCError("cleanup_failed", "Private archive verification failed.", retryable=True)
        with zipfile.ZipFile(bundle) as archive:
            for path in paths:
                if path.read_bytes() != archive.read(path.relative_to(root).as_posix()):
                    raise RPCError("cleanup_failed", "Archive source changed during upload.")


def cleanup(root: Path, *, env: dict, now: float | None = None) -> dict:
    now = time.time() if now is None else now
    paths = archive_candidates(root, now)
    weeks = {}
    for path in paths:
        if path.parent == root / "inbox":
            continue
        # Derived JPEGs can be recreated. Preserve an orphaned preview if
        # it is the only remaining copy of an attachment.
        if path.name.endswith(".vision.jpg") and path.with_name(path.name[:-11]).is_file():
            continue
        week = media_week(float(path.name.split("_", 1)[0]))
        weeks.setdefault(week, []).append(path)
    for week, files in sorted(weeks.items()):
        for batch in media_batches(files):
            _upload_archive(root, env, batch, week)
    for path in paths:
        path.unlink()
    events = sum(path.parent == root / "inbox" for path in paths)
    return {
        "rotated": rotate_logs(root, now=now),
        "attachments_removed": len(paths) - events,
        "events_removed": events,
    }


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def _github(env: dict, path: str, *, method="GET", payload=None, content_type=None):
    token = env.get("GITHUB_TOKEN")
    if not token:
        raise RPCError("backup_failed", "Private backup credentials are missing.")
    # Paths are constructed here; never accept an upload host from a response.
    base = "https://uploads.github.com/" if content_type else "https://api.github.com/"
    body = (
        payload if content_type else (json.dumps(payload).encode() if payload is not None else None)
    )
    request = Request(  # noqa: S310 -- fixed HTTPS hosts
        base + path,
        data=body,
        method=method,
        headers={
            "Authorization": "Bearer " + token,
            "Accept": "application/vnd.github+json",
            "Content-Type": content_type or "application/json",
            "User-Agent": "RP-Core-private-backup",
        },
    )
    try:
        with build_opener(_NoRedirect()).open(request, timeout=600) as response:
            data = response.read()
            return json.loads(data) if data else None
    except HTTPError as error:
        if error.code == 404 and method == "GET":
            return None
        raise RPCError(
            "backup_failed", "The private backup operation failed.", retryable=True
        ) from None
    except (URLError, OSError, ValueError):
        raise RPCError(
            "backup_failed", "The private backup operation failed.", retryable=True
        ) from None


def build_backup(root: Path, destination: Path):
    """Package private state, using SQLite's snapshot API rather than copying a live DB."""
    with zipfile.ZipFile(destination, "w", zipfile.ZIP_DEFLATED) as archive:
        paths = [
            root / name for name in ("character.json", "identity.json", "io.json", "Tenshi.json")
        ]
        prompts_rel = (
            load_io(root)["files"]["prompts"] if (root / "io.json").is_file() else "prompts"
        )
        directories = [
            root / name for name in ("data", "system", "logs", "downloads", ".rp", "inbox")
        ]
        prompts_dir = root / prompts_rel
        if prompts_dir not in directories:
            directories.append(prompts_dir)
        for directory in directories:
            if directory.is_dir():
                paths.extend(path for path in directory.rglob("*") if path.is_file())
        for path in paths:
            if not path.is_file() or path.is_symlink() or path.name.endswith(("-wal", "-shm")):
                continue
            relative = path.relative_to(root).as_posix()
            if path.suffix == ".db":
                with tempfile.TemporaryDirectory(prefix="rp-db-snapshot-") as temporary:
                    snapshot = Path(temporary) / path.name
                    source = sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)
                    target = sqlite3.connect(snapshot)
                    try:
                        source.backup(target)
                    finally:
                        target.close()
                        source.close()
                    archive.write(snapshot, relative)
            else:
                archive.write(path, relative)


def _private_repository(env: dict) -> str:
    repository = env.get("REPO_NAME", "")
    if not re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", repository):
        raise RPCError("backup_failed", "The selected private repository is invalid.")
    prefix = "repos/" + repository
    metadata = _github(env, prefix)
    if (
        not metadata
        or metadata.get("private") is not True
        or metadata.get("full_name", "").lower() != repository.lower()
    ):
        raise RPCError(
            "backup_failed", "Backup destination must be the selected private repository."
        )
    return prefix


def backup_title(kind: str, stamp: str) -> str:
    return ("【轮换周备 · 保留 4 份】" if kind == "weekly" else "【轮换日备 · 保留 7 份】") + stamp


def _verified_snapshot(asset: dict) -> bool:
    return bool(
        asset.get("name") == BACKUP_ASSET
        and asset.get("state") == "uploaded"
        and asset.get("size", 0) > 0
        and re.fullmatch(r"sha256:[a-f0-9]{64}", asset.get("digest") or "")
    )


def _rotate_backups(env: dict, prefix: str, kind: str):
    # Only finalized, single-asset snapshots of this exact class can be retired.
    pattern = (
        r"rp-core-weekly-\d{4}-W\d{2}" if kind == "weekly" else r"rp-core-daily-\d{4}-\d{2}-\d{2}"
    )
    retained = 4 if kind == "weekly" else 7
    snapshots = []
    page = 1
    while True:
        batch = _github(env, prefix + f"/releases?per_page=100&page={page}") or []
        for item in batch:
            assets = item.get("assets", [])
            if (
                not item.get("draft")
                and re.fullmatch(pattern, item.get("tag_name", ""))
                and len(assets) == 1
                and _verified_snapshot(assets[0])
            ):
                snapshots.append(item)
        if len(batch) < 100:
            break
        page += 1
    for old in sorted(snapshots, key=lambda item: item["tag_name"], reverse=True)[retained:]:
        tag = old["tag_name"]
        _github(env, prefix + f"/releases/{int(old['id'])}", method="DELETE")
        if _github(env, prefix + "/git/ref/tags/" + tag):
            _github(env, prefix + "/git/refs/tags/" + tag, method="DELETE")


def backup(root: Path, env: dict, *, weekly=False, now=None) -> dict:
    prefix = _private_repository(env)
    today = datetime.fromtimestamp(time.time() if now is None else now, UTC)
    kind = "weekly" if weekly else "daily"
    stamp = today.strftime("%G-W%V" if weekly else "%Y-%m-%d")
    tag = f"rp-core-{kind}-{stamp}"
    release = _github(env, prefix + "/releases/tags/" + tag)
    asset_name = BACKUP_ASSET
    if (
        release
        and not release.get("draft")
        and any(_verified_snapshot(asset) for asset in release.get("assets", []))
    ):
        _rotate_backups(env, prefix, kind)
        return {"status": "already_completed", "kind": kind}
    if release and (
        release.get("draft")
        or any(asset.get("state") == "uploaded" for asset in release.get("assets", []))
    ):
        raise RPCError("backup_failed", "Refusing to overwrite an unverified snapshot.")
    with tempfile.TemporaryDirectory(prefix="rp-private-backup-") as temporary:
        bundle = Path(temporary) / asset_name
        build_backup(root, bundle)
        if release is None:
            release = _github(
                env,
                prefix + "/releases",
                method="POST",
                payload={
                    "tag_name": tag,
                    "name": backup_title(kind, stamp),
                    "body": "私有状态快照，随同类备份滚动清理。历史聊天附件请查看 rp-media- 年周归档。",
                    "make_latest": "false",
                    "target_commitish": env.get("RP_DATA_BRANCH") or "main",
                    "draft": False,
                    "prerelease": False,
                },
            )
        for asset in release.get("assets", []):
            if asset.get("name") == asset_name:
                _github(env, prefix + f"/releases/assets/{int(asset['id'])}", method="DELETE")
        uploaded = _github(
            env,
            prefix + f"/releases/{int(release['id'])}/assets?name=" + quote(asset_name),
            method="POST",
            payload=bundle.read_bytes(),
            content_type="application/zip",
        )
        with bundle.open("rb") as stream:
            digest = hashlib.file_digest(stream, "sha256").hexdigest()
        if (
            not uploaded
            or uploaded.get("state") != "uploaded"
            or uploaded.get("size") != bundle.stat().st_size
            or uploaded.get("digest") != "sha256:" + digest
        ):
            # Never let a mismatched server copy count towards the retention quota.
            if uploaded and uploaded.get("id"):
                _github(env, prefix + f"/releases/assets/{int(uploaded['id'])}", method="DELETE")
            raise RPCError("backup_failed", "The private backup upload was not confirmed.")
    _rotate_backups(env, prefix, kind)
    return {"status": "completed", "kind": kind}
