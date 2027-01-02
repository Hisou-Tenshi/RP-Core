# 完整运行时（0.3）

## 两仓边界

公开仓包含所有 Python/Worker/工作流、模型注册表、参数、固定提示词（辅助模型提示词、
给主模型读的固定工具/格式说明与判定题）、路由、工具、检索、摘要和持久化算法。
私密仓保存 character.json、identity.json、io.json、主模型人设与个性化提示词目录
`prompts/`，以及历史、日记、知识、记忆数据库、向量缓存、贴纸目录和运行状态。
密钥放 GitHub Secrets / Worker Secrets，不能写进任一仓库的普通配置。
角色独有的身份、口癖和指令属于角色卡；主模型直接读取的人设类或掺了个性化表述的
提示词（工具说明外的说话方式、内心/打字协议、媒介与事件说明、改写与干预文案等）
也作为数据放在私密仓的平面 `prompts/` 目录里，由 `io.json` 的 `files.prompts` 绑定。

两个仓库的提示词目录各自都是**单一平面文件夹**：不建子目录，**按功能块合并存放**
（同主题的若干条提示词放在同一个块文件里，每个块用唯一 key 标识）：

- `.md` 块文件用 `<!-- prompt: key -->` 与 `<!-- /prompt -->` 包住每一段，正文按 UTF-8
  逐字读取（不裁剪首尾换行）；不带标记的纯 `.md` 文件则直接以文件名（去后缀）作为 key。
- `.json` 块文件是 `{"key": "提示词文本"}` 字典（也可存 `{"key": {"text": "..."}}` 或完整判定问题对象），
  例如 22 个决策模型判定题集中在 `decision_questions.json`。

公开仓核心提示词在 `src/rp_core/prompts/`（由 `RP_CORE_PROMPTS_DIR` 指定），
人设/个性化提示词由 `RP_PROMPTS_DIR` 指向私密仓绑定目录。加载器按 key
从块索引中查找，跨块文件不得出现重复 key。

完整引擎通过临时视图将公开 src/scripts/skills 与私密 data/logs/downloads
组合起来，绝不导入私密仓里的 Python，也不加载其 .env。旧仓存在源码不妨碍
过渡，但新建角色仓无需这些源码。更新公开仓即可让同一工作流的所有角色共用
最新逻辑；角色数据不需要逐仓更新执行代码。

## 功能对应与证据

| 能力 | 公开实现 | 验证方式 |
| --- | --- | --- |
| 多供应商原生 SDK、代理、分层和故障切换 | compat_runtime/src/config、llm_routing、各 provider 模块 | 原回归套件 + SDK 自检；真实通路另用 probe |
| 两阶段回复、流式编辑、分段、补救和主动不回 | tenshi_reply、reply_streaming、telegram_tenshi_logger | 原回归 + 合成 shadow 回复 |
| 图片、文档、音频输入、相册与引用 | logger、image_utils、full.mjs | Python 附件回归 + Node 合并/私密队列测试 |
| 贴纸、表情回应 | stickers、reactions | 原回归；目录和 file_id 留私密仓 |
| SQLite/FTS/FAISS、Qwen embedding、缓存 | tenshi_memory_manager、embedding_client、rag_modules | 原检索/embedding 回归；保留旧二进制文件 |
| 日记、摘要、KB 月分片、上下文压缩 | log_update、kb_storage、context_compression | 原回归；定期任务由 full 配置调度 |
| 关系证据、反思、延迟意图、回复预算 | bond_state、bond_reflect、deferred_intent、reply_budget | 原回归 |
| 网页、搜索、天气、位置、工具手册 | fetch_tools、weather_utils、qweather、user_location、skills | 原回归；位置默认值由私密角色数据给出；中国内地天气走和风天气 JWT 并持久化快照 |
| 随机/定时/强制感知、沉默冷却、KV 同步 | perception_*、full.mjs | 原回归 + Node 定时队列回归 |
| Git 重试、并发合并、staging 汇流、周归档、清理 | tenshi_git_sync、full_service、维护脚本 | 原 Git 回归 + 新队列隔离测试 |

采用审查后的成熟实现，未用简化版替代这些算法。source-manifest.json 记录每个
源文件的原始/公开 SHA256 和函数 AST 差异。可核查哪些函数仅为数据根目录、
通用角色文案和外部 Git 持久化作了改动。

这些测试不代表已实机试遍每一种模型、图片格式或 Telegram 权限。当前机器人
切流与 Worker 部署仍是独立部署动作，验证流程不自动执行它们。

## 审查后的运行边界

完整引擎每个数据仓只支持一个用户与其私人 Telegram 对话；多角色仍使用独立数据仓和同一公开逻辑。多用户配置会在入口明确报错，避免授权和旧单 ADMIN_ID 行为不一致。

