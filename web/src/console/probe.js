// SPDX-License-Identifier: AGPL-3.0-only
import {escape} from './core.js';
import {canonicalRouteId} from './domain.js';

export const verdicts = {
  ok: '可用', not_configured: '未配置', dns_fail: 'DNS 失败', tcp_fail: '连接失败', tls_fail: 'TLS 失败',
  tls_cert_invalid: '证书不受信', tls_cert_expiring: '证书即将到期', auth_denied: '鉴权拒绝', blocked: '被拦截',
  model_not_found: '模型不可用', model_method_unsupported: '模型不支持所需接口', rate_limited: '限流',
  quota_exhausted: '额度不足', key_budget_exhausted: '密钥预算已用尽', bad_request: '请求被拒',
  upstream_error: '上游错误', timeout: '超时', http_error: '请求异常', probe_endpoint_unsupported: '探活端点不支持',
  probe_request_rejected: '探活请求被拒', invalid_probe_response: '探活响应格式异常',
  empty_model_list: '模型列表为空', incomplete_model_list: '模型列表未列全',
  unexpected_redirect: '探活端点发生重定向', unknown: '未判定',
};

export const inconclusiveVerdicts = new Set([
  'unknown', 'probe_endpoint_unsupported', 'probe_request_rejected', 'invalid_probe_response',
  'empty_model_list', 'incomplete_model_list', 'unexpected_redirect',
]);

export const modelMethods = {models_list: '模型列表', count_tokens: '输入 token 计数', model_detail: '模型详情'};
export const checkLabels = {network: '网络', auth: '鉴权', model: '模型', account: '账户'};

export function color(item) {
  if (item?.verdict === 'not_configured') return 'not_configured';
  if (!item || inconclusiveVerdicts.has(item.verdict) || item.severity === 'unknown') return 'unknown';
  if (item.severity === 'warn' || item.verdict === 'rate_limited') return 'warn';
  return item.ok === true ? 'green' : item.ok === false ? 'red' : 'unknown';
}

export function pathStatus(item) {
  const status = color(item);
  const label = verdicts[item?.verdict] || (item ? '未判定' : '无记录');
  if (status !== 'green') return {status, label, available: status === 'warn' && item?.models_ok > 0};
  const models = Object.values(item.models || {});
  const total = item.models_total ?? models.length;
  const available = item.models_ok ?? models.filter(model => color(model) === 'green').length;
  if (total > 0 && available === 0) {
    const reason = item.checks?.model?.verdict;
    return {status: 'unknown', label: inconclusiveVerdicts.has(reason) ? verdicts[reason] : verdicts.unknown};
  }
  if (available > 0 && available < total) return {status: 'warn', label: '部分可用', available: true};
  return {status, label, available: true};
}

export function checkStatus(item) {
  const label = verdicts[item?.verdict] || '未判定';
  return [label, item?.status ? 'HTTP ' + item.status : ''].filter(Boolean).join(' · ');
}

export function modelCell(item) {
  const status = color(item);
  const glyph = {green: '✓', red: '×', warn: '!', not_configured: '–', unknown: '·'}[status];
  const title = [checkStatus(item), modelMethods[item?.method]].filter(Boolean).join(' · ');
  return `<span class="model-state ${status}" title="${escape(title)}">${glyph}</span>`;
}

export function pathRouteId(provider, key, info) {
  if (info?.route_id) return canonicalRouteId(provider, info.route_id);
  const lower = String(key || '').trim().toLowerCase();
  if (provider === 'openrouter') {
    if (lower === 'decisions' || lower.includes('decision')) return 'decisions';
    if (['native', 'official', 'openrouter', 'openrouter native', 'openrouter official'].includes(lower)) return 'native';
  }
  return canonicalRouteId(provider, key);
}

export function pathDisplayName(provider, key, info) {
  const routeId = pathRouteId(provider, key, info);
  if (provider === 'openrouter') {
    if (routeId === 'decisions') return info?.display_name || 'OpenRouter Decisions';
    if (routeId === 'native') return info?.display_name || 'OpenRouter Native';
  }
  if (provider === 'gemini' && ['gemini proxy', 'codeyu'].includes(String(info?.display_name || key).trim().toLowerCase())) {
    return 'Codeyu';
  }
  if (provider === 'gemini' && String(key).trim() === 'Gemini Proxy') return 'Codeyu';
  return info?.display_name || key;
}

export function findHistoryPath(sample, provider, key, info) {
  const paths = sample?.providers?.[provider]?.paths || {};
  const wantedId = pathRouteId(provider, key, info);
  const wantedName = pathDisplayName(provider, key, info);
  for (const [candidate, candidateInfo] of Object.entries(paths)) {
    if (pathRouteId(provider, candidate, candidateInfo) === wantedId) return candidateInfo;
    if (pathDisplayName(provider, candidate, candidateInfo) === wantedName) return candidateInfo;
  }
  return undefined;
}

export function findOpenRouterPath(latest, wanted) {
  const paths = latest?.providers?.openrouter?.paths || {};
  for (const [key, info] of Object.entries(paths)) {
    if (pathRouteId('openrouter', key, info) === wanted) return {key, info};
  }
  return null;
}
