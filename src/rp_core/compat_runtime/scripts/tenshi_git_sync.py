# SPDX-License-Identifier: AGPL-3.0-only













































from __future__ import annotations

import argparse
import difflib
import os
import random
import shutil
import subprocess
import sys
import tempfile
import time
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

DEFAULT_BRANCH = "main"
STAGING_PREFIX = "bot-staging"




os.environ.setdefault("GIT_EDITOR", "true")
os.environ.setdefault("GIT_SEQUENCE_EDITOR", "true")
os.environ.setdefault("GIT_TERMINAL_PROMPT", "0")


MAX_REAL_MERGE_BYTES = 64 * 1024 * 1024


RUNTIME_SKIP_SUFFIXES = (".orig", ".rej", ".lock")


BINARY_SUFFIXES = (
    ".db",
    ".sqlite",
    ".sqlite3",
    ".pkl",
    ".gz",
    ".zip",
    ".tar",
    ".tgz",
    ".jpg",
    ".jpeg",
    ".png",
    ".webp",
    ".gif",
    ".mp4",
    ".pdf",
)


TIER_BUDGET = {
    "reply": (7, 2.0, 20.0),
    "summary": (6, 3.0, 30.0),
    "perceive": (5, 3.0, 30.0),
    "edge": (3, 2.0, 10.0),
}


DIRECT_TIERS = ("reply", "summary", "perceive")









LOCAL_WINS_PATHS = ("data/provider_health.json", "system/provider_health.json")
LOCAL_WINS_PREFIXES = ("reports/provider_health/",)









DEFAULT_GIT_NAME = os.getenv("RP_ROLE_GIT_NAME", "RP character")
DEFAULT_GIT_EMAIL = os.getenv("RP_ROLE_GIT_EMAIL", "rp-character@example.invalid")

BEIJING_TZ = timezone(timedelta(hours=8))


def _commit_stamp() -> str:
    """北京时间提交时间戳，格式与其它自动提交标题一致（MM-DD HH:MM:SS）。"""
    return datetime.now(BEIJING_TZ).strftime("%m-%d %H:%M:%S")


class SyncError(RuntimeError):
    """任意一步 git 操作失败。"""


@dataclass
class Repo:
    """一次 git 调用的薄封装。"""

    path: Path
    committed_sha: str = ""
    pushed_sha: str = ""

    def head(self) -> str:
        return self.out("rev-parse", "HEAD")

    def refresh_head(self) -> str:
        """把 pushed_sha 对齐到「现在真正要推的那个提交」。

        rebase 会**重写**提交，SHA 随之变化，所以不能沿用 commit 当时的那个值 ——
        否则 push 之后核对必然失败（这是 2026-09-18 加核对时踩到的坑）。
        """
        self.pushed_sha = self.head()
        return self.pushed_sha

    def git(
        self,
        *args: str,
        check: bool = True,
        capture: bool = True,
        timeout: int | None = None,
    ) -> subprocess.CompletedProcess:
        cmd = ["git", *args]
        proc = subprocess.run(
            cmd,
            cwd=str(self.path),
            capture_output=capture,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
        )
        if check and proc.returncode != 0:
            detail = (proc.stderr or proc.stdout or "").strip()
            raise SyncError(
                f"`git {' '.join(args)}` 失败（exit {proc.returncode}）"
                + (f"：{detail}" if detail else "")
            )
        return proc

    def out(self, *args: str) -> str:
        return (self.git(*args).stdout or "").strip()

    def resolve(self, rev: str) -> str:
        return self.out("rev-parse", rev)


def log(message: str) -> None:
    print(f"[tenshi-sync] {message}", flush=True)


def warn(message: str) -> None:
    print(f"[tenshi-sync] ::warning::{message}", flush=True)


def err(message: str) -> None:
    print(f"[tenshi-sync] ::error::{message}", file=sys.stderr, flush=True)





def _is_binary_path(path: str) -> bool:
    if path.startswith("downloads/"):
        return True
    return path.lower().endswith(BINARY_SUFFIXES)


def _read_text(path: Path) -> str | None:
    try:
        if path.stat().st_size > MAX_REAL_MERGE_BYTES:
            return None
        return path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None


def _lines(text: str) -> list[str]:
    return text.splitlines()


def _looks_append_only(ours: list[str], theirs: list[str]) -> bool:
    """粗略判断「一边是否为另一边的追加」。"""
    if not ours or not theirs or len(ours) > len(theirs):
        return False
    return theirs[: len(ours)] == ours