发送结果使用显式回执。结果不明确的事件与历史条目会隔离，后续独立任务继续执行；工作流最终报告失败，直到回执被核对。不能将 workflow 退出码、replied_flag 或非空 bot_answer 单独当成 Telegram 送达证明。

默认维护还包括每日/每周私密 Release 备份，分别保留七个和四个。备份目标须通过 GitHub private=true 校验；附件和日志不会上传到公开 Actions artifact。日志轮转、附件引用保护、取消语义及验证范围详见 [审查修复记录](review-fixes.md)。

## 稳定私密 I/O

完整模式使用 tenshi-v1 的既有布局，历史数据库直接继续使用：

    character.json               角色卡和可选 role/weather_defaults
    prompts/                     主模型人设与个性化提示词（平面目录，可通过 files.prompts 改名）
    identity.json                用户/会话授权
    io.json                      {"schema_version":1,"driver":"tenshi-v1"}
    Tenshi.json                   原日记（最新月份；更早月份在 data/archive/tenshi_diary-YYYY-MM.json/.gz）
    data/tenshi_log.json          原历史
    data/tenshi_memory.db         原 SQLite/FTS/向量
    system/embedding_cache.pkl    向量缓存
    data/knowledge_base.json      原 KB；月分片等整个 data 目录保留
    data/stickers.json            私密贴纸目录
    system/                       调度、冷却、统计、路由、游标和回滚快照
    inbox/<opaque-id>.json        原始事件，完成后保留七天
    .rp/full-receipts/            JSON 执行回执，不新建替代记忆数据库

### 资料和系统状态

`data/` 保存能提供模型上下文的正文和直接来源，包括知识库与分片、对话与归档、关系状态与账本、压缩上下文、世界历史、天气、贴纸、图片描述和可检索正文的 SQLite 记忆库。`system/` 放向量缓存、感知日程与冷却、话题状态、选择层统计、供应商健康与计数、总结游标和写入前的备份。宿主单独向运行模块传入 `RP_SYSTEM_DIR`，不把该目录挂入模型的文件视图。`.rp/` 仍由框架管理回执、维护账本和摘要基线。

已上线的旧仓没有 `system/` 时继续用原路径。先更新公开仓，在没有写入任务时用 `uv run --no-sync python scripts/migrate_system.py --data-root ../private-data` 一次性迁移。确认私仓的忽略规则放行 `system/`，在同一次提交中包含两个目录的变化。不要单独创建空目录来切换旧仓。日备份和周备份均包含新目录。

### 事件与附件归档

每日清理按回执的完成时间筛选满七天的事件。缺回执、状态不明、隔离、重试中或无有效时间的事件留在队列。回执始终保留，重复派发仍可去重。附件以文件名中的 Unix 时间为准，按北京时间周一至周日划分下载周。主分支保留本周和上一个完整自然周的附件。每次清理只归档下载时间早于上周一零点的附件，包含上上周和更早尚未归档的附件。当前资料和保留事件中的引用继续保护原件，历史分片中的引用由私密归档承接。时间不明的附件保留。

| 私有 Release | 时间依据 | 保留规则 |
| --- | --- | --- |
| 永久保存 · 聊天附件 `rp-media-YYYY-Www` | 北京时间的下载周，周一至周日 | 按周追加 ZIP，永久保存 |
| 轮换日备 `rp-core-daily-YYYY-MM-DD` | UTC 日期 | 保留最新 7 份有效快照 |
| 轮换周备 `rp-core-weekly-YYYY-Www` | UTC ISO 周 | 保留最新 4 份有效快照 |

附件按原路径写入 ZIP。每个包的 `manifest.json` 记录路径、大小和 SHA-256。服务器确认上传、大小与摘要一致，且本地文件内容仍一致后才移除。同一周迟到的附件追加新包，既有包不覆盖。恢复时从对应周的包中提取所需文件到 `downloads/`。能从原件重建的预览、日志和收件事件不进永久包。已完成满七天的收件事件可直接清理，对话正文保存在历史和分片里。

默认日备、周备在相应 UTC 日或周的第一次维护唤醒时执行，避免每轮等待上次任务完成后再加整天造成漂移。自定义间隔仍按秒计时。备份任务校验新快照后只在同类标签中轮换，只处理含单个有效 `rp-private-state.zip` 的完整 Release 及对应标签。重试时继续检查轮换。永久附件、混合包和其他自定义 Release 不参与。

新角色仓运行 rp-core init-instance --path <目录> --driver tenshi-v1，
编辑角色卡与 identity，然后 rp-core full --task prepare --data-root <目录>。
为已有 Tenshi 仓执行 prepare 时，只从旧 persona.py 的 AST 抽取字面量到 JSON，
迁移贴纸目录及位置默认值；不执行旧源码、不覆盖已有卡、不重建/重算旧数据库。
原 src/config/persona.py 可以在确认切换后由仓主自行移除。

