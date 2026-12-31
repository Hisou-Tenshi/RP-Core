# SPDX-License-Identifier: AGPL-3.0-only


from __future__ import annotations

import time
from typing import Any, Callable, Iterable, TypeVar

T = TypeVar("T")


class NoClaudeClientError(RuntimeError):
    """没有任何可用的 Claude 客户端（代理全灭 且 官方直连不可用/未配置）。

    这是 *配置/可用性* 失败，不是模型输出。调用方必须把它当作失败处理并继续降级，
    绝不能把异常文本当作回复内容返回给用户。

    背景（2026-09-10 事故）：`call_claude` 曾在无 client 时 `return
    "Error: No API keys configured."`，该字符串被主降级链判定为「生成成功」，
    直接发给了用户，并且消息被标记为已回复、不再重试。
    """


class ProviderIdleBudget:
    """单个厂商模型组的空转预算：只累计「始终未获得首字」的尝试耗时。

    一旦某次尝试拿到首字开始生成，本组不再受该空转上限约束；中途失败按普通
    失败处理，由上层继续换通路/换模型。
    """

    def __init__(self, limit_sec: float | None):
        try:
            self.limit_sec = float(limit_sec or 0.0)
        except (TypeError, ValueError):
            self.limit_sec = 0.0
        self.spent = 0.0
        self.first_text_seen = False

    def active(self) -> bool:
        return self.limit_sec > 0 and not self.first_text_seen

    def remaining(self) -> float | None:
        if not self.active():
            return None
        return max(0.0, self.limit_sec - self.spent)

    def exhausted(self) -> bool:
        remaining = self.remaining()
        return remaining is not None and remaining <= 0.0

    def record(self, elapsed: float, got_first_text: bool) -> None:
        if got_first_text:
            self.first_text_seen = True
            return
        if self.active():
            self.spent += max(0.0, float(elapsed))


class ProviderIdleBudgetExceeded(RuntimeError):
    """单厂商模型组在始终未获得首字的情况下耗尽空转预算，直接换下一组。"""

    def __init__(self, provider: str, spent: float, limit: float):
        super().__init__(
            f"{provider} 空转预算耗尽：{spent:.1f}s >= {limit:.0f}s（始终未获得首字），"
            "切换下一个厂商的模型组"
        )
        self.provider = provider
        self.spent = spent
        self.limit = limit


class EmptyModelResponseError(RuntimeError):
    """模型返回了「HTTP 成功但内容为空」的响应。

    这是 2026-10-29 事故的直接教训：claude-sonnet-5-5 在 Codeyu Prime 上拿到
    200 + 空流（无 text / 无 thinking / 无 tool_use），旧代码把它当「成功」直接
    return，导致同一次调用里 Prime 之后的 Max → OpenRouter → Official
    全部被短路，主链直接跳去下一个模型的容灾组。

    语义：这**不是** provider 级确定性错误（换个模型/通路可能完全正常），
    所以 `should_skip_provider_on_error` 不会因它熔断整厂；它只是
    「这一次尝试失败」，由调用方的既有降级循环继续走下一个候选。
    """

    def __init__(self, label: str):
        super().__init__(f"{label} returned a completed response with no content")
        self.label = label


def require_nonempty_model_text(text, label: str) -> str:
    """空内容校验的唯一入口：text 为空（strip 后）就抛 EmptyModelResponseError。

    所有「一次调用 = 一次尝试」的降级层都应在返回前过这一道：
    空响应必须被当成该次尝试失败，让降级循环继续走下一个通路/模型，
    而不是被当成成功短路掉后面整条链（2026-10-29 事故）。
    """
    if not (text or "").strip():
        raise EmptyModelResponseError(label)
    return text


def is_no_claude_client_error(exc: BaseException) -> bool:
    """判断异常是否为「无可用 Claude 客户端」。"""
    return isinstance(exc, NoClaudeClientError)


def is_claude_thinking_model(model_id: str) -> bool:
    """模型名含 thinking 时仅走代理（官方无单分 thinking）。"""
    return "thinking" in (model_id or "").lower()


def should_skip_claude_client(model_id: str, client_name: str) -> bool:
    if client_name == "Official" and is_claude_thinking_model(model_id):
        return True
    return False


