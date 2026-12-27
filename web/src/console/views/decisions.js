// SPDX-License-Identifier: AGPL-3.0-only
import {$, bindValueEvents, DECISION_TYPES, escape} from '../core.js';
import {editable, markDirty, message, refresh, state} from '../store.js';
import {
  decisionModels, decisionPathEnabled, decisionTypesFor, modelUsage, nextDecisionOrder,
  renameModelReferences, reorderDecisions, setDecisionPathEnabled,
} from '../domain.js';
import {findOpenRouterPath, modelCell, pathStatus} from '../probe.js';

function healthForModel(pathInfo, modelId) {
  const item = pathInfo?.models?.[modelId];
  return item ? modelCell(item) : '<span class="model-state unknown" title="尚无可用的模型级探活结果">·</span>';
}

function renderDecisionHealth() {
  const found = findOpenRouterPath(state.health?.latest, 'decisions');
  if (!found) {
    return '<div class="hint">当前探活快照还没有 OpenRouter Decisions 通路结果。启用决策通路后重新运行探活即可看到逐模型检查。</div>';
  }
  const status = pathStatus(found.info);
  return `<div class="identity-health"><span class="pill ${status.status}">${escape(status.label)}</span><span class="muted">${found.info.models_ok ?? '–'} / ${found.info.models_total ?? '–'} 模型可用 · 只影响 Decisions 专用通路</span></div>`;
}

export function renderDecisions() {
  if (!state.config) return;
  const config = state.config;
  const disabled = editable() ? '' : ' disabled';
  const models = decisionModels(config);
  const enabled = decisionPathEnabled(config);
  const found = findOpenRouterPath(state.health?.latest, 'decisions');
  const pathInfo = found?.info || null;

  const rows = models.map((model, index) => {
    const types = new Set(decisionTypesFor(model));
    const capabilityInputs = DECISION_TYPES.map(type => `<label class="capability-toggle" title="该模型是否支持 ${type} 决策"><input type="checkbox" data-decision-type="${type}"${types.has(type) ? ' checked' : ''}${disabled}>${escape(type)}</label>`).join('');
    return `<div class="chain-item decision-item" data-decision-row="${index}" data-decision-id="${escape(model.id)}">
      <span class="chain-index">${String(index + 1).padStart(2, '0')}</span>
      <input class="model-id" data-decision-field="id" aria-label="决策模型 ID ${index + 1}" value="${escape(model.id)}"${disabled}>
      <input class="model-note" data-decision-field="note" aria-label="决策模型备注 ${index + 1}" value="${escape(model.note)}" placeholder="备注"${disabled}>
      <span class="decision-capabilities">${capabilityInputs}</span>
      ${healthForModel(pathInfo, model.id)}
      <button data-decision-move="${index}" data-direction="-1" aria-label="上移 ${escape(model.id)}"${index === 0 || !editable() ? ' disabled' : ''}>↑</button>
      <button data-decision-move="${index}" data-direction="1" aria-label="下移 ${escape(model.id)}"${index === models.length - 1 || !editable() ? ' disabled' : ''}>↓</button>
      <button class="button secondary danger" data-remove-decision="${index}"${disabled}>移除</button>
    </div>`;
  }).join('');

  $('decisions').innerHTML = `<div class="identity-banner"><div><strong>OpenRouter Decisions 专用链</strong><p>仅服务 noul、choice、score 结构化决策请求。它与 OpenRouter 原生模型（如 Dolphin）以及「其他厂商 → OpenRouter」代理容灾完全独立：这里的开关、排序、能力与探活不会影响另外两者。</p></div><a class="button secondary compact" href="#paths">查看供应商通路 ↗</a></div>
  <section class="panel" data-decision-panel>
    <div class="panel-header"><div><h2>决策专用通路</h2><p>关闭后，运行时不会调用任何 OpenRouter Decisions 专用模型，仍可回落到通用 GPT 决策模型。</p></div></div>
    <div class="decision-controls"><label class="route-enable"><input type="checkbox" id="decision-path-enabled"${enabled ? ' checked' : ''}${disabled}>启用 Decisions 专用通路</label><button class="button secondary" id="add-decision-model"${disabled}>＋ 新增决策模型</button></div>
    ${renderDecisionHealth()}
    <div class="decision-list">${rows || '<div class="empty">暂无决策模型。可在上方直接新增，或在模型注册表把 OpenRouter 模型勾选为「决策」。</div>'}</div>
  </section>
  <div class="hint">模型按「顺序」从小到大依次尝试，不支持当前层所需全部能力的模型会自动跳过。决策模型固定使用 OpenRouter 提供商、不进入普通对话链/任务/视觉，也不会出现在代理映射表里。</div>`;

  $('decision-path-enabled').onchange = event => {
    setDecisionPathEnabled(config, event.target.checked);
    refresh('decisions', 'paths', 'routing');
    markDirty();
  };

  $('add-decision-model').onclick = () => {
    let serial = models.length + 1;
    while (config.models.some(model => model.id === `new-decision-model-${serial}`)) serial++;
    const id = `new-decision-model-${serial}`;
    config.models.push({
      id,
      provider: 'openrouter',
      tier: 'pro',
      generation: 0,
      note: '新决策模型',
      in_chain: false,
      vision: false,
      order: nextDecisionOrder(config),
      decision: true,
      decision_types: [...DECISION_TYPES],
    });
    refresh('decisions', 'models', 'routing', 'paths', 'model_routes', 'tasks');
    markDirty();
  };

  $('decisions').querySelectorAll('[data-decision-move]').forEach(button => {
    button.onclick = () => {
      const ordered = [...models];
      const index = Number(button.dataset.decisionMove);
      const target = index + Number(button.dataset.direction);
      if (target < 0 || target >= ordered.length) return;
      [ordered[index], ordered[target]] = [ordered[target], ordered[index]];
      reorderDecisions(config, ordered);
      refresh('decisions', 'models');
      markDirty();
    };
  });

  $('decisions').querySelectorAll('[data-remove-decision]').forEach(button => {
    button.onclick = () => {
      const model = models[Number(button.dataset.removeDecision)];
      if (!model) return;
      const usage = modelUsage(config, model.id);
      if (usage.length) {
        message(`该决策模型仍被引用：${usage.join('、')}。请先移除引用。`, 'error');
        return;
      }
      const index = config.models.indexOf(model);
      if (index >= 0) config.models.splice(index, 1);
      reorderDecisions(config, decisionModels(config));
      refresh('decisions', 'models', 'routing', 'paths', 'model_routes', 'tasks');
      markDirty();
    };
  });

  $('decisions').querySelectorAll('[data-decision-field]').forEach(input => {
    bindValueEvents(input, () => {
      const model = models[Number(input.closest('[data-decision-row]').dataset.decisionRow)];
      if (!model) return;
      if (input.dataset.decisionField === 'id') {
        const previous = model.id;
        model.id = input.value;
        renameModelReferences(config, previous, model.id);
        refresh('routing', 'model_routes', 'tasks');
      } else {
        model.note = input.value;
      }
      markDirty();
    });
  });

  $('decisions').querySelectorAll('[data-decision-type]').forEach(input => {
    input.onchange = () => {
      const model = models[Number(input.closest('[data-decision-row]').dataset.decisionRow)];
      if (!model) return;
      const selected = new Set(decisionTypesFor(model));
      if (input.checked) selected.add(input.dataset.decisionType);
      else selected.delete(input.dataset.decisionType);
      model.decision_types = DECISION_TYPES.filter(type => selected.has(type));
      refresh('models');
      markDirty();
    };
  });
}
