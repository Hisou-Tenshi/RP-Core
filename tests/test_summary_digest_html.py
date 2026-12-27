# SPDX-License-Identifier: AGPL-3.0-only
from __future__ import annotations

import html
import json
import re

from test_summary_digest import _mutate, _seed

from rp_core import mail, summary_digest
from rp_core import summary_digest_html as digest_html


def _base(**overrides) -> dict:
    snapshot = {
        "knowledge_base": {},
        "events": {},
        "shared_experience": {},
        "bond_state": {},
        "bond_ledger": {},
        "summary_cursor": {
            "last_summarized_time": 100.0,
            "updated_at": "2026-12-20 07:07:14",
        },
        "perception_state": {},
        "world_history": {},
        "deferred_intents": {},
        "memory_counts": {},
        "diary": {"count": 0, "chars": 0, "hashes": {}},
        "log_offset": 0,
    }
    snapshot.update(overrides)
    return snapshot


def _section(report, key: str):
    return next(section for section in report.sections if section.key == key)


def _row_text(row) -> str:
    return "".join(segment.text for segment in row.segments)


def _groups_text(groups) -> str:
    parts = []
    for group in groups:
        parts.extend(_row_text(row) for row in group.before)
        parts.extend(_row_text(row) for row in group.after)
    return "\n".join(parts)


def _plain(html_text: str) -> str:
    return html.unescape(re.sub(r"<[^>]+>", "", html_text))


def test_single_char_change_highlights_only_the_changed_character():
    before = _base(
        knowledge_base={"user_profile": {"identity_facts": ["abcdef"]}},
    )
    after = _base(
        knowledge_base={"user_profile": {"identity_facts": ["abXdef"]}},
    )
    report = digest_html.build_report(before, after)
    section = _section(report, "knowledge_base")
    assert section.changed is True
    assert len(section.groups) == 1
    group = section.groups[0]
    assert group.title == "~ user_profile.identity_facts（1 → 1）"
    before_segments = group.before[0].segments
    after_segments = group.after[0].segments
    assert [(s.kind, s.text) for s in before_segments] == [
        ("context", "ab"),
        ("delete", "c"),
        ("context", "def"),
    ]
    assert [(s.kind, s.text) for s in after_segments] == [
        ("context", "ab"),
        ("insert", "X"),
        ("context", "def"),
    ]
    rendered = digest_html.render_digest_email(before, after, log_lines=[], text_body="plain")
    assert "background-color:#FADBD8" in rendered.html
    assert "background-color:#D5F5E3" in rendered.html
    assert ">c</span>" in rendered.html
    assert ">X</span>" in rendered.html


def test_nearby_edits_merge_with_configurable_gap_and_far_edits_split():
    old = "一" * 20 + "abcdefg" + "二" * 20
    new = "一" * 20 + "a1cd2fg" + "二" * 20
    before = _base(knowledge_base={"user_profile": {"identity_facts": [old]}})
    after = _base(knowledge_base={"user_profile": {"identity_facts": [new]}})

    merged = digest_html.build_report(
        before, after, config=digest_html.DigestMailConfig(merge_gap=2)
    )
    split = digest_html.build_report(
        before, after, config=digest_html.DigestMailConfig(merge_gap=1)
    )
    merged_groups = _section(merged, "knowledge_base").groups
    split_groups = _section(split, "knowledge_base").groups
    assert len(merged_groups) == 1
    assert len(merged_groups[0].entries) == 1
    assert len(split_groups) == 1
    assert len(split_groups[0].entries) == 2
    assert merged_groups[0].before[0].segments[0].kind == "ellipsis"
    assert merged_groups[0].before[0].segments[-1].kind == "ellipsis"
    text = _groups_text(merged_groups)
    assert "一" * 13 not in text and "二" * 13 not in text
    assert "a[-b-]cd[-e-]fg" not in text  # segments are rendered as spans, not markers
    assert [(s.kind, s.text) for s in merged_groups[0].before[0].segments] == [
        ("ellipsis", "…"),
        ("context", "一" * 11 + "a"),
        ("delete", "b"),
        ("context", "cd"),
        ("delete", "e"),
        ("context", "fg" + "二" * 10),
        ("ellipsis", "…"),
    ]

    far_before = _base(
        knowledge_base={"user_profile": {"identity_facts": ["a" * 80 + "b" + "c" * 80]}}
    )
    far_after = _base(
        knowledge_base={"user_profile": {"identity_facts": ["A" + "a" * 79 + "b" + "c" * 80]}}
    )
    far = digest_html.build_report(far_before, far_after)
    assert len(_section(far, "knowledge_base").groups) == 1


