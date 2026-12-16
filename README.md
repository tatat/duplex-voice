# Duplex Voice

ブラウザで話す音声対話。聞きながら話せるモデルが会話を進め、考える必要のある質問は裏で Claude に任せる。
いくつかの組み合わせを同じページで試せる。

| 起動 | 聞く・話す | 裏で考える | 声 |
|---|---|---|---|
| `--sonic --sonic-voice voicevox` | Amazon Nova 2.5 Sonic | Claude Opus | VOICEVOX（ずんだもんなど） |
| `--sonic` | Amazon Nova 2.5 Sonic | Claude Opus | Nova Sonic 自身の声 |
| `--live` | GPT-Live | Claude Opus | GPT-Live 自身の声 |
| （なし） | Whisper か Transcribe → Claude Haiku | Claude Opus | VOICEVOX か Polly |

主に使っているのは 1 行目。以下はその構成の説明。

## しくみ（Nova Sonic × VOICEVOX）

```mermaid
flowchart LR
    subgraph Browser["ブラウザー"]
        Mic["マイク<br/>(AudioWorklet)"]
        Spk["スピーカー<br/>(AudioWorklet)"]
    end

    subgraph Server["duplex_voice サーバー (aiohttp)"]
        WS["WebSocket"]
        Nova["nova/<br/>会話の制御・つなぎ直し<br/>会議モード・相づち・履歴"]
        Asides["待つ間の一言<br/>(合成済み)"]
    end

    subgraph AWS["AWS (東京)"]
        Sonic["Nova 2.5 Sonic<br/>(Bedrock 双方向ストリーム)"]
        Transcribe["Amazon Transcribe"]
        Search["AgentCore Web Search"]
    end

    subgraph Claude["Claude"]
        Opus["Claude Opus<br/>(裏で考える係)"]
        Haiku["Claude Haiku<br/>(履歴の要約)"]
    end

    VV["VOICEVOX エンジン"]

    Mic -- 音声 --> WS
    WS --> Nova
    Nova -- 音声 --> Sonic
    Nova -- 音声 --> Transcribe
    Transcribe -- "名前 / 別の聞き取り" --> Nova
    Sonic -- 返事の文 --> Nova
    Sonic -- "ask_expert" --> Nova
    Nova -- "質問 + 会話の記録" --> Opus
    Opus -- 答え --> Nova
    Nova -. "web_search" .-> Search
    Nova -- 長くなった履歴 --> Haiku
    Nova -- 文 --> VV
    VV -- "音声 (少しずつ)" --> Nova
    Asides --> Nova
    Nova -- 音声 --> WS
    WS --> Spk
```

