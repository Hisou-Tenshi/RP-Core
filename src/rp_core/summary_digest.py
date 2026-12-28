# SPDX-License-Identifier: AGPL-3.0-only
"""Mechanical before/after digest of the private archive after a summary run.

No model is called here. Every line is copied from the archive files before and
after the summary task, so the owner can audit what the model's summary merged
without trusting a second round of paraphrasing. The diary is never quoted:
only entry counts, character totals and how many entries changed are reported.
"""

from __future__ import annotations

import difflib
import gzip
import hashlib
import json
import os
import re
import sqlite3
from collections import Counter
from datetime import datetime, timedelta, timezone
from pathlib import Path

from rp_core import identity
from rp_core.mail import send_cf_email
from rp_core.storage import system_dir

DEFAULT_FROM_NAME = "天子·卷宗"
DEFAULT_TO_NAME = "大小姐"
FROM_NAME_ENV = "CF_EMAIL_FROM_NAME_SUMMARY"
BASELINE_RELATIVE_PATH = ".rp/summary_digest_baseline.json.gz"
DIARY_NOTE = "她说这是她的秘密，不给人看。"
# 改写只展示改动附近；相近的改动合并为一组，避免整段未改文字淹没差异。
DIFF_CONTEXT = 12
DIFF_MERGE_GAP = 12
LINE_CONTEXT = 1
LINE_MERGE_GAP = 2
LOG_MARKERS = (
    "[PrefMerge]",
    "[IdentityFold]",
    "Pruned ",
    "已裁剪",
    "【系统体检】",
    "已保存 summary cursor",
    "已基于 summary cursor",
    "条待总结消息",
)


def _read_json(path: Path, default):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return default


def _month_files(directory: Path) -> dict:
    if not directory.is_dir():
        return {}
    return {path.stem: _read_json(path, {}) for path in sorted(directory.glob("*.json"))}


def _memory_counts(path: Path) -> dict:
    counts: dict[str, int] = {}
    if not path.is_file():
        return counts
    try:
        connection = sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=5)
    except sqlite3.Error:
        return counts
    try:
        for kind, number in connection.execute(
            "SELECT type, COUNT(*) FROM memory_items GROUP BY type"
        ):
            counts[str(kind or "")] = int(number)
        total = connection.execute("SELECT COUNT(*) FROM memory_items").fetchone()
        if total:
            counts["__total__"] = int(total[0])
    except sqlite3.Error:
        return {}
    finally:
        connection.close()
    return counts


def _diary_stats(path: Path) -> dict:
    """汇总根 Tenshi.json 与 data/archive/tenshi_diary-YYYY-MM.json(.gz)。

    只保留数量、总字数、内容哈希；月片轮转不应被误报成日记被删。
    """
    path = Path(path)
    found: dict[str, Path] = {}
    archive_dir = path.parent / "data" / "archive"
    if archive_dir.is_dir():
        for candidate in sorted(archive_dir.iterdir()):
            if not candidate.is_file():
                continue
            match = re.match(
                r"^tenshi_diary-(\d{4}-(?:0[1-9]|1[0-2]))\.json(\.gz)?$",
                candidate.name,
            )
            if not match:
                continue
            month, compressed = match.group(1), bool(match.group(2))
            if month not in found or (not compressed and found[month].name.endswith(".gz")):
                found[month] = candidate
    sources = [path] + [found[month] for month in sorted(found, reverse=True)]
    hashes: dict[str, str] = {}
    chars = 0
    count = 0
    for source in sources:
        if source.name.endswith(".gz"):
            try:
                with gzip.open(source, "rt", encoding="utf-8") as handle:
                    entries = json.load(handle)
            except (OSError, ValueError):
                entries = []
        else:
            entries = _read_json(source, [])
        if not isinstance(entries, list):
            entries = []
        for index, entry in enumerate(entries):
            text = entry.get("text", "") if isinstance(entry, dict) else entry
            text = text if isinstance(text, str) else str(text)
            identifier = entry.get("id") if isinstance(entry, dict) else None
            if identifier is not None:
                key = str(identifier)
            elif source == path:
                key = str(index)
            else:
                key = f"{source.name}:{index}"
            if identifier is not None and key in hashes:
                continue
            count += 1
            chars += len(text)
            hashes[key] = hashlib.sha256(text.encode("utf-8")).hexdigest()[:16]
    return {"count": count, "chars": chars, "hashes": hashes}