0.2 的 native 引擎和自定义文件映射仍支持。完整模式遇到 native 或非标准绑定
会明确报错，绝不悄悄新建一份空的 canonical 记忆库。唯一可自定义的相对路径映射是
`files.prompts`（默认 `"prompts"`，可用其他仓内相对目录名）：该目录必须在数据根目录内，
不能是绝对路径、不能指向 `.git`、目录本身和内部文件都不能是符号链接。完整运行时会把它
挂入模型工作视图的 `prompts/`，并通过 `RP_PROMPTS_DIR` 交给加载器；持久化、备份和预检
（`prompts_present`）都会覆盖这个目录。未提供该目录时，人设提示词退回代码里的中性结构模板，
角色卡仍从 `character.json` 读取。

## 使用现有 Secrets 验证

Validate full runtime 工作流默认 preflight：只验证私密仓访问和依赖，输出
布尔检查项。selfcheck/probe/reply 只使用全新合成卡和空历史：

- selfcheck：离线 SDK 参数兼容性；
- probe：供应商连接/模型列表探活，不等同于真实生成成功；
- reply：先只读探测供应商通路，生成本次测试的健康缓存，再由真实模型生成合成回复。Telegram SDK 与 requests 直连 HTTP 都在子进程内替换成假发送器，
  并阻断 Telegram DNS、禁用旧定时同步 URL，绝不读取私密历史作为提示词；历史写入和发送捕获必须同时通过，公开结果只包含通路可用数量，不含地址、密钥或消息内容；
- prepare-io：仅在私密仓 rp-core-full-io 分支新增数据接口，保留 main。

Calling 的 TG_TOKEN、TENSHI_BOT_ACTION_TOKEN、GH_REPO 会分别映射到原运行时的
TELEGRAM_TOKEN、GITHUB_TOKEN、REPO_NAME。其他供应商的 Secret 名称原样转接。
非敏感模型默认配置位于公开 compat_runtime/src/config 中。

## 正式接入

1. 合并确认后的私密 I/O 数据到角色仓；配置相应 Secrets。
2. config/instances.json 注册公开实例 ID、对应 GitHub Environment 和公开运行配置
   config/runtime/full.json。新增角色共享引擎，不复制执行代码。私密仓名可放
   RP_<INSTANCE>_REPOSITORY Variable；默认天子兼容根 GH_REPO Secret。
   各 Environment 可覆盖 TG_TOKEN、ADMIN_ID、GH_REPO、供应商密钥等。
3. 部署 integrations/cloudflare/full.mjs，绑定 KV，设置 DATA_REPOSITORY、
   DATA_BRANCH=main、PUBLIC_REPOSITORY、INSTANCE_ID 以及 DATA_TOKEN、
   DISPATCH_TOKEN、TELEGRAM_WEBHOOK_SECRET、PERCEPTION_SCHEDULE_SYNC_SECRET。
   Worker 的 RP_LIVE_ENABLED 默认关闭；确认切换时设为 true。
4. 将 PERCEPTION_SCHEDULE_SYNC_URL 指向新 Worker 的 /internal/perception-schedule。
   停止同一角色的旧 Calling/Tenshi 触发源，再启用公开仓 Variable
   RP_LIVE_ENABLED=true 和新 webhook。一个 bot 只保留一个生产执行入口。

Worker 先把消息全文、引用、附件和定时 note 写入私密 inbox，再向公开仓派发
仅 instance_id、event_id；不再向旧 Calling 或旧私密引擎 fallback。
角色工作流只响应手动运行和 `rp_event`。指定 `event_id` 时只处理对应事件。
不指定时才扫描 inbox 和检查到期维护。同一实例的角色工作流共用并发组。
分钟级随机和定时感知由入口 Worker 的独立 Cron Trigger 驱动。

## 对话提示词顺序与缓存

普通对话、私密对话、随机感知、手动感知和定时唤醒共用下列顺序。切换模型
或关闭 Claude 缓存时，系统文本各段之间仍保留空行。

| 位置 | 内心 | 打字 |
| --- | --- | --- |
| 固定开头 | 角色卡、工具和技能、时间标记说明、阶段规则、当前通路的固定说明 | 角色卡、打字规则、媒介、贴纸和可用回应 |
| 相对稳定的背景 | 关系、档案、近期日记 | 开启背景时复用这部分，关闭时保留简短关系说明 |
| 系统末尾 | 检索材料、时空、当轮干预、双栏协议和适用的随机心跳起手提示 | 可用的动态背景、当轮干预、输出要求和本轮是否可不回 |
| 消息末尾 | 最新消息和内心提示，或本次唤醒事件。私密闪回只在这一步出现 | 最近对话、最新消息或唤醒情境、角色的决定 |

