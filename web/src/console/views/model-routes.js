// SPDX-License-Identifier: AGPL-3.0-only
import {$, escape, options} from '../core.js';
import {editable, markDirty, message, refresh, state} from '../store.js';
import {eligibleProxyModels} from '../domain.js';

const routeProviderLabels = {openrouter: 'OpenRouter 代理映射', mumu: 'MUMU 代理映射', rapidapi: 'RapidAPI.cc 代理映射'};
const routeProviderNotes = {
  openrouter: 'OpenRouter 作为代理供应商时，只把「其他厂商的普通模型」改写为 OpenRouter slug（例如 claude-opus-5-5 → anthropic/claude-opus-5.5）。OpenRouter 原生模型（Dolphin 等）和决策模型直接使用自身 ID，不进入此表。',
  mumu: 'MUMU 代理只改写 DeepSeek / Gemini 的模型名（例如 deepseek-flash → deepseek-v4.1-flash）。',
  rapidapi: 'RapidAPI.cc 改写 Gemini / DeepSeek 的模型名（例如 gemini-helium → gemini-4-helium、deepseek-flash → deepseek-v4.1-flash）；Gemini 走 Google 原生协议（参与音视频输入），DeepSeek 走 OpenAI 兼容协议。',
};

export function renderModelRoutes() {
  if (!state.config) return;
  const config = state.config;
  const disabled = editable() ? '' : ' disabled';
  const routes = config.provider_model_routes || (config.provider_model_routes = {});
  const names = [...new Set(['openrouter', 'mumu', 'rapidapi', ...Object.keys(routes)])];

  const sections = names.map(provider => {
    const mapping = routes[provider] || {};
    const entries = Object.entries(mapping);
    const eligible = eligibleProxyModels(config, provider);
    const eligibleIds = eligible.map(model => model.id);
    const rows = entries.map(([source, target], index) => {
      const usedElsewhere = new Set(entries.map(([candidate]) => candidate).filter(candidate => candidate !== source));
      const choices = [...new Set([source, ...eligibleIds.filter(id => !usedElsewhere.has(id))])];
      return `<tr data-model-route="${escape(provider)}" data-route-row="${index}"><td><select data-route-field="source" data-route-provider="${escape(provider)}" data-route-index="${index}" aria-label="代理映射 ${escape(provider)} 模型 ${index + 1}"${disabled}>${options(choices, source)}</select></td><td><input class="route-target" data-route-field="target" data-route-provider="${escape(provider)}" data-route-index="${index}" aria-label="代理映射 ${escape(provider)} 目标 ${index + 1}" value="${escape(target)}"${disabled}></td><td><button class="button secondary danger" data-delete-route="${escape(provider)}" data-route-index="${index}"${disabled}>移除</button></td></tr>`;
    }).join('');
    const title = routeProviderLabels[provider] || `${provider} 代理映射`;
    return `<div class="provider-card" data-model-route-card="${escape(provider)}"><div class="model-group-head"><h3 class="model-group-title">${escape(title)}<span class="count">${entries.length}</span></h3><button class="button secondary" data-add-route="${escape(provider)}"${disabled}>＋ 新增映射</button></div><p class="hint">${escape(routeProviderNotes[provider] || '进入该供应商通路时改写模型名。')}</p><div class="table-scroll"><table class="model-table"><thead><tr><th>注册表模型 ID</th><th>供应商侧模型名</th><th></th></tr></thead><tbody>${rows || '<tr><td colspan="3" class="empty">该供应商暂无模型名映射</td></tr>'}</tbody></table></div></div>`;
  }).join('');

  $('model_routes').innerHTML = `<div class="identity-banner"><div><strong>只改「代理通路」的模型名</strong><p>模型注册表中的 ID 始终是正常调用名。OpenRouter 同时拥有两个身份：作为厂商时的原生/决策模型使用自身 ID；作为代理供应商时，只有其他厂商的模型需要映射成 OpenRouter slug。</p></div></div><div class="hint">模型名映射与「供应商通路」的启用/顺序相互独立：可以先写好映射，再单独决定该厂商是否启用 OpenRouter 容灾；反之亦然。</div>${sections}`;

  $('model_routes').querySelectorAll('[data-add-route]').forEach(button => {
    button.onclick = () => {
      const provider = button.dataset.addRoute;
      const mapping = routes[provider] || (routes[provider] = {});
      const candidate = eligibleProxyModels(config, provider).find(model => !Object.prototype.hasOwnProperty.call(mapping, model.id));
      if (!candidate) {
        message('没有可新增映射的合格模型。', 'error');
        return;
      }
      mapping[candidate.id] = candidate.id;
      refresh('model_routes');
      markDirty();
    };
  });

  $('model_routes').querySelectorAll('[data-delete-route]').forEach(button => {
    button.onclick = () => {
      const provider = button.dataset.deleteRoute;
      const entries = Object.entries(routes[provider] || {});
      entries.splice(Number(button.dataset.routeIndex), 1);
      routes[provider] = Object.fromEntries(entries);
      refresh('model_routes');
      markDirty();
    };
  });

  $('model_routes').querySelectorAll('[data-route-field]').forEach(element => {
    const handler = () => {
      const provider = element.dataset.routeProvider;
      const entries = Object.entries(routes[provider] || {});
      const index = Number(element.dataset.routeIndex);
      if (!entries[index]) return;
      const [source, target] = entries[index];
      entries[index] = element.dataset.routeField === 'source'
        ? [element.value, target]
        : [source, element.value];
      routes[provider] = Object.fromEntries(entries);
      if (element.dataset.routeField === 'source') refresh('model_routes');
      markDirty();
    };
    if (element.tagName === 'SELECT') element.onchange = handler;
    else element.oninput = element.onchange = handler;
  });
}
