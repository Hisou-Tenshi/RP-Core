// SPDX-License-Identifier: AGPL-3.0-only
import test from 'node:test';
import assert from 'node:assert/strict';
import worker, { dispatchProviderHealth } from '../integrations/cloudflare/provider-health-trigger.mjs';

const env = { PUBLIC_REPOSITORY: 'example/rp-core', DISPATCH_TOKEN: 'synthetic-dispatch' };

function stub(t, status = 204) {
  const original = globalThis.fetch;
  t.after(() => { globalThis.fetch = original; });
  const calls = [];
  globalThis.fetch = async (url, options) => {
    calls.push({ url, options });
    return new Response(status === 204 ? null : '', { status });
  };
  return calls;
}

test('cron run posts a repository_dispatch for the public repository', async t => {
  const calls = stub(t);
  await worker.scheduled({ scheduledTime: 1794614400000, cron: '0 */3 * * *' }, env, {});
  assert.equal(calls.length, 1);
  assert.equal(calls[0].url, 'https://api.github.com/repos/example/rp-core/dispatches');
  assert.equal(calls[0].options.method, 'POST');
  assert.equal(calls[0].options.headers.authorization, 'Bearer synthetic-dispatch');
  assert.equal(calls[0].options.headers.accept, 'application/vnd.github+json');
  assert.equal(calls[0].options.headers['x-github-api-version'], '2022-11-28');
  assert.deepEqual(JSON.parse(calls[0].options.body), { event_type: 'rp_provider_health' });
});

test('missing or malformed bindings fail closed without calling GitHub', async t => {
  const calls = stub(t);
  await assert.rejects(() => dispatchProviderHealth({ PUBLIC_REPOSITORY: 'example/rp-core' }), /DISPATCH_TOKEN/);
  await assert.rejects(() => dispatchProviderHealth({ ...env, PUBLIC_REPOSITORY: 'not a repository' }), /PUBLIC_REPOSITORY/);
  await assert.rejects(() => dispatchProviderHealth({ ...env, PUBLIC_REPOSITORY: 'owner/../repo' }), /PUBLIC_REPOSITORY/);
  assert.equal(calls.length, 0);
});

test('a rejected dispatch throws so the cron run is recorded as failed', async t => {
  stub(t, 422);
  await assert.rejects(() => dispatchProviderHealth(env), /dispatch failed: 422/);
});

test('manual trigger is available only with the optional shared secret', async t => {
  const calls = stub(t);
  assert.equal((await worker.fetch(new Request('https://worker.invalid/health'), env, {})).status, 200);
  assert.equal((await worker.fetch(new Request('https://worker.invalid/trigger', { method: 'POST' }), env, {})).status, 404);

  const guarded = { ...env, TRIGGER_SECRET: 'synthetic-trigger' };
  const forged = new Request('https://worker.invalid/trigger', { method: 'POST', headers: { authorization: 'Bearer wrong' } });
  assert.equal((await worker.fetch(forged, guarded, {})).status, 403);

  const allowed = new Request('https://worker.invalid/trigger', {
    method: 'POST',
    headers: { authorization: 'Bearer synthetic-trigger' },
  });
  assert.equal((await worker.fetch(allowed, guarded, {})).status, 200);
  assert.equal(calls.length, 1);
});
