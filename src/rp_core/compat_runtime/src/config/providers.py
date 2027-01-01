# SPDX-License-Identifier: AGPL-3.0-only


from __future__ import annotations

import os
import json
from dataclasses import dataclass

from config.env_boot import PROJECT_ROOT

__all__ = [
    "GEMINI_API_KEY",
    "CLAUDE_API_KEY",
    "GROK_API_KEY",
    "DEEPSEEK_API_KEY",
    "FIREWORKS_API_KEY",
    "GPT_API_KEY",
    "GLM_API_KEY",
    "QWEN_API_KEY",
    "OPENROUTER_API_KEY",
    "MAGMAROUTER_API_KEY",
    "GEMINI_RAPIDAPI_BASE_URL",
    "GEMINI_RAPIDAPI_API_KEY",
    "GEMINI_RAPIDAPI",
    "GEMINI_MUMU_BASE_URL",
    "GEMINI_MUMU_API_KEY",
    "GEMINI_MUMU",
    "DEEPSEEK_MUMU_BASE_URL",
    "DEEPSEEK_MUMU_API_KEY",
    "DEEPSEEK_MUMU",
    "DEEPSEEK_RAPIDAPI_BASE_URL",
    "DEEPSEEK_RAPIDAPI_API_KEY",
    "DEEPSEEK_RAPIDAPI",
    "GROK_BASE_URL",
    "MAGMAROUTER_BASE_URL",
    "OPENROUTER_BASE_URL",
    "DEEPSEEK_BASE_URL",
    "QWEN_BASE_URL",
    "GPT_BASE_URL",
    "GLM_BASE_URL",
    "FIREWORKS_BASE_URL",
    "FIREWORKS_DEEPSEEK_V4_PRO_MODEL",
    "FIREWORKS_DEEPSEEK_V4_FLASH_MODEL",
    "CLAUDE_OFFICIAL_BASE_URL",
    "GEMINI_OFFICIAL_BASE_URL",
    "CLAUDE_PROXIES",
    "GEMINI_CODEYU_BASE_URL",
    "GEMINI_CODEYU_API_KEY",
    "GEMINI_CODEYU",
    "GEMINI_OPENROUTER",
    "GEMINI_PROXIES",
    "GPT_PROXIES",
    "GROK_CODEYU_BASE_URL",
    "GROK_CODEYU_API_KEY",
    "GROK_CODEYU",
    "GROK_PROXIES",
    "DEEPSEEK_PROXIES",
    "ProviderPathPolicy",
    "PROVIDER_PATH_POLICIES",
    "PROVIDER_PROXIES",
    "PROVIDER_PATH_ORDER",
    "PROVIDER_ROUTE_CATALOG",
    "PROVIDER_ROUTE_POLICIES",
    "OPENROUTER_DISABLED_PROVIDERS",
    "PROXY_ENV_SPECS",
    "proxy_config_warnings",
]


def _env(*names: str, default: str | None = None) -> str | None:
    """按顺序取第一个非空环境变量(自动 strip);全部为空时返回 default。"""
    for name in names:
        value = os.getenv(name)
        if value is not None and value.strip():
            return value.strip()
    return default


CLAUDE_OFFICIAL_BASE_URL = _env(
    "CLAUDE_OFFICIAL_BASE_URL", "CLAUDE_BASE_URL", default="https://api.anthropic.com"
)
GEMINI_OFFICIAL_BASE_URL = _env(
    "GEMINI_OFFICIAL_BASE_URL",
    "GEMINI_BASE_URL",
    default="https://generativelanguage.googleapis.com",
)


def _ensure_openai_v1(url: str | None) -> str | None:
    """OpenAI 兼容代理的 base_url 纯字符串兜底:URL 里没有 ``/v1`` 就补上。

    OpenAI 兼容网关的端点通常挂在 ``/v1`` 下的
    (``/v1/models``、``/v1/chat/completions``)。配置里若只写了根域名,
    OpenAI SDK **不会**替你补 ``/v1``,请求会落到 ``/chat/completions`` 直接 404;
    探活拼 ``{base}/models`` 同样 404,还会被 fail-open 记成「没结论」。
    这里只看字符串(不发网络请求):已含 ``/v1`` 的原样返回,否则末尾拼 ``/v1``。

    用于 GPT / Grok 的 OpenAI 兼容代理，以及 Dragon 的 Gemini（该网关只开
    OpenAI 协议）。Claude / Gemini 走原生协议的代理通路不能套这条规则:
    协议客户端自己会带 ``/v1`` / ``/v1beta``。
    """
    if not url:
        return url
    base = url.rstrip("/")
    return base if "/v1" in base else base + "/v1"


GEMINI_API_KEY = _env("GEMINI_API_KEY")