- **Nova Sonic** がマイクの音を聞き、返事を文字で書く。雑談や相づちは自分で返す。
- 知識や調べものは、Sonic がツール `ask_expert` で **Claude Opus** に任せる。待つ間は用意しておいた一言（「ちょっと待つのだ」など）を流す。Opus は必要なら Web 検索（Bedrock AgentCore）を使う。
- **VOICEVOX** が Sonic の書いた文を読む。0.26 以降のエンジンなら、できた分から少しずつ受け取って流す（`--tts-segment`）。
- **Amazon Transcribe** が並行で聞く（`--sonic-transcribe`）。Sonic と聞き取りが食い違うときは両方を Opus に渡す。
- **会議モード**（`--sonic-gate 名前,別名,...`）：Transcribe が名前を聞いたときだけ、その発言の頭から Sonic に聞かせる。話が終わったら Sonic が自分で下がる。ページのチェックで途中から切り替えられる。
- **部屋**：同じアドレス（`?room=…`）を開いた人は同じ会話に入る。Sonic が聞くのは一度に一人（会議モードなら名前を呼んだ人）。初めて 2 人目が入ると会議モードになる（スイッチで戻せる）。Transcribe は一人ずつ聞き、記録に名前を付ける。ほかの人の声も、サーバーを通してそれぞれのページに届く（部屋では、マイクの音はブラウザーが Opus で圧縮して送る。入る前の「ほかの人の声を聞く」で切れる）。途中から入った人（出て戻った人も）のページには、直近の 10 発言と、それより前の話を Claude Haiku がまとめたものだけを見せる。詳しくは [docs/rooms.md](docs/rooms.md)。
- **部屋の生きもの**：会話の画面の上に小さな部屋があり、声の主が丸い生きものとして中で過ごす。話すと手前に来て、言葉が吹き出しに出る。Opus に聞いている間は机に向かう。Sonic が何か言うたびに Claude Haiku が直前のやりとりを読み、合うときだけ動きを決める（「お茶淹れてくるね」ならキッチンでお茶、驚いた話なら驚いた顔）。Sonic 自身にはツールを渡さないので、話すテンポは変わらない。場所とできることは [room.json](duplex_voice/room.json) に一か所で書き、ページと Haiku の両方が読む。部屋（Sonic）では生きものの居場所をサーバーが持ち、全員のページに同じ姿を見せる。後から入った人にも、そのときの居場所を送る。`--sonic-body sonic` にすると、Haiku ではなく Sonic 自身がツールで動かす。
- Sonic の接続は 8 分が上限なので、6 分半で切れ目を待って新しい接続に履歴を引き継ぐ。履歴が長くなったら Claude Haiku が要約する。

## 手元で動かす

```bash
uv sync
(cd web && npm ci && npm run build)   # 画面をビルドする（duplex_voice/web/ にできる。Node 22.12 以上）
# VOICEVOX エンジンを 127.0.0.1:50021 で動かしておく
.venv/bin/python -m duplex_voice --sonic --sonic-voice voicevox \
    --sonic-transcribe --sonic-asides over --web-search --aws-profile PROFILE
```

http://127.0.0.1:8787 を開く。画面を直しながら試すときは、サーバーを動かしたまま `cd web && npm run dev` で Vite から配る（`DUPLEX_SERVER` でサーバーの場所。既定は `http://127.0.0.1:8787`）。

- AWS（東京）：Bedrock の Nova 2.5 Sonic、Transcribe、AgentCore の Web 検索を使える資格情報。`--aws-profile`（なければ `AWS_PROFILE` や既定）のプロファイルを botocore が読む（`aws login`、SSO なども）。
- Claude：既定は Anthropic の API（`ant auth login` か `ANTHROPIC_API_KEY`）。`--claude bedrock` で Bedrock 経由になる。
- `--live` は OpenAI のキーが要る（`OPENAI_API_KEY` か、macOS のキーチェーン項目 `duplex-voice-openai`）。
- フラグの一覧は `python -m duplex_voice --help`。

## AWS で動かす

```mermaid
flowchart LR
    Browser["ブラウザー<br/>build/page を静的に配る"] -- "ログイン" --> Cognito
    Browser -- "トークン付き WebSocket<br/>と /invocations" --> FrontJWT
    Script["スクリプト<br/>room_client.py"] -- "SigV4 署名付き" --> FrontIAM

    subgraph AWS["AWS"]
        Cognito["Cognito<br/>ユーザープール"]
        subgraph RuntimeJWT["AgentCore Runtime（JWT 認証）：人が使う入口"]
            FrontJWT["入口<br/>トークンを確かめ、<br/>セッションで振り分ける"] --> AppJWT["コンテナ：アプリ本体<br/>部屋 1 つにつき 1 つ"]
        end
        subgraph RuntimeIAM["AgentCore Runtime（IAM 認証）：スクリプトで試す入口"]
            FrontIAM["入口<br/>署名を確かめ、<br/>セッションで振り分ける"] --> AppIAM["コンテナ：アプリ本体<br/>部屋 1 つにつき 1 つ"]
        end
        subgraph Services["呼ぶ先"]
            Sonic["Nova 2.5 Sonic"]
            Transcribe["Transcribe"]
            Bedrock["Claude (Bedrock)"]
            Search["AgentCore Web Search"]
            Lambda["Lambda: VOICEVOX<br/>関数 URL (AWS_IAM)"]
        end
        ECR["ECR"]
    end

    FrontJWT -. "鍵で署名を確かめる" .-> Cognito
    AppJWT --> Services
    AppIAM --> Services
    ECR -. "同じイメージ (Dockerfile.slim)" .-> RuntimeJWT
    ECR -.-> RuntimeIAM
    ECR -. イメージ .-> Lambda
```

