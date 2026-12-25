# SPDX-License-Identifier: AGPL-3.0-only
from __future__ import annotations

import gzip
import json
import sqlite3
from pathlib import Path

from rp_core import mail, summary_digest
from rp_core.legacy import write_json


def _create_memory_db(path: Path, chats: int, events: int) -> None:
    connection = sqlite3.connect(path)
    try:
        connection.execute(
            """
            CREATE TABLE memory_items (
                id TEXT PRIMARY KEY,
                content TEXT NOT NULL,
                created_at REAL,
                type TEXT,
                importance_score REAL DEFAULT 0.0,
                metadata_json TEXT,
                content_hash TEXT
            )
            """
        )
        for index in range(chats):
            connection.execute(
                "INSERT INTO memory_items (id, content, created_at, type) VALUES (?, ?, ?, ?)",
                (f"chat-{index}", f"chat content {index}", float(index), "chat"),
            )
        for index in range(events):
            connection.execute(
                "INSERT INTO memory_items (id, content, created_at, type) VALUES (?, ?, ?, ?)",
                (f"event-{index}", f"event content {index}", float(index), "event"),
            )
        connection.commit()
    finally:
        connection.close()


def _seed(root: Path) -> None:
    (root / "data/knowledge_base_events").mkdir(parents=True, exist_ok=True)
    (root / "data/knowledge_base_shared_experience").mkdir(parents=True, exist_ok=True)
    (root / "logs").mkdir(parents=True, exist_ok=True)
    write_json(
        root / "data/knowledge_base.json",
        {
            "user_profile": {
                "identity_facts": ["姓名：李佩哲", "本科毕业于中国科学技术大学", "待删除事实"],
                "short_term_state": [
                    {"since_yymmdd": "261219", "duration": "2日", "text": "旧状态原文"}
                ],
                "preference_and_taboos": {
                    "likes": ["旧喜欢一", "旧喜欢二"],
                    "dislikes": ["旧讨厌一"],
                    "habits": ["旧习惯一"],
                },
            },
            "relationship_dynamics": {
                "special_nicknames": {"天子称用户": ["老公"], "用户称天子": ["宝宝", "宝"]}
            },
            "narrative_memory": {},
            "user_location": {"place_name": "合肥"},
        },
    )
    write_json(
        root / "data/knowledge_base_events/2026-12.json",
        {
            "month": "2026-12",
            "significant_events": [
                {
                    "event_id": "2026-12-19-old",
                    "description": "旧事件原文",
                    "emotional_impact": "旧影响",
                    "mood_context": {
                        "tenshi": {"valence": 0.2, "arousal": 0.3, "description": "旧心情"}
                    },
                }
            ],
        },
    )
    write_json(
        root / "data/knowledge_base_shared_experience/2026-12.json",
        {
            "month": "2026-12",
            "shared_experience_index": [
                {"tag": "旧经历", "description": "旧共同经历原文"},
            ],
        },
    )
    write_json(root / "data/bond_state.json", {"version": 2, "standing": "旧关系原文"})
    write_json(
        root / "data/bond_ledger.json",
        {"version": 1, "evidence": [{"id": "ev-1", "quote": "旧引文"}]},
    )
    write_json(
        root / "data/summary_cursor.json",
        {"last_summarized_time": 100.0, "updated_at": "2026-12-20 07:07:14"},
    )
    write_json(root / "data/perception_state.json", {"updated_at": "旧感知时间"})
    write_json(root / "data/world_history.json", {"history": [], "encyclopedia": []})
    write_json(root / "data/deferred_intents.json", {})
    write_json(
        root / "Tenshi.json",
        [{"id": "2026-12-19", "text": "SECRET_OLD_TEXT"}],
    )
    (root / "logs/summary_update.log").write_text("old log line\n", encoding="utf-8")
    _create_memory_db(root / "data/tenshi_memory.db", chats=2, events=1)


