// SPDX-License-Identifier: AGPL-3.0-only
import {$, escape, options, TASK_SPECS} from '../core.js';
import {editable, markDirty, refresh, state} from '../store.js';
import {
  derivedTaskModel, nativeOpenRouterModels, nsfwResponseOrder,
  providerLabel, taskChoices, taskProviders,
} from '../domain.js';

function taskOption(model, selected, showProvider = false) {
  const suffix = showProvider ? ` · ${providerLabel(state.config, model.provider)}` : '';
  return `<option value="${escape(model.id)}"${model.id === selected ? ' selected' : ''}>${escape(model.id)} · ${escape(model.tier)} · ${escape(model.generation)}${escape(suffix)}</option>`;
}

export function renderTasks() {
  if (!state.config) return;
  const config = state.config;
  const disabled = editable() ? '' : ' disabled';
  const overrides = config.task_models || (config.task_models = {});

  const gptFallbackTasks = new Set(['pre_routing', 'review']);
  const primary = TASK_SPECS
    .filter(([key]) => gptFallbackTasks.has(key))
    .map(([key, label]) => {
      const derived = derivedTaskModel(config, key);
      const current = overrides[key];
      return `<label class="field">${label}<select data-task-primary="${key}" aria-label="${label}"${disabled}><option value="">默认（自动派生）· ${escape(derived)}</option>${taskChoices(config, key).map(model => taskOption(model, current)).join('')}</select><small>当前 GPT 兜底：${escape(current || derived)}${current ? '（显式覆盖）' : '（自动派生）'}</small></label>`;
    }).join('');

  const taskRows = TASK_SPECS
    .filter(([key]) => !gptFallbackTasks.has(key))
    .map(([key, label]) => {
    const derived = derivedTaskModel(config, key);
    const current = overrides[key];
    const multi = taskProviders(key).length > 1;
    return `<tr data-task-row="${key}"><td>${label}<small>${key}</small></td><td>${current ? `<code>${escape(current)}</code>` : `默认（自动派生）<small>${escape(derived)}</small>`}</td><td><select data-task-select="${key}" aria-label="${label}"${disabled}><option value="">默认（自动派生）· ${escape(derived)}</option>${taskChoices(config, key).map(model => taskOption(model, current, multi)).join('')}</select></td></tr>`;
  }).join('');

  const modelOf = id => config.models.find(model => model.id === id);
  const nsfwModels = nsfwResponseOrder(config).map(modelOf).filter(Boolean);
  const rewritePrimary = overrides.nsfw_rewrite || derivedTaskModel(config, 'nsfw_rewrite');
  const openrouterPrimary = nativeOpenRouterModels(config)[0]?.id || '（未注册原生模型）';
  const nsfwPanel = `<div class="panel" data-nsfw-group><div class="panel-header"><div><h2>NSFW 响应组（独立于主对话链）</h2><p>NSFW 回合先按此组逐模型尝试，每个模型轮转完自己的全部启用通路后才换下一个模型。这里只取 MagmaRouter、OpenRouter 原生普通模型（例如 Dolphin）与 Grok；决策模型绝不会进入此组。组内三者平等，整组失败后才回落同档位主对话链。</p></div></div><div class="chain">${nsfwModels.length ? nsfwModels.map((model, index) => `<div class="chain-item"><span class="chain-index">${String(index + 1).padStart(2, '0')}</span><code>${escape(model.id)}</code><span class="provider-tag">${escape(providerLabel(config, model.provider))}</span></div>`).join('') : '<div class="chain-empty">当前没有 MagmaRouter / OpenRouter / Grok 普通模型。</div>'}</div><p class="route-description">NSFW 改写辅助链：<code>${escape(rewritePrimary)}</code>（MagmaRouter）与 OpenRouter 原生模型 <code>${escape(openrouterPrimary)}</code> 相互独立；与 Grok 无关，仅用于 NSFW 内容处理。</p></div>`;

  $('tasks').innerHTML = `<div class="identity-banner"><div><strong>辅助任务与 NSFW 响应组</strong><p>这里管理的是普通生成/辅助模型覆盖与 NSFW 普通模型组；OpenRouter Decisions 专用决策链在「决策模型」页单独控制，不会出现在这些下拉列表中。</p></div></div>
    <div class="panel"><div class="panel-header"><div><h2>前置路由与后置审查（GPT 兜底）</h2><p>两项任务先按「决策模型」页的专用决策链尝试（Perplexity → Celeris → Gemini 等）；这里只控制专用链全部失败后的 GPT 兜底模型，且只接受 GPT 模型。留空表示默认（自动派生），保存时移除对应键。</p></div></div><div class="field-grid">${primary}</div></div>
    ${nsfwPanel}
    <div class="panel"><div class="panel-header"><div><h2>辅助模型版本</h2><p>覆盖各普通辅助任务的首选模型；未覆盖时按运行时规则自动派生（长期记忆总结派生自 DeepSeek Pro，长期记忆整理派生自 DeepSeek Flash，关系反思派生自 Claude Flash）。前置路由与后置审查的 GPT 兜底模型在上方单独设置；NSFW 响应组首选可从 MagmaRouter / OpenRouter 原生 / Grok 普通模型中任选。</p></div></div><div class="table-scroll"><table class="task-table"><thead><tr><th>任务</th><th>当前版本</th><th>覆盖模型</th></tr></thead><tbody>${taskRows}</tbody></table></div></div>`;

  $('tasks').querySelectorAll('[data-task-primary],[data-task-select]').forEach(select => {
    select.onchange = () => {
      const task = select.dataset.taskPrimary || select.dataset.taskSelect;
      if (select.value) overrides[task] = select.value;
      else delete overrides[task];
      refresh('tasks', 'routing');
      markDirty();
    };
  });
}