def test_multiline_change_uses_line_groups_with_context_and_ellipsis():
    old = "第一段\n第二段\n第三段\n第四段\n第五段\n第六段"
    new = "第一段\n第二段改\n第三段\n第四段\n第五段\n第六段新"
    before = _base(bond_state={"prose": old})
    after = _base(bond_state={"prose": new})
    config = digest_html.DigestMailConfig(
        merge_gap_lines=1, context_before_lines=1, context_after_lines=1
    )
    report = digest_html.build_report(before, after, config=config)
    section = _section(report, "bond_state")
    assert len(section.groups) == 2
    first, second = section.groups
    assert first.title == "+ bond_state.prose"
    assert first.omitted_after == 2
    assert [row.label for row in first.before] == ["1", "2", "3"]
    assert [row.label for row in first.after] == ["1", "2", "3"]
    assert second.omitted_before == 2
    rendered = digest_html.render_digest_email(
        before, after, log_lines=[], text_body="plain", config=config
    )
    plain = _plain(rendered.html)
    assert "… 后略 2 行" in plain
    assert "… 前略 2 行" not in plain
    assert "第一段" not in plain
    assert "第二段改" in plain and "第六段新" in plain


def test_unicode_grapheme_clusters_and_html_escaping():
    assert digest_html.graphemes("👨‍👩‍👧‍👦") == ["👨‍👩‍👧‍👦"]
    assert digest_html.graphemes("🇨🇳") == ["🇨🇳"]
    assert digest_html.graphemes("👍🏽") == ["👍🏽"]
    assert digest_html.graphemes("e\u0301") == ["e\u0301"]
    assert digest_html.graphemes("a\r\nb") == ["a", "\r\n", "b"]

    old = '今日は晴れ。你好👨‍👩‍👧‍👦世界 <tag> & "q"'
    new = '今日は雨。你好👨‍👩‍👧‍👦世界！ <tag> & "q" <script>alert(1)</script>'
    before = _base(knowledge_base={"user_profile": {"identity_facts": [old]}})
    after = _base(knowledge_base={"user_profile": {"identity_facts": [new]}})
    report = digest_html.build_report(before, after)
    section = _section(report, "knowledge_base")
    group_text = _groups_text(section.groups)
    assert "👨‍👩‍👧‍👦" in group_text
    for group in section.groups:
        for row in (*group.before, *group.after):
            for segment in row.segments:
                assert "\u200d" not in segment.text or "👨‍👩‍👧‍👦" in segment.text
    rendered = digest_html.render_digest_email(before, after, log_lines=[], text_body="plain")
    assert "<script>" not in rendered.html
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in rendered.html
    assert "&lt;tag&gt;" in rendered.html
    plain = _plain(rendered.html)
    assert "今日は雨" in plain and "<script>alert(1)</script>" in plain