Claude 在前两段非空时分别设置缓存点。其他通路使用相同顺序的纯文本，
实际复用取决于服务商、模型、工具清单和最小前缀长度。单阶段回复不加载内心协议。

修改角色模板时，建议在 `persona_dynamic` 中把档案放在近期日记之前，
检索和时空各用独立二级标题。程序在插值前按字段分段。感知模板中独占一行的
`{manual_note}` 后面隔空行的纯固定说明会移到系统开头，时间和天气随本次事件传入，
不会出现在历史对话里。打字模板中将 `{medium}` 独立成行，后面保留最终输出要求，
动态背景会插在两者之间。工具说明、私密语态示例和起手引导不传给打字阶段。

### 内心与打字的边界

内心只写一组非空的 `<instinct>` 和 `<thought>`。前者记录未经权衡的第一反应，
后者写真实想法和行动打算，措辞留给打字阶段。内心文案全部由角色仓提供。
`prompts/inner_stage.md` 中的 `inner_boundary` 定义阶段边界，`inner_ordinary_pair` 定义普通场景的双栏。
私密场景优先用角色配置的 `private_inner.protocol`，未启用附加配置时用 `inner_private_pair`。
回复和主动感知的情境提示可分别通过角色仓的 `inner_reply_protocol` 与
`inner_perception_protocol` 调整，两者共用 `inner_cue`。公开仓只保留空缺时的通用双栏标签结构。

所有生成路径均已移除 `budget_preamble`。角色仓的 `prompts/reply_budget_and_style.md`
只提供正文改写指令与违规描述。正常输出无需预算段，旧的 `<budget>` 和 `<reply>`
仅在遇到历史格式时兼容解析、过滤。工具调用照常执行，
只把最终一轮的第二栏交给打字阶段。打字输入的长度限制不裁剪存档。
`REPLY_TWO_STAGE_ENABLED=0` 仅允许普通回复跳过内心步骤。私密对话、淡出期和
继承私密标记的定时唤醒均走双栏。音视频沿用当前话题，不推进淡出计数。

打字和文体改写直接输出要发送的正文，保留正常分条、贴纸及表情功能。
允许沉默时，模型用「（不回）」明确表示不发送。旧版的「【打算】」行仍会被过滤。
只有计划、清理后无正文或私密回复选择不回时，打字阶段改试下一候选。
未配置、探活全红或本轮所有线路均已熔断的模型不占用 `REPLY_TYPING_MAX_MODELS`
名额。实际尝试的超时和空结果仍计入上限，所有候选共享 `REPLY_TYPING_TOTAL_TIMEOUT_SEC`。

普通与私密场景均按明文保存模型输出的两栏，去掉外层标签。私仓及其备份的读者可以查看。

| 回合 | 私仓位置 | 字段 |
| --- | --- | --- |
| 主回复（含决定不发的回合）、已记录的主动消息 | `data/tenshi_log.json` 中对应的聊天记录 | `bot_thinking.instinct`、`bot_thinking.thought` |
| 感知决定沉默且双栏完整 | `system/perception_silence.jsonl` 每回合追加一行 | `instinct`、`thought`、时间、用户、路由和 `nsfw_chain` |

沉默不插入聊天记录，未迁移的旧仓沿用 `data/` 存放状态文件。过去的单栏记录保持原状。
普通聊天历史只取实际消息正文，不把双栏作为用户或助手发言回灌。

## 私密起念与定时唤醒

角色仓的 `prompts/private_inner.json` 使用顶层对象 `private_inner`。缺省或
`enabled=false` 时停用随机分流、语态补丁、闪回和 Prefill。原有对话路由、淡出期
与已经标记的闹钟仍然生效。建议先更新 RP-Core 和入口 Worker，再启用角色配置。

随机感知先通过原有的静默概率与冷却检查。私密闹钟优先，其次沿用当前对话的
NSFW 话题和淡出期。只有其余自动心跳参与抽签，手动强制唤醒、普通闹钟和
回复失败重试不抽签。每次唤醒只选一次，审查重试复用这次选择。
感知不会写入话题状态。抽中只改变这一次的模型链与输入，仍可沉默或只调用工具。

