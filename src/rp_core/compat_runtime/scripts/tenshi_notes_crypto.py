# SPDX-License-Identifier: AGPL-3.0-only

r"""
离线「明文 JSON ↔ 可读 Markdown」互转工具（开发工具）。

说明：文件名 `tenshi_notes_crypto.py` 为历史命名保留（早期 Tenshi.json 是密文，
本脚本当时负责加解密）。现在 Tenshi.json 由运行时直接以明文 JSON 读写，
本脚本不再涉及任何加解密，只做可读 Markdown 与运行时 JSON 之间的互转：

- export: 合并读取根目录 Tenshi.json 与 data/archive/tenshi_diary-YYYY-MM.json，导出为可读 Markdown；
- import: 读取 Markdown，按月写回：最新月份写根 Tenshi.json，更早月份写
  data/archive/tenshi_diary-YYYY-MM.json 及同名 .json.gz（可读缩进 JSON，与运行时写出格式一致；
  条目只有日期 id 与正文）。旧的日记月归档会被这次导入的完整内容替换。

正文中恰好为分隔符 `---` 的行在导出时会转义成 `\---`，导入时还原，保证往返不丢内容。
"""

import argparse
import gzip
import json
import os
import re
from typing import Dict, List, Optional


DIARY_ARCHIVE_PREFIX = "tenshi_diary-"
_MONTH_RE = re.compile(r"^\d{4}-(?:0[1-9]|1[0-2])$")
_DAY_ID_RE = re.compile(r"^\d{4}-(?:0[1-9]|1[0-2])-\d{2}$")


def _project_root() -> str:
    return os.environ["RP_RUNTIME_ROOT"]


def _note_json_path(root: str) -> str:
    return os.path.join(root, "Tenshi.json")


def _archive_dir(root: str) -> str:
    return os.path.join(root, "data", "archive")


def _entry_month(entry: Dict) -> Optional[str]:
    _id = entry.get("id") if isinstance(entry, dict) else None
    if isinstance(_id, str) and _DAY_ID_RE.match(_id):
        return _id[:7]
    return None


def _load_entries_from_json(path: str) -> List[Dict]:
    """读取运行时的明文 Tenshi.json，返回条目列表。"""
    if not os.path.exists(path):
        return []
    with open(path, "r", encoding="utf-8") as f:
        raw = f.read().strip()
    if not raw:
        return []
    try:
        obj = json.loads(raw)
    except json.JSONDecodeError as e:
        raise ValueError(
            "Tenshi.json 不是合法的明文 JSON，请先修复该文件（本工具只处理明文 JSON）。"
        ) from e
    if not isinstance(obj, list):
        raise ValueError("Tenshi.json 的 payload 必须是 JSON list。")
    out: List[Dict] = []
    for it in obj:
        if isinstance(it, dict):
            out.append(it)
    return out


def _load_all_entries(root: str) -> List[Dict]:
    """合并根 Tenshi.json 与月归档；同 id 以根为准，返回 newest-first。"""
    out: List[Dict] = []
    seen = set()
    sources = [("Tenshi.json", _note_json_path(root))]
    archive_dir = _archive_dir(root)
    found: Dict[str, str] = {}
    if os.path.isdir(archive_dir):
        for name in sorted(os.listdir(archive_dir)):
            if not name.startswith(DIARY_ARCHIVE_PREFIX):
                continue
            if name.endswith(".json.gz"):
                month, gz = name[len(DIARY_ARCHIVE_PREFIX):-len(".json.gz")], True
            elif name.endswith(".json"):
                month, gz = name[len(DIARY_ARCHIVE_PREFIX):-len(".json")], False
            else:
                continue
            if not _MONTH_RE.match(month):
                continue
            path = os.path.join(archive_dir, name)
            if month not in found or (not gz and found[month].endswith(".gz")):
                found[month] = path
    sources += [(os.path.basename(p), p) for _m, p in sorted(found.items(), reverse=True)]

    for label, path in sources:
        if not os.path.exists(path):
            continue
        try:
            if path.endswith(".gz"):
                with gzip.open(path, "rt", encoding="utf-8") as f:
                    raw = f.read().strip()
                obj = json.loads(raw) if raw else []
            else:
                obj = _load_entries_from_json(path)
        except Exception as e:
            if label == "Tenshi.json":
                raise
            raise ValueError(f"日记月归档 {label} 不是合法的明文 JSON list。") from e
        if not isinstance(obj, list):
            raise ValueError(f"{label} 的 payload 必须是 JSON list。")
        for it in obj:
            if isinstance(it, dict):
                _id = it.get("id")
                if isinstance(_id, str):
                    if _id in seen:
                        continue
                    seen.add(_id)
                out.append(it)
    out.sort(key=lambda e: str(e.get("id") or ""), reverse=True)
    return out