def _merge_append_only(ours: list[str], theirs: list[str]) -> list[str] | None:
    """两边互为追加（典型：同一条日志被两个 run 各追加一段）→ 直接拼接。"""
    if not ours:
        return list(theirs)
    if not theirs:
        return list(ours)
    if _looks_append_only(ours, theirs):
        return list(theirs)
    if _looks_append_only(theirs, ours):
        return list(ours)
    return None


def _rebuild(markup: list[str], side: str) -> list[str]:
    """把 merge-file 的冲突标记按一侧拍平（用于安全网比对）。"""
    out: list[str] = []
    state = "common"
    for line in markup:
        if line.startswith("<<<<<<<"):
            state = "mine" if side == "mine" else "common"
            continue
        if line.startswith("|||||||"):
            if side == "both":
                state = "mine"
            continue
        if line.startswith("======="):
            state = "base" if side == "base" else ("theirs" if side == "theirs" else "common")
            if side == "both":
                state = "theirs"
            continue
        if line.startswith(">>>>>>>"):
            state = "common"
            continue
        if state in ("common", side):
            out.append(line)
    return out


def _flatten_conflicts(markup: list[str]) -> list[str]:
    """逐行处理冲突块：本侧内容保留，对侧多出来的行补在后面。"""
    out: list[str] = []
    ours_block: list[str] = []
    theirs_block: list[str] = []
    state = "common"
    for line in markup:
        if line.startswith("<<<<<<<"):
            state = "ours"
            ours_block, theirs_block = [], []
            continue
        if line.startswith("|||||||"):
            state = "base"
            continue
        if line.startswith("=======") and state in ("ours", "base"):
            state = "theirs"
            continue
        if line.startswith(">>>>>>>"):
            merged = _merge_append_only(ours_block, theirs_block)
            if merged is None:
                merged = list(ours_block)
                extra = [ln for ln in theirs_block if ln and ln not in set(ours_block)]
                if extra:
                    merged = merged + extra
            out.extend(merged)
            state = "common"
            continue
        if state == "common":
            out.append(line)
        elif state in ("ours", "base"):
            ours_block.append(line)
        elif state == "theirs":
            theirs_block.append(line)
    return out


def _all_survive(merged: list[str], ours: list[str], theirs: list[str]) -> bool:
    """安全网：两侧的非空行必须都在结果里，否则宁可放弃这次自动合并。"""
    have = set(merged)
    return all(ln in have for ln in ours if ln) and all(ln in have for ln in theirs if ln)


def _is_json_like(text: str) -> bool:
    head = text.lstrip()[:1]
    return head in ("{", "[")


def _json_id(item: Any) -> str | None:
    if not isinstance(item, dict):
        return None
    for key in ("msg_id", "id", "uuid", "key", "name"):
        if key in item and isinstance(item[key], (str, int)):
            return f"{key}={item[key]}"
    return None


def _json_merge(ours: Any, theirs: Any) -> Any:
    """结构化合并：dict 逐键合并、list 按 id 对齐后补上对侧独有项。"""
    if isinstance(ours, dict) and isinstance(theirs, dict):
        out = dict(theirs)
        for key, value in ours.items():
            out[key] = _json_merge(value, out[key]) if key in out else value
        return out
    if isinstance(ours, list) and isinstance(theirs, list):
        if len(ours) >= len(theirs) and ours[: len(theirs)] == theirs:
            return list(ours)
        if len(theirs) > len(ours) and theirs[: len(ours)] == ours:
            return list(theirs)
        out = list(theirs)
        seen = {_json_id(item) for item in out if _json_id(item)}
        for item in ours:
            item_id = _json_id(item)
            if item_id is None or item_id not in seen:
                out.append(item)
        return out

    return ours


def _json_survive(merged: Any, ours: Any, theirs: Any) -> bool:
    """保守校验：不要求完全相等（标量会取一侧），但两侧的键与独有条目必须还在。"""
    if isinstance(merged, dict) and isinstance(ours, dict) and isinstance(theirs, dict):
        return set(ours) <= set(merged) and set(theirs) <= set(merged) and all(
            _json_survive(merged[k], ours[k], theirs[k]) for k in set(ours) & set(theirs)
        )
    if isinstance(merged, list) and isinstance(ours, list) and isinstance(theirs, list):
        have = {_json_id(i) for i in merged if _json_id(i)}
        for side in (ours, theirs):
            for item in side:
                item_id = _json_id(item)
                if item_id is not None and item_id not in have:
                    return False
        return True
    return True


