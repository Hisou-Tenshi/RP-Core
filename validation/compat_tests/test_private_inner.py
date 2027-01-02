# SPDX-License-Identifier: AGPL-3.0-only
"""Exercise private turns with synthetic data and no network."""

import asyncio
import json
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

import kb_storage
import perception_layer as perception
import perception_schedule as schedule
import private_inner as private
import reply_streaming
import reply_two_stage as stage
import tenshi_reply as reply
from llm_compat import call_with_deadline

PAIR = "<instinct>first secret</instinct>\n<thought>decision</thought>"
NOW = datetime(2026, 10, 4, 1, tzinfo=timezone.utc)


@pytest.fixture
def cfg():
    return {
        "enabled": True,
        "voice": "voice",
        "examples": ["【待填写】", "sample"],
        "example_header": "example",
        "protocol": "protocol",
        "now": "now {time}",
        "weather": "observed {weather}",
        "elapsed": "gap {days}d {hours}h",
        "heartbeat": {
            "probability": 0.15,
            "night_hours": [23, 5],
            "night_bonus": 0.05,
            "after_days": 4,
            "absence_bonus": 0.05,
        },
        "prefill": {
            "enabled": True,
            "starters": ["<instinct>abc"],
            "template": "hint {prefix}",
        },
        "flashback": {
            "probability": 1,
            "max_count": 2,
            "max_chars": 25,
            "impact": ["high"],
            "keywords": ["anchor"],
            "header": "memory",
        },
        "history_messages": 2,
        "recent_diary_days": 0,
    }


def test_route(cfg, monkeypatch):
    old = NOW.timestamp() - 4 * 86400
    history = [
        {"time": old + 60, "nsfw_routing": True, "perception_event": True},
        {"time": old + 30, "nsfw_routing": False, "nsfw_content": "isolation"},
        {"time": old, "nsfw_routing": True},
    ]
    assert private.last_private_time(history, NOW) == old
    assert private.heartbeat_probability(cfg, NOW, old) == 0.25
    assert private.heartbeat_probability(cfg, NOW.replace(hour=5), None) == 0.15
    roll = Mock(return_value=0.19)
    monkeypatch.setattr(private.random, "random", roll)

    def route(active=False, forced=False, scheduled=False, inherited=False):
        return private.wake_route(
            cfg, NOW, None, active=active, forced=forced, scheduled=scheduled, inherited=inherited
        )

    assert route(scheduled=True, inherited=True) == "alarm"
    assert route(scheduled=True) == route(forced=True) == "ordinary"
    assert route(active=True) == "topic"
    roll.assert_not_called()
    assert route() == "heartbeat"
    cfg["heartbeat"]["probability"] = 0
    assert route() == "ordinary"
    for source in ("alarm", "ordinary", "topic"):
        assert private.choose_prefill(cfg, source) is None
    cfg["prefill"]["enabled"] = False
    assert private.choose_prefill(cfg, "heartbeat") is None


def test_context(cfg, monkeypatch):
    monkeypatch.setattr(
        kb_storage,
        "load_all_significant_events",
        lambda: [
            {"description": "event", "emotional_impact": "high"},
            {"description": "ignored", "emotional_impact": "low"},
        ],
    )
    monkeypatch.setattr(private.random, "randint", lambda a, b: b)
    diary = Mock(return_value=[{"text": "irrelevant\nanchor diary"}])
    text = private.context_tail(cfg, NOW, NOW.timestamp() - 366000, "clear", diary)
    assert (
        "event" in text
        and "anchor diary" in text
        and "ignored" not in text
        and "irrelevant" not in text
    )
    assert text.index("memory") < text.index("now") and text.endswith("observed clear\ngap 4d 5h")
    cfg["flashback"]["probability"] = 0
    assert "gap" not in private.context_tail(cfg, NOW, None, "", diary)
    diary.assert_called_once()
    assert private.protocol(cfg) == "voice\n\nexample\n\nsample\n\nprotocol"