| 配置字段 | 用途 |
| --- | --- |
| `heartbeat.probability` | 基础概率，范围 0 到 1，设为 0 连同加成都关闭 |
| `heartbeat.night_hours`、`night_bonus` | 按角色本地整点计算，起点含、终点不含，允许跨午夜。加成按概率相加 |
| `heartbeat.after_days`、`absence_bonus` | 距上次私密对话达到指定的整天数后再加一次，最终概率不超过 1 |
| `history_messages`、`recent_diary_days` | 限制近期历史消息条数与日记页数。当前用户输入、附件、闹钟附言和工具保留 |
| `flashback` | 以 `probability` 抽取，按 `impact` 匹配事件权重，按 `keywords` 匹配事件描述和跨月日记段落。去重后至多两段，受 `max_count` 与单段 `max_chars` 限制 |
| `now`、`weather`、`elapsed` | 仅在内心请求末尾呈现时间、已有天气和对话间隔。修改模板时保留花括号字段 |
| `voice`、`protocol`、`examples` | 私密系统提示与两条第一人称语态示例。空串及以「【待填写」开头的示例自动跳过 |
| `prefill.enabled`、`starters`、`template` | 只对抽中的随机心跳生效。用含 `<instinct>` 的起手词替换模板中的 `{prefix}`，将引导追加到内心阶段的系统提示末尾 |

间隔只查当前会话活动日志中有时间戳且明确路由为 NSFW 的普通消息。
旧记录缺少路由字段时使用 `nsfw_content`，跳过遮蔽记录和主动消息。没有可用记录
就省略间隔和加成。闪回直接摘录原文，不调用模型生成意图。私密感知也不领取日常挂账。

闹钟的 `nsfw` 由实际工具执行上下文写入，不能由模型通过工具参数指定。Worker
将标记随 `schedule_id` 和附言写入私密队列，公开 dispatch 仍只包含两个 ID。
运行时按 ID 匹配和消费，旧事件按触发时间匹配。Worker 更新前也可从本地队列恢复标记。

所有供应商都只用提示词引导，不追加 assistant 消息，不拼接模型输出，也不发起续写请求。
工具回灌和模型切换复用同一条引导。打字阶段不带起手词。
工具解析完成后，最终独白必须顺序包含非空的 `<instinct>` 与 `<thought>`。
只把第二栏内容交给打字模型。格式损坏时感知保持沉默，普通回复进入原有交付前失败处理。
私密生成阶段仍不写逐字请求追踪。打字和展示层清除误抄的标签段。

离线回归可运行 `python scripts/run_compat_tests.py`、`python -m pytest` 和
`node --test tests/test_cloudflare*.mjs`。修改 Worker 后用
`node scripts/build_cloudflare.mjs` 重新生成入口。

## 调度与追赶（Cloudflare scheduler）

另行部署 [Cloudflare 调度器](../integrations/cloudflare/provider-health-trigger.mjs)，
设置每小时整点触发的 Cron Trigger `0 * * * *`。入口的 `dashboard-worker.mjs` 不包含
这个调度器。GitHub 工作流没有 `schedule:`，以下任务的定时派发由调度器负责。

- 探测：`hour % PROBE_INTERVAL_HOURS == 0`（默认 3）时派发 `rp_provider_health`；
- 天气：`WEATHER_REFRESH_HOURS` 命中的整点（默认 `*`，即每小时）派发 `rp_weather_refresh`，
  由 `.github/workflows/weather.yml` 运行 `rp-core full --task weather --persist`，把自然语言
  天气快照写入私密仓 `data/weather_context.json`；
- 唤醒：`WAKE_HOURS_UTC`（默认 `2,5,8,11,14,17,20,23`，即北京 10/13/16/19/22/01/04/07 点）
  派发 `rp_event`，与 Telegram 回复共用同一个 `run_queue`；
- 每月 1 日 00:00 UTC 派发 `rp_keepalive`（`KEEPALIVE=0` 可关）。

引擎侧门禁的通用默认值仍是关闭：`SUMMARY_EXECUTION_GUARD_ENABLED=0`、执行窗口
`00:00-24:00`、空闲等待 0 分钟、回补上限 72 小时。但本仓的 `rp_event` 运行入口
（`.github/workflows/instance.yml`）显式启用门禁，把总结限制在 DeepSeek 空闲
（谷价）时段：

- 执行窗口为**每天** `00:00-09:00`、`12:00-14:00`、`18:00-24:00`（实例本地时间，
  本仓为北京时间，右端不含），`SUMMARY_ACTIVITY_IDLE_SECONDS=0` 不等待静默。
  DeepSeek 官方空闲时段是北京时间周一至周五（不含中国法定节假日）
  `00:00-09:00`、`12:00-14:00`、`18:00-24:00`，周六、周日及法定节假日全天。
  这里采用所有日期都安全的每日固定三个窗口：宁可周末/节假日少跑白天两段，
  也不在峰价时段运行，因此不需要维护节假日和调休日历。
- `LOG_UPDATE_FORCE=1` 的强制补跑仍可忽略静默等待与 02~06 观察窗，但**不能绕过**
  允许执行窗口；若补跑落在峰价时段，进程以 `skipped` 返回，保留到期状态，等下一次
  落在谷价窗口的唤醒再试。