def _mutate(root: Path) -> None:
    write_json(
        root / "data/knowledge_base.json",
        {
            "user_profile": {
                "identity_facts": [
                    "姓名：李佩哲",
                    "本科毕业于中国科学技术大学（USTC，合肥）生物科学专业",
                    "新增事实原文",
                ],
                "short_term_state": [
                    {"since_yymmdd": "261220", "duration": "7日", "text": "新状态原文"}
                ],
                "preference_and_taboos": {
                    "likes": ["旧喜欢一", "旧喜欢二", "新增喜欢原文"],
                    "dislikes": ["旧讨厌一（改写后）"],
                    "habits": [],
                },
            },
            "relationship_dynamics": {
                "special_nicknames": {
                    "天子称用户": ["李佩哲", "笨蛋", "老公"],
                    "用户称天子": ["宝宝", "宝", "老婆", "亲爱的笨蛋"],
                }
            },
            "narrative_memory": {},
            "user_location": {"place_name": "合肥市蜀山区"},
        },
    )
    events = json.loads(
        (root / "data/knowledge_base_events/2026-12.json").read_text(encoding="utf-8")
    )
    events["significant_events"].append(
        {
            "event_id": "2026-12-20-kaoyan-last-day",
            "description": "新增事件原文",
            "emotional_impact": "新影响",
            "mood_context": {"tenshi": {"valence": 0.7, "arousal": 0.55, "description": "新心情"}},
        }
    )
    write_json(root / "data/knowledge_base_events/2026-12.json", events)
    shared = json.loads(
        (root / "data/knowledge_base_shared_experience/2026-12.json").read_text(encoding="utf-8")
    )
    shared["shared_experience_index"].append({"tag": "新经历", "description": "新增共同经历原文"})
    write_json(root / "data/knowledge_base_shared_experience/2026-12.json", shared)
    write_json(root / "data/bond_state.json", {"version": 2, "standing": "新关系原文"})
    write_json(
        root / "data/bond_ledger.json",
        {
            "version": 1,
            "evidence": [
                {"id": "ev-1", "quote": "旧引文"},
                {"id": "ev-2", "quote": "新引文原文"},
            ],
        },
    )
    write_json(
        root / "data/summary_cursor.json",
        {"last_summarized_time": 200.0, "updated_at": "2026-12-21 07:07:06"},
    )
    write_json(root / "data/perception_state.json", {"updated_at": "新感知时间"})
    write_json(
        root / "Tenshi.json",
        [
            {"id": "2026-12-19", "text": "SECRET_OLD_TEXT"},
            {"id": "2026-12-20", "text": "SECRET_NEW_TEXT_SHOULD_NOT_APPEAR"},
        ],
    )
    with (root / "logs/summary_update.log").open("a", encoding="utf-8") as handle:
        handle.write("[PrefMerge] 已应用 LITE 折叠：likes 4→3\n")
        handle.write("【系统体检】记忆数:4 | 向量数:4 | 缓存数:1 | 维度:1024\n")
    connection = sqlite3.connect(root / "data/tenshi_memory.db")
    try:
        connection.execute(
            "INSERT INTO memory_items (id, content, created_at, type) VALUES (?, ?, ?, ?)",
            ("chat-2", "new chat", 2.0, "chat"),
        )
        connection.commit()
    finally:
        connection.close()