def test_archive_changes_follow_original_sections_and_entries(tmp_path):
    _seed(tmp_path)
    before = summary_digest.snapshot(tmp_path)
    _mutate(tmp_path)
    after = summary_digest.snapshot(tmp_path)
    log_lines = summary_digest._read_log_since(
        tmp_path / "logs/summary_update.log", int(before.get("log_offset", 0))
    )
    report = digest_html.build_report(before, after, log_lines=log_lines)
    assert report.changed is True
    assert report.checked_objects == 10
    assert report.changed_objects == 8
    assert report.memory_before == 3 and report.memory_after == 4
    assert report.diary_count_before == 1 and report.diary_count_after == 2
    assert report.diary_chars_before == 15 and report.diary_chars_after == 48

    knowledge = _section(report, "knowledge_base")
    assert knowledge.changed is True
    titles = [group.title for group in knowledge.groups]
    fact_groups = [group for group in knowledge.groups if "identity_facts" in group.title]
    assert len(fact_groups) == 1
    assert fact_groups[0].title == "~ user_profile.identity_facts（3 → 3）"
    assert len(fact_groups[0].entries) == 3
    modified_fact = next(
        entry
        for entry in fact_groups[0].entries
        if "USTC"
        in _groups_text([digest_html.ChangeGroup(title="", before=entry.before, after=entry.after)])
    )
    assert [_row_text(row) for row in modified_fact.after] == [
        "本科毕业于中国科学技术大学（USTC，合肥）生物科学专业"
    ]
    added_fact = next(entry for entry in fact_groups[0].entries if not entry.before)
    assert [_row_text(row) for row in added_fact.after] == ["「新增事实原文」"]
    removed_fact = next(entry for entry in fact_groups[0].entries if not entry.after)
    assert [_row_text(row) for row in removed_fact.before] == ["「待删除事实」"]
    assert any(title.startswith("~ user_profile.short_term_state") for title in titles)
    assert any(title.startswith("+ user_profile.preference_and_taboos.likes") for title in titles)
    assert any(
        title.startswith("+ user_profile.preference_and_taboos.dislikes") for title in titles
    )
    assert any(title.startswith("- user_profile.preference_and_taboos.habits") for title in titles)
    for nickname in ("天子称用户", "用户称天子"):
        matched = [
            group for group in knowledge.groups if f'special_nicknames["{nickname}"]' in group.title
        ]
        assert len(matched) == 1
        assert matched[0].title.startswith("+ ")
        assert len(matched[0].entries) == 2
    text = _groups_text(knowledge.groups)
    assert "「新增事实原文」" in text
    assert "「待删除事实」" in text
    dislikes = next(
        group for group in knowledge.groups if "preference_and_taboos.dislikes" in group.title
    )
    assert _row_text(dislikes.before[0]) == "旧讨厌一"
    assert _row_text(dislikes.after[0]) == "旧讨厌一（改写后）"
    assert [(s.kind, s.text) for s in dislikes.after[0].segments] == [
        ("context", "旧讨厌一"),
        ("insert", "（改写后）"),
    ]
    dislikes_plain = _plain(digest_html._render_group_html(dislikes))
    assert dislikes_plain.count("旧讨厌一") == 1
    assert "旧讨厌一（改写后）" in dislikes_plain
    facts_plain = _plain(digest_html._render_group_html(fact_groups[0]))
    assert facts_plain.count("本科毕业于中国科学技术大学") == 1
    assert "「新增事实原文」" in facts_plain
    assert "「待删除事实」" in facts_plain
    assert "「新增喜欢原文」" in text
    assert "「旧习惯一」" in text
    assert "「李佩哲」" in text and "「亲爱的笨蛋」" in text
    assert "2612" in text and "旧" in text and "新" in text

    events = _section(report, "events")
    assert events.changed is True
    assert events.groups[0].title == "+ 事件 [2026-12-20-kaoyan-last-day]（2026-12）"
    event_text = _groups_text(events.groups)
    assert "event.description：新增事件原文" in event_text
    assert "event.mood_context.tenshi.valence：0.7" in event_text

    experience = _section(report, "shared_experience")
    assert experience.groups[0].title == "+ 共同经历 [新经历]（2026-12）"
    assert "experience.description：新增共同经历原文" in _groups_text(experience.groups)

    bond_state = _section(report, "bond_state")
    assert _groups_text(bond_state.groups) == "旧关系原文\n新关系原文"
    bond_ledger = _section(report, "bond_ledger")
    assert "bond_ledger.evidence[ev-2]" in bond_ledger.groups[0].title
    assert "新引文原文" in _groups_text(bond_ledger.groups)

    assert all(section.key != "perception_state" for section in report.sections)
    assert _section(report, "world_history").changed is False
    assert _section(report, "deferred_intents").changed is False
    log = _section(report, "summary_log")
    assert log.raw_lines == (
        "[PrefMerge] 已应用 LITE 折叠：likes 4→3",
        "【系统体检】记忆数:4 | 向量数:4 | 缓存数:1 | 维度:1024",
    )


def test_list_reorder_is_a_note_without_before_after_groups():
    before = _base(
        knowledge_base={
            "user_profile": {
                "preference_and_taboos": {"likes": ["甲", "乙", "丙"]},
            }
        }
    )
    after = _base(
        knowledge_base={
            "user_profile": {
                "preference_and_taboos": {"likes": ["丙", "甲", "乙"]},
            }
        }
    )
    report = digest_html.build_report(before, after)
    section = _section(report, "knowledge_base")
    assert section.changed is True
    assert section.groups == ()
    assert len(section.notes) == 1
    assert "".join(segment.text for segment in section.notes[0]) == (
        "user_profile.preference_and_taboos.likes：顺序调整，条目内容未变（3 条）"
    )
    rendered = digest_html.render_digest_email(before, after, log_lines=[], text_body="plain")
    plain = _plain(rendered.html)
    assert "顺序调整，条目内容未变（3 条）" in plain
    assert "BEFORE · 旧内容" not in plain