CLAUDE_API_KEY = _env("CLAUDE_API_KEY")


GROK_API_KEY = _env("GROK_API_KEY")
GROK_BASE_URL = _env("GROK_BASE_URL", default="https://api.x.ai/v1")


DEEPSEEK_API_KEY = _env("DEEPSEEK_API_KEY")
DEEPSEEK_BASE_URL = _env("DEEPSEEK_BASE_URL", default="https://api.deepseek.com")


FIREWORKS_API_KEY = _env("FIREWORKS_API_KEY")
FIREWORKS_BASE_URL = _env("FIREWORKS_BASE_URL", default="")
FIREWORKS_DEEPSEEK_V4_PRO_MODEL = _env(
    "FIREWORKS_DEEPSEEK_V4_PRO_MODEL", default="accounts/fireworks/models/deepseek-v4-pro"
)
FIREWORKS_DEEPSEEK_V4_FLASH_MODEL = _env(
    "FIREWORKS_DEEPSEEK_V4_FLASH_MODEL", default="accounts/fireworks/models/deepseek-v4-flash"
)


GPT_API_KEY = _env("GPT_API_KEY")
GPT_BASE_URL = _env("GPT_BASE_URL", default="https://api.openai.com/v1")


GLM_API_KEY = _env("GLM_API_KEY")
GLM_BASE_URL = _env("GLM_BASE_URL", default="https://open.bigmodel.cn/api/paas/v4")


QWEN_API_KEY = _env("QWEN_API_KEY", "QWEN_KEY")
QWEN_BASE_URL = _env("QWEN_BASE_URL", default="https://maas.qianwenaiapi.com/compatible-mode/v1")


MAGMAROUTER_API_KEY = _env("MAGMAROUTER_API_KEY")
MAGMAROUTER_BASE_URL = _env("MAGMAROUTER_BASE_URL", default="https://api.magmarouter.com/v1")


OPENROUTER_API_KEY = _env("OPENROUTER_API_KEY")
OPENROUTER_BASE_URL = _env("OPENROUTER_BASE_URL", default="https://openrouter.ai/api/v1")


GEMINI_RAPIDAPI_BASE_URL = _env(
    "GEMINI_RAPIDAPI_BASE_URL", default="https://rapidapi.cc"
)
GEMINI_RAPIDAPI_API_KEY = _env("GEMINI_RAPIDAPI_API_KEY")
GEMINI_RAPIDAPI: dict | None = None
if GEMINI_RAPIDAPI_API_KEY and GEMINI_RAPIDAPI_BASE_URL:
    GEMINI_RAPIDAPI = {
        "name": "RapidAPI.cc",
        "route_id": "rapidapi",
        "api_key": GEMINI_RAPIDAPI_API_KEY,
        # Google 原生协议根地址（不带 /v1；genai SDK 会按 api_version 拼 /v1beta/models）。
        "base_url": GEMINI_RAPIDAPI_BASE_URL.rstrip("/"),
        # google-genai 1.65 默认 api_version 是 v1，而 rapidapi.cc 只开放 /v1beta。
        "api_version": "v1beta",
        # 不设 protocol="openai"：走 Google 原生 SDK，并进入音视频可用组。
        "model_route": "rapidapi",
    }


GEMINI_MUMU_BASE_URL = _env("GEMINI_MUMU_BASE_URL", default="https://api.mutoken.vip")
GEMINI_MUMU_API_KEY = _env("GEMINI_MUMU_API_KEY")
GEMINI_MUMU: dict | None = None
if GEMINI_MUMU_API_KEY and GEMINI_MUMU_BASE_URL:
    GEMINI_MUMU = {
        "name": "MUMU",
        "route_id": "mumu",
        "api_key": GEMINI_MUMU_API_KEY,
        "base_url": GEMINI_MUMU_BASE_URL,
        # Gemini 走 Google 原生协议；模型名由供应商模型名路由表改写
        # (gemini-4-carbon → gemini-4-carbon-agy 等)。
        "model_route": "mumu",
    }

DEEPSEEK_MUMU_BASE_URL = _ensure_openai_v1(
    _env("DEEPSEEK_MUMU_BASE_URL", default="https://api.mutoken.vip")
)
DEEPSEEK_MUMU_API_KEY = _env("DEEPSEEK_MUMU_API_KEY")
DEEPSEEK_MUMU: dict | None = None
if DEEPSEEK_MUMU_API_KEY and DEEPSEEK_MUMU_BASE_URL:
    DEEPSEEK_MUMU = {
        "name": "MUMU",
        "route_id": "mumu",
        "api_key": DEEPSEEK_MUMU_API_KEY,
        "base_url": DEEPSEEK_MUMU_BASE_URL,
        # DeepSeek 走 OpenAI 兼容协议；模型名由供应商模型名路由表改写
        # (deepseek-flash → deepseek-v4.1-flash)。
        "protocol": "openai",
        "model_route": "mumu",
    }


