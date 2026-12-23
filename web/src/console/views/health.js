// SPDX-License-Identifier: AGPL-3.0-only
import {$, escape} from '../core.js';
import {state} from '../store.js';
import {canonicalRouteId, decisionModels, orderedRouteIds, providerLabel, routeLabel} from '../domain.js';
import {checkLabels, checkStatus, color, findHistoryPath, modelCell, pathDisplayName, pathRouteId, pathStatus, verdicts} from '../probe.js';

const time = value => value
  ? new Date(value).toLocaleString('zh-CN', {hour12: false, timeZone: 'Asia/Shanghai'})
  : '尚无记录';

function callCountCell(count, kind, maxCount) {
  const width = 100 * count / maxCount;
  const bar = count > 0 ? `<span class="call-count-bar" style="width:${width}%"></span>` : '';
  return `<td><div class="call-count ${kind}"><span class="call-count-value">${count}</span><span class="call-count-track" aria-hidden="true">${bar}</span></div></td>`;
}

function renderCallStats(calls, compareProviders) {
  const labelsByProvider = Object.fromEntries((state.config?.providers || []).map(provider => [provider.key, provider.label]));
  const entries = Object.entries(calls.providers || {})
    .filter(([provider]) => provider !== 'decision')
    .sort(compareProviders)
    .flatMap(([provider, routes]) => {
      const rank = new Map(orderedRouteIds(state.config, provider).map((id, index) => [id, index]));
      const routeRank = route => rank.get(canonicalRouteId(provider, route)) ?? Infinity;
      return Object.entries(routes || {})
        .sort(([a], [b]) => routeRank(a) - routeRank(b) || a.localeCompare(b))
        .map(([route, stats]) => ({
          provider,
          route: canonicalRouteId(provider, route),
          calls: Number(stats?.calls) || 0,
          success: Number(stats?.success) || 0,
          failure: Number(stats?.failure) || 0,
        }));
    });
  const maxCount = entries.reduce((max, item) => Math.max(max, item.calls, item.success, item.failure), 1);
  const window = Number(calls.window);
  const title = window > 0 ? `最近 ${window} 次通路调用` : '通路调用（旧统计口径）';
  const note = window > 0
    ? '所有厂商共用一个统计窗口，按厂商及通路配置顺序显示。'
    : '当前快照仍按厂商分别取样，等待下次探活更新。';
  const rows = entries.map(item => `<tr>
      <td>${escape(labelsByProvider[item.provider] || item.provider)}</td>
      <td>${escape(routeLabel(item.provider, item.route, true))}</td>
      ${callCountCell(item.calls, 'total', maxCount)}
      ${callCountCell(item.success, 'green', maxCount)}
      ${callCountCell(item.failure, 'red', maxCount)}
    </tr>`).join('');
  return `<section class="panel call-stats"><div class="panel-header"><div><h2>${title} · 共 ${Number(calls.sample_size) || 0} 次</h2><p>${note}只发布厂商、代理/官方和计数，不包含模型输入、回复或密钥。</p></div><small>更新于 ${time(calls.generated_at_utc)}</small></div><div class="table-scroll"><table><thead><tr><th>厂商</th><th>代理 / 官方</th><th>调用</th><th>成功</th><th>失败</th></tr></thead><tbody>${rows || '<tr><td colspan="5">当前窗口暂无调用</td></tr>'}</tbody></table></div></section>`;
}

function renderDecisionStats(calls) {
  const order = decisionModels(state.config).map(model => model.id);
  const rank = slug => {
    const index = order.indexOf(slug);
    return index >= 0 ? index : (slug.startsWith('gpt-') ? order.length : order.length + 1);
  };
  const entries = Object.entries(calls.providers?.decision || {})
    .sort(([a], [b]) => rank(a) - rank(b) || a.localeCompare(b));
  if (!entries.length) return '';
  const decisionRate = (stats, dimension) => {
    const detail = stats?.dimensions?.[dimension] || {};
    const total = Number(detail.success) || 0;
    const adopted = Number(detail.adopted) || 0;
    if (!total) return '–';
    const pct = Math.round(1000 * adopted / total) / 10;
    return `<span title="${adopted}/${total}">${pct}% <small>(${adopted}/${total})</small></span>`;
  };
  const rows = entries.map(([model, stats]) => `<tr>
      <td>${escape(model)}</td>
      <td>${Number(stats?.calls) || 0}</td>
      <td>${Number(stats?.success) || 0}</td>
      <td>${Number(stats?.failure) || 0}</td>
      <td>${decisionRate(stats, 'noul')}</td>
      <td>${decisionRate(stats, 'choice')}</td>
      <td>${decisionRate(stats, 'score')}</td>
    </tr>`).join('');
  return `<section class="panel decision-stats"><div class="panel-header"><div><h2>决策模型统计</h2><p>按模型统计调用连通/失败次数，以及成功回复中二元判断（noul）、选择（choice）、打分（score）结果的最终被采信率。</p></div></div><div class="table-scroll"><table><thead><tr><th>决策模型</th><th>调用</th><th>成功</th><th>失败</th><th>二元采信率</th><th>选择采信率</th><th>打分采信率</th></tr></thead><tbody>${rows}</tbody></table></div></section>`;
}

