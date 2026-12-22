# SPDX-License-Identifier: AGPL-3.0-only


































from __future__ import annotations

from _rp_cancellation import ensure_active

import threading

import tenshi_config
from error_text import format_exception_inline
from llm_compat import chat_completion, normalize_tool_calls as _normalize_tool_calls, openai_message_content
from tenshi_utils import append_llm_trace, setup_logger

logger = setup_logger("TenshiGlmModules", tenshi_config.DEBUG_LOG_PATH)

GLM_API_KEY = tenshi_config.GLM_API_KEY



GLM_THINKING = {"type": "enabled"}

GLM_REASONING_EFFORT = "high"

GLM_REASONING_EFFORT_AGENT = "max"



_CLIENTS: dict[tuple[str, str], object] = {}
_CLIENTS_LOCK = threading.Lock()


def _zhipu_client_class():
    """惰性导入 `zai.ZhipuAiClient`；未安装时抛带安装指引的 ImportError。"""
    try:
        from zai import ZhipuAiClient
    except Exception as exc:
        raise ImportError(
            "GLM provider 需要官方 zai-sdk（pip install zai-sdk）；"
            f"当前环境导入失败：{type(exc).__name__}: {exc}"
        ) from exc
    return ZhipuAiClient


def build_glm_client(api_key: str, base_url: str | None = None):
    """构造（或复用）zai 客户端：关闭内置重试、按 SDK 自己的 http 模块设超时。"""
    import sdk_compat

    import zai

    client_class = _zhipu_client_class()
    resolved_base = (base_url or tenshi_config.GLM_BASE_URL or "").rstrip("/") or None
    cache_key = (str(api_key or ""), str(resolved_base or ""))
    with _CLIENTS_LOCK:
        cached = _CLIENTS.get(cache_key)
        if cached is not None:
            return cached
        client = client_class(
            api_key=api_key,
            base_url=resolved_base,
            max_retries=int(getattr(tenshi_config, "LLM_CLIENT_MAX_RETRIES", 0) or 0),
            timeout=sdk_compat.build_sdk_timeout(
                zai,
                connect=float(tenshi_config.LLM_CLIENT_CONNECT_TIMEOUT_SEC),
                read=float(tenshi_config.LLM_CLIENT_READ_TIMEOUT_SEC),
            ),
        )
        _CLIENTS[cache_key] = client
        return client


def reset_client_cache() -> None:
    """测试 / 轮次重置用：丢掉缓存客户端。"""
    with _CLIENTS_LOCK:
        _CLIENTS.clear()


def _client_for_path(llm_path=None):
    """按通路取客户端；未给通路时用官方 key + 官方 base_url。"""
    if isinstance(llm_path, dict):
        api_key = llm_path.get("api_key") or GLM_API_KEY
        base_url = llm_path.get("base_url") or tenshi_config.GLM_BASE_URL
        return build_glm_client(api_key, base_url), llm_path
    path = {
        "name": "Official",
        "api_key": GLM_API_KEY,
        "base_url": tenshi_config.GLM_BASE_URL,
    }
    return build_glm_client(GLM_API_KEY, tenshi_config.GLM_BASE_URL), path


def _normalize_model_name_for_path(
    model_name: str, *, base_url: str | None = None, path: dict | None = None
) -> str:
    """剥掉链路别名后缀（例如 `glm-5.3#tail`），并按通路的供应商模型名路由表改写。

    与 `deepseek_modules._normalize_model_name_for_path` 同口径；``base_url`` 保留以
    与其它 provider 的调用形状一致。
    """
    m = (model_name or "").strip()
    if "#" in m:
        m = m.split("#", 1)[0].strip()
    if isinstance(path, dict) and not path.get("native_model_ids"):
        route = str(path.get("model_route") or "").strip().lower()
        if not route and (path.get("openrouter") or path.get("name") == "OpenRouter"):
            route = "openrouter"
        if route:
            mapped = tenshi_config.provider_model_name(route, m)
            if mapped:
                return mapped
    return m


def get_reasoning_content(message) -> str:
    """取思考正文（zai 返回对象的 `reasoning_content`）。"""
    if message is None:
        return ""
    if isinstance(message, dict):
        return str(message.get("reasoning_content") or "").strip()
    return str(getattr(message, "reasoning_content", None) or "").strip()


