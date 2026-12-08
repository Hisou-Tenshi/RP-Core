# SPDX-License-Identifier: AGPL-3.0-only
"""Exercise the ordinary reply workflow with synthetic media and mocked SDK boundaries."""

import asyncio
import base64
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from PIL import Image

import grok_modules
import telegram_tenshi_logger as ingress
import tenshi_reply as reply


GEMINI = "gemini-3.8-flash"
GPT = "gpt-6-luna"
PATH = {"name": "Synthetic", "api_key": "synthetic", "base_url": "https://example.invalid"}
AUDIT = json.dumps({
    "unsafe": False, "reason": "", "info_tickets": 0, "signature_tickets": 0,
    "ask_clusters": 0, "clusters_are_hook": False, "is_closing": False,
    "has_dangling_hook": False, "style_violations": [], "over_budget": False,
    "chases_unanswered": False, "notes": "",
})


@pytest.fixture
def run_turn(monkeypatch, tmp_path):
    photo = tmp_path / "photo.png"
    Image.new("RGB", (10, 10), "red").save(photo)
    audio = tmp_path / "voice.oga"
    audio.write_bytes(b"OggS" + bytes(24) + b"OpusHead")
    video = tmp_path / "video-note.mp4"
    video.write_bytes(b"\x00\x00\x00\x18ftypisom")
    log = tmp_path / "log.json"

    routing = Mock(return_value={"nsfw": False, "dialog_grade": {"tier": "medium"}})
    intent = Mock(return_value={"intent": "none"})
    describe = Mock(return_value="synthetic image description")
    cached_note = Mock(return_value="synthetic cached caption")
    groups = Mock(return_value=[("gemini", [GEMINI]), ("gpt", [GPT])])
    last_resort = Mock(side_effect=AssertionError("unexpected last resort"))
    for name, value in {
        "LOG_PATH": str(log),
        "LOCK_FILE": str(tmp_path / "runtime.lock"),
        "SMOKE_MODE": True,
        "run_pre_dialog_routing": routing,
        "analyze_intent": intent,
        "describe_images": describe,
        "build_image_analysis_note": cached_note,
        "_build_reply_model_groups": groups,
        "_try_last_resort_deepseek": last_resort,
        "_resolve_location_for_dialogue_task": lambda: "",
        "format_private_notes_for_system_prompt": lambda _: "",
        "_start_context_compression": lambda _: None,
        "_persist_context_compression_future": lambda *_: None,
        "refresh_temp_summary": lambda _: None,
        "build_gemini_paths": lambda *_: [PATH],
        "build_gpt_paths": lambda *_: [PATH],
        "append_llm_trace": lambda _: None,
        "rag_engine": SimpleNamespace(kb_data={}, save_cache=lambda: None),
    }.items():
        monkeypatch.setattr(reply, name, value)
    monkeypatch.setattr(reply.tenshi_config, "gemini_dialog_models", lambda: [GEMINI])
    monkeypatch.setattr(reply.tenshi_config, "REPLY_TWO_STAGE_ENABLED", True)
    monkeypatch.setattr(reply.provider_health, "filter_paths", lambda _, paths, **kw: paths)
    monkeypatch.setattr(reply.provider_health, "model_path_state", lambda *_: None)
    monkeypatch.setattr(reply.provider_call_stats, "record", lambda *_, **kw: None)
    monkeypatch.setattr(reply.weather_utils, "get_weather_report", lambda **kw: "")
    monkeypatch.setenv("RP_ACTIVE_TASK", "reply")
    monkeypatch.setattr(reply.genai, "Client", Mock())
    monkeypatch.setattr(grok_modules, "_build_openai_client", Mock())

    def run(*, media=("image",), gemini_fails=False, gemini_compat=False, gpt_first=False):
        if gpt_first:
            groups.return_value = [("gpt", [GPT]), ("gemini", [GEMINI])]
        if gemini_compat:
            compat_path = {**PATH, "protocol": "openai", "native_model_ids": True}
            monkeypatch.setattr(reply, "build_gemini_paths", lambda *_: [compat_path])
        available = {"image": photo, "audio": audio, "video": video}
        attachments = [available[kind] for kind in media]
        log.write_text(json.dumps([{
            "user_id": 1, "conversation_id": "1",
            "chat_history": [{"msg_id": "42", "time": 1794614400, "local_files": [str(p) for p in attachments]}],
        }]))
        native_requests, compat_requests = [], []

        def generate(_chat, parts, *, label, stream_callback=None):
            blobs = [(part.inline_data.mime_type, part.inline_data.data) for part in parts if part.inline_data]
            prompt = "\n".join(part.text for part in parts if part.text)
            native_requests.append((label, blobs, prompt))
            if gemini_fails:
                raise RuntimeError("503 synthetic Gemini failure")
            if "安全后审查" in prompt:
                return AUDIT, []
            return ("先想一下。" if reply.reply_two_stage.INNER_CUE in prompt else "我看到了。"), []

        def complete(_client, options, **kwargs):
            content = options["messages"][-1]["content"]
            compat_requests.append((options["model"], content))
            text = content if isinstance(content, str) else content[0]["text"]
            output = AUDIT if "安全后审查" in text else "我看到了。"
            return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content=output))])

        monkeypatch.setattr(reply, "_gemini_chat_reply", generate)
        monkeypatch.setattr(grok_modules, "_chat_completions_create", complete)
        monkeypatch.setattr(grok_modules, "chat_completion", lambda client, **options: complete(client, options))
        outcome = reply.main()
        entry = json.loads(log.read_text())[0]["chat_history"][0]
        return SimpleNamespace(
            outcome=outcome, entry=entry, native=native_requests, compat=compat_requests,
            attachments=attachments, routing=routing, intent=intent, describe=describe,
            cached_note=cached_note, groups=groups, last_resort=last_resort,
        )

    return run