def test_prepare_quotes_verbatim_archive_changes_and_hides_diary(tmp_path, monkeypatch):
    _seed(tmp_path)
    before = summary_digest.snapshot(tmp_path)
    _mutate(tmp_path)
    monkeypatch.delenv("CF_EMAIL_FROM_NAME_SUMMARY", raising=False)
    monkeypatch.setattr(summary_digest.identity, "stamp", lambda *args, **kwargs: "12-21 07:07:06")

    ticket = summary_digest.prepare(tmp_path, before, {"status": "completed"})
    assert ticket is not None
    assert ticket["subject"] == "[卷宗摘要] 12-21 07:07:06 · 归档文字核对"
    assert ticket["from_name"] == "天子·卷宗"
    assert ticket["to_name"] == "大小姐"
    body = ticket["body"]
    assert body.startswith("大小姐：\n")
    assert body.splitlines()[2] == "触发提交：记忆｜卷宗摘要已更新 · 12-21 07:07:06 [skip ci]"
    assert "没有调用模型，也没有做概括或改写" in body
    assert "旧：本科毕业于中国科学技术大学\n" in body
    assert "新：本科毕业于中国科学技术大学{+（USTC，合肥）生物科学专业+}" in body
    assert "旧：「本科毕业于中国科学技术大学」" not in body
    assert "+ 新增：「新增事实原文」" in body
    assert "- 删除：「待删除事实」" in body
    assert "2612[-19-]" in body and "2612{+20+}" in body
    assert "duration=[-2-]日；text=[-旧-]状态原文" in body
    assert "duration={+7+}日；text={+新+}状态原文" in body
    assert "+ 新增：「新增喜欢原文」" in body
    assert "旧讨厌一{+（改写后）+}" in body
    assert "- 删除：「旧习惯一」" in body
    assert 'relationship_dynamics.special_nicknames["天子称用户"]' in body
    assert "旧：「老公」" not in body  # list values are quoted verbatim per item
    assert "+ 新增：「李佩哲」" in body and "+ 新增：「亲爱的笨蛋」" in body
    assert "旧：「旧事件原文」" not in body
    assert "event.description：新增事件原文" in body
    assert "event.mood_context.tenshi.valence：0.7" in body
    assert "experience.description：新增共同经历原文" in body
    assert "bond_state.standing" in body and "{+新+}关系原文" in body
    assert "bond_ledger.evidence[ev-2]" in body and "新引文原文" in body
    assert "上下文压缩摘要" not in body and "压缩摘要原文" not in body
    assert "chat：2 → 3（+1）" in body and "event：1 → 1（+0）" in body
    assert "条目数：1 → 2（+1）" in body
    assert "总字数：15 → 48（+33）" in body
    assert "她说这是她的秘密，不给人看。" in body
    assert "SECRET_OLD_TEXT" not in body
    assert "SECRET_NEW_TEXT_SHOULD_NOT_APPEAR" not in body
    assert "[PrefMerge] 已应用 LITE 折叠：likes 4→3" in body
    assert "【系统体检】记忆数:4 | 向量数:4 | 缓存数:1 | 维度:1024" in body
    assert (tmp_path / summary_digest.BASELINE_RELATIVE_PATH).is_file()

    again = summary_digest.prepare(
        tmp_path, summary_digest.snapshot(tmp_path), {"status": "completed"}
    )
    assert again is not None
    assert again["subject"] == "[卷宗摘要] 12-21 07:07:06 · 归档文字核对（无变化）"
    assert "没有归档文字变化" in again["body"]


def test_inline_diff_groups_nearby_edits_and_omits_unchanged_text():
    old = "一" * 40 + "abcdefg" + "二" * 40
    new = "一" * 40 + "a1cd2fg" + "二" * 40

    lines = summary_digest._inline_diff_lines(old, new)

    assert len(lines) == 3
    assert "共 1 组" in lines[0]
    assert "…" in lines[1] and "…" in lines[2]
    assert "a[-b-]cd[-e-]fg" in lines[1]
    assert "a{+1+}cd{+2+}fg" in lines[2]
    assert "一" * 30 not in "\n".join(lines)


def test_line_diff_keeps_only_changed_lines_and_short_context():
    old = "第一段\n第二段\n第三段\n第四段\n第五段\n第六段"
    new = "第一段\n第二段改\n第三段\n第四段\n第五段\n第六段新"

    lines = summary_digest._line_diff_lines(old, new)

    text = "\n".join(lines)
    assert "共 2 组" in lines[0]
    assert "-第二段" in text and "+第二段改" in text
    assert "-第六段" in text and "+第六段新" in text
    assert "后略 2 行" in text


def test_prepare_skips_non_completed_summary_without_touching_baseline(tmp_path):
    _seed(tmp_path)
    before = summary_digest.snapshot(tmp_path)
    _mutate(tmp_path)
    for status in ("deferred", "skipped"):
        assert summary_digest.prepare(tmp_path, before, {"status": status}) is None
    # Pruning-only wake: process exited 0, but the summary cursor never advanced.
    assert (
        summary_digest.prepare(
            tmp_path, before, {"status": "completed", "archive_completed": False}
        )
        is None
    )
    assert summary_digest.prepare(tmp_path, before, None) is None
    assert not (tmp_path / summary_digest.BASELINE_RELATIVE_PATH).exists()