def snapshot(root: Path) -> dict:
    """Capture the archive files a summary run is allowed to rewrite."""
    root = Path(root).resolve()
    log_path = root / "logs/summary_update.log"
    try:
        log_offset = log_path.stat().st_size
    except OSError:
        log_offset = 0
    return {
        "knowledge_base": _read_json(root / "data/knowledge_base.json", {}),
        "events": _month_files(root / "data/knowledge_base_events"),
        "shared_experience": _month_files(root / "data/knowledge_base_shared_experience"),
        "bond_state": _read_json(root / "data/bond_state.json", {}),
        "bond_ledger": _read_json(root / "data/bond_ledger.json", {}),
        "summary_cursor": _read_json(system_dir(root) / "summary_cursor.json", {}),
        "world_history": _read_json(root / "data/world_history.json", {}),
        "deferred_intents": _read_json(root / "data/deferred_intents.json", {}),
        "memory_counts": _memory_counts(root / "data/tenshi_memory.db"),
        "diary": _diary_stats(root / "Tenshi.json"),
        "log_offset": log_offset,
    }


def _json_text(value) -> str:
    if isinstance(value, str):
        return value
    return json.dumps(value, ensure_ascii=False, sort_keys=True)


def _format_ts(value) -> str:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return _json_text(value)
    moment = datetime.fromtimestamp(number, timezone(timedelta(hours=identity.offset_hours())))
    return f"{number}（{moment.strftime('%Y-%m-%d %H:%M:%S')}）"


def _pair_texts(old_texts: list[str], new_texts: list[str], threshold: float = 0.45):
    """Match new texts to old texts: exact multiset first, then similarity pairs."""
    remaining = list(range(len(old_texts)))
    unmatched_new: list[int] = []
    for ni, text in enumerate(new_texts):
        exact = next((oi for oi in remaining if old_texts[oi] == text), None)
        if exact is not None:
            remaining.remove(exact)
        else:
            unmatched_new.append(ni)
    candidates = []
    for ni in unmatched_new:
        for oi in remaining:
            ratio = difflib.SequenceMatcher(None, old_texts[oi], new_texts[ni]).ratio()
            if ratio >= threshold:
                candidates.append((ratio, ni, oi))
    candidates.sort(reverse=True)
    pairs: dict[int, int] = {}
    used_old: set[int] = set()
    for _, ni, oi in candidates:
        if ni in pairs or oi in used_old:
            continue
        pairs[ni] = oi
        used_old.add(oi)
    removed = [oi for oi in remaining if oi not in used_old]
    added = [ni for ni in unmatched_new if ni not in pairs]
    return pairs, added, removed


def _change_indexes(codes: list[tuple], gap: int) -> list[list[int]]:
    """Group non-equal opcodes separated by at most ``gap`` unchanged units."""
    groups: list[list[int]] = []
    for index, opcode in enumerate(codes):
        if opcode[0] == "equal":
            continue
        if groups and opcode[1] - codes[groups[-1][-1]][2] <= gap:
            groups[-1].append(index)
        else:
            groups.append([index])
    return groups


def _inline_diff_lines(
    old: str, new: str, *, context: int = DIFF_CONTEXT, gap: int = DIFF_MERGE_GAP
) -> list[str]:
    """Character-level diff: only changed spans plus a little surrounding text."""
    old = str(old)
    new = str(new)
    if old == new:
        return []
    codes = list(difflib.SequenceMatcher(None, old, new, autojunk=False).get_opcodes())
    groups = _change_indexes(codes, gap)
    if not groups:
        return []
    lines = [f"~ 改写（共 {len(groups)} 组；[-旧-] / {{+新+}} 标出实际改动，… 表示未改文字省略）"]
    for number, group in enumerate(groups, 1):
        first, last = group[0], group[-1]
        old_parts: list[str] = []
        new_parts: list[str] = []
        before = codes[first - 1] if first > 0 and codes[first - 1][0] == "equal" else None
        if before is not None:
            text = old[before[1] : before[2]]
            if len(text) > context + 3:
                old_parts.append("…" + text[-context:])
                new_parts.append("…" + text[-context:])
            else:
                old_parts.append(text)
                new_parts.append(text)
        for index in range(first, last + 1):
            tag, i1, i2, j1, j2 = codes[index]
            if tag == "equal":
                old_parts.append(old[i1:i2])
                new_parts.append(new[j1:j2])
            elif tag == "replace":
                old_parts.append(f"[-{old[i1:i2]}-]")
                new_parts.append(f"{{+{new[j1:j2]}+}}")
            elif tag == "delete":
                old_parts.append(f"[-{old[i1:i2]}-]")
            elif tag == "insert":
                new_parts.append(f"{{+{new[j1:j2]}+}}")
        after = codes[last + 1] if last + 1 < len(codes) and codes[last + 1][0] == "equal" else None
        if after is not None:
            text = old[after[1] : after[2]]
            if len(text) > context + 3:
                old_parts.append(text[:context] + "…")
                new_parts.append(text[:context] + "…")
            else:
                old_parts.append(text)
                new_parts.append(text)
        lines.append(f"  {number} 旧：{''.join(old_parts)}")
        lines.append(f"     新：{''.join(new_parts)}")
    return lines


