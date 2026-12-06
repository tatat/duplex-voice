# Cognito（Entra ID 連携）で使う構成案

いまは手元の中継（`--remote`）が AWS の署名を付けて Runtime につないでいる。これを、利用者が Entra ID でログインし、ブラウザーから Runtime に直接つなぐ形にする案。

**まだ動かしていない。** 書いてあることは、公式の文書と、このリポジトリのコードを読んでわかったことだけ。

## 前提

- 利用者は Entra ID でログインし、Cognito ユーザープールがトークンを出す。
- ページは CloudFront（Entra ID の認証付き）と S3 で配る。
- 会話の本体は AgentCore Runtime（`--runtime`）、声は Lambda の VOICEVOX。どちらも今のまま。

## いまとの違い

```mermaid
flowchart LR
    subgraph Now["いま"]
        direction LR
        B1["ブラウザー"] -- "ページ / api/speakers / WebSocket" --> R1["中継（手元）<br/>SigV4 で署名"]
        R1 -- "WebSocket（署名付き）" --> RT1["AgentCore Runtime<br/>IAM 認証"]
        R1 -- "InvokeAgentRuntime<br/>op: speakers" --> RT1
    end

    subgraph Next["この案"]
        direction LR
        B2["ブラウザー"] -- "ページ" --> CF["CloudFront + S3<br/>Entra ID 認証"]
        B2 -- "WebSocket（トークン付き）" --> RT2["AgentCore Runtime<br/>JWT 認証"]
        B2 -. "声の一覧（下の「決めること 1」）" .-> RT2
    end
```

## 構成

```mermaid
flowchart LR
    User["利用者のブラウザー"]

    subgraph Identity["ログイン"]
        Entra["Entra ID"]
        Cognito["Cognito ユーザープール"]
    end

    subgraph Edge["配信"]
        CF["CloudFront<br/>(Entra ID 認証)"]
        S3["S3<br/>ページ (index.html, *.js)"]
        TokenAPI["トークンを渡す小さな API<br/>(必要な場合だけ)"]
    end

    subgraph AWS["AWS (ap-northeast-1)"]
        Runtime["AgentCore Runtime<br/>JWT 認証<br/>アプリ本体 --runtime"]
        Sonic["Nova 2.5 Sonic"]
        Transcribe["Transcribe"]
        Claude["Claude (Bedrock)"]
        Search["AgentCore Web Search"]
        Lambda["Lambda: VOICEVOX<br/>関数 URL (AWS_IAM)"]
    end

    User -- "ログイン" --> Entra
    Entra -- "フェデレーション" --> Cognito
    User -- "HTTPS" --> CF
    CF --> S3
    CF -.-> TokenAPI
    User -- "wss + Cognito のトークン" --> Runtime
    Runtime --> Sonic
    Runtime --> Transcribe
    Runtime --> Claude
    Claude -.-> Search
    Runtime -- "Runtime のロールで署名" --> Lambda
```

利用者のトークンを使うのは Runtime の入口だけ。Sonic、Transcribe、Bedrock、Lambda は、今と同じく Runtime のロールで呼ぶ。

## 流れ

```mermaid
sequenceDiagram
    autonumber
    participant B as ブラウザー
    participant CF as CloudFront + S3
    participant E as Entra ID / Cognito
    participant RT as AgentCore Runtime
    participant C as コンテナ (/ws)

    B->>CF: ページを開く
    CF->>E: 未ログインならログインへ
    E-->>B: Cognito のトークン
    CF-->>B: ページ
    Note over B: トークンをページで読めるかは未確認（決めること 3）
    B->>B: セッション ID を作る（33 文字以上）
    B->>RT: WebSocket<br/>サブプロトコルにトークン<br/>クエリにセッション ID
    RT->>RT: トークンを確かめる
    RT->>C: /ws に渡す（初めてのセッションならコンテナを起こす）
    loop 会話
        B->>C: マイクの音
        C-->>B: 声（0.5 秒ぶんずつ）と出来事
    end
```

### つなぎ方

宛先：

```
wss://bedrock-agentcore.ap-northeast-1.amazonaws.com/runtimes/<Runtime の ARN を URL エンコード>/ws?X-Amzn-Bedrock-AgentCore-Runtime-Session-Id=<セッション ID>
```

ブラウザーの WebSocket はヘッダーを付けられないので、トークンは base64url にしてサブプロトコルで渡す。

```js
const b64url = btoa(token).replace(/\+/g, "-").replace(/\//g, "_").replace(/=+$/, "");
const ws = new WebSocket(url, [`base64UrlBearerAuthorization.${b64url}`, "base64UrlBearerAuthorization"]);
```

### Runtime の設定

