# 運用ガイド

初回導入から公開、監視、更新、復元までをまとめた運用者向け資料。通常の導入は [README](../README.md) から開始する。全環境変数の既定値は [`.env.example`](../.env.example) を参照。

## 1. GitHub公開と初回導入

辞書資産の公開権限を確認後、辞書キットを展開し、次の固定タグに登録します。コードのリリースと辞書のタグは別です。

配布用の v3.2 アーカイブとチェックサムを用意し、既存の v3.1.1 Release の初回比較用IMEデータを再利用します。

```sh
gh release download dictionary-2026-12-06-audited-v3-1-1 \
  --repo abshrimp/shiritori --pattern nicoime-baseline.tsv.gz --skip-existing
shasum -a 256 -c dictionary-2026-12-06-audited-v3-2.sqlite3.gz.sha256
echo '948621a4bb94fa31789dba27f50395a91174acb9e10bc524ff95c15602b7878c  nicoime-baseline.tsv.gz' | shasum -a 256 -c
gh release create dictionary-2026-12-06-audited-v3-2 \
  dictionary-2026-12-06-audited-v3-2.sqlite3.gz \
  dictionary-2026-12-06-audited-v3-2.sqlite3.gz.sha256 \
  nicoime-baseline.tsv.gz \
  --repo abshrimp/shiritori --title 'Audited dictionary v3.2' --latest=false
```

v3.2の配布時点の登録語数は262,526語（JMdict由来177,665語）です。v3.1.1から漢字を含む表記と読みの不一致748語を追加除外し、v3.1からの累計除外数は2,295語です。判断保留207語と正常な特殊読みは維持します。除外ID・使用キーは `retired_words` に記録し、既存の統合マッピングとIME比較基準を維持します。固定ハッシュは `deploy/dictionary-release.json` に記録済みです。旧Releaseは削除しないでください。`.env`、`data/`、運用上の秘密情報はリポジトリに含めません。

### 本体 v1.1.1 の公開

辞書 v3.2 のReleaseを先に公開し、関連PRを `main` にマージしてCIの成功を確認してから、対象のマージ済みコミットに本体タグ `v1.1.1` を付けます。辞書タグとは独立しています。

```sh
git switch main
git pull --ff-only
gh release create v1.1.1 --repo abshrimp/shiritori \
  --target "$(git rev-parse HEAD)" --title v1.1.1 \
  --generate-notes --notes-start-tag v1.1.0 --latest
```

本体タグのpushにより既存のRelease containerワークフローが実行されます。GitHub Releaseの公開だけでは本番サーバーは更新されません。

サーバー（既存ApacheやMinecraftは停止不要）:

```sh
sudo install -d -m 755 -o "$(id -u)" -g "$(id -g)" /opt/shiritori
git clone https://github.com/abshrimp/shiritori.git /opt/shiritori
cd /opt/shiritori
./tools/setup.sh
nano .env
```

固定Releaseから辞書と初回比較用IMEデータを取得します。オフライン時は `./tools/setup.sh --kit /path/to/kit` も使用できます。公開URL、Turnstileのキー、開始日時を指定します。例（開始日時は実際の未来日時へ変更）:

```dotenv
PUBLIC_ORIGIN=https://shirito.li
ALLOWED_HOSTS=shirito.li
TURNSTILE_HOSTNAME=shirito.li
TURNSTILE_SITE_KEY=
TURNSTILE_SECRET_KEY=
GAME_START_AT=2026-12-05T12:00:05+09:00
DEPLOYMENT_MODE=production
ALLOW_UNVERIFIED_VOTES=0
APP_CPUS=3.0
APP_MEMORY_LIMIT=4096m
UPDATE_MEMORY_LIMIT=2048m
MIN_FREE_MIB=4096
```

必要に応じて `sudo ./tools/pin-images.sh` を実行し、AMD64/ARM64双方を含むことが検証された不変digestの2行を `.env` に設定する。タグから取得したdigestはレビューし、CIで確認してから使う。未設定なら従来のタグを使用する。Dockerはローカル実行環境にないため、このスクリプトの実行結果は未検証。

```sh
sudo docker compose config --quiet
sudo docker compose up -d --build
sudo docker compose ps
```

Cloudflare Tunnelの接続先は `http://127.0.0.1:8000`。公開経路・WAF・キャッシュ設定は次節を参照。設定後は `python3 tools/doctor.py https://shirito.li` で公開ルート、認証、ヘルス、APIのキャッシュ、canonical、OGP、規約を確認する。これは管理画面の設定全体を監査するものではない。

## 2. Cloudflare設定

このファイルは設定手順であり、Cloudflare アカウントの設定変更を自動実行しない。実際のホスト名と契約プランに合わせる。