def _line_diff_lines(
    old_text: str, new_text: str, *, context: int = LINE_CONTEXT, gap: int = LINE_MERGE_GAP
) -> list[str]:
    """Line-level diff for long prose: only changed lines and nearby context."""
    old_lines = str(old_text).splitlines()
    new_lines = str(new_text).splitlines()
    if old_lines == new_lines:
        return []
    codes = list(difflib.SequenceMatcher(None, old_lines, new_lines, autojunk=False).get_opcodes())
    groups = _change_indexes(codes, gap)
    if not groups:
        return []
    lines = [f"~ 改写（逐行，共 {len(groups)} 组；- 旧行 / + 新行，未改行只保留附近 {context} 行）"]
    for number, group in enumerate(groups, 1):
        first, last = group[0], group[-1]
        pieces: list[str] = []
        before = codes[first - 1] if first > 0 and codes[first - 1][0] == "equal" else None
        if before is not None:
            segment = old_lines[before[1] : before[2]]
            omitted = len(segment) - context
            if omitted > 0:
                pieces.append(f"    …（前略 {omitted} 行）…")
                segment = segment[-context:]
            pieces.extend(f"      {line}" for line in segment)
        for index in range(first, last + 1):
            tag, i1, i2, j1, j2 = codes[index]
            if tag == "equal":
                pieces.extend(f"      {line}" for line in old_lines[i1:i2])
            elif tag == "delete":
                pieces.extend(f"    -{line}" for line in old_lines[i1:i2])
            elif tag == "insert":
                pieces.extend(f"    +{line}" for line in new_lines[j1:j2])
            elif tag == "replace":
                pieces.extend(f"    -{line}" for line in old_lines[i1:i2])
                pieces.extend(f"    +{line}" for line in new_lines[j1:j2])
        after = codes[last + 1] if last + 1 < len(codes) and codes[last + 1][0] == "equal" else None
        if after is not None:
            segment = old_lines[after[1] : after[2]]
            omitted = len(segment) - context
            if omitted > 0:
                pieces.append(f"    …（后略 {omitted} 行）…")
                segment = segment[:context]
            pieces.extend(f"      {line}" for line in segment)
        lines.append(f"  {number} 第 {codes[first][1] + 1} 行附近：")
        lines.extend(pieces)
    return lines


def _emit_string_list(old: list, new: list, label: str, out: list[str], indent: str = "  "):
    old_items = [item for item in old if isinstance(item, str)] if isinstance(old, list) else []
    new_items = [item for item in new if isinstance(item, str)] if isinstance(new, list) else []
    if old_items == new_items:
        return
    if Counter(old_items) == Counter(new_items):
        out.append(f"{label}：顺序调整，条目内容未变（{len(old_items)} 条）")
        return
    out.append(f"{label}（{len(old_items)} → {len(new_items)}）")
    pairs, added, removed = _pair_texts(old_items, new_items)
    for ni, new_item in enumerate(new_items):
        if ni in added:
            out.append(f"{indent}+ 新增：「{new_item}」")
    for ni in sorted(pairs):
        oi = pairs[ni]
        out.extend(f"{indent}{line}" for line in _inline_diff_lines(old_items[oi], new_items[ni]))
    for oi in removed:
        out.append(f"{indent}- 删除：「{old_items[oi]}」")


def _state_text(item) -> str:
    if isinstance(item, dict):
        return str(item.get("text", ""))
    return str(item)


def _state_line(item) -> str:
    if isinstance(item, dict):
        return "；".join(f"{key}={value}" for key, value in item.items())
    return str(item)


