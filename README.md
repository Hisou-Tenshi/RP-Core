# RP-Core

**一个公开 RP 框架，多个只保存数据的私密角色仓。**

[简体中文](README.md) · [English](README.en.md) · [日本語](README.ja.md)

[模型与探活控制台](https://rp-core-console.vercel.app) · [完整运行时](docs/full-runtime.md) · [控制台部署](docs/console.md) · [审查修复记录](docs/review-fixes.md) · [提交身份](docs/commit-identity.md)

[目录](#目录)

哟，还真有闲人一路摸到这儿来了。

天界这阵子照例无聊得发慌，桃子都吃腻了，我趴在云边往地上随便瞅了一眼，正好看见你们折腾角色扮演机器人折腾得一团乱麻。多养一个角色就得把整套代码原封不动抄一遍，好不容易修好一个小毛病，还得挨个仓库去打补丁，聊天记录、私密日记和脚本代码全搅成一锅糊涂粥，网络稍微打个喷嚏就原地变复读机，或者干脆把状态丢得干干净净。光是在旁边看着都替你们嫌累。

既然你都推门走进 `Hisou-Tenshi/RP-Core` 了，那我也别干坐着了，顺嘴给你讲讲这套东西是怎么回事吧。听仔细点，我可懒得从头再念叨一遍。

### 公是公，私是私，少搅成一锅粥

说起来其实特别省心，我们干脆把能共用的和见不得人的彻底拆开了。所有跑引擎的逻辑、内置 I/O 驱动、模型目录、路由设置、通用提示词模板、Cloudflare Worker、网页控制台还有 GitHub Actions 工作流，统统大大方方摆在公开仓库里。至于角色自己的家当，像是角色卡、专属指令、允许对话的用户名单、聊天历史、日记、知识分片、关系状态，还有 SQLite 和向量缓存、附件、贴纸目录、输入队列以及执行回执，全都老老实实锁在各自独立的私密数据仓里。各种 API Key、Telegram Token、数据仓令牌和 OAuth 凭据更是碰都不会碰代码，全部走 GitHub Environment、Cloudflare 和 Vercel 的 Secrets 隔离注入。

这么分完之后日子就清静多了。哪天公开框架修了漏洞或者添了新花样，同一套部署底下的所有角色在下次运行时自然就用上了，新加角色也用不着把 Python 适配器、模型网关、数据库和工作流傻乎乎地再复制一份。私密仓里的 io.json 只老实交代版本、数据格式和允许绑定的文件，标准部署既不会乱导入私密 Python 模块，也不会偷偷去读私密仓里的 .env。

不过嘛，公开代码跑起来的时候终归得去读那些私密数据，所以你可别以为给仓库勾了个私有就万事大吉了。选哪一版框架提交、信不信所用的 Actions 和执行平台，还是得自己心里有数，仓库设为私密可不代表运行环境就对数据闭着眼睛。

对了，也别抱着什么奇怪的心思往公开仓库里翻箱倒柜。里面挂着的那个“天子”只是为了演示单独重写出来的示例角色，既没有原使用者的私密角色卡，也没有半点真实聊天记录、历史数据库、密钥或者贴纸素材。想偷看我私底下的日记和旧账，那你可打错算盘了。

### 总不能把人做成木头复读机吧

要只是做个你问一句它答一句的呆板木头人，那连给我解闷的资格都没有。完整引擎也就是 `config/runtime/full.json` 这一套，可是照着真正鲜活、经得起天天相处来打磨的。

平时聊天总不能死磕一家模型，万一哪家半路抽风或者断了线，难道让我对着空气干瞪眼吗。所以 Claude、GPT、Gemini、Grok、DeepSeek、GLM 这些常见路子全都能接，OpenRouter、MagmaRouter 和自定义代理加上故障切换也都铺好了，部分适配好的通路连 Responses 接口都顺手照顾到了。

而且说话之前是真会动脑子的。它不像那种没过脑子就往外吐字的机器，而是先在内心做一遍计划，该查什么、该调什么受控工具都在这一步办妥，等真要开口表达、评估和重写的时候，写工具就彻底关掉了。边打字边流式编辑、自然地拆成几段发、顺手丢个贴纸或者贴个表情回应都不在话下，要是琢磨完觉得这会儿压根没必要搭话，还能干干脆脆选个 no_send 主动不发。懂分寸、有脾气，聊起天来才像那么回事嘛。

记性也远不是聊完就忘的水平。底层用 SQLite、FTS、FAISS 加上 Qwen embedding 撑着，进程里还会把相同的请求合并掉、顺带做批处理缓存。日常聊过的话会慢慢沉淀成日记、知识分片、摘要和压缩后的上下文，连关系里的证据和反思都会记下来，也能留着延迟意图以后再办。要是你在 Cloudflare Worker 那边配好了分钟级的 Cron Trigger，它还能在随机或者指定的时间自己生出点兴致主动冒个泡，这可不是靠 GitHub 十五分钟一次的补扫凑出来的。另外发图片、丢文档、传语音、一口气甩一整个相册、引用某条旧消息，或者需要联网搜一搜、顺便瞄一眼天气和位置上下文，只要你把对应的模型和服务配齐了，全都能接得住。

### 稳当点，省得半夜炸锅还得擦屁股

地上人写脚本最爱犯的毛病就是不管死活，发消息发到一半网络一抖，要么吞了字，要么连发三遍吵死人。这边可容不下那种毛躁做派。

Telegram 消息和定时感知进来之后，先由 Cloudflare Worker 稳稳接住，能合批的先合批，第一时间把原文存进私密仓的 inbox，然后只把不透明的 instance_id 和 event_id 派发给公开 Actions。消息正文、数据库和运行日志绝不会塞进公开工作流输入，也不会变成公开 artifact 漏出去。每次动身回复之前都会先记一笔回执，已经确认发完的事件直接跳过，要是上回发到一半结果不明、拿不准到底送没送到，就单拎出来隔离掉，绝不盲目重放变成复读机，同时也绝不耽误其他独立任务继续往前跑。哪怕私密主分支写回的时候撞车了，系统也会先老老实实把改动存到 bot-staging/* 恢复分支并停手不再乱发，下回任务再试着汇流，绝不用强推或者删库重来那种野蛮法子掩盖冲突。

至于日常那些琐碎的打理活，当然也用不着你天天守着。每十五分钟的队列补扫会顺带检查有没有到期的维护任务。隔三个钟头做一次摘要更新私密状态，满七天按旧格式归档一轮历史切片，每天还会自动整理字段、把攒到 10 MiB 的活动日志切开轮转并留好最近三个归档日，没被引用的旧附件至少放满三天才会清理，万一连引用关系都读失败了就直接停手不删，省得误伤。备份就更讲究了，每天留七份、每周留四份，都是给 SQLite 打好一致快照打包传进私密 Release，而且上传之前必须先核实对面货真价实是个私密仓才肯放行。

你要是嫌直接改 src/rp_core/compat_runtime/model-config.json 麻烦，仓库里的 web/ 可以直接扔上 Vercel 当可视化控制台用。走 GitHub OAuth 登录就能调公开模型目录、改名还能顺手维护路由引用，保存的时候靠 Git blob SHA 防冲突，全程既不碰你的私密仓，也不沾模型密钥和聊天记录的边。再配上每三小时跑一回的公开探活工作流，各家通路是绿是红一眼就能看清。不过你也别太偷懒，探活走的是非生成检查，亮绿灯只能说明接口还喘着气，不打包票生成、流式和工具调用绝对不出幺蛾子。还有要是哪天心血来潮想换 embedding 模型或者改维度，旧向量可不会自己乖乖搬家，迁移的事得提前自己盘算清楚。

### 怎么上手，规矩先听明白

我知道你们里头肯定有人只是路过想看个响儿，不想一上来就把 Cloudflare、Vercel 和 GitHub Actions 全套伺候齐。那完全可以先跑 config/runtime/offline.json，只要机器上装好了 Git、Python 3.11 以上版本和 uv，不用接任何真实模型 API，也不用绑 Telegram，本地就能拿那份示例天子脚本把数据边界和防重复机制亲眼走一遍。想要轻装上阵的，精简原生引擎里还有走 Telegram 轮询的 default.json 和接轻量队列的 webhook.json 可以挑。要是冲着全套记忆、维护和旧 Tenshi 布局来的，那就踏踏实实按完整引擎 full.json 往下配。

动手之前还有几件小事记牢了，省得回头跑来怪我没提醒。完整引擎下每个私密数据仓只认一位用户和他的私人 Telegram 对话，想把好几个人或者不同群聊硬塞进同一个仓里会直接给你报错，真想多养几个角色，另开私密仓、往公开注册表里多加一条就是了。另外所有 Secrets 得自己配齐，GitHub Actions 运行器、模型 API、Cloudflare 和 Vercel 的用量账单全按各家平台规矩算，我这儿可不承诺替你永久免费兜底。

哦对了，现在包版本是 0.3.0，仓库里的代码、文档、原创示例和生成资源统一走 AGPL-3.0-only 许可证，包括 Tenshi 衍生代码在内都没有另外开宽松口子。该交代的我都交代得七七八八了，架构图、消息流转、离线试玩命令、完整部署步骤和失败恢复办法全好好排在下头。真有兴致的话就顺着目录自己试试手吧，要是连现成的离线体验都懒得敲两行命令跑一遍，那可比天界的午后还要让人提不起劲了。

## 目录

- [设计与数据边界](#设计与数据边界)
- [架构与运行流程](#架构与运行流程)
- [能力与运行模式](#能力与运行模式)
- [离线快速体验](#离线快速体验)
- [部署完整引擎](#部署完整引擎)
- [模型配置与可视化控制台](#模型配置与可视化控制台)
- [增加角色与升级](#增加角色与升级)
- [维护、备份与失败恢复](#维护备份与失败恢复)
- [开发与验证](#开发与验证)
- [目录、文档与许可证](#目录文档与许可证)

## 设计与数据边界

| 位置 | 保存内容 |
| --- | --- |
| 公开 RP-Core 或自己的公开 fork | 全部执行代码、内置 I/O 驱动、模型目录、端点和路由等非私密设置、通用提示词模板、Worker、网页控制台、Actions 工作流 |
| 每个角色的独立私密仓 | 角色身份与专属指令、授权用户、历史、日记、知识、关系状态、SQLite/向量缓存、附件、贴纸目录、输入队列与执行回执 |
| GitHub Environment / Cloudflare / Vercel Secrets | 模型 key、Telegram token、数据仓访问令牌、OAuth 凭据与会话密钥 |
| 公开 `health/` | 按白名单发布的探活状态、公开模型标识、时间和数值统计，不含原始响应或密钥 |

私密仓的 `io.json` 只声明版本、数据格式与允许的文件绑定。新角色不需要复制 Python 适配器、模型网关、数据库实现或工作流。标准部署不会导入私密 Python 模块，也不会加载私密仓的 `.env`。

公开代码运行时需要读取私密数据，因此仓主仍需信任所选框架提交、Actions 和执行平台。数据仓的私密可见性不等于执行环境不可见数据。

## 架构与运行流程

图以本 README 中的 Mermaid 源码为准；修改后重新生成图片，勿单独编辑图片。

### 架构图

![架构图](docs/diagrams/architecture.zh.png)

<details>
<summary>Mermaid 源码（修改依据）</summary>

<!-- rp-diagram: architecture.zh -->
```mermaid
flowchart TB
    User["用户 / Telegram"]
    Model["模型与工具服务"]
    Secrets["平台 Secrets<br/>按角色隔离凭据"]

    subgraph Public["公开框架仓 / 自己的 fork"]
        Code["共享引擎、I/O、路由与维护"]
        Config["模型目录与实例注册表"]
        Actions["GitHub Actions<br/>每个角色独立排队"]
        Health["脱敏探活结果"]
    end

    subgraph Private["独立私密角色仓 A / B / …"]
        Card["角色卡与身份授权"]
        Inbox["持久输入队列"]
        State["历史、记忆、日记、附件与回执"]
        Backup["私密 Release 备份"]
    end

    Worker["Cloudflare Worker<br/>Webhook、合批与定时感知"]
    Console["Vercel 控制台<br/>GitHub OAuth"]

    User --> Worker
    Worker -->|"先保存消息全文"| Inbox
    Worker -->|"仅 instance_id / event_id"| Actions
    Config --> Actions
    Code --> Actions
    Secrets -.-> Actions
    Secrets -.-> Worker
    Actions -->|"授权后读取"| Card
    Inbox --> Actions
    Actions <-->|"检索、生成与工具调用"| Model
    Actions -->|"回复"| User
    Actions <-->|"私密状态写回"| State
    Actions --> Backup
    Actions --> Health
    Health --> Console
    Console -->|"授权保存公共配置"| Config
```

</details>

私密仓会临时检出到运行器；消息正文、数据库和运行日志不作为公开 Actions artifact 发布。完整模式的备份只上传到经过私密性校验的角色仓 Release。

### 一条消息如何运行

![消息运行流程图](docs/diagrams/execution.zh.png)

<details>
<summary>Mermaid 源码（修改依据）</summary>

<!-- rp-diagram: execution.zh -->
```mermaid
flowchart TD
    A["1. Telegram 消息 / 定时感知"] --> B["2. Worker 校验入口与角色身份<br/>消息可先合批"]
    B --> C["3. 先持久化到私密 inbox"]
    C --> D["4. 向公开 Actions 派发不透明事件 ID"]
    Timer["每 15 分钟补扫队列"] --> E
    D --> E["5. 解析实例、注入凭据<br/>校验私密仓并检出代码与数据"]
    E --> F{"6. 检查私密回执"}
    F -->|"已完成"| Skip["跳过重复事件"]
    F -->|"上次可能已发送"| Q["隔离该事件与历史条目<br/>继续其他独立任务"]
    F -->|"新事件 / 允许重试"| G["7. 发送前持久化 running 回执"]
    G --> H["8. 并行图片分析、路由与意图<br/>按需检索记忆、搜索与位置"]
    H --> I["9. 生成内心计划<br/>在有效调用中执行受控工具"]
    I --> J["10. 无工具的表达、评估与重写"]
    J --> K{"11. 本轮决定"}
    K -->|"主动不发"| N["确认 no_send"]
    K -->|"发送"| L["Telegram 流式编辑 / 分段 / 贴纸<br/>核验实际发送结果"]
    L -->|"确认送达"| M["12. 写回历史与 completed 回执"]
    N --> M
    L -->|"结果不明 / 部分失败"| Q
    M --> O["13. 补扫时执行到期维护<br/>摘要、归档、备份、清理、探活"]
    Q --> O
```

</details>

流程图描述完整引擎的主要边界，具体分支由公开配置决定。`replied_flag`、非空回复文本或成功生成，都不能单独证明 Telegram 已送达。发送不明确时会隔离，独立任务继续处理；已隔离的事件只留下警告、后续运行直接跳过，只有真正无法恢复的失败才让工作流以非零状态报告问题。发送前的持久化失败则立即停止，不继续发送。

## 能力与运行模式

### 完整引擎

`config/runtime/full.json` 使用公开的兼容运行时，面向既有 Tenshi 功能与数据布局：

- Claude、GPT、Gemini、Grok、DeepSeek、GLM 等模型接入，以及 OpenRouter / MagmaRouter / 代理通路与故障切换；已适配的部分通路支持 Responses。
- 内心计划与对外表达两阶段回复、主动不发、流式编辑、分段、贴纸及表情回应；评估与重写不开放写工具。
- 图片、文档、音频等附件处理、相册合批、引用消息、网页搜索、天气与位置上下文；中国内地定位时天气改由和风天气 JWT 接口提供，并由每小时定时任务把小时/日预报、CN AQI 与预警整理成自然语言快照持久化到私密仓，详见 [天气快照](docs/weather.md)。实际能力取决于模型和服务配置。
- SQLite、FTS、FAISS、Qwen embedding、进程内相同请求合并及批处理缓存。
- 日记、知识分片、摘要、上下文压缩、关系证据与反思、延迟意图，以及随机/定时感知。
- Git 持久化与 staging 恢复、回执隔离、日志轮转、附件引用保护及私密备份。

**完整引擎每个私密数据仓仅支持一个用户及其私人 Telegram 对话。** 多用户或不同 chat 的配置会明确报错。多角色通过多个数据仓和实例运行。

### 选择配置

| 配置 | 引擎与入口 | 用途 |
| --- | --- | --- |
| `config/runtime/full.json` | 完整引擎；处理私密 inbox，通常由 `full.mjs` 接入 | 完整功能与旧数据复用 |
| `config/runtime/offline.json` | 精简原生引擎；脚本模型、文件输出、本地持久化 | 无 API、无 Telegram 的离线体验 |
| `config/runtime/default.json` | 精简原生引擎；Telegram 轮询 | 较小的文本 RP 部署 |
| `config/runtime/webhook.json` | 精简原生引擎；关闭轮询，接收队列事件 | 搭配 `telegram.mjs` 的轻量入口 |

`io.json` 的 `driver` 决定数据格式，运行配置决定引擎。完整引擎要求标准 `tenshi-v1` 布局，不接受自定义 `session_map` 或任意路径替换；原生引擎保留相应映射能力。

## 离线快速体验

需要 Git、Python **3.11+** 和 `uv`。控制台开发另需 Node.js **22.x**。

```bash
git clone https://github.com/Hisou-Tenshi/RP-Core.git
cd RP-Core
uv sync --locked --extra dev
uv run --no-sync rp-core init-instance --path instance --demo-event
uv run --no-sync rp-core run --config config/runtime/offline.json --data-root instance
```

示例使用重新编写的简短天子角色卡、虚构消息和固定脚本输出，不调用真实模型，也不发送 Telegram。输出位于 `instance/state/outbox.jsonl`；再次运行同一事件不会重复生成。这里演示原生引擎的数据边界和幂等机制，不代表已测试所有完整引擎功能。

## 部署完整引擎

以下路径供你部署自己的公开 fork 和私密角色仓。现有天子部署不需要按此重新初始化。

### 1. Fork 并准备私密数据

Fork 公开仓并启用需要的 Actions 工作流。创建独立私密仓，例如 `YOUR_ACCOUNT/tenshi-data`，clone 到框架旁边，然后从框架目录运行：

```bash
uv sync --locked --extra dev --extra full
uv run --no-sync rp-core init-instance --path ../tenshi-data --driver tenshi-v1
```

在私密仓编辑 `character.json` 和 `identity.json`。角色卡最小结构如下；生产角色的专属指令只填写在私密仓：

```json
{
  "id": "tenshi-example",
  "name": "天子",
  "instructions": "这是独立编写的天子示例。自然交流，不假设与用户已有私人经历。"
}
```

将下面的示例数字替换为你自己的 Telegram 用户 ID，保留在私密仓：

```json
{
  "allowed_user_ids": [123456789],
  "telegram": {
    "chat_id": 123456789,
    "allowed_chat_ids": [123456789]
  }
}
```

空授权列表不会接收消息。可以检查和准备已有 I/O：

```bash
uv run --no-sync rp-core full --task prepare --data-root ../tenshi-data
uv run --no-sync rp-core full --task preflight --data-root ../tenshi-data
```

将数据提交到私密仓 `main`。`prepare` 不重建已有数据库，也不覆盖已有角色卡；不要对已有 I/O 的目录重复运行 `init-instance`。

### 2. 注册实例并配置 GitHub Environment

默认实例注册在 `config/instances.json`：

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

在公开 fork 配置：

| 类型 | 名称 | 值或用途 |
| --- | --- | --- |
| Repository Variable | `RP_TENSHI_REPOSITORY` | `YOUR_ACCOUNT/tenshi-data`；计划任务用它筛选实例 |
| Repository Variable | `RP_LIVE_ENABLED` | 准备完成后设为 `true`；启用正式角色工作流 |
| GitHub Environment | `tenshi` | 与注册表名称一致；按角色隔离凭据 |
| Environment Secret | `RP_INSTANCE_TOKEN` | 所选私密数据仓的 Contents 读写权限，包括私密 Release 备份 |
| Environment Secret | `RP_TELEGRAM_TOKEN` | 该角色 Bot 的 token；兼容旧 `TG_TOKEN` |
| Environment Secret | `OPENROUTER_API_KEY` / `RP_MODEL_API_KEY` | OpenRouter 通路；后者作为兼容别名 |
| Environment Secret | `GEMINI_MUMU_API_KEY` / `DEEPSEEK_MUMU_API_KEY` | MUMU 代理通路（Gemini / DeepSeek 首位，分别使用各自 key；base URL 默认 `https://api.mutoken.vip` 与 `https://api.mutoken.vip/v1`） |
| Environment Secret | `QWEN_API_KEY` | 使用 Qwen embedding 的记忆检索/写入 |
| Environment Secret / Variable | `QWEATHER_API_HOST`、`QWEATHER_KID`、`QWEATHER_PROJECT_ID`、`QWEATHER_DEVELOPER_ID`、`QWEATHER_PRIVATE_KEY` | 和风天气 JWT 凭据；中国内地定位时替代 OpenWeather，见 [天气快照](docs/weather.md) |
| Environment Secrets | 对应供应商和代理 key | 按实际启用的公开通路配置；不需要填写所有厂商 |
| Environment Secret | `PERCEPTION_SCHEDULE_SYNC_URL` | Worker 的 `/internal/perception-schedule` 地址 |
| Environment Secret | `PERCEPTION_SCHEDULE_SYNC_SECRET` | 与 Worker 使用相同的定时同步密钥 |

完整引擎的 Telegram 收件来自 Worker/私密 inbox，`full.json` 本身不轮询 Telegram。没有消息的队列运行仍可执行到期维护。可用供应商、代理参数和 Secret 槽位以公开配置及工作流为准；缺失 key 的通路不会凭空获得调用能力。

### 3. 部署 Cloudflare 入口

使用 `integrations/cloudflare/full.mjs` 及其依赖模块。若通过 Dashboard 粘贴单文件：

```bash
node scripts/build_cloudflare.mjs
```

部署生成的 `integrations/cloudflare/dashboard-worker.mjs`。绑定名为 `KV` 的命名空间，并配置：

| 类型 | 名称 | 说明 |
| --- | --- | --- |
| 普通变量 | `DATA_REPOSITORY` | 自己的私密数据仓 |
| 普通变量 | `DATA_BRANCH` | `main` |
| 普通变量 | `PUBLIC_REPOSITORY` | 自己的公开 fork |
| 普通变量 | `INSTANCE_ID` | 例如 `tenshi`，必须已注册 |
| 普通变量 | `RP_LIVE_ENABLED` | 完成接入后设为字符串 `true` |
| Secret | `DATA_TOKEN` | 私密数据仓 Contents 读写权限 |
| Secret | `DISPATCH_TOKEN` | 向公开 fork 发送 `repository_dispatch` 的权限 |
| Secret | `TELEGRAM_WEBHOOK_SECRET` | 与 Telegram `setWebhook` 的 `secret_token` 一致 |
| Secret | `PERCEPTION_SCHEDULE_SYNC_SECRET` | 与 GitHub 中的同名同步密钥一致 |
| 普通变量（可选） | `WEATHER_REFRESH_HOURS` | 天气快照刷新派发的 UTC 整点列表，默认 `*` 每小时；`off` 关闭 |

将 Bot webhook 指向自己的 Worker，并设置匹配的 `secret_token`。需要分钟级感知时，另在 Worker 配置 Cron Trigger，例如每分钟一次；随机和指定时间的感知不是 GitHub 15 分钟补扫本身提供的。

Worker 先存私密事件，再派发公开事件。定时日程用独立 KV 消费确认，避免消费时覆盖新的日程同步。`GET /health` 提供简要状态；控制接口需要同步密钥认证。

每小时 Cron Trigger 还会派发 `rp_weather_refresh`，由 `weather.yml` 刷新并提交私密仓 `data/weather_context.json`；对话轮次读取该自然语言快照，不逐轮请求天气接口。调度器 `integrations/cloudflare/provider-health-trigger.mjs` 的改动需要重新部署，步骤与凭据见 [天气快照](docs/weather.md)。

### 4. 启用并检查

停止同一角色的旧执行入口，设置 GitHub 与 Worker 两处 `RP_LIVE_ENABLED=true`，然后检查 **Run private characters**。可以手动选择 `instance_id=tenshi` 或 `all`，或由 webhook 派发事件。工作流还配置了每 15 分钟补扫一次持久队列；调度不是实时服务保证。

令牌、消息正文和角色数据不得填进公开工作流输入。使用自己的 Secrets；运行器费用、模型 API、Cloudflare 和 Vercel 的用量与限制分别由相应服务决定，本项目不承诺永久免费。

## 模型配置与可视化控制台

完整引擎的单一公开模型目录是：

```text
src/rp_core/compat_runtime/model-config.json
```

它维护模型 ID、厂商、档位、顺序、供应商模型名路由表（OpenRouter 映射与 MUMU 别名）、对话与摘要链、embedding 设置，以及允许公开编辑的连接/推理参数。它与原生引擎的 `config/runtime/default.json` 是不同配置。

控制台位于 `web/`，支持查看各实例的脱敏探活结果，以及通过 GitHub OAuth 保存公开模型配置。模型改名会维护路由引用；添加栏默认置空，选择候选后需明确点击添加。

部署自己的控制台：

1. 在 Vercel 导入自己的公开 fork，Root Directory 设为 `web`，Node.js 为 `22.x`，安装 `npm ci`、构建 `npm run build`、输出目录 `public`。
2. 按 `web/.env.example` 设置 `RP_PUBLIC_REPOSITORY`、`RP_PUBLIC_BRANCH`、`RP_APP_ORIGIN` 与数字 GitHub 管理员 ID 列表 `RP_ADMIN_IDS`。
3. 创建自己的 GitHub OAuth App，回调为 `https://YOUR_DOMAIN/api/auth/callback/github`；在 Vercel 保存 `GITHUB_CLIENT_ID`、`GITHUB_CLIENT_SECRET` 与随机 `AUTH_SECRET`。
4. 由在允许列表内、且对目标公开仓仍有 push 权限的账号登录保存。

OAuth 申请 `read:user user:email public_repo`（`user:email` 用于在 GitHub 隐藏邮箱时取得主邮箱，缺少它会让这类账号登录失败并显示 `error=Configuration`）；服务端将写入限制在配置的公开仓，不申请私密仓访问，也不读取模型 key、角色卡或聊天历史。保存使用 Git blob SHA 做冲突检查。控制台提交后的新任务使用新配置，已在运行的任务继续使用其检出的提交。

探活由 **RP provider health** 工作流运行：Cloudflare Cron Trigger 每三小时触发一次，也可手动触发或在模型目录变化后运行。它读取各实例对应 Environment 的 key，发布 `health/<instance>/latest.json` 和 `history.json`。探活使用非生成检查；状态为绿不保证生成、流式和工具调用一定成功。

**修改 embedding 模型或维度不会自动迁移已有向量。** 这类变更必须单独规划数据/索引迁移。新增 SDK 或协议家族也仍需修改公开代码。详细配置见 [控制台说明](docs/console.md)。

## 增加角色与升级

新增角色只需另建私密数据仓、身份和 `io.json`，然后在公开注册表添加条目，建立对应 Repository Variable、Environment，以及该角色需要的 Worker 绑定和 webhook。共享工作流通过矩阵执行，不需要复制每个角色的执行代码。

同一公开部署中的角色在后续任务使用共享框架更新；其他人的 fork 需要同步上游。角色专属内容只改私密数据，逻辑问题在公开仓修复。非私密差异可以用公开配置区分，完整引擎的模型目录目前由同一份公共 JSON 管理。

已有 Tenshi 数据可保留原 JSON、SQLite、FTS、向量和日记，完整引擎通过临时视图组合公开代码与私密数据。`prepare` 对旧 persona 仅抽取字面量，不执行私密源码。接入说明见 [完整运行时](docs/full-runtime.md) 和 [迁移背景](docs/tenshi-migration.md)。

## 维护、备份与失败恢复

| 默认维护 | 间隔 | 结果 |
| --- | --- | --- |
| 摘要 | 3 小时 | 更新知识、记忆与关系等私密状态 |
| 历史归档 | 7 天 | 按旧格式归档历史切片 |
| 每日备份 | 24 小时 | 私密仓 Release，保留 7 个每日备份 |
| 每周备份 | 7 天 | 私密仓 Release，保留 4 个每周备份 |
| 清理 | 24 小时 | 整理聊天字段、压缩轮转日志、清理未引用旧附件 |
| 私密诊断探活 | 24 小时 | 完整运行时的私密诊断；公共面板另有独立工作流 |

维护在不指定单一 `event_id` 的补扫运行中检查到期时间，不承诺精确钟点。日志清洗后对达到 10 MiB 的活动日志轮转；每日清理轮转其余日志，保留最近三个归档日。附件至少保留三天，仍被当前/归档 JSON 引用的文件不删除；引用读取失败时停止删除。

备份先校验目标仓确为私密仓，再上传 ZIP。SQLite 使用一致快照 API；备份不作为公开 artifact 发布。手动备份可以使用 `rp-core full --task daily-backup` 或 `weekly-backup`，并提供私密 `--data-root`、相应凭据和显式 `RP_ALLOW_LIVE=1`。

失败恢复原则：

- 已确认完成的事件跳过；没有确认可能已送达的事件单独隔离，禁止盲目重放。
- 明确未进入发送阶段的回复失败，以及可安全重试的维护事件，采用有上限的队列重试；默认最多三次。
- 核对私密 `.rp/full-receipts/`、历史与 Telegram 后，才手动修正对应回执和 `rp_delivery_quarantined` 标记；达到重试上限后需要显式重置。
- 私密主分支写回失败时尝试保存到 `bot-staging/*` 恢复分支，并停止继续发送；后续任务先尝试汇流。不要用强推或重建数据库掩盖冲突。
- 超时取消阻止过期工作发起新的请求、回调或工具动作，不能追溯撤销已开始的网络 I/O 或写入；进程组硬超时作为最后边界。

## 开发与验证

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
uv run --no-sync python -m build --no-isolation
```

控制台：

```bash
cd web
npm ci
npm test
npm run build
```

测试使用合成数据、mock、临时数据库和本地 Git remote。兼容套件先验证当前可编辑模型目录，再在隔离环境使用固定历史目录运行旧回归，避免网页改名被历史硬编码模型名错误拒绝。

`rp-core full --task shadow` 的默认 `selfcheck` 为离线依赖检查。显式选择 `--shadow-task probe` 会访问真实服务；`--shadow-task reply` 会调用真实模型生成合成回复，可能产生费用，Telegram 发送仍被替换为影子传输。shadow 成功和测试通过都不表示已完成生产功能或压力验证。

README 图片从各语言折叠区中的源码生成，生成步骤和浏览器配置见 [图表维护说明](docs/diagrams/README.md)：

```bash
npm ci --prefix docs/diagrams
npm run build --prefix docs/diagrams
npm run check --prefix docs/diagrams
```

## 目录、文档与许可证

```text
src/rp_core/                  公开宿主、协议、I/O 与执行逻辑
src/rp_core/compat_runtime/   完整引擎、公共模型目录与来源清单
config/                      实例注册表和运行配置
integrations/cloudflare/     完整/轻量入口及 Dashboard 单文件产物
web/                         Vercel OAuth 模型控制台
health/                      允许公开的探活结果
schemas/                     版本化 JSON Schema
scripts/                     构建、验证、探活与审查工具
tests/                       框架与入口回归
validation/                  合成兼容回归及固定历史夹具
docs/                        架构、接入、接口与恢复说明
```

| 文档 | 内容 |
| --- | --- |
| [完整运行时](docs/full-runtime.md) | 完整功能、旧布局、正式接入与切换细节 |
| [控制台](docs/console.md) | OAuth、公开模型目录、探活与 Vercel 设置 |
| [数据接口](docs/private-adapter.md) | 声明式私密数据 I/O；部分内容针对原生引擎 |
| [天气快照](docs/weather.md) | 和风天气 JWT、小时/日预报与 CN AQI、定时刷新与私密仓快照 |
| [原生引擎部署](docs/deploy.md) | 轻量轮询与 webhook 路径 |
| [rp/1 协议](docs/protocol-v1.md) | 编排及可选标准输入/输出扩展接口 |
| [兼容承诺](docs/compatibility.md) | 数据与协议兼容约定 |
| [安全边界](docs/security-and-review.md) | 公开/私密边界和信任模型 |
| [审查修复](docs/review-fixes.md) | R1–R10 修复、性能优化与验证边界 |

本仓库的全部项目代码、文档、原创示例及生成资源统一采用 [AGPL-3.0-only](LICENSE)，包括由同一版权持有人授权以此许可证发布的 Tenshi 衍生代码，不另设宽松许可证例外。来源与版权说明见 [NOTICE](NOTICE)；外部依赖保留各自许可证，见 [依赖许可证边界](THIRD_PARTY_LICENSES.md)。公开示例不包含原项目的私密历史、数据库、密钥或贴纸素材。

本仓库网页控制台作为 `https://rp-core.hisoutenshi.uk/` 运行时，同时适用主站的 [服务条款](https://hisoutenshi.uk/terms-and-conditions/)、[隐私政策](https://hisoutenshi.uk/privacy-policy/) 与 [文本内容条款](https://hisoutenshi.uk/terms-and-conditions/#content-license)：代码许可保持 AGPL-3.0-only（不受文本 No Capture 限制），而主站政策下的原创非代码网页文字按 All Rights Reserved + No Capture（NC 指 No Capture 而非 NonCommercial）提供。主站政策泛化覆盖 `hisoutenshi.uk` 下所有现有及未来子域名和根域名所有现有及未来文件夹/路径，新增子域名或目录无需逐条改名单即自动纳入。