def test_pruning_only_runs_do_not_send_or_pollute_full_summary_diff(tmp_path, monkeypatch):
    _seed(tmp_path)
    monkeypatch.delenv("CF_EMAIL_FROM_NAME_SUMMARY", raising=False)
    sent = []

    def fake_send(**kwargs):
        sent.append(kwargs)
        return {"success": True}

    # First full archive (like 07:13:53): KB updated, cursor saved.
    before_first = summary_digest.snapshot(tmp_path)
    _mutate(tmp_path)
    first = summary_digest.notify(
        tmp_path,
        before_first,
        {"status": "completed", "archive_completed": True},
        send=fake_send,
    )
    assert first["sent"] is True and len(sent) == 1
    assert "chat：2 → 3（+1）" in sent[0]["body"]
    baseline_path = tmp_path / summary_digest.BASELINE_RELATIVE_PATH
    baseline_after_first = baseline_path.read_bytes()

    # Pruning-only wake (like yesterday 19:01:02): DB shrinks, no cursor update.
    before_prune = summary_digest.snapshot(tmp_path)
    connection = sqlite3.connect(tmp_path / "data/tenshi_memory.db")
    try:
        connection.execute("DELETE FROM memory_items WHERE id = 'chat-0'")
        connection.commit()
    finally:
        connection.close()
    with (tmp_path / "logs/summary_update.log").open("a", encoding="utf-8") as handle:
        handle.write("切点之前无可总结消息；跳过。\n")
        handle.write("已裁剪 99 条孤儿 embedding_cache（与 memory_items 对齐）。\n")
    pruned = summary_digest.notify(
        tmp_path,
        before_prune,
        {"status": "completed", "archive_completed": False},
        send=fake_send,
    )
    assert pruned == {"sent": False, "reason": "summary_not_completed"}
    assert len(sent) == 1
    assert baseline_path.read_bytes() == baseline_after_first

    # Next full archive: diff is measured against the first full run, and the
    # intermediate pruning-only log lines are not mixed into this run's excerpt.
    before_second = summary_digest.snapshot(tmp_path)
    kb = json.loads((tmp_path / "data/knowledge_base.json").read_text(encoding="utf-8"))
    kb["user_profile"]["identity_facts"].append("第二次完整归档新增事实")
    write_json(tmp_path / "data/knowledge_base.json", kb)
    with (tmp_path / "logs/summary_update.log").open("a", encoding="utf-8") as handle:
        handle.write("[PrefMerge] 第二次完整归档折叠\n")
    second = summary_digest.notify(
        tmp_path,
        before_second,
        {"status": "completed", "archive_completed": True},
        send=fake_send,
    )
    assert second["sent"] is True and len(sent) == 2
    body = sent[1]["body"]
    assert "第二次完整归档新增事实" in body
    assert "chat：3 → 2（-1）" in body  # 3 at first full archive -> 2 now, not 2 -> 2
    assert "已裁剪 99 条孤儿" not in body
    assert "[PrefMerge] 第二次完整归档折叠" in body


def test_notify_uses_category_sender_and_delivers_ticket(tmp_path, monkeypatch):
    _seed(tmp_path)
    before = summary_digest.snapshot(tmp_path)
    _mutate(tmp_path)
    sent = []

    def fake_send(**kwargs):
        sent.append(kwargs)
        return {"success": True}

    monkeypatch.setenv("CF_EMAIL_FROM_NAME_SUMMARY", "天子·记忆")
    outcome = summary_digest.notify(tmp_path, before, {"status": "completed"}, send=fake_send)
    assert outcome["sent"] is True
    assert outcome["from_name"] == "天子·记忆"
    assert sent[0]["from_name"] == "天子·记忆"
    assert sent[0]["to_name"] == "大小姐"
    assert sent[0]["subject"].startswith("[卷宗摘要] ")
    assert sent[0]["body"].startswith("大小姐：\n")
    skipped = summary_digest.notify(tmp_path, before, {"status": "deferred"}, send=fake_send)
    assert skipped == {"sent": False, "reason": "summary_not_completed"}
    assert len(sent) == 1


def test_cf_mail_address_keeps_display_names_in_envelope():
    assert mail.cf_mail_address("tenshi@hisoutenshi.uk", "天子·卷宗") == {
        "address": "tenshi@hisoutenshi.uk",
        "name": "天子·卷宗",
    }
    assert mail.cf_mail_address("大小姐 <owner@example.com>", "大小姐") == {
        "address": "owner@example.com",
        "name": "大小姐",
    }