def test_memory_counts_and_diary_metrics_match_original_definitions(tmp_path):
    _seed(tmp_path)
    before = summary_digest.snapshot(tmp_path)
    _mutate(tmp_path)
    after = summary_digest.snapshot(tmp_path)
    report = digest_html.build_report(before, after)

    memory = _section(report, "memory_counts")
    assert len(memory.groups) == 1
    group = memory.groups[0]
    assert group.before == ()
    assert [_row_text(row) for row in group.after] == [
        "chat：2 → 3（+1）",
        "event：1 → 1（+0）",
        "合计：3 → 4（+1）",
    ]
    assert memory.stats == "合计 3 → 4（+1）"
    assert memory.notes == ()

    diary = _section(report, "diary")
    assert diary.groups[0].before == ()
    assert [_row_text(row) for row in diary.groups[0].after] == [
        "条目数：1 → 2（+1）",
        "总字数：15 → 48（+33）",
    ]
    diary_notes = ["".join(segment.text for segment in note) for note in diary.notes]
    assert diary_notes == ["改动条目：0 篇；新增 1 篇；移除 0 篇（内容不展示）"]
    assert diary.stats == "条目 1 → 2 · 字数 15 → 48"

    rendered = digest_html.render_digest_email(before, after, log_lines=[])
    assert "SECRET_OLD_TEXT" not in rendered.html
    assert "SECRET_NEW_TEXT_SHOULD_NOT_APPEAR" not in rendered.html
    assert "SECRET_OLD_TEXT" not in rendered.text
    plain = _plain(rendered.html)
    assert "8/10" in plain
    assert "3→4（+1）" in plain and "1→2（+1）" in plain and "15→48（+33）" in plain
    assert "她说这是她的秘密，不给人看。" not in plain
    assert "她说这是她的秘密，不给人看。" in rendered.text

    unchanged = digest_html.build_report(before, before)
    unchanged_diary = _section(unchanged, "diary")
    assert unchanged_diary.groups == ()
    assert unchanged_diary.notes == ()


def test_cursor_perception_world_deferred_and_log_only_change(tmp_path, monkeypatch):
    _seed(tmp_path)
    before = summary_digest.snapshot(tmp_path)
    _mutate(tmp_path)
    after = summary_digest.snapshot(tmp_path)
    monkeypatch.setattr(summary_digest.identity, "stamp", lambda *args, **kwargs: "12-20 07:07:14")
    report = digest_html.build_report(before, after, log_lines=[])
    cursor = _section(report, "summary_cursor")
    assert cursor.changed is True
    assert len(cursor.groups) == 2
    last_time = next(
        group for group in cursor.groups if "summary_cursor.last_summarized_time" in group.title
    )
    assert len(last_time.entries) == 2
    assert sum("summary_cursor.updated_at" in group.title for group in cursor.groups) == 1
    assert all(section.key != "perception_state" for section in report.sections)
    assert "perception_state" not in after
    perception_only = digest_html.build_report(
        _base(),
        _base(perception_state={"updated_at": "新感知时间"}),
        log_lines=[],
    )
    assert perception_only.changed is False
    assert perception_only.total_groups == 0

    log_only = digest_html.render_digest_email(
        before, before, log_lines=["[PrefMerge] 已应用 LITE 折叠：likes 4→3"]
    )
    log_report = digest_html.build_report(
        before, before, log_lines=["[PrefMerge] 已应用 LITE 折叠：likes 4→3"]
    )
    assert log_report.changed is False
    assert log_report.changed_objects == 0
    assert log_only.subject == "[卷宗摘要] 12-20 07:07:14 · 归档文字核对（无变化）"
    plain = _plain(log_only.html)
    assert "[PrefMerge] 已应用 LITE 折叠：likes 4→3" in plain
    assert "日志摘录" in plain

    world_before = _base(world_history={"history": [{"id": "w1", "text": "旧世界"}]})
    world_after = _base(world_history={"history": [{"id": "w1", "text": "新世界"}]})
    world_report = digest_html.build_report(world_before, world_after)
    world = _section(world_report, "world_history")
    assert world.changed is True
    assert "世界" in _groups_text(world.groups)


def test_no_changes_report_is_compact_and_keeps_original_subject(tmp_path, monkeypatch):
    _seed(tmp_path)
    monkeypatch.setattr(summary_digest.identity, "stamp", lambda *args, **kwargs: "12-22 13:01:10")
    snapshot = summary_digest.snapshot(tmp_path)
    rendered = digest_html.render_digest_email(snapshot, snapshot, log_lines=[])
    report = digest_html.build_report(snapshot, snapshot)
    assert report.changed is False
    assert report.changed_objects == 0
    assert report.total_groups == 0
    assert rendered.truncated is False
    assert rendered.subject == "[卷宗摘要] 12-22 13:01:10 · 归档文字核对（无变化）"
    plain = _plain(rendered.html)
    assert "没有归档文字变化" in plain
    assert "0/10" in plain
    assert "BEFORE" not in plain and "AFTER" not in plain
    assert rendered.html_bytes < 20_000


