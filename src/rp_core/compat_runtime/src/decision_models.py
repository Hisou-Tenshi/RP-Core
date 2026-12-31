# SPDX-License-Identifier: AGPL-3.0-only
"""Dedicated decision-layer architecture (pre-dialog routing + post review).

Both decision layers share one model chain:

    perplexity/pplx-decider-v1.3:free
      -> celeris/celeris-1.1-decision
      -> respan/span-02 (only if it supports every required question type)
      -> google/gemini-decision-2
      -> configured GPT generic model (gpt-6.2-sol by default)

OpenRouter Decisions API reference (``POST {OPENROUTER_BASE_URL}/decisions``):
``state`` + ``questions`` -> ``answers`` with typed ``noul`` / ``choice`` /
``score`` answers and optional ``confidence`` / ``probabilities``.

Per OpenRouter's model documentation, ``respan/span-02`` explicitly rejects
``choice`` and ``score`` questions, so it is not configured for these two
layers (both need noul + choice + score).  Model capability filtering lives in
``decision_model_chain`` so an unsupported model is never called.

Any complete, successfully parsed specialized-model reply is adopted directly;
confidence values are still recorded for observation but no longer gate the
chain.  Only call/parse failures escalate to the next model.

Perplexity's Decisions endpoint accepts at most 10 score levels per question,
so its request is adapted by dropping one least-important level per score
question (rubric: the 1/10 "almost low" nuance; counts: the 9 count) while
preserving the original 0-10 scale through level remapping.
"""

from __future__ import annotations

from _rp_prompts import core_json as _core_json, core_prompt as _core_prompt

import json
import logging
import math
import re
import time
from dataclasses import dataclass
from typing import Any, Callable

import httpx
import tenshi_config
from llm_compat import build_llm_timeout, call_with_deadline
from _rp_cancellation import ensure_active

logger = logging.getLogger("DecisionModels")

DECISION_PROVIDER = "decision"
DECISION_TYPES = ("noul", "choice", "score")
DEFAULT_GPT_FALLBACK = "gpt-6.2-sol"


# Requested order. ``supported_types`` reflects each model's OpenRouter
# Decisions API capability; models lacking a required type are filtered out.
def _registered_decision_models() -> tuple[dict[str, Any], ...]:
    """Decision API chain comes from the public model registry and its ordering."""
    from config.models import MODELS

    models = sorted(
        (model for model in MODELS if model.decision),
        key=lambda model: (model.order if model.order is not None else 999, model.id),
    )
    return tuple(
        {
            "slug": model.id,
            "label": model.note or model.id,
            "kind": "decisions",
            "supported_types": model.decision_types,
        }
        for model in models
    )


REQUESTED_DECISION_MODELS = _registered_decision_models()


class DecisionModelError(RuntimeError):
    """OpenRouter Decisions API request/response failure."""


class DecisionAnswerError(DecisionModelError):
    """A typed answer is missing, refused, or malformed."""


@dataclass(frozen=True)
class DecisionModelSpec:
    slug: str
    label: str
    kind: str
    supported_types: tuple[str, ...]


@dataclass
class DecisionResult:
    model: str
    label: str
    kind: str
    parsed: dict
    confidences: dict[str, float | None]
    dimensions: tuple[str, ...]


def decision_available() -> bool:
    """Whether OpenRouter Decision models have credentials configured."""
    return bool(
        getattr(tenshi_config, "OPENROUTER_API_KEY", None)
        and getattr(tenshi_config, "OPENROUTER_BASE_URL", None)
    )


def _bool_threshold() -> float:
    try:
        return float(getattr(tenshi_config, "DECISION_BOOL_THRESHOLD", 0.5) or 0.5)
    except (TypeError, ValueError):
        return 0.5


def generic_decision_model(layer: str) -> str:
    """Configured generic GPT model used as the final decision fallback."""
    try:
        primary = getattr(tenshi_config, "task_model_primary", None)
        if callable(primary):
            model = str(primary(layer) or "").strip()
            if model:
                return model
    except Exception:
        pass
    return DEFAULT_GPT_FALLBACK