def _json_text_merge(ours_text: str, theirs_text: str, label: str) -> list[str] | None:
    """两边都是 JSON 时优先按结构合并，避免把数组追加拼成非法 JSON。"""
    import json

    try:
        ours_obj = json.loads(ours_text)
        theirs_obj = json.loads(theirs_text)
    except Exception:
        return None
    merged = _json_merge(ours_obj, theirs_obj)
    if not _json_survive(merged, ours_obj, theirs_obj):
        warn(f"{label}：结构化合并会丢掉某一侧的条目，改用行级合并")
        return None
    text = json.dumps(merged, ensure_ascii=False, indent=2) + "\n"
    if not _is_json_valid(text):
        return None
    log(f"{label}：已按 JSON 结构无损合并")
    return _lines(text)


def _is_json_valid(text: str) -> bool:
    import json

    try:
        json.loads(text)
        return True
    except Exception:
        return False


def _is_json_lines(text: str) -> bool:
    """每一行都是合法 JSON（JSONL）——注意空文件、半截行都不算。"""
    import json

    lines = [line for line in text.splitlines() if line.strip()]
    if not lines:
        return False
    for line in lines:
        try:
            json.loads(line)
        except Exception:
            return False
    return True


def _merge_json_lines(ours_text: str, theirs_text: str) -> list[str]:
    """JSONL 合并：两侧按行取并集（保序，先远端后本分支新增行）。

    JSONL 是「一条记录一行」的追加日志：两边各追加了不同的行时，行级 union 才是
    无损的。若当整份 JSON 做 dict 合并，会把两条记录合并成一条（字段互相覆盖）。
    """
    ours = [line for line in ours_text.splitlines() if line.strip()]
    theirs = [line for line in theirs_text.splitlines() if line.strip()]
    merged = list(ours)
    seen = set(ours)
    for line in theirs:
        if line not in seen:
            merged.append(line)
            seen.add(line)
    return merged


def _line_merge(ours_text: str, base_text: str, theirs_text: str, label: str) -> list[str] | None:
    """三方合并；失败返回 None（调用方退回保守策略）。"""
    ours_doc = _is_json_valid(ours_text)
    theirs_doc = _is_json_valid(theirs_text)


    if label.endswith(".jsonl") and _is_json_lines(ours_text) and _is_json_lines(theirs_text):
        log(f"{label}：按 JSONL 行并集合并")
        return _merge_json_lines(ours_text, theirs_text)

    if _is_json_like(ours_text) and _is_json_like(theirs_text) and ours_doc and theirs_doc:
        structured = _json_text_merge(ours_text, theirs_text, label)
        if structured is not None:
            return structured

    ours, base, theirs = _lines(ours_text), _lines(base_text), _lines(theirs_text)

    quick = _merge_append_only(ours, theirs)
    if quick is not None:
        return quick

    tmpdir = Path(tempfile.mkdtemp(prefix="tenshi-sync-"))
    try:
        p_ours, p_base, p_theirs = (tmpdir / n for n in ("ours", "base", "theirs"))
        for target, lines in ((p_ours, ours), (p_base, base), (p_theirs, theirs)):
            target.write_text("\n".join(lines) + ("\n" if lines else ""), encoding="utf-8")
        proc = subprocess.run(
            [
                "git",
                "merge-file",
                "-p",
                "--diff3",
                "-L",
                "本分支",
                "-L",
                "共同祖先",
                "-L",
                "远端",
                str(p_ours),
                str(p_base),
                str(p_theirs),
            ],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
        )
        returncode, stdout = proc.returncode, proc.stdout
    finally:
        shutil.rmtree(tmpdir, ignore_errors=True)


    if returncode >= 2:
        warn(f"{label}：git merge-file 返回 {returncode}，放弃行级合并")
        return None
    markup = _lines(stdout or "")

    if returncode == 0:
        merged = markup
    else:
        merged = _flatten_conflicts(markup)

    if not _all_survive(merged, ours, theirs):
        warn(f"{label}：行级合并会丢掉某一侧的内容，放弃自动合并")
        return None



    if ours_doc and theirs_doc and not _is_json_valid("\n".join(merged)):
        warn(f"{label}：行级合并结果不是合法 JSON，放弃自动合并")
        return None
    return merged


def _write_merged(repo: Repo, path: str, merged: list[str], stages: dict[int, str]) -> None:
    target = repo.path / path
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text("\n".join(merged) + ("\n" if merged else ""), encoding="utf-8")
    repo.git("add", "--sparse", "--", path)
    log(f"已做无损合并：{path}（base={stages[1][:8]} ours={stages[2][:8]} theirs={stages[3][:8]}）")


