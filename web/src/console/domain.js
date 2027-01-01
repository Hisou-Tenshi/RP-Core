// SPDX-License-Identifier: AGPL-3.0-only
import {MODEL_TIERS, DECISION_TYPES, NSFW_RESPONSE_PROVIDERS, ROUTE_CATALOG, TASK_SPECS} from './core.js';

const LEGACY_ROUTE_IDS = {
  gemini: {proxy1: 'codeyu'},
  openrouter: {official: 'native'},
};

export function clone(value) {
  return JSON.parse(JSON.stringify(value));
}

export function canonicalRouteId(provider, route) {
  const value = String(route ?? '');
  return LEGACY_ROUTE_IDS[provider]?.[value] || value;
}

export function routeCatalogIds(provider) {
  return (ROUTE_CATALOG[provider] || []).map(([id]) => id);
}

export function routeLabel(provider, route, short = false) {
  const id = canonicalRouteId(provider, route);
  const entry = (ROUTE_CATALOG[provider] || []).find(([candidate]) => candidate === id);
  if (!entry) return id;
  return short ? entry[2] : entry[1];
}

export function normalizeConfig(raw) {
  const config = clone(raw);
  config.models = (config.models || []).map(model => {
    if (!Array.isArray(model.decision_types)) return model;
    return {...model, decision_types: [...model.decision_types]};
  });
  config.provider_model_routes ||= {};
  config.task_models ||= {};
  config.low_tier_pool ||= [];
  for (const [provider, policy] of Object.entries(config.path_policies || {})) {
    const order = (policy?.order || []).map(route => canonicalRouteId(provider, route));
    const disabled = (policy?.disabled || []).map(route => canonicalRouteId(provider, route));
    config.path_policies[provider] = {
      order: [...new Set(order)],
      disabled: [...new Set(disabled)],
    };
  }
  return config;
}

export function modelById(config, id) {
  return (config?.models || []).find(model => model.id === id);
}

export function providerLabel(config, key) {
  return config?.providers?.find(provider => provider.key === key)?.label || key;
}

export function compareModels(a, b) {
  const orderA = a.order ?? Infinity;
  const orderB = b.order ?? Infinity;
  if (orderA !== orderB) return orderA - orderB;
  return b.generation - a.generation
    || MODEL_TIERS.indexOf(a.tier) - MODEL_TIERS.indexOf(b.tier)
    || (a.id < b.id ? -1 : a.id > b.id ? 1 : 0);
}

export function decisionModels(config) {
  return (config?.models || [])
    .filter(model => model.decision)
    .sort((a, b) => (a.order ?? 999) - (b.order ?? 999) || a.id.localeCompare(b.id));
}

export function nativeOpenRouterModels(config) {
  return (config?.models || [])
    .filter(model => model.provider === 'openrouter' && !model.decision)
    .sort(compareModels);
}

export function nsfwResponseGroup(config) {
  const group = [];
  for (const provider of NSFW_RESPONSE_PROVIDERS) {
    for (const model of config.models
      .filter(candidate => candidate.provider === provider && !candidate.decision)
      .sort(compareModels)) {
      if (!group.some(existing => existing.id === model.id)) group.push(model);
    }
  }
  return group;
}

export function nsfwResponseOrder(config) {
  const ids = nsfwResponseGroup(config).map(model => model.id);
  const primary = (config.task_models || {}).nsfw;
  if (primary && ids.includes(primary)) return [primary, ...ids.filter(id => id !== primary)];
  return ids;
}

// Main dialog tail: DeepSeek Pro -> Flash, dynamically taking the first sorted model.
export function deepseekTailOrder(config) {
  return ['pro', 'flash'].flatMap(tier =>
    config.models.filter(model => model.provider === 'deepseek' && model.tier === tier).sort(compareModels));
}

export function taskProviders(task) {
  return TASK_SPECS.find(([key]) => key === task)?.[2] || [];
}