def _emit_state_list(old, new, label: str, out: list[str]):
    old_items = old if isinstance(old, list) else []
    new_items = new if isinstance(new, list) else []
    if old_items == new_items:
        return
    out.append(f"{label}（{len(old_items)} → {len(new_items)}）")
    old_texts = [_state_text(item) for item in old_items]
    new_texts = [_state_text(item) for item in new_items]
    pairs, added, removed = _pair_texts(old_texts, new_texts)
    for ni, new_item in enumerate(new_items):
        if ni in added:
            out.append(f"  + 新增：{_state_line(new_item)}")
    for ni in sorted(pairs):
        oi = pairs[ni]
        out.extend(
            f"  {line}"
            for line in _inline_diff_lines(_state_line(old_items[oi]), _state_line(new_items[ni]))
        )
    for oi in removed:
        out.append(f"  - 删除：{_state_line(old_items[oi])}")


def _emit_added(label: str, value, out: list[str]):
    if isinstance(value, str):
        out.append(f"+ 新增 {label}：「{value}」")
    else:
        out.append(f"+ 新增 {label}：{_json_text(value)}")


def _emit_removed(label: str, value, out: list[str]):
    if isinstance(value, str):
        out.append(f"- 删除 {label}：「{value}」")
    else:
        out.append(f"- 删除 {label}：{_json_text(value)}")


def _emit_changed(label: str, old, new, out: list[str]):
    out.append(f"~ 修改 {label}：")
    if isinstance(old, str) and isinstance(new, str):
        lines = (
            _line_diff_lines(old, new)
            if "\n" in old or "\n" in new
            else _inline_diff_lines(old, new)
        )
        if lines:
            out.extend(f"    {line}" for line in lines[1:])
            return
    out.append(f"    旧：{_json_text(old)}")
    out.append(f"    新：{_json_text(new)}")


def _item_key(items: list) -> str | None:
    if not items or not all(isinstance(item, dict) for item in items):
        return None
    for key in ("id", "tag", "event_id", "package_id"):
        if all(key in item for item in items):
            return key
    return None


def _diff_value(old, new, prefix: str, out: list[str]):
    """Recursively quote leaf-level changes of two JSON values."""
    if old == new:
        return
    if isinstance(old, dict) and isinstance(new, dict):
        for key, value in new.items():
            child = f"{prefix}.{key}" if prefix else str(key)
            if key not in old:
                _emit_added(child, value, out)
            else:
                _diff_value(old[key], value, child, out)
        for key, value in old.items():
            if key not in new:
                child = f"{prefix}.{key}" if prefix else str(key)
                _emit_removed(child, value, out)
        return
    if isinstance(old, list) and isinstance(new, list):
        if all(isinstance(item, str) for item in old + new):
            _emit_string_list(old, new, prefix, out, indent="  ")
            return
        key = _item_key(old) or _item_key(new)
        if key:
            old_map = {str(item[key]): item for item in old if isinstance(item, dict)}
            new_map = {str(item[key]): item for item in new if isinstance(item, dict)}
            for identifier, item in new_map.items():
                child = f"{prefix}[{identifier}]"
                if identifier not in old_map:
                    _emit_added(child, item, out)
                else:
                    _diff_value(old_map[identifier], item, child, out)
            for identifier, item in old_map.items():
                if identifier not in new_map:
                    _emit_removed(f"{prefix}[{identifier}]", item, out)
            return
        out.append(f"- 旧 {prefix}：{_json_text(old)}")
        out.append(f"+ 新 {prefix}：{_json_text(new)}")
        return
    _emit_changed(prefix, old, new, out)


def _emit_mapping(prefix: str, value, out: list[str]):
    """Print every leaf of a mapping verbatim, with dotted field names."""
    if isinstance(value, dict):
        for key, child in value.items():
            label = f"{prefix}.{key}" if prefix else str(key)
            _emit_mapping(label, child, out)
        return
    if isinstance(value, list):
        out.append(f"    {prefix}：{_json_text(value)}")
        return
    out.append(f"    {prefix}：{_json_text(value)}")


def _render_mapping_diff(prefix: str):
    def render(old, new, out: list[str]):
        if old == new:
            out.append("（无变化）")
            return
        _diff_value(old, new, prefix, out)

    return render