def _keep_branch_version(repo: Repo, path: str, *, side: str = "--theirs") -> None:
    """保守兜底：保留本分支版本，并保证文件在索引里。

    ⚠️ 关键：rebase/merge 冲突时**工作区里的文件是 git 写好的冲突标记**。旧实现直接
    `git add`，会把 `<<<<<<<` / `=======` / `>>>>>>>` 原样提交进仓库
    （2026-10-28 探活产物 dashboard.html / latest.md / history.jsonl 实际踩到）。
    所以这里先从索引取回「本分支」的干净版本（rebase 时本分支在 stage#3，
    用 --theirs；merge 时本分支在 stage#2，用 --ours）；取不到才退回工作区，
    并且必须先把冲突标记拍平，绝不把标记写进仓库。
    """
    target = repo.path / path
    checkout = repo.git("checkout", side, "--", path, check=False)
    if checkout.returncode == 0 and target.exists():
        repo.git("add", "--sparse", "--", path)
        warn(f"无法自动合并，保留本分支内容：{path}")
        return
    if target.exists():
        try:
            raw = target.read_bytes()
        except OSError:
            raw = b""
        if b"\x00" in raw[:8192]:
            repo.git("add", "--sparse", "--", path)
            warn(f"无法自动合并，保留本分支二进制内容：{path}")
            return
        text = raw.decode("utf-8", errors="replace")
        cleaned = _flatten_conflicts(_lines(text))
        target.write_text("\n".join(cleaned) + ("\n" if cleaned else ""), encoding="utf-8")
        repo.git("add", "--sparse", "--", path)
        warn(f"无法自动合并，保留本分支内容（已清理冲突标记）：{path}")
        return
    repo.git("checkout", "--theirs", "--", path, check=False)
    repo.git("add", "--sparse", "--", path, check=False)
    warn(f"无法自动合并，采用对侧版本：{path}")


def _parse_unmerged(repo: Repo) -> dict[str, dict[int, str]]:
    """git ls-files -u → {path: {stage: blob}}。"""
    result: dict[str, dict[int, str]] = {}
    for line in (repo.git("ls-files", "-u").stdout or "").splitlines():
        parts = line.split("\t")
        if len(parts) != 2:
            continue
        meta = parts[0].split()
        if len(meta) < 3:
            continue
        mode, blob, stage = meta[0], meta[1], meta[2]
        _ = mode
        result.setdefault(parts[1], {})[int(stage)] = blob
    return result


def _resolve_conflicts(repo: Repo, resolved: set[str], *, keep_side: str = "--theirs") -> bool:
    """解决当前冲突集；返回 True 表示「所有冲突都已处理，可以继续」。

    keep_side 指向「本分支」在索引中的一侧：rebase 用 --theirs（stage#3），
    merge 用 --ours（stage#2）。
    """
    conflicts = _parse_unmerged(repo)
    if not conflicts:
        return False
    seen_before = False
    for path, stages in conflicts.items():
        if path in resolved:


            seen_before = True
            warn(f"冲突在本轮重复出现，停止自动处理：{path}")
            continue
        if path in LOCAL_WINS_PATHS or path.startswith(LOCAL_WINS_PREFIXES):

            _keep_branch_version(repo, path, side=keep_side)
            resolved.add(path)
            continue
        if _is_binary_path(path):
            _keep_branch_version(repo, path, side=keep_side)
            resolved.add(path)
            continue
        if 1 not in stages or 2 not in stages or 3 not in stages:
            _keep_branch_version(repo, path, side=keep_side)
            resolved.add(path)
            continue
        ours_text = repo.git("show", stages[2]).stdout or ""
        base_text = repo.git("show", stages[1]).stdout or ""
        theirs_text = repo.git("show", stages[3]).stdout or ""
        if _is_binary_path(path) or "\x00" in ours_text[:8192] or "\x00" in theirs_text[:8192]:
            _keep_branch_version(repo, path, side=keep_side)
            resolved.add(path)
            continue
        merged = _line_merge(ours_text, base_text, theirs_text, path)
        if merged is None:
            _keep_branch_version(repo, path, side=keep_side)
        else:
            _write_merged(repo, path, merged, stages)
        resolved.add(path)
    return not seen_before


def _rebase_in_progress(repo: Repo) -> bool:
    """git 自己用这两个目录判断「正在 rebase」。"""
    git_dir = repo.path / ".git"
    return (git_dir / "rebase-merge").exists() or (git_dir / "rebase-apply").exists()


def _abort_rebase(repo: Repo) -> None:
    repo.git("rebase", "--abort", check=False)
    shutil.rmtree(repo.path / ".git" / "rebase-merge", ignore_errors=True)
    shutil.rmtree(repo.path / ".git" / "rebase-apply", ignore_errors=True)


