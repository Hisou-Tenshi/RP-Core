# SPDX-License-Identifier: AGPL-3.0-only
"""Gmail-friendly HTML rendering for the summary archive text digest.

This module intentionally mirrors :mod:`rp_core.summary_digest`:

* the same archive objects are compared (knowledge base, events, shared
  experience, bond state/ledger, memory counts, diary counts, cursor,
  perception/world history/deferred intents, summary log excerpt);
* the same metric definitions are used (list counts, memory counts by type and
  total, diary entry/char counts and changed/added/removed entry counts);
* the same trigger and baseline are used by ``summary_digest.prepare`` and the
  original plain-text body is kept as the fallback alternative part.

No model is called and the diary body is never included.
"""

from __future__ import annotations

import difflib
import html
import os
import unicodedata
from collections import Counter
from dataclasses import dataclass, replace
from pathlib import Path

from rp_core import summary_digest

DEFAULT_MERGE_GAP = summary_digest.DIFF_MERGE_GAP
DEFAULT_CONTEXT_BEFORE = summary_digest.DIFF_CONTEXT
DEFAULT_CONTEXT_AFTER = summary_digest.DIFF_CONTEXT
DEFAULT_MERGE_GAP_LINES = summary_digest.LINE_MERGE_GAP
DEFAULT_CONTEXT_BEFORE_LINES = summary_digest.LINE_CONTEXT
DEFAULT_CONTEXT_AFTER_LINES = summary_digest.LINE_CONTEXT
DEFAULT_MAX_GROUP_LINES = 24
DEFAULT_MAX_HTML_BYTES = 84_000
DEFAULT_MAX_TOTAL_BYTES = 96_000
DEFAULT_MIN_LINE_SIMILARITY = 0.35

_FONT_SANS = "-apple-system,'Segoe UI',Roboto,Helvetica,Arial,sans-serif"
_FONT_MONO = "ui-monospace,Menlo,Consolas,monospace"
_ZWJ = "\u200d"
_TABLE_CODE = (
    "width:100%;table-layout:fixed;border-collapse:collapse;background-color:#FFFFFF;"
    f"border:1px solid #D0D7DE;font-family:{_FONT_MONO};font-size:13px;line-height:20px;"
    "color:#1F2328;"
)
_TD_LINE = (
    "width:28px;padding:1px 4px 1px 2px;color:#8C959F;text-align:left;"
    "vertical-align:top;white-space:nowrap;font-size:11px;"
)
_TD_CODE = "padding:1px 4px 1px 2px;vertical-align:top;"
# Hanging indent: first line flush left (padding-left 4ch minus text-indent -4ch),
# wrapped lines shifted right by exactly four half-width characters (4ch).
_CODE_TEXT = "white-space:pre-wrap;word-break:break-all;padding-left:4ch;text-indent:-4ch;"
_TD_MUTED = "padding:2px 4px 2px 2px;color:#6E7781;font-style:italic;"


@dataclass(frozen=True)
class DigestMailConfig:
    """Tunable diff grouping and size limits; every value can come from the env."""

    merge_gap: int = DEFAULT_MERGE_GAP
    context_before: int = DEFAULT_CONTEXT_BEFORE
    context_after: int = DEFAULT_CONTEXT_AFTER
    merge_gap_lines: int = DEFAULT_MERGE_GAP_LINES
    context_before_lines: int = DEFAULT_CONTEXT_BEFORE_LINES
    context_after_lines: int = DEFAULT_CONTEXT_AFTER_LINES
    max_group_lines: int = DEFAULT_MAX_GROUP_LINES
    max_html_bytes: int = DEFAULT_MAX_HTML_BYTES
    max_total_bytes: int = DEFAULT_MAX_TOTAL_BYTES
    min_line_similarity: float = DEFAULT_MIN_LINE_SIMILARITY

    @classmethod
    def from_env(cls, env=None, **overrides) -> DigestMailConfig:
        source = os.environ if env is None else env

        def integer(name: str, fallback: int, minimum: int = 0) -> int:
            raw = str(source.get(name, "") or "").strip()
            try:
                return max(minimum, int(raw)) if raw else fallback
            except ValueError:
                return fallback

        def number(name: str, fallback: float, minimum: float = 0.0, maximum: float = 1.0):
            raw = str(source.get(name, "") or "").strip()
            try:
                return min(maximum, max(minimum, float(raw))) if raw else fallback
            except ValueError:
                return fallback

        values = {
            "merge_gap": integer("SUMMARY_DIGEST_EMAIL_MERGE_GAP", DEFAULT_MERGE_GAP),
            "context_before": integer(
                "SUMMARY_DIGEST_EMAIL_CONTEXT_BEFORE", DEFAULT_CONTEXT_BEFORE
            ),
            "context_after": integer("SUMMARY_DIGEST_EMAIL_CONTEXT_AFTER", DEFAULT_CONTEXT_AFTER),
            "merge_gap_lines": integer(
                "SUMMARY_DIGEST_EMAIL_MERGE_GAP_LINES", DEFAULT_MERGE_GAP_LINES
            ),
            "context_before_lines": integer(
                "SUMMARY_DIGEST_EMAIL_CONTEXT_BEFORE_LINES", DEFAULT_CONTEXT_BEFORE_LINES
            ),
            "context_after_lines": integer(
                "SUMMARY_DIGEST_EMAIL_CONTEXT_AFTER_LINES", DEFAULT_CONTEXT_AFTER_LINES
            ),
            "max_group_lines": integer(
                "SUMMARY_DIGEST_EMAIL_MAX_GROUP_LINES", DEFAULT_MAX_GROUP_LINES, minimum=1
            ),
            "max_html_bytes": integer(
                "SUMMARY_DIGEST_EMAIL_MAX_HTML_BYTES", DEFAULT_MAX_HTML_BYTES, minimum=2_000
            ),
            "max_total_bytes": integer(
                "SUMMARY_DIGEST_EMAIL_MAX_TOTAL_BYTES", DEFAULT_MAX_TOTAL_BYTES, minimum=4_000
            ),
            "min_line_similarity": number(
                "SUMMARY_DIGEST_EMAIL_MIN_LINE_SIMILARITY", DEFAULT_MIN_LINE_SIMILARITY
            ),
        }
        values.update({key: value for key, value in overrides.items() if value is not None})
        return cls(**values)


@dataclass(frozen=True)
class Segment:
    kind: str  # context | delete | insert | ellipsis
    text: str


@dataclass(frozen=True)
class Row:
    label: str
    segments: tuple[Segment, ...]


@dataclass(frozen=True)
class ChangeEntry:
    before: tuple[Row, ...] = ()
    after: tuple[Row, ...] = ()
    omitted_before: int = 0
    omitted_after: int = 0


@dataclass(frozen=True)
class ChangeGroup:
    title: str
    before: tuple[Row, ...] = ()
    after: tuple[Row, ...] = ()
    omitted_before: int = 0
    omitted_after: int = 0
    entries: tuple[ChangeEntry, ...] = ()


@dataclass(frozen=True)
class Section:
    key: str
    name: str
    path: str
    changed: bool
    groups: tuple[ChangeGroup, ...] = ()
    notes: tuple[tuple[Segment, ...], ...] = ()
    stats: str = ""
    raw_lines: tuple[str, ...] = ()
    omitted_groups: int = 0

    @property
    def is_log(self) -> bool:
        return self.key == "summary_log"


@dataclass(frozen=True)
class DigestReport:
    stamp: str
    changed: bool
    sections: tuple[Section, ...]
    checked_objects: int
    changed_objects: int
    memory_before: int
    memory_after: int
    diary_count_before: int
    diary_count_after: int
    diary_chars_before: int
    diary_chars_after: int
    commit_title: str = ""

    @property
    def total_groups(self) -> int:
        groups = sum(len(section.groups) for section in self.sections)
        return groups + sum(1 for section in self.sections if section.raw_lines)