def _render_knowledge_base(old, new, out: list[str]):
    old = old if isinstance(old, dict) else {}
    new = new if isinstance(new, dict) else {}
    if old == new:
        out.append("（无变化）")
        return
    for key in new:
        if key not in old and key not in {"user_profile", "relationship_dynamics"}:
            _emit_added(key, new[key], out)
    for key in old:
        if key not in new and key not in {"user_profile", "relationship_dynamics"}:
            _emit_removed(key, old[key], out)
    old_profile = old.get("user_profile") if isinstance(old.get("user_profile"), dict) else {}
    new_profile = new.get("user_profile") if isinstance(new.get("user_profile"), dict) else {}
    for key in new_profile:
        if key not in old_profile:
            _emit_added(f"user_profile.{key}", new_profile[key], out)
    for key in old_profile:
        if key not in new_profile:
            _emit_removed(f"user_profile.{key}", old_profile[key], out)
    if "identity_facts" in old_profile or "identity_facts" in new_profile:
        _emit_string_list(
            old_profile.get("identity_facts", []),
            new_profile.get("identity_facts", []),
            "user_profile.identity_facts",
            out,
        )
    if "short_term_state" in old_profile or "short_term_state" in new_profile:
        _emit_state_list(
            old_profile.get("short_term_state", []),
            new_profile.get("short_term_state", []),
            "user_profile.short_term_state",
            out,
        )
    old_prefs = (
        old_profile.get("preference_and_taboos")
        if isinstance(old_profile.get("preference_and_taboos"), dict)
        else {}
    )
    new_prefs = (
        new_profile.get("preference_and_taboos")
        if isinstance(new_profile.get("preference_and_taboos"), dict)
        else {}
    )
    for key in new_prefs:
        label = f"user_profile.preference_and_taboos.{key}"
        if key not in old_prefs:
            _emit_added(label, new_prefs[key], out)
        elif isinstance(old_prefs[key], list) or isinstance(new_prefs[key], list):
            if isinstance(old_prefs[key], list) and isinstance(new_prefs[key], list):
                _emit_string_list(old_prefs[key], new_prefs[key], label, out)
            elif old_prefs[key] != new_prefs[key]:
                _emit_changed(label, old_prefs[key], new_prefs[key], out)
        elif old_prefs[key] != new_prefs[key]:
            _emit_changed(label, old_prefs[key], new_prefs[key], out)
    for key in old_prefs:
        if key not in new_prefs:
            _emit_removed(f"user_profile.preference_and_taboos.{key}", old_prefs[key], out)
    for key in new_profile:
        if key in {"identity_facts", "short_term_state", "preference_and_taboos"}:
            continue
        if key in old_profile:
            _diff_value(old_profile[key], new_profile[key], f"user_profile.{key}", out)
    old_rel = old.get("relationship_dynamics")
    new_rel = new.get("relationship_dynamics")
    if isinstance(old_rel, dict) and isinstance(new_rel, dict):
        old_nick = (
            old_rel.get("special_nicknames")
            if isinstance(old_rel.get("special_nicknames"), dict)
            else {}
        )
        new_nick = (
            new_rel.get("special_nicknames")
            if isinstance(new_rel.get("special_nicknames"), dict)
            else {}
        )
        for key, value in new_nick.items():
            label = f'relationship_dynamics.special_nicknames["{key}"]'
            if key not in old_nick:
                _emit_added(label, value, out)
            elif isinstance(old_nick[key], list) and isinstance(value, list):
                _emit_string_list(old_nick[key], value, label, out)
            elif old_nick[key] != value:
                _emit_changed(label, old_nick[key], value, out)
        for key, value in old_nick.items():
            if key not in new_nick:
                _emit_removed(f'relationship_dynamics.special_nicknames["{key}"]', value, out)
        for key in new_rel:
            if key == "special_nicknames":
                continue
            if key not in old_rel:
                _emit_added(f"relationship_dynamics.{key}", new_rel[key], out)
            else:
                _diff_value(old_rel[key], new_rel[key], f"relationship_dynamics.{key}", out)
        for key in old_rel:
            if key != "special_nicknames" and key not in new_rel:
                _emit_removed(f"relationship_dynamics.{key}", old_rel[key], out)
    elif old_rel != new_rel:
        _diff_value(old_rel, new_rel, "relationship_dynamics", out)
    for key in new:
        if key in {"user_profile", "relationship_dynamics"}:
            continue
        if key in old:
            _diff_value(old[key], new[key], key, out)
    for key in old:
        if key not in new and key not in {"user_profile", "relationship_dynamics"}:
            _emit_removed(key, old[key], out)


def _event_map(months: dict) -> dict:
    mapped = {}
    for month, payload in months.items():
        events = payload.get("significant_events", []) if isinstance(payload, dict) else []
        for index, event in enumerate(events if isinstance(events, list) else []):
            if not isinstance(event, dict):
                continue
            identifier = str(event.get("event_id") or f"{month}#{index}")
            mapped[identifier] = (month, event)
    return mapped