- **AgentCore Runtime**：AWS が運用する入口と、その後ろのコンテナでできている。入口は認証し、セッション ID でコンテナに振り分ける。コンテナがアプリ本体（`deploy/Dockerfile.slim`）で、`--runtime` で Runtime の決まりの形（8080、`/ping`、`/invocations`、`/ws`）になる。セッションは部屋ごと（`duplex-voice-room-<部屋>`）なので、部屋 1 つにコンテナ 1 つ。部屋の様子はそのコンテナのメモリにある。
  - 同じイメージで Runtime が 2 つある。1 つの Runtime は JWT と SigV4 の片方しか受け付けないため。コンテナは Runtime ごとに別なので、ページとスクリプトで同じ部屋名を使っても同じ会話には入らない。
  - **JWT 認証**（`deploy/terraform/cognito.tf`）：人が使う。ページが Cognito でログインし、トークンを付けて直接つなぐ。
  - **IAM 認証**（`deploy/terraform/main.tf`）：スクリプトから試すときに使う。AWS の資格情報で署名する。
- **ページ**：`scripts/build_page.sh` が、ページ一式と `runtime.json`（Runtime と Cognito の場所）を `build/page/` に作る。静的に配るだけでよい（[direct.ts](web/src/direct.ts)）。
- **Cognito**：ユーザーは管理者が入れる。自分で登録はできない。Entra ID とのつなぎ込みはまだ（[docs/cognito.md](docs/cognito.md)）。
- **Lambda**：VOICEVOX のエンジンだけ（`deploy/Dockerfile.voicevox-lambda`）。公式イメージに Lambda Web Adapter を足したもので、関数 URL から署名付きで呼ぶ。arm64、10GB、4 スレッド、応答はできた分から返す。

```bash
export AWS_PROFILE=PROFILE TF_VAR_profile=PROFILE                                    # 使う AWS CLI のプロファイル
cd deploy/terraform
terraform init
terraform apply -target=aws_ecr_repository.app -target=aws_ecr_repository.voicevox   # 1. イメージの置き場所
../push.sh v1 && ../push-voicevox.sh                                                 # 2. イメージを作って上げる
aws transcribe create-vocabulary --vocabulary-name duplex-voice-names --language-code ja-JP --phrases ずんだもん   # 3. 会議モードで呼ぶ名前の語彙
terraform apply -var image_tag=v1                                                    # 4. ロール、Lambda、Runtime、Cognito
POOL=$(terraform output -raw user_pool_id)
aws cognito-idp admin-create-user --user-pool-id "$POOL" --username NAME --message-action SUPPRESS
read -rs PASSWORD   # 打ったものは画面にもシェルの履歴にも残らない
aws cognito-idp admin-set-user-password --user-pool-id "$POOL" --username NAME --password "$PASSWORD" --permanent   # 5. 使う人
cd ../.. && scripts/build_page.sh && python3 -m http.server -b 127.0.0.1 -d build/page 8795                         # 6. ページ
```