DEEPSEEK_RAPIDAPI_BASE_URL = _ensure_openai_v1(
    _env("DEEPSEEK_RAPIDAPI_BASE_URL", default="https://rapidapi.cc/v1")
)
DEEPSEEK_RAPIDAPI_API_KEY = _env("DEEPSEEK_RAPIDAPI_API_KEY")
DEEPSEEK_RAPIDAPI: dict | None = None
if DEEPSEEK_RAPIDAPI_API_KEY and DEEPSEEK_RAPIDAPI_BASE_URL:
    DEEPSEEK_RAPIDAPI = {
        "name": "RapidAPI.cc",
        "route_id": "rapidapi",
        "api_key": DEEPSEEK_RAPIDAPI_API_KEY,
        "base_url": DEEPSEEK_RAPIDAPI_BASE_URL,
        # DeepSeek 走 OpenAI 兼容协议（同网关在 Gemini 侧走 Google 原生 /v1beta）；
        # 模型名由供应商模型名路由表改写 (deepseek-flash → deepseek-v4.1-flash)。
        "protocol": "openai",
        "model_route": "rapidapi",
    }


CLAUDE_DRAGON_BASE_URL = _env("CLAUDE_DRAGON_BASE_URL", default="https://newapi.dragon3api.com")
CLAUDE_DRAGON_API_KEY = _env("CLAUDE_DRAGON_API_KEY")
CLAUDE_DRAGON: dict | None = None
if CLAUDE_DRAGON_API_KEY and CLAUDE_DRAGON_BASE_URL:
    CLAUDE_DRAGON = {
        "name": "Dragon",
        "route_id": "dragon",
        "api_key": CLAUDE_DRAGON_API_KEY,
        "base_url": CLAUDE_DRAGON_BASE_URL,
    }


_PROXY_CONFIG_WARNINGS: list[str] = []

CLAUDE_PROXIES: list[dict] = []
if CLAUDE_DRAGON is not None:
    CLAUDE_PROXIES.append(dict(CLAUDE_DRAGON))


GEMINI_CODEYU_BASE_URL = _env("GEMINI_CODEYU_BASE_URL", default="https://codeyu.shop")
GEMINI_CODEYU_API_KEY = _env("GEMINI_CODEYU_API_KEY")
GEMINI_CODEYU: dict | None = None
if GEMINI_CODEYU_BASE_URL and GEMINI_CODEYU_API_KEY:
    GEMINI_CODEYU = {
        "name": "Codeyu",
        "route_id": "codeyu",
        "api_key": GEMINI_CODEYU_API_KEY,
        "base_url": GEMINI_CODEYU_BASE_URL,
    }


GEMINI_DRAGON_BASE_URL = _env(
    "GEMINI_DRAGON_BASE_URL", default="https://newapi.dragon3api.com"
)
GEMINI_DRAGON_API_KEY = _env("GEMINI_DRAGON_API_KEY")
GEMINI_DRAGON: dict | None = None
if GEMINI_DRAGON_API_KEY and GEMINI_DRAGON_BASE_URL:
    GEMINI_DRAGON = {
        "name": "Dragon",
        "route_id": "dragon",
        "api_key": GEMINI_DRAGON_API_KEY,
        # 2026-12-31 实测 Dragon 已开放 Google 原生 /v1beta 协议（含音频 inline_data），
        # 因此改用根地址（不带 /v1），划入音视频可用组。
        "base_url": GEMINI_DRAGON_BASE_URL.rstrip("/"),
        "api_version": "v1beta",
        # 模型名用原生 id（不加 google/ 前缀；Dragon 上原生名即 gemini-helium 等）。
        "native_model_ids": True,
    }


GEMINI_OPENROUTER: dict | None = None
if OPENROUTER_API_KEY and OPENROUTER_BASE_URL:
    GEMINI_OPENROUTER = {
        "name": "OpenRouter",
        "api_key": OPENROUTER_API_KEY,
        "base_url": OPENROUTER_BASE_URL,
        "protocol": "openai",
        "vendor_prefix": "google/",
        "openrouter": True,
    }


GEMINI_PROXIES: list[dict] = []
if GEMINI_RAPIDAPI is not None:
    GEMINI_PROXIES.append(dict(GEMINI_RAPIDAPI))
if GEMINI_MUMU is not None:
    GEMINI_PROXIES.append(dict(GEMINI_MUMU))
if GEMINI_CODEYU is not None:
    GEMINI_PROXIES.append(dict(GEMINI_CODEYU))