def _write_json_atomic(path: str, entries: List[Dict]) -> None:
    payload = json.dumps(entries, ensure_ascii=False, indent=2)
    tmp = f"{path}.tmp.{os.getpid()}"
    try:
        with open(tmp, "w", encoding="utf-8") as f:
            f.write(payload)
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            os.remove(tmp)


def _write_archive_month(root: str, month: str, entries: List[Dict]) -> str:
    archive_dir = _archive_dir(root)
    os.makedirs(archive_dir, exist_ok=True)
    json_path = os.path.join(archive_dir, f"{DIARY_ARCHIVE_PREFIX}{month}.json")
    gz_path = json_path + ".gz"
    _write_json_atomic(json_path, entries)
    payload = json.dumps(entries, ensure_ascii=False, indent=2).encode("utf-8")
    tmp = f"{gz_path}.tmp.{os.getpid()}"
    try:
        with open(tmp, "wb") as raw:
            with gzip.GzipFile(filename="", mode="wb", fileobj=raw, mtime=0) as gz:
                gz.write(payload)
        os.replace(tmp, gz_path)
    finally:
        if os.path.exists(tmp):
            os.remove(tmp)
    return json_path


_MD_SEPARATOR = "---"


def _escape_md_body_line(line: str) -> str:
    """正文中恰好是分隔符的行需要转义，否则导入时会被误当成条目结束标记。"""
    if line.strip() == _MD_SEPARATOR:
        return line.replace(_MD_SEPARATOR, "\\" + _MD_SEPARATOR, 1)
    return line


def _unescape_md_body_line(line: str) -> str:
    if line.strip() == "\\" + _MD_SEPARATOR:
        return line.replace("\\" + _MD_SEPARATOR, _MD_SEPARATOR, 1)
    return line


def export_to_md(temp_md_path: str) -> None:
    """把整本日记（根 + 月归档）导出为可读 Markdown（id + 空行 + 正文 + ---）。"""
    root = _project_root()
    entries = _load_all_entries(root)

    lines: List[str] = []
    # 最新在上，按 id 排序（与运行时代码逻辑一致）
    entries_sorted = sorted(entries, key=lambda e: e.get("id", ""), reverse=False)
    for ent in entries_sorted:
        _id = ent.get("id", "")
        txt = (ent.get("text", "") or "").strip()
        lines.append(_id)
        lines.append("")
        body_lines = txt.splitlines()
        if not body_lines:
            body_lines = [""]
        for body_line in body_lines:
            lines.append(_escape_md_body_line(body_line))
        lines.append(_MD_SEPARATOR)
    content = "\n".join(lines).rstrip() + "\n"
    with open(temp_md_path, "w", encoding="utf-8") as f:
        f.write(content)
    print(f"已导出 {len(entries_sorted)} 条记录到：{temp_md_path}")