def build_claude_proxy_configs_for_model(model_id: str) -> list[dict[str, Any]]:
    """Claude 代理配置：仅保留通用网关（Dragon），按控制台顺序接入。"""
    import tenshi_config

    out: list[dict[str, Any]] = []
    seen: set[str] = set()
    for proxy in getattr(tenshi_config, "CLAUDE_PROXIES", []) or []:
        name = str(proxy.get("name") or "")
        if name != "Dragon" or not proxy.get("api_key") or not proxy.get("base_url"):
            continue
        if name in seen:
            continue
        seen.add(name)
        out.append(proxy)
    return out


def dedupe_model_ids(models: Iterable[str] | None) -> list[str]:
    seen: set[str] = set()
    out: list[str] = []
    for m in models or []:
        if isinstance(m, str) and m.strip() and m not in seen:
            seen.add(m)
            out.append(m)
    return out


def claude_model_chain(
    preferred: str | None = None,
    *,
    start_index: int = 0,
    base_list: Iterable[str] | None = None,
) -> list[str]:
    """Claude 降级列表：preferred 置顶，再按 base_list（默认 claude_dialog_models）去重。"""
    import tenshi_config

    base = list(base_list if base_list is not None else tenshi_config.claude_dialog_models())
    if preferred and preferred.strip():
        pref = preferred.strip()
        base = [pref] + [m for m in base if m != pref]
    if start_index > 0:
        base = base[start_index:] if start_index < len(base) else ([base[-1]] if base else [])
    return dedupe_model_ids(base)


def try_openrouter_fallback_path(
    model_id: str,
    invoke: Callable[[str, dict[str, Any]], T],
    *,
    log: Any = None,
) -> T | None:
    """原生模型失败后,用集中映射的 OpenRouter 同款模型再试一次。

    这是**所有非 path-first 调用点**的统一兜底入口(log_update / context_compression /
    bond_reflect / 辅助链 / 最后手段 / 前置分流等),保证「除 embedding 外都有 OR 兜底」。

    invoke(openrouter_slug, path) 执行真正的调用。
    返回 None 表示没有可用 OR 通路(未配置 key / 无同款 slug / 探活红 / 全部失败),
    调用方据此继续原有降级逻辑。
    """
    import tenshi_config

    slug = tenshi_config.openrouter_fallback_slug(model_id)
    if not slug:
        return None
    api_key = getattr(tenshi_config, "OPENROUTER_API_KEY", None)
    if not api_key:
        return None
    source_provider = tenshi_config.model_provider(model_id)
    if not source_provider or source_provider == "openrouter":
        return None
    paths = build_openrouter_proxy_paths(source_provider, model=model_id)
    if not paths:
        if log is not None:
            log.warning(
                f"[openrouter-fallback] {model_id} 没有可用 OpenRouter 通路（探活红/未配置）。"
            )
        return None
    last_err: BaseException | None = None
    for path in paths:
        try:
            return invoke(slug, path)
        except Exception as e:
            last_err = e
            if log is not None:
                from error_text import format_exception_inline

                log.warning(
                    f"[openrouter-fallback] {model_id} -> {slug} via "
                    f"{path.get('name') or '?'} 失败：{format_exception_inline(e)}"
                )
    if last_err is not None and log is not None:
        log.warning(f"[openrouter-fallback] {model_id} 的 OpenRouter 兜底全部失败。")
    return None


def run_claude_model_fallback(
    model_ids: list[str],
    invoke: Callable[[str], T],
    *,
    max_attempts_per_model: int = 1,
    base_sleep: float = 1.0,
    sleep_fn: Callable[[float], None] | None = None,
    log: Any = None,
) -> T:
    """按模型降级；单模型内可重试。404/not_found 立即换下一模型。

    默认 max_attempts_per_model=1：单次尝试、失败即切下一个模型（回复链策略）。
    log_update 等后台任务可显式传更大的值保留重试。

    失败时抛出的异常**带上每一次尝试的完整原文**（含 cause 链，见 error_text），
    而不是只留最后一句说明。
    """
    from error_text import format_errors, format_exception_inline

    sleep = sleep_fn or time.sleep
    last_err: Exception | None = None
    failures: list[tuple[str, BaseException]] = []
    for model_id in model_ids:
        for attempt in range(1, max_attempts_per_model + 1):
            try:
                return invoke(model_id)
            except ProviderIdleBudgetExceeded:
                raise
            except Exception as e:
                last_err = e
                err_text = str(e).lower()
                failures.append((f"{model_id} (attempt {attempt}/{max_attempts_per_model})", e))
                if log is not None:
                    log.warning(
                        f"Claude ({model_id}) attempt {attempt}/{max_attempts_per_model} failed: "
                        f"{format_exception_inline(e)}"
                    )
                if ("not_found_error" in err_text or "404" in err_text) and attempt == 1:
                    break
                if attempt < max_attempts_per_model:
                    sleep(base_sleep * (2 ** (attempt - 1)))
    raise RuntimeError(f"claude failed across all models: {format_errors(failures)}") from last_err