- 总结因执行窗口或未满足观察窗返回 `skipped` 属于正常等待，不是失败：不推进维护
  ledger、不增加 `consecutive_failures`。队列中的总结事件收到 `skipped` 时保持
  `deferred` 待办回执，也不消耗重试次数。只有真实错误或 `deferred`（预算用尽）
  才记失败，避免正常等待触发“任务连续两日未成功，开始强制补跑”的假告警。

吞吐：`max_events` 默认 60，单批总结 soft timeout 45 分钟、进程 timeout 60 分钟；
强制补跑进程 timeout 90 分钟。

连续两轮没有成功的任务会在下一次唤醒时进入**强制补跑**，优先级固定为
summary → archive → weekly-backup → daily-backup → cleanup → probe：

- `LOG_UPDATE_FORCE=1`：忽略观察窗与 02~06 日界，把当前时刻直接作为封账切点；
- `tenshi_git_sync.py push --force-on-conflict`：常规推送被拒时把远端并发
  提交合并进本地（冲突保留本分支内容，远端新增文件如 `inbox/` 队列事件原样
  保留）后重新推送，不再强制覆盖远端；
- merge-staging 前若工作区有未提交的私有状态，先落库再汇流，避免崩溃残留被
  `reset --hard` 冲掉。

归档保护：`weekly_archive_tenshi_log.py` 默认保留 8 周，且在把消息移出
`tenshi_log.json` 前检查 `system/summary_cursor.json`；游标缺失、无效或将归档的消息晚于游标时
exit 75 延后本轮，等总结补齐。归档完成后会回读日志与分片做一致性校验。

严重告警：引擎在强制补跑失败、维护任务连续失败时打印 Actions `::error`，并通过
Cloudflare Email Sending 发信（`CF_ACCOUNT_ID`、`CF_EMAIL_TOKEN`、`CF_EMAIL_FROM`、
`CF_EMAIL_TO`；发件名按级别取 `CF_EMAIL_FROM_NAME_CRITICAL/WARNING`，收件名统一
“大小姐”）。Worker 端的派发失败同样发信；没有 `CF_*` 配置时静默降级为日志。

回复失败告警：回复未能生成、生成未完成或从追踪日志抢救落盘时，除发送 Telegram 系统报错外，
还会通过同一套 Cloudflare Email Sending 凭据给主人发一封详情邮件（发件名取
`CF_EMAIL_FROM_NAME_CRITICAL`，默认 `天子·严重`）。邮件包含错误代码、情况说明、关联消息 ID、
抢救落盘字数、子进程返回码、补充错误文本、`logs/debug.log` 最近一段 ERROR/CRITICAL 日志以及
排查线索；邮件发送失败只记警告日志，不影响 Telegram 通知与回复主流程。

总结归档核对邮件：`summary` 任务真正跑完记忆归档并保存游标（`status == "completed"` 且
`archive_completed == True`，即日志写出 `updated=true`；`deferred` / `skipped` 以及没有推进
游标、只做了记忆裁剪的轮次一律不发，也不更新差值基线）后，`rp_core.summary_digest` 会把
私密仓归档与上一次完整完成归档的基线做逐字对比并直接发信（变化量严格是两次完整归档之间的
差值，中间裁剪轮次不单独统计），
全程不调用模型、不做概括改写。对比范围：`knowledge_base.json`（身份事实、短期状态、喜好禁忌、
特殊称呼等）、`knowledge_base_events/`、`knowledge_base_shared_experience/`、`bond_state.json`、
`bond_ledger.json`、`tenshi_memory.db`（按类型计数）、
`summary_cursor.json`、世界历史/延迟意图；日记（根 `Tenshi.json` + `data/archive/tenshi_diary-*` 月归档）只报条目数、字数与改动篇数，
不展示任何正文，并注明这是她的秘密。感知状态已整体移出核对范围，不再计算和发送。基线
快照保存在私密仓
`.rp/summary_digest_baseline.json.gz`，随本次总结一起提交，所以浅克隆的 Actions 环境也能
稳定比较「自上次完成的总结以来」的全部变化。发件名取 `CF_EMAIL_FROM_NAME_SUMMARY`
（默认 `天子·卷宗`），收件人显示名固定 `大小姐`，正文抬头也以「大小姐：」开头。

归档文字核对 HTML 邮件：`rp_core.summary_digest_html` 不新增触发点，直接接入上面的
`rp_core.summary_digest.prepare/deliver`：同样只在 `summary` 任务完整完成记忆归档（`status ==
"completed"` 且 `archive_completed` 不为 False）时，与 `.rp/summary_digest_baseline.json.gz`
基线对比，并在持久化成功后
发送；发件名仍取 `CF_EMAIL_FROM_NAME_SUMMARY`（默认 `天子·卷宗`），收件人显示名固定
`大小姐`，复用现有 `CF_ACCOUNT_ID`、`CF_EMAIL_TOKEN`、`CF_EMAIL_FROM`、`CF_EMAIL_TO`
凭据。邮件同时携带原纯文本正文与 HTML 替代版本，发送频率、主题和基线机制都不变；HTML
生成异常时自动退回只发原纯文本正文。

