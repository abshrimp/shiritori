# Security policy

本番環境では最新の依存パッケージ、HTTPS、Turnstileおよび信頼済みのプロキシ設定が必要です。`.env` や状態DBには機密情報が含まれるため、リポジトリへコミットしないでください。

脆弱性を発見した場合は、公開Issueに再現手順・秘密情報を書かず、リポジトリの Security → Report a vulnerability が有効なら非公開で報告してください。公開運営者は非公開報告経路を有効にしてください。

## 公開前に必要な設定

- Cloudflare Tunnelまたは厳密に信頼範囲を限定したリバースプロキシ。オリジンの8000番は直接公開しない。
- `ALLOWED_HOSTS` と `PUBLIC_ORIGIN` は実際の公開ホストに合わせる。Tunnelが Host を上書きする場合も正確に設定する。
- `TRUSTED_PROXY_CIDRS` はPythonから見える実際の送信元のみ。0.0.0.0/0、::/0は不可。CloudflareのPseudo IPv4の上書きは無効にする。
- `/api/*` はCDNキャッシュをバイパス。SSEのバッファリングや変換を無効化。WAFのChallengeをSSE/APIへ無条件に適用するとゲームが壊れるため、必要ならHTML入口で実施する。
- WAF/レート制限/DDoS保護、CloudflareのアカウントMFA、OSパッチ、SSH鍵認証、最小権限、ディスク監視を別途構成する。
- 運営環境では `ALLOW_UNVERIFIED_VOTES=0`、`SECURE_COOKIE=1`。秘密鍵とバックアップは共有・公開しない。
- 共有回線の1票制限とVPNによる回避可能性は仕様上の制約。IPは個人識別ではない。より厳格な本人識別には別の認証設計が必要。

参照: https://developers.cloudflare.com/fundamentals/security/protect-your-origin-server/ , https://developers.cloudflare.com/turnstile/get-started/server-side-validation/ , https://developers.cloudflare.com/network/pseudo-ipv4/

## 耐障害版の追加要件

接続用・投票用のTurnstile action、接続許可Cookie、nginxの信頼元IP制限を有効にして公開する。構成例は [運用ガイド](docs/OPERATIONS.md) を参照。Dockerのprivate networkとホストのループバックは信頼境界であり、他のテナントや untrusted local process を同じ環境に置かない。`deploy/compose.dev.yaml` は開発専用である。

高負荷時に認証を省略してはいけない。認証済み分散IPからの集中、外部サービス障害、ホスト/回線全体のDDoS、本人識別の回避はこの構成だけで完全に防げない。単一ホスト停止時にはゲームが停止する。公開前に実環境での複合負荷・障害・復旧を検証し、外部の監視とバックアップを構成する。