def test_send_cf_email_builds_object_addresses(monkeypatch):
    captured = {}

    class Response:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def read(self):
            return json.dumps({"success": True, "result": {"status": "queued"}}).encode()

    def fake_urlopen(request, timeout=20):
        captured["url"] = request.full_url
        captured["body"] = json.loads(request.data.decode("utf-8"))
        captured["timeout"] = timeout
        return Response()

    monkeypatch.setenv("CF_ACCOUNT_ID", "acct")
    monkeypatch.setenv("CF_EMAIL_TOKEN", "token")
    monkeypatch.setenv("CF_EMAIL_FROM", "tenshi@hisoutenshi.uk")
    monkeypatch.setenv("CF_EMAIL_TO", "owner@example.com")
    monkeypatch.setattr(mail.urllib.request, "urlopen", fake_urlopen)

    result = mail.send_cf_email(
        from_name="天子·卷宗", subject="测试", body="大小姐：\n正文", to_name="大小姐"
    )
    assert result["success"] is True
    assert captured["url"].endswith("/accounts/acct/email/sending/send")
    assert captured["body"]["from"] == {"address": "tenshi@hisoutenshi.uk", "name": "天子·卷宗"}
    assert captured["body"]["to"] == {"address": "owner@example.com", "name": "大小姐"}
    assert captured["body"]["subject"] == "测试"
    assert captured["body"]["text"] == "大小姐：\n正文"


def test_queue_prepares_baseline_before_persist_and_sends_after(tmp_path, monkeypatch):
    from rp_core import full_service as service
    from rp_core.data_init import initialize_data

    initialize_data(tmp_path, driver="tenshi-v1")
    write_json(
        tmp_path / "identity.json",
        {"allowed_user_ids": [1], "telegram": {"chat_id": 1, "allowed_chat_ids": [1]}},
    )
    _seed(tmp_path)
    write_json(tmp_path / ".rp/maintenance.json", {"summary": 1})
    monkeypatch.setenv("RP_ALLOW_LIVE", "1")
    monkeypatch.setattr(summary_digest.identity, "stamp", lambda *args, **kwargs: "12-21 07:07:06")
    monkeypatch.setattr(service, "merge_staging", lambda root: None)
    monkeypatch.setattr(service, "overdue_tasks", lambda root, config: [])
    events = []

    def fake_run(root, task, **kwargs):
        if task == "summary":
            write_json(
                root / "data/summary_cursor.json",
                {"last_summarized_time": 200.0, "updated_at": "2026-12-21 07:07:06"},
            )
            return {"status": "completed"}
        return {"status": "completed"}

    def fake_persist(root, branch, *, task, message=None):
        events.append(
            ("persist", task, (root / summary_digest.BASELINE_RELATIVE_PATH).exists(), message)
        )

    def fake_deliver(ticket, **kwargs):
        events.append(("send", ticket["subject"]))
        return {"sent": True, "subject": ticket["subject"]}

    monkeypatch.setattr(service, "run_full", fake_run)
    monkeypatch.setattr(service, "persist", fake_persist)
    monkeypatch.setattr(summary_digest, "deliver", fake_deliver)
    result = service.run_queue(
        tmp_path,
        {"persistence": {"driver": "git"}, "maintenance_seconds": {"summary": 10800}},
    )
    assert result["failed"] == 0
    assert events[0] == (
        "persist",
        "summary",
        True,
        "记忆｜卷宗摘要已更新 · 12-21 07:07:06 [skip ci]",
    )
    assert events[1][0] == "send" and events[1][1].startswith("[卷宗摘要] 12-21 07:07:06")