def test_long_digest_truncates_on_whole_groups_and_keeps_full_text():
    before = _base(
        bond_state={
            f"k{index:02d}": f"旧条目-{index:02d}：这是一段需要完整保留的归档文字"
            for index in range(30)
        }
    )
    after = _base(
        bond_state={
            f"k{index:02d}": f"新条目-{index:02d}：这是一段需要完整保留的归档文字"
            for index in range(30)
        }
    )
    config = digest_html.DigestMailConfig(max_html_bytes=20_000)
    rendered = digest_html.render_digest_email(
        before, after, log_lines=[], config=config, stamp="12-20 07:07:14"
    )
    report = digest_html.build_report(before, after)
    assert report.total_groups == 30
    assert rendered.truncated is True
    assert 0 < rendered.shown_groups < 30
    assert rendered.omitted_groups == 30 - rendered.shown_groups
    assert rendered.html_bytes <= 20_000
    assert rendered.subject == "[卷宗摘要] 12-20 07:07:14 · 归档文字核对"
    plain = _plain(rendered.html)
    assert plain.count("~ bond_state.k") == rendered.shown_groups
    assert "已按完整变更组截断" in plain
    assert "纯文本版本" in plain
    assert "条目-29" not in plain
    assert "条目-29" in rendered.text
    assert rendered.text.startswith("大小姐：\n")
    assert rendered.text_bytes == len(rendered.text.encode("utf-8"))


def test_total_size_budget_limits_html_when_text_body_is_large():
    before = _base(
        bond_state={
            f"k{index:02d}": f"旧条目-{index:02d}：这是一段需要完整保留的归档文字"
            for index in range(30)
        }
    )
    after = _base(
        bond_state={
            f"k{index:02d}": f"新条目-{index:02d}：这是一段需要完整保留的归档文字"
            for index in range(30)
        }
    )
    config = digest_html.DigestMailConfig(max_html_bytes=100_000, max_total_bytes=36_000)
    big_text = "纯文本回退" * 800
    rendered = digest_html.render_digest_email(
        before, after, log_lines=[], text_body=big_text, config=config
    )
    assert rendered.truncated is True
    assert rendered.text == big_text
    assert rendered.text_bytes == len(big_text.encode("utf-8"))
    budget = max(2_000, 36_000 - rendered.text_bytes)
    assert rendered.html_bytes <= budget
    assert "已按完整变更组截断" in _plain(rendered.html)


def test_config_from_env_and_invalid_values():
    config = digest_html.DigestMailConfig.from_env(
        {
            "SUMMARY_DIGEST_EMAIL_MERGE_GAP": "3",
            "SUMMARY_DIGEST_EMAIL_CONTEXT_BEFORE": "5",
            "SUMMARY_DIGEST_EMAIL_CONTEXT_AFTER": "6",
            "SUMMARY_DIGEST_EMAIL_MERGE_GAP_LINES": "4",
            "SUMMARY_DIGEST_EMAIL_CONTEXT_BEFORE_LINES": "2",
            "SUMMARY_DIGEST_EMAIL_CONTEXT_AFTER_LINES": "3",
            "SUMMARY_DIGEST_EMAIL_MAX_GROUP_LINES": "10",
            "SUMMARY_DIGEST_EMAIL_MAX_HTML_BYTES": "9000",
            "SUMMARY_DIGEST_EMAIL_MAX_TOTAL_BYTES": "12000",
            "SUMMARY_DIGEST_EMAIL_MIN_LINE_SIMILARITY": "0.5",
        }
    )
    assert config == digest_html.DigestMailConfig(
        merge_gap=3,
        context_before=5,
        context_after=6,
        merge_gap_lines=4,
        context_before_lines=2,
        context_after_lines=3,
        max_group_lines=10,
        max_html_bytes=9000,
        max_total_bytes=12000,
        min_line_similarity=0.5,
    )
    fallback = digest_html.DigestMailConfig.from_env(
        {
            "SUMMARY_DIGEST_EMAIL_MERGE_GAP": "bad",
            "SUMMARY_DIGEST_EMAIL_MAX_HTML_BYTES": "100",
            "SUMMARY_DIGEST_EMAIL_MIN_LINE_SIMILARITY": "9",
        }
    )
    assert fallback.merge_gap == digest_html.DEFAULT_MERGE_GAP
    assert fallback.max_html_bytes == 2_000
    assert fallback.min_line_similarity == 1.0


