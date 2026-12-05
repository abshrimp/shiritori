<div align="center">
  <img src="static/icon-192.png" width="96" alt="全人類しりとりのアイコン">
  <h1>全人類しりとり</h1>
  <p>みんなで、ひとつのしりとり。</p>
  <p><a href="https://shirito.li/">shirito.li</a> · <a href="docs/OPERATIONS.md">運用ガイド</a> · <a href="SECURITY.md">セキュリティ</a> · <a href="LICENSE">MIT License</a></p>
  <img src="static/ogp.png" width="600" alt="全人類しりとり">
</div>

## 概要

全人類で、ひとつのしりとりをつなごう。30秒ごとにみんなの投票で次の言葉が決まる、24時間開催のオンラインしりとりゲームです。登録不要・無料で参加できます。

- 毎分05秒・35秒に受付開始、00秒・30秒に開票。1ラウンド30秒。
- 1ブラウザおよび同一IP・端末情報の組み合わせにつき1ラウンド1票。投票後の変更は不可。
- 同票の場合は抽選。正常な無投票時は現在の周回で使えるJMdict語を一般性の高い区分を強く優先する重み付き抽選を行い、枯渇時はニコニコ大百科等の残りの語から抽選。全候補が枯渇した場合のみ次の周回に進む。
- ニコニコ大百科IME辞書・JMdictを利用した単語検索と、過去の採用履歴の閲覧。
- リアルタイム同期、開始日時の予約、開始前の待機画面。
- 参加人数・開票表示から自分の投票統計を閲覧。ブラウザ内に保存し、開票を確認できなかった投票は結果未確認として区別。

## セルフホスト

Linux、Docker Engine / Compose、Cloudflareの名前付きTunnelとTurnstileが必要です。Python 3.12・aiohttp・SQLiteで動作し、フロントエンドのビルドは不要です。

```sh
sudo install -d -m 755 -o "$(id -u)" -g "$(id -g)" /opt/shiritori
git clone https://github.com/abshrimp/shiritori.git /opt/shiritori
cd /opt/shiritori
./tools/setup.sh
nano .env
```

固定Releaseの初期辞書を取得・検証します。Release未公開時は `./tools/setup.sh --archive /path/to/dictionary-2026-12-04.sqlite3.gz` を使用できます。既存の辞書と `.env` は上書きしません。

`.env` に公開URL、ホスト名、Turnstileのキーを設定します。

```dotenv
PUBLIC_ORIGIN=https://shirito.li
ALLOWED_HOSTS=shirito.li
TURNSTILE_HOSTNAME=shirito.li
TURNSTILE_SITE_KEY=
TURNSTILE_SECRET_KEY=
# 任意: 実際の未来日時に変更。秒は05または35。
GAME_START_AT=2026-12-05T12:00:05+09:00
```

```sh
sudo docker compose config --quiet
sudo docker compose up -d --build
sudo docker compose ps
```

Tunnelの公開経路を `http://127.0.0.1:8000` に接続します。8000番は外部に開放しないでください。**公開前に [運用ガイド](docs/OPERATIONS.md) のCloudflare設定と受入確認を実施してください。** 辞書Releaseの登録、開始予約、Discord通知、外部バックアップ、管理CLI、復元の手順も同ガイドに記載しています。

## 開発

初期辞書を用意してから、隔離されたローカル環境で実行します。

```sh
python3 -m venv .venv
. .venv/bin/activate
pip install -r requirements.txt -c requirements.lock
ALLOW_UNVERIFIED_VOTES=1 SECURE_COOKIE=0 NICO_AUTO_UPDATE=0 HOST=127.0.0.1 python -m app
```

`http://127.0.0.1:8000/` を開きます。Dockerで開発する場合は `docker compose -f compose.yaml -f deploy/compose.dev.yaml up --build shiritori`（8001番）。開発モードは公開禁止です。

```sh
python -m unittest discover -s tests -v
```

## 運用

```sh
./tools/update.sh
sudo docker compose logs --tail=100
python3 tools/doctor.py https://shirito.li
```

更新は事前ビルドと開票後の停止、バックアップを伴います。`.env` と `data/` はGit管理外です。辞書は毎日05:00 JST以降に更新し、04:00 JST以降に自動バックアップを作成します。採用履歴とラウンド集計は永続保存し、個々の投票識別子は次回受付時に削除します。詳細は [運用ガイド](docs/OPERATIONS.md) を参照してください。

| ディレクトリ | 内容 |
| --- | --- |
| `app/` | ゲーム、API、認証、辞書、SEO |
| `static/` | UI、画像、規約 |
| `deploy/` | nginx、Compose補助設定、systemd |
| `tools/` | セットアップ、運用、負荷試験 |
| `tests/` | 自動テスト |
| `docs/` | 運用ガイド |
| `data/` | 辞書、ゲームDB、バックアップ（Git管理外） |

脆弱性の報告は [SECURITY.md](SECURITY.md) に従ってください。単一ホスト構成のため無停止稼働や収容性能は保証しません。

## ライセンス

本プロジェクトのオリジナルのソースコードおよび技術文書は [MIT License](LICENSE)（Copyright © 2026 abshrimp）で公開します。著作権表示とライセンス文を保持することで、利用・改変・再配布・商用利用が可能です。

MIT License の対象には、サービスの名称・ロゴ・アイコン・OGP画像、利用規約・プライバシーポリシー、辞書データ、第三者の素材・依存ライブラリ、ゲームの運用データは含まれません。それぞれの権利者の条件が適用されます。公開サービス自体の利用には利用規約が適用されます。

## 出典・利用条件

- [ニコニコ大百科IME辞書](https://tkido.com/blog/1019.html)
- [JMdict](https://www.edrdg.org/wiki/index.php/JMdict-EDICT_Dictionary_Project.html) — © EDRDG、[CC BY-SA 4.0](https://creativecommons.org/licenses/by-sa/4.0/)。名詞の抽出・読みの正規化・重複整理等を実施。
- [Zen Maru Gothic](https://fonts.google.com/specimen/Zen+Maru+Gothic)

辞書データの利用・再配布条件は各権利者の定めに従います。ソースコードの公開は第三者辞書の再配布許諾を意味しません。

[利用規約](https://shirito.li/terms) · [プライバシーポリシー](https://shirito.li/privacy) · [辞書・出典](https://shirito.li/credits) · [お問い合わせ](https://x.com/s__hrimp)
