// SPDX-License-Identifier: AGPL-3.0-only
import test from 'node:test';
import assert from 'node:assert/strict';
import worker, { dispatchProviderHealth } from '../integrations/cloudflare/provider-health-trigger.mjs';

const env = {
  PUBLIC_REPOSITORY: 'example/rp-core',
  DISPATCH_TOKEN: 'synthetic-dispatch',
  WEATHER_REFRESH_HOURS: 'off',
};
const defaultEnv = { PUBLIC_REPOSITORY: 'example/rp-core', DISPATCH_TOKEN: 'synthetic-dispatch' };

// 2026-11-14T00:00:00Z, an hour that is both a probe hour (0 % 3) and day 14.
const MIDNIGHT = 1794614400000;
const HOUR = 3600 * 1000;

function stub(t, status = 204) {
  const original = globalThis.fetch;
  t.after(() => { globalThis.fetch = original; });
  const calls = [];
  globalThis.fetch = async (url, options) => {
    calls.push({ url, options });
    if (String(url).includes('/email/sending/send')) return new Response('{}', { status: 200 });
    return new Response(status === 204 ? null : '', { status });
  };
  return calls;
}

function dispatchedEvents(calls) {
  return calls.map(call => JSON.parse(call.options.body).event_type);
}

test('probe hour posts a repository_dispatch for the public repository', async t => {
  const calls = stub(t);
  await worker.scheduled({ scheduledTime: MIDNIGHT, cron: '0 * * * *' }, env, {});
  assert.equal(calls.length, 1);
  assert.equal(calls[0].url, 'https://api.github.com/repos/example/rp-core/dispatches');
  assert.equal(calls[0].options.method, 'POST');
  assert.equal(calls[0].options.headers.authorization, 'Bearer synthetic-dispatch');
  assert.equal(calls[0].options.headers.accept, 'application/vnd.github+json');
  assert.equal(calls[0].options.headers['x-github-api-version'], '2022-11-28');
  assert.deepEqual(JSON.parse(calls[0].options.body), { event_type: 'rp_provider_health', client_payload: {} });
});

test('wake hour dispatches rp_event for the configured instance', async t => {
  const calls = stub(t);
  await worker.scheduled({ scheduledTime: MIDNIGHT + 2 * HOUR, cron: '0 * * * *' }, env, {});
  assert.equal(calls.length, 1);
  assert.deepEqual(JSON.parse(calls[0].options.body), {
    event_type: 'rp_event',
    client_payload: { instance_id: 'tenshi' },
  });
});

test('non-hourly ticks and non-probe hours dispatch nothing', async t => {
  const calls = stub(t);
  await worker.scheduled({ scheduledTime: MIDNIGHT + 5 * 60 * 1000, cron: '0 * * * *' }, env, {});
  await worker.scheduled({ scheduledTime: MIDNIGHT + HOUR, cron: '0 * * * *' }, env, {});
  assert.equal(calls.length, 0);
});

test('default scheduler refreshes weather every hour at :00', async t => {
  const calls = stub(t);
  await worker.scheduled({ scheduledTime: MIDNIGHT + HOUR, cron: '0 * * * *' }, defaultEnv, {});
  assert.equal(calls.length, 1);
  assert.deepEqual(JSON.parse(calls[0].options.body), {
    event_type: 'rp_weather_refresh',
    client_payload: {},
  });

  calls.length = 0;
  await worker.scheduled({ scheduledTime: MIDNIGHT + 2 * HOUR, cron: '0 * * * *' }, defaultEnv, {});
  assert.deepEqual(dispatchedEvents(calls), ['rp_weather_refresh', 'rp_event']);

  calls.length = 0;
  await worker.scheduled({ scheduledTime: MIDNIGHT + 5 * 60 * 1000, cron: '0 * * * *' }, defaultEnv, {});
  assert.equal(calls.length, 0);

  calls.length = 0;
  await worker.scheduled({ scheduledTime: MIDNIGHT, cron: '0 * * * *' }, defaultEnv, {});
  assert.deepEqual(dispatchedEvents(calls), ['rp_provider_health', 'rp_weather_refresh']);
});

