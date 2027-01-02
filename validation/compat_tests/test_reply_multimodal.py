# SPDX-License-Identifier: AGPL-3.0-only
"""Exercise the ordinary reply workflow with synthetic media and mocked SDK boundaries."""

import asyncio
import base64
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from PIL import Image
from telegram.error import BadRequest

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
    monkeypatch.setattr(reply.reply_two_stage, "INNER_CUE", "synthetic cue")
    monkeypatch.setattr(reply.provider_health, "filter_paths", lambda _, paths, **kw: paths)
    monkeypatch.setattr(reply.provider_health, "model_path_state", lambda *_: None)
    monkeypatch.setattr(reply.provider_call_stats, "record", lambda *_, **kw: None)
    monkeypatch.setattr(reply.weather_utils, "get_weather_report", lambda **kw: "")
    monkeypatch.setenv("RP_ACTIVE_TASK", "reply")
    monkeypatch.setattr(reply.genai, "Client", Mock())
    monkeypatch.setattr(grok_modules, "_build_openai_client", Mock())

    def run(*, media=("image",), gemini_fails=False, gemini_compat=False, gpt_first=False,
            attachment_notes=None, gemini_paths=None):
        if gpt_first:
            groups.return_value = [("gpt", [GPT]), ("gemini", [GEMINI])]
        if gemini_compat:
            compat_path = {**PATH, "protocol": "openai", "native_model_ids": True}
            monkeypatch.setattr(reply, "build_gemini_paths", lambda *_: [compat_path])
        if gemini_paths is not None:
            monkeypatch.setattr(reply, "build_gemini_paths", lambda *_: list(gemini_paths))
        available = {"image": photo, "audio": audio, "video": video}
        attachments = [available[kind] for kind in media]
        entry = {"msg_id": "42", "time": 1794614400, "local_files": [str(p) for p in attachments]}
        if attachment_notes:
            entry["attachment_notes"] = attachment_notes
        log.write_text(json.dumps([{
            "user_id": 1, "conversation_id": "1",
            "chat_history": [entry],
        }]))
        native_requests, compat_requests = [], []
        inner = "<instinct>一怔。</instinct><thought>先想一下。</thought>"

        def generate(_chat, parts, *, label, stream_callback=None):
            blobs = [(part.inline_data.mime_type, part.inline_data.data) for part in parts if part.inline_data]
            prompt = "\n".join(part.text for part in parts if part.text)
            native_requests.append((label, blobs, prompt))
            if gemini_fails:
                raise RuntimeError("503 synthetic Gemini failure")
            if "安全后审查" in prompt:
                return AUDIT, []
            return (inner if reply.reply_two_stage.INNER_CUE in prompt else "我看到了。"), []

        def complete(_client, options, **kwargs):
            content = options["messages"][-1]["content"]
            compat_requests.append((options["model"], content))
            text = content if isinstance(content, str) else content[0]["text"]
            output = AUDIT if "安全后审查" in text else "我看到了。"
            if reply.reply_two_stage.INNER_CUE in str(content):
                output = inner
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


def test_undelivered_attachment_notes_reach_the_current_user_turn(run_turn):
    turn = run_turn(attachment_notes=["他发来的视频超过 20MB，本轮没有收到。"])
    assert "〔附件提示〕他发来的视频超过 20MB，本轮没有收到。" in turn.native[0][2]


def test_non_gemini_primary_keeps_existing_image_description(run_turn):
    turn = run_turn(gpt_first=True)
    turn.describe.assert_called_once_with([str(turn.attachments[0])])
    assert turn.entry["bot_thinking"]["image_analysis"] == "synthetic image description"


def test_audio_and_video_are_native_in_the_inner_stage_and_text_only_for_typing(run_turn):
    turn = run_turn(media=("image", "audio", "video"))
    blobs = [(kind, path.read_bytes()) for kind, path in zip(
        ("image/png", "audio/ogg", "video/mp4"), turn.attachments, strict=True
    )]
    # Inner sees everything; typing only needs the image, since the inner note
    # already carries what the audio/video contained.
    assert [request[1] for request in turn.native] == [blobs, [blobs[0]]]
    # Post-review uses the unified decision chain: without OpenRouter credentials
    # it falls back to the generic GPT model rather than Gemini.
    assert [model for model, _ in turn.compat] == [GPT]
    assert "安全后审查" in turn.compat[0][1]
    assert turn.entry["delivery_status"] == "sent"
    for call in (turn.routing, turn.intent, turn.describe, turn.cached_note, turn.groups, turn.last_resort):
        call.assert_not_called()


def test_gemini_compatible_gateway_receives_native_media_blocks(run_turn):
    turn = run_turn(media=("image", "audio", "video"), gemini_compat=True)
    assert not turn.native
    assert [model for model, _ in turn.compat] == [GEMINI, GEMINI, GPT]
    _, inner = turn.compat[0]
    assert [block["type"] for block in inner] == ["text", "image_url", "input_audio", "video_url"]
    audio = inner[2]["input_audio"]
    assert audio["format"] == "ogg"
    assert base64.b64decode(audio["data"]) == turn.attachments[1].read_bytes()
    video = inner[3]["video_url"]["url"]
    assert video.startswith("data:video/mp4;base64,")
    assert base64.b64decode(video.split(",", 1)[1]) == turn.attachments[2].read_bytes()
    _, typing = turn.compat[1]
    assert [block["type"] for block in typing] == ["text", "image_url"]
    _, review = turn.compat[2]
    assert "安全后审查" in review
    assert turn.entry["delivery_status"] == "sent"