def build_llm_paths(
    official_key: str | None,
    official_base_url: str | None,
    proxy_configs: Iterable[dict[str, Any]] | None,
    *,
    official_name: str = "Official",
    prefer_proxy_first: bool = False,
) -> list[dict[str, Any]]:
    """
    非 Claude：默认官方通路优先，其后与 Claude 相同的代理列表。
    prefer_proxy_first=True 时：代理通路优先，其后再尝试官方通路。
    返回元素: {name, api_key, base_url, is_official}
    """
    paths: list[dict[str, Any]] = []
    official_path = (
        {
            "name": official_name,
            "api_key": official_key,
            "base_url": official_base_url or None,
            "is_official": True,
        }
        if official_key
        else None
    )

    proxy_paths: list[dict[str, Any]] = []
    for proxy in proxy_configs or []:
        api_key = proxy.get("api_key")
        base_url = proxy.get("base_url")
        if not api_key or not base_url:
            continue
        proxy_paths.append(
            {
                "name": proxy.get("name") or "Proxy",
                "api_key": proxy.get("api_key"),
                "base_url": proxy.get("base_url"),
                "is_official": False,
                **{
                    k: v
                    for k, v in proxy.items()
                    if k not in ("name", "api_key", "base_url", "is_official")
                },
            }
        )

    if prefer_proxy_first:
        paths.extend(proxy_paths)
        if official_path is not None:
            paths.append(official_path)
    else:
        if official_path is not None:
            paths.append(official_path)
        paths.extend(proxy_paths)
    return paths


def _proxy_entries(proxy_configs: Iterable[dict[str, Any]] | None) -> list[dict[str, Any]]:
    """把配置层代理 dict 转成统一 path dict(过滤缺 key/base_url 的半配项)。"""
    paths: list[dict[str, Any]] = []
    for proxy in proxy_configs or []:
        api_key = proxy.get("api_key")
        base_url = proxy.get("base_url")
        if not api_key or not base_url:
            continue
        entry = {
            "name": proxy.get("name") or "Proxy",
            "api_key": api_key,
            "base_url": base_url,
            "is_official": False,
        }

        entry.update(
            {
                k: v
                for k, v in proxy.items()
                if k not in ("name", "api_key", "base_url", "is_official")
            }
        )
        paths.append(entry)
    return paths


def _provider_route_id(provider: str, path: dict[str, Any]) -> str:
    from provider_call_stats import route_id

    return route_id(provider, path)


def apply_provider_route_policy(
    provider: str, paths: Iterable[dict[str, Any]]
) -> list[dict[str, Any]]:
    """Apply the console's per-route ordering and disable switches to configured paths."""
    import tenshi_config

    candidates = list(paths or [])
    settings = (getattr(tenshi_config, "PROVIDER_ROUTE_POLICIES", {}) or {}).get(provider, {})
    disabled = set(settings.get("disabled", ()))
    candidates = [path for path in candidates if _provider_route_id(provider, path) not in disabled]
    order = list(settings.get("order", ()))
    if not order:
        return candidates
    rank = {route: index for index, route in enumerate(order)}
    original = {id(path): index for index, path in enumerate(candidates)}

    def route_rank(path):
        route = _provider_route_id(provider, path)
        if route:
            return rank.get(route, len(rank)), 0, original[id(path)]
        # Preserve legacy/unclassified proxy paths ahead of OpenRouter and
        # official routes while still applying configured proxy ordering.
        before_fallback = min(
            (rank[route] for route in ("openrouter", "official") if route in rank),
            default=len(rank),
        )
        return before_fallback, -1, original[id(path)]

    return sorted(candidates, key=route_rank)


