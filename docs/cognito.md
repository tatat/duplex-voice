# ログインと、ページから Runtime への直接の接続

AWS で動かすとき、ページは自前のサーバーを通さない。Cognito でログインし、そのトークンを付けて AgentCore Runtime に直接つなぐ（[direct.ts](../web/src/direct.ts)）。ページは静的なファイルだけなので、置き場所は選ばない。ただし HTTPS（手元なら localhost）で配る：マイクと AudioWorklet は、安全なコンテキストでしか使えない。

```mermaid
sequenceDiagram
    autonumber
    participant B as ブラウザー
    participant S as ページの置き場所
    participant E as Cognito
    participant RT as AgentCore Runtime（JWT 認証）
    participant C as コンテナ

    B->>S: ページと runtime.json
    B->>E: ユーザー名とパスワード
    E-->>B: トークン
    B->>RT: /invocations（声の一覧、部屋にいる人）
    RT->>C: トークンを確かめて渡す（初めての部屋ならコンテナを起こす）
    B->>RT: WebSocket（サブプロトコルにトークン、クエリにセッション ID）
    RT->>C: /ws に渡す
    loop 会話
        B->>C: マイクの音
        C-->>B: 声と出来事
    end
```

利用者のトークンを使うのは Runtime の入口だけ。Sonic、Transcribe、Claude、VOICEVOX の Lambda は、Runtime のロールで呼ぶ。

## ページ

- **直接つなぐかどうか**：ページの横に `runtime.json`（リージョン、JWT 認証の Runtime の ARN、アプリクライアント ID）があれば直接つなぐ。なければ、ページを配ったサーバーにつなぐ（手元で動かすとき）。`scripts/build_page.sh` が、ページ一式と `runtime.json` を `build/page/` に作る。
- **ログイン**：ページが Cognito の `InitiateAuth`（`USER_PASSWORD_AUTH`）を直接呼ぶ。トークンはそのタブの `sessionStorage` に置き、切れたら更新トークンで取り直す。アクセストークンは 60 分、更新トークンは 1 日。
- **声の一覧と部屋の様子**：`/invocations` をトークン付きで呼ぶ（`op: speakers`）。部屋のセッションに送るので、部屋のコンテナを先に起こす役目も果たす（[rooms.md](rooms.md)）。
- **会話**：WebSocket の宛先は次の形。

  ```
  wss://bedrock-agentcore.<リージョン>.amazonaws.com/runtimes/<Runtime の ARN を URL エンコード>/ws?X-Amzn-Bedrock-AgentCore-Runtime-Session-Id=<セッション ID>
  ```

  ブラウザーの WebSocket はヘッダーを付けられないので、トークンは base64url にしてサブプロトコルで渡す。

  ```js
  new WebSocket(url, [`base64UrlBearerAuthorization.${b64url}`, "base64UrlBearerAuthorization"]);
  ```

  Runtime の入口は、トークンを含まないほうの名前で答える。ブラウザーは、答えに自分が出した名前がないと接続を切るが、これで通る。

## Runtime と Cognito

[cognito.tf](../deploy/terraform/cognito.tf) にある。

- **ユーザープール**：ユーザーは管理者が入れる。自分で登録はできない。
- **Runtime は 2 つ**：1 つの Runtime は、JWT と SigV4 の片方しか受け付けない。人が使う JWT 認証のものと、スクリプトで試す IAM 認証のもの（[main.tf](../deploy/terraform/main.tf)）を、同じイメージで動かす。JWT 認証の Runtime に、トークンなしや署名付きでつなぐと 403 になる。
- **トークンの確かめ方**：Cognito のアクセストークンには `aud` がなく `client_id` が入るので、`allowed_clients` にアプリクライアント ID を入れて絞る。
- **名前**：コンテナがトークンからユーザー名を読み、部屋での名前にする（`nova.handler.signed_in`）。
  - Runtime の入口は、サブプロトコルで届いたトークンを `Authorization` ヘッダーに直してコンテナに渡す。ヘッダーの許可リスト（`request_header_configuration`）に `Authorization` を入れてある。
  - コンテナはトークンの署名を確かめ直さない。コンテナには入口からしか届かず、入口が確かめてから渡すため。
  - IAM 認証の Runtime はこのヘッダーを渡さないので、スクリプトからは、最初のメッセージで名乗った名前になる。

## まだのこと

- **Entra ID**：利用者が Entra ID でログインし、Cognito がフェデレーションでトークンを出す形にはしていない。いまは Cognito のユーザーに直接ログインする。
- **ページの置き場所**：CloudFront と S3 には置いていない。手元から配っている。
  - CloudFront に Entra ID の認証を付ける場合、その認証がトークンを HttpOnly のクッキーに入れると、ページの JavaScript から読めない。そのときは、ページでもう一度 Cognito のログインを通す（PKCE。Entra ID のセッションが残っていれば画面は出ない）か、認証済みの人にだけトークンを渡す小さな API を同じ CloudFront の下に足す。
- **トークンの期限と接続**：Runtime がトークンを確かめるのは、つなぐときだけと思われる（確かめていない）。Sonic のつなぎ直しはコンテナの中で済むので、トークンは関係しない。ページが WebSocket をつなぎ直すときは、そのとき有効なトークンを付ける。

## 参考

- [WebSocket で Runtime につなぐ](https://docs.aws.amazon.com/bedrock-agentcore/latest/devguide/runtime-get-started-websocket.html)
- [Runtime に渡せるヘッダー](https://docs.aws.amazon.com/bedrock-agentcore/latest/devguide/runtime-header-allowlist.html)