def _render_events(old_months: dict, new_months: dict, out: list[str]):
    old = _event_map(old_months)
    new = _event_map(new_months)
    if old == new:
        out.append("（无变化）")
        return
    for identifier, (month, event) in new.items():
        if identifier not in old:
            out.append(f"+ 新增事件 [{identifier}]（{month}）")
            _emit_mapping("event", event, out)
        elif old[identifier][1] != event:
            out.append(f"~ 修改事件 [{identifier}]（{month}）")
            _diff_value(old[identifier][1], event, "event", out)
    for identifier, (month, event) in old.items():
        if identifier not in new:
            out.append(f"- 删除事件 [{identifier}]（{month}）")
            _emit_mapping("event", event, out)


def _experience_map(months: dict) -> dict:
    mapped = {}
    for month, payload in months.items():
        entries = payload.get("shared_experience_index", []) if isinstance(payload, dict) else []
        for index, entry in enumerate(entries if isinstance(entries, list) else []):
            if not isinstance(entry, dict):
                continue
            identifier = str(entry.get("tag") or f"{month}#{index}")
            mapped[identifier] = (month, entry)
    return mapped


def _render_shared_experience(old_months: dict, new_months: dict, out: list[str]):
    old = _experience_map(old_months)
    new = _experience_map(new_months)
    if old == new:
        out.append("（无变化）")
        return
    for identifier, (month, entry) in new.items():
        if identifier not in old:
            out.append(f"+ 新增共同经历 [{identifier}]（{month}）")
            _emit_mapping("experience", entry, out)
        elif old[identifier][1] != entry:
            out.append(f"~ 修改共同经历 [{identifier}]（{month}）")
            _diff_value(old[identifier][1], entry, "experience", out)
    for identifier, (month, entry) in old.items():
        if identifier not in new:
            out.append(f"- 删除共同经历 [{identifier}]（{month}）")
            _emit_mapping("experience", entry, out)


def _render_memory_counts(old: dict, new: dict, out: list[str]):
    if old == new:
        out.append("（无变化）")
        return
    for kind in sorted(set(old) | set(new)):
        if kind == "__total__":
            continue
        before = int(old.get(kind, 0))
        after = int(new.get(kind, 0))
        delta = after - before
        out.append(f"{kind}：{before} → {after}（{delta:+d}）")
    before = int(old.get("__total__", 0))
    after = int(new.get("__total__", 0))
    out.append(f"合计：{before} → {after}（{after - before:+d}）")
    out.append(
        "（chat 是对话原文记忆，只统计条数；event / experience 正文见上方事件与共同经历原文）"
    )


def _render_diary(old: dict, new: dict, out: list[str]):
    old_count = int(old.get("count", 0))
    new_count = int(new.get("count", 0))
    old_chars = int(old.get("chars", 0))
    new_chars = int(new.get("chars", 0))
    old_hashes = old.get("hashes", {}) if isinstance(old.get("hashes"), dict) else {}
    new_hashes = new.get("hashes", {}) if isinstance(new.get("hashes"), dict) else {}
    changed = sum(
        1 for key, value in new_hashes.items() if key in old_hashes and old_hashes[key] != value
    )
    added = sum(1 for key in new_hashes if key not in old_hashes)
    removed = sum(1 for key in old_hashes if key not in new_hashes)
    if (
        old_count == new_count
        and old_chars == new_chars
        and not changed
        and not added
        and not removed
    ):
        out.append("（无变化）")
    out.append(f"条目数：{old_count} → {new_count}（{new_count - old_count:+d}）")
    out.append(f"总字数：{old_chars} → {new_chars}（{new_chars - old_chars:+d}）")
    out.append(f"改动条目：{changed} 篇；新增 {added} 篇；移除 {removed} 篇（内容不展示）")
    out.append(DIARY_NOTE)


def _render_cursor(old, new, out: list[str]):
    if old == new:
        out.append("（无变化）")
        return
    old = old if isinstance(old, dict) else {}
    new = new if isinstance(new, dict) else {}
    for key in sorted(set(old) | set(new)):
        if key not in old:
            _emit_added(f"summary_cursor.{key}", new[key], out)
        elif key not in new:
            _emit_removed(f"summary_cursor.{key}", old[key], out)
        elif old[key] != new[key]:
            if key == "last_summarized_time":
                out.append(
                    f"~ summary_cursor.{key}：{_format_ts(old[key])} → {_format_ts(new[key])}"
                )
            else:
                _emit_changed(f"summary_cursor.{key}", old[key], new[key], out)


