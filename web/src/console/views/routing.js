// SPDX-License-Identifier: AGPL-3.0-only
import {$, escape} from '../core.js';
import {editable, markDirty, refresh, state} from '../store.js';
import {
  chainCandidates, chainFor, deepseekTailOrder, nsfwResponseOrder, providerLabel,
} from '../domain.js';

function chainKeyId(name) {
  return `chain-add-${name.replace(':', '-')}`;
}

function chainCard(name, title, description) {
  const disabled = editable() ? '' : ' disabled';
  const chain = chainFor(state.config, name) || [];
  const candidates = chainCandidates(state.config, name);
  const items = chain.length
    ? chain.map((id, index) => `<div class="chain-item"><span class="chain-index">${String(index + 1).padStart(2, '0')}</span><code>${escape(id)}</code><button aria-label="上移 ${escape(id)}" data-chain="${name}" data-index="${index}" data-move="-1"${index === 0 || !editable() ? ' disabled' : ''}>↑</button><button aria-label="下移 ${escape(id)}" data-chain="${name}" data-index="${index}" data-move="1"${index === chain.length - 1 || !editable() ? ' disabled' : ''}>↓</button><button aria-label="移除 ${escape(id)}" data-chain="${name}" data-index="${index}" data-move="remove"${disabled}>×</button></div>`).join('')
    : '<div class="chain-empty">此档没有静态链首，由随机池和后续容灾接管。</div>';
  const optionsHtml = `<option value="" selected>请选择…</option>${candidates.map(model => `<option value="${escape(model.id)}">${escape(model.id)}</option>`).join('')}`;
  return `<article class="panel route-card"><h2>${title}</h2><p class="route-description">${description}</p><div class="chain">${items}</div><div class="chain-add"><label class="chain-add-label" for="${chainKeyId(name)}">添加模型</label><select id="${chainKeyId(name)}" aria-label="添加到 ${title}" data-chain-select="${name}"${disabled}>${optionsHtml}</select><button class="button secondary" data-add-chain="${name}" disabled>添加</button></div></article>`;
}

function bindChains(root, rerender) {
  root.querySelectorAll('[data-move]').forEach(button => {
    button.onclick = () => {
      const chain = chainFor(state.config, button.dataset.chain);
      const index = Number(button.dataset.index);
      if (button.dataset.move === 'remove') chain.splice(index, 1);
      else {
        const target = index + Number(button.dataset.move);
        if (target < 0 || target >= chain.length) return;
        [chain[index], chain[target]] = [chain[target], chain[index]];
      }
      rerender();
      markDirty();
    };
  });
  root.querySelectorAll('[data-add-chain]').forEach(button => {
    const select = [...root.querySelectorAll('[data-chain-select]')]
      .find(candidate => candidate.dataset.chainSelect === button.dataset.addChain);
    if (!select) return;
    select.oninput = select.onchange = () => { button.disabled = !editable() || !select.value; };
    button.onclick = () => {
      if (!editable() || !select.value) return;
      const chain = chainFor(state.config, button.dataset.addChain);
      if (chain.includes(select.value) || !state.config.models.some(model => model.id === select.value && !model.decision)) return;
      chain.push(select.value);
      rerender();
      markDirty();
    };
  });
}

function renderRoutingOverview() {
  const nsfwIds = nsfwResponseOrder(state.config);
  const deepseek = deepseekTailOrder(state.config);
  return `<div class="panel routing-overview" data-routing-overview><h2>调用顺序总览 · 模型优先</h2><p class="route-description">对链上的每一个模型：先按「供应商通路」中该厂商当前启用的顺序轮转全部通路，全部失败后才切换到下一个模型。感知层、内心阶段主回复与打字链都遵循这一顺序。</p><div class="overview-grid"><section class="overview-block" data-nsfw-response-group><h3>① NSFW 响应组（仅 NSFW 回合，独立组装）</h3><p class="route-description">与主对话链逻辑相互独立，固定依次抽取 MagmaRouter → OpenRouter（仅普通原生模型，不含决策模型）→ Grok 三个厂商的模型；三者在组内完全平等，Grok 没有任何特殊实现。整组失败后才回落同档位主对话链。<code>task_models.nsfw</code> 指定的首选模型若在组内会置顶。</p><div class="chain">${nsfwIds.length ? nsfwIds.map((id, index) => `<div class="chain-item"><span class="chain-index">${String(index + 1).padStart(2, '0')}</span><code>${escape(id)}</code><span class="provider-tag">${escape(providerLabel(state.config, state.config.models.find(model => model.id === id)?.provider || ''))}</span></div>`).join('') : '<div class="chain-empty">当前未注册 MagmaRouter / OpenRouter / Grok 普通模型。</div>'}</div></section><section class="overview-block"><h3>② 主对话降级链（SFW 回合直接从此开始）</h3><p class="route-description">从当前档位起，依次取本档及后续档位的静态链模型 → 厂商容灾组 → DeepSeek 链尾。NSFW 回合在 ① 整组失败后接入同一主链。OpenRouter 原生模型与决策模型不进入普通对话链。</p><div class="overview-chain"><span class="overview-step">当前档位 → 后续档位静态链</span><span>→</span><span class="overview-step">厂商容灾组</span><span>→</span><span class="overview-step">DeepSeek 链尾：${deepseek.length ? deepseek.map(model => `<code>${escape(model.id)}</code>`).join(' → ') : '（未注册）'} <small>按 Pro → Flash 动态取 [0]</small></span></div></section></div></div>`;
}