def import_from_md(temp_md_path: str) -> None:
    """把可读 Markdown 按月写回整本日记（最新月进根 Tenshi.json，旧月进归档）。"""
    root = _project_root()
    json_path = _note_json_path(root)

    if not os.path.exists(temp_md_path):
        raise FileNotFoundError(temp_md_path)
    with open(temp_md_path, "r", encoding="utf-8") as f:
        lines = [l.rstrip("\n") for l in f]

    blocks: List[List[str]] = []
    cur: List[str] = []
    for line in lines:
        if line.strip() == _MD_SEPARATOR:
            if cur:
                blocks.append(cur)
                cur = []
        else:
            cur.append(line)
    if cur:
        blocks.append(cur)

    entries: List[Dict] = []
    for b in blocks:
        if not b:
            continue
        # 约定：第一行是日期 id，第二行通常为空，从第三行起为正文
        day = (b[0] or "").strip()
        body = "\n".join(_unescape_md_body_line(l) for l in b[2:]).strip()
        if not day or not body:
            continue
        # id 形如 2026-10-26；也接受旧形态 2026-10-25-09-00，取日期部分
        m = re.match(r"^(\d{4}-\d{2}-\d{2})", day)
        if not m:
            continue
        entries.append({"id": m.group(1), "text": body})

    # newest-first by id
    entries.sort(key=lambda e: e["id"], reverse=True)

    buckets: Dict[str, List[Dict]] = {}
    for ent in entries:
        month = _entry_month(ent)
        if month:
            buckets.setdefault(month, []).append(ent)
    newest_month = max(buckets) if buckets else None
    root_entries = [
        e for e in entries
        if (m := _entry_month(e)) is None or m == newest_month
    ]

    written = []
    for month in sorted(buckets):
        if month != newest_month:
            written.append(_write_archive_month(root, month, buckets[month]))
    _write_json_atomic(json_path, root_entries)

    # 导入是整本替换：删掉新内容里已不存在的旧月归档，避免删掉的旧日记读时又冒出来。
    archive_dir = _archive_dir(root)
    keep_months = {m for m in buckets if m != newest_month}
    if os.path.isdir(archive_dir):
        for name in sorted(os.listdir(archive_dir)):
            if not name.startswith(DIARY_ARCHIVE_PREFIX):
                continue
            if name.endswith(".json.gz"):
                month = name[len(DIARY_ARCHIVE_PREFIX):-len(".json.gz")]
            elif name.endswith(".json"):
                month = name[len(DIARY_ARCHIVE_PREFIX):-len(".json")]
            else:
                continue
            if _MONTH_RE.match(month) and month not in keep_months:
                os.remove(os.path.join(archive_dir, name))

    print(f"已将 {len(entries)} 条记录从 {temp_md_path} 写入：{json_path}")
    for path in written:
        print(f"  旧月份归档：{path}（及同名 .json.gz）")


def main() -> int:
    ap = argparse.ArgumentParser(
        description="在明文 Tenshi.json 与可读 Markdown 之间互转 Tenshi 的私人碎碎念。"
    )
    sub = ap.add_subparsers(dest="cmd", required=True)

    p_exp = sub.add_parser("export", help="将 Tenshi.json 导出为可读 markdown 文件。")
    p_exp.add_argument(
        "--out",
        default="Tenshi_temp.md",
        help="输出 markdown 路径（默认：仓库根目录下 Tenshi_temp.md）。",
    )

    p_imp = sub.add_parser("import", help="将 markdown 文件写回 Tenshi.json。")
    p_imp.add_argument(
        "src",
        help="包含 note blocks 的源 markdown 路径（id + 空行 + 正文 + ---）。",
    )

    args = ap.parse_args()
    if args.cmd == "export":
        out_path = args.out
        if not os.path.isabs(out_path):
            out_path = os.path.join(_project_root(), out_path)
        export_to_md(out_path)
    elif args.cmd == "import":
        src_path = args.src
        if not os.path.isabs(src_path):
            src_path = os.path.join(_project_root(), src_path)
        import_from_md(src_path)
    else:
        ap.print_help()
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
