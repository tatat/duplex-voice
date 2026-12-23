# ログインと、ページから Runtime への直接接続

AWS にデプロイした構成では、ページは自前のサーバーを経由しない。Cognito でログインし、取得したトークンを付けて AgentCore Runtime に直接接続する（[direct.ts](../web/src/direct.ts)）。ページは静的ファイルだけで構成され、任意の場所から配信できる。ただし HTTPS（ローカルなら localhost）での配信が必要。マイクと AudioWorklet は、セキュアコンテキストでしか使えないため。

```mermaid
sequenceDiagram
    autonumber
    participant B as ブラウザー
    participant S as ページの配信元
    participant E as Cognito
    participant RT as AgentCore Runtime（JWT 認証）
    participant C as コンテナ

    B->>S: ページと runtime.json
    B->>E: ユーザー名とパスワード
    E-->>B: トークン
    B->>RT: /invocations（声の一覧、部屋の参加者）
    RT->>C: トークンを検証して転送（新しい部屋ならコンテナを起動）
    B->>RT: WebSocket（サブプロトコルにトークン、クエリにセッション ID）
    RT->>C: /ws に転送
    loop 会話
        B->>C: マイクの音声
        C-->>B: 音声とイベント
    end
```

利用者のトークンを検証するのは Runtime のエンドポイントだけ。Sonic、Transcribe、Claude、VOICEVOX の Lambda は、Runtime のロールで呼び出す。

## ページ

- **接続先の決定**：ページと同じ場所に `runtime.json`（リージョン、JWT 認証の Runtime の ARN、アプリクライアント ID）があれば、Runtime に直接接続する。なければ、ページを配信したサーバーに接続する（ローカルで動かす場合）。`scripts/build_page.sh` が、ページ一式と `runtime.json` を `build/page/` に生成する。
- **ログイン**：ページが Cognito の `InitiateAuth`（`USER_PASSWORD_AUTH`）を直接呼び出す。トークンはそのタブの `sessionStorage` に保存し、期限が切れたらリフレッシュトークンで再取得する。有効期間は、アクセストークンが 60 分、リフレッシュトークンが 1 日。
- **声の一覧と部屋の状態**：`/invocations` をトークン付きで呼び出す（`op: speakers`）。部屋のセッションに送るため、部屋のコンテナを事前に起動する役割も兼ねる（[rooms.md](rooms.md)）。
- **会話**：WebSocket の接続先は次の形式。

  ```
  wss://bedrock-agentcore.<リージョン>.amazonaws.com/runtimes/<Runtime の ARN を URL エンコード>/ws?X-Amzn-Bedrock-AgentCore-Runtime-Session-Id=<セッション ID>
  ```

  ブラウザーの WebSocket はヘッダーを指定できないため、トークンは base64url にしてサブプロトコルで渡す。

  ```js
  new WebSocket(url, [`base64UrlBearerAuthorization.${b64url}`, "base64UrlBearerAuthorization"]);
  ```

  Runtime のエンドポイントは、トークンを含まないほうの名前を応答に入れる。ブラウザーは、自分が指定した名前が応答に含まれない接続を切断するため、2 つ指定している。

## Runtime と Cognito

定義は [cognito.tf](../deploy/terraform/cognito.tf)。

- **ユーザープール**：ユーザーは管理者が作成する。セルフサインアップは無効。
- **Runtime は 2 つ**：1 つの Runtime が受け付ける認証は、JWT と SigV4 のどちらか一方。そのため、利用者向けの JWT 認証の Runtime と、スクリプトでの確認に使う IAM 認証の Runtime（[main.tf](../deploy/terraform/main.tf)）を、同じイメージで動かしている。JWT 認証の Runtime は、トークンのない接続と SigV4 署名の接続に 403 を返す。
- **トークンの検証**：Cognito のアクセストークンには `aud` がなく、`client_id` が入る。そのため `allowed_clients` にアプリクライアント ID を指定している。
- **名前**：コンテナがトークンからユーザー名を読み取り、部屋での名前に使う（`nova.handler.signed_in`）。
  - Runtime のエンドポイントは、サブプロトコルで受け取ったトークンを `Authorization` ヘッダーに変換してコンテナに渡す。このために、ヘッダーの許可リスト（`request_header_configuration`）に `Authorization` を入れている。
  - コンテナはトークンの署名を再検証しない。コンテナへの経路は Runtime のエンドポイントだけで、エンドポイントが検証済みのため。
  - IAM 認証の Runtime はこのヘッダーを渡さない。スクリプトからの接続では、最初のメッセージで指定した名前を使う。

## 未対応

- **Entra ID**：Entra ID でログインし、Cognito がフェデレーションでトークンを発行する構成は未対応。現在は Cognito のユーザーで直接ログインする。
- **アプリのページの配信**：CloudFront と S3 での配信は未対応。現在はローカルから配信している。Cognito で認証するサイトの構成は [site.md](site.md)。
  - CloudFront に Entra ID の認証を付ける場合、その認証がトークンを HttpOnly のクッキーに保存すると、ページの JavaScript から読めない。対処は 2 通りある。ページでもう一度 Cognito のログイン（PKCE）を行う方法（Entra ID のセッションが残っていれば画面は出ない）と、認証済みの利用者にだけトークンを返す API を同じ CloudFront の配下に追加する方法。
- **トークンの期限と接続**：Runtime がトークンを検証するのは接続時だけと推測している（未確認）。Sonic のストリームの更新はコンテナ内で完結するため、トークンは関係しない。ページが WebSocket を再接続するときは、その時点で有効なトークンを付ける。

## 参考

- [WebSocket で Runtime に接続する](https://docs.aws.amazon.com/bedrock-agentcore/latest/devguide/runtime-get-started-websocket.html)
- [Runtime に渡せるヘッダー](https://docs.aws.amazon.com/bedrock-agentcore/latest/devguide/runtime-header-allowlist.html)
