# RP-Core control console

The console is a standalone Vercel project in `web/`. It displays **RP-Core's own
Actions environment results**, edits the full engine's actual public model catalog,
and uses GitHub OAuth for authenticated Git commits. It never reads character cards,
Telegram messages, private repositories or provider credentials.

## Public configuration is the authority

`src/rp_core/compat_runtime/model-config.json` is the single public source for:

- Provider metadata and disaster recovery order.
- Model IDs, provider/tier/generation, explicit order, vision/chain flags.
- Provider model name routes (`provider_model_routes`): per-supplier overrides that
  rewrite a registered model ID only when a request enters that supplier (for example
  OpenRouter slugs and MUMU aliases). Registry IDs stay the public call names; the
  registry no longer stores per-model supplier slugs.
- Five dialog tiers (Max / High / Medium / Low / Minimal), each with a static head; the
  legacy low-tier pool field is retained for compatibility but no longer drives routing.
- Optional per-task auxiliary model overrides (`task_models`), including `summary`
  (long-term memory summary, derived from DeepSeek[0]), `summary_merge` (memory
  cleanup/repair, derived from DeepSeek Flash) and `relationship` (relationship
  reflection, derived from Claude Flash); omitted tasks keep their automatic
  provider-specific defaults.
- Embedding model/dimensions/input limit and allowlisted public connection/reasoning settings.

`config.models` derives its existing exported constants and helper functions from this
JSON, preserving the complete engine's API and initial routing behavior. This is not
the smaller native engine's `config/runtime/default.json`.

The public JSON and server share a strict schema plus semantic checks. Duplicate IDs,
missing route references, empty required client pools, credential fields and known
credential-like strings are rejected. Public URLs cannot contain userinfo, queries,
or fragments. Explicit `environment` entries override old nonsecret environment
defaults; omitted names preserve those defaults. Embedding settings come from JSON.

Changing an embedding model or dimension **does not rebuild memory or vector caches**.
Plan a separate data/index migration before making an incompatible change.

The web schema copy is checked in CI. Run `cd web && npm run build` after changing
the canonical schema, then commit both copies. New protocol/client families still
require a reviewed public-code change; adding a model ID cannot invent a client.

The console is organized into eight pages with separate responsibilities:

| Page | Nav | Responsibility |
| --- | --- | --- |
| 通路探活 | 01 | Probe matrix and shared call window including decision models |
| 模型注册表 | 02 | Full model catalog grouped by provider, including main-chain, vision and decision flags |
| 决策模型 | 03 | OpenRouter Decisions path switch, ordered chain, capabilities and dedicated health |
| 对话路由 | 04 | Five dialog tiers, legacy low-tier pool, provider fallback order and NSFW response group |
| 供应商通路 | 05 | Independent OpenRouter vendor paths, OpenRouter proxy summary and every vendor's path order |
| 代理映射 | 06 | `provider_model_routes` for proxy suppliers, with OpenRouter, MUMU and RapidAPI.cc kept explicit |
| 辅助模型 | 07 | Pre-routing/review overrides, all thirteen auxiliary tasks and NSFW group |
| 系统设置 | 08 | Embedding settings, public request parameters and provider display metadata |

The model registry renders one table per provider in provider order so each vendor's
tier ladder is visible at a glance. Within the same generation the tier order is
Max → Pro → Flash → Lite, and an explicit `order` wins over both. Search applies
across every table, and each vendor table carries its own add button.

Routing add controls start with an empty “请选择…” choice and an “添加模型” label.
Selecting a candidate does not modify the configured chain. Click “添加” to insert it,
after which the control returns to its empty state.

From `max` to `minimal`, the five dialog tiers default to Claude Max, Claude Pro,
Gemini Max, Gemini Pro and Gemini Flash. The pre-routing rubric scores five 0–10
dimensions (subtext, persona pressure, narrative span, staging craft, tactical
logic), applies the weighted score plus a peak-compensation boost, and raises the
tier to at least High when the independent risk flag is set. The rubric lives in
`src/rp_core/prompts/` and the risk intervention note lives in the private `prompts/`
folder.

## Auxiliary models

The 辅助模型 page (nav 07) opens with two dedicated single-selects for the
`task_models.pre_routing` and `task_models.review` GPT fallback models. Both tasks
first try the dedicated decision chain configured on the 决策模型 page, and these
selects only control the GPT model used after the whole chain fails. They accept GPT
models only and currently use `gpt-6.2-sol` as the fallback. Each select shows the
effective fallback and offers a blank choice that removes the key and returns to the
derived default.

