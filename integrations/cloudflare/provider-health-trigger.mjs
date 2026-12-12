// SPDX-License-Identifier: AGPL-3.0-only
// Wake the public RP provider-health workflow from a Cloudflare Cron Trigger.
//
// Deploy this file as its own Worker (Cron Trigger `0 */3 * * *`, UTC). The Worker
// posts a repository_dispatch with event_type rp_provider_health, which is the only
// trigger .github/workflows/provider-health.yml accepts besides push and manual runs.
// Bindings:
//   PUBLIC_REPOSITORY  OWNER/repository of the public RP-Core fork (plain variable)
//   DISPATCH_TOKEN     fine-grained token for that repository, Contents: Write only
// Optional:
//   TRIGGER_SECRET     random string; when set, POST /trigger with
//                      `Authorization: Bearer <TRIGGER_SECRET>` dispatches immediately
// Do not grant this token private data repository access: a probe only needs to start
// a workflow on the public repository.

const EVENT_TYPE = 'rp_provider_health';
const API_VERSION = '2022-11-28';
const REPOSITORY_PATTERN = /^[A-Za-z0-9_.-]+\/[A-Za-z0-9_.-]+$/;

function reply(status, body) {
  return new Response(JSON.stringify(body), { status, headers: { 'content-type': 'application/json' } });
}

function sameSecret(left, right) {
  if (typeof left !== 'string' || typeof right !== 'string' || !left || left.length !== right.length) return false;
  let difference = 0;
  for (let i = 0; i < left.length; i++) difference |= left.charCodeAt(i) ^ right.charCodeAt(i);
  return difference === 0;
}

export async function dispatchProviderHealth(env) {
  const repository = (env.PUBLIC_REPOSITORY || '').trim();
  const token = (env.DISPATCH_TOKEN || '').trim();
  if (!REPOSITORY_PATTERN.test(repository)) throw new Error('PUBLIC_REPOSITORY must be owner/repository');
  if (!token) throw new Error('DISPATCH_TOKEN is not configured');
  const response = await fetch('https://api.github.com/repos/' + repository + '/dispatches', {
    method: 'POST',
    headers: {
      accept: 'application/vnd.github+json',
      authorization: 'Bearer ' + token,
      'content-type': 'application/json',
      'user-agent': 'rp-core-provider-health-trigger',
      'x-github-api-version': API_VERSION,
    },
    body: JSON.stringify({ event_type: EVENT_TYPE }),
  });
  if (!response.ok) {
    const detail = (await response.text()).slice(0, 200);
    throw new Error('dispatch failed: ' + response.status + ' ' + detail);
  }
  return { dispatched: true, repository, event_type: EVENT_TYPE };
}

export default {
  async scheduled(event, env) {
    // Throwing records the Cron Trigger run as failed in the Worker history.
    const result = await dispatchProviderHealth(env);
    const at = new Date(event && event.scheduledTime ? event.scheduledTime : Date.now()).toISOString();
    console.log('provider health dispatched at ' + at + ': ' + JSON.stringify(result));
  },

  async fetch(request, env) {
    const url = new URL(request.url);
    if (url.pathname === '/health') return reply(200, { service: 'rp-provider-health-trigger', ok: true });
    if (url.pathname === '/trigger' && request.method === 'POST') {
      const secret = (env.TRIGGER_SECRET || '').trim();
      if (!secret) return reply(404, { error: 'not configured' });
      if (!sameSecret(request.headers.get('authorization') || '', 'Bearer ' + secret)) {
        return reply(403, { error: 'forbidden' });
      }
      try {
        return reply(200, await dispatchProviderHealth(env));
      } catch (error) {
        return reply(502, { error: String((error && error.message) || error) });
      }
    }
    return reply(404, { error: 'not found' });
  },
};