def _to_glm_messages(system_prompt, messages):
    """把内部 messages 转成 zai `chat.completions.create(messages=...)` 接受的形状。

    与 `deepseek_modules._to_openai_messages` 同口径（OpenAI 风格 role/content +
    assistant.tool_calls + role=tool），因为 GLM 的对话协议本就是 OpenAI 兼容的。
    """
    out = []
    if system_prompt:
        out.append({"role": "system", "content": system_prompt})
    for msg in messages or []:
        if not isinstance(msg, dict):
            continue
        role = msg.get("role")
        content = openai_message_content(role, msg.get("content", ""))
        if role == "tool":
            out.append(
                {
                    "role": "tool",
                    "tool_call_id": msg.get("tool_call_id"),
                    "content": content,
                }
            )
            continue
        if role == "assistant":
            out.append(assistant_message_dict(msg))
            continue
        out.append({"role": role, "content": content})
    return out


def assistant_message_dict(choice_msg) -> dict:
    """把 zai 的 assistant 消息规范化为普通 dict（可直接回灌进下一轮 messages）。

    `tool_calls` 走 `llm_compat.normalize_tool_calls` 统一收口：缺 id 会补一个稳定 id、
    缺 name 才丢弃（2026-09-13 事故的教训，见 `llm_tool_text.repair_native_tool_calls`）。
    """
    if isinstance(choice_msg, dict):
        out = dict(choice_msg)
        out.setdefault("role", "assistant")
        if out.get("tool_calls"):
            out["tool_calls"] = _normalize_tool_calls(out["tool_calls"])
        return out

    d = {"role": "assistant", "content": getattr(choice_msg, "content", None) or ""}
    rc = get_reasoning_content(choice_msg)
    if rc:
        d["reasoning_content"] = rc
    raw_tc = getattr(choice_msg, "tool_calls", None)
    if raw_tc:
        d["tool_calls"] = _normalize_tool_calls(raw_tc)
    return d


def _thinking_kwargs(*, tools=None, agent_complex: bool = False) -> dict:
    """公共思考参数：thinking 恒开启，强度按场景取（可用环境变量覆盖）。"""
    kw = {
        "thinking": dict(GLM_THINKING),
        "reasoning_effort": (
            getattr(tenshi_config, "GLM_REASONING_EFFORT_AGENT", GLM_REASONING_EFFORT_AGENT)
            if agent_complex
            else getattr(tenshi_config, "GLM_REASONING_EFFORT", GLM_REASONING_EFFORT)
        ),
    }
    if tools is not None:
        kw["tools"] = tools
        kw["tool_choice"] = "auto"
    return kw


def _glm_text_usable(result) -> bool:
    text = result[0] if isinstance(result, (tuple, list)) and result else result
    return bool((text or "").strip())


def _call_glm_once(
    model_name, system_prompt, messages, llm_path, *, agent_complex: bool = False
):
    client, _ = _client_for_path(llm_path)
    try:
        ensure_active()
        completion = chat_completion(
            client.chat.completions.create,
            model=_normalize_model_name_for_path(model_name, path=llm_path),
            messages=_to_glm_messages(system_prompt, messages),
            **_thinking_kwargs(agent_complex=agent_complex),
        )
        msg = completion.choices[0].message
        return (getattr(msg, "content", None) or "").strip(), get_reasoning_content(msg)
    except Exception as e:
        logger.error(f"GLM API 调用失败：{format_exception_inline(e)}")
        raise


def call_glm(
    model_name,
    system_prompt,
    messages,
    llm_path=None,
    *,
    agent_complex: bool = False,
):
    """纯文本调用（不带 tools）。

    返回 `(content_text, reasoning_text)`；未显式传 llm_path 时按控制台通路顺序轮换。
    """
    if llm_path is not None:
        return _call_glm_once(
            model_name, system_prompt, messages, llm_path, agent_complex=agent_complex
        )
    from llm_routing import call_with_path_rotation

    return call_with_path_rotation(
        "glm",
        model_name,
        lambda path: _call_glm_once(
            model_name, system_prompt, messages, path, agent_complex=agent_complex
        ),
        usable=_glm_text_usable,
        log=logger,
        fallback_path={
            "name": "Official",
            "api_key": GLM_API_KEY,
            "base_url": tenshi_config.GLM_BASE_URL,
            "is_official": True,
        },
    )


def _glm_tools_usable(result) -> bool:
    if not isinstance(result, (tuple, list)) or not result:
        return False
    text = result[0] if len(result) > 0 else ""
    tool_calls = result[1] if len(result) > 1 else None
    return bool((text or "").strip() or tool_calls)


