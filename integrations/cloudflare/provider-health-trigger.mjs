// SPDX-License-Identifier: AGPL-3.0-only
// Cloudflare Cron Trigger scheduler for the RP deployment: provider-health probes,
// hourly weather-snapshot refreshes, full-engine maintenance wakes and the monthly
// public keepalive.
//
// Recommended Cron Trigger: `0 * * * *` (UTC, hourly at :00). The Worker decides what
// each tick means, so probe cadence stays every three hours even though the trigger
// fires hourly:
//   * PROBE_INTERVAL_HOURS (default 3): one rp_provider_health dispatch at :00.
//   * WEATHER_REFRESH_HOURS (default `*`, every hour): one rp_weather_refresh dispatch.
//     The weather workflow signs a QWeather JWT, refreshes hourly/daily forecasts,
//     CN AQI and alerts for the location saved in the private data repo and commits
//     data/weather_context.json, so dialogue turns only read the snapshot.
//   * WAKE_HOURS_UTC (default 2,5,8,11,14,17,20,23, i.e. 10:00/13:00/16:00/19:00/22:00
//     and 01:00/04:00/07:00 UTC+8): one rp_event dispatch that wakes the private full
//     engine. The engine processes whatever maintenance (summary / archive / cleanup /
//     daily backup) is due; git push happens inside that run, so the wakes are the only
//     clock the data repo needs.
//   * Day 1 at 00:00 UTC: one rp_keepalive dispatch for the public activity marker.
// A trigger that is not hourly (for example the old `0 */3 * * *`) still probes
// correctly but can only wake on hours the trigger actually fires, so redeploy the
// trigger together with this code.
//
// Bindings (plain variable unless stated):
//   PUBLIC_REPOSITORY    OWNER/rp-core public fork that accepts the dispatches
//   DISPATCH_TOKEN       secret; fine-grained token for PUBLIC_REPOSITORY only, with
//                        Contents: Write. Never grant it the private data repository.
//   INSTANCE_ID          plain variable, default `tenshi`
// Optional:
//   PROBE_INTERVAL_HOURS default 3
//   WEATHER_REFRESH_HOURS comma separated UTC hours, `*` for every hour (default),
//                        or `off` to disable the hourly weather dispatch
//   WAKE_HOURS_UTC       comma separated UTC hours, default `2,5,8,11,14,17,20,23`
//   KEEPALIVE            default `1`; `0` disables the monthly keepalive dispatch
//   TRIGGER_SECRET       secret; enables POST /trigger, /weather and /wake with
//                        `Authorization: Bearer <TRIGGER_SECRET>`
//   CF_ACCOUNT_ID / CF_EMAIL_TOKEN / CF_EMAIL_FROM / CF_EMAIL_TO
//                        secrets for Cloudflare Email Sending (REST). When all are set,
//                        dispatch failures are mailed to CF_EMAIL_TO, addressed to
//                        大小姐; the sender display name is chosen per level via
//                        CF_EMAIL_FROM_NAME_CRITICAL (default 天子·严重) and
//                        CF_EMAIL_FROM_NAME_WARNING (default 天子·警告).

const API_VERSION = '2022-11-28';
const REPOSITORY_PATTERN = /^[A-Za-z0-9_.-]+\/[A-Za-z0-9_.-]+$/;
const INSTANCE_PATTERN = /^[a-z][a-z0-9_-]{0,47}$/;

function reply(status, body) {
  return new Response(JSON.stringify(body), { status, headers: { 'content-type': 'application/json' } });
}

function sameSecret(left, right) {
  if (typeof left !== 'string' || typeof right !== 'string' || !left || left.length !== right.length) return false;
  let difference = 0;
  for (let i = 0; i < left.length; i++) difference |= left.charCodeAt(i) ^ right.charCodeAt(i);
  return difference === 0;
}

function repository(env) {
  const value = (env.PUBLIC_REPOSITORY || '').trim();
  if (!REPOSITORY_PATTERN.test(value)) throw new Error('PUBLIC_REPOSITORY must be owner/repository');
  return value;
}