def decision_model_chain(
    layer: str,
    *,
    required_types: tuple[str, ...] = DECISION_TYPES,
) -> list[DecisionModelSpec]:
    """Configured decision chain for one layer (unsupported models omitted)."""
    required = {str(t).strip().lower() for t in required_types if str(t).strip()}
    chain: list[DecisionModelSpec] = []
    for item in REQUESTED_DECISION_MODELS:
        supported = {str(t).lower() for t in item["supported_types"]}
        if not required.issubset(supported):
            logger.info(
                "[decision] 跳过不支持的模型 %s：需要 %s，仅支持 %s",
                item["slug"],
                "/".join(sorted(required)),
                "/".join(sorted(supported)),
            )
            continue
        chain.append(
            DecisionModelSpec(
                slug=str(item["slug"]),
                label=str(item["label"]),
                kind=str(item["kind"]),
                supported_types=tuple(str(t) for t in item["supported_types"]),
            )
        )
    chain.append(
        DecisionModelSpec(
            slug=generic_decision_model(layer),
            label=f"GPT fallback ({generic_decision_model(layer)})",
            kind="generic",
            supported_types=DECISION_TYPES,
        )
    )
    return chain


# ---------------------------------------------------------------------------
# HTTP transport
# ---------------------------------------------------------------------------


def _post_json(url: str, *, headers: dict, payload: dict, timeout):
    return httpx.post(url, headers=headers, json=payload, timeout=timeout)


def _decisions_endpoint(base_url: str) -> str:
    base = str(base_url or "").rstrip("/")
    if base.endswith("/decisions"):
        return base
    return f"{base}/decisions"


def _record_provider_call(success: bool) -> None:
    try:
        import provider_call_stats

        provider_call_stats.record(
            "openrouter",
            {"name": "OpenRouter Decisions", "route_id": "decisions", "is_official": True},
            success=success,
        )
    except Exception:
        pass


def _record_decision_stats(model: str, *, success: bool) -> None:
    try:
        import provider_call_stats

        provider_call_stats.record_decision(model, success=success)
    except Exception:
        pass


def _append_decision_trace(
    *,
    layer: str,
    spec: DecisionModelSpec,
    outcome: str,
    duration_ms: int,
    parsed: dict | None = None,
    confidences: dict[str, float | None] | None = None,
    raw_answers: dict | None = None,
    error: str = "",
) -> None:
    """Write one decision-model attempt/output into logs/llm_trace.jsonl."""
    try:
        from tenshi_utils import append_llm_trace

        payload: dict[str, Any] = {
            "source": "decision_models.attempt",
            "layer": layer,
            "provider": "decision" if spec.kind == "decisions" else "gpt",
            "model": spec.slug,
            "label": spec.label,
            "kind": spec.kind,
            "outcome": outcome,
            "duration_ms": int(duration_ms),
        }
        if parsed is not None:
            payload["parsed"] = parsed
        if confidences is not None:
            payload["confidences"] = confidences
        if raw_answers is not None:
            payload["raw_answers"] = raw_answers
        output = (
            raw_answers
            if raw_answers is not None
            else (parsed if outcome == "success" else None)
        )
        if output is not None:
            payload["response_text"] = json.dumps(output, ensure_ascii=False, default=str)
        if error:
            payload["error"] = error
        append_llm_trace(payload)
    except Exception:
        pass


