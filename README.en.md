# RP-Core

[简体中文](README.md) · [English](README.en.md) · [日本語](README.ja.md)　｜　[Model & Liveness Console](https://rp-core.hisoutenshi.uk/)

> Tenshi, let's go for a walk today.

Sure. Wait while I grab a hat. ... What? You're using that line to test the program?

Then I'm going too. The invitation's already written into the example—no backing out now.

**RP-Core is a framework for letting a character stay with you over the long term in a Telegram private chat.** One public codebase can host several characters, each with their persona, memory, and diary stored in separate repositories. Try me first, why don't you—once you've seen how I reply, you can decide who gets the space.

[Offline Demo](#offline-demo) · [Full Engine](#full-engine) · [Deployment](#deploy-the-full-engine) · [Messages and Receipts](#messages-and-receipts) · [Models and Console](#models-and-console) · [Troubleshooting](#troubleshooting) · [Development and Docs](#development-and-documentation)

## Offline Demo

Install Git, Python **3.11+**, and `uv`. You won't need an API key this time, and you don't have to set up a Telegram bot first.

```bash
git clone https://github.com/Hisou-Tenshi/RP-Core.git
cd RP-Core
uv sync --locked --extra dev
uv run --no-sync rp-core init-instance --path instance --demo-event
uv run --no-sync rp-core run --config config/runtime/offline.json --data-root instance
```

On the first run, the result contains `"processed":1`. The [walk invitation](src/rp_core/demo.py) has only one entry—so why are there two lines in the output file `instance/state/outbox.jsonl` for the [example](config/runtime/offline.json)? Take a look at the `text` inside.

```text
哼，正好本小姐也想出去走走。
走吧，路由你来带。
```

I just like saying it in two messages. Now **rerun only the last command**; this time it's `"processed":0`, and the file still has two lines. Saying two things is a far cry from replying to the same message twice, isn't it?

Let's be clear: those two lines are hard-coded in the script. If you leave it to me to improvise, we could argue about where to go until dark.

## Full Engine

### If You Really Do Come Out with Me

Send me photos of whatever you see along the way—single photos or whole albums are both fine. Wait, in that last one, was the grilled dango stall still open? If you quote that earlier line, “This is the place,” I can see which message you mean, too. Images use the corresponding model route according to the configuration, while **audio and video go through the native Gemini SDK route**. I can read documents, and if you need to look up something new, I can use web search as well.

First, don't just send me a photo of a dark cloud and ask whether it's going to rain where you are. The Sword of Hisou can read temperaments, but you need to tell me where you are. Once location and weather services are configured, chat first reads `data/weather_context.json` from the private repository. Only when the snapshot is missing, stale, or the observation point has changed does it query in real time according to the configuration. Mainland China can use QWeather, obtaining forecasts, air quality, and alerts through JWT authentication; other regions, or cases where QWeather credentials are incomplete, can use OpenWeather. See [Weather Snapshots](docs/weather.md).

I think through how to respond first. Memory lookups and calls to controlled tools are both placed in the planning stage; once it reaches expression, evaluation, and rewriting, write-capable tools are turned off. When it's actually sent, I can stream-edit, split messages, send stickers, or add reactions. There are also times when I feel I should be quiet for a while. ... There are—`no_send` is written in there too.

If you say “call me later,” I really will come find you. Remember to configure minute-level sensing and schedule synchronization for the ingress Worker. Things we've talked about leave behind summaries, knowledge chunks, relationship reflections, and deferred intentions; retrieval uses SQLite, FTS, FAISS, and Qwen embedding. Diaries are archived by month to `data/archive/tenshi_diary-YYYY-MM.json`, and I can look back through earlier months too.

I can look through them. What are you staring at my diary for?

### What Goes Where

The public fork contains the shared engine, workflows, model catalog, and console. **Each private data repository in the full engine serves only one user and that user's single Telegram private chat**; character cards, authorization lists, messages, attachments, memories, diaries, and receipts all stay in their own repositories. The public example is a separately written short character card.

![Architecture diagram](docs/diagrams/architecture.en.png)

<details>
<summary>Mermaid source (basis for modifications)</summary>

<!-- rp-diagram: architecture.en -->
```mermaid
flowchart TB
    W["<b>Entry Worker</b><br/>Telegram DM · proactive sensing"]
    S["<b>Scheduler Worker</b><br/>Hourly task check on the hour"]
    Q["<b>Write to private inbox</b><br/>Dispatch instance and event IDs"]
    P["<b>Dispatch by schedule</b><br/>Wake instance or run standalone job"]
    R["<b>Role workflow · instance.yml</b><br/>Read catalog · queues · maintenance"]
    J["<b>Standalone workflow</b><br/>Weather · probe · monthly keepalive"]
    M["<b>Models & tools</b><br/>Retrieval & generation"]
    T["<b>Telegram</b><br/>Send or edit replies"]
    D["<b>Private role repo</b><br/>Memory · receipts · weather snapshots"]
    V["<b>Web console</b><br/>View redacted liveness & call stats"]
    C["<b>Public model catalog</b><br/>Authorize and save via GitHub OAuth"]
    W --> Q
    S --> P
    Q --> R
    P --> R
    P --> J
    R <--> M
    R --> T
    R <--> D
    J --> D
    J --> V
    V --> C
    class W,S entry
    class R,J work
    class Q,D privateData
```

</details>

Standard deployment reads and writes data only as declared in `io.json`; it does not import the private repository's Python or load its `.env`. The private repository is not visible to outsiders, but the runner executing the task still has to check out the data. Choose framework commits, Actions, and execution environments you trust; put keys in platform Secrets, and don't enter them in workflow inputs or public configuration.

### Choose a Runtime Configuration

| Configuration | Engine and entry point | Purpose |
| --- | --- | --- |
| `config/runtime/full.json` | Full engine, processes the private inbox, usually wired in through `full.mjs` | Full functionality and reuse of existing Tenshi data |
| `config/runtime/offline.json` | Minimal native engine, scripted model, file output, local persistence | Offline experience with no API or Telegram |
| `config/runtime/default.json` | Minimal native engine, Telegram polling | Smaller text RP deployment |
| `config/runtime/webhook.json` | Minimal native engine, polling disabled, receives queue events | Lightweight entry point paired with `telegram.mjs` |

The `driver` in `io.json` determines the data format, and the runtime configuration determines the engine. The full engine requires the standard `tenshi-v1` layout and does not accept a custom `session_map` or arbitrary path substitutions. The native engine retains mapping capabilities. For lightweight polling and webhook paths, see [Native Engine Deployment](docs/deploy.md).

## Deploy the full engine

Iku wants me to make a checklist first. Fine: one public fork, one private data repository, one Telegram Bot, and **two** Cloudflare Workers. One receives your messages and performs proactive perception; the other periodically wakes the character, refreshes the weather, performs liveness checks, and keeps things alive.

If you already have Tenshi data, first see [Legacy data integration](docs/full-runtime.md) and [Migration guide](docs/tenshi-migration.md), and skip initializing a new repository.

### 1. Prepare a private data repository for the character

Fork the public repository and enable the Actions workflows you need. Create a new **private** repository, for example `YOUR_ACCOUNT/tenshi-data`, clone it next to the framework directory, then return to the framework directory in your own fork and run the following two commands.

```bash
uv sync --locked --extra dev --extra full
uv run --no-sync rp-core init-instance --path ../tenshi-data --driver tenshi-v1
```

Edit `character.json` and `identity.json` in the private repository. The former holds the character card; the following fields are enough to get started.

```json
{
  "id": "tenshi-example",
  "name": "天子",
  "instructions": "这是独立编写的天子示例。自然交流，不假设与用户已有私人经历。"
}
```

The latter controls who can contact me. Replace all three numbers below with your own Telegram user ID.

```json
{
  "allowed_user_ids": [123456789],
  "telegram": {
    "chat_id": 123456789,
    "allowed_chat_ids": [123456789]
  }
}
```

An empty authorization list means no messages will be received—don't come back and ask me why I left you on read. Next, prepare the data files and use `preflight` to check the layout and dependencies.

```bash
uv run --no-sync rp-core full --task prepare --data-root ../tenshi-data
uv run --no-sync rp-core full --task preflight --data-root ../tenshi-data
```

Commit the data to the private repository's `main` branch. `prepare` will not rebuild an existing database or overwrite the character card. **Do not** run `init-instance` again on a directory with existing I/O. If production credentials are not configured locally, the corresponding `credential_presence` in `preflight` will be `false`.

### 2. Register the instance and configure the GitHub Environment

The public fork's [instance registry](config/instances.json) already contains a default instance.

```json
{
  "schema_version": 1,
  "instances": [
    {
      "id": "tenshi",
      "repository_variable": "RP_TENSHI_REPOSITORY",
      "environment": "tenshi",
      "runtime": "config/runtime/full.json"
    }
  ]
}
```

Configure the following in the public fork's Settings. Fill in model keys according to the channels you enable; there is no need to bring in every provider.

| Type | Name | Value or purpose |
| --- | --- | --- |
| Repository Variable | `RP_TENSHI_REPOSITORY` | `YOUR_ACCOUNT/tenshi-data`. The workflow uses it to filter instances |
| Repository Variable | `RP_LIVE_ENABLED` | Set to `true` after preparation is complete. Controls the production character workflow |
| GitHub Environment | `tenshi` | Matches `environment` in the registry and isolates credentials by character |
| Environment Secret | `RP_INSTANCE_TOKEN` | Read/write access to Contents in the private data repository, including private Release backups |
| Environment Secret | `RP_TELEGRAM_TOKEN` | Token for this character's Bot. Compatible with legacy `TG_TOKEN` |
| Environment Secret | `OPENROUTER_API_KEY` / `RP_MODEL_API_KEY` | OpenRouter channel. The latter is a compatibility alias |
| Environment Secret | `GEMINI_MUMU_API_KEY` / `DEEPSEEK_MUMU_API_KEY` | MUMU proxy channels; each channel uses its own key |
| Environment Secret | `GEMINI_RAPIDAPI_API_KEY` | RapidAPI.cc Gemini channel (native Google protocol, first in default order, native audio/video capable) |
| Environment Secret | `QWEN_API_KEY` | Memory retrieval and writing using Qwen embeddings |
| Environment Secret | `QWEATHER_API_HOST`, `QWEATHER_KID`, `QWEATHER_PROJECT_ID`, `QWEATHER_DEVELOPER_ID`, `QWEATHER_PRIVATE_KEY` | QWeather JWT credentials. Only `QWEATHER_API_HOST` can alternatively be configured as a variable |
| Environment Secrets | Other enabled provider/proxy keys | Follow the public model catalog and workflows; channels without the corresponding key cannot be called |
| Environment Secret | `PERCEPTION_SCHEDULE_SYNC_URL` | Worker's `/internal/perception-schedule` address |
| Environment Secret | `PERCEPTION_SCHEDULE_SYNC_SECRET` | The same scheduled sync secret as the Worker |

Telegram inbox delivery for the full engine comes from the Worker and the private inbox; `full.json` does not poll Telegram itself. Even when there are no new messages in the queue, catch-up scan runs can still perform due maintenance.

If you want to receive alerts and digest-change emails, configure Cloudflare Email Sending's `CF_ACCOUNT_ID`, `CF_EMAIL_TOKEN`, `CF_EMAIL_FROM`, and `CF_EMAIL_TO` in the GitHub Environment's Secrets. **Digest emails may include the original text of changes to private files**; the diary section only provides statistics. Set the recipient address to a mailbox you can reliably monitor.

### 3. Deploy the entry Worker

The entrypoint source is `integrations/cloudflare/full.mjs` and its dependency modules, bundled into `dashboard-worker.mjs`. To paste a single file into the Dashboard, first build it with Node.js.

```bash
node scripts/build_cloudflare.mjs
```

Deploy the generated `integrations/cloudflare/dashboard-worker.mjs`, bind a namespace named `KV`, and fill in the table below.

| Type | Name | Description |
| --- | --- | --- |
| Plain variable | `DATA_REPOSITORY` | Your private data repository, such as `YOUR_ACCOUNT/tenshi-data` |
| Plain variable | `DATA_BRANCH` | `main` |
| Plain variable | `PUBLIC_REPOSITORY` | Your public fork |
| Plain variable | `INSTANCE_ID` | For example, `tenshi`; must already be registered |
| Plain variable | `RP_LIVE_ENABLED` | Set to the string `"true"` after setup is complete |
| Secret | `DATA_TOKEN` | Contents read and write access to the private data repository |
| Secret | `DISPATCH_TOKEN` | Permission to send `repository_dispatch` to the public fork |
| Secret | `TELEGRAM_WEBHOOK_SECRET` | Must match the `secret_token` used in Telegram's `setWebhook` |
| Secret | `PERCEPTION_SCHEDULE_SYNC_SECRET` | Must match the sync secret of the same name in GitHub |

First visit `GET /health` to check whether the entrypoint is enabled. Control endpoints require sync-secret authentication. Leave switching the webhook until Step 5.

When it receives Telegram messages, it batches them first, writes them to the private repository queue, and then dispatches an event containing only IDs to the public repository, so message bodies are never placed in public workflow inputs. For minute-level proactive perception, configure a separate once-per-minute Cron Trigger on this entry Worker (for example, `* * * * *`). Random and scheduled-time perception rely on it to fire rather than GitHub timers trying to hit the exact second. Scheduled entries use a separate KV consumption acknowledgment, so consuming them does not overwrite newly synced schedules.

### 4. Deploy a separate scheduler Worker

If you paste only that single file above and then come back asking why I haven't checked the weather for you—you're still missing one. The [scheduler](integrations/cloudflare/provider-health-trigger.mjs) must be **deployed separately**, and must also be redeployed separately whenever its source is updated.

Configure it with an hourly-on-the-hour Cron Trigger `0 * * * *` (UTC), and bind `PUBLIC_REPOSITORY`, `INSTANCE_ID` (default `tenshi`), and the Secret `DISPATCH_TOKEN`. This token only needs Contents write access to the public fork. The scheduler does not need the private repository token.

| Default time (UTC) | Dispatched event | What it does |
| --- | --- | --- |
| Every hour on the hour | `rp_weather_refresh` | Refresh the weather. The scheduler's `WEATHER_REFRESH_HOURS` defaults to `*`; set it to `off` to disable |
| Every 3 hours | `rp_provider_health` | Public health checks. The interval is controlled by `PROBE_INTERVAL_HOURS` |
| At hours `2,5,8,11,14,17,20,23` | `rp_event` | Wake the instance specified by `INSTANCE_ID` to scan the queue and run due maintenance. Use `WAKE_HOURS_UTC` to change the times |
| 00:00 on the 1st of each month | `rp_keepalive` | [Monthly keepalive](.github/workflows/keepalive.yml) uses this repository's `GITHUB_TOKEN` to update `.github/activity.json`; set `KEEPALIVE=0` to disable |

Weather and health checks cover all configured instances by default. **This repository has removed the GitHub 15-minute catch-up scan**; the [role workflow](.github/workflows/instance.yml) responds only to manual runs and `rp_event`. Scheduled wake events carry only `instance_id`; when the entrypoint dispatches an individual event, it also includes `event_id`.

### 5. Connect the Bot

First stop the old entrypoint for the same role. Set `RP_LIVE_ENABLED` to `true` in both the public fork and the entry Worker, then use Telegram's `setWebhook` to point the Bot at the entry Worker with the matching `secret_token`, and send a message to the Bot. Go to Actions and check **Run private characters**, then verify `inbox/` in the private repository against the messages actually received by Telegram.

Manually selecting `instance_id=tenshi` or `all` also triggers a live run and may send messages and incur costs. To run an offline self-check first, run `uv run --no-sync rp-core full --task shadow`. The GitHub-side `RP_LIVE_ENABLED` also controls monthly keepalive; **the weather and health-check workflows are not controlled by it**.

## Messages and receipts

When something goes wrong, don't just look at whether the logs are red; first determine how far the message actually got. For example, I send you “I've reached the bridge.” Telegram confirms receipt, and only then is the status `sent`. If I decide not to say anything right now, the result is `no_send`. Both count as completed. Merely having the model generate text does not mean it was delivered.

The tricky part is when the request has been sent but the receipt is lost partway through. You may have seen “I've reached the bridge” long ago; if I send it again here, you might think I'm complaining that you're walking too slowly. **When the outcome is unknown, quarantine first; don't rush to resend.**

![Message execution flowchart](docs/diagrams/execution.en.png)

<details>
<summary>Mermaid source (basis for edits)</summary>

<!-- rp-diagram: execution.en -->
```mermaid
flowchart TB
    A["<b>DM or proactive sensing</b><br/>Write to inbox with event ID"]
    B["<b>Scheduled wake or manual queue scan</b><br/>No event ID specified"]
    C["<b>Verify private repo · check out data</b><br/>Try to merge recovery branch"]
    D["<b>Check event receipts</b>"]
    S["<b>Completed or quarantined</b><br/>Skip this event"]
    E["<b>New event or safe to retry</b><br/>Check access · write running receipt"]
    Q["<b>Last send may have succeeded</b><br/>Quarantine · verify delivery"]
    F["<b>Routing & planning</b><br/>Media · recall · tools on demand"]
    G["<b>Expression & review</b><br/>Rewrite as needed · decide to send"]
    N["<b>Intentionally do not send</b><br/>no_send"]
    H["<b>Telegram confirms delivery</b><br/>sent"]
    U["<b>Delivery unclear or partially sent</b><br/>Quarantine · do not resend yet"]
    K["<b>Write back status</b><br/>Save completed receipt"]
    A --> C
    B --> C
    C --> D
    D --> S
    D --> E
    D --> Q
    E -->|Write succeeded| F
    F --> G
    G --> N
    G --> H
    G --> U
    N --> K
    H --> K
    class A,B entry
    class D,G work
    class N,H,K success
    class Q,U caution
    class S muted
```

</details>

- Before making changes to the private queue, merge the recovery branch first. When `event_id` is not specified, you may prioritize catching up on overdue tasks, then process the queue, and finally check for due maintenance. In the queue, `reply` comes before other events; `full.json` processes at most 60 items per batch.
- Before sending, persist the `running` receipt; if it cannot be written, stop. Skip events that are already completed or quarantined. For failures confirmed safe to retry, **make at most 3 attempts, including the first**.
- To handle a quarantined item manually, first verify `.rp/full-receipts/` in the private repository, the chat history, and actual Telegram delivery, then correct the corresponding receipt and the `rp_delivery_quarantined` marker. Items that have reached the retry limit require an explicit reset.
- If write-back to the private main branch fails, the framework attempts to write a recovery branch `bot-staging/*` and stops sending further messages; subsequent tasks first attempt to merge it back. Do not force-push or rebuild the database.
- Timeout cancellation only prevents stale work from initiating new requests, callbacks, or tool actions; it cannot undo network I/O and writes already issued. A hard process-group timeout is the final boundary.

### Maintenance and backups

The [full engine configuration](config/runtime/full.json) sets the interval for checking due items. Summarization must also wait for the execution window. The current workflow opens 00:00–09:00, 12:00–14:00, and 18:00–24:00 in instance local time (this repository uses Beijing time). If the window is closed, wait for the next one; normal waiting does not consume retry attempts.

| Maintenance item | Interval | Result |
| --- | --- | --- |
| Summarization | 3 hours (subject to the execution window) | Updates private state such as knowledge, memory, and relationships |
| History archiving | 7 days | Archives history slices in the old format |
| Daily backup | Each UTC day | Private repository Release; retains 7 daily backups |
| Weekly backup | Each UTC week | Private repository Release; retains 4 weekly backups |
| Cleanup | 24 hours | Tidies chat fields, compresses and rotates logs, and cleans up unreferenced old attachments |
| Private diagnostic health check | 24 hours | Full-runtime private diagnostics. The public dashboard uses a separate health-check workflow |

Activity logs rotate once they reach **10 MiB** after sanitization; other logs rotate during the daily cleanup, retaining the three most recent days of archives. Completed inbox entries expire after seven days. Deduplication receipts stay in the repository. The main branch retains attachments from the current week and the previous full week in Beijing time (UTC+8, Monday through Sunday). Unreferenced attachments from two or more weeks back move to verified permanent Releases grouped by download week (`rp-media-YYYY-Www`). Daily and weekly snapshot rotation never deletes these Releases.

For backups, first verify that the destination repository is private, copy the database using SQLite's consistent snapshot API, then package it into a ZIP and upload it to a private Release. For manual backups, use `rp-core full --task daily-backup` or `weekly-backup`, and include the private `--data-root`, credentials, and an explicit `RP_ALLOW_LIVE=1`.

## Models and Console

When the liveness check in the console turns green, I’m happy for you too, but don’t assume that means everything is fine. A green check only means the service can respond to this probe. Upstream model generation may still fail, streaming connections may drop midway, and tool calls may get stuck on permissions, parameters, or downstream APIs. To really judge how stable things have been lately, look through the summary of the most recent 500 attempts and see where failures are concentrated.

The full engine reads the public model catalog from [`model-config.json`](src/rp_core/compat_runtime/model-config.json). Claude, GPT, Gemini, Grok, DeepSeek, GLM, Kimi, etc. are integrated according to the configuration and can go through official, OpenRouter, MagmaRouter, or proxy routes. The native engine separately reads `config/runtime/default.json`.

Before changing anything, find the right place first.

| What you want to change | Where to look in the console |
| --- | --- |
| Who handles this message | Model registry, conversation routing. Conversations are divided into five tiers: `max`, `high`, `medium`, `low`, and `minimal` |
| Who makes judgments, performs pre-routing, reviews, or summarizes | Decision models, auxiliary models |
| Which provider to try first, which to switch to on failure, and what the same model is called elsewhere | Provider routes, proxy mappings. Configure [Secrets](docs/provider-secrets.md) for the paths actually enabled |
| Which embedding to use for memory retrieval | System settings. **Changing the model or dimensions will not automatically migrate existing vectors**; plan the index migration first |

[The online console](https://rp-core.hisoutenshi.uk/) displays this repository’s results. After deploying your own [`web/`](web/), you can use GitHub OAuth to save changes to your own public fork. Renaming a model updates route references. When adding a model, choose the candidates and then click “Add”.

Liveness checks are run by the **RP provider health** workflow (triggered on a schedule, manually, or after catalog changes). It uses the keys in each instance’s Environment to perform non-generation checks and reads `system/provider_call_history.json` from the private repository. The console only displays these three sanitized results from the public repository.

```text
health/<instance>/latest.json
health/<instance>/history.json
health/<instance>/calls.json
```

`calls.json` tracks up to the most recent 500 attempts, including decision calls. Detailed records remain in the private repository.

### Deploying your own console

1. Import your public fork into Vercel, set Root Directory to `web`, Node.js `22.x`, install with `npm ci`, build with `npm run build`, and set the output directory to `public`.
2. Configure `RP_PUBLIC_REPOSITORY`, `RP_PUBLIC_BRANCH`, `RP_APP_ORIGIN`, and the list of numeric GitHub admin IDs `RP_ADMIN_IDS` according to `web/.env.example`.
3. Create a GitHub OAuth App and set the callback URL to `https://YOUR_DOMAIN/api/auth/callback/github`. Configure `GITHUB_CLIENT_ID`, `GITHUB_CLIENT_SECRET`, and a random `AUTH_SECRET` in Vercel.
4. Sign in and save with an account that is on the allowlist and has push permission on the target public repository.

OAuth requests `read:user user:email public_repo` (`user:email` is used to retrieve a primary email address for accounts with a hidden email; without it, login may fail with `error=Configuration`). The server only writes to the configured public repository, uses Git blob SHAs for conflict checks, requests no private repository permissions, and does not read model keys, character cards, or chat history. New tasks after saving use the new commit, while tasks already running continue using the old commit they checked out. See [Console documentation](docs/console.md) for more.

### Adding another character

If you want to add another character, don't cram it into an existing private repo. Create a new private repo for the new character and run an independent instance, so its persona, memory, and data remain separate. Framework code and the model catalog can be shared, saving you from maintaining the same capabilities multiple times. Add a record to [`config/instances.json`](config/instances.json), with its own repository variables, Environment, entry Worker, and webhook. If you need scheduled queue scans, remember to set up wake-ups for the new instance as well. Shared workflows are queued per instance.

Under the same deployment, subsequent tasks will use the updated framework. You still need to sync your own fork with upstream yourself. If you want to change what I like to eat, edit the private character card—don't casually make every character across the whole repo love peaches.

## Troubleshooting

Not getting a reply from me? Don't fire off five question marks in a row—check in this order.

1. Whether `allowed_user_ids` / `chat_id` in `identity.json` refer to you. Whether `RP_LIVE_ENABLED` is true on both GitHub and the Worker.
2. The entry Worker's `GET /health`, the Telegram webhook's `secret_token`, the `KV` binding, and `DATA_TOKEN` permissions.
3. Whether the second Worker has been redeployed, whether Cron is `0 * * * *`, and which repo `PUBLIC_REPOSITORY` and `DISPATCH_TOKEN` point to.
4. First check the log from the latest run of **Run private characters**. Confirm that no other old entry point is still consuming the same character at the same time.
5. For queue backlog, check `.rp/full-receipts/` and quarantine markers. For write-back conflicts, check `bot-staging/*`; don't force-push `main`.

## Development and Documentation

Run the following checks from the repository root. The tests use synthetic data, mocks, temporary databases, and local Git remotes.

```bash
uv sync --locked --extra dev --extra full
uv run --no-sync pytest
uv run --no-sync python scripts/run_compat_tests.py
node --test tests/test_cloudflare*.mjs
uv run --no-sync ruff check .
uv run --no-sync ruff format --check .
uv run --no-sync python scripts/export_schemas.py --check
uv run --no-sync python scripts/audit_public.py
uv run --no-sync python scripts/review_runtime_manifest.py --check
node scripts/build_cloudflare.mjs --check
node scripts/build_readme_diagrams.mjs --check
uv run --no-sync python -m build --no-isolation
```

The compatibility suite first validates the current editable model catalog, then runs legacy regressions against a fixed historical catalog in an isolated environment, so that a model rename on the website will not cause false failures due to hard-coded historical values.

Use Node.js 22.x to test the console.

```bash
npm ci --prefix web
npm test --prefix web
npm run build --prefix web
```

The default `selfcheck` for `rp-core full --task shadow` is only an offline dependency check. Explicitly adding `--shadow-task probe` accesses real services. `--shadow-task reply` actually calls the model to generate synthetic replies (which may incur charges), but Telegram delivery is replaced with shadow transport. A successful shadow run and an all-green test suite do not mean production or stress validation is complete.

<details>
<summary>Repository layout and diagram maintenance</summary>

```text
src/rp_core/                  公开宿主、协议、I/O 与执行逻辑
src/rp_core/compat_runtime/   完整引擎、公共模型目录与来源清单
config/                      实例注册表和运行配置
integrations/cloudflare/     完整/轻量入口、定时触发器与单文件产物
web/                         Vercel OAuth 模型控制台
health/                      允许公开的脱敏探活结果
schemas/                     版本化 JSON Schema
scripts/                     构建、验证、探活与审查工具
tests/                       框架与入口回归
validation/                  合成兼容回归及固定历史夹具
docs/                        架构、接入、接口与恢复说明
```

Diagrams are rendered with Mermaid CLI's ELK layout, and connector lines run only horizontally or vertically. After changing diagram sources in the collapsible sections of the trilingual READMEs, run the following three commands from the repository root with Node.js 22 to regenerate the six PNGs and the verification manifest. For browser setup, see the [diagram maintenance instructions](docs/diagrams/README.md).

```bash
npm ci --prefix docs/diagrams
npm run build --prefix docs/diagrams
npm run check --prefix docs/diagrams
```

</details>

| Document | Contents |
| --- | --- |
| [Full runtime](docs/full-runtime.md) | Full features, legacy layout, production onboarding, and cutover details |
| [Console](docs/console.md) | OAuth, public model catalog, health probes, and Vercel setup |
| [Data interface](docs/private-adapter.md) | Declarative private data I/O. Some sections apply to the native engine |
| [Weather snapshots](docs/weather.md) | QWeather JWT, hourly/daily forecasts and CN AQI, scheduled refreshes, and snapshots |
| [Native engine deployment](docs/deploy.md) | Lightweight polling and webhook paths |
| [Model-path Secrets](docs/provider-secrets.md) | Reference for provider, proxy, and Secret configuration |
| [rp/1 protocol](docs/protocol-v1.md) | Orchestration and optional standard input/output extension interfaces |
| [Compatibility commitments](docs/compatibility.md) | Data and protocol compatibility commitments |
| [Security boundaries](docs/security-and-review.md) | Public/private boundaries and trust model |
| [Review fixes](docs/review-fixes.md) | R1–R10 fixes, performance optimizations, and validation boundaries |
| [Commit identity](docs/commit-identity.md) | Attribution settings for public maintenance tasks and private role commits |

All right, we can talk more on the way.

Why are you still standing there? I've already put my hat on.

## License

All project code, documentation, original examples, and generated assets in this repository are licensed uniformly under [AGPL-3.0-only](LICENSE), including Tenshi derivative code released under this license with authorization from the same copyright holder, with no separate permissive-license exception. See [NOTICE](NOTICE) for provenance and copyright information. External dependencies retain their respective licenses; see [dependency license boundaries](THIRD_PARTY_LICENSES.md). Public examples do not contain the original project's private history, databases, keys, or sticker assets.

When the web console in this repository runs at `https://rp-core.hisoutenshi.uk/`, the main site's [Terms of Service](https://hisoutenshi.uk/terms-and-conditions/), [Privacy Policy](https://hisoutenshi.uk/privacy-policy/), and [Text Content Terms](https://hisoutenshi.uk/terms-and-conditions/#content-license) also apply. The code license remains AGPL-3.0-only (not subject to the text's No Capture restriction), while original non-code web text under the main site's policies is provided under All Rights Reserved + No Capture (NC means No Capture, not NonCommercial). The main site's policies apply generally to all existing and future subdomains under `hisoutenshi.uk` and all existing and future folders/paths of the root domain; new subdomains or directories are included automatically without having to update a list entry by entry.