def _official_path(
    provider: str,
    official_key: str | None,
    official_base_url: str | None,
    official_name: str | None,
) -> dict[str, Any] | None:
    if not official_key:
        return None
    return {
        "name": official_name or provider,
        "api_key": official_key,
        "base_url": official_base_url or None,
        "is_official": True,
        "route_id": "native" if provider == "openrouter" else "official",
    }


def _openrouter_path(
    provider: str,
    *,
    api_key: str | None = None,
    base_url: str | None = None,
) -> dict[str, Any] | None:
    """按 provider 的通路策略构造 OpenRouter 兜底 path(不支持/未配置时返回 None)。"""
    import tenshi_config

    policy = getattr(tenshi_config, "PROVIDER_PATH_POLICIES", {}).get(provider)
    if policy is None or not policy.openrouter_allowed:
        return None
    key = api_key if api_key is not None else tenshi_config.OPENROUTER_API_KEY
    url = base_url or tenshi_config.OPENROUTER_BASE_URL
    if not key or not url:
        return None
    return {
        "name": "OpenRouter",
        "api_key": key,
        "base_url": url,
        "is_official": False,
        "protocol": "openai",
        "vendor_prefix": policy.openrouter_vendor_prefix or "",
        "model_route": "openrouter",
        "openrouter": True,
        "route_id": "openrouter",
    }


def build_provider_paths(
    provider: str,
    *,
    official_key: str | None,
    official_base_url: str | None = None,
    official_name: str | None = None,
    proxy_configs: Iterable[dict[str, Any]] | None = None,
    openrouter_key: str | None = None,
    openrouter_base_url: str | None = None,
) -> list[dict[str, Any]]:
    """按 providers.PROVIDER_PATH_POLICIES 拼装某 provider 的通路顺序。

    这是**唯一**的通路拼装入口:代理 / OpenRouter / 官方谁前谁后全部由配置对象决定,
    业务代码不再各自拼列表。返回元素: {name, api_key, base_url, is_official, ...}。
    """
    import tenshi_config

    policy = getattr(tenshi_config, "PROVIDER_PATH_POLICIES", {}).get(provider)
    if policy is None:
        return build_llm_paths(official_key, official_base_url, proxy_configs)

    paths: list[dict[str, Any]] = []
    for token in policy.resolved_order():
        if token == "proxies":
            paths.extend(_proxy_entries(proxy_configs))
        elif token == "openrouter":
            if any(str(p.get("name") or "") == "OpenRouter" or p.get("openrouter") for p in paths):
                continue
            or_path = _openrouter_path(
                provider, api_key=openrouter_key, base_url=openrouter_base_url
            )
            if or_path is not None:
                paths.append(or_path)
        elif token == "official":
            off = _official_path(
                provider, official_key, official_base_url, official_name or policy.official_name
            )
            if off is not None:
                paths.append(off)

    seen: set[tuple[str, str]] = set()
    unique: list[dict[str, Any]] = []
    for path in paths:
        key = (str(path.get("name") or ""), str(path.get("base_url") or ""))
        if key in seen:
            continue
        seen.add(key)
        unique.append(path)
    return apply_provider_route_policy(provider, unique)


def build_gemini_paths(
    gemini_api_key: str | None,
    proxy_configs: Iterable[dict[str, Any]] | None = None,
) -> list[dict[str, Any]]:
    """Gemini 通路：按 path_policies 排序（默认 RapidAPI.cc → MUMU → Dragon → Codeyu → 官方，OpenRouter 默认禁用）。"""
    import tenshi_config

    return build_provider_paths(
        "gemini",
        official_key=gemini_api_key,
        official_base_url=getattr(tenshi_config, "GEMINI_OFFICIAL_BASE_URL", None),
        proxy_configs=tenshi_config.GEMINI_PROXIES if proxy_configs is None else proxy_configs,
    )