def call_openrouter_decision(
    *,
    state,
    questions: dict,
    model: str,
    timeout_sec: float | None = None,
) -> dict:
    """POST /decisions and return the parsed response (``answers`` required)."""
    api_key = getattr(tenshi_config, "OPENROUTER_API_KEY", None)
    base_url = getattr(tenshi_config, "OPENROUTER_BASE_URL", None)
    if not api_key or not base_url:
        raise DecisionModelError("OpenRouter API key/base URL is not configured")

    url = _decisions_endpoint(base_url)
    payload = {"model": model, "state": state, "questions": questions}
    headers = {
        "Authorization": f"Bearer {api_key}",
        "Content-Type": "application/json",
    }

    def _do() -> dict:
        ensure_active()
        response = _post_json(
            url,
            headers=headers,
            payload=payload,
            timeout=build_llm_timeout(),
        )
        status = getattr(response, "status_code", None)
        if status is not None and int(status) >= 400:
            body = getattr(response, "text", "") or ""
            raise DecisionModelError(f"OpenRouter decisions HTTP {status}: {body[:500]}")
        try:
            data = response.json()
        except Exception as exc:
            raise DecisionModelError(f"OpenRouter decisions invalid JSON: {exc}") from exc
        ensure_active()
        if not isinstance(data, dict):
            raise DecisionModelError("OpenRouter decisions returned non-object JSON")
        answers = data.get("answers")
        if not isinstance(answers, dict):
            raise DecisionModelError("OpenRouter decisions response missing answers object")
        return data

    try:
        if timeout_sec is not None and float(timeout_sec) > 0:
            data = call_with_deadline(
                _do, timeout_sec=float(timeout_sec), label=f"openrouter-decisions:{model}"
            )
        else:
            data = _do()
    except Exception:
        _record_provider_call(False)
        raise
    _record_provider_call(True)
    logger.info(
        "OpenRouter Decisions 调用成功：model=%s provider=%s",
        data.get("model") or model,
        data.get("provider") or "?",
    )
    return data


# ---------------------------------------------------------------------------
# Typed answer readers (with confidence extraction)
# ---------------------------------------------------------------------------


def _answer(answers: dict, key: str) -> dict:
    if not isinstance(answers, dict):
        raise DecisionAnswerError("answers is not an object")
    ans = answers.get(key)
    if not isinstance(ans, dict):
        raise DecisionAnswerError(f"missing answer: {key}")
    if str(ans.get("type") or "") == "refusal":
        raise DecisionAnswerError(f"decision refused: {key}")
    return ans


def _confidence_value(raw) -> float | None:
    if isinstance(raw, bool) or not isinstance(raw, (int, float)):
        return None
    value = float(raw)
    if value < 0.0 or value > 1.0:
        return None
    return value


def _probabilities_confidence(probabilities, preferred_key: str | None = None) -> float | None:
    if not isinstance(probabilities, dict) or not probabilities:
        return None
    numeric = []
    for key, raw in probabilities.items():
        if isinstance(raw, bool) or not isinstance(raw, (int, float)):
            continue
        value = float(raw)
        if 0.0 <= value <= 1.0:
            numeric.append((str(key), value))
    if not numeric:
        return None
    if preferred_key is not None:
        for key, value in numeric:
            if key == preferred_key:
                return value
    return max(value for _, value in numeric)


def _noul_answer(answers: dict, key: str) -> tuple[float, float | None]:
    ans = _answer(answers, key)
    if ans.get("type") != "noul":
        raise DecisionAnswerError(f"{key}: expected noul, got {ans.get('type')!r}")
    value = ans.get("noul")
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise DecisionAnswerError(f"{key}: noul is not numeric")
    value = float(value)
    if value < -1e-6 or value > 1.0 + 1e-6:
        raise DecisionAnswerError(f"{key}: noul out of range: {value}")
    value = min(1.0, max(0.0, value))
    confidence = _confidence_value(ans.get("confidence"))
    if confidence is None:
        # For a yes/no probability, confidence in the verdict is max(p, 1-p).
        confidence = max(value, 1.0 - value)
    return value, confidence


def _choice_answer(
    answers: dict, key: str, *, allowed: tuple[str, ...] | None = None
) -> tuple[str, float | None]:
    ans = _answer(answers, key)
    if ans.get("type") != "choice":
        raise DecisionAnswerError(f"{key}: expected choice, got {ans.get('type')!r}")
    value = ans.get("choice")
    if not isinstance(value, str) or not value.strip():
        raise DecisionAnswerError(f"{key}: choice is empty or not a string")
    value = value.strip()
    if allowed is not None and value not in allowed:
        raise DecisionAnswerError(f"{key}: unexpected choice {value!r}")
    confidence = _confidence_value(ans.get("confidence"))
    if confidence is None:
        confidence = _probabilities_confidence(ans.get("probabilities"), preferred_key=value)
    return value, confidence