Below them, the 辅助模型版本 table lists the eleven ordinary auxiliary tasks with
their Chinese labels (the two GPT fallback tasks are configured in the panel above
instead of being duplicated as ordinary task rows). Each row shows the current
override, or 默认（自动派生） with the derived model ID, and a select scoped to that
task's required provider. Clearing an override deletes the key from `task_models`.
The long-term memory summary task is part of this table: `summary` derives from
DeepSeek Pro (`deepseek-v4-pro`), `summary_merge` derives from DeepSeek Flash, and
`relationship` derives from the Claude Flash tier head. Embedding settings,
allowlisted public request parameters and provider display metadata live on the
separate 系统设置 page (nav 08).

## Deploy your fork

1. Create a Vercel project connected to your public fork, root directory **`web`**,
   framework **Other**, Node **22.x**, install `npm ci`, build `npm run build`,
   output **`public`**. Keep preview deployment protection enabled.
2. Add a stable production domain. Configure the values listed in `web/.env.example`
   as Production environment variables. Set your own repository, domain and numeric
   GitHub administrator IDs. An empty administrator list denies all writes. If the
   project keeps the default `*.vercel.app` host as a redirect to a custom domain,
   set `RP_APP_ORIGIN` to the custom domain and register the OAuth callback below on
   that same domain: config writes and post-login redirects already follow the
   domain the browser is actually using, but the OAuth callback itself still starts
   from `RP_APP_ORIGIN`, so a mismatch adds a cross-domain redirect on every login.
3. Register a GitHub OAuth App with callback
   `https://YOUR-DOMAIN/api/auth/callback/github`. Use exact redirect matching, no
   wildcard, and leave device flow off. Enable expiring OAuth tokens when available.
4. Put `GITHUB_CLIENT_ID`, `GITHUB_CLIENT_SECRET` and a random 32-byte-or-longer
   `AUTH_SECRET` in Vercel as secrets. No provider API key and no server-side GitHub
   PAT are needed. Set credentials only on the production environment.
5. Redeploy. Sign in as an allowed GitHub user who can push to your public fork.

OAuth requests `read:user user:email public_repo` to identify the user (the
`user:email` scope is required so accounts with a private email address can sign in) and commit public model
configuration / trigger the public probe workflow. GitHub's OAuth scope covers
public repositories generally; **the server constrains writes to the one configured
public repository**, checks the numeric administrator allowlist and rechecks both
GitHub identity and current repository push permission on every mutation. It does
not request access to private repositories. Review this scope during GitHub consent.

Auth.js handles state, PKCE, CSRF and an encrypted HttpOnly/Secure SameSite session.
The OAuth access token is never returned by the session endpoint or stored in browser
JavaScript/localStorage. Sessions last at most eight hours and are rejected if the
upstream OAuth token has expired; log in again then. Origin checks protect config
writes and probe dispatches. Saving uses the current Git blob SHA; a conflict leaves
your draft in place and requires a reload/reconciliation, never a forced overwrite.

Reads are public. Everyone can inspect nonprivate settings and sanitized health
results; only authorized users can save or start a probe. OAuth is deliberately
disabled until all credentials and the administrator list are present.

## Site names and route switches

Route checkboxes use **checked = enabled**, unchecked = disabled. With the current
empty disabled lists all routes are checked. Claude's proxy route uses Dragon;
Gemini and Grok use Dragon and Codeyu instead of numbered proxies; GPT uses Dragon only.

Provider order on every page is Claude, Gemini, Grok, ChatGPT, DeepSeek, GLM, KIMI,
Qwen, OpenRouter, MagmaRouter. Routing rows and provider cards can be reordered by
dragging (or with the ↑/↓ buttons); the drag order is saved with the public config.
The health strips are 3px wide. Green routes keep the full bar, gold
(partial model availability or another warning) is three-fifths height, and red
is a quarter height. Gray marks inconclusive checks. Each bar reflects the
result recorded at its timestamp.
Call statistics aggregate one shared window of up to 500 recorded route attempts
per instance, including decision-model attempts, and display them together in one
table in configured provider and route order followed by decision models in chain
order. Previously discarded attempts cannot be recovered when upgrading from the
per-provider window.

### OpenRouter's two roles

OpenRouter is represented by three independently controlled route identities.

| Role | Route ID | Models | Console control |
| --- | --- | --- | --- |
| Native model vendor | `openrouter/native` | Ordinary models registered under OpenRouter, including Dolphin | OpenRouter 模型厂商通路 section in 供应商通路 and its native health result |
| Decisions provider | `openrouter/decisions` | Models whose registry entry has `decision: true` | 决策模型 page, decision ordering, decision switch and dedicated health result |
| Proxy vendor for another provider | `<vendor>/openrouter` | That vendor's models, rewritten through `provider_model_routes` when configured | The OpenRouter proxy summary and vendor path card in 供应商通路, plus 代理映射 |

