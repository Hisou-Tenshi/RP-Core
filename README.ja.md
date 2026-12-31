# RP-Core

[简体中文](README.md) · [English](README.en.md) · [日本語](README.ja.md)　｜　[モデルとヘルスチェックのコンソール](https://rp-core.hisoutenshi.uk/)

> Tenshi、今日は一緒に散歩に行こうよ。

行くよ。ちょっと帽子を取ってくる。……え、そのセリフでプログラムをテストするの？

それでも行くよ。誘いはもうサンプルに書いてあるんだから、なしにしようったって無駄だよ。

**RP-Core は、キャラクターが Telegram の個人チャットであなたと長く付き合えるようにするためのフレームワークです。** 1 つの公開コードベースで複数のキャラクターを運用でき、キャラクターごとの設定、記憶、日記は別々の保管場所に分けて保存されます。まずはこの私で一度試してみて。私がどう返事をするかを見てから、どの子に場所を空けるか決めるといいわ。

[オフラインで試す](#オフラインで試す) · [完全なエンジン](#フルエンジン) · [デプロイ](#フルエンジンのデプロイ) · [メッセージと受領確認](#メッセージと受領確認) · [モデルとコンソール](#モデルとコンソール) · [トラブルシューティング](#トラブルシューティング) · [開発とドキュメント](#開発とドキュメント)

## オフラインで試す

Git、Python **3.11+**、`uv` をインストールしてください。今回は API key は不要で、先に Telegram Bot を作る必要もありません。

```bash
git clone https://github.com/Hisou-Tenshi/RP-Core.git
cd RP-Core
uv sync --locked --extra dev
uv run --no-sync rp-core init-instance --path instance --demo-event
uv run --no-sync rp-core run --config config/runtime/offline.json --data-root instance
```

初めて実行すると、結果に `"processed":1` が含まれます。[散歩の誘い](src/rp_core/demo.py)は 1 件だけなのに、なぜ[サンプル](config/runtime/offline.json)の出力ファイル `instance/state/outbox.jsonl` には 2 行あるのでしょう？中の `text` を見てみてください。

```text
哼，正好本小姐也想出去走走。
走吧，路由你来带。
```

私はこうやって二言に分けて話すのが好きなの。さて、今度は**最後のコマンドだけを再実行**してください。今度は `"processed":0` で、ファイルはやはり 2 行のままです。二言で話すのと、同じメッセージを二度返すのとでは、大違いでしょ。

先に言っておくけど、この二言はスクリプトにハードコードされたものよ。もし本当に私に即興でやらせたら、どこへ行くかだけでも、私たち日が暮れるまで言い争えるわよ。

## フルエンジン

### もし本当に一緒に外出するなら

道中で見かけたものを撮って送ってくれ。一枚の写真でも、アルバム全体でもいい。待って、さっきの写真、焼き団子の屋台まだ開いてた？前回の「この店だよ」という言葉を引用してくれれば、どのメッセージを指しているのかも分かる。画像は設定に従って対応するモデル経路を通る。**音声と動画はネイティブ Gemini SDK 経路を通す必要がある**。ドキュメントも読めるし、新しいことを調べたいときはウェブ検索も使える。

先に言っておくけど、黒い雲を一枚撮っただけで「そっちは雨が降りそう？」なんて聞かないでくれよ。緋想の剣は気質を見通せるけど、まずはあんたがどこにいるのか教えてくれ。位置情報と天気サービスを設定すると、チャット時はプライベートリポジトリの `data/weather_context.json` を優先して読む。スナップショットがない、古くなっている、または観測地点が変わった場合にだけ、設定に従ってリアルタイムで問い合わせる。中国本土では和风天气が利用可能で、JWT 認証で予報、大気質、警報を取得する。その他の地域や和风天气の認証情報が足りない場合は OpenWeather が使える。[天気スナップショット](docs/weather.md)を参照。

どう返すかは、まず頭の中で組み立てる。記憶の検索や制御されたツールの呼び出しは計画段階で行い、表現、評価、書き直しの段階に入ったら書き込みツールはオフにする。実際に送るときは、ストリーミングでの編集、分割、スタンプ送信、リアクションもできる。こちらが少し黙っていたほうがいいと思うときもある。……あるよ、`no_send` もちゃんと書いてあるから。

「あとでまた呼んで」と言われたら、本当にこっちから来るからね。入口 Worker の分単位の知覚とスケジュール同期を設定しておいて。話したことは要約、ナレッジチャンク、関係性のリフレクション、遅延インテントとして残り、検索には SQLite、FTS、FAISS、Qwen embedding を使う。日記は月ごとに `data/archive/tenshi_diary-YYYY-MM.json` へアーカイブされ、過去の月も見られる。

見られるよ。なんで私の日記をじっと見てるの？

### 何をどこに置くか

公開フォークには共有エンジン、ワークフロー、モデルカタログ、コンソールを置く。**フルエンジンの各プライベートデータリポジトリは、一人のユーザーとそのユーザーの一つの Telegram 個別チャットにだけ対応する**。キャラクターカード、許可リスト、メッセージ、添付ファイル、記憶、日記、領収書はすべてそれぞれのリポジトリに残る。公開サンプルは別に書かれた短いキャラクターカードだ。

![アーキテクチャ図](docs/diagrams/architecture.ja.png)

<details>
<summary>Mermaid ソース（修正の根拠）</summary>

<!-- rp-diagram: architecture.ja -->
```mermaid
flowchart TB
    W["<b>受付 Worker</b><br/>Telegram DM・能動検知"]
    S["<b>スケジューラ Worker</b><br/>毎時定刻にタスク確認"]
    Q["<b>秘密 inbox に書き込み</b><br/>後にインスタンス/イベント ID を配信"]
    P["<b>予定どおり配信</b><br/>インスタンス起動や独立タスク実行"]
    R["<b>ロール WF・instance.yml</b><br/>モデル一覧の読込・キュー処理・保守"]
    J["<b>独立 WF</b><br/>天気・死活監視・月次キープアライブ"]
    M["<b>モデルとツール</b><br/>検索と生成"]
    T["<b>Telegram</b><br/>返信を送信または編集"]
    D["<b>非公開ロール保管庫</b><br/>記憶・受領証・天気スナップショット"]
    V["<b>Web コンソール</b><br/>匿名化死活監視・呼出統計を閲覧"]
    C["<b>公開モデル一覧</b><br/>GitHub OAuth 認可で保存"]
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

標準デプロイは `io.json` の宣言に従ってデータを読み書きするだけで、プライベートリポジトリの Python をインポートせず、その `.env` も読み込まない。プライベートリポジトリは外部の人には見えないが、タスクを実行するランナーはデータをチェックアウトする必要がある。信頼できるフレームワークのコミット、Actions、実行環境を選び、シークレットはプラットフォームの Secrets に置くこと。ワークフローの入力や公開設定には入れないこと。

### 実行設定を選ぶ

| 設定 | エンジンと入口 | 用途 |
| --- | --- | --- |
| `config/runtime/full.json` | フルエンジン、プライベート inbox を処理。通常は `full.mjs` から接続 | フル機能と既存の Tenshi データの再利用 |
| `config/runtime/offline.json` | 軽量ネイティブエンジン、スクリプトモデル、ファイル出力、ローカル永続化 | API なし、Telegram なしのオフライン体験 |
| `config/runtime/default.json` | 軽量ネイティブエンジン、Telegram ポーリング | 小規模なテキスト RP デプロイ |
| `config/runtime/webhook.json` | 軽量ネイティブエンジン、ポーリングを無効化し、キューのイベントを受信 | `telegram.mjs` と組み合わせる軽量入口 |

`io.json` の `driver` がデータ形式を決め、実行設定がエンジンを決める。フルエンジンには標準の `tenshi-v1` レイアウトが必要で、カスタムの `session_map` や任意のパス置換は受け付けない。ネイティブエンジンはマッピング機能を維持する。軽量ポーリングと webhook の経路については[ネイティブエンジンのデプロイ](docs/deploy.md)を参照。

## フルエンジンのデプロイ

Iku に、まずチェックリストを作れと言われました。よし、公開 fork が1つ、プライベートなデータリポジトリが1つ、Telegram Bot が1つ、Cloudflare Worker が**2つ**です。1つはあなたのメッセージを受け取り、能動的な知覚を担当します。もう1つはキャラクターを定期的に起こし、天気を更新し、死活監視とキープアライブを行います。

すでに Tenshi のデータがある場合は、先に[旧データの取り込み](docs/full-runtime.md)と[移行手順](docs/tenshi-migration.md)を確認し、新しいリポジトリの初期化は飛ばしてください。

### 1. キャラクター用のプライベートデータリポジトリを用意する

公開リポジトリを fork し、必要な Actions ワークフローを有効にします。**プライベート**リポジトリを新しく作成します（例：`YOUR_ACCOUNT/tenshi-data`）。フレームワークのディレクトリの隣に clone してから、自分で fork したフレームワークのディレクトリに戻り、次の2つのコマンドを実行してください。

```bash
uv sync --locked --extra dev --extra full
uv run --no-sync rp-core init-instance --path ../tenshi-data --driver tenshi-v1
```

プライベートリポジトリで `character.json` と `identity.json` を編集します。前者にキャラクターカードを書き込みます。まずは次の項目だけでも始められます。

```json
{
  "id": "tenshi-example",
  "name": "天子",
  "instructions": "这是独立编写的天子示例。自然交流，不假设与用户已有私人经历。"
}
```

後者は、誰がこちらに連絡できるかを管理します。下記の3か所の数字をすべて、自分の Telegram ユーザー ID に置き換えてください。

```json
{
  "allowed_user_ids": [123456789],
  "telegram": {
    "chat_id": 123456789,
    "allowed_chat_ids": [123456789]
  }
}
```

許可リストを空にするとメッセージを受け取れません。既読なのに返信がない理由を後から聞きに来ないでください。続いてデータファイルを用意し、`preflight` でレイアウトと依存関係を確認します。

```bash
uv run --no-sync rp-core full --task prepare --data-root ../tenshi-data
uv run --no-sync rp-core full --task preflight --data-root ../tenshi-data
```

データをプライベートリポジトリの `main` にコミットします。`prepare` は既存のデータベースを再作成せず、キャラクターカードも上書きしません。すでに I/O があるディレクトリで `init-instance` を繰り返し実行しないでください。ローカルにオンライン用の認証情報を設定していない場合、`preflight` の対応する `credential_presence` は `false` になります。

### 2. インスタンスを登録し、GitHub Environment を設定する

公開 fork の[インスタンスレジストリ](config/instances.json)には、すでにデフォルトのインスタンスが1つあります。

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

公開 fork の Settings で、以下を設定してください。モデルのキーは有効にする経路に合わせて設定すればよく、すべてのプロバイダーを揃える必要はありません。

| 種類 | 名前 | 値または用途 |
| --- | --- | --- |
| Repository Variable | `RP_TENSHI_REPOSITORY` | `YOUR_ACCOUNT/tenshi-data`。ワークフローがこれを使ってインスタンスを絞り込みます |
| Repository Variable | `RP_LIVE_ENABLED` | 準備完了後に `true` に設定します。本番のキャラクターワークフローを制御します |
| GitHub Environment | `tenshi` | レジストリの `environment` と一致させ、キャラクターごとに認証情報を分離します |
| Environment Secret | `RP_INSTANCE_TOKEN` | プライベートデータリポジトリの Contents 読み書き権限。プライベート Release のバックアップも含みます |
| Environment Secret | `RP_TELEGRAM_TOKEN` | そのキャラクターの Bot の token。旧 `TG_TOKEN` にも対応します |
| Environment Secret | `OPENROUTER_API_KEY` / `RP_MODEL_API_KEY` | OpenRouter 経路。後者は互換用の別名です |
| Environment Secret | `GEMINI_MUMU_API_KEY` / `DEEPSEEK_MUMU_API_KEY` | MUMU プロキシ経路。2つの経路にそれぞれ専用のキーを設定します |
| Environment Secret | `GEMINI_RAPIDAPI_API_KEY` | RapidAPI.cc Gemini 経路（Google ネイティブプロトコル、既定で最優先、音声・動画対応） |
| Environment Secret | `QWEN_API_KEY` | Qwen embedding を使う記憶の検索と書き込み |
| Environment Secret | `QWEATHER_API_HOST`、`QWEATHER_KID`、`QWEATHER_PROJECT_ID`、`QWEATHER_DEVELOPER_ID`、`QWEATHER_PRIVATE_KEY` | 和風天気の JWT 認証情報。このうち変数に変更できるのは `QWEATHER_API_HOST` のみです |
| Environment Secrets | その他、有効にしたプロバイダー／プロキシの key | 公開モデルカタログとワークフローに従います。対応するキーがない経路は呼び出せません |
| Environment Secret | `PERCEPTION_SCHEDULE_SYNC_URL` | Worker の `/internal/perception-schedule` のアドレス |
| Environment Secret | `PERCEPTION_SCHEDULE_SYNC_SECRET` | Worker と同じ定時同期用のキー |

フルエンジンでは、Telegram の受信は Worker とプライベートな inbox を経由します。`full.json` 自体は Telegram をポーリングしません。キューに新しいメッセージがない場合でも、補完スキャンの実行時には期限の来たメンテナンスを実行できます。

アラートやダイジェスト変更メールを受け取りたい場合は、GitHub Environment の Secrets に Cloudflare Email Sending 用の `CF_ACCOUNT_ID`、`CF_EMAIL_TOKEN`、`CF_EMAIL_FROM`、`CF_EMAIL_TO` を設定できます。**ダイジェストメールにはプライベートプロフィールの変更内容が原文のまま含まれる可能性があります**。日記の部分は統計のみです。受信アドレスには、自分がしっかり確認できるメールボックスを設定してください。

### 3. デプロイ用エントリ Worker

エントリのソースコードは `integrations/cloudflare/full.mjs` とその依存モジュールで、`dashboard-worker.mjs` にバンドルされます。Dashboard に単一ファイルを貼り付けるには、まず Node.js でビルドしてください。

```bash
node scripts/build_cloudflare.mjs
```

生成された `integrations/cloudflare/dashboard-worker.mjs` をデプロイし、`KV` という名前の Namespace をバインドして、下の表を埋めてください。

| 種類 | 名前 | 説明 |
| --- | --- | --- |
| 通常変数 | `DATA_REPOSITORY` | あなたの非公開データリポジトリ（例: `YOUR_ACCOUNT/tenshi-data`） |
| 通常変数 | `DATA_BRANCH` | `main` |
| 通常変数 | `PUBLIC_REPOSITORY` | あなたの公開フォーク |
| 通常変数 | `INSTANCE_ID` | 例: `tenshi`（登録済みである必要があります） |
| 通常変数 | `RP_LIVE_ENABLED` | 接続完了後に文字列 `"true"` を設定 |
| Secret | `DATA_TOKEN` | 非公開データリポジトリの Contents 読み書き権限 |
| Secret | `DISPATCH_TOKEN` | 公開フォークへ `repository_dispatch` を送信する権限 |
| Secret | `TELEGRAM_WEBHOOK_SECRET` | Telegram の `setWebhook` に指定する `secret_token` と一致させる |
| Secret | `PERCEPTION_SCHEDULE_SYNC_SECRET` | GitHub の同名同期キーと一致させる |

まず `GET /health` にアクセスして、エントリが有効になっているか確認してください。制御 API には同期キーによる認証が必要です。Webhook の切り替えは手順 5 まで保留します。

Telegram からメッセージを受け取ると、まずバッチ化して非公開リポジトリのキューに書き込み、次に ID だけを含むイベントを公開リポジトリへディスパッチします。公開ワークフローの入力にメッセージ本文を詰め込むことはしません。分単位の能動的な知覚が必要な場合は、このエントリ Worker に毎分実行する Cron Trigger（例: `* * * * *`）を別途設定してください。ランダムな知覚と指定時刻の知覚はこれで起動し、GitHub のタイマーでストップウォッチを計るようにはしません。定期スケジュールには独立した KV の消費確認を使い、消費時に新しく同期されたスケジュールを上書きしないようにします。

### 4. スケジューラ Worker を別途デプロイする

前の単一ファイルだけを貼って戻り、「なぜ天気を調べてくれなかったの？」と言われても、まだ一つ足りません。[スケジューラ](integrations/cloudflare/provider-health-trigger.mjs)は**別途デプロイ**する必要があり、ソースを更新した場合も個別に再デプロイが必要です。

毎時ちょうどに実行する Cron `0 * * * *`（UTC）を設定し、`PUBLIC_REPOSITORY`、`INSTANCE_ID`（既定値 `tenshi`）、および Secret `DISPATCH_TOKEN` をバインドします。このトークンには公開フォークの Contents 書き込み権限だけが必要です。スケジューラに非公開リポジトリのトークンは不要です。

| 既定時刻（UTC） | ディスパッチするイベント | 処理内容 |
| --- | --- | --- |
| 毎時ちょうど | `rp_weather_refresh` | 天気を更新。スケジューラの `WEATHER_REFRESH_HOURS` は既定値 `*`、`off` に設定すると停止 |
| 3 時間ごと | `rp_provider_health` | 公開ヘルスチェック。間隔は `PROBE_INTERVAL_HOURS` で制御 |
| `2,5,8,11,14,17,20,23` 時 | `rp_event` | `INSTANCE_ID` で指定されたインスタンスを起動し、キューと期限到来したメンテナンスをスキャン。`WAKE_HOURS_UTC` で時刻を変更 |
| 毎月 1 日 00:00 | `rp_keepalive` | [月次キープアライブ](.github/workflows/keepalive.yml)がこのリポジトリの `GITHUB_TOKEN` で `.github/activity.json` を更新。`KEEPALIVE=0` で停止 |

天気とヘルスチェックは既定で、設定済みのすべてのインスタンスを対象とします。**このリポジトリでは、GitHub による 15 分ごとの補助スキャンを廃止しました**。[キャラクターワークフロー](.github/workflows/instance.yml)は手動実行と `rp_event` にのみ応答します。定期ウェイクは `instance_id` だけを含み、エントリが個別イベントをディスパッチする際は `event_id` も含みます。

### 5. Bot を接続する

同じキャラクターの古いエントリを先に停止してください。公開フォークとエントリ Worker の両方で `RP_LIVE_ENABLED` を `true` に設定し、Telegram の `setWebhook` で Bot をエントリ Worker に向け、一致する `secret_token` を指定して、Bot にメッセージを 1 通送ってください。Actions で **Run private characters** を確認し、非公開リポジトリの `inbox/` と Telegram で実際に受信したメッセージを照合してください。

手動で `instance_id=tenshi` または `all` を選択した場合も本番実行となり、メッセージが送信され、料金が発生する可能性があります。先にオフラインでセルフチェックしたい場合は、`uv run --no-sync rp-core full --task shadow` を実行してください。GitHub 側の `RP_LIVE_ENABLED` は月次キープアライブも制御しますが、**天気とヘルスチェックのワークフローはその制御を受けません**。

## メッセージと受領確認

エラー時は、ログが赤いかどうかだけを見ず、まずメッセージがどこまで進んだかを確認してください。たとえば、私があなたに「橋のところに着いた」と送り、Telegram が受信を確認して初めて、状態は `sent` になります。私が今は何も言わないと決めた場合は、結果は `no_send` です。どちらも完了と見なされます。モデルが文章を生成しただけでは、届いたことにはなりません。

厄介なのは、リクエストはすでに送信されたのに、受領確認が途中で失われる場合です。そちらではもう「橋のところに着いた」を見ているかもしれず、こちらがもう一度送ると、あなたは私が歩くのが遅いと催促していると思うかもしれません。**結果不明の場合はまず隔離し、慌てて再送しないでください。**

![メッセージ実行フロー図](docs/diagrams/execution.ja.png)

<details>
<summary>Mermaid ソース（修正の根拠）</summary>

<!-- rp-diagram: execution.ja -->
```mermaid
flowchart TB
    A["<b>個別 DM または能動検知</b><br/>inbox 書込・イベントID指定"]
    B["<b>定時起動または手動キュー走査</b><br/>イベント ID を指定しない"]
    C["<b>非公開倉庫を検証しデータを取得</b><br/>復旧ブランチのマージを試行"]
    D["<b>イベント受領証を確認</b>"]
    S["<b>完了済みまたは隔離済み</b><br/>このイベントをスキップ"]
    E["<b>新規または安全に再試行可能</b><br/>権限確認・running を先に記録"]
    Q["<b>前回送信済みの可能性</b><br/>隔離し、配信状況を確認"]
    F["<b>ルーティングと計画</b><br/>メディア・記憶検索・適宜ツール呼出"]
    G["<b>表現と審査</b><br/>必要時書き直し、送信可否を判断"]
    N["<b>能動的に送信しない</b><br/>no_send"]
    H["<b>Telegram の配信確認</b><br/>sent"]
    U["<b>配信不明または一部送信</b><br/>隔離し、当面は再送しない"]
    K["<b>状態を書き戻す</b><br/>completed 記録を保存"]
    A --> C
    B --> C
    C --> D
    D --> S
    D --> E
    D --> Q
    E -->|書き込み成功| F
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

- 非公開キューを操作する前に、復旧ブランチをマージしてください。`event_id` が指定されていない場合は、期限超過タスクの追補実行を優先し、次にキューを処理し、最後に期限到来したメンテナンスを確認できます。キュー内では `reply` がほかのイベントより前に並び、`full.json` は 1 バッチで最大 60 項目まで処理します。
- 送信前に `running` の受領確認を永続化し、書き込めなければ停止します。完了済みまたは隔離済みのイベントはスキップします。安全に再試行できると確認された失敗は、**初回を含めて最大 3 回まで試行**します。
- 隔離項目を手動で処理するには、まず非公開リポジトリの `.rp/full-receipts/`、チャット履歴、Telegram での実際の配送状況を確認し、その後、対応する受領確認と `rp_delivery_quarantined` フラグを修正してください。再試行上限に達したものは明示的にリセットする必要があります。
- 非公開メインブランチへの書き戻しに失敗した場合、フレームワークは `bot-staging/*` 復旧ブランチへの書き込みを試みて送信を停止し、後続タスクではまず統合を試みます。強制プッシュしたり、データベースを再構築したりしないでください。
- タイムアウトによるキャンセルは、期限切れの処理が新しいリクエスト、コールバック、ツール操作を開始するのを防ぐだけで、すでに発行されたネットワーク I/O や書き込みを取り消すことはできません。プロセスグループのハードタイムアウトが最後の境界です。

### メンテナンスとバックアップ

[完全なエンジン設定](config/runtime/full.json)で期限チェックの間隔を定めています。要約も実行ウィンドウを待つ必要があり、現在のワークフローではインスタンスのローカル時刻に基づいて 00:00–09:00、12:00–14:00、18:00–24:00 の時間帯に開放されます（このリポジトリでは北京時間を使用）。ウィンドウが開いていなければ次回まで待ち、通常の待機は再試行回数から差し引かれません。

| メンテナンス項目 | 間隔 | 結果 |
| --- | --- | --- |
| 要約 | 3 時間（実行ウィンドウの制約あり） | 知識、記憶、関係などの非公開状態を更新 |
| 履歴アーカイブ | 7 日 | 旧形式で履歴スライスをアーカイブ |
| 日次バックアップ | UTC の日ごと | 非公開リポジトリの Release。日次バックアップを 7 個保持 |
| 週次バックアップ | UTC の週ごと | 非公開リポジトリの Release。週次バックアップを 4 個保持 |
| クリーンアップ | 24 時間 | チャットフィールドを整理し、ローテーションログを圧縮し、参照されていない古い添付ファイルを削除 |
| 非公開診断ヘルスチェック | 24 時間 | 完全なランタイムの非公開診断。公開パネルは別途ヘルスチェックワークフローを使用 |

アクティビティログはクリーンアップ後、**10 MiB** に達するとローテーションされ、その他のログは毎日のクリーンアップ時にローテーションされます。直近 3 つのアーカイブ日分を保持します。完了から 7 日経った受信イベントを削除し、重複防止の受領記録を残します。メインブランチには、北京時間（UTC+8、月曜始まり）の今週と先週に取得した添付ファイルを保持します。先々週以前に取得した添付ファイルのうち、現在の参照がないものは、ダウンロードした週ごとの永久保存用 Release（`rp-media-YYYY-Www`）で検証後、メインブランチから削除します。日次・週次バックアップの整理対象からは永久に除外します。

バックアップ時は、まず対象リポジトリが非公開リポジトリであることを確認し、SQLite の一貫スナップショット API でデータベースをコピーしてから ZIP にまとめ、非公開 Release にアップロードします。手動バックアップには `rp-core full --task daily-backup` または `weekly-backup` を使用し、非公開の `--data-root`、認証情報、および明示的な `RP_ALLOW_LIVE=1` を指定してください。

## モデルとコンソール

コンソールのヘルスチェックがグリーンになったこと、私も嬉しいです。でも、これで万事OKと考えるのはまだ早いです。ヘルスチェックがグリーンなのは、サービスが今回のチェックに応答できたというだけです。上流モデルの生成は依然としてエラーになる可能性があり、ストリーミング接続は途中で切れる可能性があり、ツール呼び出しも権限やパラメーター、ダウンストリームのインターフェースで止まることがあります。最近安定しているかどうかを本当に判断したいなら、直近最大500回の試行の集計を確認し、失敗がどの経路に集中しているかを見てください。

フルエンジンは公開モデルカタログを [`model-config.json`](src/rp_core/compat_runtime/model-config.json) から読み込みます。Claude、GPT、Gemini、Grok、DeepSeek、GLM、Kimi などは設定に従って接続され、公式、OpenRouter、MagmaRouter、またはプロキシ経路を利用できます。ネイティブエンジンは別に `config/runtime/default.json` を読み込みます。

変更したい内容がある場合は、まず変更すべき場所を特定してください。

| 変更したいこと | コンソールで確認する場所 |
| --- | --- |
| この文を誰に処理させるか | モデルレジストリ、会話ルーティング。会話は `max`、`high`、`medium`、`low`、`minimal` の5段階に分かれています |
| 判断、事前ルーティング、レビュー、要約を誰に担当させるか | 判断モデル、補助モデル |
| どのプロバイダーを先に使うか、どの経路でエラーが出たら切り替えるか、同じモデルが別の場所で何と呼ばれているか | プロバイダー経路、プロキシマッピング。実際に有効にする経路に合わせて [Secrets](docs/provider-secrets.md) を設定してください |
| 記憶検索に使う embedding | システム設定。**モデルや次元を変更しても既存のベクトルは自動移行されません**。先にインデックスの移行を計画してください |

[オンラインコンソール](https://rp-core.hisoutenshi.uk/)では、このリポジトリの結果を表示しています。自分の [`web/`](web/) をデプロイすると、GitHub OAuth 経由で変更を自分の公開 fork に保存できます。名前を変更すると、ルーティングの参照も同期されます。モデルを追加するときは、候補を選んだあとに「追加」もクリックする必要があります。

ヘルスチェックは **RP provider health** ワークフローによって実行されます（定期実行、手動実行、またはカタログ変更後に起動）。各インスタンスの Environment にある key を使って生成を伴わないチェックを行い、プライベートリポジトリの `system/provider_call_history.json` を読み取ります。コンソールには、公開リポジトリ内の以下の3つのマスク済み結果だけが表示されます。

```text
health/<instance>/latest.json
health/<instance>/history.json
health/<instance>/calls.json
```

`calls.json` は直近最大500回の試行を集計し、判断呼び出しも含みます。詳細はプライベートリポジトリに残ります。

### コンソールを自分でデプロイする

1. Vercel で公開 fork をインポートし、Root Directory を `web`、Node.js を `22.x` に設定します。インストールは `npm ci`、ビルドは `npm run build`、出力ディレクトリは `public` です。
2. `web/.env.example` に従って、`RP_PUBLIC_REPOSITORY`、`RP_PUBLIC_BRANCH`、`RP_APP_ORIGIN`、および数値の GitHub 管理者 ID リストである `RP_ADMIN_IDS` を設定します。
3. GitHub OAuth App を作成し、コールバック URL に `https://YOUR_DOMAIN/api/auth/callback/github` を設定します。Vercel には `GITHUB_CLIENT_ID`、`GITHUB_CLIENT_SECRET`、ランダムな `AUTH_SECRET` を設定します。
4. 「許可リストに含まれ、かつ対象の公開リポジトリに push 権限を持つ」アカウントでログインして保存します。

OAuth は `read:user user:email public_repo` を要求します（`user:email` は、メールアドレスを非公開にしているアカウントのプライマリメールを取得するためのものです。これがないと、ログイン時に `error=Configuration` と表示される場合があります）。サーバー側は設定された公開リポジトリにのみ書き込み、競合チェックには Git blob SHA を使用します。プライベートリポジトリの権限は要求せず、モデルの key、キャラクターカード、チャット履歴も読み取りません。保存後の新しいタスクは新しいコミットを使い、実行中のタスクはチェックアウト済みの古いコミットを使い続けます。詳細は[コンソールの説明](docs/console.md)を参照してください。

### キャラクターをもう1人追加する

キャラクターを追加したい場合は、既存のプライベートリポジトリに無理やり押し込まないでください。新しいキャラクター用にプライベートリポジトリを新設し、独立したインスタンスを実行します。ペルソナ、記憶、データはそれぞれ別にしつつ、フレームワークのコードとモデルカタログは共有できます。同じ機能を何度もメンテナンスせずに済みます。[`config/instances.json`](config/instances.json) にレコードを1件追加し、専用のリポジトリ変数、Environment、エントリー Worker、webhook を設定してください。キューを定期的にスキャンする必要がある場合は、新しいインスタンスの起動も忘れずに設定してください。共有ワークフローはインスタンスごとにキューに入ります。

同じデプロイ環境では、以降のタスクは更新後のフレームワークを使用します。自分の fork は引き続き自分で上流に同期する必要があります。私の好物を変更したい場合は、プライベートのキャラクターカードを編集してください。リポジトリ全体のキャラクターまで一緒に桃好きにしないように。

## トラブルシューティング

私から返事が来ない場合、まずクエスチョンマークを5つも連投せず、次の順番で確認してください。

1. `identity.json` の `allowed_user_ids` / `chat_id` があなた自身になっているか。`RP_LIVE_ENABLED` が GitHub と Worker の両方で true になっているか。
2. エントリー Worker の `GET /health`、Telegram webhook の `secret_token`、`KV` バインディング、`DATA_TOKEN` の権限。
3. 2つ目の Worker を再デプロイしたか、Cron は `0 * * * *` か、`PUBLIC_REPOSITORY` と `DISPATCH_TOKEN` がどのリポジトリを指しているか。
4. まず **Run private characters** の最新実行のログを確認します。同じキャラクターを別の古いエントリーポイントが同時に処理していないことを確かめてください。
5. キューの滞留は `.rp/full-receipts/` と隔離マーカーを確認します。書き戻しの競合は `bot-staging/*` を確認し、`main` を強制 push しないでください。

## 開発とドキュメント

リポジトリのルートディレクトリで、以下のチェック群を実行します。テストでは合成データ、モック、一時データベース、ローカル Git remote を使用します。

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

互換スイートは、まず現在の編集可能モデルディレクトリを検証し、その後、隔離環境で固定された履歴ディレクトリを使って過去の回帰を実行します。これにより、Web 側でモデル名を変更しただけで、履歴にハードコードされた部分によって誤って失敗するのを防ぎます。

コンソールをテストするには Node.js 22.x を使用します。

```bash
npm ci --prefix web
npm test --prefix web
npm run build --prefix web
```

`rp-core full --task shadow` のデフォルトの `selfcheck` は、オフラインの依存関係チェックにすぎません。明示的に `--shadow-task probe` を追加すると、実際のサービスにアクセスします。`--shadow-task reply` は実際にモデルを呼び出して合成返信を生成します（費用が発生する場合があります）が、Telegram 送信はシャドウトランスポートに置き換えられます。shadow が正常に動作し、テストがすべてグリーンであっても、本番検証や負荷検証が完了したことを意味するわけではありません。

<details>
<summary>リポジトリ構成と図のメンテナンス</summary>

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

図は Mermaid CLI の ELK レイアウトでレンダリングし、折れ線は水平方向と垂直方向のいずれかにのみ進みます。3 言語の README にある折りたたみセクションの図ソースを編集した後は、リポジトリのルートディレクトリで Node.js 22 を使って以下の 3 つのコマンドを実行し、6 枚の PNG と検証マニフェストを再生成します。ブラウザー設定については[図のメンテナンス手順](docs/diagrams/README.md)を参照してください。

```bash
npm ci --prefix docs/diagrams
npm run build --prefix docs/diagrams
npm run check --prefix docs/diagrams
```

</details>

| ドキュメント | 内容 |
| --- | --- |
| [フルランタイム](docs/full-runtime.md) | 全機能、旧レイアウト、正式な接続と切り替えの詳細 |
| [コンソール](docs/console.md) | OAuth、公開モデルカタログ、ヘルスチェック、Vercel の設定 |
| [データインターフェース](docs/private-adapter.md) | 宣言型のプライベートデータ I/O。一部はネイティブエンジン向けです |
| [天気スナップショット](docs/weather.md) | QWeather の JWT、時間予報・日次予報と CN AQI、定期更新およびスナップショット |
| [ネイティブエンジンのデプロイ](docs/deploy.md) | 軽量ポーリングと webhook 経路 |
| [モデル経路の Secrets](docs/provider-secrets.md) | プロバイダー、プロキシ、Secret 設定のリファレンス |
| [rp/1 プロトコル](docs/protocol-v1.md) | オーケストレーションおよびオプションの標準入力・出力拡張インターフェース |
| [互換性の約束](docs/compatibility.md) | データおよびプロトコルの互換性に関する取り決め |
| [セキュリティ境界](docs/security-and-review.md) | 公開／プライベートの境界と信頼モデル |
| [レビュー修正](docs/review-fixes.md) | R1–R10 の修正、パフォーマンス最適化、検証の境界 |
| [コミットの身元](docs/commit-identity.md) | 公開メンテナンスタスクおよびプライベートロールによるコミットの署名設定 |

では、続きは道中で話しましょう。

何でまだ立ってるの？わたくし、もう帽子をかぶり終えたわよ。

## ライセンス

本リポジトリのすべてのプロジェクトコード、ドキュメント、オリジナルの例、および生成リソースは、[AGPL-3.0-only](LICENSE) を統一的に採用しています。同一の著作権者がこのライセンスの下でリリースすることを許諾した Tenshi 派生コードも含まれ、別途寛容なライセンスの例外は設けていません。出典および著作権に関する説明は [NOTICE](NOTICE) を参照してください。外部依存関係はそれぞれのライセンスを保持しており、詳細は[依存ライセンスの境界](THIRD_PARTY_LICENSES.md)を参照してください。公開例には、元プロジェクトの非公開履歴、データベース、鍵、ステッカー素材は含まれていません。

本リポジトリの Web コンソールは `https://rp-core.hisoutenshi.uk/` として運用される際、メインサイトの[利用規約](https://hisoutenshi.uk/terms-and-conditions/)、[プライバシーポリシー](https://hisoutenshi.uk/privacy-policy/)、[テキストコンテンツ条項](https://hisoutenshi.uk/terms-and-conditions/#content-license)も同時に適用されます。コードライセンスは AGPL-3.0-only のままであり（テキストの No Capture 制限の対象外）、一方、メインサイトのポリシーに基づくオリジナルの非コード Web テキストは All Rights Reserved + No Capture（ここでの NC は NonCommercial ではなく No Capture を指します）として提供されます。メインサイトのポリシーは、`hisoutenshi.uk` 配下の既存および将来のすべてのサブドメインと、ルートドメイン配下の既存および将来のすべてのフォルダー／パスを包括的に対象としており、新しいサブドメインやディレクトリは、一覧を個別に更新することなく自動的に対象へ含まれます。