HTML 报告的核对对象与统计口径和原纯文本方法完全一致：长期记忆
（`data/knowledge_base.json`）、重大事件（`data/knowledge_base_events/`）、共同经历
（`data/knowledge_base_shared_experience/`）、关系状态（`data/bond_state.json`）、关系
账本（`data/bond_ledger.json`）、记忆数据库（按类型计数与合计）、日记（只统计条目数、
总字数、改动/新增/移除篇数，不展示正文）、总结游标（`system/summary_cursor.json`）、
世界历史 / 延迟意图，以及本次新增的总结日志摘录（感知状态不参与核对）。主题与页首时间
取自触发邮件的总结提交标题（如 `记忆｜卷宗摘要已更新 · 12-22 13:01:10 [skip ci]`），
正文开头第一行明确写出该提交标题；提交与邮件共用同一个标题，不再使用本地时间或游标
`updated_at`。统计口径保持原方法：列表
长度变化、记忆按类型计数与合计、日记条目/字数与改动/新增/移除篇数，以及“是否存在归档
文字变化”的结论。

HTML 保留现有代码审阅风格：`table` 与内联样式、等宽字体、每个核对对象独立区块并按固定
顺序全部列出，不再单列“未变化对象”汇总；未变化对象只保留区块标题，不渲染内容行。为便于
快速检查，删除只显示标红旧内容，新增只显示标绿新内容，改写
上下紧邻显示旧/新行；行内纯新增/纯删除同样分别记为 `+`/`-`，只有同时存在删除和新增字符
才记为 `~`。纯 `+` 组只渲染含新增的行，纯 `-` 组只渲染含删除的行，不再输出无高亮的旧行
或新行；同一最小字段下连续或间隔较少的修改（按 `merge_gap_lines` 判定）合并为一个变更组，
组内逐条显示必要行。行间与组间不留空白；无行号行不渲染左侧空行号列，正文首行左对齐顶头，
代码长行自动换行后的续行以该左对齐线为基准向右缩进 4 个半角空格（`4ch` 悬挂缩进）。
不写 BEFORE/AFTER 标签和空占位行，也不放页脚或多余说明。不包含
外部图片、脚本、追踪像素或第三方跳转。默认 HTML 预算 `84000` 字节、HTML 与纯文本合计
预算 `96000` 字节（低于 Gmail 约 102 KB 的截断线），超长时只按完整变更组截断并提示查看
本邮件纯文本版本。相邻改动合并距离、上下文长度和预算可通过环境变量配置：
`SUMMARY_DIGEST_EMAIL_MERGE_GAP`、`SUMMARY_DIGEST_EMAIL_CONTEXT_BEFORE`、
`SUMMARY_DIGEST_EMAIL_CONTEXT_AFTER`、`SUMMARY_DIGEST_EMAIL_MERGE_GAP_LINES`、
`SUMMARY_DIGEST_EMAIL_CONTEXT_BEFORE_LINES`、`SUMMARY_DIGEST_EMAIL_CONTEXT_AFTER_LINES`、
`SUMMARY_DIGEST_EMAIL_MAX_GROUP_LINES`、`SUMMARY_DIGEST_EMAIL_MAX_HTML_BYTES`、
`SUMMARY_DIGEST_EMAIL_MAX_TOTAL_BYTES`、`SUMMARY_DIGEST_EMAIL_MIN_LINE_SIMILARITY`。

## 天气快照（和风天气）

中国内地定位且 `QWEATHER_*` 凭据齐全时，定时任务使用和风天气 v1 接口（实时、24 小时、7 天、
CN AQI `cn-mee`、实时预警）生成自然语言报告并持久化到私密仓 `data/weather_context.json`；
其他地区或凭据不全时保持 OpenWeather。感知层与回复层调用 `weather_utils.get_weather_report()`
优先读取有效快照（默认 3 小时内、观测点一致），缺失/过期/移动后才实时兜底。
私密仓中保存的定位记录不再按天数失效，注入行踪与天气时会动态标注「定位更新于几小时/天/周/月/年前」。

部署需要在 GitHub Environment 配置 `QWEATHER_API_HOST`、`QWEATHER_KID`、`QWEATHER_PROJECT_ID`、
`QWEATHER_DEVELOPER_ID`、`QWEATHER_PRIVATE_KEY`，并在 Cloudflare 重新部署
`integrations/cloudflare/provider-health-trigger.mjs`（可选变量 `WEATHER_REFRESH_HOURS`）。
完整说明见 [天气快照](weather.md)。