export function taskChoices(config, task) {
  if (task === 'nsfw') return nsfwResponseGroup(config);
  const allowed = taskProviders(task);
  return config.models
    .filter(model => !model.decision && allowed.includes(model.provider))
    .sort(compareModels);
}

// Mirrors the full runtime's derived defaults so the console does not show a
// misleading "automatic" model when no override is set.
export function derivedTaskModel(config, task) {
  const allowed = taskProviders(task);
  const pool = config.models
    .filter(model => !model.decision && allowed.includes(model.provider))
    .sort(compareModels);
  const chain = pool.filter(model => model.in_chain);
  if (task === 'nsfw') return nsfwResponseGroup(config)[0]?.id || '';
  if (task === 'nsfw_rewrite') return pool[0]?.id || '';
  if (task === 'pre_routing' || task === 'review') return (chain[0] || pool[0])?.id || '';
  if (task === 'image_description') return (pool.find(model => model.vision) || chain[0] || pool[0])?.id || '';
  if (task === 'perception') {
    for (const tier of ['low', 'minimal']) {
      const hit = (config.dialog_tiers?.[tier] || [])
        .map(id => modelById(config, id))
        .find(model => model && !model.decision && allowed.includes(model.provider));
      if (hit) return hit.id;
    }
    const low = (config.low_tier_pool || [])
      .map(id => modelById(config, id))
      .find(model => model && !model.decision && allowed.includes(model.provider));
    if (low) return low.id;
    return pool[0]?.id || '';
  }
  if (task === 'summary') return (pool.find(model => model.tier === 'pro') || chain[0] || pool[0])?.id || '';
  if (['summary_merge', 'scoring', 'context_compression', 'intent_analysis', 'auxiliary', 'relationship'].includes(task)) {
    return (pool.find(model => model.tier === 'flash') || chain[0] || pool[0])?.id || '';
  }
  return (chain[0] || pool[0])?.id || '';
}

export function ensureRoutePolicy(config, provider) {
  if (!config.path_policies) config.path_policies = {};
  if (!config.path_policies[provider]) config.path_policies[provider] = {order: [], disabled: []};
  const policy = config.path_policies[provider];
  if (!Array.isArray(policy.order)) policy.order = [];
  if (!Array.isArray(policy.disabled)) policy.disabled = [];
  return policy;
}

export function orderedRouteIds(config, provider) {
  const policy = config.path_policies?.[provider] || {order: [], disabled: []};
  const known = routeCatalogIds(provider);
  const knownSet = new Set(known);
  const configured = (policy.order || [])
    .map(route => canonicalRouteId(provider, route))
    .filter(route => knownSet.has(route));
  return [...new Set(configured), ...known.filter(route => !configured.includes(route))];
}

export function setRouteEnabled(config, provider, route, enabled) {
  const policy = ensureRoutePolicy(config, provider);
  const id = canonicalRouteId(provider, route);
  const disabled = new Set(policy.disabled);
  if (enabled) disabled.delete(id);
  else disabled.add(id);
  policy.disabled = [...disabled];
}

export function moveRoute(config, provider, index, direction) {
  const policy = ensureRoutePolicy(config, provider);
  const order = orderedRouteIds(config, provider);
  const target = index + direction;
  if (target < 0 || target >= order.length) return;
  [order[index], order[target]] = [order[target], order[index]];
  policy.order = order;
}

export function decisionPathEnabled(config) {
  return !(config.path_policies?.openrouter?.disabled || []).includes('decisions');
}

export function setDecisionPathEnabled(config, enabled) {
  setRouteEnabled(config, 'openrouter', 'decisions', enabled);
}

export function proxyPathEnabled(config, provider) {
  return !(config.path_policies?.[provider]?.disabled || []).includes('openrouter');
}

export function setProxyPathEnabled(config, provider, enabled) {
  setRouteEnabled(config, provider, 'openrouter', enabled);
}

export function chainFor(config, name) {
  if (name.startsWith('tier:')) return config.dialog_tiers[name.slice(5)];
  return config[name];
}