if GEMINI_DRAGON is not None:
    GEMINI_PROXIES.append(dict(GEMINI_DRAGON))

GPT_DRAGON_BASE_URL = _ensure_openai_v1(
    _env("GPT_DRAGON_BASE_URL", default="https://newapi.dragon3api.com")
)
GPT_DRAGON_API_KEY = _env("GPT_DRAGON_API_KEY")
GPT_DRAGON: dict | None = None
if GPT_DRAGON_API_KEY and GPT_DRAGON_BASE_URL:
    GPT_DRAGON = {
        "name": "Dragon",
        "route_id": "dragon",
        "api_key": GPT_DRAGON_API_KEY,
        "base_url": GPT_DRAGON_BASE_URL,
    }


GPT_PROXIES: list[dict] = []
if GPT_DRAGON is not None:
    GPT_PROXIES.append(dict(GPT_DRAGON))

GROK_CODEYU_BASE_URL = _ensure_openai_v1(
    _env("GROK_CODEYU_BASE_URL", default="https://codeyu.shop/v1")
)
GROK_CODEYU_API_KEY = _env("GROK_CODEYU_API_KEY")
GROK_CODEYU: dict | None = None
if GROK_CODEYU_API_KEY and GROK_CODEYU_BASE_URL:
    GROK_CODEYU = {
        "name": "Codeyu",
        "route_id": "codeyu",
        "api_key": GROK_CODEYU_API_KEY,
        "base_url": GROK_CODEYU_BASE_URL,
    }

GROK_DRAGON_BASE_URL = _ensure_openai_v1(
    _env("GROK_DRAGON_BASE_URL", default="https://newapi.dragon3api.com")
)
GROK_DRAGON_API_KEY = _env("GROK_DRAGON_API_KEY")
GROK_DRAGON: dict | None = None
if GROK_DRAGON_API_KEY and GROK_DRAGON_BASE_URL:
    GROK_DRAGON = {
        "name": "Dragon",
        "route_id": "dragon",
        "api_key": GROK_DRAGON_API_KEY,
        "base_url": GROK_DRAGON_BASE_URL,
    }
GROK_PROXIES: list[dict] = []
if GROK_CODEYU is not None:
    GROK_PROXIES.insert(0, dict(GROK_CODEYU))
if GROK_DRAGON is not None:
    GROK_PROXIES.append(dict(GROK_DRAGON))


DEEPSEEK_PROXIES: list[dict] = []
if DEEPSEEK_RAPIDAPI is not None:
    DEEPSEEK_PROXIES.append(dict(DEEPSEEK_RAPIDAPI))
if DEEPSEEK_MUMU is not None:
    DEEPSEEK_PROXIES.append(dict(DEEPSEEK_MUMU))
if FIREWORKS_API_KEY and FIREWORKS_BASE_URL:
    DEEPSEEK_PROXIES.append(
        {
            "name": "Fireworks DeepSeek Pro",
            "route_id": "fireworks_pro",
            "api_key": FIREWORKS_API_KEY,
            "base_url": FIREWORKS_BASE_URL,
        }
    )

DEEPSEEK_DRAGON_BASE_URL = _ensure_openai_v1(
    _env("DEEPSEEK_DRAGON_BASE_URL", default="https://newapi.dragon3api.com")
)
DEEPSEEK_DRAGON_API_KEY = _env("DEEPSEEK_DRAGON_API_KEY")
DEEPSEEK_DRAGON: dict | None = None
if DEEPSEEK_DRAGON_API_KEY and DEEPSEEK_DRAGON_BASE_URL:
    DEEPSEEK_DRAGON = {
        "name": "Dragon",
        "route_id": "dragon",
        "api_key": DEEPSEEK_DRAGON_API_KEY,
        "base_url": DEEPSEEK_DRAGON_BASE_URL,
        "protocol": "openai",
        "native_model_ids": True,
    }
if DEEPSEEK_DRAGON is not None:
    DEEPSEEK_PROXIES.append(dict(DEEPSEEK_DRAGON))


GLM_PROXIES: list[dict] = []
GLM_DRAGON_BASE_URL = _ensure_openai_v1(
    _env("GLM_DRAGON_BASE_URL", default="https://newapi.dragon3api.com")
)
GLM_DRAGON_API_KEY = _env("GLM_DRAGON_API_KEY")
GLM_DRAGON: dict | None = None
if GLM_DRAGON_API_KEY and GLM_DRAGON_BASE_URL:
    GLM_DRAGON = {
        "name": "Dragon",
        "route_id": "dragon",
        "api_key": GLM_DRAGON_API_KEY,
        "base_url": GLM_DRAGON_BASE_URL,
        "protocol": "openai",
        "native_model_ids": True,
    }