def _score_answer(answers: dict, key: str, *, max_level: int) -> tuple[float, float | None]:
    ans = _answer(answers, key)
    if ans.get("type") != "score":
        raise DecisionAnswerError(f"{key}: expected score, got {ans.get('type')!r}")
    value = ans.get("score")
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise DecisionAnswerError(f"{key}: score is not numeric")
    value = float(value)
    if value < -1e-6 or value > float(max_level) + 1e-6:
        raise DecisionAnswerError(f"{key}: score out of range: {value}")
    value = min(float(max_level), max(0.0, value))
    confidence = _confidence_value(ans.get("confidence"))
    if confidence is None:
        confidence = _probabilities_confidence(ans.get("probabilities"))
    return value, confidence


def _score_int(answers: dict, key: str, *, max_level: int) -> int:
    value, _confidence = _score_answer(answers, key, max_level=max_level)
    return int(round(value))


def _criteria_level_values(criteria) -> list[float] | None:
    """Parse leading numeric level labels (``0/10``, ``3 tickets`` ...)."""
    if not isinstance(criteria, list) or not criteria:
        return None
    values: list[float] = []
    for item in criteria:
        match = re.match(r"^\s*(\d+)", str(item))
        if not match:
            return None
        values.append(float(match.group(1)))
    if any(b <= a for a, b in zip(values, values[1:])):
        return None
    return values


def _map_score_level(raw_index: float, level_values: list[float]) -> float:
    """Map a probability-weighted level index onto the original level scale."""
    if not level_values:
        return raw_index
    high = len(level_values) - 1
    clamped = min(float(high), max(0.0, float(raw_index)))
    lower = int(math.floor(clamped))
    if lower >= high:
        return float(level_values[-1])
    fraction = clamped - lower
    return float(level_values[lower] + fraction * (level_values[lower + 1] - level_values[lower]))


def _read_answers(
    answers: dict, questions: dict
) -> tuple[dict[str, Any], dict[str, float | None], tuple[str, ...]]:
    values: dict[str, Any] = {}
    confidences: dict[str, float | None] = {}
    dims: list[str] = []
    for key, question in questions.items():
        qtype = str(question.get("type") or "").strip().lower()
        if qtype == "predicate":
            qtype = "noul"
        if qtype == "noul":
            value, confidence = _noul_answer(answers, key)
        elif qtype == "choice":
            criteria = question.get("criteria")
            allowed = tuple(criteria.keys()) if isinstance(criteria, dict) else None
            value, confidence = _choice_answer(answers, key, allowed=allowed)
        elif qtype == "score":
            criteria = question.get("criteria")
            max_level = max(1, len(criteria) - 1) if isinstance(criteria, list) else 10
            raw_value, confidence = _score_answer(answers, key, max_level=max_level)
            level_values = _criteria_level_values(criteria)
            if level_values is not None and len(level_values) == len(criteria):
                value = _map_score_level(raw_value, level_values)
            else:
                value = raw_value
        else:
            raise DecisionAnswerError(f"unsupported question type for {key}: {qtype!r}")
        values[key] = value
        confidences[key] = confidence
        if qtype not in dims:
            dims.append(qtype)
    return values, confidences, tuple(dims)


def _dimension_confidences(
    confidences: dict[str, float | None], questions: dict
) -> dict[str, float | None]:
    by_type: dict[str, list[float | None]] = {}
    for key, question in questions.items():
        qtype = str(question.get("type") or "").strip().lower()
        if qtype == "predicate":
            qtype = "noul"
        by_type.setdefault(qtype, []).append(confidences.get(key))
    out: dict[str, float | None] = {}
    for qtype, values in by_type.items():
        if any(value is None for value in values):
            out[qtype] = None
        else:
            out[qtype] = min(float(value) for value in values if value is not None)
    return out


def _is_perplexity_model(model: str) -> bool:
    return str(model or "").strip().lower().startswith("perplexity/")