def _read_log_since(path: Path, offset: int) -> list[str]:
    try:
        with path.open("rb") as handle:
            handle.seek(max(0, offset))
            data = handle.read()
    except OSError:
        return []
    text = data.decode("utf-8", errors="replace")
    return [line for line in text.splitlines() if any(marker in line for marker in LOG_MARKERS)]


def _section(title: str) -> str:
    return f"\n━━━━━━━━━━━━━━━━━━━━\n【{title}】"


_COMMIT_STAMP_RE = re.compile(r"(\d{2}-\d{2} \d{2}:\d{2}:\d{2})")


def resolve_commit_title(commit_title: str | None = None, stamp: str | None = None) -> str:
    """Return the triggering commit title; never fall back to bare local time."""
    if isinstance(commit_title, str) and commit_title.strip():
        return commit_title.strip()
    if isinstance(stamp, str) and stamp.strip():
        return f"记忆｜卷宗摘要已更新 · {stamp.strip()} [skip ci]"
    return identity.title("记忆", "卷宗摘要已更新")


def commit_stamp(commit_title: str) -> str:
    """Extract MM-DD HH:MM:SS from a commit title, falling back to local time."""
    match = _COMMIT_STAMP_RE.search(str(commit_title or ""))
    return match.group(1) if match else identity.stamp()


def _render_cursor_stamp(cursor) -> str:
    if isinstance(cursor, dict):
        updated = cursor.get("updated_at")
        if isinstance(updated, str) and updated.strip():
            parts = updated.strip().split()
            if len(parts) >= 2 and len(parts[0]) == 10:
                return f"{parts[0][5:]} {parts[1][:8]}"
    return identity.stamp()


def _load_baseline(root: Path) -> dict | None:
    path = root / BASELINE_RELATIVE_PATH
    try:
        with gzip.open(path, "rt", encoding="utf-8") as handle:
            value = json.load(handle)
    except (OSError, json.JSONDecodeError, EOFError):
        return None
    return value if isinstance(value, dict) else None


