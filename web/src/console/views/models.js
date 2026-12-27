// SPDX-License-Identifier: AGPL-3.0-only
import {$, bindValueEvents, DECISION_TYPES, escape, MODEL_TIERS, options} from '../core.js';
import {editable, markDirty, message, refresh, state} from '../store.js';
import {
  compareModels, decisionTypesFor, deleteProxyMappingsForModel, detachFromRegularReferences,
  modelUsage, nextDecisionOrder, renameModelReferences,
} from '../domain.js';

function readField(input, key) {
  if (input.type === 'checkbox') return input.checked;
  if (input.type === 'number') {
    if (input.value === '' && key === 'order') return null;
    const value = Number(input.value);
    return Number.isFinite(value) ? value : 0;
  }
  return input.value;
}

function capabilityBadges(model) {
  if (!model.decision) return '<span class="muted">—</span>';
  const types = decisionTypesFor(model);
  if (!types.length) return '<span class="pill red">未配置</span>';
  return types.map(type => `<span class="capability-tag">${escape(type)}</span>`).join(' ');
}

function modelRow(config, model, index, disabled) {
  const fixedProvider = model.decision
    ? [...new Set(['openrouter', model.provider])]
    : config.providers.map(provider => provider.key);
  const providerSelect = `<select data-field="provider" aria-label="模型厂商 ${index + 1}"${disabled || model.decision ? ' disabled' : ''}${model.decision ? ' title="决策模型固定登记在 OpenRouter"' : ''}>${options(fixedProvider, model.provider)}</select>`;
  return `<tr data-model="${index}" data-model-id="${escape(model.id)}" data-decision-row="${model.decision ? 'true' : 'false'}">
    <td><input class="model-id" aria-label="模型 ID ${index + 1}" data-field="id" value="${escape(model.id)}"${disabled}></td>
    <td>${providerSelect}</td>
    <td><select data-field="tier" aria-label="模型档位 ${index + 1}"${disabled}>${options(MODEL_TIERS, model.tier)}</select></td>
    <td><input type="number" step="0.1" min="0" data-field="generation" aria-label="模型代际 ${index + 1}" value="${model.generation}"${disabled}></td>
    <td><input type="number" min="0" data-field="order" aria-label="模型顺序 ${index + 1}" value="${model.order ?? ''}" placeholder="自动"${disabled}></td>
    <td><input type="checkbox" data-field="in_chain" aria-label="进入主链 ${index + 1}"${model.in_chain ? ' checked' : ''}${disabled || model.decision ? ' disabled title="决策模型不进入普通主链"' : ''}></td>
    <td><input type="checkbox" data-field="vision" aria-label="支持视觉 ${index + 1}"${model.vision ? ' checked' : ''}${disabled || model.decision ? ' disabled title="决策模型不使用视觉能力"' : ''}></td>
    <td><input type="checkbox" data-field="decision" aria-label="决策模型 ${index + 1}"${model.decision ? ' checked' : ''}${disabled}></td>
    <td data-decision-capabilities="${escape(model.id)}">${capabilityBadges(model)}</td>
    <td><input class="model-note" data-field="note" aria-label="模型备注 ${index + 1}" value="${escape(model.note)}"${disabled}></td>
    <td><button class="button secondary danger" data-delete-model="${index}"${disabled}>移除</button></td>
  </tr>`;
}