1. 名前付き Cloudflare Tunnel を作成する。ホスト上で cloudflared を起動し、公開ホスト名のオリジンを `http://127.0.0.1:8000` に設定する。Quick Tunnel は SSE をサポートしないため本番では使用しない。ローカル管理トンネルなら `deploy/cloudflared.example.yml` を参考にする。
   ARM64のUbuntuでは、[公式Releases](https://github.com/cloudflare/cloudflared/releases) の `cloudflared-linux-arm64.deb` を導入し、Cloudflare Zero Trustで発行された `sudo cloudflared service install <TOKEN>` を実行する。トークンは公開しない。
2. 公開 DNS、HTTPS、WAF/DDoS 保護を有効化。VPS のファイアウォールで不要な着信（IPv4・IPv6両方）を遮断する。Docker が公開するのはホストのループバック上の nginx だけ。アプリのポートは公開しない。別のコンテナや一般ユーザーにホストのループバック・Docker ソケットへのアクセスを許さない。
3. Turnstile の Managed ウィジェットを公開ホスト名に限定し、site key/secret key を `.env` に設定する。`connect` と `vote` の action をサーバーで区別して検証する。`ALLOW_UNVERIFIED_VOTES=0`、`SECURE_COOKIE=1` を確認する。
4. Cloudflare の Pseudo IPv4 による `CF-Connecting-IP` の上書きを無効化する。Compose の nginx は専用 Docker ブリッジのゲートウェイ `172.30.79.1/32` だけから訪問者 IP ヘッダーを信頼し、Python は nginx の `172.30.79.2/32` のみ信頼する。未信頼の送信元・欠落したヘッダーは拒否する。ホストのネットワーク構成によってゲートウェイが異なるなら、Compose と nginx をセットで変更して実測で確認する。ヘッダー信頼範囲を `0.0.0.0/0` やネットワーク全体に広げてはいけない。
5. Cache Rules: `/api/*` と `/healthz` は必ず Bypass cache。公開HTML `/`、`/privacy`、`/terms`、`/credits` と公開画像・robots.txt・sitemap.xml・manifest.json のみキャッシュ可能。オリジンの Cache-Control を尊重し、no-store の開発・ステージング HTML を強制キャッシュしない。SSEにバッファリング、HTML書き換え、強制キャッシュを適用しない。Rocket Loader 等の HTML/JS 改変機能を無効化。デプロイ後は HTML のキャッシュをパージする。

### WAF の設定例（実際のドメインに置換）

利用可能な式・ルール数・時間窓は Cloudflare のプランに依存する。下記は運営者がダッシュボードで確認して適用する例であり、現在のアカウントへ投入済みのルールではない。

- 許可ルートは `/`、`/privacy`、`/terms`、`/credits`、`/api/state`、`/api/admit`、`/api/events`、`/api/search`、`/api/vote`、`/api/history` と公開SEOリソース（下記の式）に限定する。`/healthz` は集約された正常/異常のみを公開し、`/api/health` は公開しない。
- 例: `http.host eq "shirito.li" and not (http.request.uri.path in {"/" "/privacy" "/terms" "/credits" "/healthz" "/api/state" "/api/admit" "/api/events" "/api/search" "/api/vote" "/api/history" "/favicon.ico" "/icon.webp" "/icon-48.png" "/icon-96.png" "/icon-192.png" "/icon-512.png" "/apple-touch-icon.png" "/ogp.png" "/ogp.webp" "/manifest.json" "/robots.txt" "/sitemap.xml"})` を Block。導入前に対象ホストの他サービスがないか確認する。
- 入口 `/` に対し、疑わしいトラフィックだけ Managed Challenge を検討する。Google Search Console URL検査やSNSのプレビューが公開HTML・画像を取得できるか確認する。公開リソースに一律のチャレンジを適用しない。GooglebotなどはCloudflareの検証済みBot判定を利用し、User-Agent文字列だけを根拠に認証を免除しない。APIの認証・投票制限は変更しない。SSE や JSON API に無条件で Challenge ページを返すとゲームが動かなくなるため、API レート超過には原則 Block/429 相当の扱いを選ぶ。
- API レート制限の対象例: `http.host eq "shirito.li" and starts_with(http.request.uri.path, "/api/")`。IPごとに計測し、まずアプリ側の上限より緩い設定で監視する。利用可能なら検索・履歴・接続認証・投票を個別ルールに分ける。CGNAT/大学Wi-Fiの正規利用者への誤検知を確認して調整する。
- 管理画面の MFA、最小権限の API トークン、Cloudflare/OS/nginx の更新、ログ監視、通知経路を整える。IP・Cookie・トークン等を外部ログへ無制限に出力しない。

### 公開時の受入確認

- 同一回線の異なる端末が独立して投票できること、同じブラウザまたは同じIP・端末情報の組み合わせで二重投票できないこと、異なるIPで独立して投票できること。
- 接続認証・投票認証とも正規の Turnstile で動作し、公開ホスト名・action 不一致は拒否されること。
- SSE の接続が数分以上維持され、00/30 秒に開票、05/35 秒に投票開始。再接続と認証期限切れも確認する。
- 公開URLでは `/api/health` が 404、`/healthz` と APIレスポンスが CDN キャッシュされないこと。オリジンの直接着信が外部から不可能であることをファイアウォールと公開ポート一覧で確認する。
- 一時的な過負荷で 429 が返ること。正規ユーザーの誤拒否率と復旧時間を監視する。本番公開ドメインに対する無断の負荷試験は行わない。

公式資料:
- https://developers.cloudflare.com/tunnel/
- https://developers.cloudflare.com/tunnel/get-started/
- https://developers.cloudflare.com/tunnel/get-started/quick-tunnels/
- https://developers.cloudflare.com/waf/rate-limiting-rules/
- https://developers.cloudflare.com/waf/rate-limiting-rules/parameters/
- https://developers.cloudflare.com/turnstile/get-started/server-side-validation/


## 3. 開始予約

新規のゲーム状態DBを使用し、`.env` に `GAME_START_AT=2026-12-05T12:00:05+09:00` のように設定してから起動する（日時は例。実際の公開日時に変更）。ISO 8601形式で秒は必ず `05` または `35`、タイムゾーン省略時はJST。空欄なら従来通り直近の固定サイクルで開始する。形式が無効な場合はアプリが起動しない。

開始前はDBに `waiting` を保存し、履歴を作らず、検索・投票・自動選択を受け付けない。公開ページには開始日時（日本時間）とカウントダウンを表示する。接続認証とSSEは開始前から使用し、開始時に状態を配信して画面を自動切替する。投票用Turnstileは投票受付開始後に生成する。受付可否はサーバーの時刻・状態で判定し、端末時刻では決めない。

待機中の日時変更は `.env` を修正し `docker compose up -d --force-recreate shiritori` を実行してCloudflareのHTMLキャッシュをパージする。空欄への変更だけでは保存された予約を取り消さない。開始後は予約設定を変更してもゲームを巻き戻さない。開始時刻を過ぎて初めて起動した場合は、その時点の固定サイクルから開始し、過去のラウンドを捏造しない。予定時刻での開始には事前のアプリ起動、時刻同期、正常なネットワークが必要。

## 4. 障害通知

```sh
sudo install -d -m 700 /etc/shiritori
sudo touch /etc/shiritori/monitor.env
sudo chmod 600 /etc/shiritori/monitor.env
sudo nano /etc/shiritori/monitor.env
```

```dotenv
MONITOR_DISCORD_WEBHOOK=https://discord.com/api/webhooks/...
MONITOR_PUBLIC_URL=https://shirito.li
```

WebhookはGitHubやログに公開しない。設定を終えたら:

```sh
sudo ./tools/install-timers.sh
sudo systemctl start shiritori-monitor-test.service
sudo systemctl start shiritori-monitor.service
sudo journalctl -u shiritori-monitor.service -n 30 --no-pager
```

標準60秒ごとにゲーム進行、公開URL、定期処理、CPU、メモリ、OOM Kill、ディスク使用率・急増、アプリ側HTTP 500、認証サービス・制限エラー、SSE急減と接続枠逼迫（既定85%、`MONITOR_SSE_THRESHOLD`）を確認する。起動・復旧・継続障害を日本語Discord Embedで通知する。CPUはサンプル間差分、メモリはMemAvailable、OOMはホスト累積カウンタを使用する。nginxが直接生成する5xxやコンテナ個別OOMの完全な計測ではない。異常が継続した場合の再通知は既定3600秒。計画更新中のローカル監視抑制は最大10分。設定は `.env.example` を参照し、監視間隔を変更した場合はタイマーを再インストールする。監視はリポジトリ所有者UIDで実行する。

GitHubのSettings → Secrets and variables → Actionsで、Variable `MONITOR_PUBLIC_URL=https://shirito.li` とSecret `MONITOR_DISCORD_WEBHOOK` を設定する。外部監視は15分間隔を目安に実行し、各失敗時に通知する。サーバー全体の停止にも対応するが、GitHubの実行遅延・停止やDiscord障害により通知されないことがある。外部監視は計画停止でも異常を通知する。外部の復旧・重複抑制は未実装（ホスト側の復旧通知は実装）。

## 5. バックアップ・復元

毎日04:00 JST以降、SQLiteオンラインバックアップと整合性確認を行う。自動バックアップのゲームDBはgzip圧縮し、展開後のSHA-256が圧縮前と一致してから元DBを削除。辞書は同一内容をハードリンクで共有する。既定は7世代、`BACKUP_KEEP_DAYS=0` は日数制限なし（正値で追加制限）。手動バックアップは非圧縮。更新前・初期化前・復元退避は原則3世代ずつ（`UPDATE_BACKUP_KEEP`、`RESTORE_BACKUP_KEEP`）。ロールバック対象と復元中の退避は保護する。整理は更新成功後、または手動 `python3 tools/retention.py`。バックアップには秘密鍵や投票情報が含まれるため、共有・改変しない。

外部保存: resticをホストに導入し、`/etc/shiritori/offsite.env`（root、0600）に `RESTIC_REPOSITORY`、`RESTIC_PASSWORD_FILE` とストレージ認証情報を保存、resticリポジトリを初期化する。その後 `sudo ./tools/install-timers.sh --offsite`。日次暗号化バックアップと保持管理、毎週の5%データ読み取り検査、失敗・未実施の通知を有効化する。完全な整合性検査と復元訓練は運営時に別途実施。外部バックアップサービスはDocker操作が必要なためroot権限で実行する。Docker操作権限を持つリポジトリ所有者は信頼された管理者であることが前提。外部保存の設定ファイル・パスワードをGitに含めない。

復元時は全コンテナと監視・外部バックアップタイマーを停止し、実行中の監視・外部バックアップ処理が終了したことを確認する。`python3 tools/restore.py data/backups/automatic/<世代>` は圧縮・非圧縮の双方を受け付ける。DB切替中に電源断した場合は `python3 tools/restore.py --recover`。ジャーナルを手動削除しない。復旧を確認してからタイマーを再開する。物理的な完全消去やハードウェア障害に対する完全な二ファイル原子性は保証しない。

### 外部バックアップの設定例（Cloudflare R2、任意）

非公開バケットを作成し、対象バケットだけに読み書きできるS3互換キーを発行する。保存量等によって料金が発生する場合がある。

```sh
sudo apt install -y restic
sudo install -d -m 700 /etc/shiritori
sudo sh -c 'umask 077; set -C; openssl rand -hex 32 > /etc/shiritori/restic-password'
sudo touch /etc/shiritori/offsite.env
sudo chmod 600 /etc/shiritori/offsite.env
sudo nano /etc/shiritori/offsite.env
```

パスワード生成は初回のみ。別の安全な場所に保管し、紛失しないこと。

```dotenv
RESTIC_REPOSITORY=s3:https://ACCOUNT_ID.r2.cloudflarestorage.com/shiritori-backups
RESTIC_PASSWORD_FILE=/etc/shiritori/restic-password
AWS_ACCESS_KEY_ID=
AWS_SECRET_ACCESS_KEY=
AWS_DEFAULT_REGION=auto
RESTIC_KEEP_DAILY=7
RESTIC_KEEP_WEEKLY=4
RESTIC_KEEP_MONTHLY=6
RESTIC_PRUNE=1
RESTIC_CHECK_WEEKDAY=7
```

```sh
sudo bash -c 'set -a; . /etc/shiritori/offsite.env; set +a; restic init'
sudo ./tools/install-timers.sh --offsite
sudo systemctl start shiritori-offsite.service
sudo journalctl -u shiritori-offsite.service -n 50 --no-pager
sudo bash -c 'set -a; . /etc/shiritori/offsite.env; set +a; restic snapshots'
```

`restic init` は初回のみ。既存リポジトリを再初期化しない。復元訓練は本番とは別の場所に展開して実施する。

### ローカルの復元手順

```sh
sudo systemctl stop shiritori-monitor.timer
# 外部バックアップを有効化している場合のみ:
sudo systemctl stop shiritori-offsite.timer
sudo docker compose stop
# 実際の世代を指定する（その後の履歴は失われる）
python3 tools/restore.py data/backups/automatic/実際の世代名
sudo docker compose up -d --wait --wait-timeout 120
sudo docker compose exec -T shiritori python tools/admin.py doctor
sudo systemctl start shiritori-monitor.timer
# 外部バックアップを有効化している場合のみ:
sudo systemctl start shiritori-offsite.timer
```


### JMdictの一般性に基づく自動選択

辞書更新ワーカー（`NICO_AUTO_UPDATE=1`）は頻度情報を持たない既存辞書を検出すると、EDRDG公式のJMdictから優先度タグを取得し、既存の単語ID・読み・表記と照合して重みテーブルを付加します。固定Release自体やゲームDBは変更しません。辞書コピーを検証後に `dictionary.sqlite3.pending` として配置し、ゲームがラウンド境界で有効化します。取得・照合に失敗した場合は元の辞書を維持して約1時間以降に再試行します。頻度情報の初回追加後もニコニコ辞書の日次更新で保持します。

- 辞書内の優先度区分は従来どおり（nf01〜05=100、nf06〜10=60、news1/ichi1/spec1/spec2/gai1=30、その他の有効な頻度タグ=10、タグなし=1）。抽選時は候補のある区分を 10,000 : 1,000 : 100 : 10 : 1 の重みで抽選し、その区分内の語を等確率で選択する。候補数の偏りにかかわらず、最上位の有効区分が90%以上の確率で選択される。既存の辞書DBの再生成は不要。
- 自動選択は現在の最低使用回数の有効候補内でJMdict優先。JMdictが枯渇するとニコニコ等の残りの候補から抽選し、全候補が枯渇した場合にのみ次の周回へ移行します。実投票・禁止語・しりとり条件は従来どおりです。
- 頻度情報追加前は従来のJMdict優先ランダム抽選になります。

ワーカーを無効にしている環境や手動更新時は、以下で同じ安全なステージングを実行できます。既に辞書更新がステージされている場合は、その反映を待ってから再実行してください。

```sh
sudo docker compose exec -T shiritori python -m app.priority_dictionary data/dictionary.sqlite3
```

取得済みの公式gzipファイルがコンテナ内にある場合は `--jmdict /path/to/JMdict_b.gz` を指定できます。自動選択の重み付けは一般性の近似であり、現在の会話頻度を直接測定するものではありません。

## 6. 更新・ロールバック

リポジトリ所有者で `./tools/update.sh`。別Git worktreeとComposeプロジェクトに新イメージを事前ビルドし、ビルド成功後に現在のラウンドの開票表示まで完了させ、投票情報を整理した時点で停止する（最大待機60秒）。停止後のDBスナップショットから復元できる。起動試験に失敗したら旧コードとDBへの復旧を試みる。公開再開後の失敗は新規票を失うため自動復元しない。更新成功時、次の05/35秒に再開する。運営者が事前に設定したメンテナンスは解除しない。明示的な `UPDATE_GRACEFUL=0` は従来型の即時停止を選ぶ。

中断時は `data/deployment-drain.json` と `data/last-deployment` を確認。DB・コードの組合せを確認したうえで、更新が作成した停止予約だけを `python3 tools/deployment.py release` で解除可能。手動ロールバックは `./tools/rollback.sh --confirm-data-loss`。更新後の投票は失われるので要注意。Git HEADはdetachされる。実Docker上での更新・復旧試験は未実施。

## 7. 管理CLI

`cd /opt/shiritori` で、起動後に次のコマンドを実行します。ネット上に管理APIを公開しません。

```sh
sudo docker compose exec -T shiritori python tools/admin.py status
sudo docker compose exec -T shiritori python tools/admin.py pause 'メンテナンス中です。'
sudo docker compose exec -T shiritori python tools/admin.py resume 2026-12-05T12:00:05+09:00
sudo docker compose exec -T shiritori python tools/admin.py announce '運営からのお知らせ'
sudo docker compose exec -T shiritori python tools/admin.py announce ''
sudo docker compose exec -T shiritori python tools/admin.py find-word 'しりとり'
sudo docker compose exec -T shiritori python tools/admin.py block '実際の辞書ID'
sudo docker compose exec -T shiritori python tools/admin.py unblock '実際の辞書ID'
sudo docker compose exec -T shiritori python tools/admin.py audit
sudo docker compose exec -T shiritori python tools/admin.py export round_results data/results.jsonl
```

`announce` に設定した本文（最大300文字）は、次回のページ読み込みで最初のゲーム状態取得後に「お知らせ」モーダルとして表示します。閉じた後は同じページのラウンド更新や再接続で再表示せず、ページを再読み込みすると再び表示します。空文字または空白のみなら表示しません。本文は改行を保持したプレーンテキストです。メンテナンス中は従来の専用画面に表示します。変更・解除にアプリの再起動やHTMLキャッシュのパージは不要です。既に読み込み済みのページには新しいモーダルを割り込ませません。

停止要求後は新規投票・検索を拒否し、受理済みの有効票は予定時刻に集計します。無投票時は自動選択せず、次の受付開始で停止状態に入ります。再開日時は未来の05秒または35秒です。開始予約より早くは開始しません。再開後もお知らせは明示的に消すまで残ります。単語除外はID単位で検索、投票、自動選択、開票に適用されます。既に投票済みの除外語も集計から外れます。解除は明示的に行います。表記・読み単位の除外にも対応。操作ログは365日・最大1万件を保持します。

履歴の非表示・集計内の単語非表示、辞書ロールバックは **全サービス停止後** に実行します。履歴の非表示は公開履歴の文字を置き換え、索引を再構築します。現在進行中のラウンドは次のラウンドまで拒否します。`redact-history` は公開履歴のみ、`purge` は集計内の単語・読み・IDも置き換えます（数値集計は維持）。過去のバックアップや物理媒体の完全消去ではありません。

```sh
sudo docker compose stop
python3 tools/admin.py redact-history 123
# 集計内容も非表示にする場合は上の代わりに:
# python3 tools/admin.py purge 123 --confirm ROUND-123
python3 tools/admin.py rollback-dictionary
sudo docker compose up -d
```

`refresh-dictionary` はニコニコIMEの差分収集をその場で実行します。日次ワーカーが自動判定と反映を行います。ロールバックは前版を次のラウンド境界に適用するためのステージングです。

### 手動辞書（単語の追加・削除）

```sh
sudo docker compose exec -T shiritori python tools/admin.py add-word '単語' 'たんご'
sudo docker compose exec -T shiritori python tools/admin.py remove-word '単語' 'たんご'
sudo docker compose exec -T shiritori python tools/admin.py custom-words
sudo docker compose exec -T shiritori python tools/admin.py audit
```

追加・削除は辞書のコピーを検証してステージングし、個別票の消去後のラウンド境界で反映します。サービス停止は不要です。別の辞書更新が保留中の場合は先に反映させ、再実行してください。読みは正規化され、末尾が「ん」の語、空の表記、既存の表記・読みやJMdict別表記との重複は拒否します。

手動登録は辞書内の専用テーブルに保存し、日次更新・一般度更新・Release再取得・同一世代の辞書ロールバックでも維持します。通常の辞書・状態DBのペアバックアップにも含まれます。手動語には安定したIDを割り当てるため、削除後に同じ表記と読みを再追加しても使用回数は保持されます。

`custom-words` は現在の登録一覧と、保留辞書がある場合はその登録一覧を表示します。各項目の `active: false` は、後から配布辞書に同一の表記・読み（または対応する別表記）が収録されたため、手動登録を保持しつつ候補の重複を防いでいる状態です。配布辞書のIDと手動IDの使用回数は別管理です。手動語はJMdictの一般度優先対象ではありません。JMdict候補がない場合の自動採用対象にはなります。

`remove-word` は手動登録のみを取り消す操作です。配布辞書に含まれる単語を除外する場合は従来の `block` / `block-word` / `block-reading` を使用してください。変更履歴は `audit` に表示されます。過去の採用履歴は変更しません。過去のバックアップを復元した場合は、その時点の登録内容に戻ります。

### 固定GitHub Releaseから辞書を再取得（無停止）

この機能を含むバージョンを稼働させた状態で、ネットワーク接続可能な辞書更新コンテナから実行します。

```sh
sudo docker compose exec -T dictionary-updater python tools/admin.py reload-dictionary
```

固定マニフェストのサイズ・SHA-256・SQLite整合性を検証し、移行情報を準備して `dictionary.sqlite3.pending` に配置します。コマンドの成功はステージング完了を示し、稼働辞書の切替完了ではありません。ゲームは投票受付を終了し個別票を削除した後のラウンド境界で差し替え、使用回数・除外設定を移行します。履歴・集計は書き換えません。辞書と状態DBの世代番号が一致するまで検索を拒否し、プロセス異常終了時は起動時に未完了の移行を再開します。バックアップ処理中は次の境界へ延期されます。

保留中の辞書がある場合は先に反映させてください。停止中・開始待ちの場合は次回受付の境界まで保留されます。監査済みReleaseに同梱の一般度とIMEの自動採用結果を保持します。適用を確認するにはログの `Dictionary update activated at round boundary` と `find-word` を参照してください。

### 監査済みDBから実行用辞書を作成

ゲームでは、表記統合・読み訂正・補足付き表示・一般度を反映した実行用SQLiteを使用します。ビルド時に旧辞書のIDと使用済みキーを照合し、同じ語には既存IDを引き継ぎ、統合した語は既存の移行表で対応させます。候補から外した統合先のIDは `retired_words` に保持します。

リポジトリのルートから、未使用のタグと出力ディレクトリを指定してください。元辞書アーカイブは固定マニフェストで検証します。別の元辞書を使う場合は `--base-manifest` も指定してください。

```sh
python3 -m tools.build_audited_dictionary \
  ../dictionary-2026-12-05-quality.sqlite3.gz \
  ../shiritori-display-resolved.db ../shiritori-display-audit-resolved.csv \
  ../nicopedia_2024/header ../nicoime/nicoime_msime.txt ../shiritori-audited-v3 \
  --tag dictionary-YYYY-MM-DD-audited-next
```

### 監査済み辞書キットの導入

新規サーバーは第1節の `./tools/setup.sh` を使用します。既設サーバーでは、マージ済みの新しいコードとコンテナに更新した後、固定Releaseから辞書を取得して移行します。コマンドは `.env` の `APP_UID` に対応する運用ユーザーで実行します。

```sh
cd /opt/shiritori
./tools/update.sh
./tools/setup.sh --stage-existing
sudo docker compose logs --since 10m shiritori
sudo docker compose exec -T shiritori python tools/admin.py find-word でんじは
```

辞書マニフェスト・文書・テストだけの更新で、稼働中のコンテナが現行の辞書移行機構に対応済みの場合は、`./tools/update.sh` の代わりに `git pull --ff-only` を実行できます。事前に運用ユーザーで `python3 tools/backup.py` を実行してください。

`--stage-existing` は稼働データを残し、新しい辞書を次のラウンド境界で適用します。`find-word` に `電磁波` と `でんじは（ポケモン）` が表示されれば切替済みです。キットのマニフェストでファイルを検証し、初回比較の基準を `data/` に配置します。収集済みの審査DBがある場合は、その比較履歴を引き継ぎます。`.env` の `NICO_AUTO_UPDATE` は定期収集を使う場合に `1` にします。

既定の取得先は `deploy/dictionary-release.json` に固定済みです。オフライン移行は `./tools/setup.sh --kit /path/to/kit --stage-existing` を使用します。旧辞書が稼働している間は日次IMEワーカーは待機し、監査済み辞書の適用後に開始します。

事前に通常のペアバックアップを取ることを推奨します。Release世代をまたぐ辞書単体のロールバックは不可です。必要なら移行前の辞書・状態DBのペアを停止状態で復元してください（移行後のゲーム進行は失われます）。辞書や状態DBを手動上書きしないでください。

```sh
sudo docker compose exec -T shiritori python tools/admin.py block-word '対象の単語'
sudo docker compose exec -T shiritori python tools/admin.py block-reading 'たいしょうのよみ'
sudo docker compose exec -T shiritori python tools/admin.py unblock-word '対象の単語'
sudo docker compose exec -T shiritori python tools/admin.py unblock-reading 'たいしょうのよみ'
sudo docker compose exec -T shiritori python tools/admin.py doctor
python3 tools/admin.py storage
sudo docker compose exec -T shiritori python tools/admin.py export round_candidates data/candidates.jsonl
sudo docker compose exec -T shiritori python tools/backup.py
```

ゲーム初期化は全コンテナを停止してから `python3 tools/admin.py reset --confirm RESET-GAME`。初期化前バックアップは作成されるが、履歴は失われる。初期化後は開始予約の設定も確認する。

投票識別鍵をローテーションする場合は `pause` で停止し、開票と個別票の削除が完了してから全コンテナを停止、バックアップを取得して `python3 tools/admin.py rotate-key --confirm ROTATE-KEY`。既存Cookieと接続認証を無効化するため開始後の無断実行は避ける。再起動後に `resume` で次回受付を予約する。旧バックアップには旧鍵が残る。

## 8. ゲーム仕様と処理制限

- 毎分00.000秒・30.000秒に開票、05.000秒・35.000秒に投票開始（25秒受付・5秒開票）。履歴には予定開票時刻をJSTで表示し、遅延を蓄積させない。
- 1ブラウザ、および同一IP・端末情報の組み合わせにつき1ラウンド1票、変更不可。IPv6は既定で/64単位。端末情報は接続認証時の7項目（言語、タイムゾーン、プラットフォーム、画面幅・高さ、画素比、最大タッチ点数）を正規化しHMACで照合する。画面幅・高さの順序を統一し画素比は小数1桁に丸める。端末情報の原値は永続保存しない。署名Cookie、ラウンド単位の組み合わせHMAC、SQLite一意制約、Turnstileで制限する。旧方式のラウンド内の投票は次回受付まで従来のIP制限も維持する。端末情報は偽装可能であり、同型端末の衝突もあり得る。IP単位の通信量・同時接続制限は維持する。
- 単独最多を採用。同票は均等抽選。正常な無投票時はJMdictを優先して自動選択。JMdictの有効候補がなければニコニコ大百科辞書から選ぶ。認証サービスの通信障害・受付容量の不足・ディスク不足を検知した無投票ラウンドは自動選択せず再募集する。既に受理済みの票は集計する。
- 受付停止中に失われたラウンドを作り直さない。本番再起動時、既に締切を過ぎた保存済み受付に票があれば予定時刻で集計し、なければ自動採用しない。未検知の外部障害まで識別できる保証はない。
- 完全一致の全候補、または前方一致が1件だけのときに表示。使用済みはグレーアウト。使用可能語の枯渇後のみ再使用し、文字ごとの2周目以降を表示。末尾の長音を無視、小書き文字を通常文字に変換。ゐ→い、ゑ→え、づ→ず、ぢ→じ、を→おの読み替えは元の文字も許容。
- ニコニコ大百科由来の履歴語は該当記事、JMdictのみの語はGoogle検索へリンク。長い単語・同音異義語の意味補足・異表記統合は既存辞書の整理を維持。
- 参加人数は認証済み接続と認証済み状態APIの直近15秒のIP・端末情報の組み合わせのユニーク数。同一回線でも端末情報が異なれば別々に集計する。人数の変化は最短5秒間隔で配信し、変化がない場合も最大10秒間隔で時刻同期する（ラウンド遷移・投票通知は即時）。IP・端末情報は人物の一意識別ではない。

### 多層防御

### Cloudflare → nginx → ゲームサーバー

- Cloudflare: オリジン隔離、WAF/DDoS保護、CDN、レート制限。設定は管理画面で別途行う。公開ドメインのAPIはキャッシュしない。
- nginx: 許可ルート・HTTPメソッドの限定、ボディ8KiB、ヘッダー/ボディタイムアウト、接続数・IP別/用途別レート制限、低速クライアント対策、SSEのバッファリング無効化。公開 `/api/health` は拒否。Pythonへの直接公開ポートはなし。
- アプリ: Host/Origin/入力型・長さ/Content-Encoding/Upgradeの検証、SQLパラメーター化、CSPハッシュ、HSTS、HttpOnly/Secure/SameSite Cookie。開発用HTTPテスト実装は本番の起動経路から除外。

### 認証と受付枠

- 本番の初回接続ではTurnstileの `connect` action を検証し、Cookie・IPグループ・端末情報のHMAC・有効期限に結び付けた30分のHMAC署名付き接続許可を発行。旧形式の接続許可は更新後に再認証が必要。未認証のSSE・辞書検索・履歴・投票は拒否。SSE寿命は接続許可の期限内かつ最大約15分（既定、ランダム化）。ブラウザが再接続し、必要なら再認証する。
- 投票ごとに別の `vote` action を検証。接続認証とは独立のHTTPクライアント・同時実行枠を持つ。トークンの成功・ホスト名・actionを検証。再利用は拒否し、通信障害時に認証を省略しない。
- 未認証/認証済みでIPレート制限の状態管理テーブルを分割。個別IP制限・リクエスト形状・期限・重複判定を先に行う。認証済み状態APIの全体枠と未認証の状態API枠を分離。投票・接続認証・検索・履歴は個別の受付枠を持つ。
- IP単位の継続レートは、全API合計10回/秒、検索3回/秒、履歴0.5回/秒、認証済み状態取得2回/秒、未認証状態取得1回/秒、SSE接続・投票各0.5回/秒、接続認証0.1回/秒。従来のバースト許容量・全体の受付上限は維持する。未認証枠と認証済み枠は独立する。
- 認証済みセッション単位でも検索30回/受付ラウンド（サーバー側の attempt）、履歴20回/直近60秒、状態取得60回/直近60秒に制限する。署名済みsidを使うため同じsidで接続認証を更新しても回数はリセットされない。キャッシュに当たるリクエストも計数する。投票は既存の1回/ラウンドを維持する。超過時はHTTP 429。
- セッション制限はメモリ内で保持し、120秒を超えて未アクセスの項目を順次破棄する。管理項目数を `RATE_BUCKET_LIMIT` 以下に制限し、満杯の場合は新規枠を拒否する。IP・全体の既存制限に追加適用し、共有回線ではIP制限も引き続き効く。プロセス再起動でレート制限のカウンターは初期化される。Cloudflareの設定は別途必要。
- SSEは全体/IPグループ/ブラウザ別の接続上限、最新フレームのみ保持、送信タイムアウト、ランダムな接続寿命。IPv6のSSE同時接続・再接続制限は投票設定に関わらず/64単位。接続枠が満杯でも認証済み状態API用の別枠（既定1000 IP・端末情報グループ）を確保し、通常HTTPの受付制限は維持する。未認証の接続では参加人数を増やさない。
- `/api/events?v=2` は初回・再接続で完全な `state`、以降は直前に送信完了した状態を基準とする `delta` を配信する。変更されたフィールドと履歴の追加分だけを送信し、差分が大きい場合は完全な状態に戻す。送信待ちの状態が上書きされても復元可能。旧クライアント（`v=2` なし）には従来の完全な状態を配信する。HTTP状態API・投票API・認証は変更しない。
- `data/health/game.json` 等の既存ヘルススナップショット内の `counters` に `sse_payload_bytes`（SSE本文累計）、`sse_state_bytes`（状態配信本文累計）、`sse_full_state_bytes`（全て完全状態だった場合の本文累計）を記録する。プロセス再起動でリセット。HTTP/TLS/Cloudflare Tunnelのオーバーヘッドや検索等は含まない。
- 大量の認証済み分散IPを持つ相手、VPN/プロキシ、物理的な回線飽和には完全な保証はない。レート制限の共有部分を完全に消せるわけではなく、外部防御と調整が必要。

### 処理分離と縮退運転

辞書検索は独立した読み取り専用SQLite接続とスレッドプール（既定4）で行い、ゲームの書き込みロックやスケジューラーを待たせない。履歴は別の読み取りプール。検索はラウンド単位で同一処理を共有し、最大4096件キャッシュ。期限・ラウンドが変わった応答は破棄する。ゲームの書き込みは1つだけで、開票スケジューラーを待機中の投票より優先する（実行中のSQLiteトランザクションは中断しない）。

| 状態 | 動作 |
|---|---|
| 通常 | 全機能、人数変更時約1秒単位 |
| 接続・読み取りが混雑 | 人数更新を約5秒間隔へ |
| 認証・検索キューが高負荷 | 履歴の新規処理・新規SSE・新規接続認証を抑制。認証負荷が高い場合は検索キャッシュ未生成分も抑制 |
| スケジューラー異常・ディスク不足 | 新規投票、重い検索等を拒否し、整合性を優先。ヘルスチェック異常 |

拒否は429/503等で返す。ブラウザは再接続を指数バックオフし、フォールバックも間隔を広げる。スケジューラーは90秒以上停止し、ディスク容量が正常な場合、本番では監視スレッドがプロセスを終了し、監督プロセス（Compose restart policy等）による再起動を促す。単一ホスト障害時の無停止稼働は未対応。

### 履歴の長期運用

FTS5に1〜3文字のn-gram索引を設け、候補は実文字列で部分一致を再検証する。カーソル方式で100件ずつ取得し、深いOFFSETや全件集計を避ける。ラウンド番号は主キーで検索する。検索結果の総件数は長期履歴で毎回計算せず、取得済み件数と続きの有無を表示する。無条件の全件数は保存済みカウンターから取得。1回に検査する候補数とSQLite処理時間を制限する。旧版DBは起動時に索引を構築するため、大きなDBでは停止時間・ディスク余裕が必要。更新前にバックアップする。

### 辞書の定期更新

辞書更新コンテナは毎日05:00 JST以降にMS-IME版を取得し、前回取得した未審査の表記・読みの組と比較します。初回は辞書作成時の基準ファイルと比較します。初めて見つかった組だけを追加審査に入れます。過去に除外された組や却下済みの組が再出現しても再登録しません。表記・読みの変更は旧ペアの消失と新ペアの追加として記録します。消失は審査上の情報になり、候補の除外は `block` などで判断します。

```sh
sudo docker compose exec -T dictionary-updater python tools/admin.py refresh-dictionary
sudo docker compose exec -T dictionary-updater python tools/admin.py nicoime-review
```

日次ワーカーが表記・読みの妥当性、単独漢字、次の文字に続けられるか、既存語・正規化した別表記・統合済みIDとの重複を自動判定します。さらに、新規ペアがJMdictの名詞または固有名詞の語義と表記・読みの制約まで一致する場合のみ採用します。裏付けのないIME独自の新語は安全側に倒して却下します。照合元の取得・解析に失敗した場合は判定せず自動再試行します。通過語は次のラウンド境界で有効になります。判定結果と理由は `nicoime-review --decision approved` または `--decision rejected` で確認できます。審査DB `data/nicoime-review.sqlite3` は辞書を差し替えても維持され、通常のバックアップに含まれます。審査DBを含むバックアップから復元すると、審査もバックアップ時点に戻ります。取得失敗時は5分ごとに再試行します。`NICO_AUTO_UPDATE=0` で定期収集を停止できます。

### 設定の初期値

`.env.example` に全設定を記載。値は安全弁であって性能保証ではない。

| 項目 | 既定値 |
|---|---:|
| SSE接続 / IP / ブラウザ | 10000 / 8 / 2 |
| 状態APIフォールバックIPグループ | 1000 |
| SSE接続寿命（上限） | 900秒 |
| 通常HTTP / 投票 / 接続認証 同時受付 | 512 / 256 / 64 |
| 投票Turnstile同時処理 | 128 |
| 検索ワーカー / 待ち行列 | 4 / 64 |
| 履歴ワーカー / 待ち行列 | 2 / 8 |
| 検索 / 投票 / 履歴 API 全体 | 1000 / 500 / 20 rps |
| 接続認証 / SSE新規 / 状態API 全体 | 80 / 200 / 1000 rps |
| ディスク最低空き | 256 MiB |
| 自動バックアップ保存数 | 7 |

既存の `.env` は自動変更されない。必要に応じて `MAX_STREAMS_PER_IP=8`、`MAX_STREAMS_PER_CLIENT=2`、`SSE_CONNECT_RPS=200`、`SSE_CONNECT_BURST=400` を設定する。共有回線の正規利用者が多い場合はIP上限を調整する。

同時1万人の初回認証を瞬時に処理する設定ではない。実際のユーザー流入とTurnstile応答速度を測定し、適切に上限を調整する。接続数の上限を増やすだけでは処理能力は上がらない。

## 9. 保存データ

### 保存先と仕様

`data/state.sqlite3` に既存の `history` に加えて `round_results`（受付・開票試行単位）、`round_candidates`（候補単位）を作成します。既存DBには起動時にテーブルを追加します。過去に消去した投票集計は復元・推測しません。従来の採用履歴は変更しません。

- `attempt` は受付試行ID、`round` はゲーム上のラウンド番号です。スキップ後に同一ラウンドが続く場合も混同しません。開票の保存は採用履歴・状態の更新と同一のSQLiteトランザクションで行います。
- `opened_at` は予定開票時刻（Unixミリ秒）、`recorded_at` は集計開始時の実時刻です。`letter` は受付文字、`winner_id` は採用語ID（未採用はNULL）です。
- `status` は `voted`（投票による採用）、`automatic`（無投票の自動採用）、`skipped_impaired`（障害等で自動採用を見送った）、`skipped_no_candidate`（採用可能な候補なし）です。`impaired` は受付中の障害判定を示し、有効票が残っている場合は通常の開票を保存します。
- `total_votes` は有効総投票数、`candidate_count` は有効票を得た候補の種類数、`top_tie_count` は最高得票の候補数（無投票は0、2以上なら同票抽選）です。
- `participants` は既存UIの開票結果と同じ参加人数（観測値と有効総票数の最大値）、`observed_participants` は集計時点の実際の接続グループ集計値（再起動時に過去の観測値を取得できない場合はNULL）です。厳密な実人数・ユニーク利用者数ではありません。
- `missed_slots_before` は直前に保存した開票との間で処理されなかった30秒枠の数です。初回記録以前や停止中の状態は推測せず、次回の保存まで欠落数は確定しません。非固定スケジュールでは0です。DB書き込み自体が失敗した場合はロールバックして既存の再試行・障害ログに委ねます。
- `round_candidates` には得票した全候補の確定順位（同票内の抽選順も含む）、単語ID、表記、読み、得票数を保存します。自動採用時は1行・0票、スキップ時は0行です。辞書更新後も当時の表記・読みは残ります。
- どちらの集計テーブルにもブラウザ識別子、IP、IP・端末情報の照合用ハッシュ、認証トークン、検索語句をコピーしません。個別投票の削除タイミングとバックアップ保持設定は従来どおりです。DB全体には一時的な識別情報と秘密鍵が含まれるので公開禁止です。
- 集計の自動削除・保持期限は設けません。ゲームUIと公開APIは変更していません。集計を公開する場合は必要な範囲の抽出とプライバシーへの配慮を行ってください。

### 運営者向けSQL例

サーバー上のリポジトリで、SQLite CLIを使用する場合は `sqlite3 -readonly data/state.sqlite3` で接続します。集計は負荷の少ない時間帯に行うか、バックアップのコピーを使ってください。

```sql
-- 日別総投票数（JST）と集計済み受付回数
SELECT date(opened_at / 1000, 'unixepoch', '+9 hours') AS day,
       count(*) AS attempts, sum(total_votes) AS votes,
       max(participants) AS peak_participants
FROM round_results GROUP BY day ORDER BY day;

-- 歴代得票上位（自動採用を除く）
SELECT r.round, r.opened_at, c.word, c.reading, c.votes
FROM round_candidates c JOIN round_results r USING(attempt)
WHERE c.votes > 0 ORDER BY c.votes DESC, r.opened_at LIMIT 20;

-- 任意の開票試行の全候補（123を対象attemptに変更）
SELECT rank, word, reading, votes FROM round_candidates
WHERE attempt = 123 ORDER BY rank;

-- スキップ・障害・欠落枠
SELECT attempt, round, opened_at, status, impaired, missed_slots_before
FROM round_results
WHERE status LIKE 'skipped_%' OR impaired = 1 OR missed_slots_before > 0
ORDER BY opened_at DESC LIMIT 100;
```

### 容量管理

30秒ごとに365日稼働すると年間1,051,200回。集計テーブルは無期限に増えるため、`python3 tools/admin.py storage` で容量を確認する。ローカルバックアップは圧縮・辞書重複排除を行うが、履歴、索引、WAL、一時領域、バックアップ世代分の空きが必要。容量不足時に古い集計は自動削除されない。


## 10. SEO・アクセス解析・規約

`.env` の `PUBLIC_ORIGIN=https://shirito.li` のような公開オリジン（パスなし）を設定する。例は変更可能であり、DNSやTunnelの設定を自動変更するものではない。`TURNSTILE_HOSTNAME` と `ALLOWED_HOSTS` は空欄なら公開オリジンのホスト名から決定される。本番Turnstileの許可ホスト名もCloudflareで一致させる。`PUBLIC_ORIGIN` はcanonical・OGP・JSON-LD・サイトマップ・X共有とCSRF検証に共通利用される。リクエストのHostやForwardedからSEO URLを生成しない。設定変更後は `docker compose up -d --force-recreate shiritori`（新規コード導入時は `docker compose up -d --build`）とCloudflareキャッシュのパージを行う。

- `SEO_INDEXABLE=auto`（既定）: 本番HTTPSのみインデックス可能。`0` はステージング用noindex、`1` は本番HTTPS必須。robots.txtで公開ページを遮断せずnoindexを読み取れるようにする。ステージングは別途アクセス制限を推奨。
- `GOOGLE_SITE_VERIFICATION`: Search ConsoleのHTMLメタタグ方式の確認コード（contentの値のみ、任意）。DNS方式でも確認可能。
- `/robots.txt`、`/sitemap.xml`、`/manifest.json`、`/favicon.ico`、`/icon-48.png`、`/icon-96.png`、`/icon-192.png`、`/icon-512.png`、`/icon.webp`、`/apple-touch-icon.png`、`/ogp.png`、`/ogp.webp` を認証不要の固定ルートで提供。IP偽装防止・レート制限は維持。
- 正式な提供画像を利用し、OGPはSNS互換性を考慮してPNGも生成。通常アイコンは透過、Apple Touch IconはiOS用に不透明化。Manifestはアイコンとホーム画面の表示情報であり、オフラインゲームを提供するものではない。
- 初期HTMLに日本語title・description、H1、説明文、WebSite/WebApplicationのJSON-LD、絶対URLのOGP/Xカード、canonicalを生成。初回表示に架空のゲーム状態を出さない。実行時APIはno-store/noindex、サイトマップにはホームおよび規約・プライバシー・出典ページを掲載。存在しないURLは404。
- 画像は起動時に読み込み、ETag/HEAD/キャッシュに対応。HTMLは従来同様に起動時圧縮・CSPハッシュ生成。

公開後は [Search Console](https://search.google.com/search-console/) でドメインを確認し、`/sitemap.xml` を送信。URL検査でホーム・canonical・インデックス可否を確認する。SNSから `/ogp.png` が200で取得できること、ファビコンがクロール可能なことも確認する。CloudflareのWAFルート許可リストは本ガイドのCloudflare設定を参照。旧ドメインを移行する場合はCloudflareで恒久リダイレクト（301/308）を設定し、キャッシュも消去する。順位・インデックス登録・検索結果のタイトルやアイコン選択は検索エンジンが決めるため保証しない。

### Google Analytics 4（任意）

Google Analytics（https://analytics.google.com/）でGA4プロパティとウェブデータストリームを作り、測定ID（`G-...`）を取得する。`.env` に次を追加し、Composeを再起動する。

```dotenv
GA_MEASUREMENT_ID=G-XXXXXXXXXX
```

```sh
docker compose up -d --build
```

直接起動の場合は `GA_MEASUREMENT_ID=G-XXXXXXXXXX python -m app` のように環境変数を渡す。空欄ならタグ、解析設定UI、追加のCSP許可先は無効。測定IDは公開情報であり、APIシークレットやGoogleアカウントの認証情報は不要。無効な形式は起動時に拒否する。

- 解析は初期状態で有効（オプトアウト方式）。フッターの通知は表示しない。プライバシーポリシー内で有効・無効を切り替えられ、既存の拒否設定も引き継ぐ。選択は端末のlocalStorageに保存し、拒否済みならGAタグを読み込まない。設定を読み出せない場合は無効とする。事前同意が必要な地域への公開にあたっては別途適切な同意管理を導入するか、計測を無効化すること。
- `page_view` はページの初回表示（計測有効時）、`word_search` は検索APIの有効な応答、`vote_success` は投票APIの成功を計測する。ラウンド切り替え・SSEのtickはページビューにしない。イベントに検索語、投票語、ゲームのCookie識別子、IPを付けない。Googleへの通信自体には接続元IP等が伴う。
- 広告関連の同意は拒否、Googleシグナルと広告パーソナライズはタグ設定で無効。GA管理画面でもGoogleシグナル・広告連携・ユーザー提供データ収集を無効にする。拡張計測機能は無効にすることを推奨（外部リンクURL、入力フォーム、検索語などを意図せず収集しないため）。公開前にプライバシーポリシーと対象地域の同意要件を確認する。
- HTMLは従来どおり起動時にCSPハッシュ生成とgzip/Brotli圧縮を行う。AnalyticsはブラウザからGoogleへ直接送信され、ゲームAPIやDBに追加リクエストを発生させない。Cloudflareで `/` をキャッシュしている場合は設定変更後に当該URLをパージする。
- 実測定IDを設定して、GA4のリアルタイムレポートで確認する。広告ブロッカーや同意拒否による未計測があるため、GAの人数とゲーム内の接続IP数は一致しない。

### ライセンス・プライバシー

JMdictはEDRDGの辞書データ（CC BY-SA 4.0、https://www.edrdg.org/edrdg/licence.html ）。ニコニコ大百科IME辞書の利用・再配布条件は公開前に確認すること。GitHubへ辞書DB、監査済み辞書入りHTML、`.env`、秘密情報、ゲームDB、バックアップをコミットしない。オリジナルコードと技術文書はMIT License（対象外はREADMEを参照）。正式公開用の規約・ポリシーは `/terms`、`/privacy`、出典は `/credits`（プライバシーポリシーからリンク）。本文は `static/legal/` で一元管理し、フッターのモーダルと独立ページで共有する。運営者は公開前に連絡先、実際のCloudflare/GA4ログ・保持設定、辞書の公開利用許諾を確認する。適用日は本版の公開日（`LEGAL_EFFECTIVE_DATE=YYYY-MM-DD` で明示可能）。

## 11. CI/CD・公開前の検証

GitHub Actionsの外部Action直接参照は検証可能なコミットSHAに固定。Dependabotを設定。テスト・AMD64/ARM64 Compose・ブラウザCIが成功した場合のみ `v*` タグに対してGHCRへ両アーキテクチャのイメージをビルドし、SBOMとprovenanceを添付して統合タグを公開する。GitHub上での初回実行は未確認。`requirements.lock` はPython 3.12向けのバージョン制約（直接・既知の間接依存）で、配布指定の実環境で未解決の依存・互換性がないことをCIで確認する必要がある。ハッシュ付き完全ロックはCI生成物をレビューしてコミットする。CIツール自体およびAction内部の依存・ベースイメージの完全な不変固定は未完了。Digestは上記の検証スクリプトから取得する。

公開前に配布指定のPython 3.12・依存ライブラリでテストを実行する。実Docker・ARM64・systemd、GitHub Actions、Cloudflare/Turnstile、Discord、restic外部リポジトリ、ブラウザ実機、長期負荷は未検証。ローカルでの旧依存による自動テストや認証無効の負荷試験は本番の収容能力を保証しない。

```sh
python -m unittest discover -s tests -v
python tools/hardening_load.py 5000
python tools/stream_scale.py 10000
python tools/vote_burst.py 1000
python tools/archive_load.py 1000000
```

負荷試験は使い捨て状態DB・ループバックの隔離環境で実施し、公開サーバーには実行しない。CIはGitHub Actionsで確認する。実機の投票・開票、再接続、モバイル表示、同一IP・端末情報の重複拒否、待機画面、通知と復元を確認してから公開する。