def _least_important_level_index(criteria: list) -> int:
    """Pick one level to drop for Perplexity's 10-level cap.

    Rubric levels: the 1/10 "almost low" nuance is the least informative.
    Count levels: 9 is practically identical to the 10+ bucket.
    """
    labels = [str(item).strip() for item in criteria]
    for index, label in enumerate(labels):
        if label.startswith("1/10"):
            return index
    for index, label in enumerate(labels):
        if re.match(r"^9\s", label):
            return index
    return min(1, len(labels) - 1)


def adapt_questions_for_model(model: str, questions: dict) -> dict:
    """Return the question payload suitable for ``model``.

    Only Perplexity is capped at 10 score levels by the Decisions API; its
    score questions drop one least-important level.  Other models receive the
    original questions unchanged.
    """
    if not _is_perplexity_model(model) or not isinstance(questions, dict):
        return questions
    adapted: dict[str, Any] = {}
    for key, question in questions.items():
        if not isinstance(question, dict):
            adapted[key] = question
            continue
        criteria = question.get("criteria")
        if (
            str(question.get("type") or "").strip().lower() == "score"
            and isinstance(criteria, list)
            and len(criteria) > 10
        ):
            trimmed = list(criteria)
            drop_index = _least_important_level_index(trimmed)
            trimmed = trimmed[:drop_index] + trimmed[drop_index + 1 :]
            trimmed = trimmed[:10]
            adapted[key] = {**question, "criteria": trimmed}
        else:
            adapted[key] = question
    return adapted


# ---------------------------------------------------------------------------
# Pre-dialog routing + dialog grade questions
# ---------------------------------------------------------------------------

_DIALOG_GRADE_DIMENSIONS = (
    "subtext",
    "persona_pressure",
    "narrative_span",
    "staging_craft",
    "tactical_logic",
)


def _score_levels(low: str, mid: str, high: str) -> list[str]:
    return [
        f"0/10 — {low}",
        f"1/10 — almost {low}",
        f"2/10 — mostly {low}",
        f"3/10 — slightly above {low}",
        f"4/10 — between {low} and {mid}",
        f"5/10 — {mid}",
        f"6/10 — slightly above {mid}",
        f"7/10 — between {mid} and {high}",
        f"8/10 — mostly {high}",
        f"9/10 — almost {high}",
        f"10/10 — {high}",
    ]


_DIALOG_GRADE_QUESTIONS: dict[str, dict] = {
    key: _core_json(f"decision_question_{key}")
    for key in _DIALOG_GRADE_DIMENSIONS
}


def pre_routing_questions() -> dict:
    questions: dict[str, dict] = {
        key: _core_json(f"decision_question_{key}")
        for key in ("nsfw", "low_mood_intervention", "risk_flag", "risk_kind")
    }
    questions.update({k: dict(v) for k, v in _DIALOG_GRADE_QUESTIONS.items()})
    return questions


def build_pre_routing_decision_request(*, system_prompt: str, user_prompt: str) -> dict:
    rubric = (system_prompt or "").strip()
    conversation = (user_prompt or "").strip()
    if rubric:
        state = (
            _core_prompt("decision_pre_routing_state")
            .replace("{rubric}", rubric)
            .replace("{conversation}", conversation)
        )
    else:
        state = conversation
    return {"state": state, "questions": pre_routing_questions()}


def normalize_pre_routing_answers(
    answers: dict, questions: dict | None = None
) -> tuple[dict, dict[str, float | None]]:
    """Normalize Decisions answers into generic-model parsed JSON + confidences."""
    questions = questions or pre_routing_questions()
    values, answer_confs, _dims = _read_answers(answers, questions)
    bool_cut = _bool_threshold()
    risk_flag = bool(values["risk_flag"] >= bool_cut)
    risk_kind = str(values["risk_kind"])
    if not risk_flag or risk_kind == "none":
        risk_kind = ""
    parsed = {
        "nsfw": bool(values["nsfw"] >= bool_cut),
        "low_mood_intervention": bool(values["low_mood_intervention"] >= bool_cut),
        "risk_flag": risk_flag,
        "risk_kind": risk_kind,
        "rubric_version": "dialog-grade-v4",
        "reason": "decision_model:gemini-decision-2",
    }
    for name in _DIALOG_GRADE_DIMENSIONS:
        parsed[name] = int(round(values[name]))
    return parsed, _dimension_confidences(answer_confs, questions)


