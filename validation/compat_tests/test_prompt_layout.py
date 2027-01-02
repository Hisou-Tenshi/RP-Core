# SPDX-License-Identifier: AGPL-3.0-only
"""Prompt boundaries and provider conversions, using synthetic sections only."""

import pytest

import reply_two_stage as stage
import tenshi_reply as reply


def test_dynamic_sections_are_split_before_interpolation(monkeypatch):
    template = (
        "# header\n{bond_state}\n## owner\n{user_profile}\n## diary\n{private_notes_injected}\n"
        "## memory\n{compressed_context}\n{image_context}\n## clock\n{spatio_temporal_context}"
    )
    monkeypatch.setattr(reply.tenshi_config, "SYSTEM_PROMPT_DYNAMIC_TEMPLATE", template)
    fields = dict(
        bond_state="bond",
        user_profile="profile",
        private_notes_injected="notes\n## memory\n{image_context}",
        compressed_context="item\n## clock",
        image_context="pic",
        spatio_temporal_context="now",
    )
    stable, memory, clock = reply.dynamic_sections(**fields)
    assert stable.endswith("notes\n## memory\n{image_context}")
    assert memory == "## memory\nitem\n## clock\npic"
    assert clock == "## clock\nnow"
    fields.update(compressed_context="", image_context="", spatio_temporal_context="")
    assert reply.dynamic_sections(**fields) == (stable, "", "")
    monkeypatch.setattr(
        reply.tenshi_config,
        "SYSTEM_PROMPT_DYNAMIC_TEMPLATE",
        "{user_profile}\n{image_context}\n{spatio_temporal_context}",
    )
    fields.update(image_context="## from data", spatio_temporal_context="next")
    assert reply.dynamic_sections(**fields) == ("profile", "## from data", "next")


@pytest.mark.parametrize("middle", ["", "profile"])
def test_cache_switch_preserves_flat_text(monkeypatch, middle):
    parts = dict(static_core="card\n", semi_stable=middle, volatile="now")
    monkeypatch.setattr(reply.tenshi_config, "CLAUDE_PROMPT_CACHE_ENABLED", True)
    blocks = reply.build_claude_cached_system(**parts)
    assert all(block.get("cache_control") == {"type": "ephemeral"} for block in blocks[:-1])
    assert blocks[-1] == {"type": "text", "text": "now"}
    monkeypatch.setattr(reply.tenshi_config, "CLAUDE_PROMPT_CACHE_ENABLED", False)
    flat = reply.build_claude_cached_system(**parts)
    assert reply.flatten_claude_system(blocks) == flat == stage.join_sections("card", middle, "now")


@pytest.mark.parametrize("mode", ["ordinary", "private", "active"])
def test_typing_reuses_prefix_and_keeps_output_last(monkeypatch, mode):
    monkeypatch.setattr(stage, "TYPING_PROTOCOL", "rules\n{medium}\n\nformat {no_reply_rule}")
    monkeypatch.setattr(stage, "TYPING_NO_REPLY_CLAUSE", "optional")
    monkeypatch.setattr(stage, "TYPING_NSFW_PROTOCOL", "required")
    monkeypatch.setattr(stage, "TYPING_NSFW_STYLE", "style")
    monkeypatch.setattr(stage, "MEDIUM_TELEGRAM", "chat")

    def build(notes, weather, cache=True):
        return stage.build_typing_system(
            "card",
            sticker_block="stickers {no_reply_rule}",
            reaction_block="reactions",
            background=notes,
            volatile_background=weather,
            nsfw=mode == "private",
            nsfw_allow_silence=mode == "active",
            cache=cache,
        )

    a = build("diary A", "weather A")
    b = build("diary A", "weather B")
    c = build("diary B", "weather B")
    assert a[:2] == b[:2] and b[0] == c[0]
    assert a[0]["text"] == "card\n\nrules\nchat\n\nstickers {no_reply_rule}\n\nreactions"
    assert a[1]["text"].endswith("diary A")
    assert a[2]["text"].startswith("weather A\n\nformat")
    assert "cache_control" not in a[2]
    assert ("required" in a[2]["text"]) == (mode == "private")
    assert ("optional" in a[2]["text"]) == (mode != "private")
    assert ("style" in a[2]["text"]) == (mode != "ordinary")
    assert reply.flatten_claude_system(a) == build("diary A", "weather A", cache=False)


def test_perception_moves_only_static_guidance():
    event = "{description}\n{situation_block}\n{manual_note}"
    assert stage.split_perception_template(event + "\n\nrules") == (event, "rules")
    custom = event + "\n\nnote: {description}"
    assert stage.split_perception_template(custom) == (custom, "")


def test_cue_is_last_and_original_attachments_are_unchanged(monkeypatch):
    monkeypatch.setattr(stage, "INNER_CUE", "cue")
    payload = [{"role": "user", "content": [{"type": "image", "data": "img"}]}]
    copy = stage.with_inner_cue(payload, "private")
    assert copy[-1]["content"][-1] == {"type": "text", "text": "private\n\ncue"}
    assert copy[-1]["content"][:-1] == payload[-1]["content"]