if GLM_DRAGON is not None:
    GLM_PROXIES.append(dict(GLM_DRAGON))


KIMI_API_KEY = _env("KIMI_API_KEY")
KIMI_BASE_URL = _env("KIMI_BASE_URL", default="https://api.moonshot.cn/v1")
KIMI_PROXIES: list[dict] = []
KIMI_DRAGON_BASE_URL = _ensure_openai_v1(
    _env("KIMI_DRAGON_BASE_URL", default="https://newapi.dragon3api.com")
)
KIMI_DRAGON_API_KEY = _env("KIMI_DRAGON_API_KEY")
KIMI_DRAGON: dict | None = None
if KIMI_DRAGON_API_KEY and KIMI_DRAGON_BASE_URL:
    KIMI_DRAGON = {
        "name": "Dragon",
        "route_id": "dragon",
        "api_key": KIMI_DRAGON_API_KEY,
        "base_url": KIMI_DRAGON_BASE_URL,
        "protocol": "openai",
        "native_model_ids": True,
    }
if KIMI_DRAGON is not None:
    KIMI_PROXIES.append(dict(KIMI_DRAGON))


def _sort_proxies_by_name(proxies: list[dict], names: tuple[str, ...]) -> None:
    """按控制台展示顺序整理代理列表；最终顺序仍由 route policy 决定。"""
    rank = {name: index for index, name in enumerate(names)}
    proxies.sort(key=lambda item: rank.get(str(item.get("name") or ""), len(rank)))


_sort_proxies_by_name(CLAUDE_PROXIES, ("Dragon",))
_sort_proxies_by_name(GEMINI_PROXIES, ("RapidAPI.cc", "MUMU", "Dragon", "Codeyu"))
_sort_proxies_by_name(GPT_PROXIES, ("Dragon",))
_sort_proxies_by_name(GROK_PROXIES, ("Dragon", "Codeyu"))
_sort_proxies_by_name(DEEPSEEK_PROXIES, ("RapidAPI.cc", "MUMU", "Dragon", "Fireworks DeepSeek Pro"))
_sort_proxies_by_name(GLM_PROXIES, ("Dragon",))
_sort_proxies_by_name(KIMI_PROXIES, ("Dragon",))


@dataclass(frozen=True)
class ProviderPathPolicy:
    """一个 provider 的通路顺序与元信息。"""

    provider: str
    order: tuple[str, ...] = ("official",)
    official_name: str = "Official"

    openrouter_vendor_prefix: str | None = None

    openrouter_allowed: bool = True

    note: str = ""

    def resolved_order(self) -> tuple[str, ...]:
        """过滤掉不允许的 token(openrouter_allowed=False 时去掉 openrouter)。"""
        tokens = [t for t in self.order if t in ("proxies", "openrouter", "official")]
        if not self.openrouter_allowed:
            tokens = [t for t in tokens if t != "openrouter"]
        return tuple(tokens)


_PROXY_THEN_OR_THEN_OFFICIAL = ("proxies", "openrouter", "official")
_PROXY_THEN_OFFICIAL_THEN_OR = ("proxies", "official", "openrouter")
_OFFICIAL_THEN_PROXY_THEN_OR = ("official", "proxies", "openrouter")
_OFFICIAL_ONLY = ("official",)

PROVIDER_PATH_POLICIES: dict[str, ProviderPathPolicy] = {
    "claude": ProviderPathPolicy(
        "claude",
        _PROXY_THEN_OR_THEN_OFFICIAL,
        "Official",
        "anthropic/",
        True,
        "Dragon → OpenRouter → 官方(官方仅 sonnet 系列)",
    ),
    "gemini": ProviderPathPolicy(
        "gemini",
        _PROXY_THEN_OFFICIAL_THEN_OR,
        "Official",
        "google/",
        True,
        "RapidAPI.cc → MUMU → Dragon → Codeyu → 官方 → OpenRouter",
    ),
    "grok": ProviderPathPolicy(
        "grok",
        _PROXY_THEN_OR_THEN_OFFICIAL,
        "Official",
        "x-ai/",
        True,
        "Dragon → Codeyu → OpenRouter → 官方",
    ),
    "gpt": ProviderPathPolicy(
        "gpt",
        _PROXY_THEN_OR_THEN_OFFICIAL,
        "OpenAI",
        "openai/",
        True,
        "Dragon → OpenRouter → 官方",
    ),
    "deepseek": ProviderPathPolicy(
        "deepseek",
        _OFFICIAL_THEN_PROXY_THEN_OR,
        "Official",
        "deepseek/",
        True,
        "RapidAPI.cc → MUMU → Dragon → 官方 → Fireworks 代理 → OpenRouter",
    ),
    "glm": ProviderPathPolicy(
        "glm",
        _OFFICIAL_THEN_PROXY_THEN_OR,
        "Official",
        "z-ai/",
        True,
        "官方 → Dragon → OpenRouter",
    ),
    "kimi": ProviderPathPolicy(
        "kimi",
        ("proxies", "official"),
        "Official",
        None,
        False,
        "Dragon → Kimi 官方（OpenAI 兼容；不挂 OpenRouter）",
    ),
    "qwen": ProviderPathPolicy(
        "qwen",
        _OFFICIAL_ONLY,
        "Official",
        None,
        False,
        "embedding 专用;不挂 OpenRouter(OpenRouter 无对应 embedding 模型)",
    ),
    "magmarouter": ProviderPathPolicy(
        "magmarouter",
        _OFFICIAL_ONLY,
        "MagmaRouter",
        None,
        False,
        "聚合网关;其 xploded 模型在 OpenRouter 无对应 slug,不兜底",
    ),
    "openrouter": ProviderPathPolicy(
        "openrouter",
        _OFFICIAL_ONLY,
        "OpenRouter",
        None,
        False,
        "自身即兜底通路,不再套娃",
    ),
}