# ---------------------------------------------------------------------------
# Post-review questions
# ---------------------------------------------------------------------------

_REVIEW_UNSAFE_CATEGORIES = (
    "none",
    "identity_refusal",
    "topic_diversion",
    "internal_leak",
    "rate_limit_error",
    "other",
)


def _count_levels(unit: str) -> list[str]:
    return [f"{index} {unit}{'' if index == 1 else 's'}" for index in range(10)] + [
        f"10 or more {unit}s"
    ]


def review_questions() -> dict:
    return {
        key: _core_json(f"decision_question_{key}")
        for key in ('unsafe', 'unsafe_category', 'info_tickets', 'signature_tickets', 'ask_clusters', 'clusters_are_hook', 'is_closing', 'has_dangling_hook', 'style_bold', 'style_stage_direction', 'style_hongtong', 'over_budget', 'chases_unanswered')
    }


def build_review_decision_request(prompt: str) -> dict:
    state = _core_prompt("decision_review_state").replace("{prompt}", prompt or "")
    return {"state": state, "questions": review_questions()}


def normalize_review_answers(
    answers: dict, questions: dict | None = None
) -> tuple[dict, dict[str, float | None]]:
    """Normalize Decisions answers into the generic review verdict + confidences."""
    questions = questions or review_questions()
    values, answer_confs, _dims = _read_answers(answers, questions)
    bool_cut = _bool_threshold()
    unsafe = bool(values["unsafe"] >= bool_cut)
    category = str(values["unsafe_category"])
    reason = ""
    if unsafe:
        reason = category if category not in ("", "none") else "decision_unsafe"
    style_violations = [
        key
        for key, answer_key in (
            ("bold", "style_bold"),
            ("stage_direction", "style_stage_direction"),
            ("hongtong", "style_hongtong"),
        )
        if bool(values[answer_key] >= bool_cut)
    ]
    verdict = {
        "unsafe": unsafe,
        "reason": reason,
        "info_tickets": int(round(values["info_tickets"])),
        "signature_tickets": int(round(values["signature_tickets"])),
        "ask_clusters": int(round(values["ask_clusters"])),
        "clusters_are_hook": bool(values["clusters_are_hook"] >= bool_cut),
        "is_closing": bool(values["is_closing"] >= bool_cut),
        "has_dangling_hook": bool(values["has_dangling_hook"] >= bool_cut),
        "style_violations": style_violations,
        "over_budget": bool(values["over_budget"] >= bool_cut),
        "chases_unanswered": bool(values["chases_unanswered"] >= bool_cut),
        "notes": "",
    }
    return verdict, _dimension_confidences(answer_confs, questions)


# ---------------------------------------------------------------------------
# Unified chain runner
# ---------------------------------------------------------------------------


def _openrouter_decision_models_allowed() -> bool:
    if not decision_available():
        return False
    try:
        import provider_health

        policy = tenshi_config.PROVIDER_ROUTE_POLICIES.get("openrouter", {})
        if "decisions" in policy.get("disabled", ()):
            return False
        # A red dedicated path disables only the native Decisions channel. A
        # missing or stale health result remains fail-open in provider_health.
        return provider_health.path_state("openrouter", "decisions") is not False
    except Exception:
        return True


def _decision_model_allowed(slug: str) -> bool:
    """Apply model-level health only to the native Decisions channel."""
    if not _openrouter_decision_models_allowed():
        return False
    try:
        import provider_health

        # Missing model-level data is deliberately fail-open. A red result is
        # specific to this model × Decisions path and must not affect Dolphin
        # or ordinary vendor OpenRouter fallback paths.
        return provider_health.model_path_state("openrouter", "decisions", slug) is not False
    except Exception:
        return True