@dataclass(frozen=True)
class RenderedDigestEmail:
    subject: str
    html: str
    text: str
    truncated: bool
    shown_groups: int
    total_groups: int
    omitted_groups: int
    omitted_sections: int
    html_bytes: int
    text_bytes: int


@dataclass(frozen=True)
class _Atom:
    kind: str  # equal | delete | insert | replace
    old: str
    new: str


@dataclass
class _Op:
    kind: str  # equal | delete | insert | replace
    old_no: int | None
    new_no: int | None
    before: tuple[Segment, ...] = ()
    after: tuple[Segment, ...] = ()


@dataclass(frozen=True)
class _LineGroup:
    before: tuple[Row, ...]
    after: tuple[Row, ...]
    omitted_before: int = 0
    omitted_after: int = 0


def _is_extend(char: str) -> bool:
    code = ord(char)
    if code in {0xFE0E, 0xFE0F, 0x20E3}:
        return True
    if 0xE0020 <= code <= 0xE007F or 0x1F3FB <= code <= 0x1F3FF:
        return True
    return unicodedata.combining(char) != 0 or unicodedata.category(char) in {"Mn", "Me"}


def _is_regional_indicator(char: str) -> bool:
    return 0x1F1E6 <= ord(char) <= 0x1F1FF


def _regional_indicator_count(cluster: str) -> int:
    return sum(1 for char in cluster if _is_regional_indicator(char))


def graphemes(text: str) -> list[str]:
    """Split text into extended grapheme clusters using only the standard library."""
    clusters: list[str] = []
    for char in str(text):
        if not clusters:
            clusters.append(char)
            continue
        previous = clusters[-1]
        if char == "\n" and previous.endswith("\r"):
            clusters[-1] = previous + char
            continue
        if char == _ZWJ or previous.endswith(_ZWJ) or _is_extend(char):
            clusters[-1] = previous + char
            continue
        if _is_regional_indicator(char) and _regional_indicator_count(previous) % 2 == 1:
            clusters[-1] = previous + char
            continue
        clusters.append(char)
    return clusters


def _is_cjk(char: str) -> bool:
    code = ord(char)
    return (
        0x3040 <= code <= 0x30FF
        or 0x31F0 <= code <= 0x31FF
        or 0x3400 <= code <= 0x4DBF
        or 0x4E00 <= code <= 0x9FFF
        or 0xF900 <= code <= 0xFAFF
        or 0xAC00 <= code <= 0xD7AF
        or 0x20000 <= code <= 0x2FA1F
    )


def _is_word_cluster(cluster: str) -> bool:
    base = cluster[0]
    if _is_cjk(base):
        return False
    return base == "_" or unicodedata.category(base)[0] in {"L", "N"}


def _tokenize(text: str) -> list[str]:
    """Keep Latin words together; CJK, emoji and punctuation stay grapheme-sized."""
    tokens: list[str] = []
    kinds: list[str] = []
    for cluster in graphemes(text):
        if cluster.isspace():
            kind = "space"
        elif _is_word_cluster(cluster):
            kind = "word"
        else:
            kind = "punct"
        if kind in {"space", "word"} and kinds and kinds[-1] == kind:
            tokens[-1] += cluster
        else:
            tokens.append(cluster)
            kinds.append(kind)
    return tokens


def _coalesce_atoms(atoms: list[_Atom]) -> list[_Atom]:
    merged: list[_Atom] = []
    for atom in atoms:
        if merged and merged[-1].kind == atom.kind and atom.kind in {"equal", "delete", "insert"}:
            merged[-1] = _Atom(atom.kind, merged[-1].old + atom.old, merged[-1].new + atom.new)
        else:
            merged.append(atom)
    return merged


def _diff_grapheme_atoms(old: str, new: str) -> list[_Atom]:
    old_clusters = graphemes(old)
    new_clusters = graphemes(new)
    matcher = difflib.SequenceMatcher(None, old_clusters, new_clusters, autojunk=False)
    atoms: list[_Atom] = []
    for tag, i1, i2, j1, j2 in matcher.get_opcodes():
        left = "".join(old_clusters[i1:i2])
        right = "".join(new_clusters[j1:j2])
        if tag == "equal":
            atoms.append(_Atom("equal", left, right))
        elif tag == "delete":
            atoms.append(_Atom("delete", left, ""))
        elif tag == "insert":
            atoms.append(_Atom("insert", "", right))
        else:
            atoms.append(_Atom("replace", left, right))
    return _coalesce_atoms(atoms)


def _diff_atoms(old: str, new: str) -> list[_Atom]:
    if old == new:
        return [_Atom("equal", old, old)] if old else []
    old_tokens = _tokenize(old)
    new_tokens = _tokenize(new)
    matcher = difflib.SequenceMatcher(None, old_tokens, new_tokens, autojunk=False)
    atoms: list[_Atom] = []
    for tag, i1, i2, j1, j2 in matcher.get_opcodes():
        left = "".join(old_tokens[i1:i2])
        right = "".join(new_tokens[j1:j2])
        if tag == "equal":
            atoms.append(_Atom("equal", left, right))
        elif tag == "delete":
            atoms.append(_Atom("delete", left, ""))
        elif tag == "insert":
            atoms.append(_Atom("insert", "", right))
        else:
            atoms.extend(_diff_grapheme_atoms(left, right))
    return _coalesce_atoms(atoms)


def _merge_segments(segments: list[Segment]) -> tuple[Segment, ...]:
    merged: list[Segment] = []
    for segment in segments:
        if not segment.text:
            continue
        if merged and merged[-1].kind == segment.kind:
            merged[-1] = Segment(segment.kind, merged[-1].text + segment.text)
        else:
            merged.append(segment)
    return tuple(merged)


def _context_suffix(text: str, limit: int) -> tuple[str, bool]:
    clusters = graphemes(text)
    if len(clusters) <= limit + 3:
        return text, False
    if limit <= 0:
        return "", True
    return "".join(clusters[-limit:]), True


def _context_prefix(text: str, limit: int) -> tuple[str, bool]:
    clusters = graphemes(text)
    if len(clusters) <= limit + 3:
        return text, False
    if limit <= 0:
        return "", True
    return "".join(clusters[:limit]), True


def _build_inline_group(
    atoms: list[_Atom], start: int, end: int, config: DigestMailConfig
) -> tuple[tuple[Segment, ...], tuple[Segment, ...]]:
    before: list[Segment] = []
    after: list[Segment] = []
    if start > 0 and atoms[start - 1].kind == "equal":
        text, omitted = _context_suffix(atoms[start - 1].old, config.context_before)
        if omitted:
            before.append(Segment("ellipsis", "…"))
            after.append(Segment("ellipsis", "…"))
        if text:
            before.append(Segment("context", text))
            after.append(Segment("context", text))
    for index in range(start, end + 1):
        atom = atoms[index]
        if atom.kind == "equal":
            if atom.old:
                before.append(Segment("context", atom.old))
            if atom.new:
                after.append(Segment("context", atom.new))
            continue
        if atom.kind in {"delete", "replace"} and atom.old:
            before.append(Segment("delete", atom.old))
        if atom.kind in {"insert", "replace"} and atom.new:
            after.append(Segment("insert", atom.new))
    if end + 1 < len(atoms) and atoms[end + 1].kind == "equal":
        text, omitted = _context_prefix(atoms[end + 1].old, config.context_after)
        if text:
            before.append(Segment("context", text))
            after.append(Segment("context", text))
        if omitted:
            before.append(Segment("ellipsis", "…"))
            after.append(Segment("ellipsis", "…"))
    return _merge_segments(before), _merge_segments(after)


def _inline_groups_from_atoms(
    atoms: list[_Atom], config: DigestMailConfig
) -> list[tuple[tuple[Segment, ...], tuple[Segment, ...]]]:
    groups: list[tuple[tuple[Segment, ...], tuple[Segment, ...]]] = []
    index = 0
    total = len(atoms)
    while index < total:
        if atoms[index].kind == "equal":
            index += 1
            continue
        start = index
        end = index
        while True:
            cursor = end + 1
            gap = 0
            while cursor < total and atoms[cursor].kind == "equal":
                gap += len(graphemes(atoms[cursor].old))
                cursor += 1
            if cursor < total and gap <= config.merge_gap:
                end = cursor
                continue
            break
        groups.append(_build_inline_group(atoms, start, end, config))
        index = end + 1
    return groups