export function renderHealth() {
  const result = state.health;
  const data = result?.latest;
  const calls = result?.calls;
  if (!data) {
    $('health').innerHTML = '<div class="empty-state"><strong>等待 RP-Core 首次探活</strong>结果来自 RP-Core Actions 中的当前实例环境。<br>管理员登录后可手动触发；定时任务每 6 小时运行一次。</div>';
    return;
  }
  const all = Object.values(data.providers || {}).flatMap(provider => Object.values(provider.paths || {}));
  const counts = {green: 0, warn: 0, red: 0, not_configured: 0, unknown: 0};
  all.forEach(path => { counts[pathStatus(path).status]++; });
  const tiles = [
    ['green', '可用通路', '✓', '模型检查通过'],
    ['warn', '需关注', '!', '部分可用或探活告警'],
    ['red', '不可用通路', '×', '鉴权、网络或模型检查失败'],
    ['unknown', '未判定通路', '·', '模型可用性待确认'],
    ['not_configured', '未配置通路', '–', '尚未配置对应凭据'],
  ];
  const age = Date.now() - new Date(data.generated_at_utc).getTime();
  const stale = age > 26 * 3600000;
  const mismatch = state.configHash && data.config_sha256 !== state.configHash;
  const reportUrl = `https://github.com/${state.session.repository}/actions/runs/${data.run_id}`;
  let html = `<div class="summary-grid">${tiles.map(([key, title, glyph, note]) => `<div class="stat-card"><span class="stat-label">${title}</span><span class="stat-icon ${key}">${glyph}</span><div class="stat-number ${key}">${counts[key]}</div><small>${note}</small></div>`).join('')}</div>`;
  html += `<div class="health-meta"><span><span class="status-dot"></span>凭据来源 <strong>RP-Core Actions / ${escape(data.instance_id)}</strong></span><span>${stale ? '⚠ 结果已过期 · ' : ''}${mismatch ? '⚠ 等待新配置探活 · ' : ''}更新于 ${time(data.generated_at_utc)} (UTC+8)</span><a href="${escape(reportUrl)}" target="_blank" rel="noreferrer">查看本次运行 ↗</a></div>`;

  const providerRank = new Map((state.config?.providers || []).map((provider, index) => [provider.key, index]));
  const compareProviders = ([a], [b]) => (providerRank.get(a) ?? Infinity) - (providerRank.get(b) ?? Infinity) || a.localeCompare(b);
  if (calls) {
    html += renderCallStats(calls, compareProviders);
    html += renderDecisionStats(calls);
  }

  html += '<div class="section-heading"><div><h2>模型 × 通路</h2><p>非生成检查 · 只验证可达性、鉴权和模型支持，不代表真实生成质量。OpenRouter 原生与决策专用通路独立显示。</p></div><div class="legend"><span><i style="background:var(--ok)"></i>可用</span><span><i style="background:var(--warn-mark)"></i>部分可用 / 告警</span><span><i style="background:var(--bad)"></i>不可用</span><span><i style="background:var(--unknown)"></i>未判定</span></div></div>';
  if (stale || mismatch) {
    html += '<div class="hint">过期结果或与当前模型配置不一致的结果不会用于阻断运行时通路。可触发新探活后再检查。</div>';
  }
  const providerEntries = Object.entries(data.providers || {}).sort(compareProviders);
  const samples = (result.history || []).slice(-32);
  for (const [provider, item] of providerEntries) {
    const models = [...new Set(Object.values(item.paths || {}).flatMap(path => Object.keys(path.models || {})))];
    const label = providerLabel(state.config, provider);
    const paths = Object.entries(item.paths || {}).map(([name, path]) => ({name, path, ...pathStatus(path)}));
    const availablePaths = paths.filter(path => path.available).length;
    html += `<details class="provider-card" open><summary><span class="provider-logo">${escape(label.slice(0, 1))}</span><span class="provider-name">${escape(label)}</span><span class="provider-meta"><span class="count">${item.models_ok ?? '–'} / ${item.models_total ?? '–'} 模型可用</span><span class="${availablePaths ? 'green' : 'muted'}">${availablePaths} / ${paths.length} 通路可用</span></span></summary><div class="table-scroll"><table><thead><tr><th>运行通路</th><th>当前状态</th><th>响应时间</th><th>最近 ${Math.min((result.history || []).length, 32)} 次检查</th>${models.map(model => `<th class="model-head" title="${escape(model)}">${escape(model)}</th>`).join('')}</tr></thead><tbody>`;
    for (const {name, path, status, label: statusLabel} of paths) {
      const strip = samples.map(sample => {
        const current = sample.generated_at_utc === data.generated_at_utc && (sample.run_id == null || sample.run_id === data.run_id);
        const checked = current ? {status, label: statusLabel} : pathStatus(findHistoryPath(sample, provider, name, path));
        return `<span class="history-cell ${checked.status}" title="${time(sample.generated_at_utc)} · ${escape(checked.label)}"></span>`;
      }).join('');
      const details = Object.entries(checkLabels)
        .filter(([key]) => path.checks?.[key])
        .map(([key, label]) => label + ' · ' + checkStatus(path.checks[key])).join('\n');
      const routeRole = provider === 'openrouter' && pathRouteId(provider, name, path) === 'decisions'
        ? ' · 决策专用'
        : provider === 'openrouter' && pathRouteId(provider, name, path) === 'native'
          ? ' · 厂商原生'
          : '';
      html += `<tr><td class="path-name">${escape(pathDisplayName(provider, name, path))}${escape(routeRole)}</td><td><span class="pill ${status}" title="${escape(details)}">${escape(statusLabel)}</span></td><td class="latency">${path.latency_ms === null || path.latency_ms === undefined ? '–' : Math.round(path.latency_ms) + ' ms'}</td><td><div class="history-strip">${strip}</div></td>${models.map(model => `<td>${modelCell(path.models?.[model])}</td>`).join('')}</tr>`;
    }
    html += '</tbody></table></div></details>';
  }
  $('health').innerHTML = html;
}