def build_gpt_paths(
    gpt_api_key: str | None,
    gpt_base_url: str | None,
    proxy_configs: Iterable[dict[str, Any]] | None = None,
) -> list[dict[str, Any]]:
    """GPT 通路:Dragon → OpenRouter → 官方（Codeyu 代理已移除）。"""
    import tenshi_config

    return build_provider_paths(
        "gpt",
        official_key=gpt_api_key,
        official_base_url=gpt_base_url,
        official_name="OpenAI",
        proxy_configs=tenshi_config.GPT_PROXIES if proxy_configs is None else proxy_configs,
    )


def build_grok_paths(
    grok_api_key: str | None,
    grok_base_url: str | None,
    proxy_configs: Iterable[dict[str, Any]] | None = None,
) -> list[dict[str, Any]]:
    """Grok 通路:Grok 代理 → OpenRouter → 官方。"""
    import tenshi_config

    return build_provider_paths(
        "grok",
        official_key=grok_api_key,
        official_base_url=grok_base_url,
        proxy_configs=tenshi_config.GROK_PROXIES if proxy_configs is None else proxy_configs,
    )


def build_openrouter_paths(
    openrouter_api_key: str | None,
    openrouter_base_url: str | None,
    proxy_configs: Iterable[dict[str, Any]] | None = None,
) -> list[dict[str, Any]]:
    return build_provider_paths(
        "openrouter",
        official_key=openrouter_api_key,
        official_base_url=openrouter_base_url,
        official_name="OpenRouter",
        proxy_configs=proxy_configs,
    )


def build_openrouter_proxy_paths(
    source_provider: str,
    *,
    model: str | None = None,
) -> list[dict[str, Any]]:
    """OpenRouter 作为代理供应商时的通路，只受源厂商自己的策略约束。"""
    import provider_health
    import tenshi_config

    source = str(source_provider or "").strip().lower()
    if not source or source == "openrouter":
        return []
    policy = tenshi_config.PROVIDER_ROUTE_POLICIES.get(source, {})
    if "openrouter" in policy.get("disabled", ()):
        return []
    api_key = getattr(tenshi_config, "OPENROUTER_API_KEY", None)
    if not api_key:
        return []
    path = _openrouter_path(
        source,
        api_key=api_key,
        base_url=tenshi_config.OPENROUTER_BASE_URL,
    )
    if path is None:
        return []
    return provider_health.filter_paths(source, [path], model=model)


def build_magmarouter_paths(
    magmarouter_api_key: str | None,
    magmarouter_base_url: str | None,
    proxy_configs: Iterable[dict[str, Any]] | None = None,
) -> list[dict[str, Any]]:
    """MagmaRouter(OpenAI 兼容网关)通路:官方,不挂 OpenRouter(无对应 slug)。"""
    return build_provider_paths(
        "magmarouter",
        official_key=magmarouter_api_key,
        official_base_url=magmarouter_base_url,
        official_name="MagmaRouter",
        proxy_configs=proxy_configs,
    )


def build_glm_paths(
    glm_api_key: str | None,
    glm_base_url: str | None,
    proxy_configs: Iterable[dict[str, Any]] | None = None,
) -> list[dict[str, Any]]:
    """GLM(智谱 / Z.ai)通路:官方 → Dragon → OpenRouter。

    注意:base_url 是 **zai-sdk 的 base_url**,由 glm_modules.build_glm_client 交给
    官方 SDK;OpenRouter 通路(protocol=openai)由调用侧改走 call_openrouter。
    """
    import tenshi_config

    return build_provider_paths(
        "glm",
        official_key=glm_api_key,
        official_base_url=glm_base_url,
        official_name="Official",
        proxy_configs=tenshi_config.GLM_PROXIES if proxy_configs is None else proxy_configs,
    )


def build_deepseek_paths(
    deepseek_api_key: str | None,
    deepseek_base_url: str | None,
    proxy_configs: Iterable[dict[str, Any]] | None = None,
) -> list[dict[str, Any]]:
    """DeepSeek 通路:官方 → Dragon → Fireworks 代理 → OpenRouter。"""
    import tenshi_config

    return build_provider_paths(
        "deepseek",
        official_key=deepseek_api_key,
        official_base_url=deepseek_base_url,
        proxy_configs=tenshi_config.DEEPSEEK_PROXIES if proxy_configs is None else proxy_configs,
    )


