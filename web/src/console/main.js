// SPDX-License-Identifier: AGPL-3.0-only
import {$, TAB_DESCRIPTIONS, TAB_LABELS} from './core.js';
import {api, editable, loadConfig, loadHealth, message, saveConfig, setRefreshHandler, state, updateDirty} from './store.js';
import {renderHealth} from './views/health.js';
import {renderModels} from './views/models.js';
import {renderDecisions} from './views/decisions.js';
import {renderRouting} from './views/routing.js';
import {renderPaths} from './views/paths.js';
import {renderModelRoutes} from './views/model-routes.js';
import {renderTasks} from './views/tasks.js';
import {renderSettings} from './views/settings.js';

const renderers = {
  health: renderHealth,
  models: renderModels,
  decisions: renderDecisions,
  routing: renderRouting,
  paths: renderPaths,
  model_routes: renderModelRoutes,
  tasks: renderTasks,
  settings: renderSettings,
};

let poll;

function renderViews(names = []) {
  if (!state.config) return;
  const requested = new Set(names);
  const all = !requested.size || requested.has('all');
  for (const [name, render] of Object.entries(renderers)) {
    if (all || requested.has(name)) render();
  }
}

function tab(name) {
  state.tab = TAB_LABELS[name] ? name : 'health';
  for (const key of Object.keys(TAB_LABELS)) {
    const section = $(key);
    if (section) section.hidden = key !== state.tab;
  }
  document.querySelectorAll('[data-tab]').forEach(button => button.classList.toggle('active', button.dataset.tab === state.tab));
  $('breadcrumb').textContent = TAB_LABELS[state.tab];
  $('page-title').textContent = TAB_LABELS[state.tab];
  $('page-description').textContent = TAB_DESCRIPTIONS[state.tab];
  $('savebar').hidden = state.tab === 'health';
  location.hash = state.tab;
  updateDirty();
}

function returnUrl() {
  // Return to the page the user started from (tab/hash included), minus any
  // stale login error flag, so signing in stays "in place".
  const url = new URL(location.href);
  url.searchParams.delete('error');
  return url.href;
}

async function authAction(action) {
  const {csrfToken} = await api('/api/auth/csrf');
  const form = document.createElement('form');
  form.method = 'POST';
  form.action = '/api/auth/' + action;
  for (const [name, value] of Object.entries({csrfToken, callbackUrl: returnUrl()})) {
    const input = document.createElement('input');
    input.type = 'hidden';
    input.name = name;
    input.value = value;
    form.append(input);
  }
  document.body.append(form);
  form.submit();
}

function paintSiteYear() {
  const current = new Date().getFullYear();
  document.querySelectorAll('[data-site-year]').forEach(el => {
    const start = parseInt(el.getAttribute('data-year-start') || '', 10);
    el.textContent = start && start < current ? `${start}–${current}` : String(current);
  });
}

function bindShell() {
  paintSiteYear();
  setRefreshHandler(renderViews);
  $('login').onclick = () => authAction('signin/github').catch(error => message(error.message, 'error'));
  $('logout').onclick = () => authAction('signout').catch(error => message(error.message, 'error'));
  $('instance').onchange = () => loadHealth().catch(error => message(error.message, 'error'));
  document.querySelectorAll('[data-tab]').forEach(button => {
    button.onclick = () => tab(button.dataset.tab);
  });
  $('reload').onclick = async () => {
    if (state.config && JSON.stringify(state.config) !== JSON.stringify(state.original)
      && !confirm('重新载入将放弃当前页面中未保存的修改，是否继续？')) return;
    try {
      await loadConfig();
      message('已读取公开仓最新配置。', 'success');
    } catch (error) {
      message(error.message, 'error');
    }
  };
  $('review').onclick = () => {
    const changes = {};
    for (const key of Object.keys(state.config)) {
      if (JSON.stringify(state.config[key]) !== JSON.stringify(state.original[key])) {
        changes[key] = {before: state.original[key], after: state.config[key]};
      }
    }
    $('review-content').textContent = JSON.stringify(changes, null, 2);
    $('review-dialog').showModal();
  };
  $('close-review').onclick = () => $('review-dialog').close();
  $('save').onclick = () => saveConfig();
  $('probe').onclick = async () => {
    const button = $('probe');
    button.disabled = true;
    try {
      const result = await api('/api/probe', {
        method: 'POST',
        body: JSON.stringify({instance_id: $('instance').value}),
      });
      message('已提交 RP-Core 探活任务。完整通路检查可能需要数分钟，结果会自动刷新。', 'success', result.url);
      const before = state.health?.latest?.generated_at_utc;
      let checks = 0;
      clearInterval(poll);
      poll = setInterval(async () => {
        try {
          await loadHealth();
          if (state.health?.latest?.generated_at_utc !== before) {
            clearInterval(poll);
            button.disabled = !editable();
            message('新的 RP-Core 探活结果已载入。', 'success');
          } else if (++checks >= 100) {
            clearInterval(poll);
            button.disabled = !editable();
            message('探活仍未更新，请在 GitHub 查看排队或失败原因。', '', result.url);
          }
        } catch {}
      }, 15000);
    } catch (error) {
      message(error.message, 'error');
      button.disabled = !editable();
    }
  };
}

async function init() {
  try {
    const [session, registry] = await Promise.all([api('/api/session'), api('/api/instances')]);
    state.session = session;
    state.registry = registry.instances;
    $('identity').textContent = session.authenticated ? '@' + session.login : '只读访问';
    $('login').hidden = session.authenticated;
    $('logout').hidden = !session.authenticated;
    $('login').disabled = !session.oauth_ready;
    $('login').textContent = session.oauth_ready ? 'GitHub 登录 ↗' : 'OAuth 配置中';
    $('probe').disabled = !session.authenticated;
    $('instance').innerHTML = registry.instances.map(instance => `<option value="${instance.id}">${instance.id}</option>`).join('');
    await loadConfig({restore: true});
    await loadHealth();
    tab(location.hash.slice(1));
    if (new URLSearchParams(location.search).has('error')) {
      message('GitHub 登录未完成，或此账号不在管理员名单中。', 'error');
    }
  } catch (error) {
    message(error.message, 'error');
    $('health').innerHTML = '<div class="empty-state"><strong>暂时无法载入控制台</strong>请检查网络与管理站环境配置后刷新。</div>';
  }
}

bindShell();

export async function start() {
  await init();
}