- イメージのタグは毎回新しくする（`v2`、`v3`…）。同じタグに上げ直しても Terraform には変更に見えず、Runtime は前のイメージのまま動く。`push.sh` も `terraform apply` もタグの既定値を持たない。
- VOICEVOX のイメージは `push-voicevox.sh` のあと `terraform apply` をもう一度流すと、作り直した分に入れ替わる（タグではなく中身のダイジェストで指している）。
- 3 の語彙は、既定のフラグ（`app_args`）が `--transcribe-vocabulary duplex-voice-names` を渡すために要る。無いと Transcribe が始まらず（ページには「Transcribe が切れた」と出て、つなぎ直しを繰り返す）、会議モードで名前を呼んでも起きない。使わないなら `-var app_args=…` でそのフラグを外す。

http://127.0.0.1:8795 を開き、5 のユーザーでログインする。同じアドレス（`?room=…` 付き）を開いた人は同じ会話に入る。消すときは `terraform destroy`。

スクリプトから試すとき（ログインなし、IAM 認証の Runtime）：

手元で VOICEVOX（`http://127.0.0.1:50021`）を動かしておく。スクリプトが話す声をそれで作る。

```bash
.venv/bin/python scripts/room_client.py --runtime "$(cd deploy/terraform && terraform output -raw runtime_arn)" --aws-profile "$AWS_PROFILE" SCRIPT.json
```

測ってわかったこと：

- Runtime は 2 vCPU で、同じコンテナに VOICEVOX を入れると合成に声の長さと同じかそれ以上かかる（`deploy/Dockerfile` はその形）。
- Lambda（6 vCPU）では 4 スレッドが一番速く、1 文節 1〜2.5 秒。少しずつ受け取ると最初の音は 0.4〜0.7 秒で出る。
- しばらく使わないと、最初の一言だけ数秒遅れる（Lambda と Runtime の起こし直し）。
- Transcribe のカスタム語彙（`--transcribe-vocabulary`）は Terraform の外で作る（上の手順 3）。
- VOICEVOX の Lambda が同時にいくつ動けるかは `-var voicevox_lambda_concurrency=N` で抑えられる（既定は -1 で、アカウントの上限まで）。予約するには、アカウントの同時実行数の上限に 100 以上の空きが要る。
- Dockerfile の土台のイメージは、タグに加えてダイジェスト（`@sha256:…`）で固定してある。新しいものにするときは `docker buildx imagetools inspect イメージ:タグ` の Digest に書き換える。
- `deploy/Dockerfile`（VOICEVOX 入り）は上の測定のための形で、この Terraform からは使わない。Terraform はいつも `DUPLEX_TTS_URL` に Lambda を入れるので、コンテナの中のエンジンは起動されず、`voicevox_args` も効かない。

Claude を Bedrock でなく Anthropic の API で呼ぶとき（AWS のアカウントが新しいモデルを呼べないとき）は、`-var claude=anthropic` を付ける。API キーは使わず、Workload Identity Federation で認証する。Runtime のロールが AWS STS から自分が誰かを示す短命のトークンをもらい、SDK がそれを Anthropic のトークンに交換する（`deploy/terraform/anthropic.tf`）。変数は `deploy/terraform/terraform.tfvars`（git には入らない）に書いておけば、以後の `terraform apply` で付け忘れない（外すと Bedrock に戻る）。

```bash
terraform apply -var claude=anthropic -target=aws_iam_outbound_web_identity_federation.sts   # 1. AWS アカウントの外向きフェデレーションを有効に
terraform output -raw sts_issuer; terraform output -raw runtime_role                         # 2. Claude Console の Workload identity > Connect workload > AWS に、
                                                                                              #    この発行者とロール（subject）、audience https://api.anthropic.com を入れる
terraform apply -var claude=anthropic -var image_tag=TAG \
  -var 'anthropic_federation={rule_id="fdrl_...",organization_id="...",service_account_id="svac_...",workspace_id="wrkspc_..."}'   # 3. Runtime をそちらに
```

## 手を入れるとき

```sh
uv run ruff check . && uv run ruff format .   # 書き方と整形（1 行 160 字まで）
uv run mypy                                   # 型
uv run pytest                                 # テスト
(cd web && npm run check && npm test)         # ページの型とテスト（Vitest）
```