The OpenRouter vendor paths share credentials and base URL, but their enable
switches, model matrices, health records and call statistics remain separate.
Disabling one does not disable the other. Disabling `claude/openrouter` or another
`<vendor>/openrouter` route also has no effect on either native OpenRouter route. Dolphin (`cognitivecomputations/dolphin-mistral-24b-venice-edition`) is an
ordinary native OpenRouter NSFW model. It stays in the separate NSFW response group
and is not a Decisions model.

The `decision` checkbox is a registry capability marker. A decision model is forced
to the OpenRouter provider, removed from the normal dialog chain, and kept out of
ordinary task-model overrides, low-tier pools, ordinary NSFW response models and
all provider model-name proxy mappings. Its `decision_types` determine whether the
runtime can use it for `noul`, `choice` and `score` questions. The Decisions chain
is sorted by the model registry's explicit `order` and is filtered by capability and
model-level health before each attempt.

Older configuration and probe artifacts remain readable. `openrouter/official` is
normalized to `openrouter/native`, while legacy path names such as `Official` and
`OpenRouter` are recognized when no stable `route_id` is present. New probe output
publishes a stable `route_id` alongside its display name, so future renames do not
change the route identity.

See [the Actions secret migration guide](provider-secrets.md) for the current
secret names and the safe cutover order.

## Probe architecture

### Site-labelled proxy routes

Routes use their upstream site names. Each provider's first route follows the
saved `path_policies` order:

| Provider | First route | Public URL setting | Actions secret |
|---|---|---|---|
| Claude | Dragon | `CLAUDE_DRAGON_BASE_URL` | `CLAUDE_DRAGON_API_KEY` |
| Gemini | Dragon | `GEMINI_DRAGON_BASE_URL` | `GEMINI_DRAGON_API_KEY` |
| Grok | Dragon | `GROK_DRAGON_BASE_URL` | `GROK_DRAGON_API_KEY` |
| GPT | Dragon | `GPT_DRAGON_BASE_URL` | `GPT_DRAGON_API_KEY` |
| DeepSeek | Official | `DEEPSEEK_BASE_URL` | `DEEPSEEK_API_KEY` |
| GLM | Official | `GLM_BASE_URL` | `GLM_API_KEY` |
| Kimi | Dragon | `KIMI_DRAGON_BASE_URL` | `KIMI_DRAGON_API_KEY` |

OpenAI-compatible clients use the `/v1` base. Existing proxies retain their
transport. Claude's proxy builder and Gemini's auxiliary dual client honor the
same order. Missing gateway keys omit those routes.

These are ordinary public nonsecret model settings, editable through the console;
provider credentials belong only in RP-Core Actions secrets.

`.github/workflows/provider-health.yml` runs every three hours from a Cloudflare
Cron Trigger (a `repository_dispatch` with event type `rp_provider_health`), on
model configuration changes and on manual dispatch. It resolves registered
instances, enters each same GitHub Environment used by `instance.yml`, and probes
using that environment's RP-Core secrets. It checks out the public RP-Core code
and only the bounded call counters file from the verified private data repository.
It uses a synthetic probe card and uses non-generating checks. The probe checks
DNS, TCP and TLS, then uses the model list, model details and input token
counting where supported.
It checks DeepSeek balance availability and OpenRouter key limits on their official
endpoints. OpenRouter uses the model list filtered for the current key.
Qwen embedding uses model metadata. Inconclusive checks allow the runtime to
try the route.

Raw responses, key prefixes, URLs, upstream bodies, headers and freeform errors stay
in temporary runner files and are discarded. A whitelist serializer publishes only
status, allowlisted check methods, model IDs, numeric latency/status/counts, timestamp, workflow run ID, public
instance identity and catalog SHA-256:

```
health/<instance-id>/latest.json
health/<instance-id>/history.json
health/<instance-id>/calls.json
```

History keeps 120 compact snapshots and never copies old Calling results. The console
reads those public files on demand, so a probe does not require a new Vercel deployment.
The full engine reads its own instance's snapshot. Expired results, a different
credential source or a different catalog hash fail open; a stale configuration's
health decisions never ban new model routes. Per-instance results and credential
environments remain separate.

The existing private diagnostic probe remains available for live ingress checks and
shadow validation. Its local outputs do not replace the shared dashboard's results.

### Cloudflare scheduler