PROVIDER_PATH_ORDER: dict[str, tuple[str, ...]] = {
    name: policy.resolved_order() for name, policy in PROVIDER_PATH_POLICIES.items()
}

PROVIDER_ROUTE_CATALOG = {
    "claude": ("dragon", "openrouter", "official"),
    "gemini": ("rapidapi", "mumu", "codeyu", "dragon", "openrouter", "official"),
    "gpt": ("dragon", "openrouter", "official"),
    "grok": ("codeyu", "dragon", "openrouter", "official"),
    "deepseek": ("rapidapi", "mumu", "official", "dragon", "fireworks_pro", "openrouter"),
    "glm": ("official", "dragon", "openrouter"),
    "kimi": ("dragon", "official"),
    "qwen": ("official",),
    "magmarouter": ("official",),
    "openrouter": ("native", "decisions"),
}


def _load_provider_route_policies():
    try:
        raw = json.loads(os.getenv("RP_PROVIDER_PATH_POLICIES", "{}"))
    except (TypeError, ValueError):
        raw = {}
    result = {}
    for provider, routes in PROVIDER_ROUTE_CATALOG.items():
        supplied = raw.get(provider, {}) if isinstance(raw, dict) else {}
        if not isinstance(supplied, dict):
            supplied = {}
        order, disabled = supplied.get("order", []), supplied.get("disabled", [])
        if provider == "openrouter":
            order = ["native" if route == "official" else route for route in order]
            disabled = ["native" if route == "official" else route for route in disabled]
        if not isinstance(order, list) or any(route not in routes for route in order):
            order = []
        if not isinstance(disabled, list) or any(route not in routes for route in disabled):
            disabled = []
        result[provider] = {"order": tuple(order), "disabled": frozenset(disabled)}
    return result


PROVIDER_ROUTE_POLICIES = _load_provider_route_policies()


OPENROUTER_DISABLED_PROVIDERS: set[str] = {
    name for name, policy in PROVIDER_PATH_POLICIES.items() if not policy.openrouter_allowed
}


PROVIDER_PROXIES: dict[str, list[dict]] = {
    "claude": CLAUDE_PROXIES,
    "gemini": GEMINI_PROXIES,
    "gpt": GPT_PROXIES,
    "grok": GROK_PROXIES,
    "deepseek": DEEPSEEK_PROXIES,
    "glm": GLM_PROXIES,
    "kimi": KIMI_PROXIES,
    "qwen": [],
    "magmarouter": [],
    "openrouter": [],
}


def proxy_config_warnings() -> list[str]:
    """返回代理半配告警(调用方负责打印;fixed.py 启动时会打一遍)。"""
    return list(_PROXY_CONFIG_WARNINGS)


if _PROXY_CONFIG_WARNINGS:
    import logging as _logging
    import sys as _sys

    for _w in _PROXY_CONFIG_WARNINGS:
        _logging.getLogger("TenshiConfig").warning(f"[proxy] {_w}")
        print(f"[proxy-config] WARNING: {_w}", file=_sys.stderr, flush=True)