test('WEATHER_REFRESH_HOURS accepts a comma-separated UTC hour list or off', async t => {
  const calls = stub(t);
  const limited = { ...defaultEnv, WEATHER_REFRESH_HOURS: '0,13' };
  await worker.scheduled({ scheduledTime: MIDNIGHT, cron: '0 * * * *' }, limited, {});
  assert.deepEqual(dispatchedEvents(calls), ['rp_provider_health', 'rp_weather_refresh']);
  calls.length = 0;
  await worker.scheduled({ scheduledTime: MIDNIGHT + HOUR, cron: '0 * * * *' }, limited, {});
  assert.equal(calls.length, 0);
  calls.length = 0;
  await worker.scheduled({ scheduledTime: MIDNIGHT + 13 * HOUR, cron: '0 * * * *' }, limited, {});
  assert.deepEqual(dispatchedEvents(calls), ['rp_weather_refresh']);
  calls.length = 0;
  await worker.scheduled({ scheduledTime: MIDNIGHT + 16 * HOUR, cron: '0 * * * *' }, limited, {});
  assert.equal(calls.length, 0);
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
  await assert.rejects(() => dispatchProviderHealth(env), /dispatch rp_provider_health failed: 422/);
});

test('a failed dispatch sends a critical alert mail when Cloudflare Email is configured', async t => {
  const calls = stub(t, 422);
  const mailEnv = {
    ...env,
    CF_ACCOUNT_ID: 'account-id',
    CF_EMAIL_TOKEN: 'email-token',
    CF_EMAIL_FROM: 'bot@example.com',
    CF_EMAIL_TO: 'owner@example.com',
  };
  await assert.rejects(() => worker.scheduled({ scheduledTime: MIDNIGHT, cron: '0 * * * *' }, mailEnv, {}), /failed: 422/);
  assert.equal(calls.length, 2);
  assert.match(String(calls[1].url), /accounts\/account-id\/email\/sending\/send/);
  const mail = JSON.parse(calls[1].options.body);
  assert.equal(mail.to.address, 'owner@example.com');
  assert.equal(mail.to.name, '大小姐');
  assert.equal(mail.from.address, 'bot@example.com');
  assert.equal(mail.from.name, '天子·严重');
  assert.match(mail.subject, /天子·严重/);
});

test('manual trigger is available only with the optional shared secret', async t => {
  const calls = stub(t);
  assert.equal((await worker.fetch(new Request('https://worker.invalid/health'), defaultEnv, {})).status, 200);
  const health = await (await worker.fetch(new Request('https://worker.invalid/health'), defaultEnv, {})).json();
  assert.equal(health.weather_refresh_hours, 'all');
  const limitedHealth = await (await worker.fetch(new Request('https://worker.invalid/health'), env, {})).json();
  assert.deepEqual(limitedHealth.weather_refresh_hours, []);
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

  const weather = new Request('https://worker.invalid/weather', {
    method: 'POST',
    headers: { authorization: 'Bearer synthetic-trigger' },
  });
  assert.equal((await worker.fetch(weather, guarded, {})).status, 200);
  assert.deepEqual(JSON.parse(calls[1].options.body), {
    event_type: 'rp_weather_refresh',
    client_payload: {},
  });

  const wake = new Request('https://worker.invalid/wake', {
    method: 'POST',
    headers: { authorization: 'Bearer synthetic-trigger' },
  });
  assert.equal((await worker.fetch(wake, guarded, {})).status, 200);
  assert.deepEqual(JSON.parse(calls[2].options.body), {
    event_type: 'rp_event',
    client_payload: { instance_id: 'tenshi' },
  });
});