def test_pair_and_delivery():
    assert stage.parse_inner_pair(PAIR) == {"instinct": "first secret", "thought": "decision"}
    long_pair = PAIR.replace("first secret", "x" * 5000).replace("decision", "y" * 6000)
    fields = stage.parse_inner_pair(long_pair)
    assert fields == {"instinct": "x" * 5000, "thought": "y" * 6000}
    assert stage.clean_inner(fields["thought"]) == "y" * 4000 + "……"
    for text in (
        "<thought>oops</thought>",
        "<instinct>open",
        PAIR + PAIR,
        PAIR[:-5],
        PAIR.replace("decision", " "),
        PAIR.replace("decision", "<instinct>nested"),
        PAIR.replace("decision", "<reply>draft</reply>"),
        PAIR.replace("decision", "&lt;budget&gt;note&lt;/budget&gt;"),
        PAIR + "<reply>draft</reply>",
        "ordinary draft",
    ):
        assert not stage.parse_inner_pair(text)
    assert stage.parse_typed(PAIR + "【打算】plan\nhello\nworld") == ("hello<br>world", False)
    assert stage.parse_typed("hello<thought>secret") == ("", True)
    assert stage.parse_typed("&lt;thought&gt;secret&lt;/thought&gt;ok") == ("ok", False)
    assert stage.unsafe_response_reason(PAIR)
    pending = visible = ""
    for ch in "before" + PAIR.replace("first secret", "x" * 5001) + "after":
        emit, pending = reply_streaming._split_streamable(pending + ch)
        visible += emit
        assert visible == "before"[: len(visible)]
    assert visible + reply_streaming._clean(pending) == "beforeafter"


def test_schedule_origin_and_same_time(cfg, tmp_path, monkeypatch):
    monkeypatch.setenv("RP_SYSTEM_DIR", str(tmp_path))
    monkeypatch.delenv("PERCEPTION_SCHEDULE_ID", raising=False)
    monkeypatch.setattr(schedule, "_now_ms", lambda: 1780000000000)
    monkeypatch.setattr(schedule, "_sync_to_worker_kv", lambda _: "")
    reply.schedule_perception(note="ordinary", interval_minutes=5)
    with private.generation(True):
        call_with_deadline(
            lambda: reply.schedule_perception(
                entries=[
                    {"note": "private", "interval_minutes": 5},
                    {"note": "later", "interval_minutes": 6},
                ]
            ),
            timeout_sec=5,
        )
    assert not private.private_turn.get()
    ordinary, alarm, later = schedule.list_pending_schedule_entries()
    assert "nsfw" not in ordinary and alarm["nsfw"] and later["nsfw"]
    assert schedule._kv_payload([alarm])["entries"][0]["nsfw"]
    monkeypatch.setenv("PERCEPTION_SCHEDULE_ID", alarm["id"])
    assert schedule.load_pending_schedule_entry(alarm["trigger_at_ms"]) == alarm
    schedule.complete_scheduled_trigger(alarm["trigger_at_ms"])
    schedule.complete_scheduled_trigger(alarm["trigger_at_ms"])
    assert schedule.list_pending_schedule_entries() == [ordinary, later]


def test_starter_is_prompt_only_even_for_old_config(cfg):
    assert private.choose_prefill(cfg, "heartbeat") == "hint <instinct>abc"
    rule = cfg["prefill"]
    rule["mode"] = "auto"
    rule["fallback"] = rule.pop("template")
    assert private.choose_prefill(cfg, "heartbeat") == "hint <instinct>abc"


@pytest.mark.parametrize("native", [True, False])
def test_tool_loop_once(cfg, monkeypatch, native):
    starter = private.choose_prefill(cfg, "heartbeat")
    dispatched = []

    def execute(name, args, state):
        assert private.private_turn.get()
        dispatched.append(name)
        return "done"

    monkeypatch.setattr(reply, "_dispatch_tenshi_tool", execute)

    def call(**kw):
        if not dispatched:
            assert kw["messages"] == [{"role": "user", "content": "hello"}]
            assert kw["system_prompt"].endswith(starter)
            if native:
                return "", [
                    {
                        "id": "t",
                        "type": "function",
                        "function": {"name": "read_note", "arguments": "{}"},
                    }
                ]
            return '<function_calls><invoke name="read_note"></invoke></function_calls>', []
        assert kw["messages"][-1]["role"] == "tool"
        assert starter not in str(kw["messages"])
        assert kw["system_prompt"].count(starter) == 1
        return PAIR, []

    with private.generation(True):
        text, _, used = reply._run_openai_compat_tools_loop(
            provider="magmarouter",
            call_with_tools=call,
            model_name="synthetic",
            system_prompt=stage.append_to_system("base", starter),
            messages_payload=[{"role": "user", "content": "hello"}],
            tools=[{"type": "function", "function": {"name": "read_note"}}],
        )
    assert used and dispatched == ["read_note"]
    assert stage.parse_inner_pair(text)["thought"] == "decision"
    assert not private.private_turn.get()