def test_html_is_gmail_safe_table_layout_without_external_resources(tmp_path):
    _seed(tmp_path)
    before = summary_digest.snapshot(tmp_path)
    _mutate(tmp_path)
    after = summary_digest.snapshot(tmp_path)
    rendered = digest_html.render_digest_email(before, after)
    html_text = rendered.html
    lowered = html_text.lower()
    for forbidden in (
        "<script",
        "<img",
        "<link",
        "<iframe",
        "display:flex",
        "display: flex",
        "display:grid",
        "display: grid",
        "var(--",
        "prefers-color-scheme",
        "@import",
        "@font-face",
        "position:",
        "box-shadow",
        "http://",
        "https://",
    ):
        assert forbidden not in lowered
    assert html_text.count("<style>") == 1
    assert 'role="presentation"' in html_text
    assert '<meta name="color-scheme" content="light only">' in html_text
    assert '<meta name="supported-color-schemes" content="light only">' in html_text
    assert "max-width:720px" in html_text
    assert "@media screen and (max-width: 620px)" in html_text
    assert "background-color:#FADBD8" in html_text
    assert "background-color:#D5F5E3" in html_text
    assert "font-family:ui-monospace,Menlo,Consolas,monospace" in html_text
    assert "table-layout:fixed" in html_text
    assert "word-break:break-all" in html_text


def test_prepare_builds_html_and_deliver_sends_text_and_html(tmp_path, monkeypatch):
    _seed(tmp_path)
    before = summary_digest.snapshot(tmp_path)
    _mutate(tmp_path)
    monkeypatch.delenv("CF_EMAIL_FROM_NAME_SUMMARY", raising=False)
    monkeypatch.setattr(summary_digest.identity, "stamp", lambda *args, **kwargs: "12-21 07:07:06")
    ticket = summary_digest.prepare(tmp_path, before, {"status": "completed"})
    assert ticket is not None
    assert ticket["subject"] == "[卷宗摘要] 12-21 07:07:06 · 归档文字核对"
    assert ticket["body"].splitlines()[2] == (
        "触发提交：记忆｜卷宗摘要已更新 · 12-21 07:07:06 [skip ci]"
    )
    assert ticket["body"].startswith("大小姐：\n")
    assert ticket["html"].startswith("<!DOCTYPE html>")
    assert "触发提交：记忆｜卷宗摘要已更新 · 12-21 07:07:06 [skip ci]" in ticket["html"]
    assert "归档文字核对" in ticket["html"]
    assert "BEFORE" not in ticket["html"] and "AFTER" not in ticket["html"]
    assert "（无旧内容）" not in ticket["html"]
    assert "（无新内容）" not in ticket["html"]
    assert "background-color:#FADBD8" in ticket["html"]
    assert "background-color:#D5F5E3" in ticket["html"]
    assert "SECRET_OLD_TEXT" not in ticket["html"]
    assert "SECRET_NEW_TEXT_SHOULD_NOT_APPEAR" not in ticket["html"]

    sent = []

    def fake_send(**kwargs):
        sent.append(kwargs)
        return {"success": True}

    outcome = summary_digest.deliver(ticket, send=fake_send)
    assert outcome["sent"] is True
    assert sent[0]["subject"] == ticket["subject"]
    assert sent[0]["body"] == ticket["body"]
    assert sent[0]["html"] == ticket["html"]
    assert sent[0]["from_name"] == "天子·卷宗"
    assert sent[0]["to_name"] == "大小姐"

    skipped = summary_digest.prepare(
        tmp_path, summary_digest.snapshot(tmp_path), {"status": "deferred"}
    )
    assert skipped is None


def test_commit_title_drives_stamp_and_body_header(tmp_path, monkeypatch):
    _seed(tmp_path)
    before = summary_digest.snapshot(tmp_path)
    _mutate(tmp_path)
    monkeypatch.setattr(summary_digest.identity, "stamp", lambda *args, **kwargs: "01-01 00:00:00")
    commit_title = "记忆｜卷宗摘要已更新 · 12-22 13:01:10 [skip ci]"
    ticket = summary_digest.prepare(
        tmp_path, before, {"status": "completed"}, commit_title=commit_title
    )
    assert ticket is not None
    assert ticket["subject"] == "[卷宗摘要] 12-22 13:01:10 · 归档文字核对"
    assert ticket["body"].splitlines()[2] == f"触发提交：{commit_title}"
    assert "归档文字核对 · 12-22 13:01:10" in ticket["html"]
    assert f"触发提交：{commit_title}" in ticket["html"]
    assert summary_digest.commit_stamp(commit_title) == "12-22 13:01:10"