def test_audio_video_prefers_a_native_gemini_path_over_an_openai_compatible_one(run_turn):
    native = {**PATH, "name": "Native"}
    compat = {**PATH, "name": "Compat", "protocol": "openai", "native_model_ids": True}
    turn = run_turn(media=("video",), gemini_paths=[compat, native])

    assert turn.native
    assert not any(
        block.get("type") == "video_url"
        for _, content in turn.compat if isinstance(content, list)
        for block in content
    )
    mimes = [[mime for mime, _ in blobs] for _, blobs, _ in turn.native]
    assert "video/mp4" in mimes[0]
    assert all("video/mp4" not in blobs for blobs in mimes[1:])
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


def test_download_file_does_not_retry_permanent_telegram_error(monkeypatch, tmp_path):
    monkeypatch.setattr(ingress, "DOWNLOAD_DIR", str(tmp_path))
    bot = Mock()
    bot.get_file = AsyncMock(side_effect=BadRequest("File is too big"))
    with pytest.raises(ingress.PermanentDownloadError):
        asyncio.run(ingress.download_file(bot, "synthetic", "clip.mp4"))
    assert bot.get_file.await_count == 1


def test_transient_video_download_failure_stays_retryable(monkeypatch):
    monkeypatch.setattr(ingress, "Bot", Mock())
    monkeypatch.setattr(ingress.tenshi_config, "ADMIN_ID", 1)
    monkeypatch.setattr(ingress, "download_file", AsyncMock(return_value=None))
    start_reply = AsyncMock()
    monkeypatch.setattr(ingress.asyncio, "create_subprocess_exec", start_reply)
    assert asyncio.run(ingress.process_single_message(
        "caption", 1, 1, 42, file_id="synthetic", file_type="video_note"
    )) == "retryable_failure"
    start_reply.assert_not_called()


def test_permanent_video_download_failure_degrades_to_text_turn(monkeypatch, tmp_path):
    log = tmp_path / "log.json"
    monkeypatch.setattr(ingress, "LOG_FILE", str(log))
    monkeypatch.setattr(ingress, "LOCK_FILE", str(tmp_path / "runtime.lock"))
    monkeypatch.setenv("RP_RESULT_PATH", str(tmp_path / "result.json"))
    monkeypatch.setattr(ingress, "Bot", Mock())
    monkeypatch.setattr(ingress.tenshi_config, "ADMIN_ID", 1)
    monkeypatch.setattr(
        ingress,
        "download_file",
        AsyncMock(side_effect=ingress.PermanentDownloadError("File is too big")),
    )

    async def no_typing(*_args, **_kwargs):
        return None

    monkeypatch.setattr(ingress, "_typing_indicator_loop", no_typing)

    class FakeStream:
        async def readline(self):
            return b""

    class FakeProcess:
        returncode = 0
        stdout = FakeStream()
        stderr = FakeStream()

        async def wait(self):
            return 0

    reply_started = False

    async def start_reply(*_args, **_kwargs):
        nonlocal reply_started
        reply_started = True
        data = json.loads(log.read_text())
        entry = data[0]["chat_history"][0]
        entry["bot_answer"] = "视频太大啦，这边没收到。"
        entry["delivery_status"] = "no_send"
        log.write_text(json.dumps(data))
        return FakeProcess()

    monkeypatch.setattr(ingress.asyncio, "create_subprocess_exec", start_reply)

    assert asyncio.run(ingress.process_single_message(
        "caption", 1, 1, 42, file_id="synthetic", file_type="video", file_name="clip.mp4"
    )) == "no_send"
    assert reply_started

    entry = json.loads(log.read_text())[0]["chat_history"][0]
    assert entry["user_query"] == "caption"
    assert "20MB" in entry["attachment_notes"][0]


def test_audio_inherits_fade_without_advancing_it(run_turn, monkeypatch):
    state = {"nsfw_active": True, "phase": reply.nsfw_topic_state.PHASE_ISOLATION}
    monkeypatch.setattr(reply.nsfw_topic_state, "load_state", lambda: state)
    resolve = Mock(side_effect=AssertionError("audio must not advance the topic"))
    monkeypatch.setattr(reply.nsfw_topic_state, "resolve_turn", resolve)
    monkeypatch.setattr(reply, "rewrite_nsfw_content", lambda q, a: (q, "archive"))
    monkeypatch.setattr(reply.private_inner, "settings", lambda: {})
    monkeypatch.setattr(reply.tenshi_config, "REPLY_TWO_STAGE_ENABLED", False)
    turn = run_turn(media=("audio",))
    assert turn.entry["nsfw_chain"] is True
    assert turn.entry["bot_thinking"]["instinct"] == "一怔。"
    assert turn.entry["bot_thinking"]["thought"] == "先想一下。"
    assert "先想一下。" in turn.native[1][2] and "一怔。" not in turn.native[1][2]
    resolve.assert_not_called()
    turn.routing.assert_not_called()