def _line_segments_from_atoms(
    atoms: list[_Atom],
) -> tuple[tuple[Segment, ...], tuple[Segment, ...]]:
    before: list[Segment] = []
    after: list[Segment] = []
    for atom in atoms:
        if atom.kind == "equal":
            if atom.old:
                before.append(Segment("context", atom.old))
            if atom.new:
                after.append(Segment("context", atom.new))
            continue
        if atom.kind in {"delete", "replace"} and atom.old:
            before.append(Segment("delete", atom.old))
        if atom.kind in {"insert", "replace"} and atom.new:
            after.append(Segment("insert", atom.new))
    return _merge_segments(before), _merge_segments(after)


def _similarity(left: str, right: str) -> float:
    return difflib.SequenceMatcher(None, left, right, autojunk=False).ratio()


def _replace_ops(
    old_lines: list[str],
    new_lines: list[str],
    old_start: int,
    new_start: int,
    config: DigestMailConfig,
) -> list[_Op]:
    count_old = len(old_lines)
    count_new = len(new_lines)
    if count_old * count_new > 20_000:
        ops: list[_Op] = []
        for offset, line in enumerate(old_lines):
            ops.append(_Op("delete", old_start + offset, None, (Segment("delete", line),)))
        for offset, line in enumerate(new_lines):
            ops.append(_Op("insert", None, new_start + offset, (), (Segment("insert", line),)))
        return ops

    pair_scores = [
        [
            score
            if (score := _similarity(old_lines[i], new_lines[j])) >= config.min_line_similarity
            else -2.0
            for j in range(count_new)
        ]
        for i in range(count_old)
    ]
    gap = -0.6
    scores = [[0.0] * (count_new + 1) for _ in range(count_old + 1)]
    for i in range(1, count_old + 1):
        scores[i][0] = scores[i - 1][0] + gap
    for j in range(1, count_new + 1):
        scores[0][j] = scores[0][j - 1] + gap
    for i in range(1, count_old + 1):
        for j in range(1, count_new + 1):
            scores[i][j] = max(
                scores[i - 1][j - 1] + pair_scores[i - 1][j - 1],
                scores[i - 1][j] + gap,
                scores[i][j - 1] + gap,
            )

    steps: list[tuple[str, int | None, int | None]] = []
    i, j = count_old, count_new
    while i > 0 or j > 0:
        if i > 0 and j > 0:
            candidate = scores[i - 1][j - 1] + pair_scores[i - 1][j - 1]
            if abs(scores[i][j] - candidate) < 1e-9:
                steps.append(("pair", i - 1, j - 1))
                i -= 1
                j -= 1
                continue
        if i > 0 and abs(scores[i][j] - (scores[i - 1][j] + gap)) < 1e-9:
            steps.append(("delete", i - 1, None))
            i -= 1
            continue
        steps.append(("insert", None, j - 1))
        j -= 1
    steps.reverse()

    ops = []
    for kind, old_index, new_index in steps:
        if kind == "delete":
            assert old_index is not None
            line = old_lines[old_index]
            ops.append(_Op("delete", old_start + old_index, None, (Segment("delete", line),)))
            continue
        if kind == "insert":
            assert new_index is not None
            line = new_lines[new_index]
            ops.append(_Op("insert", None, new_start + new_index, (), (Segment("insert", line),)))
            continue
        assert old_index is not None and new_index is not None
        old_line = old_lines[old_index]
        new_line = new_lines[new_index]
        old_no = old_start + old_index
        new_no = new_start + new_index
        if old_line == new_line:
            segment = (Segment("context", old_line),)
            ops.append(_Op("equal", old_no, new_no, segment, segment))
            continue
        atoms = _diff_atoms(old_line, new_line)
        inline = _inline_groups_from_atoms(atoms, config)
        before, after = _line_segments_from_atoms(atoms)
        if not inline:
            ops.append(_Op("delete", old_no, None, (Segment("delete", old_line),)))
            ops.append(_Op("insert", None, new_no, (), (Segment("insert", new_line),)))
            continue
        ops.append(_Op("replace", old_no, new_no, before, after))
    return ops


def _build_line_ops(
    old_lines: list[str], new_lines: list[str], config: DigestMailConfig
) -> list[_Op]:
    matcher = difflib.SequenceMatcher(None, old_lines, new_lines, autojunk=False)
    ops: list[_Op] = []
    for tag, i1, i2, j1, j2 in matcher.get_opcodes():
        if tag == "equal":
            for offset, line in enumerate(old_lines[i1:i2]):
                segment = (Segment("context", line),)
                ops.append(_Op("equal", i1 + offset + 1, j1 + offset + 1, segment, segment))
        elif tag == "delete":
            for offset, line in enumerate(old_lines[i1:i2]):
                ops.append(_Op("delete", i1 + offset + 1, None, (Segment("delete", line),)))
        elif tag == "insert":
            for offset, line in enumerate(new_lines[j1:j2]):
                ops.append(_Op("insert", None, j1 + offset + 1, (), (Segment("insert", line),)))
        else:
            ops.extend(_replace_ops(old_lines[i1:i2], new_lines[j1:j2], i1 + 1, j1 + 1, config))
    return ops


def _build_line_group(
    ops: list[_Op], first: int, last: int, config: DigestMailConfig
) -> _LineGroup:
    before_run = 0
    cursor = first - 1
    while cursor >= 0 and ops[cursor].kind == "equal":
        before_run += 1
        cursor -= 1
    after_run = 0
    cursor = last + 1
    while cursor < len(ops) and ops[cursor].kind == "equal":
        after_run += 1
        cursor += 1
    before_take = min(before_run, config.context_before_lines)
    after_take = min(after_run, config.context_after_lines)
    start = first - before_take
    end = last + after_take
    before_rows: list[Row] = []
    after_rows: list[Row] = []
    for op in ops[start : end + 1]:
        if op.kind in {"equal", "delete", "replace"}:
            before_rows.append(Row("" if op.old_no is None else str(op.old_no), op.before))
        if op.kind in {"equal", "insert", "replace"}:
            after_rows.append(Row("" if op.new_no is None else str(op.new_no), op.after))
    return _LineGroup(
        before=tuple(before_rows),
        after=tuple(after_rows),
        omitted_before=before_run - before_take,
        omitted_after=after_run - after_take,
    )


def _group_line_ops(ops: list[_Op], config: DigestMailConfig) -> list[_LineGroup]:
    change_indexes = [index for index, op in enumerate(ops) if op.kind != "equal"]
    if not change_indexes:
        return []
    clusters: list[list[int]] = []
    for index in change_indexes:
        if clusters and index - clusters[-1][-1] - 1 <= config.merge_gap_lines:
            clusters[-1].append(index)
        else:
            clusters.append([index])
    groups: list[_LineGroup] = []
    step = max(1, config.max_group_lines)
    for cluster in clusters:
        first, last = cluster[0], cluster[-1]
        chunks = [(start, min(last, start + step - 1)) for start in range(first, last + 1, step)]
        for chunk_start, chunk_end in chunks:
            groups.append(_build_line_group(ops, chunk_start, chunk_end, config))
    return groups


def _value_text(value) -> str:
    if isinstance(value, str):
        return f"「{value}」"
    return summary_digest._json_text(value)


def _mapping_lines(prefix: str, value) -> list[str]:
    if isinstance(value, dict):
        lines: list[str] = []
        for key, child in value.items():
            label = f"{prefix}.{key}" if prefix else str(key)
            lines.extend(_mapping_lines(label, child))
        return lines
    return [f"{prefix}：{summary_digest._json_text(value)}"]