export function renderRouting() {
  if (!state.config) return;
  const disabled = editable() ? '' : ' disabled';
  const tiers = [
    ['tier:max', 'Max · 最高档', '最重的剧情与多重约束'],
    ['tier:high', 'High · 高档', '潜台词、心理博弈与高危人设'],
    ['tier:medium', 'Medium · 标准档', '常规剧情与关系推进'],
    ['tier:low', 'Low · 低档', '日常轻互动'],
    ['tier:minimal', 'Minimal · 最低档', '微反馈与过场'],
  ];
  const providerOrder = state.config.providers.map((provider, index) => `<div class="chain-item" draggable="${editable() ? 'true' : 'false'}" data-drag-kind="provider" data-drag-index="${index}"><span class="chain-index">${index + 1}</span><code>${escape(provider.label)}</code><label title="${provider.key === 'openrouter' ? 'OpenRouter 由专用模组与代理通路控制，不参与普通容灾组' : '参与容灾'}"><input type="checkbox" data-provider-enabled="${index}" aria-label="${escape(provider.label)} 参与容灾"${provider.in_fallback_chain ? ' checked' : ''}${disabled || provider.key === 'openrouter' ? ' disabled' : ''}>${provider.key === 'openrouter' ? '专用' : ''}</label><button data-provider-move="${index}" data-direction="-1" aria-label="上移 ${escape(provider.label)}"${index === 0 || !editable() ? ' disabled' : ''}>↑</button><button data-provider-move="${index}" data-direction="1" aria-label="下移 ${escape(provider.label)}"${index === state.config.providers.length - 1 || !editable() ? ' disabled' : ''}>↓</button></div>`).join('');

  $('routing').innerHTML = `<div class="hint">对话从当前分档开始，依次尝试本档及后续档位的静态链模型、厂商容灾组与 DeepSeek 链尾；NSFW 回合先走独立的 NSFW 响应组。OpenRouter 原生/决策专用模型不进入普通对话链，其他厂商的 OpenRouter 容灾则按「供应商通路」轮转。</div>
    ${renderRoutingOverview()}
    <div class="route-grid">${tiers.map(args => chainCard(...args)).join('')}</div>
    ${chainCard('low_tier_pool', '低档兼容池（旧字段）', '保留用于兼容旧配置与感知层回落；五档对话路由仍以各级静态链为准。')}
    <div class="section-heading"><div><h2>厂商容灾顺序</h2><p>仅决定容灾组内各厂模型的交错次序与是否参与容灾；不影响 NSFW 响应组、OpenRouter 专用通路或各厂商内部通路顺序。第一轮不含 Lite。</p></div></div>
    <div class="panel"><div class="provider-order">${providerOrder}</div></div>`;

  bindChains($('routing'), renderRouting);

  $('routing').querySelectorAll('[data-provider-enabled]').forEach(input => {
    input.onchange = () => {
      state.config.providers[Number(input.dataset.providerEnabled)].in_fallback_chain = input.checked;
      markDirty();
    };
  });
  $('routing').querySelectorAll('[data-provider-move]').forEach(button => {
    button.onclick = () => {
      const providers = state.config.providers;
      const index = Number(button.dataset.providerMove);
      const target = index + Number(button.dataset.direction);
      if (target < 0 || target >= providers.length) return;
      [providers[index], providers[target]] = [providers[target], providers[index]];
      refresh('routing', 'models');
      markDirty();
    };
  });
  $('routing').querySelectorAll('[data-drag-kind]').forEach(item => {
    item.ondragstart = event => {
      event.dataTransfer.effectAllowed = 'move';
      event.dataTransfer.setData('text/plain', JSON.stringify({
        kind: item.dataset.dragKind,
        index: Number(item.dataset.dragIndex),
      }));
    };
    item.ondragover = event => { event.preventDefault(); event.dataTransfer.dropEffect = 'move'; item.classList.add('drag-over'); };
    item.ondragleave = () => item.classList.remove('drag-over');
    item.ondrop = event => {
      event.preventDefault();
      item.classList.remove('drag-over');
      let payload;
      try { payload = JSON.parse(event.dataTransfer.getData('text/plain')); } catch { return; }
      if (payload.kind !== 'provider') return;
      const list = state.config.providers;
      const target = Number(item.dataset.dragIndex);
      if (!Number.isInteger(payload.index) || payload.index < 0 || payload.index >= list.length) return;
      const [moved] = list.splice(payload.index, 1);
      list.splice(target, 0, moved);
      refresh('routing', 'models');
      markDirty();
    };
  });
}
