// SPDX-License-Identifier: AGPL-3.0-only
import {$, bindValueEvents, escape, options} from '../core.js';
import {editable, markDirty, state} from '../store.js';

export function renderSettings() {
  if (!state.config) return;
  const config = state.config;
  const disabled = editable() ? '' : ' disabled';
  const embedding = config.embedding;
  const properties = state.schema?.properties?.environment?.properties
    || Object.fromEntries(Object.keys(config.environment || {}).map(name => [name, {type: 'string'}]));

  const providerRows = config.providers.map(provider => `<tr data-provider-meta-row="${escape(provider.key)}"><td><code>${escape(provider.key)}</code></td><td><input data-provider-meta="${escape(provider.key)}" data-meta-field="label" aria-label="${escape(provider.label)} 显示名称" value="${escape(provider.label)}"${disabled}></td><td><input data-provider-meta="${escape(provider.key)}" data-meta-field="prefixes" aria-label="${escape(provider.label)} 模型前缀" value="${escape((provider.model_prefixes || []).join(', '))}" placeholder="逗号分隔，可留空"${disabled}></td><td>${provider.in_fallback_chain ? '<span class="pill green">参与容灾</span>' : '<span class="pill unknown">不参与</span>'}</td></tr>`).join('');

  $('settings').innerHTML = `<div class="identity-banner"><div><strong>系统设置</strong><p>此处只保存公开配置，绝不填写 API key、带令牌 URL 或个人信息。模型目录、路由与辅助任务分别在对应页面管理。</p></div></div>
    <div class="panel"><div class="panel-header"><div><h2>厂商资料</h2><p>显示名称和未注册模型 ID 的厂商前缀兜底。容灾参与与顺序在「对话路由」，通路顺序在「供应商通路」。</p></div></div><div class="table-scroll"><table class="model-table"><thead><tr><th>厂商标识</th><th>显示名称</th><th>模型前缀（逗号分隔）</th><th>容灾状态</th></tr></thead><tbody>${providerRows}</tbody></table></div></div>
    <div class="panel"><div class="panel-header"><div><h2>向量与嵌入</h2><p>读取现有记忆库与缓存；修改配置不会自动重建数据库。</p></div></div><div class="field-grid"><label class="field">嵌入模型<input id="embedding-model" value="${escape(embedding.model)}"${disabled}></label><label class="field">向量维度<input id="embedding-dimensions" type="number" min="64" max="8192" value="${embedding.dimensions}"${disabled}><small>已有索引依赖此维度，切换需另行迁移。</small></label><label class="field">单次最大输入字符<input id="embedding-max" type="number" min="128" value="${embedding.max_input_chars}"${disabled}></label></div><div class="hint">更换嵌入模型或维度会影响历史向量兼容性。请先规划现有缓存与索引的迁移，再保存这两项。</div></div>
    <div class="panel"><h2>公共请求参数</h2><p>留空表示沿用运行环境或框架默认值。这里保存的是公开设置，请勿填入 API key、带令牌的 URL 或个人信息。</p><div class="env-grid">${Object.entries(properties).map(([name, spec]) => `<label class="field">${escape(name)}${spec.enum ? `<select data-env="${escape(name)}"${disabled}><option value="">框架 / 环境默认</option>${options(spec.enum, config.environment[name])}</select>` : `<input data-env="${escape(name)}" type="${name.includes('URL') ? 'url' : 'text'}" value="${escape(config.environment[name] || '')}" placeholder="框架 / 环境默认"${disabled}>`}</label>`).join('')}</div></div>`;

  bindValueEvents($('embedding-model'), event => { embedding.model = event.target.value; markDirty(); });
  bindValueEvents($('embedding-dimensions'), event => { embedding.dimensions = Number(event.target.value); markDirty(); });
  bindValueEvents($('embedding-max'), event => { embedding.max_input_chars = Number(event.target.value); markDirty(); });
  $('settings').querySelectorAll('[data-env]').forEach(input => {
    bindValueEvents(input, () => {
      if (input.value.trim()) config.environment[input.dataset.env] = input.value.trim();
      else delete config.environment[input.dataset.env];
      markDirty();
    });
  });
  $('settings').querySelectorAll('[data-provider-meta]').forEach(input => {
    bindValueEvents(input, () => {
      const provider = config.providers.find(candidate => candidate.key === input.dataset.providerMeta);
      if (!provider) return;
      if (input.dataset.metaField === 'label') provider.label = input.value;
      else {
        provider.model_prefixes = [...new Set(input.value.split(',').map(value => value.trim()).filter(Boolean))];
      }
      markDirty();
    });
  });
}