def sync_to_remote(repo: Repo, branch: str) -> str:
    """把本分支同步到 origin/<branch>。

    返回："done"（已就位）/ "elsewhere"（rebase 之后落在别的提交上，应当重试 push）。
    """
    repo.git("fetch", "origin", branch)
    remote_rev = repo.git("rev-parse", f"refs/remotes/origin/{branch}").stdout.strip()
    head_rev = repo.out("rev-parse", "HEAD")
    if head_rev == remote_rev:
        log(f"本地已与 origin/{branch}（{remote_rev[:8]}）一致")
        return "done"
    if repo.git("merge-base", "--is-ancestor", remote_rev, "HEAD", check=False).returncode == 0:
        log(f"本地领先 origin/{branch}（{remote_rev[:8]}），直接推送")
        return "done"

    log(f"远端已前进到 {remote_rev[:8]}，rebase 到 origin/{branch}")



    rebase = repo.git("rebase", "--autostash", f"origin/{branch}", check=False)
    if rebase.returncode == 0:
        return "done"

    resolved: set[str] = set()
    for round_no in range(1, 41):
        if not _rebase_in_progress(repo):
            break
        if not _resolve_conflicts(repo, resolved):
            break
        cont = repo.git("rebase", "--continue", check=False)
        if cont.returncode == 0:
            return "done"
        if not _parse_unmerged(repo):

            warn("rebase 无冲突但无法继续，放弃本次 rebase")
            break
        log(f"仍有冲突，继续处理（第 {round_no} 轮）")

    if not _rebase_in_progress(repo) and _parse_unmerged(repo) == {}:

        log("rebase 已完成")
        return "done"

    warn("rebase 未能自动完成，已放弃并回到推之前的状态（本次改动仍在本地提交里）")
    _abort_rebase(repo)
    return "elsewhere"


def reconcile_remote_merge(repo: Repo, branch: str) -> bool:
    """把远端新增提交合并进本地，保留并发写入（如 inbox 新事件），绝不覆盖远端。

    强制补跑使用：本地数据与远端并发变更冲突时保留本分支内容，但远端独有的
    提交与新增文件（队列事件等）必须原样保留，因此用 merge 而不是 force push。
    """
    repo.git("fetch", "origin", branch)
    remote_rev = repo.out("rev-parse", f"refs/remotes/origin/{branch}")
    head_rev = repo.out("rev-parse", "HEAD")
    if head_rev == remote_rev:
        return True
    if repo.git("merge-base", "--is-ancestor", remote_rev, "HEAD", check=False).returncode == 0:
        return True
    log(f"远端已前进到 {remote_rev[:8]}，合并远端并发提交（保留本分支内容）")
    merge = repo.git(
        "merge",
        "--no-ff",
        "--no-edit",
        "-m",
        f"汇流｜保留并发提交并合并远端 {branch} · {_commit_stamp()} [skip ci]",
        remote_rev,
        check=False,
    )
    if merge.returncode != 0:
        resolved: set[str] = set()
        for _ in range(1, 41):
            if not _parse_unmerged(repo):
                break
            if not _resolve_conflicts(repo, resolved, keep_side="--ours"):
                break
            cont = repo.git("commit", "--no-edit", check=False)
            if cont.returncode == 0:
                break
        if _parse_unmerged(repo):
            warn("合并远端并发提交失败，放弃本次合并")
            repo.git("merge", "--abort", check=False)
            return False
    if repo.git("rev-parse", "--verify", "MERGE_HEAD", check=False).returncode == 0:
        repo.git("commit", "--no-edit", check=False)
    return True


def build_staging_branch(run_id: str, workflow: str) -> str:
    safe = "".join(ch if ch.isalnum() or ch in "-_" else "-" for ch in workflow).strip("-") or "tenshi"
    return f"{STAGING_PREFIX}/{safe}-{run_id}"


def commit_unit(
    repo: Repo,
    files: list[str],
    message: str,
    *,
    skip_extras: bool = True,
) -> bool:
    """按 whitelist 暂存并提交。返回 True 表示产生了新提交。"""
    staged: list[str] = []
    for path in files:
        if not (repo.path / path).exists():
            continue
        if skip_extras and path.endswith(RUNTIME_SKIP_SUFFIXES):
            continue
        staged.append(path)
    if not staged:
        warn("指定的文件都不存在，没有可提交的内容")
        return False


    repo.git("add", "--sparse", "--", *staged)
    diff = repo.git("diff", "--cached", "--quiet", check=False)
    if diff.returncode == 0:
        log("工作区没有产生新变更（可能本次运行没写数据），无需提交")
        return False
    branch = repo.git("rev-parse", "--abbrev-ref", "HEAD").stdout.strip() or "HEAD"
    repo.git("commit", "-m", message)
    repo.committed_sha = repo.out("rev-parse", "HEAD")
    log(f"已提交到 {branch}：{repo.committed_sha[:8]}")
    return True