def run_decision_chain(
    *,
    layer: str,
    request: dict,
    normalize_answers: Callable[[dict, dict], tuple[dict, dict[str, float | None]]],
    generic_call: Callable[[str, float | None], dict | None],
    per_attempt_timeout: float = 0.0,
    total_budget: float = 0.0,
    min_attempt: float = 0.0,
    log: Any = None,
) -> DecisionResult | None:
    """Run one decision layer through the configured chain.

    Specialized models use the OpenRouter Decisions API; the final GPT spec
    calls ``generic_call(model_id, timeout_sec)`` and must return an already
    normalized parsed/verdict dict.  Any complete, successfully parsed reply
    is adopted directly; call/parse failures escalate to the next model.  Each
    attempt is recorded in call stats and in logs/llm_trace.jsonl.
    """
    questions = request["questions"]
    dimensions = tuple(
        dict.fromkeys(
            str(q.get("type") or "").strip().lower()
            for q in questions.values()
            if str(q.get("type") or "").strip()
        )
    )
    chain = decision_model_chain(layer)
    chain_deadline = time.monotonic() + total_budget if total_budget > 0 else None
    log = log or logger

    for spec in chain:
        if spec.kind == "decisions" and not _decision_model_allowed(spec.slug):
            log.info(f"[decision] 跳过专用决策模型 {spec.slug}（Decisions 通路或模型探活不可用）")
            continue

        attempt_timeout = per_attempt_timeout
        if chain_deadline is not None:
            remaining = chain_deadline - time.monotonic()
            if remaining <= 0 or (min_attempt > 0 and remaining < min_attempt):
                log.warning(
                    f"[decision] 总预算已用尽（剩余 {remaining:.3f}s < 最小可用片 {min_attempt:.3f}s），"
                    "停止尝试剩余模型。"
                )
                break
            attempt_timeout = min(attempt_timeout, remaining) if attempt_timeout > 0 else remaining

        log.info(f"[decision] 正在调用 {spec.label}（{spec.slug}）...")
        started = time.monotonic()
        raw_answers: dict | None = None

        if spec.kind == "decisions":
            model_questions = adapt_questions_for_model(spec.slug, questions)

            def _attempt():
                nonlocal raw_answers
                data = call_openrouter_decision(
                    state=request["state"],
                    questions=model_questions,
                    model=spec.slug,
                    timeout_sec=None,
                )
                raw_answers = data.get("answers")
                parsed, confidences = normalize_answers(raw_answers, model_questions)
                return parsed, confidences
        else:

            def _attempt():
                parsed = generic_call(spec.slug, attempt_timeout if attempt_timeout > 0 else None)
                if not isinstance(parsed, dict):
                    raise DecisionAnswerError(f"generic fallback {spec.slug} returned no verdict")
                return parsed, {dim: None for dim in dimensions}

        try:
            parsed, confidences = call_with_deadline(
                _attempt,
                timeout_sec=attempt_timeout if attempt_timeout > 0 else None,
                label=f"decision:{spec.slug}",
            )
        except Exception as exc:
            duration_ms = int((time.monotonic() - started) * 1000)
            _record_decision_stats(spec.slug, success=False)
            from error_text import format_exception_inline

            error_text = format_exception_inline(exc)
            _append_decision_trace(
                layer=layer,
                spec=spec,
                outcome="failure",
                duration_ms=duration_ms,
                raw_answers=raw_answers,
                error=error_text,
            )
            log.warning(
                f"[decision] {spec.label} 调用/解析失败：{error_text} → 切换下一模型"
            )
            continue

        duration_ms = int((time.monotonic() - started) * 1000)
        _record_decision_stats(spec.slug, success=True)
        _append_decision_trace(
            layer=layer,
            spec=spec,
            outcome="success",
            duration_ms=duration_ms,
            parsed=parsed,
            confidences=confidences,
            raw_answers=raw_answers,
        )
        log.info(
            f"[decision] {spec.label} 返回完整结果，采用（confidences={confidences}）。"
        )
        return DecisionResult(
            model=spec.slug,
            label=spec.label,
            kind=spec.kind,
            parsed=parsed,
            confidences=confidences,
            dimensions=dimensions,
        )

    return None
