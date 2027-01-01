// SPDX-License-Identifier: AGPL-3.0-only
export const $ = id => document.getElementById(id);
export const escape = value => String(value ?? '').replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
export const options = (values, selected) => values
  .map(value => `<option value="${escape(value)}"${value === selected ? ' selected' : ''}>${escape(value)}</option>`)
  .join('');
export const optionPairs = (pairs, selected) => pairs
  .map(([value, label]) => `<option value="${escape(value)}"${value === selected ? ' selected' : ''}>${escape(label)}</option>`)
  .join('');

export const MODEL_TIERS = ['max', 'pro', 'flash', 'lite'];
export const DECISION_TYPES = ['noul', 'choice', 'score'];
export const NSFW_RESPONSE_PROVIDERS = ['magmarouter', 'openrouter', 'grok'];

// Route ids are runtime identifiers. Labels and summaries are presentation only.
export const ROUTE_CATALOG = {
  claude: [['dragon', 'Dragon', 'Dragon'], ['openrouter', 'OpenRouter 容灾', 'OpenRouter 容灾'], ['official', 'Official', 'Official']],
  gemini: [['rapidapi', 'RapidAPI.cc', 'RapidAPI.cc'], ['mumu', 'MUMU', 'MUMU'], ['dragon', 'Dragon', 'Dragon'], ['codeyu', 'Codeyu', 'Codeyu'], ['official', 'Official', 'Official'], ['openrouter', 'OpenRouter 容灾', 'OpenRouter 容灾']],
  gpt: [['dragon', 'Dragon', 'Dragon'], ['openrouter', 'OpenRouter 容灾', 'OpenRouter 容灾'], ['official', 'OpenAI 官方', 'OpenAI 官方']],
  grok: [['dragon', 'Dragon', 'Dragon'], ['codeyu', 'Codeyu', 'Codeyu'], ['openrouter', 'OpenRouter 容灾', 'OpenRouter 容灾'], ['official', 'Grok 官方', 'Grok 官方']],
  deepseek: [['rapidapi', 'RapidAPI.cc', 'RapidAPI.cc'], ['mumu', 'MUMU', 'MUMU'], ['official', 'DeepSeek 官方', 'DeepSeek 官方'], ['dragon', 'Dragon', 'Dragon'], ['fireworks_pro', 'Fireworks DeepSeek Pro', 'Fireworks Pro'], ['openrouter', 'OpenRouter 容灾', 'OpenRouter 容灾']],
  glm: [['official', 'GLM 官方', 'GLM 官方'], ['dragon', 'Dragon', 'Dragon'], ['openrouter', 'OpenRouter 容灾', 'OpenRouter 容灾']],
  kimi: [['dragon', 'Dragon', 'Dragon'], ['official', 'Kimi 官方', 'Kimi 官方']],
  qwen: [['official', 'Qwen 官方', 'Qwen 官方']],
  magmarouter: [['official', 'MagmaRouter', 'MagmaRouter']],
  openrouter: [['native', 'OpenRouter 原生 · Dolphin 等模型', 'OpenRouter 原生'], ['decisions', 'OpenRouter 决策专用', 'OpenRouter 决策']],
};

export const TASK_SPECS = [
  ['pre_routing', '前置路由 GPT 兜底模型', ['gpt']],
  ['review', '后置审查 GPT 兜底模型', ['gpt']],
  ['image_description', '图片描述模型', ['gemini']],
  ['intent_analysis', '意图分析模型', ['deepseek']],
  ['auxiliary', '通用辅助模型', ['deepseek']],
  ['nsfw', 'NSFW 响应组首选模型', NSFW_RESPONSE_PROVIDERS],
  ['nsfw_rewrite', 'NSFW 改写模型', ['magmarouter']],
  ['perception', '感知层模型', ['gemini']],
  ['scoring', '消息评分模型', ['deepseek']],
  ['summary', '长期记忆总结模型', ['deepseek']],
  ['summary_merge', '长期记忆整理模型', ['deepseek']],
  ['context_compression', '上下文压缩模型', ['deepseek']],
  ['relationship', '关系反思模型', ['claude']],
];

export const TAB_LABELS = {
  health: '通路探活',
  models: '模型注册表',
  decisions: '决策模型',
  routing: '对话路由',
  paths: '供应商通路',
  model_routes: '代理映射',
  tasks: '辅助模型',
  settings: '系统设置',
};

export const TAB_DESCRIPTIONS = {
  health: '从真实运行环境检查连接、鉴权和模型可用性，并查看调用统计。',
  models: '统一登记全部厂商模型与 OpenRouter 原生/决策能力；所有角色共享同一份目录。',
  decisions: '独立管理 OpenRouter Decisions 专用链路：启用、排序、能力与探活。',
  routing: '编排五档对话链、低档兼容池、厂商容灾顺序与独立 NSFW 响应组。',
  paths: '分别控制模型厂商自有通路与其他厂商的代理容灾通路，互不干扰。',
  model_routes: '配置代理供应商的模型名改写；OpenRouter 代理映射与原生/决策模型相互独立。',
  tasks: '管理前置/后置决策任务、辅助任务覆盖模型与 NSFW 响应组。',
  settings: '管理嵌入模型、公共请求参数与厂商展示资料；不保存任何凭据。',
};

export function bindValueEvents(element, handler) {
  if (element.tagName === 'SELECT' || element.type === 'checkbox') element.onchange = handler;
  else element.oninput = element.onchange = handler;
}
