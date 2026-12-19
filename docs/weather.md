# 天气快照与和风天气（QWeather）

完整引擎把天气从「每轮对话实时请求」改为「定时刷新 + 私密仓快照」：

```text
Cloudflare Cron Trigger（每小时 :00）
  └─ provider-health-trigger.mjs 派发 rp_weather_refresh
       └─ GitHub Actions「RP weather refresh」（.github/workflows/weather.yml）
            └─ rp-core full --task weather --persist
                 ├─ 读取私密仓保存的经纬度
                 ├─ 中国内地 → 和风天气 JWT 接口（实时 / 24 小时 / 7 天 / CN AQI / 预警）
                 ├─ 其他地区 → OpenWeather（保持原有行为）
                 └─ 提交 data/weather_context.json 到私密仓
                      └─ 感知层 / 正常回复层通过 weather_utils.get_weather_report() 统一读取
```

对话轮次默认只读快照，不再逐轮请求和风天气或 OpenWeather；快照缺失、过期或观测点变化时才实时兜底。

## 观测点来源

1. `data/knowledge_base.json` 的 `user_location`（`latitude` / `longitude` / `place_name` / `recorded_at`）。
   只要存在定位记录就持续使用，不再按天数强制失效；注入行踪与天气时会按读取时刻动态标注
   「定位更新于 N 小时/天/周/月/年前」（不足 1 小时标注「不到 1 小时前」，1 分钟内标注「刚刚」）。
2. 从未保存过定位记录时，回退到 `character.json` 的 `weather_defaults`
   （`WEATHER_DEFAULT_LAT` / `WEATHER_DEFAULT_LON` / `WEATHER_DEFAULT_PLACE_LABEL`），此时不标注定位更新时间。

地区分流使用 `weather_utils._is_mainland_china` 的粗略边界（排除台港澳）：

| 观测点 | 凭据 | 使用服务 |
| --- | --- | --- |
| 中国内地 | 和风天气五项凭据齐全 | 和风天气（JWT） |
| 中国内地 | 和风天气凭据不全 | OpenWeather（若配置了 `OWM_API_KEY`） |
| 中国内地以外 | — | OpenWeather |

## 和风天气凭据

按官方文档生成 Ed25519 密钥对，把**公钥**上传到和风天气控制台的项目凭据；私钥只放部署平台 Secrets：

- 身份认证：<https://dev.qweather.com/docs/configuration/authentication/>
- API Host：<https://dev.qweather.com/docs/configuration/api-host/>

在公开仓的 GitHub Environment（如 `tenshi`）或 Repository Secrets 配置：

| 名称 | 对应和风天气控制台字段 | 说明 |
| --- | --- | --- |
| `QWEATHER_API_HOST` | 控制台 → 设置 → API Host | 例如 `abcxyz.qweatherapi.com`；也可放在 Repository/Environment Variable |
| `QWEATHER_KID` | 项目管理 → 凭据 ID（JWT `kid`） | 兼容别名 `QWEATHER_KEY_ID`、`QWEATHER_CREDENTIAL_ID` |
| `QWEATHER_PROJECT_ID` | 项目 ID（JWT `sub`） | |
| `QWEATHER_DEVELOPER_ID` | 控制台 → 设置 → 开发者 ID（JWT `iss`，`Q` 开头 10 位） | |
| `QWEATHER_PRIVATE_KEY` | 本地保存的 Ed25519 私钥 PEM | 支持直接粘贴 `jwt.txt` 中 `PrivateKey:` 整段、裸 PEM、JSON 或带 `\n` 转义的单行文本 |

`QWEATHER_*` 已注入 `instance.yml`、`weather.yml` 与 `full-validation.yml`；不要把私钥提交到仓库，仓库根目录的 `jwt.txt` 已被 `.gitignore` 忽略，复制到 Secrets 后请自行妥善保管或移除。

可选环境变量：

- `WEATHER_SNAPSHOT_MAX_AGE_SECONDS`：快照最长可用秒数，默认 `10800`（3 小时）。
- `OWM_API_KEY`：非中国内地及和风天气不可用时的回退；若未配置且当前观测点不在中国内地，天气刷新任务会跳过。

## 定时刷新与持久化

### Cloudflare 调度器

`integrations/cloudflare/provider-health-trigger.mjs` 复用现有每小时 Cron Trigger（`0 * * * *`），在每个整点追加派发 `rp_weather_refresh`：

| 绑定 | 默认 | 说明 |
| --- | --- | --- |
| `WEATHER_REFRESH_HOURS` | `*` | 逗号分隔的 UTC 整点（如 `0,6,12,18`）；`*`/`all` 为每小时；`off` 关闭天气派发 |

- `GET /health` 返回 `weather_refresh_hours`（`all` 或小时数组）。
- `POST /weather`（需要 `Authorization: Bearer <TRIGGER_SECRET>`）可手动触发一次派发。
- 修改后需由仓主自行重新部署该 Worker；`dashboard-worker.mjs` 对应完整入口 `full.mjs`，不包含此调度器。

### GitHub 工作流

`.github/workflows/weather.yml` 监听 `repository_dispatch: [rp_weather_refresh]`，也可用 `workflow_dispatch` 手动指定 `instance_id`（或 `all`）运行。流程：