def _change_marker(before_rows, after_rows) -> str:
    """+ for pure insert, - for pure delete, ~ only when both happen."""
    has_delete = any(segment.kind == "delete" for segments in before_rows for segment in segments)
    has_insert = any(segment.kind == "insert" for segments in after_rows for segment in segments)
    if has_delete and has_insert:
        return "~"
    if has_insert:
        return "+"
    if has_delete:
        return "-"
    return "~"


def _entry_marker(entry: ChangeEntry) -> str:
    return _change_marker(
        [row.segments for row in entry.before],
        [row.segments for row in entry.after],
    )


def _entries_marker(entries: tuple[ChangeEntry, ...]) -> str:
    has_delete = any(
        segment.kind == "delete"
        for entry in entries
        for row in entry.before
        for segment in row.segments
    )
    has_insert = any(
        segment.kind == "insert"
        for entry in entries
        for row in entry.after
        for segment in row.segments
    )
    if has_delete and has_insert:
        return "~"
    if has_insert:
        return "+"
    if has_delete:
        return "-"
    return "~"


class _Builder:
    def __init__(self, config: DigestMailConfig):
        self.config = config
        self.groups: list[ChangeGroup] = []
        self.notes: list[tuple[Segment, ...]] = []

    def add_note(self, text: str | None = None, segments=None):
        if segments is None:
            segments = (Segment("context", text),) if text else ()
        if segments:
            self.notes.append(tuple(segments))

    def add_text(self, title: str, lines: list[str]):
        rows = tuple(Row("", (Segment("insert", line),)) for line in lines)
        if rows:
            self.groups.append(ChangeGroup(title=title, after=rows))

    def remove_text(self, title: str, lines: list[str]):
        rows = tuple(Row("", (Segment("delete", line),)) for line in lines)
        if rows:
            self.groups.append(ChangeGroup(title=title, before=rows))

    def add_value(self, label: str, value):
        self.add_text(f"+ {label}", [_value_text(value)])

    def remove_value(self, label: str, value):
        self.remove_text(f"- {label}", [_value_text(value)])

    def replace_text(self, title: str, old_text: str, new_text: str):
        self.groups.append(
            ChangeGroup(
                title=title,
                before=(Row("", (Segment("delete", old_text),)),),
                after=(Row("", (Segment("insert", new_text),)),),
            )
        )

    def inline(self, label: str, old: str, new: str) -> int:
        before_count = len(self.groups)
        atoms = _diff_atoms(old, new)
        entries = tuple(
            ChangeEntry(
                before=(Row("", before_segments),),
                after=(Row("", after_segments),),
            )
            for before_segments, after_segments in _inline_groups_from_atoms(atoms, self.config)
        )
        if entries:
            self._append_entry_group(label, entries)
        return len(self.groups) - before_count

    def line(self, label: str, old: str, new: str) -> int:
        before_count = len(self.groups)
        old_lines = str(old).splitlines()
        new_lines = str(new).splitlines()
        ops = _build_line_ops(old_lines, new_lines, self.config)
        for group in _group_line_ops(ops, self.config):
            marker = _change_marker(
                [row.segments for row in group.before],
                [row.segments for row in group.after],
            )
            self.groups.append(
                ChangeGroup(
                    title=f"{marker} {label}",
                    before=group.before,
                    after=group.after,
                    omitted_before=group.omitted_before,
                    omitted_after=group.omitted_after,
                )
            )
        return len(self.groups) - before_count

    def changed(self, label: str, old, new):
        if old == new:
            return
        if isinstance(old, str) and isinstance(new, str):
            if "\n" in old or "\n" in new:
                if self.line(label, old, new):
                    return
            elif self.inline(label, old, new):
                return
        self.replace_text(
            f"~ {label}", summary_digest._json_text(old), summary_digest._json_text(new)
        )

    def _text_entries(self, old, new) -> list[ChangeEntry]:
        """Return the change entries for one field value."""
        if old == new:
            return []
        if isinstance(old, str) and isinstance(new, str):
            if "\n" in old or "\n" in new:
                ops = _build_line_ops(str(old).splitlines(), str(new).splitlines(), self.config)
                entries = [
                    ChangeEntry(
                        before=group.before,
                        after=group.after,
                        omitted_before=group.omitted_before,
                        omitted_after=group.omitted_after,
                    )
                    for group in _group_line_ops(ops, self.config)
                ]
                if entries:
                    return entries
            else:
                atoms = _diff_atoms(old, new)
                entries = [
                    ChangeEntry(
                        before=(Row("", before_segments),),
                        after=(Row("", after_segments),),
                    )
                    for before_segments, after_segments in _inline_groups_from_atoms(
                        atoms, self.config
                    )
                ]
                if entries:
                    return entries
        return [
            ChangeEntry(
                before=(Row("", (Segment("delete", summary_digest._json_text(old)),)),),
                after=(Row("", (Segment("insert", summary_digest._json_text(new)),)),),
            )
        ]

    def _append_entry_group(self, label: str, entries: tuple[ChangeEntry, ...]):
        marker = _entries_marker(entries)
        before = tuple(row for entry in entries for row in entry.before)
        after = tuple(row for entry in entries for row in entry.after)
        self.groups.append(
            ChangeGroup(
                title=f"{marker} {label}",
                before=before,
                after=after,
                entries=entries,
            )
        )

    def _append_field_changes(self, label: str, changes: list[tuple[int, list[ChangeEntry]]]):
        """Group changes of one minimal field by item position and merge gap."""
        pending: list[ChangeEntry] = []
        last_position: int | None = None

        def flush():
            nonlocal pending
            if pending:
                self._append_entry_group(label, tuple(pending))
                pending = []

        for position, entries in sorted(changes, key=lambda item: item[0]):
            if not entries:
                continue
            if (
                pending
                and last_position is not None
                and position - last_position - 1 <= self.config.merge_gap_lines
            ):
                pending.extend(entries)
            else:
                flush()
                pending.extend(entries)
            last_position = position
        flush()

    def string_list(self, label: str, old, new):
        old_items = [item for item in old if isinstance(item, str)] if isinstance(old, list) else []
        new_items = [item for item in new if isinstance(item, str)] if isinstance(new, list) else []
        if old_items == new_items:
            return
        if Counter(old_items) == Counter(new_items):
            self.add_note(f"{label}：顺序调整，条目内容未变（{len(old_items)} 条）")
            return
        count_label = f"{label}（{len(old_items)} → {len(new_items)}）"
        pairs, added, removed = summary_digest._pair_texts(old_items, new_items)
        changes: list[tuple[int, list[ChangeEntry]]] = []
        for ni, new_item in enumerate(new_items):
            if ni in added:
                changes.append(
                    (
                        ni,
                        [
                            ChangeEntry(
                                after=(Row("", (Segment("insert", _value_text(new_item)),)),)
                            )
                        ],
                    )
                )
        for ni in sorted(pairs):
            oi = pairs[ni]
            changes.append((ni, self._text_entries(old_items[oi], new_items[ni])))
        for oi in removed:
            changes.append(
                (
                    oi,
                    [
                        ChangeEntry(
                            before=(Row("", (Segment("delete", _value_text(old_items[oi])),)),)
                        )
                    ],
                )
            )
        self._append_field_changes(count_label, changes)

    def state_list(self, label: str, old, new):
        old_items = old if isinstance(old, list) else []
        new_items = new if isinstance(new, list) else []
        if old_items == new_items:
            return
        count_label = f"{label}（{len(old_items)} → {len(new_items)}）"
        old_texts = [summary_digest._state_text(item) for item in old_items]
        new_texts = [summary_digest._state_text(item) for item in new_items]
        pairs, added, removed = summary_digest._pair_texts(old_texts, new_texts)
        changes: list[tuple[int, list[ChangeEntry]]] = []
        for ni, new_item in enumerate(new_items):
            if ni in added:
                changes.append(
                    (
                        ni,
                        [
                            ChangeEntry(
                                after=(
                                    Row(
                                        "",
                                        (Segment("insert", summary_digest._state_line(new_item)),),
                                    ),
                                )
                            )
                        ],
                    )
                )
        for ni in sorted(pairs):
            oi = pairs[ni]
            changes.append(
                (
                    ni,
                    self._text_entries(
                        summary_digest._state_line(old_items[oi]),
                        summary_digest._state_line(new_items[ni]),
                    ),
                )
            )
        for oi in removed:
            changes.append(
                (
                    oi,
                    [
                        ChangeEntry(
                            before=(
                                Row(
                                    "",
                                    (Segment("delete", summary_digest._state_line(old_items[oi])),),
                                ),
                            )
                        )
                    ],
                )
            )
        self._append_field_changes(count_label, changes)

    def diff_value(self, old, new, prefix: str):
        if old == new:
            return
        if isinstance(old, dict) and isinstance(new, dict):
            for key, value in new.items():
                child = f"{prefix}.{key}" if prefix else str(key)
                if key not in old:
                    self.add_value(child, value)
                else:
                    self.diff_value(old[key], value, child)
            for key, value in old.items():
                if key not in new:
                    child = f"{prefix}.{key}" if prefix else str(key)
                    self.remove_value(child, value)
            return
        if isinstance(old, list) and isinstance(new, list):
            if all(isinstance(item, str) for item in old + new):
                self.string_list(prefix, old, new)
                return
            key = summary_digest._item_key(old) or summary_digest._item_key(new)
            if key:
                old_map = {str(item[key]): item for item in old if isinstance(item, dict)}
                new_map = {str(item[key]): item for item in new if isinstance(item, dict)}
                for identifier, item in new_map.items():
                    child = f"{prefix}[{identifier}]"
                    if identifier not in old_map:
                        self.add_value(child, item)
                    else:
                        self.diff_value(old_map[identifier], item, child)
                for identifier, item in old_map.items():
                    if identifier not in new_map:
                        self.remove_value(f"{prefix}[{identifier}]", item)
                return
            self.replace_text(
                f"~ {prefix}",
                summary_digest._json_text(old),
                summary_digest._json_text(new),
            )
            return
        self.changed(prefix, old, new)