`aws_bedrockagentcore_agent_runtime` に JWT 認証を足す（hashicorp/aws 6.75.0 にある）。

```hcl
authorizer_configuration {
  custom_jwt_authorizer {
    discovery_url   = "https://cognito-idp.ap-northeast-1.amazonaws.com/<ユーザープール ID>/.well-known/openid-configuration"
    allowed_clients = ["<アプリクライアント ID>"]    # アクセストークンを使う場合
    # allowed_audience = ["<アプリクライアント ID>"] # ID トークンを使う場合
  }
}
```

Cognito のアクセストークンには `aud` がなく `client_id` が入るので、`allowed_clients` で絞る。ID トークンなら `allowed_audience`。

## 変えるところ

| どこ | いま | この案 |
|---|---|---|
| ページの置き場所 | 中継が出す | S3（CloudFront） |
| WebSocket の宛先 | 同じホストの `/ws/sonic`（[live.js](../duplex_voice/web/live.js)） | Runtime の URL。ARN、セッション ID、トークンをページで組み立てる |
| 声の一覧など | 同じホストの `api/speakers`（[app.js](../duplex_voice/web/app.js)）→ 中継が `/invocations` に `op: speakers` | 決めること 1 |
| 認証 | SigV4（中継が署名） | Cognito のトークン（JWT） |
| セッション | 中継が 1 つを全員で使う | 決めること 2 |
| アプリ本体・VOICEVOX | — | 変えない。Runtime の `/ws` は届いた接続を会話に渡すだけで、中継があることを前提にしていない |

## 決めること

### 1. 声の一覧をどこから取るか

ページは開くと `api/speakers` で、声の一覧、既定の話者、ペルソナ、会議モードの名前をもらう。S3 にはこれに答える相手がいない。

| 案 | よいところ | 気になるところ |
|---|---|---|
| ページから `/invocations` をトークン付きで直接呼ぶ | 今の `op: speakers` をそのまま使える | ブラウザーから AgentCore に CORS が通るか未確認。答えるためにコンテナが起きる |
| 静的な JSON にして S3 に置く | 速い。コンテナを起こさない | 声やフラグを変えたら作り直す |
| トークンを渡す API（3）に一緒に答えさせる | 1 か所で済む | API を作るなら |

### 2. セッションをどう分けるか

Runtime はセッション ID ごとにコンテナを分ける。

- 利用者ごとに作ると、それぞれにコンテナが起きる。最初の一言が数秒遅れるのが毎回の利用者に出て、費用もセッションごとにかかる。
- 全員で 1 つにすると、ID を知っている人なら誰でも同じセッションに入れる。

利用者ごと（ブラウザーのタブごと、またはログインした人ごと）にするのが素直。遅れが困るなら、先に `/invocations` を呼んで起こしておく。

何人かで 1 つの会話に入る場合は、セッション ID を部屋の ID にする（[rooms.md](rooms.md)）。

### 3. ページがトークンを読めるか

CloudFront の認証がトークンを HttpOnly のクッキーに入れると、JavaScript から読めない。そのときは：

- ページでもう一度 Cognito のログインを通して（PKCE）トークンをもらう。Entra ID のセッションが残っていれば画面は出ない。
- 認証済みの人にだけトークンを渡す小さな API を、同じ CloudFront の下に足す。

## 未確認のこと

- JWT 認証と SigV4 は同時に使えないらしい（サンプルの記述。公式の本文では未確認）。切り替えると今の中継はつながらなくなるので、試すときは Runtime をもう 1 つ作る。
- トークンを確かめるのは接続時だけと思われる。Sonic のつなぎ直しはコンテナの中で済むので関係ないが、WebSocket が切れてつなぎ直すときは新しいトークンが要る。
- コンテナの中で利用者を知りたいとき（話者の名前を出すなど）は、トークンの中身をコンテナに渡す設定が別に要る（ヘッダーの許可リスト）。
- ブラウザーから `/invocations` を呼ぶときの CORS（決めること 1）。

## 試す順番

1. JWT 認証の Runtime をもう 1 つ作る（今の Runtime は残す）。
2. Cognito のトークンを手で取り、`wscat` などでサブプロトコル付きでつなげるか確かめる。
3. ページの接続先とトークンの付け方を変え、手元から開いて話せるか確かめる。
4. 決めること 1〜3 を決めて、CloudFront + S3 に置く。

## 参考

- [WebSocket で Runtime につなぐ](https://docs.aws.amazon.com/bedrock-agentcore/latest/devguide/runtime-get-started-websocket.html)
- [Runtime に渡せるヘッダー](https://docs.aws.amazon.com/bedrock-agentcore/latest/devguide/runtime-header-allowlist.html)
