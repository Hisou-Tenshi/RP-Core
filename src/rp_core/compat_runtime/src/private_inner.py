# SPDX-License-Identifier: AGPL-3.0-only
"""Per-turn private context. No classifier, generated agenda or topic-state writes."""

from __future__ import annotations

import logging
import random
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import datetime

from _rp_prompts import persona_json

logger = logging.getLogger(__name__)


def settings() -> dict:
    cfg = persona_json("private_inner")
    if isinstance(cfg, dict) and cfg.get("enabled") is True and cfg.get("protocol"):
        return cfg
    return {}


def last_private_time(history, now: datetime) -> float | None:
    # An isolation turn and a proactive wake are not new private conversations.
    for msg in history:
        if not isinstance(msg, dict) or msg.get("perception_event") or msg.get("context_masked"):
            continue
        if not msg.get("nsfw_routing", msg.get("nsfw_content")):
            continue
        stamp = msg.get("time")
        if isinstance(stamp, (int, float)) and 0 < stamp <= now.timestamp():
            return stamp
    return None


def heartbeat_probability(cfg, now, last):
    rule = cfg["heartbeat"]
    probability = float(rule["probability"])
    if probability <= 0:
        return 0.0
    start, end = rule["night_hours"]
    if (now.hour - start) % 24 < (end - start) % 24:
        probability += rule["night_bonus"]
    if last is not None and now.timestamp() - last >= rule["after_days"] * 86400:
        probability += rule["absence_bonus"]
    return min(1.0, max(0.0, probability))


def wake_route(cfg, now, last, *, active, forced, scheduled, inherited):
    if scheduled and inherited:
        return "alarm"
    if active:
        return "topic"
    if (
        cfg
        and not forced
        and not scheduled
        and random.random() < heartbeat_probability(cfg, now, last)
    ):
        return "heartbeat"
    return "ordinary"


def voice(cfg):
    parts = [cfg["voice"]]
    examples = [
        s.strip()
        for s in cfg.get("examples", [])
        if s.strip() and not s.strip().startswith("【待填写")
    ][:2]
    if examples:
        parts.extend([cfg["example_header"], *examples])
    return "\n\n".join(parts)


def protocol(cfg):
    return voice(cfg) + "\n\n" + cfg["protocol"]


def _flashbacks(rule, events, pages):
    keywords = tuple(word for word in rule["keywords"] if word)
    impacts = {s.casefold() for s in rule["impact"]}
    limit = int(rule["max_chars"])
    candidates = {}

    def consider(text, high=False):
        if not isinstance(text, str) or not text.strip():
            return
        text = text.strip()
        hits = [text.index(word) for word in keywords if word in text]
        if high or hits:
            start = max(0, min(hits) - limit // 2) if hits else 0
            candidates[text[start : start + limit]] = None

    for event in events:
        if isinstance(event, dict):
            consider(
                event.get("description"), str(event.get("emotional_impact")).casefold() in impacts
            )
    for page in pages:
        if isinstance(page, dict) and isinstance(page.get("text"), str):
            for paragraph in page["text"].splitlines():
                consider(paragraph)
    count = min(2, int(rule["max_count"]), len(candidates))
    return random.sample(list(candidates), random.randint(1, count)) if count > 0 else []


def context_tail(cfg, now, last, weather, load_diary):
    parts = []
    rule = cfg["flashback"]
    if random.random() < rule["probability"]:
        from kb_storage import load_all_significant_events

        try:
            events = load_all_significant_events()
        except Exception:
            logger.warning("跳过不可读的记忆分片")
            events = []
        try:
            pages = load_diary()
        except Exception:
            logger.warning("跳过不可读的日记")
            pages = []
        memories = _flashbacks(rule, events, pages)
        if memories:
            parts.extend([rule["header"], *memories])
    parts.append(cfg["now"].format(time=now.strftime("%Y-%m-%d %H:%M %z")))
    if weather:
        parts.append(cfg["weather"].format(weather=weather))
    if last is not None:
        days, hours = divmod(int((now.timestamp() - last) // 3600), 24)
        parts.append(cfg["elapsed"].format(days=days, hours=hours))
    return "\n".join(parts)


def choose_prefill(cfg, route):
    rule = cfg.get("prefill", {})
    if route != "heartbeat" or not rule.get("enabled"):
        return None
    pool = [
        s
        for s in rule["starters"]
        if s.startswith("<instinct>") and "<" not in s.removeprefix("<instinct>")
    ]
    if not pool:
        return None
    template = rule.get("template", rule.get("fallback", ""))
    return template.replace("{prefix}", random.choice(pool)) or None


# llm_compat.call_with_deadline copies the context into provider/tool threads.
private_turn = ContextVar("private_turn", default=False)


@contextmanager
def generation(active):
    turn_token = private_turn.set(active)
    try:
        yield
    finally:
        private_turn.reset(turn_token)