def _build_knowledge_base(old, new, builder: _Builder):
    old = old if isinstance(old, dict) else {}
    new = new if isinstance(new, dict) else {}
    if old == new:
        return
    special = {"user_profile", "relationship_dynamics"}
    for key in new:
        if key not in old and key not in special:
            builder.add_value(key, new[key])
    for key in old:
        if key not in new and key not in special:
            builder.remove_value(key, old[key])
    old_profile = old.get("user_profile") if isinstance(old.get("user_profile"), dict) else {}
    new_profile = new.get("user_profile") if isinstance(new.get("user_profile"), dict) else {}
    for key in new_profile:
        if key not in old_profile:
            builder.add_value(f"user_profile.{key}", new_profile[key])
    for key in old_profile:
        if key not in new_profile:
            builder.remove_value(f"user_profile.{key}", old_profile[key])
    if "identity_facts" in old_profile or "identity_facts" in new_profile:
        builder.string_list(
            "user_profile.identity_facts",
            old_profile.get("identity_facts", []),
            new_profile.get("identity_facts", []),
        )
    if "short_term_state" in old_profile or "short_term_state" in new_profile:
        builder.state_list(
            "user_profile.short_term_state",
            old_profile.get("short_term_state", []),
            new_profile.get("short_term_state", []),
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
            builder.add_value(label, new_prefs[key])
        elif isinstance(old_prefs[key], list) or isinstance(new_prefs[key], list):
            if isinstance(old_prefs[key], list) and isinstance(new_prefs[key], list):
                builder.string_list(label, old_prefs[key], new_prefs[key])
            elif old_prefs[key] != new_prefs[key]:
                builder.changed(label, old_prefs[key], new_prefs[key])
        elif old_prefs[key] != new_prefs[key]:
            builder.changed(label, old_prefs[key], new_prefs[key])
    for key in old_prefs:
        if key not in new_prefs:
            builder.remove_value(f"user_profile.preference_and_taboos.{key}", old_prefs[key])
    for key in new_profile:
        if key in {"identity_facts", "short_term_state", "preference_and_taboos"}:
            continue
        if key in old_profile:
            builder.diff_value(old_profile[key], new_profile[key], f"user_profile.{key}")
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
                builder.add_value(label, value)
            elif isinstance(old_nick[key], list) and isinstance(value, list):
                builder.string_list(label, old_nick[key], value)
            elif old_nick[key] != value:
                builder.changed(label, old_nick[key], value)
        for key, value in old_nick.items():
            if key not in new_nick:
                builder.remove_value(f'relationship_dynamics.special_nicknames["{key}"]', value)
        for key in new_rel:
            if key == "special_nicknames":
                continue
            if key not in old_rel:
                builder.add_value(f"relationship_dynamics.{key}", new_rel[key])
            else:
                builder.diff_value(old_rel[key], new_rel[key], f"relationship_dynamics.{key}")
        for key in old_rel:
            if key != "special_nicknames" and key not in new_rel:
                builder.remove_value(f"relationship_dynamics.{key}", old_rel[key])
    elif old_rel != new_rel:
        builder.diff_value(old_rel, new_rel, "relationship_dynamics")
    for key in new:
        if key in special:
            continue
        if key in old:
            builder.diff_value(old[key], new[key], key)


def _build_events(old_months, new_months, builder: _Builder):
    old = summary_digest._event_map(old_months if isinstance(old_months, dict) else {})
    new = summary_digest._event_map(new_months if isinstance(new_months, dict) else {})
    if old == new:
        return
    for identifier, (month, event) in new.items():
        if identifier not in old:
            builder.add_text(f"+ 事件 [{identifier}]（{month}）", _mapping_lines("event", event))
        elif old[identifier][1] != event:
            builder.diff_value(old[identifier][1], event, f"event[{identifier}]")
    for identifier, (month, event) in old.items():
        if identifier not in new:
            builder.remove_text(f"- 事件 [{identifier}]（{month}）", _mapping_lines("event", event))


def _build_shared_experience(old_months, new_months, builder: _Builder):
    old = summary_digest._experience_map(old_months if isinstance(old_months, dict) else {})
    new = summary_digest._experience_map(new_months if isinstance(new_months, dict) else {})
    if old == new:
        return
    for identifier, (month, entry) in new.items():
        if identifier not in old:
            builder.add_text(
                f"+ 共同经历 [{identifier}]（{month}）",
                _mapping_lines("experience", entry),
            )
        elif old[identifier][1] != entry:
            builder.diff_value(old[identifier][1], entry, f"experience[{identifier}]")
    for identifier, (month, entry) in old.items():
        if identifier not in new:
            builder.remove_text(
                f"- 共同经历 [{identifier}]（{month}）",
                _mapping_lines("experience", entry),
            )


def _build_memory_counts(old, new, builder: _Builder):
    old = old if isinstance(old, dict) else {}
    new = new if isinstance(new, dict) else {}
    if old == new:
        return
    kinds = sorted((set(old) | set(new)) - {"__total__"})
    rows: list[Row] = []
    for kind in kinds:
        before = int(old.get(kind, 0))
        after = int(new.get(kind, 0))
        delta = after - before
        rows.append(
            Row(
                "",
                (
                    Segment("context", f"{kind}："),
                    Segment("delete" if delta else "context", str(before)),
                    Segment("context", " → "),
                    Segment("insert" if delta else "context", str(after)),
                    Segment("insert" if delta else "context", f"（{delta:+d}）"),
                ),
            )
        )
    before_total = int(old.get("__total__", 0))
    after_total = int(new.get("__total__", 0))
    total_delta = after_total - before_total
    rows.append(
        Row(
            "",
            (
                Segment("context", "合计："),
                Segment("delete" if total_delta else "context", str(before_total)),
                Segment("context", " → "),
                Segment("insert" if total_delta else "context", str(after_total)),
                Segment("insert" if total_delta else "context", f"（{total_delta:+d}）"),
            ),
        )
    )
    builder.groups.append(ChangeGroup(title="记忆条数", after=tuple(rows)))


def _diary_note_segments(changed: int, added: int, removed: int) -> tuple[Segment, ...]:
    return (
        Segment("context", "改动条目："),
        Segment("insert" if changed else "context", str(changed)),
        Segment("context", " 篇；新增 "),
        Segment("insert" if added else "context", str(added)),
        Segment("context", " 篇；移除 "),
        Segment("insert" if removed else "context", str(removed)),
        Segment("context", " 篇（内容不展示）"),
    )


def _build_diary(old, new, builder: _Builder):
    old = old if isinstance(old, dict) else {}
    new = new if isinstance(new, dict) else {}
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
    unchanged = (
        old_count == new_count
        and old_chars == new_chars
        and not changed
        and not added
        and not removed
    )
    if unchanged:
        builder.add_note(
            f"（无变化）· 条目数：{old_count}（+0）· 总字数：{old_chars}（+0）"
            f" · 改动 0 篇；新增 0 篇；移除 0 篇（内容不展示）"
        )
        return
    count_delta = new_count - old_count
    chars_delta = new_chars - old_chars
    rows = (
        Row(
            "",
            (
                Segment("context", "条目数："),
                Segment("delete" if count_delta else "context", str(old_count)),
                Segment("context", " → "),
                Segment("insert" if count_delta else "context", str(new_count)),
                Segment("insert" if count_delta else "context", f"（{count_delta:+d}）"),
            ),
        ),
        Row(
            "",
            (
                Segment("context", "总字数："),
                Segment("delete" if chars_delta else "context", str(old_chars)),
                Segment("context", " → "),
                Segment("insert" if chars_delta else "context", str(new_chars)),
                Segment("insert" if chars_delta else "context", f"（{chars_delta:+d}）"),
            ),
        ),
    )
    builder.groups.append(ChangeGroup(title="日记统计", after=rows))
    builder.notes.append(_diary_note_segments(changed, added, removed))


def _build_cursor(old, new, builder: _Builder):
    if old == new:
        return
    old = old if isinstance(old, dict) else {}
    new = new if isinstance(new, dict) else {}
    for key in sorted(set(old) | set(new)):
        if key not in old:
            builder.add_value(f"summary_cursor.{key}", new[key])
        elif key not in new:
            builder.remove_value(f"summary_cursor.{key}", old[key])
        elif old[key] != new[key]:
            if key == "last_summarized_time":
                old_text = summary_digest._format_ts(old[key])
                new_text = summary_digest._format_ts(new[key])
                if not builder.inline(f"summary_cursor.{key}", old_text, new_text):
                    builder.replace_text(f"~ summary_cursor.{key}", old_text, new_text)
            else:
                builder.changed(f"summary_cursor.{key}", old[key], new[key])


def _mapping_diff(old, new, prefix: str, builder: _Builder):
    builder.diff_value(old, new, prefix)


def _int(value, key: str) -> int:
    return int(value.get(key, 0)) if isinstance(value, dict) else 0


def build_report(
    before: dict,
    after: dict,
    *,
    log_lines: list[str] | None = None,
    config: DigestMailConfig | None = None,
    commit_title: str | None = None,
    stamp: str | None = None,
) -> DigestReport:
    """Build the structured text-change report using the original digest scope."""
    config = config or DigestMailConfig()
    commit_title = summary_digest.resolve_commit_title(commit_title, stamp)
    stamp = summary_digest.commit_stamp(commit_title)
    before = before if isinstance(before, dict) else {}
    after = after if isinstance(after, dict) else {}
    log_lines = list(log_lines or [])

    old_memory = before.get("memory_counts", {})
    new_memory = after.get("memory_counts", {})
    old_diary = before.get("diary", {})
    new_diary = after.get("diary", {})
    memory_before = _int(old_memory, "__total__")
    memory_after = _int(new_memory, "__total__")
    diary_count_before = _int(old_diary, "count")
    diary_count_after = _int(new_diary, "count")
    diary_chars_before = _int(old_diary, "chars")
    diary_chars_after = _int(new_diary, "chars")

    sections: list[Section] = []
    changed_objects = 0

    def add_object(
        key: str,
        name: str,
        path: str,
        builder_fn,
        old_value,
        new_value,
        *,
        stats: str = "",
        always_build: bool = False,
    ):
        nonlocal changed_objects
        changed = old_value != new_value
        if changed:
            changed_objects += 1
        builder = _Builder(config)
        if changed or always_build:
            builder_fn(old_value, new_value, builder)
        sections.append(
            Section(
                key=key,
                name=name,
                path=path,
                changed=changed,
                groups=tuple(builder.groups),
                notes=tuple(builder.notes),
                stats=stats,
            )
        )

    add_object(
        "knowledge_base",
        "长期记忆",
        "data/knowledge_base.json",
        _build_knowledge_base,
        before.get("knowledge_base", {}),
        after.get("knowledge_base", {}),
    )
    add_object(
        "events",
        "重大事件",
        "data/knowledge_base_events/",
        _build_events,
        before.get("events", {}),
        after.get("events", {}),
    )
    add_object(
        "shared_experience",
        "共同经历",
        "data/knowledge_base_shared_experience/",
        _build_shared_experience,
        before.get("shared_experience", {}),
        after.get("shared_experience", {}),
    )
    add_object(
        "bond_state",
        "关系状态",
        "data/bond_state.json",
        lambda old, new, b: _mapping_diff(old, new, "bond_state", b),
        before.get("bond_state", {}),
        after.get("bond_state", {}),
    )
    add_object(
        "bond_ledger",
        "关系账本",
        "data/bond_ledger.json",
        lambda old, new, b: _mapping_diff(old, new, "bond_ledger", b),
        before.get("bond_ledger", {}),
        after.get("bond_ledger", {}),
    )
    add_object(
        "memory_counts",
        "记忆数据库",
        "data/tenshi_memory.db",
        _build_memory_counts,
        old_memory,
        new_memory,
        stats=f"合计 {memory_before} → {memory_after}（{memory_after - memory_before:+d}）",
    )
    add_object(
        "diary",
        "日记",
        "Tenshi.json + 月归档（只看数量）",
        _build_diary,
        old_diary,
        new_diary,
        stats=(
            f"条目 {diary_count_before} → {diary_count_after} · "
            f"字数 {diary_chars_before} → {diary_chars_after}"
        ),
    )
    add_object(
        "summary_cursor",
        "总结游标",
        "data/summary_cursor.json",
        _build_cursor,
        before.get("summary_cursor", {}),
        after.get("summary_cursor", {}),
    )
    for key, name, path in (
        ("world_history", "世界历史", "data/world_history.json"),
        ("deferred_intents", "延迟意图", "data/deferred_intents.json"),
    ):
        add_object(
            key,
            name,
            path,
            lambda old, new, b, key=key: b.diff_value(old, new, key),
            before.get(key, {}),
            after.get(key, {}),
        )

    if log_lines:
        sections.append(
            Section(
                key="summary_log",
                name="总结日志摘录",
                path="logs/summary_update.log",
                changed=False,
                raw_lines=tuple(log_lines),
                stats=f"{len(log_lines)} 行",
            )
        )

    return DigestReport(
        stamp=stamp,
        changed=changed_objects > 0,
        sections=tuple(sections),
        checked_objects=10,
        changed_objects=changed_objects,
        memory_before=memory_before,
        memory_after=memory_after,
        diary_count_before=diary_count_before,
        diary_count_after=diary_count_after,
        diary_chars_before=diary_chars_before,
        diary_chars_after=diary_chars_after,
        commit_title=commit_title,
    )


def _esc(value) -> str:
    return html.escape(str(value), quote=True)


def _render_segments_html(segments: tuple[Segment, ...]) -> str:
    pieces: list[str] = []
    for segment in segments:
        text = _esc(segment.text)
        if segment.kind == "ellipsis":
            pieces.append(f'<span style="color:#6E7781;">{text}</span>')
        elif segment.kind == "delete":
            pieces.append(f'<span style="background-color:#FADBD8;color:#7B241C;">{text}</span>')
        elif segment.kind == "insert":
            pieces.append(f'<span style="background-color:#D5F5E3;color:#145A32;">{text}</span>')
        else:
            pieces.append(text)
    return "".join(pieces) or "&nbsp;"


def _line_cell(label: str) -> str:
    return f'<td width="28" style="{_TD_LINE}">{_esc(label)}</td>'


def _muted_row(text: str, *, numbered: bool = False) -> str:
    gutter = _line_cell("") if numbered else ""
    return f'<tr>{gutter}<td style="{_TD_MUTED}">{_esc(text)}</td></tr>'


def _code_row(row: Row, *, numbered: bool = False) -> str:
    content = _render_segments_html(row.segments)
    gutter = _line_cell(row.label) if numbered else ""
    return (
        f"<tr>{gutter}"
        f'<td class="code-cell" style="{_TD_CODE}">'
        f'<div style="{_CODE_TEXT}">{content}</div></td></tr>'
    )


def _group_entries(group: ChangeGroup) -> tuple[ChangeEntry, ...]:
    if group.entries:
        return group.entries
    return (
        ChangeEntry(
            before=group.before,
            after=group.after,
            omitted_before=group.omitted_before,
            omitted_after=group.omitted_after,
        ),
    )


def _rows_with_kind(rows: tuple[Row, ...], kind: str) -> tuple[Row, ...]:
    return tuple(row for row in rows if any(segment.kind == kind for segment in row.segments))


def _render_entry_html(
    entry: ChangeEntry, *, filtered: bool = True, numbered: bool = False
) -> list[str]:
    marker = _entry_marker(entry)
    before = _rows_with_kind(entry.before, "delete") if filtered else entry.before
    after = _rows_with_kind(entry.after, "insert") if filtered else entry.after
    if filtered and not before:
        before = entry.before if marker == "~" else ()
    if filtered and not after:
        after = entry.after if marker == "~" else ()
    parts: list[str] = []
    if marker == "+":
        parts.extend(_code_row(row, numbered=numbered) for row in after)
        if entry.omitted_after:
            parts.append(_muted_row(f"… 后略 {entry.omitted_after} 行", numbered=numbered))
        return parts
    if marker == "-":
        if entry.omitted_before:
            parts.append(_muted_row(f"… 前略 {entry.omitted_before} 行", numbered=numbered))
        parts.extend(_code_row(row, numbered=numbered) for row in before)
        return parts
    if entry.omitted_before:
        parts.append(_muted_row(f"… 前略 {entry.omitted_before} 行", numbered=numbered))
    parts.extend(_code_row(row, numbered=numbered) for row in before)
    parts.extend(_code_row(row, numbered=numbered) for row in after)
    if entry.omitted_after:
        parts.append(_muted_row(f"… 后略 {entry.omitted_after} 行", numbered=numbered))
    return parts


def _render_group_html(group: ChangeGroup) -> str:
    parts: list[str] = []
    filtered = group.title[:1] in {"+", "-", "~"}
    entries = _group_entries(group)
    numbered = any(row.label for entry in entries for row in (*entry.before, *entry.after))
    for entry in entries:
        parts.extend(_render_entry_html(entry, filtered=filtered, numbered=numbered))
    table = (
        '<table role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0" '
        f'style="{_TABLE_CODE}">' + "".join(parts) + "</table>"
    )
    return (
        '<div style="margin:0;">'
        f'<div style="font-family:{_FONT_SANS};font-size:11px;line-height:16px;font-weight:700;'
        f'color:#57606A;padding:1px 0 0 0;word-break:break-word;">{_esc(group.title)}</div>'
        f"{table}</div>"
    )


def _render_note_html(note: tuple[Segment, ...]) -> str:
    return (
        f'<div style="margin:0;font-family:{_FONT_SANS};font-size:11px;'
        f'line-height:17px;color:#57606A;word-break:break-word;">'
        f"{_render_segments_html(note)}</div>"
    )


def _muted_para(text: str) -> str:
    return (
        f'<div style="margin:0;font-family:{_FONT_SANS};font-size:11px;'
        f'line-height:17px;color:#6E7781;font-style:italic;">{_esc(text)}</div>'
    )


def _render_raw_rows_html(lines: tuple[str, ...]) -> str:
    rows = "".join(
        f'<tr><td class="code-cell" style="{_TD_CODE}">'
        f'<div style="{_CODE_TEXT}">{_esc(line)}</div></td></tr>'
        for line in lines
    )
    return (
        '<table role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0" '
        f'style="{_TABLE_CODE}">{rows}</table>'
    )


def _render_section_html(section: Section, number: int | None, total: int) -> str:
    if section.is_log:
        badge = f"附录 · {section.stats}" if section.stats else "附录"
    else:
        badge = f"{number}/{total} · {'有变化' if section.changed else '无变化'}"
    parts: list[str] = []
    if section.raw_lines:
        parts.append(_render_raw_rows_html(section.raw_lines))
    else:
        parts.extend(_render_group_html(group) for group in section.groups)
        if section.omitted_groups:
            parts.append(_muted_para(f"… 本节另有 {section.omitted_groups} 组未展开"))
        parts.extend(_render_note_html(note) for note in section.notes)
    body = "".join(parts)
    header_style = "padding:4px 8px;"
    if body:
        header_style += "border-bottom:1px solid #D0D7DE;"
    body_row = f'<tr><td style="padding:4px 8px;">{body}</td></tr>' if body else ""
    return (
        '<table role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0" '
        'style="width:100%;border-collapse:collapse;background-color:#FFFFFF;'
        'border:1px solid #D0D7DE;margin:0;">'
        f'<tr><td bgcolor="#F6F8FA" style="{header_style}" '
        "font-family:-apple-system,BlinkMacSystemFont,'Segoe UI',Roboto,Helvetica,Arial,"
        'sans-serif;">'
        '<table role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0" '
        'style="width:100%;border-collapse:collapse;"><tr>'
        f'<td style="font-family:{_FONT_MONO};font-size:12px;line-height:18px;color:#1F2328;'
        f'word-break:break-all;">{_esc(section.name)} · {_esc(section.path)}</td>'
        f'<td align="right" style="font-family:{_FONT_SANS};font-size:11px;line-height:16px;'
        f'color:#57606A;white-space:nowrap;vertical-align:top;padding:1px 0 0 8px;">'
        f"{_esc(badge)}</td></tr></table>"
        "</td></tr>"
        f"{body_row}"
        "</table>"
    )


def _delta_style(delta: int) -> str:
    if delta > 0:
        return "#1A7F37"
    if delta < 0:
        return "#B42318"
    return "#57606A"


def _stat_card(label: str, value: str, color: str) -> str:
    cell = (
        "width:25%;padding:4px 6px;border:1px solid #D0D7DE;font-family:-apple-system,"
        "BlinkMacSystemFont,'Segoe UI',Roboto,Helvetica,Arial,sans-serif;vertical-align:top;"
    )
    return (
        f'<td width="25%" bgcolor="#F6F8FA" style="{cell}">'
        f'<div style="font-size:10px;line-height:14px;color:#57606A;">{_esc(label)}</div>'
        f'<div style="font-size:12px;line-height:18px;font-weight:700;color:{color};'
        f'word-break:break-word;">{_esc(value)}</div></td>'
    )


def _render_header_html(report: DigestReport) -> str:
    memory_delta = report.memory_after - report.memory_before
    diary_count_delta = report.diary_count_after - report.diary_count_before
    diary_chars_delta = report.diary_chars_after - report.diary_chars_before
    subtitle = "归档文字有变化" if report.changed else "没有归档文字变化"
    title = f"归档文字核对 · {report.stamp}"
    if not report.changed:
        title += "（无变化）"
    commit_html = ""
    if report.commit_title:
        commit_html = (
            f'<div style="font-size:11px;line-height:17px;color:#57606A;padding:2px 0 0 0;'
            f'word-break:break-word;">触发提交：{_esc(report.commit_title)}</div>'
        )
    stats_html = (
        '<table role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0" '
        'style="width:100%;border-collapse:collapse;margin:4px 0 0 0;"><tr>'
        + _stat_card(
            "核对对象",
            f"{report.changed_objects}/{report.checked_objects}",
            "#1F2328" if report.changed_objects else "#57606A",
        )
        + _stat_card(
            "记忆",
            f"{report.memory_before}→{report.memory_after}（{memory_delta:+d}）",
            _delta_style(memory_delta),
        )
        + _stat_card(
            "日记条目",
            f"{report.diary_count_before}→{report.diary_count_after}（{diary_count_delta:+d}）",
            _delta_style(diary_count_delta),
        )
        + _stat_card(
            "日记字数",
            f"{report.diary_chars_before}→{report.diary_chars_after}（{diary_chars_delta:+d}）",
            _delta_style(diary_chars_delta),
        )
        + "</tr></table>"
    )
    return (
        '<table role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0" '
        'style="width:100%;border-collapse:collapse;background-color:#FFFFFF;'
        'border:1px solid #D0D7DE;margin:0;">'
        '<tr><td style="padding:8px 10px;font-family:-apple-system,BlinkMacSystemFont,'
        "'Segoe UI',Roboto,Helvetica,Arial,sans-serif;\">"
        f'<div style="font-size:18px;line-height:24px;font-weight:700;color:#1F2328;'
        f'word-break:break-word;">{_esc(title)}</div>'
        f"{commit_html}"
        f'<div style="font-size:12px;line-height:18px;color:#57606A;padding:3px 0 0 0;">'
        f"{_esc(subtitle)}</div>"
        f"{stats_html}"
        "</td></tr></table>"
    )


def _render_truncation_html(
    report: DigestReport, shown: int, omitted: int, omitted_sections: int
) -> str:
    section_note = f"，涉及 {omitted_sections} 个对象" if omitted_sections else ""
    return (
        '<table role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0" '
        'style="width:100%;border-collapse:collapse;background-color:#FFF8C5;'
        'border:1px solid #D4A72C;margin:0 0 10px 0;"><tr><td style="padding:8px 10px;'
        "font-family:-apple-system,BlinkMacSystemFont,'Segoe UI',Roboto,Helvetica,Arial,"
        'sans-serif;font-size:12px;line-height:18px;color:#4D2D00;">'
        f"已按完整变更组截断：显示 {shown}/{report.total_groups} 组{section_note}，"
        "其余见纯文本版本。"
        "</td></tr></table>"
    )


def _render_html(
    report: DigestReport,
    sections: tuple[Section, ...],
    shown: int,
    omitted: int,
    omitted_sections: int,
    truncated: bool,
    subject: str,
) -> str:
    blocks = [_render_header_html(report)]
    numbers = {
        section.key: index
        for index, section in enumerate((item for item in report.sections if not item.is_log), 1)
    }
    for section in sections:
        number = None if section.is_log else numbers[section.key]
        blocks.append(_render_section_html(section, number, report.checked_objects))
    if truncated:
        blocks.append(_render_truncation_html(report, shown, omitted, omitted_sections))
    inner = "".join(blocks)
    document = (
        "<!DOCTYPE html>\n"
        '<html lang="zh-CN">\n<head>\n<meta charset="utf-8">\n'
        '<meta name="viewport" content="width=device-width, initial-scale=1">\n'
        '<meta name="color-scheme" content="light only">\n'
        '<meta name="supported-color-schemes" content="light only">\n'
        f"<title>{_esc(subject)}</title>\n"
        "<style>@media screen and (max-width: 620px) {"
        ".email-wrap { padding: 8px !important; }"
        ".code-cell { font-size: 12px !important; line-height: 18px !important; }"
        "}</style>\n</head>\n"
        '<body style="margin:0;padding:0;background-color:#F3F5F7;color:#1F2328;">\n'
        '<table role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0" '
        'bgcolor="#F3F5F7" style="width:100%;background-color:#F3F5F7;border-collapse:collapse;">'
        '<tr><td align="center" style="padding:12px 8px;">'
        '<table role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0" '
        'class="email-wrap" style="width:100%;max-width:720px;table-layout:fixed;margin:0 auto;'
        'border-collapse:collapse;">'
        f'<tr><td style="padding:0;">{inner}</td></tr>'
        "</table></td></tr></table>\n</body>\n</html>\n"
    )
    return document


def _select_sections(
    report: DigestReport, max_blocks: int
) -> tuple[tuple[Section, ...], int, int, int]:
    if max_blocks >= report.total_groups:
        return report.sections, report.total_groups, 0, 0
    remaining = max(0, max_blocks)
    selected: list[Section] = []
    shown = 0
    omitted_sections = 0
    for section in report.sections:
        if section.raw_lines:
            if remaining > 0:
                remaining -= 1
                shown += 1
                selected.append(section)
            continue
        if len(section.groups) <= remaining:
            remaining -= len(section.groups)
            shown += len(section.groups)
            selected.append(section)
            continue
        take = max(0, remaining)
        remaining = 0
        omitted = len(section.groups) - take
        shown += take
        if take == 0 and section.groups:
            omitted_sections += 1
        selected.append(
            replace(
                section,
                groups=section.groups[:take],
                omitted_groups=section.omitted_groups + omitted,
            )
        )
    return tuple(selected), shown, report.total_groups - shown, omitted_sections


def render_digest_email(
    before: dict,
    after: dict,
    *,
    log_lines: list[str] | None = None,
    subject: str | None = None,
    text_body: str | None = None,
    config: DigestMailConfig | None = None,
    env=None,
    commit_title: str | None = None,
    stamp: str | None = None,
) -> RenderedDigestEmail:
    """Render the archive text-change HTML while keeping the original text body."""
    config = config or DigestMailConfig.from_env(env)
    log_lines = list(log_lines or [])
    commit_title = summary_digest.resolve_commit_title(commit_title, stamp)
    report = build_report(
        before,
        after,
        log_lines=log_lines,
        config=config,
        commit_title=commit_title,
    )
    if text_body is None:
        text_subject, text_body = summary_digest.build_digest(
            Path("."), before, after, log_lines=log_lines, commit_title=commit_title
        )
        if subject is None:
            subject = text_subject
    if subject is None:
        suffix = "" if report.changed else "（无变化）"
        subject = f"[卷宗摘要] {report.stamp} · 归档文字核对{suffix}"
    text_bytes = len(text_body.encode("utf-8"))
    html_budget = max(2_000, min(config.max_html_bytes, config.max_total_bytes - text_bytes))
    total = report.total_groups

    def render_for(max_blocks: int):
        sections, shown, omitted, omitted_sections = _select_sections(report, max_blocks)
        truncated = shown < total
        html_text = _render_html(
            report, sections, shown, omitted, omitted_sections, truncated, subject
        )
        return html_text, shown, omitted, omitted_sections, truncated

    full = render_for(total)
    if len(full[0].encode("utf-8")) <= html_budget:
        chosen = full
    else:
        low, high = 0, max(0, total - 1)
        chosen = None
        while low <= high:
            middle = (low + high) // 2
            candidate = render_for(middle)
            if len(candidate[0].encode("utf-8")) <= html_budget:
                chosen = candidate
                low = middle + 1
            else:
                high = middle - 1
        if chosen is None:
            chosen = render_for(0)
    html_text, shown, omitted, omitted_sections, truncated = chosen
    return RenderedDigestEmail(
        subject=subject,
        html=html_text,
        text=text_body,
        truncated=truncated,
        shown_groups=shown,
        total_groups=total,
        omitted_groups=omitted,
        omitted_sections=omitted_sections,
        html_bytes=len(html_text.encode("utf-8")),
        text_bytes=text_bytes,
    )
