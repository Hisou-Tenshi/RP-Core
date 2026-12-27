// SPDX-License-Identifier: AGPL-3.0-only
import {$, escape, ROUTE_CATALOG} from '../core.js';
import {editable, markDirty, refresh, state} from '../store.js';
import {
  ensureRoutePolicy, modelById, moveRoute, orderedRouteIds, proxyPathEnabled,
  routeCatalogIds, routeLabel, setProxyPathEnabled, setRouteEnabled,
} from '../domain.js';

function routeRow(provider, route, index, total) {
  const policy = ensureRoutePolicy(state.config, provider);
  const isDisabled = policy.disabled.includes(route);
  const label = routeLabel(provider, route);
  return `<div class="chain-item${isDisabled ? ' route-disabled' : ''}" draggable="${editable() ? 'true' : 'false'}" data-drag-kind="route" data-drag-provider="${escape(provider)}" data-drag-index="${index}" data-route-item="${escape(provider)}:${escape(route)}">
    <span class="chain-index">${String(index + 1).padStart(2, '0')}</span>
    <code>${escape(label)}</code>
    <label class="route-enable" title="勾选表示启用"><input type="checkbox" data-route-enabled="${escape(route)}" data-provider="${escape(provider)}" aria-label="启用 ${escape(provider)} ${escape(label)}"${isDisabled ? '' : ' checked'}${editable() ? '' : ' disabled'}>启用</label>
    <button data-route-move data-provider="${escape(provider)}" data-index="${index}" data-direction="-1" aria-label="上移 ${escape(label)}"${index === 0 || !editable() ? ' disabled' : ''}>↑</button>
    <button data-route-move data-provider="${escape(provider)}" data-index="${index}" data-direction="1" aria-label="下移 ${escape(label)}"${index === total - 1 || !editable() ? ' disabled' : ''}>↓</button>
  </div>`;
}

export function renderPaths() {
  if (!state.config) return;
  const config = state.config;
  const providerLabel = key => config.providers.find(provider => provider.key === key)?.label || key;

  const openrouterRoutes = orderedRouteIds(config, 'openrouter');
  const openrouterCard = `<section class="panel identity-card" data-or-identity="vendor" data-openrouter-vendor-paths>
    <div class="panel-header"><div><h2>OpenRouter · 模型厂商自有通路</h2><p>只服务注册表中 provider 为 OpenRouter 的原生模型（Dolphin 等）与 Decisions 专用模型。此处的开关与顺序互不影响其他厂商，也不影响下面的代理容灾。</p></div></div>
    <div class="path-list">${openrouterRoutes.map((route, index) => routeRow('openrouter', route, index, openrouterRoutes.length)).join('')}</div>
    <p class="hint">Native 负责 Dolphin 等普通原生模型；Decisions 仅负责决策模型。关闭其中一条不会改变另一条。</p>
  </section>`;

  const proxyProviders = config.providers.filter(provider => provider.key !== 'openrouter' && routeCatalogIds(provider.key).includes('openrouter'));
  const openrouterMap = config.provider_model_routes?.openrouter || {};
  const proxyRows = proxyProviders.map(provider => {
    const enabled = proxyPathEnabled(config, provider.key);
    const mapped = Object.entries(openrouterMap)
      .filter(([modelId]) => modelById(config, modelId)?.provider === provider.key).length;
    return `<tr data-or-proxy-row="${escape(provider.key)}"><td><strong>${escape(provider.label)}</strong></td><td>${mapped} 个模型已配置 OpenRouter 代理名</td><td><label class="route-enable" title="只影响该厂商的 OpenRouter 代理容灾通路"><input type="checkbox" data-or-proxy-enabled="${escape(provider.key)}"${enabled ? ' checked' : ''}${editable() ? '' : ' disabled'}>${enabled ? '启用' : '禁用'}</label></td><td><a href="#model_routes">查看映射 ↗</a></td></tr>`;
  }).join('');
  const proxyCard = `<section class="panel identity-card" data-or-identity="proxy" data-openrouter-proxy-paths>
    <div class="panel-header"><div><h2>OpenRouter · 代理供应商容灾</h2><p>OpenRouter 作为其他厂商的代理供应商时为这些模型提供容灾通路；模型名由「代理映射」改写为 OpenRouter slug。它与上方 OpenRouter 原生/决策专用通路是两套独立配置。</p></div></div>
    <div class="table-scroll"><table class="proxy-summary"><thead><tr><th>模型厂商</th><th>映射</th><th>OpenRouter 代理容灾</th><th></th></tr></thead><tbody>${proxyRows}</tbody></table></div>
  </section>`;

  const vendorCards = config.providers.filter(provider => provider.key !== 'openrouter').map(provider => {
    const routes = orderedRouteIds(config, provider.key);
    return `<article class="panel path-policy" data-path-policy="${escape(provider.key)}"><h3>${escape(provider.label)}</h3><div class="path-list">${routes.map((route, index) => routeRow(provider.key, route, index, routes.length)).join('')}</div></article>`;
  }).join('');

  $('paths').innerHTML = `<div class="hint">调用顺序始终是「模型优先」：同一模型按本厂商当前启用的通路顺序轮转，全部失败后才换下一个模型。OpenRouter 的两套身份分别位于上方两个独立区域。</div>
    ${openrouterCard}
    ${proxyCard}
    <div class="section-heading"><div><h2>其他厂商通路轮转</h2><p>每条通路可单独启用、禁用和排序。勾选表示启用；未配置密钥或探活判红的通路会自动跳过。「OpenRouter 容灾」行使用的是上方 OpenRouter 代理供应商身份。</p></div></div>
    <div class="path-policy-grid">${vendorCards}</div>`;

  $('paths').querySelectorAll('[data-route-enabled]').forEach(input => {
    input.onchange = () => {
      const provider = input.dataset.provider;
      setRouteEnabled(config, provider, input.dataset.routeEnabled, input.checked);
      refresh('paths', ...(provider === 'openrouter' ? ['decisions'] : []));
      markDirty();
    };
  });

  $('paths').querySelectorAll('[data-or-proxy-enabled]').forEach(input => {
    input.onchange = () => {
      setProxyPathEnabled(config, input.dataset.orProxyEnabled, input.checked);
      refresh('paths');
      markDirty();
    };
  });

  $('paths').querySelectorAll('[data-route-move]').forEach(button => {
    button.onclick = () => {
      const provider = button.dataset.provider;
      moveRoute(config, provider, Number(button.dataset.index), Number(button.dataset.direction));
      refresh('paths', ...(provider === 'openrouter' ? ['decisions'] : []));
      markDirty();
    };
  });

  $('paths').querySelectorAll('[data-drag-kind="route"]').forEach(item => {
    item.ondragstart = event => {
      event.dataTransfer.effectAllowed = 'move';
      event.dataTransfer.setData('text/plain', JSON.stringify({
        kind: 'route',
        provider: item.dataset.dragProvider,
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
      if (payload.kind !== 'route' || payload.provider !== item.dataset.dragProvider) return;
      const order = orderedRouteIds(config, payload.provider);
      const target = Number(item.dataset.dragIndex);
      if (!Number.isInteger(payload.index) || payload.index < 0 || payload.index >= order.length) return;
      const [moved] = order.splice(payload.index, 1);
      order.splice(target, 0, moved);
      ensureRoutePolicy(config, payload.provider).order = order;
      refresh('paths', ...(payload.provider === 'openrouter' ? ['decisions'] : []));
      markDirty();
    };
  });
}
