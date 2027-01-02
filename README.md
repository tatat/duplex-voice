# Duplex Voice

ブラウザーで使う音声対話アプリ。音声の入力と出力を同時に処理できる音声対話モデルが会話を進め、推論が必要な質問は Claude に問い合わせる。
次の組み合わせを同じページで使える。

| 起動 | 音声対話 | 推論 | 音声合成 |
|---|---|---|---|
| `--sonic --sonic-voice voicevox` | Amazon Nova 2.5 Sonic | Claude Opus | VOICEVOX（ずんだもんなど） |
| `--sonic` | Amazon Nova 2.5 Sonic | Claude Opus | Nova Sonic の音声 |
| `--live` | GPT-Live | Claude Opus | GPT-Live の音声 |
| （なし） | Whisper か Transcribe → Claude Haiku | Claude Opus | VOICEVOX か Polly |

主に使っているのは 1 行目の構成。以下はその説明。

## 構成（Nova Sonic × VOICEVOX）

```mermaid
flowchart LR
    subgraph Browser["ブラウザー"]
        Mic["マイク<br/>(AudioWorklet)"]
        Spk["スピーカー<br/>(AudioWorklet)"]
    end

    subgraph Server["duplex_voice サーバー (aiohttp)"]
        WS["WebSocket"]
        Nova["room/ と nova/<br/>会話の制御・ストリームの更新<br/>会議モード・相づち・履歴"]
        Asides["待機メッセージ<br/>(合成済み)"]
    end

    subgraph AWS["AWS (東京)"]
        Sonic["Nova 2.5 Sonic<br/>(Bedrock 双方向ストリーム)"]
        Transcribe["Amazon Transcribe"]
        Search["AgentCore Web Search"]
    end

    subgraph Claude["Claude"]
        Opus["Claude Opus<br/>(エキスパート)"]
        Haiku["Claude Haiku<br/>(履歴の要約)"]
    end

    VV["VOICEVOX エンジン"]

    Mic -- 音声 --> WS
    WS --> Nova
    Nova -- 音声 --> Sonic
    Nova -- 音声 --> Transcribe
    Transcribe -- "名前の検出 / 書き起こし" --> Nova
    Sonic -- 応答のテキスト --> Nova
    Sonic -- "ask_expert" --> Nova
    Nova -- "質問 + 会話の記録" --> Opus
    Opus -- 回答 --> Nova
    Nova -. "web_search" .-> Search
    Nova -- 長くなった履歴 --> Haiku
    Nova -- テキスト --> VV
    VV -- "音声 (ストリーミング)" --> Nova
    Asides --> Nova
    Nova -- 音声 --> WS
    WS --> Spk
```