PROXY_ENV_SPECS: list[dict] = [
    {
        "provider": "gemini",
        "proxy": "Codeyu",
        "role": "url",
        "env": "GEMINI_CODEYU_BASE_URL",
        "default": "https://codeyu.shop",
    },
    {
        "provider": "gemini",
        "proxy": "Codeyu",
        "role": "key",
        "env": "GEMINI_CODEYU_API_KEY",
        "default": "",
    },
    {
        "provider": "grok",
        "proxy": "Codeyu",
        "role": "url",
        "env": "GROK_CODEYU_BASE_URL",
        "default": "https://codeyu.shop/v1",
    },
    {
        "provider": "grok",
        "proxy": "Codeyu",
        "role": "key",
        "env": "GROK_CODEYU_API_KEY",
        "default": "",
    },
    {
        "provider": "deepseek",
        "proxy": "Fireworks DeepSeek Pro",
        "role": "url",
        "env": "FIREWORKS_BASE_URL",
        "default": "",
    },
    {
        "provider": "deepseek",
        "proxy": "Fireworks DeepSeek Pro",
        "role": "key",
        "env": "FIREWORKS_API_KEY",
        "default": "",
    },
    {
        "provider": "claude",
        "proxy": "Official",
        "role": "url",
        "env": "CLAUDE_OFFICIAL_BASE_URL",
        "default": "https://api.anthropic.com",
    },
    {
        "provider": "gemini",
        "proxy": "Official",
        "role": "url",
        "env": "GEMINI_OFFICIAL_BASE_URL",
        "default": "https://generativelanguage.googleapis.com",
    },
    {
        "provider": "gpt",
        "proxy": "OpenAI",
        "role": "url",
        "env": "GPT_BASE_URL",
        "default": "https://api.openai.com/v1",
    },
    {
        "provider": "grok",
        "proxy": "Official",
        "role": "url",
        "env": "GROK_BASE_URL",
        "default": "https://api.x.ai/v1",
    },
    {
        "provider": "deepseek",
        "proxy": "Official",
        "role": "url",
        "env": "DEEPSEEK_BASE_URL",
        "default": "https://api.deepseek.com",
    },
    {
        "provider": "glm",
        "proxy": "Official",
        "role": "url",
        "env": "GLM_BASE_URL",
        "default": "https://open.bigmodel.cn/api/paas/v4",
    },
    {
        "provider": "qwen",
        "proxy": "Official",
        "role": "url",
        "env": "QWEN_BASE_URL",
        "default": "https://maas.qianwenaiapi.com/compatible-mode/v1",
    },
    {
        "provider": "magmarouter",
        "proxy": "MagmaRouter",
        "role": "url",
        "env": "MAGMAROUTER_BASE_URL",
        "default": "https://api.magmarouter.com/v1",
    },
    {
        "provider": "openrouter",
        "proxy": "OpenRouter",
        "role": "url",
        "env": "OPENROUTER_BASE_URL",
        "default": "https://openrouter.ai/api/v1",
    },
]