function dispatchToken(env) {
  const value = (env.DISPATCH_TOKEN || '').trim();
  if (!value) throw new Error('DISPATCH_TOKEN is not configured');
  return value;
}

function instanceId(env) {
  const value = (env.INSTANCE_ID || 'tenshi').trim();
  if (!INSTANCE_PATTERN.test(value)) throw new Error('INSTANCE_ID must be a lowercase instance id');
  return value;
}

function hours(env, name, fallback) {
  const raw = (env[name] || fallback).trim();
  const parsed = [];
  for (const piece of raw.split(',')) {
    const text = piece.trim();
    if (!text) continue;
    const value = Number(text);
    if (Number.isInteger(value) && value >= 0 && value <= 23 && !parsed.includes(value)) parsed.push(value);
  }
  return parsed;
}

function probeInterval(env) {
  const value = Number((env.PROBE_INTERVAL_HOURS || '3').trim());
  return Number.isInteger(value) && value > 0 && value <= 24 ? value : 3;
}

function weatherHours(env) {
  const raw = String(env.WEATHER_REFRESH_HOURS ?? '*').trim().toLowerCase();
  if (raw === '' || raw === 'off' || raw === 'none' || raw === 'false' || raw === 'disabled') return [];
  if (raw === '*' || raw === 'all' || raw === 'every') return Array.from({ length: 24 }, (_, hour) => hour);
  return hours(env, 'WEATHER_REFRESH_HOURS', '*').sort((a, b) => a - b);
}

async function dispatch(env, eventType, payload) {
  const repositoryName = repository(env);
  const response = await fetch('https://api.github.com/repos/' + repositoryName + '/dispatches', {
    method: 'POST',
    headers: {
      accept: 'application/vnd.github+json',
      authorization: 'Bearer ' + dispatchToken(env),
      'content-type': 'application/json',
      'user-agent': 'rp-core-scheduler',
      'x-github-api-version': API_VERSION,
    },
    body: JSON.stringify({ event_type: eventType, client_payload: payload }),
  });
  if (!response.ok) {
    const detail = (await response.text()).slice(0, 200);
    throw new Error('dispatch ' + eventType + ' failed: ' + response.status + ' ' + detail);
  }
  return { dispatched: true, event_type: eventType, repository: repositoryName };
}

export async function dispatchProviderHealth(env) {
  return dispatch(env, 'rp_provider_health', {});
}

export async function dispatchWeather(env) {
  return dispatch(env, 'rp_weather_refresh', {});
}

export async function dispatchWake(env) {
  return dispatch(env, 'rp_event', { instance_id: instanceId(env) });
}

export async function dispatchKeepalive(env) {
  return dispatch(env, 'rp_keepalive', {});
}

function namedAddress(value, name) {
  const text = String(value || '').trim();
  if (text.includes('<') && text.includes('>')) {
    const [rawName, rest] = text.split('<', 2);
    const address = rest.split('>', 1)[0].trim();
    const parsedName = rawName.trim().replace(/^"|"$/g, '');
    return { address, name: parsedName || name };
  }
  return { address: text, name };
}

function senderName(env, level) {
  if (level === 'critical') return (env.CF_EMAIL_FROM_NAME_CRITICAL || '天子·严重').trim();
  return (env.CF_EMAIL_FROM_NAME_WARNING || '天子·警告').trim();
}

// Best effort only: a scheduler failure must never be masked by an alerting failure.
export async function sendAlert(env, level, subject, text) {
  const account = (env.CF_ACCOUNT_ID || '').trim();
  const token = (env.CF_EMAIL_TOKEN || '').trim();
  const from = (env.CF_EMAIL_FROM || '').trim();
  const to = (env.CF_EMAIL_TO || '').trim();
  if (!account || !token || !from || !to) return { sent: false, reason: 'not_configured' };
  const response = await fetch(
    'https://api.cloudflare.com/client/v4/accounts/' + encodeURIComponent(account) + '/email/sending/send',
    {
      method: 'POST',
      headers: {
        authorization: 'Bearer ' + token,
        'content-type': 'application/json',
      },
      body: JSON.stringify({
        to: namedAddress(to, '大小姐'),
        from: namedAddress(from, senderName(env, level)),
        subject,
        text,
      }),
    },
  );
  const body = await response.text();
  if (!response.ok) return { sent: false, reason: response.status + ' ' + body.slice(0, 200) };
  return { sent: true };
}