- **Nova Sonic**：マイクの音声を受け取り、応答をテキストで出力する。雑談や相づちには、Claude Opus を介さずに応答する。
- **Claude Opus（エキスパート）**：知識や調査が必要な質問は、Sonic がツール `ask_expert` で問い合わせる。回答を待つ間は、事前に合成した待機メッセージ（「ちょっと待つのだ」など）を再生する。[Strands Agents](https://strandsagents.com/) のエージェントとして実装していて、必要に応じて Web 検索（Bedrock AgentCore）を使う。ツールを追加するには、関数（`strands.tool`）を書いて [expert.py](duplex_voice/expert.py) の `tools()` に加える。Sonic は Strands に移していない（[docs/strands-sonic.md](docs/strands-sonic.md)）。
- **VOICEVOX**：Sonic が出力したテキストを読み上げる。0.26 以降のエンジンでは、合成できた分から順に受け取って再生する（`--tts-segment`）。
- **チャットと添付**：通話画面の発言の欄は文字のチャットを兼ねる。利用者は文字でも発言でき、応答は音声で返る。Opus は読み上げる回答とは別に、Markdown（表、コード、手順）をチャットに書く。`--files` を付けると、利用者と Opus がファイルを添付でき、`--code-interpreter` を付けると、Opus が Python のスクリプトを実行する（[docs/chat.md](docs/chat.md)）。
- **Amazon Transcribe**：同じ音声を並行して書き起こす（`--sonic-transcribe`）。Sonic の認識結果と異なる場合は、両方を Opus に渡す。
- **会議モード**（`--sonic-gate 名前,別名,...`）：Transcribe が名前を検出したときだけ、その発言を先頭から Sonic に入力する。文字での発言は、名前を含むときに入力する。やりとりが終わると、Sonic は待機に戻る。ページのスイッチで会話中に切り替えられる。
- **部屋**：同じ URL（`?room=…`）を開いた利用者は同じ会話に参加する。Sonic に入力するのは一度に 1 人の音声で、参加者どうしの音声はサーバー経由で互いのページに転送する。`--sonic-gate` の名前を設定している場合、2 人目が初めて参加したときに会議モードに切り替わる。ミュートにも対応している。詳細は [docs/rooms.md](docs/rooms.md)。
- **追加の入力**：マイクのほかに、画面共有の音か入力デバイスの音を、もう 1 人の参加者として部屋に入力できる。ほかのアプリでの通話の相手の声を聞き取るために使う（[docs/rooms.md](docs/rooms.md)）。
- **通話への出力**：読み上げと自分のマイクの音を混ぜて、仮想オーディオデバイス経由でほかのアプリの通話に送る（[docs/rooms.md](docs/rooms.md)）。
- **キャラクター**：会話の画面に枠（iframe）を置き、その中に、話者のキャラクターとその居場所（小さな部屋）を描くページを表示する。キャラクターは会話中も自分の活動を続け、発話の内容に応じて Claude Haiku が動作と表情を決める（[docs/character.md](docs/character.md)）。
- **枠のページ**：枠のページは会話ごとに持ち、アプリに含まれる部屋のページの複製から始まる。`--live` か `--sonic` の構成では、会話の中でページ担当のエージェント（Opus）がページを書き換える。アプリのページとは別のオリジンから配信する（[docs/pages.md](docs/pages.md)）。
- **エンジン**：部屋の会話（記録、キャラクター、Opus への問い合わせ、ページとの通信）は、エンジンに依存しない。`--live` では GPT-Live、フラグなしでは音声モデルを使わない構成（認識、Claude Haiku、音声合成の組み合わせ）がエンジンになる（[docs/engines.md](docs/engines.md)）。
- **ストリームの更新**：Sonic の接続は 8 分が上限。6 分半を過ぎたら会話の切れ目で新しいストリームに切り替え、履歴を引き継ぐ。履歴が長くなると Claude Haiku が要約する。

## ローカルで動かす

```bash
uv sync
(cd web && npm ci && npm run build)   # ページをビルドする（出力先は duplex_voice/web/。Node 22.12 以上）
# VOICEVOX エンジンを 127.0.0.1:50021 で起動しておく
.venv/bin/python -m duplex_voice --sonic --sonic-voice voicevox \
    --sonic-transcribe --web-search --aws-profile PROFILE
```

http://127.0.0.1:8787 を開く。ページを変更しながら確認するときは、サーバーを起動したまま `cd web && npm run dev` で Vite から配信する（サーバーの URL は `DUPLEX_SERVER` で指定。既定は `http://127.0.0.1:8787`。Vite から配信したページには CSP が付かない）。

- AWS（東京）：Bedrock の Nova 2.5 Sonic、Transcribe、AgentCore の Web 検索を使える認証情報が必要。`--code-interpreter` には AgentCore Code Interpreter（`StartCodeInterpreterSession`、`InvokeCodeInterpreter`、`StopCodeInterpreterSession`）の権限も必要。`--aws-profile`（未指定なら `AWS_PROFILE` か既定）のプロファイルを botocore が読み込む（`aws login`、SSO にも対応）。
- Claude：既定は Anthropic の API（`ant auth login` か `ANTHROPIC_API_KEY`）。`--claude bedrock` で Bedrock 経由になる。
- `--live` には OpenAI の API キーが必要（`OPENAI_API_KEY` か、macOS のキーチェーン項目 `duplex-voice-openai`）。
- フラグの一覧は `python -m duplex_voice --help`。

## AWS で動かす

AgentCore Runtime（コンテナ）でアプリを動かし、CloudFront のサイトからページを配信する。認証は Cognito。VOICEVOX は Lambda で動かす。定義は `deploy/terraform`。

- 構成と手順：[docs/deploy.md](docs/deploy.md)
- CloudFront での配信と認証：[docs/site.md](docs/site.md)
- ログインと、ページから Runtime への直接接続：[docs/cognito.md](docs/cognito.md)

## 開発

```sh
uv run ruff check . && uv run ruff format .   # リントと整形（1 行 160 字まで）
uv run mypy                                   # 型チェック
uv run pytest                                 # テスト
(cd web && npm run check && npm test)         # ページの型チェックとテスト（Vitest）
```

パッケージ内の import は相対で書く（`from . import llm`、`from ..stretch import Stretch`）。`tests/test_imports.py` で検査している。

## 既知の制限

- 回答を待つ間に話し続けると、Sonic が同じ質問をもう一度 Opus に問い合わせることがある（両方に回答が返る）。
- Sonic は入力された音声で応答を止める。この感度を下げる設定はないため、受信済みの音声は最後まで再生する。再生を止めるのは、再生中に 0.7 秒以上続く発声があったときと、Sonic が再生中に聞き取った発言が 6 文字以上だったとき。
- Entra ID との連携は未対応（[docs/site.md](docs/site.md)、[docs/cognito.md](docs/cognito.md)）。
- 部屋は Runtime のセッションごとに分かれるため、新しい部屋ではコンテナの起動を待つ。起動はページを開いた時点で始まるので、会話を始めるまでに 3〜4 秒あれば待ち時間は出ない（[docs/rooms.md](docs/rooms.md)）。
