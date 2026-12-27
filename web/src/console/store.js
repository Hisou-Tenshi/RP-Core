// SPDX-License-Identifier: AGPL-3.0-only
import {$} from './core.js';
import {normalizeConfig} from './domain.js';

export const state = {
  tab: 'health',
  config: null,
  original: null,
  sha: null,
  configHash: null,
  schema: null,
  session: {},
  registry: [],
  health: null,
  search: '',
  busy: false,
};

let refreshHandler = () => {};
let readSequence = 0;

export function setRefreshHandler(handler) {
  refreshHandler = handler;
}

export function refresh(...names) {
  refreshHandler(names);
}

export const dirty = () => Boolean(state.config && JSON.stringify(state.config) !== JSON.stringify(state.original));
export const editable = () => Boolean(state.session.authenticated && !state.busy);

export function message(text, type = '', link) {
  const box = $('notification');
  if (!box) return;
  box.hidden = false;
  box.className = type;
  box.replaceChildren(document.createTextNode(text));
  if (link) {
    const anchor = document.createElement('a');
    anchor.href = link;
    anchor.target = '_blank';
    anchor.rel = 'noreferrer';
    anchor.textContent = ' 查看 GitHub ↗';
    box.append(anchor);
  }
}

export async function api(path, requestOptions = {}) {
  const read = !requestOptions.method || requestOptions.method === 'GET';
  const target = read && !path.startsWith('/api/auth/')
    ? `${path}${path.includes('?') ? '&' : '?'}_rp_read=${Date.now()}-${++readSequence}`
    : path;
  const response = await fetch(target, {
    cache: 'no-store',
    ...requestOptions,
    headers: {'Content-Type': 'application/json', ...(requestOptions.headers || {})},
  });
  const result = await response.json();
  if (!response.ok) throw new Error([result.error, ...(result.details || [])].join(' · '));
  return result;
}

export function updateDirty() {
  const changed = dirty();
  $('dirty-label').textContent = changed ? '有未保存的公共配置修改' : '配置已与公开仓同步';
  $('save-help').textContent = state.session.authenticated
    ? '保存生成 Git 提交；后续任务自动使用最新版。'
    : '登录后可修改并提交配置。';
  $('save').disabled = !editable() || !changed;
  $('review').disabled = !changed;
  $('reload').disabled = state.busy;
  if (changed) sessionStorage.setItem('rp-core-public-draft', JSON.stringify({sha: state.sha, config: state.config}));
  else sessionStorage.removeItem('rp-core-public-draft');
}

export async function loadConfig({restore = false} = {}) {
  const data = await api('/api/config');
  state.original = normalizeConfig(data.config);
  state.config = normalizeConfig(data.config);
  state.sha = data.sha;
  state.configHash = data.config_hash;
  state.schema = data.schema;
  if (restore) {
    try {
      const draft = JSON.parse(sessionStorage.getItem('rp-core-public-draft'));
      if (draft?.sha === state.sha) {
        state.config = normalizeConfig(draft.config);
        message('已恢复本次会话中尚未保存的公共配置草稿。');
      }
    } catch {}
  }
  $('repository').textContent = `${data.repository} / ${data.branch} · ${data.sha.slice(0, 7)}`;
  $('source-link').href = `https://github.com/${data.repository}`;
  refresh('all');
  updateDirty();
}

export async function loadHealth() {
  if (!$('instance').value) return;
  state.health = await api('/api/health?instance=' + encodeURIComponent($('instance').value));
  refresh('health', 'decisions');
}

export function markDirty() {
  updateDirty();
}

export async function saveConfig() {
  if (!editable() || !dirty()) return;
  const snapshot = JSON.parse(JSON.stringify(state.config));
  state.busy = true;
  refresh('all');
  updateDirty();
  try {
    const result = await api('/api/config', {
      method: 'PUT',
      body: JSON.stringify({sha: state.sha, config: snapshot}),
    });
    state.sha = result.sha;
    state.configHash = result.config_hash;
    state.original = JSON.parse(JSON.stringify(snapshot));
    sessionStorage.removeItem('rp-core-public-draft');
    message(`已保存配置，提交 ${result.commit.slice(0, 7)}。后续任务读取新版本；新探活将自动运行。`, 'success', result.url);
    $('repository').textContent = `${state.session.repository} / ${state.session.branch} · ${result.sha.slice(0, 7)}`;
  } catch (error) {
    message(error.message, 'error');
  } finally {
    state.busy = false;
    refresh('all');
    updateDirty();
  }
}