def test_queue_skips_digest_for_pruning_only_but_keeps_maintenance_schedule(tmp_path, monkeypatch):
    from rp_core import full_service as service
    from rp_core.data_init import initialize_data

    initialize_data(tmp_path, driver="tenshi-v1")
    write_json(
        tmp_path / "identity.json",
        {"allowed_user_ids": [1], "telegram": {"chat_id": 1, "allowed_chat_ids": [1]}},
    )
    _seed(tmp_path)
    write_json(tmp_path / ".rp/maintenance.json", {"summary": 1})
    monkeypatch.setenv("RP_ALLOW_LIVE", "1")
    monkeypatch.setattr(service, "merge_staging", lambda root: None)
    monkeypatch.setattr(service, "overdue_tasks", lambda root, config: [])

    runs = iter(
        [
            ("prune", False),
            ("full", True),
        ]
    )
    delivered = []
    persisted = []

    def fake_run(root, task, **kwargs):
        kind, archive_completed = next(runs)
        if kind == "prune":
            with (root / "logs/summary_update.log").open("a", encoding="utf-8") as handle:
                handle.write("已裁剪 2 条孤儿 embedding_cache（与 memory_items 对齐）。\n")
        else:
            write_json(
                root / "data/summary_cursor.json",
                {"last_summarized_time": 200.0, "updated_at": "2026-12-25 07:13:53"},
            )
        return {"status": "completed", "archive_completed": archive_completed}

    monkeypatch.setattr(service, "run_full", fake_run)
    monkeypatch.setattr(
        service,
        "persist",
        lambda root, branch, **kwargs: persisted.append(kwargs.get("task")) or {"persisted": True},
    )
    monkeypatch.setattr(
        summary_digest,
        "deliver",
        lambda ticket, **kwargs: delivered.append(ticket) or {"sent": True},
    )
    config = {
        "persistence": {"driver": "git"},
        "maintenance_seconds": {"summary": 10800},
    }

    first = service.run_queue(tmp_path, config)
    assert first["failed"] == 0 and first["deferred"] == 0
    assert persisted == ["summary"]
    assert delivered == []
    assert not (tmp_path / summary_digest.BASELINE_RELATIVE_PATH).exists()
    ledger = json.loads((tmp_path / ".rp/maintenance.json").read_text(encoding="utf-8"))
    assert ledger["summary"] > 1  # pruning-only still satisfies this maintenance cycle

    # Next maintenance window three hours later, due again.
    write_json(tmp_path / ".rp/maintenance.json", {"summary": 1})
    second = service.run_queue(tmp_path, config)
    assert second["failed"] == 0 and len(delivered) == 1
    assert "总结游标" in delivered[0]["body"]


def test_diary_stats_sums_root_and_month_shards_without_leaking_text(tmp_path):
    root_entries = [
        {"id": "2026-12-20", "text": "SECRET_ROOT_TEXT"},
        # 同一 id 在根与月片重复时以根为准，不能重复计数或把旧内容算成改动。
        {"id": "2026-12-19", "text": "SECRET_STABLE"},
    ]
    shard_entries = [
        {"id": "2026-12-19", "text": "SECRET_STALE_DUPLICATE"},
        {"id": "2026-11-30", "text": "SECRET_NOV_TEXT"},
        {"id": "2026-11-29", "text": "SECRET_NOV_AGAIN"},
    ]
    write_json(tmp_path / "Tenshi.json", root_entries)
    archive = tmp_path / "data/archive"
    archive.mkdir(parents=True)
    write_json(archive / "tenshi_diary-2026-11.json", shard_entries)
    with gzip.open(archive / "tenshi_diary-2026-11.json.gz", "wt", encoding="utf-8") as handle:
        json.dump(shard_entries, handle, ensure_ascii=False)

    stats = summary_digest.snapshot(tmp_path)["diary"]
    assert stats["count"] == 4
    assert stats["chars"] == sum(
        len(entry["text"]) for entry in root_entries + shard_entries[1:]
    )
    assert set(stats["hashes"]) == {
        "2026-12-20", "2026-12-19", "2026-11-30", "2026-11-29"
    }
    assert "SECRET" not in json.dumps(stats)

    # 月片里旧日记变了也要能看出版本变化，而不是把它当作根里“新增”的日记。
    shard_entries[1]["text"] = "SECRET_NOV_TEXT_EDITED"
    write_json(archive / "tenshi_diary-2026-11.json", shard_entries)
    changed = summary_digest.snapshot(tmp_path)["diary"]
    assert changed["count"] == stats["count"]
    assert changed["hashes"]["2026-11-30"] != stats["hashes"]["2026-11-30"]
    assert changed["hashes"]["2026-12-19"] == stats["hashes"]["2026-12-19"]