## 失败与恢复

完整引擎在可能对外发送前先把 running 回执提交到私密仓；成功后再标记 completed。
已完成事件不会重新执行。running/uncertain 事件会阻止自动重放，需检查私密历史和
Telegram 后决定修正回执还是重试。Telegram API 与 Git 之间无法形成一个原子事务，
这条保护避免在确认不了发送状态时自动重复发言。

Git 同步期间，诊断输出先写到工作区外的临时文件，等 Git 退出再追加到私密日志。
同步脚本不会写入运行任务的 `GITHUB_OUTPUT`，避免并发写回时产生额外的未提交改动。

主分支写回失败时，框架先尝试保存到独立的私密 `bot-staging/*` 恢复分支，并停止继续发送。
下一次角色任务开始时先拉取恢复分支，再按实际取得的提交合并。日常只浅克隆最新数据，
有待恢复分支时才补取 Git 祖先图，保留 `blob:none` 过滤。
恢复期间如果主分支前进，会基于最新版本重试。主分支更新和恢复分支清理在同一次原子推送中完成，
清理前要求恢复分支仍指向本次合并的提交。Git 无法直接合并时，仅自动拼接双方追加的文本日志。
其他冲突会保留恢复分支并暂停本次队列，请核对两侧变更后合并，避免覆盖新状态。
若远端完全不可写，工作流必须失败，不能声称已落库；本机可检查私密 logs。
公开 Actions 不上传明文或加密的私密运行 artifact，也不在公开仓发布私密快照 Release
或缓存角色数据。独立备份仅写经过私密性校验的角色仓 Release。私密 GitHub 数据本身和公开 Actions 执行环境是两种不同的
信任边界，仓主仍需信任所运行的公开源码与固定版本的 Actions。

## 本地回归

    uv sync --locked --extra dev --extra full
    uv run --no-sync pytest
    uv run --no-sync python scripts/run_compat_tests.py
    node --test tests/test_cloudflare*.mjs
    uv run --no-sync rp-core full --task shadow

公开 compat 回归在临时目录里使用审查后的测试和合成数据，屏蔽外部 DNS。
原测试中依赖生产状态文件、旧作者名、跨角色兄弟仓扫描的断言，分别调整为
合成夹具、通用作者和角色隔离；不把不适用的断言简单跳过。

## 公开仓维护

健康检查和月度保活使用仓库变量 `RP_COMMIT_NAME` 和 `RP_COMMIT_EMAIL` 设置提交署名。
如需关联 GitHub 账号，请从该账号的邮件设置复制带数字 ID 的 noreply 地址。
未配置时使用 `RP-Core maintenance <maintenance@rp-core.invalid>`，避免误关联其他用户。

月度 keepalive 与角色执行共用 RP_LIVE_ENABLED 开关，仅更新公开的
.github/activity.json，不访问私密角色数据。保活使用当前仓库工作流自带的
`GITHUB_TOKEN` 和任务级 `contents: write` 权限。角色回复、摘要、归档、健康检查仍由统一角色任务执行。

## 后续只维护公开仓

日常修改直接发生在本公开仓；无需再次读取 Tenshi 私仓的 Python 源码。
scripts/import_compat_runtime.py 仅用于最初的代码导入审查，不是构建或运行前置步骤。
修改公开运行时并完成审查后，运行：

    python scripts/audit_public.py
    python scripts/review_runtime_manifest.py --refresh
    python scripts/review_runtime_manifest.py --check

原始 source_sha256 / published_sha256 与函数 AST 数量保留为初次导入的来源记录；
后续公开修改由 reviewed_sha256 和正常 Git 提交记录。所有角色在后续执行时使用
同一公开提交，不需要在各私密仓更新代码、复制脚本或重建数据库。

## 原 Calling 部署平滑切换

Worker 支持沿用 GH_REPO/GH_TOKEN/CALLING_GH_TOKEN/SCHEDULE_SYNC_SECRET 绑定，
无需读取或重设旧密钥。只需配置 PUBLIC_REPOSITORY、INSTANCE_ID 和
RP_LIVE_ENABLED 三个非敏感变量，保留原 KV 命名空间和 webhook 地址。
使用 node scripts/build_cloudflare.mjs 构建单文件 dashboard-worker.mjs，
可直接粘贴到 Cloudflare Dashboard 的原入口文件；CI 检查产物与源模块一致。

/health 只公开服务标识、协议与启用状态。/internal/probe 和
/internal/drain-inbox 必须使用既有 schedule-sync Bearer 密钥；前者只排队健康探测，
不发送聊天消息，后者将旧 KV 中已确认但未派发的消息转存私密 inbox，再推进游标。
暂停 Worker 时允许授权控制操作，以便先保全旧消息，再切换公开执行开关。