def write_github_output(**values: str) -> None:
    """把结果写给 workflow 的 $GITHUB_OUTPUT（没有该变量时静默跳过）。"""
    path = os.environ.get("GITHUB_OUTPUT")
    if not path:
        return
    try:
        with open(path, "a", encoding="utf-8") as handle:
            for key, value in values.items():
                if value:
                    handle.write(f"{key}={value}\n")
    except OSError as exc:
        warn(f"写 GITHUB_OUTPUT 失败：{exc}")


def verify_landed(repo: Repo, branch: str, sha: str) -> bool:
    """push 之后本地核对：远端分支是否真的已经包含这次提交。

    这是「落库保证」的真正落点 —— 只依赖 git 自己（push 之后的一次浅 fetch），
    不依赖 gh、不依赖令牌额外权限、也不怕 GitHub API 抖动。
    """
    if not sha:
        return True
    try:
        repo.git("fetch", "origin", branch)
        remote_rev = repo.out("rev-parse", f"refs/remotes/origin/{branch}")
    except SyncError as exc:
        warn(f"落库核对无法完成（fetch 失败），以 push 返回值作为结论：{exc}")
        return True
    if remote_rev == sha:
        log(f"落库核对通过：{branch} 就在本次提交 {sha[:8]}")
        return True
    if repo.git("merge-base", "--is-ancestor", sha, remote_rev, check=False).returncode == 0:
        log(f"落库核对通过：{sha[:8]} 已在 {branch}（{remote_rev[:8]}）的历史里")
        return True

    warn(f"落库核对未通过：{sha[:8]} 不在 {branch}（{remote_rev[:8]}）的历史里")
    return False


def push_direct(
    repo: Repo,
    branch: str,
    *,
    tier: str,
    attempts: int | None = None,
    base_delay: float | None = None,
    max_delay: float | None = None,
    force: bool = False,
) -> bool:
    """带正确同步与退避的重试推送。被抢推时重试，绝不静默失败。"""
    default_attempts, default_base, default_max = TIER_BUDGET.get(tier, TIER_BUDGET["edge"])
    attempts = attempts or default_attempts
    base_delay = base_delay if base_delay is not None else default_base
    max_delay = max_delay if max_delay is not None else default_max

    last_error = ""
    forced_attempt = False
    for attempt in range(1, attempts + 1):

        repo.refresh_head()
        push = repo.git("push", "origin", f"HEAD:refs/heads/{branch}", check=False)
        if push.returncode == 0:
            log(f"已推送到 {branch}（第 {attempt}/{attempts} 次尝试）")
            if verify_landed(repo, branch, repo.pushed_sha):
                return True
            last_error = "push 返回成功，但远端历史里没有这次提交"
        else:
            last_error = (push.stderr or push.stdout or "").strip()
            log(f"推送被拒（第 {attempt}/{attempts} 次）：{last_error.splitlines()[-1] if last_error else '未知原因'}")

        if force and not forced_attempt:
            # Escalated catch-up (third day after two failed days): reconcile by
            # merging remote-only commits into this run instead of force-overwriting
            # the branch. The Worker queues new inbox events on main while a long
            # catch-up task is still running; a force push would silently erase them
            # and the dispatched workflow would fail with event_not_found.
            forced_attempt = True
            if reconcile_remote_merge(repo, branch):
                log("已合并远端并发提交并保留新增文件，重试推送")
                continue
            warn("合并远端并发提交失败，继续按常规同步重试")

        if attempt == attempts:
            break
        _abort_rebase(repo)
        try:
            sync_to_remote(repo, branch)
        except SyncError as exc:
            warn(f"同步远端失败：{exc}")
        delay = min(max_delay, base_delay * (2 ** (attempt - 1))) + random.uniform(0, 1.0)
        log(f"{delay:.1f}s 后重试")
        time.sleep(delay)

    err(f"连续 {attempts} 次都没能把改动推到 {branch}。最后一次错误：{last_error or '（git 没有输出）'}")
    return False


def push_branch(
    repo: Repo,
    branch: str,
    run_id: str,
    workflow: str,
    *,
    attempts: int = 3,
    base_delay: float = 2.0,
) -> bool:
    """边缘工具路径：把提交推到一个没人会碰的独立分支（永不与 main 抢）。"""
    target = build_staging_branch(run_id, workflow)
    last_error = ""
    for attempt in range(1, attempts + 1):
        push = repo.git("push", "origin", f"HEAD:refs/heads/{target}", check=False)
        if push.returncode == 0:
            log(f"已推送到独立分支 {target}（等 merge-staging 汇流到 {DEFAULT_BRANCH}）")

            try:
                head = repo.out("rev-parse", "HEAD")
                remote = repo.git("ls-remote", "--heads", "origin", target, check=False)
                remote_sha = (remote.stdout or "").split()[0] if (remote.stdout or "").strip() else ""
            except (SyncError, IndexError):
                remote_sha, head = "", ""
            if head and remote_sha and head != remote_sha:
                last_error = f"分支 {target} 推送后核对不一致：local={head[:8]} remote={remote_sha[:8]}"
                warn(last_error)
            else:
                return True
        else:
            last_error = (push.stderr or push.stdout or "").strip()
        delay = base_delay * attempt
        log(f"分支推送失败（第 {attempt}/{attempts} 次），{delay:.0f}s 后重试")
        time.sleep(delay)
    err(f"独立分支 {target} 推送失败：{last_error or '（git 没有输出）'}")
    return False





