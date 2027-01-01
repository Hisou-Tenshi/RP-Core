// SPDX-License-Identifier: AGPL-3.0-only
import Ajv from 'ajv';
import {readFileSync} from 'node:fs';

const schema = JSON.parse(readFileSync(new URL('./model-config.schema.json', import.meta.url), 'utf8'));
const structural = new Ajv({allErrors: true, strict: false}).compile(schema);
export const CONFIG_PATH = 'src/rp_core/compat_runtime/model-config.json';
export const SCHEMA = schema;

export function validateConfig(value) {
  if (!structural(value)) {
    return structural.errors.slice(0, 12).map(e => `${e.instancePath || '/'}: ${e.message}`);
  }
  const errors = [];
  if (/(?:sk-[A-Za-z0-9_-]{24,}|gh[pousr]_[A-Za-z0-9]{24,}|github_pat_[A-Za-z0-9_]{30,}|[0-9]{8,12}:[A-Za-z0-9_-]{30,})/.test(JSON.stringify(value))) {
    errors.push('疑似凭据的值不能保存到公开配置');
  }
  const ids = new Set(value.models.map(m => m.id));
  if (ids.size !== value.models.length) errors.push('模型 ID 不能重复');
  if (new Set(value.providers.map(p => p.key)).size !== value.providers.length) errors.push('厂商不能重复');
  const routeCatalog = {
    claude:['dragon','openrouter','official'],
    gemini:['rapidapi','mumu','dragon','codeyu','official','openrouter'],
    gpt:['dragon','openrouter','official'],
    grok:['dragon','codeyu','openrouter','official'],
    deepseek:['rapidapi','mumu','official','dragon','fireworks_pro','openrouter'],
    glm:['official','dragon','openrouter'],
    kimi:['dragon','official'],
    qwen:['official'],magmarouter:['official'],openrouter:['native','decisions'],
  };
  for (const [provider,policy] of Object.entries(value.path_policies || {})) {
    const valid = new Set(routeCatalog[provider] || []);
    // Read catalogs created before stable route IDs were introduced.
    const normalized = provider === 'openrouter'
      ? {order:(policy?.order||[]).map(route=>route==='official'?'native':route), disabled:(policy?.disabled||[]).map(route=>route==='official'?'native':route)}
      : policy;
    for (const key of ['order','disabled']) {
      const items = normalized?.[key] || [];
      if (new Set(items).size !== items.length || items.some(route => !valid.has(route))) {
        errors.push(`通路配置无效：${provider}/${key}`);
      }
    }
  }
  for (const [routeProvider, mapping] of Object.entries(value.provider_model_routes || {})) {
    for (const [modelId, target] of Object.entries(mapping || {})) {
      if (!ids.has(modelId)) errors.push(`模型名路由表引用了未注册模型：${routeProvider}/${modelId}`);
      if (!target) errors.push(`模型名路由表目标为空：${routeProvider}/${modelId}`);
    }
  }
  const decisionIds = new Set(value.models.filter(model => model.decision).map(model => model.id));
  const byId = Object.fromEntries(value.models.map(model => [model.id, model]));
  for (const [routeProvider, mapping] of Object.entries(value.provider_model_routes || {})) {
    for (const modelId of Object.keys(mapping || {})) {
      if (decisionIds.has(modelId)) errors.push(`决策模型不能进入代理映射表：${routeProvider}/${modelId}`);
      if (routeProvider === 'openrouter' && byId[modelId]?.provider === 'openrouter') {
        errors.push(`OpenRouter 原生模型不需要代理映射：${routeProvider}/${modelId}`);
      }
    }
  }
  const taskModels = value.task_models || {};
  const refs = [...value.low_tier_pool, ...Object.values(value.dialog_tiers).flat(), ...Object.values(taskModels)];
  if (refs.some(m => !ids.has(m))) errors.push('路由链引用了未注册模型');
  for (const modelId of value.low_tier_pool) {
    if (decisionIds.has(modelId)) errors.push(`决策模型不能进入低档主链：${modelId}`);
  }
  for (const [tier, modelIds] of Object.entries(value.dialog_tiers || {})) {
    for (const modelId of modelIds || []) {
      if (decisionIds.has(modelId)) errors.push(`决策模型不能进入对话主链：${tier}/${modelId}`);
    }
  }
  for (const [task, modelId] of Object.entries(taskModels)) {
    if (decisionIds.has(modelId)) errors.push(`决策模型不能作为普通任务模型：${task}/${modelId}`);
  }
  const tierGroup = tier => tier === 'pro' ? ['max','pro'] : [tier];
  const required = {claude: ['pro','flash','lite'], gemini: ['pro','flash','lite'], deepseek: ['pro','flash'],
    gpt: [null], glm: ['pro','flash'], magmarouter: [null], openrouter: [null], grok: [null]};
  for (const [provider, tiers] of Object.entries(required)) {
    for (const tier of tiers) {
      const group = tier === null ? null : tierGroup(tier);
      if (!value.models.some(m => m.provider === provider && !m.decision && (group === null || group.includes(m.tier)))) {
        errors.push(`运行时必需的 ${provider}/${tier || '全部'} 模型池不能为空`);
      }
    }
  }
  for (const model of value.models) {
    if (model.decision && (model.provider !== 'openrouter' || !model.decision_types?.length || model.in_chain || model.vision)) errors.push('决策模型必须使用 OpenRouter 独立登记：' + model.id);
    if (!model.decision && model.decision_types?.length) errors.push('普通模型不能配置决策类型：' + model.id);
  }
  if (!value.models.some(m => m.provider === 'gemini' && m.vision)) errors.push('需保留 Gemini 视觉模型');
  // nsfw 是独立组装的响应组（MagmaRouter → OpenRouter → Grok 三厂商普通模型），
  // 任务覆盖可指向组内任一模型；其余任务仍限定单厂商。
  const taskProviders = {pre_routing: ['gpt'], review: ['gpt'], image_description: ['gemini'],
    intent_analysis: ['deepseek'], auxiliary: ['deepseek'], nsfw: ['magmarouter', 'openrouter', 'grok'],
    nsfw_rewrite: ['magmarouter'], perception: ['gemini'], scoring: ['deepseek'],
    context_compression: ['deepseek'], summary: ['deepseek'], summary_merge: ['deepseek'],
    relationship: ['claude']};
  for (const [task, providers] of Object.entries(taskProviders)) {
    const model = taskModels[task] && value.models.find(m => m.id === taskModels[task]);
    if (model && !providers.includes(model.provider)) errors.push(`辅助模型厂商不匹配：${task}`);
  }
  if (decisionIds.has(taskModels.nsfw)) errors.push(`决策模型不能进入 NSFW 普通响应组：${taskModels.nsfw}`);
  return errors;
}