async function dispatchOrAlert(env, label, action) {
  try {
    const result = await action();
    console.log(label + ' dispatched: ' + JSON.stringify(result));
    return result;
  } catch (error) {
    const message = String((error && error.message) || error);
    try {
      await sendAlert(
        env,
        'critical',
        '[天子·严重] RP 调度失败：' + label,
        '时间（UTC）：' + new Date().toISOString() + '\n环节：' + label + '\n错误：' + message +
          '\n\n请在 Actions 中检查最近一次运行；若连续出现，说明 Cloudflare → GitHub 的通路或 token 失效。',
      );
    } catch (alertError) {
      console.error('alert failed: ' + String((alertError && alertError.message) || alertError));
    }
    // Rethrowing records the Cron Trigger run as failed in the Worker history.
    throw error;
  }
}

export default {
  async scheduled(event, env) {
    const at = new Date(event && event.scheduledTime ? event.scheduledTime : Date.now());
    const hour = at.getUTCHours();
    // Whole-hour ticks only; the Cron Trigger owns the clock and a */15 style trigger
    // must not multiply probes or wakes.
    if (at.getUTCMinutes() !== 0) return;

    if (hour % probeInterval(env) === 0) await dispatchOrAlert(env, 'rp_provider_health @ ' + at.toISOString(), () => dispatchProviderHealth(env));
    if (weatherHours(env).includes(hour)) {
      await dispatchOrAlert(env, 'rp_weather_refresh @ ' + at.toISOString(), () => dispatchWeather(env));
    }
    if (hours(env, 'WAKE_HOURS_UTC', '2,5,8,11,14,17,20,23').includes(hour)) {
      await dispatchOrAlert(env, 'rp_event @ ' + at.toISOString(), () => dispatchWake(env));
    }
    if (at.getUTCDate() === 1 && hour === 0 && String(env.KEEPALIVE || '1') !== '0') {
      await dispatchOrAlert(env, 'rp_keepalive @ ' + at.toISOString(), () => dispatchKeepalive(env));
    }
  },

  async fetch(request, env) {
    const url = new URL(request.url);
    if (url.pathname === '/health') {
      return reply(200, {
        service: 'rp-core-scheduler',
        ok: true,
        probe_interval_hours: probeInterval(env),
        weather_refresh_hours: weatherHours(env).length === 24 ? 'all' : weatherHours(env),
        wake_hours_utc: hours(env, 'WAKE_HOURS_UTC', '2,5,8,11,14,17,20,23').sort((a, b) => a - b),
        instance_id: (env.INSTANCE_ID || 'tenshi').trim(),
      });
    }
    const secret = (env.TRIGGER_SECRET || '').trim();
    const authorized = secret && sameSecret(request.headers.get('authorization') || '', 'Bearer ' + secret);
    if (url.pathname === '/trigger' && request.method === 'POST') {
      if (!secret) return reply(404, { error: 'not configured' });
      if (!authorized) return reply(403, { error: 'forbidden' });
      try {
        return reply(200, await dispatchProviderHealth(env));
      } catch (error) {
        return reply(502, { error: String((error && error.message) || error) });
      }
    }
    if (url.pathname === '/weather' && request.method === 'POST') {
      if (!secret) return reply(404, { error: 'not configured' });
      if (!authorized) return reply(403, { error: 'forbidden' });
      try {
        return reply(200, await dispatchWeather(env));
      } catch (error) {
        return reply(502, { error: String((error && error.message) || error) });
      }
    }
    if (url.pathname === '/wake' && request.method === 'POST') {
      if (!secret) return reply(404, { error: 'not configured' });
      if (!authorized) return reply(403, { error: 'forbidden' });
      try {
        return reply(200, await dispatchWake(env));
      } catch (error) {
        return reply(502, { error: String((error && error.message) || error) });
      }
    }
    return reply(404, { error: 'not found' });
  },
};