def test_heartbeat_and_inherited_alarm(cfg, monkeypatch, tmp_path):
    cfg["heartbeat"]["probability"] = 1
    cfg["flashback"]["probability"] = 0
    monkeypatch.setenv("RP_SYSTEM_DIR", str(tmp_path))
    monkeypatch.setattr(schedule, "_sync_to_worker_kv", lambda _: "")
    monkeypatch.setattr(private, "settings", lambda: cfg)
    monkeypatch.setattr(perception.nsfw_topic_state, "is_nsfw_chain_active", lambda: False)
    save = Mock()
    monkeypatch.setattr(perception.nsfw_topic_state, "save_state", save)
    for key, val in {
        "_maybe_reply_if_unreplied_before_probability": False,
        "_should_skip_perception_probability": False,
        "_dialogue_history": [],
        "get_last_interaction": ("owner", 0, 0),
        "_latest_user_message_id": "",
        "TenshiRAG": SimpleNamespace(kb_data={}),
        "build_nsfw_dialog_model_chain": ["special"],
        "append_llm_trace": True,
        "write_last_silence_at": None,
        "_deferred_store_exists": False,
        "get_recent_commits": None,
    }.items():
        monkeypatch.setattr(perception, key, Mock(return_value=val))
    monkeypatch.setattr(
        perception.weather_utils, "resolve_location_for_perception", lambda _: (1, 2, "here", "")
    )
    monkeypatch.setattr(perception.weather_utils, "get_weather_report", lambda **kw: "clear")
    starters = []

    def inner(**kw):
        assert kw["model_chain"][0] == "special"
        system = reply.flatten_claude_system(kw["system_prompt"])
        assert "protocol" in system and "observed clear" not in system
        assert len(kw["messages_payload"]) == 1  # no artificial timestamp in the history
        assert "observed clear" in kw["messages_payload"][-1]["content"]
        assert kw["messages_payload"][-1]["role"] == "user"
        starters.append(system.count("hint <instinct>abc"))
        assert system.endswith("hint <instinct>abc" if starters[-1] else "protocol")
        reply.schedule_perception(note="next", interval_minutes=5)
        return PAIR, "", True

    monkeypatch.setattr(perception, "invoke_dialog_model_chain", inner)

    def typing(**kw):
        system = reply.flatten_claude_system(kw["typing_system"])
        assert not kw["nsfw"] and "hint <instinct>abc" not in system
        assert kw["typing_user"].count("clear") == 1
        assert "（之前没有聊天记录）" in kw["typing_user"]
        assert "decision" in kw["typing_user"] and "first secret" not in kw["typing_user"]
        assert "protocol" not in system
        return "", True, "fake"

    monkeypatch.setattr(perception, "run_typing_stage", typing)
    assert asyncio.run(perception.run_perception()) == 0
    (alarm,) = schedule.list_pending_schedule_entries()
    assert alarm["nsfw"]
    monkeypatch.setenv("PERCEPTION_SCHEDULE_ID", alarm["id"])
    assert (
        asyncio.run(
            perception.run_perception(
                force=True,
                scheduled_force=True,
                schedule_note="next",
                schedule_trigger_at_ms=alarm["trigger_at_ms"],
            )
        )
        == 0
    )
    (followup,) = schedule.list_pending_schedule_entries()
    assert followup["nsfw"] and followup["id"] != alarm["id"]
    assert starters == [1, 0]
    save.assert_not_called()
    entries = [json.loads(line) for line in (tmp_path / "perception_silence.jsonl").read_text().splitlines()]
    assert [item["route"] for item in entries] == ["heartbeat", "alarm"]
    assert all(item["instinct"] == "first secret" and item["thought"] == "decision" for item in entries)
    assert all(item["nsfw_chain"] for item in entries)