export function chainCandidates(config, name) {
  const chain = chainFor(config, name);
  const mainDialogChain = name.startsWith('tier:') || name === 'low_tier_pool';
  return config.models
    .filter(model => !model.decision && !chain.includes(model.id))
    .filter(model => !mainDialogChain || model.provider !== 'openrouter')
    .sort(compareModels);
}

export function eligibleProxyModels(config, routeProvider) {
  const models = config.models.filter(model => !model.decision);
  if (routeProvider === 'openrouter') {
    // OpenRouter-native models already use their OpenRouter id; only other
    // vendors' models are rewritten through the OpenRouter proxy mappings.
    return models.filter(model => model.provider !== 'openrouter').sort(compareModels);
  }
  if (routeProvider === 'mumu') {
    return models.filter(model => ['deepseek', 'gemini'].includes(model.provider)).sort(compareModels);
  }
  if (routeProvider === 'rapidapi') {
    // RapidAPI.cc serves Gemini over the native Google protocol and DeepSeek
    // over the OpenAI protocol; both vendors rewrite model IDs via the map.
    return models.filter(model => ['deepseek', 'gemini'].includes(model.provider)).sort(compareModels);
  }
  return models.sort(compareModels);
}

export function renameModelReferences(config, oldId, newId) {
  if (!oldId || !newId || oldId === newId) return;
  const replace = list => list.forEach((id, index) => { if (id === oldId) list[index] = newId; });
  for (const chain of Object.values(config.dialog_tiers || {})) replace(chain);
  replace(config.low_tier_pool || []);
  for (const [task, id] of Object.entries(config.task_models || {})) {
    if (id === oldId) config.task_models[task] = newId;
  }
  for (const mapping of Object.values(config.provider_model_routes || {})) {
    if (!Object.prototype.hasOwnProperty.call(mapping, oldId)) continue;
    const rebuilt = {};
    for (const [source, target] of Object.entries(mapping)) rebuilt[source === oldId ? newId : source] = target;
    for (const source of Object.keys(mapping)) delete mapping[source];
    Object.assign(mapping, rebuilt);
  }
}

export function deleteProxyMappingsForModel(config, modelId) {
  for (const mapping of Object.values(config.provider_model_routes || {})) delete mapping[modelId];
}

export function detachFromRegularReferences(config, modelId) {
  for (const chain of Object.values(config.dialog_tiers || {})) {
    const kept = chain.filter(id => id !== modelId);
    chain.splice(0, chain.length, ...kept);
  }
  config.low_tier_pool = (config.low_tier_pool || []).filter(id => id !== modelId);
  for (const [task, id] of Object.entries(config.task_models || {})) {
    if (id === modelId) delete config.task_models[task];
  }
  deleteProxyMappingsForModel(config, modelId);
}

export function modelUsage(config, modelId) {
  const usage = [];
  for (const [tier, chain] of Object.entries(config.dialog_tiers || {})) {
    if ((chain || []).includes(modelId)) usage.push(`对话档位 ${tier}`);
  }
  if ((config.low_tier_pool || []).includes(modelId)) usage.push('低档兼容池');
  for (const [task, id] of Object.entries(config.task_models || {})) {
    if (id === modelId) usage.push(`辅助任务 ${task}`);
  }
  for (const [provider, mapping] of Object.entries(config.provider_model_routes || {})) {
    if (Object.prototype.hasOwnProperty.call(mapping, modelId)) usage.push(`代理映射 ${provider}`);
  }
  return usage;
}

export function nextDecisionOrder(config) {
  const values = decisionModels(config).map(model => model.order).filter(value => Number.isFinite(value));
  return values.length ? Math.max(...values) + 1 : 0;
}

export function reorderDecisions(config, orderedModels) {
  orderedModels.forEach((model, index) => { model.order = index; });
}

export function decisionTypesFor(model) {
  return DECISION_TYPES.filter(type => (model.decision_types || []).includes(type));
}