def test_gemini_image_is_in_both_stages_without_captioning(run_turn):
    turn = run_turn()
    image = ("image/png", turn.attachments[0].read_bytes())
    assert [request[1] for request in turn.native] == [[image], [image]]
    assert reply.reply_two_stage.INNER_CUE in turn.native[0][2]
    assert "【你心里刚才转过的】" in turn.native[1][2]
    assert turn.entry["delivery_status"] == "sent"
    turn.describe.assert_not_called()
    turn.cached_note.assert_not_called()


def test_image_failover_retains_the_image_at_openai_request_boundary(run_turn):
    turn = run_turn(gemini_fails=True)
    encoded = base64.b64encode(turn.attachments[0].read_bytes()).decode("ascii")
    image = {"type": "image_url", "image_url": {"url": "data:image/png;base64," + encoded}}
    assert [content[1:] for _, content in turn.compat if isinstance(content, list)] == [[image], [image]]
    assert turn.entry["delivery_status"] == "sent"
    turn.describe.assert_not_called()
    turn.cached_note.assert_not_called()


def test_non_gemini_primary_keeps_existing_image_description(run_turn):
    turn = run_turn(gpt_first=True)
    turn.describe.assert_called_once_with([str(turn.attachments[0])])
    assert turn.entry["bot_thinking"]["image_analysis"] == "synthetic image description"


def test_audio_and_video_are_native_in_both_gemini_stages_and_skip_preanalysis(run_turn):
    turn = run_turn(media=("image", "audio", "video"))
    blobs = [(kind, path.read_bytes()) for kind, path in zip(
        ("image/png", "audio/ogg", "video/mp4"), turn.attachments, strict=True
    )]
    assert [request[1] for request in turn.native] == [blobs, blobs, []]
    assert "安全后审查" in turn.native[-1][2]
    assert turn.entry["delivery_status"] == "sent"
    assert not turn.compat
    for call in (turn.routing, turn.intent, turn.describe, turn.cached_note, turn.groups, turn.last_resort):
        call.assert_not_called()


def test_gemini_compatible_gateway_receives_native_media_blocks(run_turn):
    turn = run_turn(media=("image", "audio", "video"), gemini_compat=True)
    assert not turn.native
    assert [model for model, _ in turn.compat] == [GEMINI, GEMINI, GEMINI]
    for _, content in turn.compat[:2]:
        assert [block["type"] for block in content] == ["text", "image_url", "input_audio", "video_url"]
        audio = content[2]["input_audio"]
        assert audio["format"] == "ogg"
        assert base64.b64decode(audio["data"]) == turn.attachments[1].read_bytes()
        video = content[3]["video_url"]["url"]
        assert video.startswith("data:video/mp4;base64,")
        assert base64.b64decode(video.split(",", 1)[1]) == turn.attachments[2].read_bytes()
    assert turn.entry["delivery_status"] == "sent"


@pytest.mark.parametrize("kind", ["audio", "video"])
def test_audio_and_video_retry_without_cross_provider_fallback(run_turn, kind):
    turn = run_turn(media=(kind,), gemini_fails=True)
    assert turn.outcome == reply.REPLY_PREDELIVERY_FAILURE_EXIT
    assert "bot_answer" not in turn.entry
    assert not turn.compat
    turn.groups.assert_not_called()
    turn.last_resort.assert_not_called()


@pytest.mark.parametrize(("name", "field", "mime", "suffix"), [
    ("voice.bin", "voice", "", ".ogg"),
    ("round.bin", "video_note", "", ".mp4"),
    ("track", "document", "audio/webm", ".weba"),
    ("clip.mp4", "video", "video/mp4", "clip.mp4"),
])
def test_ingress_preserves_media_type_for_download_and_retry(name, field, mime, suffix):
    assert ingress._media_download_name(name, field, mime).endswith(suffix)


def test_failed_video_download_does_not_start_a_text_only_reply(monkeypatch):
    monkeypatch.setattr(ingress, "Bot", Mock())
    monkeypatch.setattr(ingress.tenshi_config, "ADMIN_ID", 1)
    monkeypatch.setattr(ingress, "download_file", AsyncMock(return_value=None))
    start_reply = AsyncMock()
    monkeypatch.setattr(ingress.asyncio, "create_subprocess_exec", start_reply)
    assert asyncio.run(ingress.process_single_message(
        "caption", 1, 1, 42, file_id="synthetic", file_type="video_note"
    )) == "retryable_failure"
    start_reply.assert_not_called()