def test_unchanged_sections_are_listed_in_order_with_header_only():
    before = _base(knowledge_base={"user_profile": {"identity_facts": ["旧事实"]}})
    after = _base(knowledge_base={"user_profile": {"identity_facts": ["新事实"]}})
    rendered = digest_html.render_digest_email(
        before,
        after,
        log_lines=[],
        commit_title="记忆｜卷宗摘要已更新 · 12-22 13:01:10 [skip ci]",
    )
    plain = _plain(rendered.html)
    assert "未变化对象" not in plain
    assert "（无变化）" not in plain
    for index, name in enumerate(
        (
            "长期记忆",
            "重大事件",
            "共同经历",
            "关系状态",
            "关系账本",
            "记忆数据库",
            "日记",
            "总结游标",
            "世界历史",
            "延迟意图",
        ),
        1,
    ):
        assert f"{index}/10" in plain
        assert name in plain
    assert "8/10 · 无变化" in plain


def test_prepare_html_failure_falls_back_to_original_text_mail(tmp_path, monkeypatch):
    _seed(tmp_path)
    before = summary_digest.snapshot(tmp_path)
    _mutate(tmp_path)

    def broken(*args, **kwargs):
        raise RuntimeError("html boom")

    monkeypatch.setattr(digest_html, "render_digest_email", broken)
    ticket = summary_digest.prepare(tmp_path, before, {"status": "completed"})
    assert ticket is not None
    assert ticket["html"] is None
    assert ticket["body"].startswith("大小姐：\n")
    sent = []
    summary_digest.deliver(ticket, send=lambda **kwargs: sent.append(kwargs) or {"success": True})
    assert "html" not in sent[0]
    assert sent[0]["body"] == ticket["body"]


def test_send_cf_email_includes_html_alternative(monkeypatch):
    captured = {}

    class Response:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def read(self):
            return json.dumps({"success": True, "result": {"status": "queued"}}).encode()

    def fake_urlopen(request, timeout=20):
        captured["body"] = json.loads(request.data.decode("utf-8"))
        return Response()

    monkeypatch.setenv("CF_ACCOUNT_ID", "acct")
    monkeypatch.setenv("CF_EMAIL_TOKEN", "token")
    monkeypatch.setenv("CF_EMAIL_FROM", "tenshi@hisoutenshi.uk")
    monkeypatch.setenv("CF_EMAIL_TO", "owner@example.com")
    monkeypatch.setattr(mail.urllib.request, "urlopen", fake_urlopen)
    result = mail.send_cf_email(
        from_name="天子·卷宗",
        subject="测试",
        body="纯文本正文",
        html="<p>HTML 正文</p>",
        to_name="大小姐",
    )
    assert result["success"] is True
    assert captured["body"]["text"] == "纯文本正文"
    assert captured["body"]["html"] == "<p>HTML 正文</p>"


def test_inline_pure_insert_delete_are_add_or_remove_and_mixed_is_modify():
    def report_for(old, new, key="knowledge_base"):
        if key == "knowledge_base":
            before = _base(knowledge_base={"user_profile": {"identity_facts": [old]}})
            after = _base(knowledge_base={"user_profile": {"identity_facts": [new]}})
        else:
            before = _base(bond_state={"prose": old})
            after = _base(bond_state={"prose": new})
        return _section(digest_html.build_report(before, after), key)

    inserted = report_for("abcdef", "abcXdef")
    assert len(inserted.groups) == 1
    assert inserted.groups[0].title.startswith("+ ")
    assert not any(
        segment.kind == "delete" for row in inserted.groups[0].before for segment in row.segments
    )

    deleted = report_for("abcXdef", "abcdef")
    assert len(deleted.groups) == 1
    assert deleted.groups[0].title.startswith("- ")
    assert not any(
        segment.kind == "insert" for row in deleted.groups[0].after for segment in row.segments
    )

    modified = report_for("abcdef", "abXdef")
    assert len(modified.groups) == 1
    assert modified.groups[0].title.startswith("~ ")

    added_line = report_for("第一行\n第二行", "第一行\n第二行\n第三行", key="bond_state")
    assert added_line.groups[0].title.startswith("+ ")
    removed_line = report_for("第一行\n第二行\n第三行", "第一行\n第二行", key="bond_state")
    assert removed_line.groups[0].title.startswith("- ")
    replaced_line = report_for("第一行\n第二行", "第一行\n第X行", key="bond_state")
    assert replaced_line.groups[0].title.startswith("~ ")