def list_staging_branches(repo: Repo) -> list[str]:
    proc = repo.git("ls-remote", "--heads", "origin", f"{STAGING_PREFIX}/*", check=False)
    if proc.returncode != 0:
        raise SyncError(f"列远端分支失败：{(proc.stderr or '').strip()}")
    branches = []
    for line in (proc.stdout or "").splitlines():
        parts = line.split()
        if len(parts) == 2 and parts[1].startswith("refs/heads/"):
            branches.append(parts[1][len("refs/heads/") :])
    return sorted(branches)


def _resolve_staging_logs(repo: Repo) -> bool:
    """恢复分支只自动处理两端均为追加的文本日志，不猜哪份私有状态更新。"""
    def blob(sha: str) -> bytes:
        return subprocess.check_output(["git", "cat-file", "blob", sha], cwd=repo.path)

    conflicts = _parse_unmerged(repo)
    if not conflicts:
        return False
    for path, stages in conflicts.items():
        if not path.startswith("logs/") or _is_binary_path(path) or not {2, 3} <= stages.keys():
            return False
        base = blob(stages[1]) if 1 in stages else b""
        ours = blob(stages[2])
        theirs = blob(stages[3])
        if not ours.startswith(base) or not theirs.startswith(base):
            return False
        if b"\x00" in ours or b"\x00" in theirs or (ours and not ours.endswith(b"\n")):
            return False
        target = repo.path / path
        if target.is_symlink():
            return False
        target.write_bytes(ours + theirs[len(base):])
        repo.git("add", "--sparse", "--", path)
    return True


def _merge_staging_branch(repo: Repo, branch: str, branch_sha: str) -> bool:
    """只有确认汇流成功才清理本次读取的恢复分支。"""
    merge = repo.git(
        "merge",
        "--no-ff",
        "--no-edit",
        "-m",
        f"汇流｜{branch} 并入 {DEFAULT_BRANCH} · {_commit_stamp()} [skip ci]",
        branch_sha,
        check=False,
    )
    if merge.returncode != 0:
        if not _resolve_staging_logs(repo) or repo.git("commit", "--no-edit", check=False).returncode:
            repo.git("merge", "--abort", check=False)
            warn(f"{branch} 未能安全合并，保留分支不动")
            return False
    repo.git("merge-base", "--is-ancestor", branch_sha, "HEAD")
    # The lease applies only to the staging deletion. Main must fast-forward.
    ref = f"refs/heads/{branch}"
    push = repo.git(
        "push", "--atomic", f"--force-with-lease={ref}:{branch_sha}", "origin",
        f"HEAD:refs/heads/{DEFAULT_BRANCH}", f":{ref}", check=False,
    )
    if push.returncode != 0:
        warn(f"{branch} 汇流推送未完成，重新核对远端")
        return False
    log(f"已汇流 {branch} 到 {DEFAULT_BRANCH} 并删除该分支")
    return True


def merge_staging(repo: Repo) -> int:
    """把所有 bot-staging/* 分支汇流进 main。"""
    repo.git("fetch", "origin", DEFAULT_BRANCH)
    repo.git("checkout", "-B", DEFAULT_BRANCH, f"origin/{DEFAULT_BRANCH}")
    branches = list_staging_branches(repo)
    if not branches:
        log("没有待汇流的 bot-staging 分支")
        return 0

    for branch in branches:
        # A single-branch Actions checkout has no local staging refs. ls-remote
        # only lists names; fetch the actual tip before resolving its commit.
        repo.git("fetch", "origin", f"refs/heads/{branch}")
        sha = repo.out("rev-parse", "FETCH_HEAD")
        log(f"汇流 {branch}（{sha[:8]}）")
        for attempt in range(3):
            previous = repo.out("rev-parse", f"origin/{DEFAULT_BRANCH}")
            if _merge_staging_branch(repo, branch, sha):
                break
            repo.git("fetch", "origin", DEFAULT_BRANCH)
            repo.git("checkout", "-B", DEFAULT_BRANCH, f"origin/{DEFAULT_BRANCH}")
            if repo.head() == previous or attempt == 2:
                return 1
    return 0