def build_kimi_paths(
    kimi_api_key: str | None,
    kimi_base_url: str | None,
    proxy_configs: Iterable[dict[str, Any]] | None = None,
) -> list[dict[str, Any]]:
    """Kimi 通路:Dragon → Kimi 官方（两家都是 OpenAI 兼容协议）。"""
    import tenshi_config

    paths = build_provider_paths(
        "kimi",
        official_key=kimi_api_key,
        official_base_url=kimi_base_url,
        official_name="Official",
        proxy_configs=tenshi_config.KIMI_PROXIES if proxy_configs is None else proxy_configs,
    )
    for path in paths:
        if path.get("is_official"):
            path["protocol"] = "openai"
            path["native_model_ids"] = True
    return paths


def build_configured_paths(provider: str) -> list[dict[str, Any]]:
    """按当前配置构造某 provider 的候选通路（已应用控制台顺序与禁用策略）。

    这是「全项目任意模型调用」的统一入口：调用方不再各自拼官方/代理列表，
    统一走这里 → :func:`resolve_provider_paths` → :func:`call_with_path_rotation`。
    """
    import tenshi_config as cfg

    name = str(provider or "").strip().lower()
    if name == "gemini":
        return build_gemini_paths(cfg.GEMINI_API_KEY, cfg.GEMINI_PROXIES)
    if name == "gpt":
        return build_gpt_paths(cfg.GPT_API_KEY, cfg.GPT_BASE_URL, cfg.GPT_PROXIES)
    if name == "grok":
        return build_grok_paths(cfg.GROK_API_KEY, cfg.GROK_BASE_URL, cfg.GROK_PROXIES)
    if name == "deepseek":
        return build_deepseek_paths(
            cfg.DEEPSEEK_API_KEY, cfg.DEEPSEEK_BASE_URL, cfg.DEEPSEEK_PROXIES
        )
    if name == "glm":
        return build_glm_paths(cfg.GLM_API_KEY, cfg.GLM_BASE_URL, cfg.GLM_PROXIES)
    if name == "kimi":
        return build_kimi_paths(cfg.KIMI_API_KEY, cfg.KIMI_BASE_URL, cfg.KIMI_PROXIES)
    if name == "openrouter":
        return build_openrouter_paths(cfg.OPENROUTER_API_KEY, cfg.OPENROUTER_BASE_URL)
    if name == "magmarouter":
        return build_magmarouter_paths(cfg.MAGMAROUTER_API_KEY, cfg.MAGMAROUTER_BASE_URL)
    if name == "qwen":
        key = getattr(cfg, "QWEN_API_KEY", None)
        if not key:
            return []
        return [
            {
                "name": "Official",
                "api_key": key,
                "base_url": getattr(cfg, "QWEN_BASE_URL", None),
                "is_official": True,
            }
        ]
    raise ValueError(f"Unknown provider for path resolution: {provider!r}")


def resolve_provider_paths(
    provider: str,
    *,
    model: str | None = None,
    paths: Iterable[dict[str, Any]] | None = None,
) -> list[dict[str, Any]]:
    """全项目统一的通路解析：配置构造 → 控制台顺序/禁用 → 探活（含模型级）过滤。"""
    import provider_health

    raw = list(paths) if paths is not None else build_configured_paths(provider)
    ordered = apply_provider_route_policy(provider, raw)
    return provider_health.filter_paths(provider, ordered, model=model)