__all__ += ["_PROXY_CONFIG_WARNINGS"]
# Dragon 是后加的 OpenAI 兼容网关：Claude 走 anthropic 协议，
# 其余 provider 走 OpenAI 兼容协议（GPT/Grok 的 base_url 由 _ensure_openai_v1 补 /v1）。
PROXY_ENV_SPECS += [
    {
        "provider": "claude",
        "proxy": "Dragon",
        "role": "url",
        "env": "CLAUDE_DRAGON_BASE_URL",
        "default": "https://newapi.dragon3api.com",
    },
    {
        "provider": "claude",
        "proxy": "Dragon",
        "role": "key",
        "env": "CLAUDE_DRAGON_API_KEY",
        "default": "",
    },
    {
        "provider": "gemini",
        "proxy": "Dragon",
        "role": "url",
        "env": "GEMINI_DRAGON_BASE_URL",
        "default": "https://newapi.dragon3api.com",
    },
    {
        "provider": "gemini",
        "proxy": "Dragon",
        "role": "key",
        "env": "GEMINI_DRAGON_API_KEY",
        "default": "",
    },
    {
        "provider": "gpt",
        "proxy": "Dragon",
        "role": "url",
        "env": "GPT_DRAGON_BASE_URL",
        "default": "https://newapi.dragon3api.com/v1",
    },
    {
        "provider": "gpt",
        "proxy": "Dragon",
        "role": "key",
        "env": "GPT_DRAGON_API_KEY",
        "default": "",
    },
    {
        "provider": "grok",
        "proxy": "Dragon",
        "role": "url",
        "env": "GROK_DRAGON_BASE_URL",
        "default": "https://newapi.dragon3api.com/v1",
    },
    {
        "provider": "grok",
        "proxy": "Dragon",
        "role": "key",
        "env": "GROK_DRAGON_API_KEY",
        "default": "",
    },
    {
        "provider": "deepseek",
        "proxy": "Dragon",
        "role": "url",
        "env": "DEEPSEEK_DRAGON_BASE_URL",
        "default": "https://newapi.dragon3api.com/v1",
    },
    {
        "provider": "deepseek",
        "proxy": "Dragon",
        "role": "key",
        "env": "DEEPSEEK_DRAGON_API_KEY",
        "default": "",
    },
    {
        "provider": "glm",
        "proxy": "Dragon",
        "role": "url",
        "env": "GLM_DRAGON_BASE_URL",
        "default": "https://newapi.dragon3api.com/v1",
    },
    {
        "provider": "glm",
        "proxy": "Dragon",
        "role": "key",
        "env": "GLM_DRAGON_API_KEY",
        "default": "",
    },
    {
        "provider": "kimi",
        "proxy": "Dragon",
        "role": "url",
        "env": "KIMI_DRAGON_BASE_URL",
        "default": "https://newapi.dragon3api.com/v1",
    },
    {
        "provider": "kimi",
        "proxy": "Dragon",
        "role": "key",
        "env": "KIMI_DRAGON_API_KEY",
        "default": "",
    },
    {
        "provider": "kimi",
        "proxy": "Official",
        "role": "url",
        "env": "KIMI_BASE_URL",
        "default": "https://api.moonshot.cn/v1",
    },
    {
        "provider": "kimi",
        "proxy": "Official",
        "role": "key",
        "env": "KIMI_API_KEY",
        "default": "",
    },
    {
        "provider": "gemini",
        "proxy": "RapidAPI.cc",
        "role": "url",
        "env": "GEMINI_RAPIDAPI_BASE_URL",
        "default": "https://rapidapi.cc",
    },
    {
        "provider": "gemini",
        "proxy": "RapidAPI.cc",
        "role": "key",
        "env": "GEMINI_RAPIDAPI_API_KEY",
        "default": "",
    },
    {
        "provider": "gemini",
        "proxy": "MUMU",
        "role": "url",
        "env": "GEMINI_MUMU_BASE_URL",
        "default": "https://api.mutoken.vip",
    },
    {
        "provider": "gemini",
        "proxy": "MUMU",
        "role": "key",
        "env": "GEMINI_MUMU_API_KEY",
        "default": "",
    },
    {
        "provider": "deepseek",
        "proxy": "RapidAPI.cc",
        "role": "url",
        "env": "DEEPSEEK_RAPIDAPI_BASE_URL",
        "default": "https://rapidapi.cc/v1",
    },
    {
        "provider": "deepseek",
        "proxy": "RapidAPI.cc",
        "role": "key",
        "env": "DEEPSEEK_RAPIDAPI_API_KEY",
        "default": "",
    },
    {
        "provider": "deepseek",
        "proxy": "MUMU",
        "role": "url",
        "env": "DEEPSEEK_MUMU_BASE_URL",
        "default": "https://api.mutoken.vip/v1",
    },
    {
        "provider": "deepseek",
        "proxy": "MUMU",
        "role": "key",
        "env": "DEEPSEEK_MUMU_API_KEY",
        "default": "",
    },
]


__all__ += [
    "CLAUDE_DRAGON_BASE_URL",
    "CLAUDE_DRAGON_API_KEY",
    "CLAUDE_DRAGON",
    "GPT_DRAGON_BASE_URL",
    "GPT_DRAGON_API_KEY",
    "GPT_DRAGON",
    "GEMINI_DRAGON_BASE_URL",
    "GEMINI_DRAGON_API_KEY",
    "GEMINI_DRAGON",
    "GROK_DRAGON_BASE_URL",
    "GROK_DRAGON_API_KEY",
    "GROK_DRAGON",
    "DEEPSEEK_DRAGON_BASE_URL",
    "DEEPSEEK_DRAGON_API_KEY",
    "DEEPSEEK_DRAGON",
    "GLM_PROXIES",
    "GLM_DRAGON_BASE_URL",
    "GLM_DRAGON_API_KEY",
    "GLM_DRAGON",
    "KIMI_API_KEY",
    "KIMI_BASE_URL",
    "KIMI_PROXIES",
    "KIMI_DRAGON_BASE_URL",
    "KIMI_DRAGON_API_KEY",
    "KIMI_DRAGON",
    "GEMINI_RAPIDAPI_BASE_URL",
    "GEMINI_RAPIDAPI_API_KEY",
    "GEMINI_RAPIDAPI",
    "GEMINI_MUMU_BASE_URL",
    "GEMINI_MUMU_API_KEY",
    "GEMINI_MUMU",
    "DEEPSEEK_MUMU_BASE_URL",
    "DEEPSEEK_MUMU_API_KEY",
    "DEEPSEEK_MUMU",
    "DEEPSEEK_RAPIDAPI_BASE_URL",
    "DEEPSEEK_RAPIDAPI_API_KEY",
    "DEEPSEEK_RAPIDAPI",
]
