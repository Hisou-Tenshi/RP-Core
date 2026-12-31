# RP-Core

[简体中文](README.md) · [English](README.en.md) · [日本語](README.ja.md)　｜　[模型与探活控制台](https://rp-core.hisoutenshi.uk/)

> 天子，今天一起去散步吧。

去啊。等我拿个帽子。……什么，拿这句话来测程序的？

那也去。邀请都写进示例了，别想赖账。

**RP-Core 是个让角色在 Telegram 私聊里跟你长期相处的框架。** 一套公开代码可以带好几个角色，各自的人设、记忆和日记分仓存。先拿本小姐试一回，等你看过我怎么回话，再决定给谁腾地方。

[离线试玩](#离线试玩) · [完整引擎](#完整引擎) · [部署](#部署完整引擎) · [消息与回执](#消息与回执) · [模型与控制台](#模型与控制台) · [排障](#排障) · [开发与文档](#开发与文档)

## 离线试玩

装好 Git、Python **3.11+** 和 `uv`。这回用不着 API key，也不用先建 Telegram Bot。

```bash
git clone https://github.com/Hisou-Tenshi/RP-Core.git
cd RP-Core
uv sync --locked --extra dev
uv run --no-sync rp-core init-instance --path instance --demo-event
uv run --no-sync rp-core run --config config/runtime/offline.json --data-root instance
```

第一次跑，结果里有 `"processed":1`。[散步的邀请](src/rp_core/demo.py)只有一条，怎么[示例](config/runtime/offline.json)的输出文件 `instance/state/outbox.jsonl` 里有两行？看看里面的 `text`。

```text
哼，正好本小姐也想出去走走。
走吧，路由你来带。
```

我就爱分两句说。现在**只重跑最后那条命令**，这次是 `"processed":0`，文件还是两行。说两句跟把同一条消息回两遍，差得远了吧。

说好了，这两句是脚本写死的。真让我临场发挥，光是往哪儿走，咱俩就能吵到天黑。

## 完整引擎

### 要是真跟我出去一趟

路上看见什么就拍给我，单张照片、整组相册都行。等等，刚才那张里，卖烤团子的摊子是不是还开着？你引用上回那句“就这家”，我也能看见你指的是哪条。图片按配置走对应的模型通路，**语音和视频要走原生 Gemini SDK 通路**。文档能读，要查点新鲜事还能用网页搜索。

先说好，别光拍一张乌云就问我你那儿下不下雨。绯想之剑能看气质，你倒是告诉我你在哪儿啊。配好位置和天气服务后，聊天时优先读私密仓的 `data/weather_context.json`。快照缺失、过期或观测点变了，才按配置实时查询。中国内地可用和风天气，经 JWT 认证获取预报、空气质量和预警，其他地区或和风凭据不全时可用 OpenWeather。见[天气快照](docs/weather.md)。

我要怎么回，先在心里过一遍。查记忆、调受控工具都放在计划阶段，到了表达、评估和重写就关掉写工具。真发出去时可以流式编辑、分段、发贴纸或点个表情。也有我觉得该安静一会儿的时候。……有的，`no_send` 都写进去了。

你说“晚点再叫我”，我可真会来找你。记得配好入口 Worker 的分钟级感知和日程同步。聊过的事会留下摘要、知识分片、关系反思和延迟意图，检索用 SQLite、FTS、FAISS 和 Qwen embedding。日记按月归档到 `data/archive/tenshi_diary-YYYY-MM.json`，以前的月份我也能翻。

我能翻。你盯着我的日记看什么？

### 哪些东西放在哪儿

公开 fork 放共享引擎、工作流、模型目录和控制台。**完整引擎的每个私密数据仓只服务一位用户和他的一个 Telegram 私聊**，角色卡、授权名单、消息、附件、记忆、日记和回执都留在各自的仓里。公开示例是另写的简短角色卡。

![架构图](docs/diagrams/architecture.zh.png)

<details>
<summary>Mermaid 源码（修改依据）</summary>

<!-- rp-diagram: architecture.zh -->
```mermaid
flowchart TB
    W["<b>入口 Worker</b><br/>Telegram 私聊 · 主动感知"]
    S["<b>调度 Worker</b><br/>每小时整点检查任务"]
    Q["<b>写入私密 inbox</b><br/>再派发实例 ID 和事件 ID"]
    P["<b>按计划派发</b><br/>唤醒实例或触发独立任务"]
    R["<b>角色工作流 · instance.yml</b><br/>读取模型目录，处理队列与维护"]
    J["<b>独立工作流</b><br/>天气 · 探活 · 月度保活"]
    M["<b>模型与工具</b><br/>检索与生成"]
    T["<b>Telegram</b><br/>发送或编辑回复"]
    D["<b>私密角色仓</b><br/>记忆 · 回执 · 天气快照"]
    V["<b>网页控制台</b><br/>查看脱敏探活与调用统计"]
    C["<b>公开模型目录</b><br/>经 GitHub OAuth 授权保存"]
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

标准部署只按 `io.json` 的声明读写数据，不导入私密仓的 Python，也不加载它的 `.env`。私密仓对外人不可见，执行任务的运行器却得把数据检出。选好你信任的框架提交、Actions 和执行环境，密钥放平台 Secrets，别填进工作流输入或公开配置。

### 选一份运行配置

| 配置 | 引擎与入口 | 用途 |
| --- | --- | --- |
| `config/runtime/full.json` | 完整引擎，处理私密 inbox，通常由 `full.mjs` 接入 | 完整功能与既有 Tenshi 数据复用 |
| `config/runtime/offline.json` | 精简原生引擎，脚本模型、文件输出、本地持久化 | 无 API、无 Telegram 的离线体验 |
| `config/runtime/default.json` | 精简原生引擎，Telegram 轮询 | 较小的文本 RP 部署 |
| `config/runtime/webhook.json` | 精简原生引擎，关闭轮询，接收队列事件 | 搭配 `telegram.mjs` 的轻量入口 |

`io.json` 的 `driver` 决定数据格式，运行配置决定引擎。完整引擎要求标准 `tenshi-v1` 布局，不接受自定义 `session_map` 或任意路径替换。原生引擎保留映射能力。轻量轮询和 webhook 路径见[原生引擎部署](docs/deploy.md)。

## 部署完整引擎

衣玖要我先列张清单。好吧，公开 fork 一个，私密数据仓一个，Telegram Bot 一个，Cloudflare Worker **两个**。一个接你的消息、做主动感知，另一个定时唤醒角色、刷新天气、探活和保活。

手头已有 Tenshi 数据的，先看[旧数据接入](docs/full-runtime.md)和[迁移说明](docs/tenshi-migration.md)，跳过新仓初始化。

### 1. 给角色准备私密数据仓

Fork 公开仓并启用需要的 Actions 工作流。新建一个**私密**仓，例如 `YOUR_ACCOUNT/tenshi-data`，clone 到框架目录旁边，然后回到你自己 fork 的框架目录运行下面两条命令。

```bash
uv sync --locked --extra dev --extra full
uv run --no-sync rp-core init-instance --path ../tenshi-data --driver tenshi-v1
```

在私密仓编辑 `character.json` 和 `identity.json`。前者写角色卡，下面这几项就能起步。

```json
{
  "id": "tenshi-example",
  "name": "天子",
  "instructions": "这是独立编写的天子示例。自然交流，不假设与用户已有私人经历。"
}
```

后者管谁能来找我。把下面三处数字都换成你自己的 Telegram 用户 ID。

```json
{
  "allowed_user_ids": [123456789],
  "telegram": {
    "chat_id": 123456789,
    "allowed_chat_ids": [123456789]
  }
}
```

授权列表留空就不会接收消息，别回头问我为什么已读不回。接着准备数据文件，用 `preflight` 检查布局和依赖。

```bash
uv run --no-sync rp-core full --task prepare --data-root ../tenshi-data
uv run --no-sync rp-core full --task preflight --data-root ../tenshi-data
```

把数据提交到私密仓 `main`。`prepare` 不会重建已有数据库，也不覆盖角色卡。**不要**对已有 I/O 的目录重复跑 `init-instance`。本地没有配置线上凭据时，`preflight` 中相应的 `credential_presence` 会是 `false`。

### 2. 注册实例，配置 GitHub Environment

公开 fork 的 [实例注册表](config/instances.json) 已经有一个默认实例。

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

到公开 fork 的 Settings 里配下面这些。模型密钥按启用的通路填，没必要把每一家都请来。

| 类型 | 名称 | 值或用途 |
| --- | --- | --- |
| Repository Variable | `RP_TENSHI_REPOSITORY` | `YOUR_ACCOUNT/tenshi-data`。工作流用它筛选实例 |
| Repository Variable | `RP_LIVE_ENABLED` | 准备完成后设为 `true`。控制正式角色工作流 |
| GitHub Environment | `tenshi` | 与注册表 `environment` 一致，按角色隔离凭据 |
| Environment Secret | `RP_INSTANCE_TOKEN` | 私密数据仓 Contents 读写权限，含私密 Release 备份 |
| Environment Secret | `RP_TELEGRAM_TOKEN` | 该角色 Bot 的 token。兼容旧 `TG_TOKEN` |
| Environment Secret | `OPENROUTER_API_KEY` / `RP_MODEL_API_KEY` | OpenRouter 通路。后者是兼容别名 |
| Environment Secret | `GEMINI_MUMU_API_KEY` / `DEEPSEEK_MUMU_API_KEY` | MUMU 代理通路，两条通路分别配自己的密钥 |
| Environment Secret | `GEMINI_RAPIDAPI_API_KEY` | RapidAPI.cc Gemini 通路（Google 原生协议，默认第一顺位，支持原生音视频） |
| Environment Secret | `QWEN_API_KEY` | 使用 Qwen embedding 的记忆检索与写入 |
| Environment Secret | `QWEATHER_API_HOST`、`QWEATHER_KID`、`QWEATHER_PROJECT_ID`、`QWEATHER_DEVELOPER_ID`、`QWEATHER_PRIVATE_KEY` | 和风天气 JWT 凭据。其中只有 `QWEATHER_API_HOST` 可以改用变量 |
| Environment Secrets | 其他启用的供应商/代理 key | 以公开模型目录和工作流为准，缺少对应密钥的通路无法调用 |
| Environment Secret | `PERCEPTION_SCHEDULE_SYNC_URL` | Worker 的 `/internal/perception-schedule` 地址 |
| Environment Secret | `PERCEPTION_SCHEDULE_SYNC_SECRET` | 与 Worker 相同的定时同步密钥 |

完整引擎的 Telegram 收件来自 Worker 和私密 inbox，`full.json` 自己不轮询 Telegram。队列里没新消息时，补扫运行仍能执行到期维护。

想收告警和摘要变更邮件，可以在 GitHub Environment 的 Secrets 里配 Cloudflare Email Sending 的 `CF_ACCOUNT_ID`、`CF_EMAIL_TOKEN`、`CF_EMAIL_FROM`、`CF_EMAIL_TO`。**摘要邮件可能带出私密档案改动的原文**，日记部分只给统计。把收件地址设成你自己看得牢的信箱。

### 3. 部署入口 Worker

入口源码是 `integrations/cloudflare/full.mjs` 及其依赖模块，打包为 `dashboard-worker.mjs`。要在 Dashboard 里粘贴单文件，先用 Node.js 构建。

```bash
node scripts/build_cloudflare.mjs
```

部署生成的 `integrations/cloudflare/dashboard-worker.mjs`，绑定名为 `KV` 的命名空间，填好下表。

| 类型 | 名称 | 说明 |
| --- | --- | --- |
| 普通变量 | `DATA_REPOSITORY` | 你的私密数据仓，如 `YOUR_ACCOUNT/tenshi-data` |
| 普通变量 | `DATA_BRANCH` | `main` |
| 普通变量 | `PUBLIC_REPOSITORY` | 你的公开 fork |
| 普通变量 | `INSTANCE_ID` | 例如 `tenshi`，必须已注册 |
| 普通变量 | `RP_LIVE_ENABLED` | 完成接入后设为字符串 `"true"` |
| Secret | `DATA_TOKEN` | 私密数据仓 Contents 读写权限 |
| Secret | `DISPATCH_TOKEN` | 向公开 fork 发送 `repository_dispatch` 的权限 |
| Secret | `TELEGRAM_WEBHOOK_SECRET` | 与 Telegram `setWebhook` 的 `secret_token` 一致 |
| Secret | `PERCEPTION_SCHEDULE_SYNC_SECRET` | 与 GitHub 同名同步密钥一致 |

先访问 `GET /health` 看入口是否启用。控制接口需要同步密钥认证。切换 webhook 留到第 5 步。

它收到 Telegram 消息后先合批、写入私密仓队列，再向公开仓派发只带 ID 的事件，不在公网工作流输入里塞消息正文。需要分钟级主动感知时，给这个入口 Worker 另配每分钟一次的 Cron Trigger（例如 `* * * * *`），随机与指定时间的感知靠它触发，不靠 GitHub 定时器掐秒表。定时日程用独立 KV 消费确认，避免消费时覆盖新同步的日程。

### 4. 另部署一个调度 Worker

只贴了前面那个单文件就回来，说我怎么没替你查天气？还差一个呢。[调度器](integrations/cloudflare/provider-health-trigger.mjs)要**单独部署**，更新源码后也要单独重新部署。

给它配每小时整点触发的 Cron `0 * * * *`（UTC），绑定 `PUBLIC_REPOSITORY`、`INSTANCE_ID`（默认 `tenshi`）和 Secret `DISPATCH_TOKEN`。这个令牌只需要公开 fork 的 Contents 写权限。调度器用不到私密仓令牌。

| 默认时间（UTC） | 派发事件 | 做什么 |
| --- | --- | --- |
| 每小时整点 | `rp_weather_refresh` | 刷新天气。调度器的 `WEATHER_REFRESH_HOURS` 默认 `*`，设为 `off` 可停 |
| 每 3 小时 | `rp_provider_health` | 公开探活。间隔由 `PROBE_INTERVAL_HOURS` 控制 |
| `2,5,8,11,14,17,20,23` 点 | `rp_event` | 唤醒 `INSTANCE_ID` 指定的实例，扫队列和到期维护。用 `WAKE_HOURS_UTC` 改时间 |
| 每月 1 日 00:00 | `rp_keepalive` | [月度保活](.github/workflows/keepalive.yml)用本仓 `GITHUB_TOKEN` 更新 `.github/activity.json`，设 `KEEPALIVE=0` 可停 |

天气与探活默认覆盖所有已配置实例。**本仓已取消 GitHub 每 15 分钟补扫**，[角色工作流](.github/workflows/instance.yml)只响应手动运行和 `rp_event`。定时唤醒只带 `instance_id`，入口派发单个事件时还带 `event_id`。

### 5. 接通 Bot

先停掉同一角色的旧入口。在公开 fork 和入口 Worker 两处把 `RP_LIVE_ENABLED` 设为 `true`，再用 Telegram 的 `setWebhook` 把 Bot 指向入口 Worker，带上匹配的 `secret_token`，给 Bot 发一句话。去 Actions 看 **Run private characters**，核对私密仓 `inbox/` 和 Telegram 实际收到的消息。

手动选 `instance_id=tenshi` 或 `all` 也会正式执行，可能发消息并产生费用。想先离线自检就跑 `uv run --no-sync rp-core full --task shadow`。GitHub 这边的 `RP_LIVE_ENABLED` 也控制月度保活，**天气和探活工作流不受它控制**。

## 消息与回执

出错时别只看日志红不红，先看消息到底走到哪一步。比如我给你发一句“到桥边了”，Telegram 确认收到了，状态才是 `sent`。我要是决定这会儿不吭声，结果就是 `no_send`。这两种都算办完了。光是模型生成了文字，可不能算送到了。

麻烦的是请求已经发出，回执却在半路丢了。你那边说不定早就看见“到桥边了”，我这边再发一遍，你还以为我嫌你走得慢。**结果不明先隔离，别急着重发。**

![消息运行流程图](docs/diagrams/execution.zh.png)

<details>
<summary>Mermaid 源码（修改依据）</summary>

<!-- rp-diagram: execution.zh -->
```mermaid
flowchart TB
    A["<b>私聊消息或主动感知</b><br/>写入 inbox，指定事件 ID"]
    B["<b>定时唤醒或手动扫队列</b><br/>不指定事件 ID"]
    C["<b>校验私密仓，检出数据</b><br/>尝试合并恢复分支"]
    D["<b>检查事件回执</b>"]
    S["<b>已完成或已隔离</b><br/>跳过该事件"]
    E["<b>新事件或可安全重试</b><br/>校验权限，先写 running 回执"]
    Q["<b>上次可能已发送</b><br/>隔离，核对送达情况"]
    F["<b>路由与计划</b><br/>处理媒体、检索记忆、按需调用工具"]
    G["<b>表达与审查</b><br/>按需重写，决定是否发送"]
    N["<b>主动不发</b><br/>no_send"]
    H["<b>Telegram 确认送达</b><br/>sent"]
    U["<b>送达不明或部分发送</b><br/>隔离，暂不重发"]
    K["<b>写回状态</b><br/>保存 completed 回执"]
    A --> C
    B --> C
    C --> D
    D --> S
    D --> E
    D --> Q
    E -->|写入成功| F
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

- 操作私密队列前先合并恢复分支。未指定 `event_id` 时可优先补跑逾期任务，再处理队列，最后检查到期维护。队列里 `reply` 排在其他事件前面，`full.json` 每批最多处理 60 项。
- 发送前先持久化 `running` 回执，写不成就停。已完成或已隔离的事件跳过。确认可安全重试的失败，**连首次在内最多尝试 3 次**。
- 要手动处理隔离项，先核对私密仓 `.rp/full-receipts/`、聊天历史和 Telegram 实际送达情况，再修正对应回执与 `rp_delivery_quarantined` 标记。达到重试上限的需要显式重置。
- 私密主分支写回失败时，框架会尝试写入 `bot-staging/*` 恢复分支并停止继续发送，后续任务先尝试汇流。别强推，也别重建数据库。
- 超时取消只阻止过期工作发起新请求、回调或工具动作，撤销不了已经发出的网络 I/O 和写入。进程组硬超时是最后边界。

### 维护与备份

[完整引擎配置](config/runtime/full.json)定的是检查到期的间隔。摘要还要等执行窗口，当前工作流按实例本地时间开放 00:00–09:00、12:00–14:00、18:00–24:00（本仓用北京时间）。窗口没开就等下回，正常等待不扣重试次数。

| 维护项 | 间隔 | 结果 |
| --- | --- | --- |
| 摘要 | 3 小时（受执行窗口约束） | 更新知识、记忆与关系等私密状态 |
| 历史归档 | 7 天 | 按旧格式归档历史切片 |
| 每日备份 | 每个 UTC 日 | 私密仓 Release，保留 7 个每日备份 |
| 每周备份 | 每个 UTC 周 | 私密仓 Release，保留 4 个每周备份 |
| 清理 | 24 小时 | 整理聊天字段、压缩轮转日志、清理未引用旧附件 |
| 私密诊断探活 | 24 小时 | 完整运行时私密诊断。公共面板另走探活工作流 |

活动日志清洗后达到 **10 MiB** 就轮转，其余日志每天清理时轮转，保留最近三个归档日。已完成的收件事件满七天后清除，保留去重回执。主分支保留北京时间本周和上一个完整自然周的聊天附件。上上周及更早且无活跃引用的附件按下载周存入 **永久保存 · 聊天附件**（`rp-media-YYYY-Www`），校验成功后移出主分支。日备、周备只轮换各自的快照，永不删除永久附件。详见[数据布局与归档](docs/full-runtime.md)。

备份时先核实目标仓为私密仓，用 SQLite 的一致快照 API 复制数据库，再打包成 ZIP 上传到私密 Release。手动备份用 `rp-core full --task daily-backup` 或 `weekly-backup`，带好私密 `--data-root`、凭据和显式 `RP_ALLOW_LIVE=1`。

## 模型与控制台

控制台里探活绿了，我也替你高兴，但先别把它当成万事大吉。探活绿只说明服务能响应这次检查，上游模型生成可能照样报错，流式连接可能半路断掉，工具调用也可能卡在权限、参数或下游接口上。真想判断最近稳不稳，翻翻最近 500 次尝试的汇总，看看失败集中在哪条通路。

完整引擎从 [`model-config.json`](src/rp_core/compat_runtime/model-config.json) 读公开模型目录。Claude、GPT、Gemini、Grok、DeepSeek、GLM、Kimi 等按配置接入，可走官方、OpenRouter、MagmaRouter 或代理通路。原生引擎另读 `config/runtime/default.json`。

你想改什么，先找对地方。

| 想改的事 | 去控制台看哪里 |
| --- | --- |
| 谁来接这句话 | 模型注册表、对话路由。对话分 `max`、`high`、`medium`、`low`、`minimal` 五档 |
| 谁来做判断、预路由、审查或摘要 | 决策模型、辅助模型 |
| 先走哪家、哪条出错就换、同一模型在别处叫什么 | 供应商通路、代理映射。按实际启用的路径配 [Secrets](docs/provider-secrets.md) |
| 记忆检索用哪个 embedding | 系统设置。**改模型或维度不会自动迁移旧向量**，先规划索引迁移 |

[线上控制台](https://rp-core.hisoutenshi.uk/)展示本仓的结果。部署自己的 [`web/`](web/) 后，可通过 GitHub OAuth 把修改保存到自己的公开 fork。改名会同步路由引用。新增模型时，选好候选还得点一下“添加”。

探活由 **RP provider health** 工作流执行（定时、手动或目录变更后触发）。它使用各实例 Environment 里的 key 做非生成检查，读取私密仓 `system/provider_call_history.json`。控制台只展示公开仓里这三份脱敏结果。

```text
health/<instance>/latest.json
health/<instance>/history.json
health/<instance>/calls.json
```

`calls.json` 统计最近最多 500 次尝试，包含决策调用。明细留在私密仓。

### 自己部署控制台

1. Vercel 导入你的公开 fork，Root Directory 设 `web`，Node.js `22.x`，安装 `npm ci`，构建 `npm run build`，输出目录 `public`。
2. 按 `web/.env.example` 配置 `RP_PUBLIC_REPOSITORY`、`RP_PUBLIC_BRANCH`、`RP_APP_ORIGIN` 和数字 GitHub 管理员 ID 列表 `RP_ADMIN_IDS`。
3. 建 GitHub OAuth App，回调地址填 `https://YOUR_DOMAIN/api/auth/callback/github`。在 Vercel 配 `GITHUB_CLIENT_ID`、`GITHUB_CLIENT_SECRET` 和随机 `AUTH_SECRET`。
4. 用“在允许列表内、且对目标公开仓有 push 权限”的账号登录保存。

OAuth 申请 `read:user user:email public_repo`（`user:email` 是给隐藏邮箱的账号取主邮箱用的，少了它可能登录报 `error=Configuration`）。服务端只写配置的公开仓，用 Git blob SHA 做冲突检查，不申请私密仓权限，也不读模型 key、角色卡或聊天历史。保存后的新任务用新提交，已经在跑的任务继续用它检出的旧提交。更多见[控制台说明](docs/console.md)。

### 再添一个角色

想再加一个角色，别往现有私密仓里硬塞。新角色开新的私密仓，跑独立实例，人设、记忆和数据各归各的，框架代码和模型目录可以共用，省得同一份能力维护好几遍。在 [`config/instances.json`](config/instances.json) 加一条记录，给它自己的仓库变量、Environment、入口 Worker 和 webhook。需要定时扫队列，记得也给新实例安排唤醒。共享工作流按实例排队。

同一套部署下，后续任务会用更新后的框架。你自己的 fork 还得自己同步上游。改我爱吃什么就去改私密角色卡，别顺手让全仓的角色都爱吃桃子。

## 排障

没收到我的回话？先别连发五个问号，按这个顺序查。

1. `identity.json` 的 `allowed_user_ids` / `chat_id` 是不是你自己。`RP_LIVE_ENABLED` 在 GitHub 和 Worker 两边是否都为真。
2. 入口 Worker `GET /health`、Telegram webhook 的 `secret_token`、`KV` 绑定与 `DATA_TOKEN` 权限。
3. 第二个 Worker 有没有重新部署，Cron 是不是 `0 * * * *`，`PUBLIC_REPOSITORY` 和 `DISPATCH_TOKEN` 指向哪个仓。
4. 先看 **Run private characters** 最近一次运行的日志。确认没有另一个旧入口还在同时消费同一个角色。
5. 队列积压看 `.rp/full-receipts/` 与隔离标记。写回冲突看 `bot-staging/*`，别强推 `main`。

## 开发与文档

从仓库根目录跑下面这组检查。测试使用合成数据、mock、临时数据库和本地 Git remote。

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

兼容套件会先校验当前可编辑模型目录，再在隔离环境用固定历史目录跑旧回归，免得网页改个模型名就被历史硬编码误杀。

测控制台要用 Node.js 22.x。

```bash
npm ci --prefix web
npm test --prefix web
npm run build --prefix web
```

`rp-core full --task shadow` 默认的 `selfcheck` 只是离线依赖检查。显式加 `--shadow-task probe` 会访问真实服务。`--shadow-task reply` 会真调模型生成合成回复（可能产生费用），但 Telegram 发送会替换为影子传输。shadow 跑通和测试全绿都不等于完成了生产或压力验证。

<details>
<summary>仓库目录与配图维护</summary>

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

配图用 Mermaid CLI 的 ELK 布局渲染，折线只走横竖两个方向。改三语 README 折叠区里的图源后，在仓库根目录用 Node.js 22 跑下面三条命令，重新生成六张 PNG 和校验清单。浏览器设置见[图表维护说明](docs/diagrams/README.md)。

```bash
npm ci --prefix docs/diagrams
npm run build --prefix docs/diagrams
npm run check --prefix docs/diagrams
```

</details>

| 文档 | 内容 |
| --- | --- |
| [完整运行时](docs/full-runtime.md) | 完整功能、旧布局、正式接入与切换细节 |
| [控制台](docs/console.md) | OAuth、公开模型目录、探活与 Vercel 设置 |
| [数据接口](docs/private-adapter.md) | 声明式私密数据 I/O。部分内容针对原生引擎 |
| [天气快照](docs/weather.md) | 和风天气 JWT、小时/日预报与 CN AQI、定时刷新与快照 |
| [原生引擎部署](docs/deploy.md) | 轻量轮询与 webhook 路径 |
| [模型通路 Secrets](docs/provider-secrets.md) | 供应商、代理与 Secret 配置参考 |
| [rp/1 协议](docs/protocol-v1.md) | 编排及可选标准输入/输出扩展接口 |
| [兼容承诺](docs/compatibility.md) | 数据与协议兼容约定 |
| [安全边界](docs/security-and-review.md) | 公开/私密边界和信任模型 |
| [审查修复](docs/review-fixes.md) | R1–R10 修复、性能优化与验证边界 |
| [提交身份](docs/commit-identity.md) | 公开维护任务与私密角色提交的署名设置 |

好了，剩下的路上再聊。

怎么还站着？本小姐帽子都戴好了。

## 许可证

本仓库的全部项目代码、文档、原创示例及生成资源统一采用 [AGPL-3.0-only](LICENSE)，包括由同一版权持有人授权以此许可证发布的 Tenshi 衍生代码，不另设宽松许可证例外。来源与版权说明见 [NOTICE](NOTICE)。外部依赖保留各自许可证，见 [依赖许可证边界](THIRD_PARTY_LICENSES.md)。公开示例不包含原项目的私密历史、数据库、密钥或贴纸素材。

本仓库网页控制台作为 `https://rp-core.hisoutenshi.uk/` 运行时，同时适用主站的 [服务条款](https://hisoutenshi.uk/terms-and-conditions/)、[隐私政策](https://hisoutenshi.uk/privacy-policy/) 与 [文本内容条款](https://hisoutenshi.uk/terms-and-conditions/#content-license)。代码许可保持 AGPL-3.0-only（不受文本 No Capture 限制），而主站政策下的原创非代码网页文字按 All Rights Reserved + No Capture（NC 指 No Capture 而非 NonCommercial）提供。主站政策泛化覆盖 `hisoutenshi.uk` 下所有现有及未来子域名和根域名所有现有及未来文件夹/路径，新增子域名或目录无需逐条改名单即自动纳入。