def _write_baseline(root: Path, after: dict) -> None:
    path = root / BASELINE_RELATIVE_PATH
    path.parent.mkdir(parents=True, exist_ok=True)
    clean = {key: value for key, value in after.items() if key != "log_offset"}
    payload = json.dumps(clean, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    temporary = path.with_name(path.name + ".tmp")
    temporary.write_bytes(gzip.compress(payload, compresslevel=6))
    temporary.replace(path)


def build_digest(
    root: Path,
    before: dict,
    after: dict | None = None,
    *,
    log_lines: list[str] | None = None,
    commit_title: str | None = None,
    stamp: str | None = None,
) -> tuple[str, str]:
    """Return ``(subject, body)`` from the baseline snapshot and the current files."""
    root = Path(root).resolve()
    after = after if after is not None else snapshot(root)
    commit_title = resolve_commit_title(commit_title, stamp)
    stamp = commit_stamp(commit_title)
    sections: list[str] = []
    changed = False

    def add(title: str, render, old_value, new_value):
        nonlocal changed
        if old_value != new_value:
            changed = True
        block: list[str] = []
        render(old_value, new_value, block)
        sections.append(_section(title) + "\n" + "\n".join(block))

    add(
        "长期记忆 · data/knowledge_base.json",
        _render_knowledge_base,
        before.get("knowledge_base", {}),
        after.get("knowledge_base", {}),
    )
    add(
        "重大事件 · data/knowledge_base_events/",
        _render_events,
        before.get("events", {}),
        after.get("events", {}),
    )
    add(
        "共同经历 · data/knowledge_base_shared_experience/",
        _render_shared_experience,
        before.get("shared_experience", {}),
        after.get("shared_experience", {}),
    )
    add(
        "关系状态 · data/bond_state.json",
        _render_mapping_diff("bond_state"),
        before.get("bond_state", {}),
        after.get("bond_state", {}),
    )
    add(
        "关系账本 · data/bond_ledger.json",
        _render_mapping_diff("bond_ledger"),
        before.get("bond_ledger", {}),
        after.get("bond_ledger", {}),
    )
    add(
        "记忆数据库 · data/tenshi_memory.db",
        _render_memory_counts,
        before.get("memory_counts", {}),
        after.get("memory_counts", {}),
    )
    add(
        "日记 · Tenshi.json + 月归档（只看数量）",
        _render_diary,
        before.get("diary", {}),
        after.get("diary", {}),
    )
    add(
        "总结游标 · summary_cursor.json",
        _render_cursor,
        before.get("summary_cursor", {}),
        after.get("summary_cursor", {}),
    )
    for key, title in (
        ("world_history", "世界历史 · data/world_history.json"),
        ("deferred_intents", "延迟意图 · data/deferred_intents.json"),
    ):
        if before.get(key, {}) != after.get(key, {}):
            changed = True
            block: list[str] = []
            _diff_value(before.get(key, {}), after.get(key, {}), key, block)
            sections.append(_section(title) + "\n" + "\n".join(block))

    if log_lines is None:
        log_lines = _read_log_since(
            root / "logs/summary_update.log", int(before.get("log_offset", 0))
        )
    if log_lines:
        sections.append(
            _section("总结日志摘录 · logs/summary_update.log")
            + "\n以下为本次新增日志中与统计/游标相关的行，逐字摘录：\n"
            + "\n".join(f"  {line}" for line in log_lines)
        )

    suffix = "" if changed else "（无变化）"
    subject = f"[卷宗摘要] {stamp} · 归档文字核对{suffix}"
    header = [
        f"{DEFAULT_TO_NAME}：",
        "",
        f"触发提交：{commit_title}",
        "以下内容由脚本直接读取归档文件并逐字对比得出（基线为上一次完成的总结），没有调用模型，也没有做概括或改写。",
        "标记：+ 新增　- 删除　~ 改写/合并（改写只列改动附近，[-旧-] / {+新+} 标出实际增删，… 表示未改文字省略）",
        f"结论：{'自上次完成的总结以来，归档文字有变化' if changed else '自上次完成的总结以来，没有归档文字变化'}。",
    ]
    body = "\n".join(header) + "\n" + "\n".join(sections) + "\n"
    return subject, body


def prepare(
    root: Path,
    before: dict,
    result: dict | None = None,
    *,
    commit_title: str | None = None,
    stamp: str | None = None,
) -> dict | None:
    """Build the digest and advance the committed baseline before persistence.

    Only a full summary run that saved its summary cursor
    (``status == "completed"`` and ``archive_completed`` not False) produces a
    digest. Runs that only pruned memory leave the baseline untouched, so the
    next full summary still compares against the previous full summary.

    The baseline lives in ``.rp/summary_digest_baseline.json.gz`` so each run
    reports everything that changed since the last *completed* summary, even
    when a shallow CI checkout has no older Git history to diff against.
    """
    if (
        not isinstance(result, dict)
        or result.get("status") != "completed"
        or not result.get("archive_completed", True)
    ):
        return None
    root = Path(root).resolve()
    after = snapshot(root)
    baseline = _load_baseline(root)
    if baseline is None:
        baseline = {key: value for key, value in before.items() if key != "log_offset"}
    log_lines = _read_log_since(root / "logs/summary_update.log", int(before.get("log_offset", 0)))
    commit_title = resolve_commit_title(commit_title, stamp)
    subject, body = build_digest(
        root, baseline, after, log_lines=log_lines, commit_title=commit_title
    )
    html = None
    try:
        from rp_core import summary_digest_html

        html = summary_digest_html.render_digest_email(
            baseline,
            after,
            log_lines=log_lines,
            subject=subject,
            text_body=body,
            commit_title=commit_title,
        ).html
    except Exception as error:  # HTML is an enhancement; keep the original text mail working.
        print(
            f"::warning title=卷宗摘要 HTML 生成失败::{type(error).__name__}: {error}", flush=True
        )
    _write_baseline(root, after)
    from_name = (os.environ.get(FROM_NAME_ENV) or "").strip() or DEFAULT_FROM_NAME
    return {
        "subject": subject,
        "body": body,
        "html": html,
        "from_name": from_name,
        "to_name": DEFAULT_TO_NAME,
    }


def deliver(ticket: dict | None, *, send=None) -> dict:
    """Deliver a ticket produced by :func:`prepare` (after persistence succeeds)."""
    if not ticket:
        return {"sent": False, "reason": "summary_not_completed"}
    sender = send or send_cf_email
    payload = {
        "from_name": ticket["from_name"],
        "subject": ticket["subject"],
        "body": ticket["body"],
        "to_name": ticket["to_name"],
    }
    if ticket.get("html"):
        payload["html"] = ticket["html"]
    response = sender(**payload)
    return {
        "sent": True,
        "subject": ticket["subject"],
        "from_name": ticket["from_name"],
        "response": response,
    }


def notify(root: Path, before: dict, result: dict | None = None, *, send=None) -> dict:
    """Prepare and send in one step (CLI/tests); the queue persists between both."""
    ticket = prepare(root, before, result)
    return deliver(ticket, send=send)