@pytest.mark.parametrize("active", [False, True])
def test_real_reply_path_keeps_private_text_out_of_delivery(cfg, monkeypatch, tmp_path, active):
    cfg["flashback"]["probability"] = 0
    monkeypatch.setattr(private, "settings", lambda: cfg)
    monkeypatch.setenv("RP_SYSTEM_DIR", str(tmp_path))
    monkeypatch.setattr(schedule, "_sync_to_worker_kv", lambda _: "")
    log = tmp_path / "log.json"
    log.write_text(
        json.dumps(
            [
                {
                    "user_id": "1",
                    "conversation_id": "c",
                    "chat_history": [
                        {
                            "msg_id": "1",
                            "user_query": "hello",
                            "time": NOW.timestamp(),
                            "replied_flag": False,
                        }
                    ],
                }
            ]
        )
    )
    streamer = Mock(
        stream_buffer="", raw_stream_buffer="", message_id=None, delivery_status="delivered"
    )
    for key, value in {
        "LOG_PATH": str(log),
        "LOCK_FILE": str(log),
        "_make_streamer": lambda _: streamer,
        "ensure_context_compression_file_initialized": Mock(),
        "_start_context_compression": Mock(),
        "_persist_context_compression_future": Mock(),
        "refresh_temp_summary": Mock(),
        "build_compressed_context_block": Mock(return_value=""),
        "_pre_reply_wave1": Mock(
            return_value={"routing": {"nsfw": active}, "intent_attempted": True}
        ),
        "_pre_reply_wave2_parallel": Mock(return_value={}),
        "append_llm_trace": Mock(),
        "_build_reply_model_groups": Mock(return_value=[("magmarouter", ["fake"])]),
        "rag_engine": Mock(kb_data={}),
        "_choice_flag": lambda *a: False,
        "rewrite_nsfw_content": lambda query, answer: (query, "archive"),
        "encrypt_content_wrapped": lambda x: x,
        "decrypt_content_wrapped": lambda x: x,
        "review_outgoing_reply": Mock(return_value={"unsafe": False}),
        "_provider_from_model_id": lambda _: "magmarouter",
        "_partial_save_ctx": {},
        "_last_provider_response_holder": {"value": None},
    }.items():
        monkeypatch.setattr(reply, key, value)
    monkeypatch.setattr(
        reply.nsfw_topic_state, "resolve_turn", lambda **kw: {"effective_nsfw": active}
    )
    monkeypatch.setattr(reply.weather_utils, "get_weather_report", lambda **kw: "clear")
    monkeypatch.setattr(
        reply.weather_utils, "resolve_location_for_perception", lambda _: (1, 2, "here", "")
    )

    def provider(**kw):
        assert private.private_turn.get() is active
        assert "hint <instinct>abc" not in kw["system_prompt"]
        assert ("voice" in kw["system_prompt"]) is active
        assert kw["system_prompt"].endswith("protocol") is active
        assert ("clear" in kw["system_prompt"]) is (not active)
        assert ("observed clear" in kw["messages_payload"][-1]["content"]) is active
        reply.schedule_perception(note="later", interval_minutes=7)
        return PAIR, "", True

    monkeypatch.setattr(reply, "_run_path_first_provider", provider)

    def typing(provider, model, system, messages, **kw):
        assert not private.private_turn.get()
        assert "decision" in messages[0]["content"]
        assert "first secret" not in str(messages)
        flat = reply.flatten_claude_system(system)
        assert "voice" not in flat and "protocol" not in flat
        assert flat.count("clear") == 1
        return PAIR + "【打算】send\nhello back"

    monkeypatch.setattr(reply, "_plain_text_call", typing)
    assert reply._main_impl() is None
    assert streamer.finalize_with_text.call_args.args[0] == "hello back"
    recorded = json.loads(log.read_text())[0]["chat_history"][0]
    assert recorded["bot_answer"] == ("archive" if active else "hello back")
    assert recorded["bot_thinking"]["instinct"] == "first secret"
    assert recorded["bot_thinking"]["thought"] == "decision"
    assert "first secret" not in recorded["bot_answer"] and "decision" not in recorded["bot_answer"]
    context = reply.build_messages_payload_from_chat_history([recorded], max_messages=4)
    assert "first secret" not in str(context) and "decision" not in str(context)
    assert schedule.list_pending_schedule_entries()[0].get("nsfw", False) is active


def test_exact_history_cap(monkeypatch):
    monkeypatch.setattr(reply.tenshi_config, "CONTEXT_RECENT_TURNS", 1)
    data = [
        {"time": 1730000000, "user_query": "new", "bot_answer": "answer"},
        {"time": 1720000000, "user_query": "old", "bot_answer": "older"},
    ]
    messages = reply.build_messages_payload_from_chat_history(data, max_messages=2)
    assert len(messages) == 2
    assert "new" in messages[0]["content"] and "old" not in str(messages)