def call_with_path_rotation(
    provider: str,
    model: str | None,
    invoke: Callable[[dict[str, Any]], T],
    *,
    paths: Iterable[dict[str, Any]] | None = None,
    record: bool = True,
    usable: Callable[[T], bool] | None = None,
    log: Any = None,
    fallback_path: dict[str, Any] | None = None,
) -> T:
    """按解析出的通路顺序轮换调用：失败或空响应换下一条，全部失败抛出最后一次异常。

    任何未显式指定 ``llm_path`` 的模型调用都应走这里，保证控制台的代理顺序
    （path_policies.order / disabled）与探活结论对所有调用点一视同仁；
    调用统计按真实使用的通路记录（不再把代理调用误记成 official）。

    ``fallback_path`` 仅用于兼容「未配置任何 key / 代理」的直连场景（旧行为是直接用
    模块默认官方通路）：只有在**配置解析后一条通路都没有**、且该默认通路未被控制台
    禁用时才会启用；探活把已配置通路全部判红时不会用它绕过探活。
    """
    import provider_call_stats
    from error_text import format_exception_inline

    raw_paths = list(paths) if paths is not None else build_configured_paths(provider)
    candidates = resolve_provider_paths(provider, model=model, paths=raw_paths)
    if not candidates and fallback_path is not None:
        configured = apply_provider_route_policy(provider, raw_paths)
        if not configured:
            allowed_fallback = apply_provider_route_policy(provider, [fallback_path])
            if allowed_fallback:
                candidates = allowed_fallback
    if not candidates:
        raise RuntimeError(
            f"[{provider}] {model or '?'} 没有可用通路（未配置 / 全部禁用 / 探活红）"
        )
    last_err: BaseException | None = None
    for path in candidates:
        name = str(path.get("name") or path.get("base_url") or "?")
        try:
            result = invoke(path)
            if usable is not None and not usable(result):
                raise EmptyModelResponseError(
                    f"{provider}:{model or '?'} via {name} returned empty content"
                )
            if record:
                provider_call_stats.record(provider, path, success=True)
            if log is not None:
                log.info(f"[{provider}] {model or '?'} via {name} 成功")
            return result
        except Exception as exc:
            if record:
                provider_call_stats.record(provider, path, success=False)
            last_err = exc
            if log is not None:
                log.warning(
                    f"[{provider}] {model or '?'} via {name} 失败："
                    f"{format_exception_inline(exc)} → 换下一通路"
                )
    if last_err is not None:
        raise last_err
    raise RuntimeError(f"[{provider}] {model or '?'} 没有可用通路")


def run_path_first(
    model_ids: list[str],
    paths: list[dict[str, Any]],
    invoke: Callable[[str, dict[str, Any]], T],
    *,
    max_attempts_per_model: int = 1,
    sleep_fn: Callable[[float], None] | None = None,
    log: Any = None,
) -> T:
    """
    按模型降级顺序轮转：每个模型依次尝试全部通路（每个通路一次/可重试），
    该模型的所有通路都失败后才切换到下一个模型。
    默认 max_attempts_per_model=1：单次尝试、失败即切（回复链策略）。
    传入 log 时逐次打印尝试/成功/失败，便于定位"哪个模型/通路挂了、是否真的切到下一个"。

    失败时抛出的异常带上**每一个通路/模型的完整原文**（含 cause 链），
    不再只留最后一句——多通路全灭时，只留最后一条会把真正的原因盖掉。
    """
    import time

    from error_text import format_errors, format_exception_inline

    sleep = sleep_fn or time.sleep
    last_err: Exception | None = None
    failures: list[tuple[str, BaseException]] = []
    for model_id in model_ids:
        for path in paths:
            path_name = path.get("name") or path.get("base_url") or "?"
            for attempt in range(1, max_attempts_per_model + 1):
                if log is not None:
                    log.info(
                        f"[path-first] 尝试 {model_id} via {path_name} "
                        f"(attempt {attempt}/{max_attempts_per_model})"
                    )
                try:
                    result = invoke(model_id, path)
                    if log is not None:
                        log.info(f"[path-first] {model_id} via {path_name} 成功")
                    return result
                except ProviderIdleBudgetExceeded:
                    raise
                except Exception as e:
                    last_err = e
                    err_text = str(e).lower()
                    skip_404 = ("not_found_error" in err_text or "404" in err_text) and attempt == 1
                    failures.append((f"{model_id} via {path_name} (attempt {attempt})", e))
                    if log is not None:
                        action = (
                            "404/not_found，直接换通路"
                            if skip_404
                            else ("重试" if attempt < max_attempts_per_model else "换通路/换模型")
                        )
                        log.warning(
                            f"[path-first] {model_id} via {path_name} 失败 "
                            f"(attempt {attempt}/{max_attempts_per_model}): "
                            f"{format_exception_inline(e)} → {action}"
                        )
                    if skip_404:
                        break
                    if attempt < max_attempts_per_model:
                        sleep(1.0 * (2 ** (attempt - 1)))
    raise RuntimeError(f"All paths/models failed: {format_errors(failures)}") from last_err