1. 校验目标数据仓为私密仓；
2. 仅安装 `weather` extra（`requests` + `cryptography`）；
3. 运行 `rp-core full --task weather --data-root <私密仓> --persist`；
4. 通过既有私密 Git 持久化流程提交 `data/weather_context.json`（提交标题「天候｜天气快照已刷新」）。

没有任何可用天气凭据时任务以成功状态跳过（不产生提交）；接口或网络失败时退出非零，旧快照保持不变。

### 快照文件

`data/weather_context.json`（私密仓）：

```json
{
  "schema_version": 1,
  "provider": "qweather",
  "generated_at": 1797584400,
  "generated_at_iso": "2026-12-18T17:00:00+08:00",
  "mainland_china": true,
  "location": {
    "latitude": 39.92,
    "longitude": 116.41,
    "place_label": "北京市朝阳区",
    "source": "knowledge_base.user_location",
    "recorded_at": 1797583800
  },
  "report": "观测点：北京市朝阳区（经纬度 39.9200, 116.4100）\n..."
}
```

`report` 是自然语言化的统一读取内容，由 `weather_utils.get_weather_report()` 直接返回给感知层与回复层。
读取时要求：`provider` 与当前观测点匹配、`generated_at` 未超过有效期、经纬度四舍五入到两位小数后一致；
否则实时兜底获取（不写回快照，等下一次定时刷新）。返回给模型前，首行观测点会按当前时刻动态补充
「；定位更新于 …」；快照文件内的 `report` 不固化定位年龄。

## 和风天气接口与自然语言内容

JWT：`header={"alg":"EdDSA","kid":...}`，`payload={"iss":...,"sub":...,"iat":now-30,"exp":iat+900}`，
Ed25519 签名后放 `Authorization: Bearer <JWT>`，请求携带 `Accept-Encoding: gzip`。

| 内容 | 请求路径（`https://<API Host>` 下） | 关键参数 |
| --- | --- | --- |
| 实时天气 | `GET /weather/v1/current/{latitude}/{longitude}` | `localTime=true&lang=zh` |
| 小时预报 | `GET /weather/v1/hourly/{latitude}/{longitude}` | `hours=24&localTime=true&lang=zh` |
| 日预报 | `GET /weather/v1/daily/{latitude}/{longitude}` | `days=7&localTime=true&lang=zh` |
| 实时空气质量 | `GET /airquality/v1/current/{latitude}/{longitude}` | `lang=zh`；取 `indexes` 中 `code=cn-mee`（回退 `cn-mee-1h`）作为 CN AQI |
| 实时天气预警 | `GET /weatheralert/v1/current/{latitude}/{longitude}` | `localTime=true&lang=zh` |

经纬度路径参数按官方要求保留两位小数。五个请求并发获取；单个可选接口失败时在对应小节注明暂不可用，三个预报接口全部失败时本次刷新失败并保留旧快照。

`report` 段落（面向模型阅读的紧凑自然语言简报，去掉逐时流水账、重复提示与低价值技术参数）：

- `【当前天气】`：观测时刻、天气现象、气温/体感（取整，体感差不足 1°C 时省略）、湿度（≥75% 或 ≤35% 才写）、风向风力、阵风（≥8 m/s 才写）、降水（有降水时写类型与量，否则只写「无降水」）、能见度（<5 km 才写）、紫外线（≥3 才写）；气压、云量、小阵风等不再输出；
- `【未来24小时预报】`：气温区间与最低/最高时刻、降水概率峰值与起止趋势、主导风向与最大风力（风力优先写级数，不再附 m/s）；
- `走势：`：把逐小时按天气大类切段（不足 2 小时的短暂反复并入相邻段），只保留各段起点、最低/最高点与末尾，用 `→` 串成一条变化线，不再输出 24 条逐时流水账；降水起止已并入 `【未来24小时预报】`，不再单列 `【降水推测】`；
- `【未来7天预报】`：逐日日期（今天/明天/后天/周几）、天气、温度区间（取整）、降水概率（≥30% 才写）、5 级及以上的白天风、紫外线（≥6 才写）；
- `【空气质量】`：CN AQI 等级与数值、AQI>50 时的首要污染物；仅 AQI>100 时附健康影响与一般人群建议，不再列 PM2.5/PM10/O3/NO2/SO2/CO 浓度；
- `【天气预警】`：无预警时明确说明；有预警时每条一行——类型/颜色（更新/取消会标注）、发布单位、生效至失效时间、正文（去掉与标题重复的「某台某时发布某预警」首句，约 120 字内并尽量整句收尾），不再附防御指南；
- 末尾注明数据来源与预警延迟声明（满足和风天气归因要求）。

OpenWeather 回退路径（`_get_openweather_report` 与旧版 `_get_legacy_weather`）输出同样风格的紧凑简报：
`【当前天气】`、`【今日天气】`、`【降水推测】`、`【未来两天】`、`【天气预警】`（旧版为 `【逐时预报】`，最多 6 个 3 小时间隔点）。

## 本地验证

```bash
uv sync --locked --extra weather
uv run --no-sync pytest tests/test_qweather.py tests/test_weather_snapshot.py
node --test tests/test_cloudflare_provider_health_trigger.mjs

# 仅写本地私密数据目录、不推送（需要配置好 QWEATHER_* 与 RP_ALLOW_LIVE=1）
RP_ALLOW_LIVE=1 uv run --no-sync rp-core full --task weather --data-root ../tenshi-data
```

`--persist` 会像其他完整引擎任务一样把改动提交并推送到私密仓。