export function renderModels() {
  if (!state.config) return;
  const disabled = editable() ? '' : ' disabled';
  const config = state.config;
  const query = state.search.toLowerCase();
  const rows = config.models.map((model, index) => [model, index])
    .filter(([model]) => `${model.id} ${model.note} ${model.provider} ${model.decision ? 'decision 决策' : 'native'}`.toLowerCase().includes(query))
    .sort(([a], [b]) => compareModels(a, b));
  const groups = new Map();
  for (const row of rows) {
    const key = row[0].provider;
    if (!groups.has(key)) groups.set(key, []);
    groups.get(key).push(row);
  }
  const sections = config.providers.map(provider => {
    const list = groups.get(provider.key) || [];
    if (query && !list.length) return '';
    const body = list.length
      ? list.map(([model, index]) => modelRow(config, model, index, disabled)).join('')
      : '<tr><td colspan="11" class="empty">该厂商没有登记模型</td></tr>';
    return `<div class="provider-card" data-provider-models="${escape(provider.key)}"><div class="model-group-head"><h3 class="model-group-title">${escape(provider.label)}<span class="count">${list.length}</span></h3><button class="button secondary" data-add-model-provider="${escape(provider.key)}"${disabled}>＋ 新增模型</button></div><div class="table-scroll"><table class="model-table"><thead><tr><th>模型 ID</th><th>厂商</th><th>档位</th><th>代际</th><th>顺序</th><th>主链</th><th>视觉</th><th>决策</th><th>决策能力</th><th>备注</th><th></th></tr></thead><tbody>${body}</tbody></table></div></div>`;
  }).filter(Boolean).join('');

  $('models').innerHTML = `<div class="hint">这份注册表同时驱动完整运行时、探活和调用统计。代际越高越优先；同代际按 Max → Pro → Flash → Lite，显式顺序优先于自动排序。<br>OpenRouter 同时有两种身份：模型注册表中的「厂商」（承载 Dolphin 等原生模型与决策模型），以及代理映射/通路中的「代理供应商」（承载其他厂商模型的容灾）。勾选「决策」会把模型固定为 OpenRouter 专用决策模型，并自动移出普通对话链、任务与代理映射。</div><div class="toolbar"><input id="model-search" type="search" placeholder="搜索模型名称、厂商或备注" value="${escape(state.search)}" aria-label="搜索模型"></div>${sections || '<div class="hint">没有匹配的模型。</div>'}`;

  $('model-search').oninput = event => {
    state.search = event.target.value;
    const position = event.target.selectionStart;
    renderModels();
    $('model-search').focus();
    $('model-search').setSelectionRange(position, position);
  };

  $('models').querySelectorAll('[data-add-model-provider]').forEach(button => {
    button.onclick = () => {
      const provider = button.dataset.addModelProvider;
      let serial = config.models.length + 1;
      while (config.models.some(model => model.id === `new-model-${serial}`)) serial++;
      config.models.push({
        id: `new-model-${serial}`,
        provider,
        tier: 'flash',
        generation: 0,
        note: '',
        in_chain: provider !== 'openrouter',
        vision: false,
        order: null,
        decision: false,
        decision_types: [],
      });
      state.search = '';
      refresh('models', 'decisions', 'routing', 'paths', 'model_routes', 'tasks');
      markDirty();
    };
  });

  $('models').querySelectorAll('[data-field]').forEach(input => {
    const handler = () => {
      const model = config.models[Number(input.closest('[data-model]').dataset.model)];
      const key = input.dataset.field;
      const previous = model[key];
      model[key] = readField(input, key);
      if (key === 'id') {
        renameModelReferences(config, previous, model.id);
        refresh('decisions', 'routing', 'model_routes', 'tasks');
      } else if (key === 'provider') {
        if (!model.decision && model.provider === 'openrouter') deleteProxyMappingsForModel(config, model.id);
        refresh('models', 'decisions', 'routing', 'paths', 'model_routes', 'tasks');
      } else if (key === 'decision') {
        if (model.decision) {
          detachFromRegularReferences(config, model.id);
          model.provider = 'openrouter';
          model.in_chain = false;
          model.vision = false;
          if (!(model.decision_types || []).length) model.decision_types = [...DECISION_TYPES];
          if (model.order == null) model.order = nextDecisionOrder(config);
        } else {
          model.decision_types = [];
        }
        refresh('models', 'decisions', 'routing', 'paths', 'model_routes', 'tasks');
      }
      markDirty();
    };
    bindValueEvents(input, handler);
  });

  $('models').querySelectorAll('[data-delete-model]').forEach(button => {
    button.onclick = () => {
      const index = Number(button.dataset.deleteModel);
      const model = config.models[index];
      if (!model) return;
      const usage = modelUsage(config, model.id);
      if (usage.length) {
        message(`该模型仍被引用：${usage.join('、')}。请先移除引用再删除。`, 'error');
        return;
      }
      config.models.splice(index, 1);
      refresh('models', 'decisions', 'routing', 'paths', 'model_routes', 'tasks');
      markDirty();
    };
  });
}