def test_same_field_changes_merge_by_item_gap_and_split_when_far():
    old_items = ["a0", "a1", "a2", "a3", "a4", "a5", "a6"]

    def groups_for(new_items, config=None):
        before = _base(
            knowledge_base={"user_profile": {"preference_and_taboos": {"likes": old_items}}}
        )
        after = _base(
            knowledge_base={"user_profile": {"preference_and_taboos": {"likes": new_items}}}
        )
        report = digest_html.build_report(before, after, config=config)
        return _section(report, "knowledge_base").groups

    consecutive = groups_for(["b0", "b1", "a2", "a3", "a4", "a5", "a6"])
    assert len(consecutive) == 1
    assert len(consecutive[0].entries) == 2

    small_gap = ["b0", "a1", "a2", "b3", "a4", "a5", "a6"]
    merged = groups_for(small_gap)
    assert len(merged) == 1
    assert len(merged[0].entries) == 2
    split = groups_for(small_gap, digest_html.DigestMailConfig(merge_gap_lines=1))
    assert len(split) == 2
    assert all(len(group.entries) == 1 for group in split)

    far = groups_for(["b0", "a1", "a2", "a3", "a4", "b5", "a6"])
    assert len(far) == 2
    assert all(len(group.entries) == 1 for group in far)


def test_compact_render_hides_unneeded_rows_and_indents_wrapped_code():
    before = _base(
        knowledge_base={"user_profile": {"preference_and_taboos": {"dislikes": ["旧讨厌一"]}}}
    )
    after = _base(
        knowledge_base={
            "user_profile": {"preference_and_taboos": {"dislikes": ["旧讨厌一（改写后）"]}}
        }
    )
    group = _section(digest_html.build_report(before, after), "knowledge_base").groups[0]
    plain = _plain(digest_html._render_group_html(group))
    assert plain.count("旧讨厌一") == 1
    assert "旧讨厌一（改写后）" in plain

    inserted = digest_html.build_report(
        _base(bond_state={"prose": "甲\n乙\n丙"}),
        _base(bond_state={"prose": "甲\n乙改\n丙"}),
    )
    inserted_plain = _plain(
        digest_html._render_group_html(_section(inserted, "bond_state").groups[0])
    )
    assert "甲" not in inserted_plain and "丙" not in inserted_plain
    assert "乙改" in inserted_plain

    removed = digest_html.build_report(
        _base(bond_state={"prose": "甲\n乙\n丙"}),
        _base(bond_state={"prose": "甲\n丙"}),
    )
    removed_plain = _plain(
        digest_html._render_group_html(_section(removed, "bond_state").groups[0])
    )
    assert "甲" not in removed_plain and "丙" not in removed_plain
    assert "乙" in removed_plain

    rendered = digest_html.render_digest_email(before, after, log_lines=[])
    assert "padding-left:4ch;text-indent:-4ch" in rendered.html
    assert "padding:1px 4px 1px 2px" in rendered.html
    assert "margin:0;" in rendered.html
    # No empty 40px line-number gutter pushing non-numbered rows to the right.
    assert 'width="40"' not in rendered.html
    assert 'width="28"' not in rendered.html
    assert rendered.html.count('<td class="code-cell"') > 0
    for tr in re.findall(r"<tr><td class=\"code-cell\".*?</tr>", rendered.html):
        assert tr.count("<td") == 1


def test_wrapped_code_lines_share_left_baseline_with_or_without_line_numbers():
    long_text = "这是一个需要换行的很长的条目原文" * 30
    before = _base(
        knowledge_base={"user_profile": {"preference_and_taboos": {"likes": [long_text + "旧"]}}}
    )
    after = _base(
        knowledge_base={"user_profile": {"preference_and_taboos": {"likes": [long_text + "新"]}}}
    )
    rendered = digest_html.render_digest_email(before, after, log_lines=["日志第一行很长" * 40])
    # Hanging indent: first line at 0, soft-wrapped lines at +4 half-width spaces.
    assert "padding-left:4ch;text-indent:-4ch;" in rendered.html
    assert 'width="40"' not in rendered.html

    multiline_before = _base(bond_state={"prose": "甲\n乙\n丙"})
    multiline_after = _base(bond_state={"prose": "甲\n乙改\n丙"})
    line_group = _section(
        digest_html.build_report(multiline_before, multiline_after), "bond_state"
    ).groups[0]
    line_html = digest_html._render_group_html(line_group)
    assert 'width="28"' in line_html and "text-align:left" in line_html
    assert "padding-left:4ch;text-indent:-4ch" in line_html