パッケージの中の import は相対で書く（`from . import llm`、`from ..stretch import Stretch`）。`tests/test_imports.py` が見張っている。

## 既知の制限

- 答えを待つ間に話し続けると、Sonic が同じ質問をもう一度裏に出すことがある（両方に答えが返る）。
- Sonic は相手の声で話を止める。止めるのを弱める設定はないので、`--sonic-asides over` では届いている分を最後まで流す。
- ページはまだ手元から配っている。CloudFront と S3 に置くこと、Entra ID とつなぐことはまだ（[docs/cognito.md](docs/cognito.md)）。
- 部屋は Runtime のセッションごとに分かれるので、新しい部屋ではコンテナが起きるまで待つ。ページを開いたときに起こし始めるので、話し始めるまでに 3〜4 秒あれば待たない（[docs/rooms.md](docs/rooms.md)）。

## ファイル

- `duplex_voice/nova/` Nova Sonic の会話
  - `session.py` 会話そのもの（`Session`）：マイクを誰に聞かせるか、モデルから届くイベント、つなぎ直し、会議モード
  - `handler.py` `rooms.py` ページの WebSocket を部屋に入れる。部屋と参加者
  - `wire.py` Bedrock のストリーム（`Link`）と、送るイベントの形
  - `transcript.py` `memory.py` 発言の記録と、古いほうの要約（Haiku）
  - `speech.py` `asides.py` `watcher.py` 読み上げとつなぎの言葉、相づちの聞き分け、聞かれなかった質問の見張り
  - `prompts.py` モデルに渡す文面
- `tests/` 記録・要約・小さな部品のテスト
- `duplex_voice/live.py` GPT-Live の中継
- `duplex_voice/expert.py` 裏で考える係（Opus）。GPT-Live と Nova Sonic のどちらからも聞かれる。[Strands Agents](https://strandsagents.com/) のエージェントで、使えるツールは `tools()` が返す関数（`strands.tool`）。ツールを足すときは、関数を書いてその一覧に入れる。会話する係（Nova Sonic）は Strands に移していない（[docs/strands-sonic.md](docs/strands-sonic.md)）
- `duplex_voice/voice.py` 声のモデルに共通の人物設定と話す速さ
- `duplex_voice/tts.py` VOICEVOX（手元、または Lambda の URL）と Polly
- `duplex_voice/recognizers.py` Whisper と Transcribe
- `duplex_voice/websearch.py` AgentCore の Web 検索（係のツール `web_search`）
- `duplex_voice/aws.py` AWS の資格情報（botocore がプロファイルかコンテナのロールから取る）
- `duplex_voice/remote.py` スクリプトから Runtime へ（SigV4 の署名、部屋のセッション）
- `web/src/direct.ts` ページから Cognito でログインし、Runtime に直接つなぐ
- `web/src/room/` `duplex_voice/room.json` 会話の画面の部屋：声の主が中で過ごし、話すと手前に来て吹き出しで話す。Opus が考える間は机に向かう
- `duplex_voice/character.py` 部屋の生きものを、声の主の言ったことに合わせて Haiku が動かす
- `duplex_voice/probe.py` Runtime の中で CPU と合成の速さを測る（`--probe` を付けて起動したときだけ `/invocations` の `op: probe` に答える）
- `duplex_voice/server.py` 起動とフラグ
- `duplex_voice/conversation.py` `vad.py` `text.py` `llm.py` 最初のパイプライン（認識 → Haiku → 声、先回りと割り込み）
- `web/` 画面（TypeScript + React、Vite でビルド。マイクと再生は AudioWorklet）。`src/conversation.ts` が状態、`src/engines/` がサーバーとのやりとり、`src/protocol.ts` がメッセージの型、`src/components/` が表示
- `duplex_voice/web/` ビルドした画面（git には入れない）
- `deploy/` コンテナと Terraform
- `scripts/sim_client.py` 録音した声で最初のパイプラインを試す