def _call_glm_with_tools_once(
    model_name,
    system_prompt,
    messages,
    tools,
    llm_path,
    stream_callback=None,
    on_stream_token=None,
    *,
    agent_complex: bool = False,
):
    client, _ = _client_for_path(llm_path)
    try:
        kwargs = {
            "model": _normalize_model_name_for_path(model_name, path=llm_path),
            "messages": _to_glm_messages(system_prompt, messages),
            **_thinking_kwargs(tools=tools or [], agent_complex=agent_complex),
        }
        def on_text(text):
            for callback in (stream_callback, on_stream_token):
                if callable(callback):
                    ensure_active()
                    callback(text)

        completion = chat_completion(client.chat.completions.create, on_text=on_text, **kwargs)
        choice_msg = completion.choices[0].message
        raw_tool_calls = getattr(choice_msg, "tool_calls", None)
        tool_calls = _normalize_tool_calls(raw_tool_calls) if raw_tool_calls else []
        return getattr(choice_msg, "content", None) or "", tool_calls, assistant_message_dict(choice_msg)
    except Exception as e:
        logger.error(f"GLM 工具调用 API 失败：{format_exception_inline(e)}")
        raise


def call_glm_with_tools(
    model_name,
    system_prompt,
    messages,
    tools,
    llm_path=None,
    stream_callback=None,
    on_stream_token=None,
    *,
    agent_complex: bool = False,
):
    """带 tools 的调用（主对话工具循环用）。

    返回 `(content_text, tool_calls, assistant_msg_dict)`；未显式传 llm_path 时按控制台通路顺序轮换。
    """
    if llm_path is not None:
        return _call_glm_with_tools_once(
            model_name,
            system_prompt,
            messages,
            tools,
            llm_path,
            stream_callback=stream_callback,
            on_stream_token=on_stream_token,
            agent_complex=agent_complex,
        )
    from llm_routing import call_with_path_rotation

    return call_with_path_rotation(
        "glm",
        model_name,
        lambda path: _call_glm_with_tools_once(
            model_name,
            system_prompt,
            messages,
            tools,
            path,
            stream_callback=stream_callback,
            on_stream_token=on_stream_token,
            agent_complex=agent_complex,
        ),
        usable=_glm_tools_usable,
        log=logger,
        fallback_path={
            "name": "Official",
            "api_key": GLM_API_KEY,
            "base_url": tenshi_config.GLM_BASE_URL,
            "is_official": True,
        },
    )


def _call_glm_generate_json_once(
    model_name,
    prompt,
    *,
    system_prompt=None,
    llm_path=None,
    agent_complex: bool = False,
) -> str:
    client, _ = _client_for_path(llm_path)
    messages = []
    if system_prompt:
        messages.append({"role": "system", "content": system_prompt})
    messages.append({"role": "user", "content": prompt})
    ensure_active()
    completion = chat_completion(
        client.chat.completions.create,
        model=_normalize_model_name_for_path(model_name, path=llm_path),
        messages=messages,
        response_format={"type": "json_object"},
        **_thinking_kwargs(agent_complex=agent_complex),
    )
    return (completion.choices[0].message.content or "").strip()


def glm_generate_json(
    model_name,
    prompt,
    *,
    system_prompt=None,
    llm_path=None,
    agent_complex: bool = False,
) -> str:
    """结构化输出（`response_format={"type": "json_object"}`）单轮调用；未传 llm_path 时按通路顺序轮换。"""
    if llm_path is not None:
        return _call_glm_generate_json_once(
            model_name,
            prompt,
            system_prompt=system_prompt,
            llm_path=llm_path,
            agent_complex=agent_complex,
        )
    from llm_routing import call_with_path_rotation

    return call_with_path_rotation(
        "glm",
        model_name,
        lambda path: _call_glm_generate_json_once(
            model_name,
            prompt,
            system_prompt=system_prompt,
            llm_path=path,
            agent_complex=agent_complex,
        ),
        usable=lambda result: bool((result or "").strip()),
        log=logger,
        fallback_path={
            "name": "Official",
            "api_key": GLM_API_KEY,
            "base_url": tenshi_config.GLM_BASE_URL,
            "is_official": True,
        },
    )


def trace_glm(source: str, model_name: str, **fields) -> None:
    """把一次 GLM 调用写进 llm_trace（失败不影响主流程）。"""
    append_llm_trace({"source": source, "provider": "glm", "model": model_name, **fields})