GitHub `schedule` is deliberately not used anywhere in the runtime: Actions cron can
start late under load, and public-repository schedules are silently disabled after 60
days without activity. The deployment's only clock is one Worker,
`integrations/cloudflare/provider-health-trigger.mjs`, with a single Cron Trigger
`0 * * * *` (UTC, hourly). On every whole-hour tick it decides what that hour means:

- Provider-health probe: when `hour % PROBE_INTERVAL_HOURS == 0` (default 3) it posts
  `rp_provider_health`, the only non-manual trigger `.github/workflows/provider-health.yml`
  accepts.
- Engine wake: at `WAKE_HOURS_UTC` (default `2,5,8,11,14,17,20,23`, i.e. 10:00, 13:00,
  16:00, 19:00, 22:00 and 01:00, 04:00, 07:00 UTC+8) it posts `rp_event` with
  `client_payload.instance_id`, which runs `.github/workflows/instance.yml`. That run
  drains the private inbox and executes whatever maintenance (summary, archive, cleanup,
  daily backup) is due, then pushes to the data repository. `instance.yml` has no
  `schedule:` block, so these wakes are the only periodic engine clock.
- Monthly keepalive: on day 1 at 00:00 UTC it posts `rp_keepalive`, which is the
  dispatch trigger for `.github/workflows/keepalive.yml`.

Bindings:

| Name | Kind | Value |
| --- | --- | --- |
| `PUBLIC_REPOSITORY` | plain | `OWNER/rp-core` (the public fork that receives dispatches) |
| `DISPATCH_TOKEN` | secret | fine-grained token for that public repository, **Contents: Write** only; never private-repository access |
| `INSTANCE_ID` | plain | instance to wake, default `tenshi` |
| `PROBE_INTERVAL_HOURS` | plain, optional | default `3` |
| `WAKE_HOURS_UTC` | plain, optional | comma-separated UTC hours, default `2,5,8,11,14,17,20,23` |
| `KEEPALIVE` | plain, optional | `0` disables the monthly keepalive dispatch |
| `TRIGGER_SECRET` | secret, optional | enables `POST /trigger` and `POST /wake` with `Authorization: Bearer <TRIGGER_SECRET>` |
| `CF_ACCOUNT_ID`, `CF_EMAIL_TOKEN`, `CF_EMAIL_FROM`, `CF_EMAIL_TO` | secrets, optional | Cloudflare Email Sending (REST) for dispatch-failure and reply-failure alerts |

Deploy steps:

1. Edit the existing Worker (or create one) and paste
   `integrations/cloudflare/provider-health-trigger.mjs`.
2. Set the bindings above; `DISPATCH_TOKEN` is a separate secret, not a plain variable.
3. In Triggers → Cron, replace the old expression with exactly `0 * * * *`. A stale
   `0 */3 * * *` still probes correctly but cannot fire the wake hours, and any second
   trigger would double the wakes.
4. Deploy, then `GET <worker-url>/health`: it must answer `ok` with
   `wake_hours_utc` matching the scheduled hours. Run `POST /trigger` and `POST /wake`
   (with `TRIGGER_SECRET`) to see both Actions runs start. The dispatch call returns 204
   even when no workflow matches, so the run is the proof.

Optional alerts: when the four `CF_*` secrets are present, a failed dispatch sends mail
to `CF_EMAIL_TO` addressed to `大小姐`, and reply failures (generation incomplete,
missing answer, rescued partial persistence, timeout, crash) send a detailed error mail
in addition to the Telegram notice. The sender name is `天子·严重` by default; set
`CF_EMAIL_FROM_NAME_CRITICAL` / `CF_EMAIL_FROM_NAME_WARNING` to override. Email Sending
must be enabled for the account (Email → Email Sending).

## Local validation

```
uv run --extra dev --extra full pytest
uv run python scripts/run_compat_tests.py
cd web
npm ci
npm test
npm run build
```

For local browser development copy `web/.env.example` to ignored `web/.env.local`,
use `RP_APP_ORIGIN=http://localhost:3000`, and run `npm run dev`. A local OAuth callback
must be registered separately; never share a production session secret with previews.

Public model configuration changes apply to newly started jobs; an in-flight job
continues with the commit it checked out. Review the generated Git commit and Actions
run when saving. Roll back configuration through a normal Git revert, preserving
private character histories and databases.

CI first validates and loads the current editable model catalog through the actual
runtime. Imported historical regression cases then run against the fixed catalog in
`validation/fixtures/compat-model-config.json`, so their literal historical model IDs
and mocked service catalogs do not reject valid web configuration edits. This fixture
is used only inside the isolated regression sandbox; production and live probes keep
using the editable catalog. See `validation/fixtures/README.md` for the test boundary.
