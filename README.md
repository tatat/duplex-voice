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
        Nova["nova.py<br/>会話の制御・つなぎ直し<br/>会議モード・相づち・履歴"]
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
- **部屋**：同じアドレス（`?room=…`）を開いた人は同じ会話に入る。Sonic が聞くのは一度に一人（会議モードなら名前を呼んだ人）。Transcribe は一人ずつ聞き、記録に名前を付ける。詳しくは [docs/rooms.md](docs/rooms.md)。
- Sonic の接続は 8 分が上限なので、6 分半で切れ目を待って新しい接続に履歴を引き継ぐ。履歴が長くなったら Claude Haiku が要約する。

## 手元で動かす

```bash
uv sync
# VOICEVOX エンジンを 127.0.0.1:50021 で動かしておく
.venv/bin/python -m duplex_voice --sonic --sonic-voice voicevox \
    --sonic-transcribe --sonic-asides over --web-search --aws-profile PROFILE
```

http://127.0.0.1:8787 を開く。

- AWS（東京）：Bedrock の Nova 2.5 Sonic、Transcribe、AgentCore の Web 検索を使える資格情報。`--aws-profile`（なければ `AWS_PROFILE` や既定）のプロファイルを botocore が読む（`aws login`、SSO なども）。
- Claude：既定は Anthropic の API（`ant auth login` か `ANTHROPIC_API_KEY`）。`--claude bedrock` で Bedrock 経由になる。
- `--live` は OpenAI のキーが要る（`OPENAI_API_KEY` か、macOS のキーチェーン項目 `duplex-voice-openai`）。
- フラグの一覧は `python -m duplex_voice --help`。

## AWS で動かす

```mermaid
flowchart LR
    Browser["ブラウザー"] -- "HTTP / WebSocket" --> Relay["中継（手元）<br/>--remote"]
    Relay -- "SigV4 署名付き WebSocket" --> Runtime

    subgraph AWS["AWS"]
        Runtime["AgentCore Runtime<br/>アプリ本体<br/>(Dockerfile.slim)"]
        Sonic["Nova 2.5 Sonic"]
        Transcribe["Transcribe"]
        Bedrock["Claude (Bedrock)"]
        Search["AgentCore Web Search"]
        Lambda["Lambda: VOICEVOX<br/>関数 URL (AWS_IAM)"]
        ECR["ECR"]
    end

    Runtime --> Sonic
    Runtime --> Transcribe
    Runtime --> Bedrock
    Runtime -.-> Search
    Runtime -- "署名付きで呼ぶ" --> Lambda
    ECR -. イメージ .-> Runtime
    ECR -. イメージ .-> Lambda
```

- **AgentCore Runtime**：アプリ本体のコンテナ（`deploy/Dockerfile.slim`）。`--runtime` で Runtime の決まりの形（8080、`/ping`、`/invocations`、`/ws`）になる。
- **Lambda**：VOICEVOX のエンジンだけ（`deploy/Dockerfile.voicevox-lambda`）。公式イメージに Lambda Web Adapter を足したもので、関数 URL から署名付きで呼ぶ。arm64、10GB、4 スレッド、応答はできた分から返す。
- **中継**：Runtime は AWS の署名がないと呼べないので、手元のサーバーがページを出し、WebSocket に署名を付けて渡す。

```bash
export AWS_PROFILE=PROFILE TF_VAR_profile=PROFILE                                    # 使う AWS CLI のプロファイル
cd deploy/terraform
terraform init
terraform apply -target=aws_ecr_repository.app -target=aws_ecr_repository.voicevox   # 1. イメージの置き場所
../push.sh v1 && ../push-voicevox.sh                                                 # 2. イメージを作って上げる
terraform apply -var image_tag=v1                                                    # 3. ロール、Lambda、Runtime
cd ../.. && .venv/bin/python -m duplex_voice --remote "$(cd deploy/terraform && terraform output -raw runtime_arn)" --aws-profile "$AWS_PROFILE" --port 8792
```

http://127.0.0.1:8792 を開く。消すときは `terraform destroy`。

測ってわかったこと：

- Runtime は 2 vCPU で、同じコンテナに VOICEVOX を入れると合成に声の長さと同じかそれ以上かかる（`deploy/Dockerfile` はその形）。
- Lambda（6 vCPU）では 4 スレッドが一番速く、1 文節 1〜2.5 秒。少しずつ受け取ると最初の音は 0.4〜0.7 秒で出る。
- しばらく使わないと、最初の一言だけ数秒遅れる（Lambda と Runtime の起こし直し）。
- Transcribe のカスタム語彙（`--transcribe-vocabulary`）は Terraform の外で作る。

## 既知の制限

- 答えを待つ間に話し続けると、Sonic が同じ質問をもう一度裏に出すことがある（両方に答えが返る）。
- Sonic は相手の声で話を止める。止めるのを弱める設定はないので、`--sonic-asides over` では届いている分を最後まで流す。
- 実運用（Cognito のトークンでブラウザーから Runtime に直接つなぐ形）はまだ試していない。案は [docs/cognito.md](docs/cognito.md)。
- 部屋は Runtime のセッションごとに分かれるので、新しい部屋ではコンテナが起きるまで待つ。ページを開いたときに起こし始めるので、話し始めるまでに 3〜4 秒あれば待たない（[docs/rooms.md](docs/rooms.md)）。

## ファイル

- `duplex_voice/nova.py` Nova Sonic の会話：ツール、つなぎ直し、会議モード、相づち、履歴
- `duplex_voice/live.py` GPT-Live の中継と、裏で考える係（Opus）
- `duplex_voice/tts.py` VOICEVOX（手元、または Lambda の URL）と Polly
- `duplex_voice/recognizers.py` Whisper と Transcribe
- `duplex_voice/websearch.py` AgentCore の Web 検索
- `duplex_voice/aws.py` AWS の資格情報（CLI があれば CLI、なければコンテナのロール）
- `duplex_voice/remote.py` 手元のページから Runtime への中継
- `duplex_voice/probe.py` Runtime の中で CPU と合成の速さを測る
- `duplex_voice/server.py` 起動とフラグ
- `duplex_voice/conversation.py` `vad.py` `text.py` `llm.py` 最初のパイプライン（認識 → Haiku → 声、先回りと割り込み）
- `duplex_voice/web/` 画面（マイクと再生は AudioWorklet）
- `deploy/` コンテナと Terraform
- `scripts/sim_client.py` 録音した声で最初のパイプラインを試す