def _git_identity(args: argparse.Namespace) -> tuple[str, str]:
    """解析 git 提交身份。

    优先级：命令行 > 环境变量 > 角色默认值。
    必须在任何 commit 之前写进仓库 config —— runner 容器里没有全局身份，
    缺了它 git commit 会以 128 失败（"Author identity unknown"）。
    """
    name = (getattr(args, "git_name", "") or os.environ.get("TENSHI_GIT_NAME", "") or DEFAULT_GIT_NAME).strip()
    email = (
        getattr(args, "git_email", "") or os.environ.get("TENSHI_GIT_EMAIL", "") or DEFAULT_GIT_EMAIL
    ).strip()
    if not name or not email:
        raise SyncError(
            "git 提交身份为空：请用 --git-name/--git-email 或 TENSHI_GIT_NAME/TENSHI_GIT_EMAIL 指定"
        )
    return name, email


def _setup_repo(path: Path, *, identity: tuple[str, str] | None = None) -> Repo:
    repo = Repo(path=path)
    if not (path / ".git").exists():
        raise SyncError(f"{path} 不是 git 仓库（checkout 没生效？）")
    repo.git("config", "remote.origin.fetch", f"+refs/heads/*:refs/remotes/origin/*", check=False)
    if identity is not None:
        name, email = identity


        repo.git("config", "user.name", name)
        repo.git("config", "user.email", email)
        log(f"git 提交身份：{name} <{email}>")
    return repo


def cmd_push(args: argparse.Namespace) -> int:
    repo = _setup_repo(Path(args.repo).resolve(), identity=_git_identity(args))
    tier = args.tier
    commits = commit_unit(repo, args.files or [], args.message, skip_extras=True)
    write_github_output(committed_sha=repo.committed_sha, committed="true" if commits else "false")
    if not commits and not args.push_when_clean:
        return 0

    if tier in DIRECT_TIERS:
        ok = push_direct(repo, args.branch, tier=tier, force=getattr(args, "force_on_conflict", False))
    else:
        run_id = args.run_id or os.environ.get("GITHUB_RUN_ID") or str(int(time.time()))
        workflow = args.workflow or os.environ.get("GITHUB_WORKFLOW") or "tenshi"
        ok = push_branch(repo, args.branch, run_id, workflow)
    if not ok:
        err(
            "改动没能落库。请检查网络/令牌权限（TENSHI_BOT_ACTION_TOKEN 是否还有 "
            "Contents: write），并确认没有别的流程在长时间占着远端分支。"
        )
        return 1
    write_github_output(committed_sha=repo.committed_sha, pushed="true")
    return 0


def cmd_merge_staging(args: argparse.Namespace) -> int:
    repo = _setup_repo(Path(args.repo).resolve(), identity=_git_identity(args))
    return merge_staging(repo)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Tenshi 推送落库统一入口")
    parser.add_argument("--repo", default=".", help="tenshi 检出的工作目录")
    parser.add_argument(
        "--git-name",
        default="",
        help=f"提交身份的用户名（默认 {DEFAULT_GIT_NAME}，可用 TENSHI_GIT_NAME 覆盖）",
    )
    parser.add_argument(
        "--git-email",
        default="",
        help=f"提交身份的邮箱（默认 {DEFAULT_GIT_EMAIL}，可用 TENSHI_GIT_EMAIL 覆盖）",
    )

    sub = parser.add_subparsers(dest="command", required=True)

    push = sub.add_parser("push", help="提交并推送本轮产生的文件")
    push.add_argument("--tier", required=True, choices=sorted(TIER_BUDGET))
    push.add_argument("--message", required=True)
    push.add_argument("--files", nargs="*", default=[])
    push.add_argument("--branch", default=DEFAULT_BRANCH)
    push.add_argument("--run-id", default="")
    push.add_argument("--workflow", default="")
    push.add_argument(
        "--push-when-clean",
        action="store_true",
        help="没有任何变更时也照样走一次 push（一般不需要）",
    )
    push.add_argument(
        "--force-on-conflict",
        action="store_true",
        help="推送被拒时用 --force-with-lease 覆盖远端（仅强制补跑使用）",
    )
    push.set_defaults(func=cmd_push)

    merge = sub.add_parser("merge-staging", help="把 bot-staging/* 汇流回 main")
    merge.set_defaults(func=cmd_merge_staging)

    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        return int(args.func(args))
    except SyncError as exc:
        err(str(exc))
        return 1
    except Exception as exc:
        err(f"未预期错误：{type(exc).__name__}: {exc}")
        return 1


if __name__ == "__main__":
    sys.exit(main())
