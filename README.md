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
        Nova["nova/<br/>会話の制御・ストリームの更新<br/>会議モード・相づち・履歴"]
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
- **チャットと添付**：通話画面の発言の欄は文字のチャットを兼ねる。Opus は読み上げる回答とは別に、ツール `write_chat` で Markdown（表、コード、手順）をチャットに書く。`--sonic` か `--live` に `--files DIR` を付けると、利用者はページからファイルを添付でき、Opus は `read_file` でテキストと画像を読み、`attach_file` でファイルを添付する。`--code-interpreter` を付けると、Opus は `run_script` で Python のスクリプトを AgentCore Code Interpreter で実行する。指定した添付は実行環境の `in/` に置かれる。スクリプトの出力先は実行ごとのディレクトリ（`out/1`、`out/2`、…。スクリプトには変数 `OUT` で渡す）。そこに書かれたファイルは自動では添付されず、Opus が `attach_file` にパスを指定したものだけが会話に添付される。実行環境のセッションは部屋ごとに 1 つで、最初の実行で開始し、会話が終わると停止する。チャットへの書き込みと添付は会話の履歴に記録し、Opus に渡す書き起こし、新しいストリームへの履歴、要約、あとから部屋に入ったページへの表示に含める。ファイルの置き場はインターフェース（[files.py](duplex_voice/files.py) の `Store`）で、実装は 2 つ。`--files DIR` はローカルのディレクトリ（`Local`）で、ページはこのサーバーを通して送受信する。`--files s3://BUCKET[/PREFIX]` は S3 のバケット（`S3`）で、ページはサーバーが署名した URL で S3 と直接送受信する。どちらでも、ページは WebSocket でアップロード先と表示用の URL を受け取り、そこへフォームで送信する。S3 では、アップロードは `incoming/` に届き、ページが送信完了を伝えた時点で `kept/` に移す。表示用の URL の有効期間は最長 1 時間で、署名に使った認証情報の期限を超えない。ページは、添付を開くときと画像の読み込みに失敗したときに、WebSocket（`file.link`）で新しい URL を取得する。バケットには、ページのオリジンからの POST を許可する CORS の設定が必要。ページが画像として表示するのは PNG、JPEG、GIF、WebP だけで、それ以外はダウンロードのリンクにする。表示した画像は、クリックするとページ上に拡大表示する。チャットの Markdown に含まれる画像は描画しない（描画すると、Opus が読んだ内容に誘導されて書いた URL へページが自動で要求を送るため）。上限は 1 件 10 MB、1 つの会話で 50 件。ページが受け取ったアップロード先は 120 秒で無効になる。`--runtime` と併用できるのは `s3://` の置き場だけ。Runtime へのデプロイ（[files.tf](deploy/terraform/files.tf)）では、バケット、CORS、保存期間（既定 7 日）、ロールの権限を作成し、`--files s3://… --code-interpreter` を付けて起動する。
- **Amazon Transcribe**：同じ音声を並行して書き起こす（`--sonic-transcribe`）。Sonic の認識結果と異なる場合は、両方を Opus に渡す。
- **会議モード**（`--sonic-gate 名前,別名,...`）：Transcribe が名前を検出したときだけ、その発言を先頭から Sonic に入力する。やりとりが終わると、Sonic は待機に戻る。ページのスイッチで会話中に切り替えられる。
- **部屋**：同じ URL（`?room=…`）を開いた利用者は同じ会話に参加する。Sonic に入力するのは一度に 1 人の音声で、参加者どうしの音声はサーバー経由で互いのページに転送する。`--sonic-gate` の名前を設定している場合、2 人目が初めて参加したときに会議モードに切り替わる。ミュートにも対応している。詳細は [docs/rooms.md](docs/rooms.md)。
- **キャラクター**：会話の画面に枠（iframe）を置き、その中に、話者のキャラクターとその居場所を描くページを表示する。アプリに含まれるページは、小さな部屋とキャラクター（丸い姿）。発言は、枠の上に重ねた吹き出しに表示する。キャラクターは会話中も自分の活動を続け、どこで何をしていてもそのまま話す。相手のすぐ前に移動するのは、動作 `face` が指定されたときだけ。どの構成でも、発話のたびに Claude Haiku が直前のやりとりを読み、該当する場合だけ動作と表情を決める（「お茶淹れてくるね」ならお茶を淹れる）。Opus への問い合わせ中は机へ移動する。動作はそれぞれ 1 つの場所に属し、動作を指定するとキャラクターはその場所へ移動する。Nova Sonic の構成では、Sonic にもツール `do_action` を渡す。操作（部屋のページでは動作と表情）のそれぞれについて、Sonic がそのターンに `do_action` で指定したものは Sonic の指定に従い、指定しなかったものは Haiku が決める。Sonic には会話の途中で応答を伴わずに文脈を追加する入力がないため、Sonic にツール `look_around` も渡し、いま何をしているか、直前まで何をしていたかを聞かれたら答える前に呼ぶよう指示する。結果は、キャラクターに起きた出来事のうち Sonic にまだ伝えていない分すべての記録（開始時の状態も 1 件として扱う）と、操作ごとの最後の内容で、`do_action` の結果にも同じものを含める。Nova Sonic の構成では、キャラクターが自分から別の動作を始めたとき、Sonic に最後に伝えてから起きた出来事と操作ごとの最後の内容（`look_around` の結果と同じ内容）を `<system-reminder>` で囲んだ文字として Sonic に入力する。Sonic は会話の途中の文字の入力を利用者の発言として扱い、音声で応答するため、出来事について自分の言葉で一言話す。入力するのは、利用者が一度は発言していて、誰も話していない状態が 4 秒以上続き、Opus への問い合わせとその回答の発話が済んでいて、出来事の前回の入力から 60 秒以上たっている場合だけで、その時点で入力しなかった出来事は、次に入力するときの内容に含まれる。この発話は Haiku による動作の決定にも、Opus に問い合わせていない質問の検出にも使わず、ページには待ち時間を表示しない。会話で起きたことは、起きた順に 1 つの履歴に記録する。記録するのは、発言（ターン）と、キャラクターに起きた出来事（行った操作とその理由、発言を聞いた時刻と話した時刻、Opus への問い合わせ）。ページに送る操作の列、新しいストリームへの履歴、Haiku による要約、Opus に渡す書き起こしは、いずれもこの履歴から求める。履歴、要約、書き起こしには、各発言のあと次の発言までにキャラクターが始めた動作を、理由（発話や `do_action` に応じたもの、自分から始めたもの、Opus への問い合わせによるもの）を問わず含め、最初の発言には、それより前に始めた動作も含める。新しいストリームにはそれまでの動作が履歴として伝わるため、ストリームの更新後の `look_around` の結果に含まれる出来事は、新しいストリームに渡す履歴を読んだ時点よりあとに起きた分だけ。まだ誰も発言しておらず、履歴を渡さずに開いたストリームでは、それまでの出来事をすべて含める。要約済みの古いターンの動作は、発言と同じく、要約に残った分だけが新しいストリームに伝わる。音声モデルを使わない構成では、応答を書く Haiku への入力に、利用者の発言とあわせて操作ごとの最後の内容を含める。会話の記録、キャラクター、Opus への問い合わせは、どの構成でもサーバーの同じ部品（[talk.py](duplex_voice/talk.py)）が保持する。各構成は、聞いた発言、これから話す発言、ツールの呼び出し、問い合わせの開始と終了をこの部品に通知する。行う操作はここで決め（[character.py](duplex_voice/character.py)）、ページは通知された操作を描画する。キャラクターについてサーバーが保持するのは、会話の履歴に記録した出来事だけで、操作ごとの最後の内容、次に動作を選ぶ時機、Sonic に伝える出来事の記録は、すべて履歴から求める。動作は、自分から始めたものは定義が指定する時間（部屋のページでは 14〜20 秒）、発話に応じたものと Opus への問い合わせによるものは会話が 15 秒途切れるまで続け、そのあと別の動作を自分から始める。部屋では全員のページに同じ状態を表示する。GPT-Live が Opus に問い合わせるときは、サーバーが保持している記録（部屋の出来事を含む）を Opus に渡す。
- **枠のページと定義**：枠に表示するページは、ブラウザーにそのまま配信するファイルの集まり。アプリに含まれるのは部屋のページ 1 つ（[duplex_voice/pages](duplex_voice/pages)）で、会話はその複製から始まる（下の「会話ごとのページ」）。ページごとに定義（`definition.json`）を持つ。定義の内容は、音声モデルの指示に入れる説明、Haiku への指示に入れる説明、操作の一覧（名前、引数、出来事の記録に書く文）、会話がないときにサーバーが選ぶ操作と継続時間、Opus への問い合わせ中に行う操作、開始時の状態。記録に書く文を持たない操作（部屋のページでは表情）は、ページに送るが記録しない。サーバーが読むのは定義だけで（[pages.py](duplex_voice/pages.py)）、ツール `do_action` の入力、Haiku への指示、出来事の記録の文を定義から作る。サーバーは、行った操作を時刻（会話の開始からの秒数）つきで全員のページに送り、あとから入ったページにはそれまでの操作をすべて送る。ページは、受け取った操作と時刻から描画する内容を求める（部屋のページでは、歩いている途中の位置、表情を続ける時間）。アプリに含まれる部屋のページは、three.js で 3D として描画する。部屋（床、壁、家具、動作ごとの場所）とキャラクター（部品の形と、状態ごとの動き）をデータとして持ち（`plan.js`、`creature.js`）、`room.js` がそれを組み立てて動かす。three.js は、ビルド時にグローバル `THREE` を定義する 1 つのスクリプトにまとめる（`lib/three.js`）。枠に表示するページは、アプリのページとは別のオリジンから配信する。アプリのページは CSP の `frame-src` で、枠が読み込む先をそのオリジンに限り、自分のオリジンは含めない。サーバーはアプリのページに `frame-ancestors 'none'` を付けて配信する。枠の中のページは、アプリのページ、その保存領域、Cookie を参照できず、枠をアプリのページへ移動させることもできない。ビルドしたアプリのページは、スクリプト、スタイル、画像の読み込み元と通信先（`fetch`、WebSocket）も自分のオリジンに限る（スクリプトはインラインなし、worker は禁止）。`--files s3://` を指定したときは、サーバーが通信先と画像の読み込み元にそのバケットを加える。Runtime に直接接続するページには、`scripts/build_page.sh` が Cognito、Runtime、バケットと、枠の読み込み先を加える。アプリのページは `postMessage` で枠に出来事を渡し（枠の側の受け取りは [stage.js](duplex_voice/pages/stage.js)）、枠からは何も受け取らない。発言の内容は枠に渡さず、声が話し始めた時刻と長さ、発言を聞いた時刻、割り込みで声が止まった時刻だけを渡す。
- **会話ごとのページ**：枠のページは会話ごとに持つ。置き場は `--pages` で指定する（ディレクトリか `s3://バケット/プレフィックス`。既定はディレクトリ `pages`）。会話の開始時に表示するのは、その会話で最後に表示したページで、まだなければ、アプリに含まれる部屋のページを下書きとして複製して表示する。`--live` か `--sonic` の構成では、会話の中でページを書き換え、表示中のページと入れ替える。書くのは、会話ごとに 1 つ起動するページ担当のエージェント（Opus、[writer.py](duplex_voice/writer.py)）で、調べものに答える Opus とは別に、会話と並行して動く。依頼の経路は 2 つ。Nova Sonic はツール `ask_builder` で直接依頼する。GPT-Live は Opus に委任し、Opus がツール `ask_builder` で依頼する。どちらも依頼を渡した時点で結果が返り、音声モデルは会話を続ける。エージェントが作業中に届いた依頼は、新しい作業を始めずに、エージェントが次にモデルを呼ぶ時点の入力に追加する。エージェントは会話が終わるまで保持し、それまでの作業の内容を次の依頼に引き継ぐ。文脈がモデルの上限に近づくと、古い部分を要約に置き換える。エージェントのツールは、下書きのファイルを読み書きする `read_page_file`、`write_page_file`、`edit_page_file`、下書きをアプリに含まれる部屋のページに戻す `reset_page`、下書きを表示する `show_page`。下書きは会話ごとのディレクトリに置き、最初の内容はアプリに含まれる部屋のページのファイル一式。エージェントには、依頼の内容にかかわらず現在のページを出発点とするよう指示する。依頼に必要な変更だけを行い、依頼に含まれない部分（以前の依頼で加えたものを含む）は残す。別の場所やキャラクターの依頼でも、ページの構成（データ、それを描画するコード、3D）は残し、データを置き換える。最初の状態に戻す依頼では `reset_page` を呼ぶ。下書きには、ページのファイルのほかに `notes.md`（ページの内容、ファイルの分担、決めたこと、残っている依頼）を置き、エージェントが変更のたびに更新する。作業の内容を保持していないエージェント（サーバーの再起動後、文脈を要約したあと）は、これを読んで作業を続ける。`notes.md` は表示と配信の対象に含めない。`show_page` は定義を検査し、使えない場合は理由をエージェントに返す。使える場合は下書きを番号つきのディレクトリに複製し、会話にいる全員の枠をそのページに切り替える。表示したあとの下書きの変更は、次の `show_page` まで表示に反映しない。作業を終えたエージェントの報告は、音声モデルに文字として渡す（Nova Sonic には次のツール結果に添える）。切り替えたあと、サーバーは新しい定義で操作を受け付け、Nova Sonic には、発話のない時点で新しいストリームを開いて新しい説明とツールを渡す。GPT-Live には、説明を文字として入力する。ページが描画に失敗しても、サーバーには通知されない。利用者が会話で伝え、エージェントがファイルを読み直して修正する。会話ごとのページは、アプリのページとは別のオリジン（`--pages-origin`、既定は `--port` の次のポート）で配信する。枠は `sandbox="allow-scripts allow-same-origin"` で、ページは自分のオリジンのファイルだけを読み込める（配信時の CSP が、スクリプト、スタイル、画像、通信の先を自分のオリジンに限り、worker と WebRTC を禁止する）。このオリジンは、ページのファイルのほかに、枠の側の受け取り（`stage.js`）と three.js（`lib/three.js`）を、ページから見た相対パス `../stage.js`、`../lib/three.js` で配信する。ページのアドレスは、ディレクトリごとの秘密の値と部屋の名前から作る。会話ごとのページはすべて同じオリジンに属し、保存領域を共有する。`s3://` を指定した場合は、下書きと表示用の複製を S3 に書き、サーバーは配信しない。配信は `--pages-origin` に指定したオリジン（CloudFront、[docs/site.md](docs/site.md)）が行い、同じ CSP を応答ヘッダーとして付ける。`--runtime` では `s3://` の指定が必要。
- **エンジンの差し替え**：部屋の会話（記録、キャラクター、Opus への問い合わせ、ページとの通信）は、エンジンに依存しない。エンジンごとの処理は [speaker.py](duplex_voice/speaker.py) のインターフェースの実装に置く（Nova Sonic は [nova/sonic.py](duplex_voice/nova/sonic.py)、GPT-Live は [live.py](duplex_voice/live.py) の `Live`、音声モデルを使わない構成は [conversation.py](duplex_voice/conversation.py)）。エンジンにない機能は、実装の内部で別の方法に置き換えるか、開始時に断る。
- **再生の通知**：サーバーは音声を単位（発言ごと）に区切って送り、ページは各単位について、再生を始めた時点と再生し終えた時点をサーバーに通知する。割り込みで再生が始まらなかった発言は、記録から除く。GPT-Live の音声は発言との対応がわからないため、単位に区切らない。
- **音声モデルを使わない構成**（フラグなし）：発話の区切りの検出、認識（Whisper か Transcribe）、応答（Claude Haiku、必要なら Opus）、音声合成（VOICEVOX か Polly）をサーバーが組み合わせ、部屋の会話のエンジンとして動かす。発話の短い切れ目ごとに応答の下書きを作り、発話が終わると句ごとに音声を送る。履歴には、ページが再生を始めた句までを残す。応答の再生中に利用者が話し始めると、ページの再生を保留し、発話として確定したら残りを破棄する。会議モードは使えない。
- **GPT-Live**（`--live`）：部屋の会話のエンジンとして動く。履歴と要約は開始時に渡し、Opus の回答は届いた順に渡す。キャラクターは Haiku が動かす。会議モードと VOICEVOX による読み上げは使えない。音声の経路は 2 つ。WebSocket では、ページとサーバー、サーバーと GPT-Live の間を音声が通る。WebRTC では、音声はページと GPT-Live の間を直接通る。この場合、サーバーはページの offer（SDP）でセッションを開始して answer をページに返し、同じセッションに 2 本目の接続（`/attach`）をつないで、書き起こしの受信と、Opus の回答や出来事の追記を行う。WebRTC では参加者どうしの音声を転送できないため、ページに部屋の欄を表示しない。
- **ストリームの更新**：Sonic の接続は 8 分が上限。6 分半を過ぎたら会話の切れ目で新しいストリームに切り替え、履歴を引き継ぐ。履歴が長くなると Claude Haiku が要約する。

## ローカルで動かす

```bash
uv sync
(cd web && npm ci && npm run build)   # ページをビルドする（出力先は duplex_voice/web/。Node 22.12 以上）
# VOICEVOX エンジンを 127.0.0.1:50021 で起動しておく
.venv/bin/python -m duplex_voice --sonic --sonic-voice voicevox \
    --sonic-transcribe --web-search --aws-profile PROFILE
```

http://127.0.0.1:8787 を開く。ページを変更しながら確認するときは、サーバーを起動したまま `cd web && npm run dev` で Vite から配信する（サーバーの URL は `DUPLEX_SERVER` で指定。既定は `http://127.0.0.1:8787`。会話ごとのページのオリジンは `DUPLEX_PAGES` で指定。既定はサーバーの次のポート）。

- AWS（東京）：Bedrock の Nova 2.5 Sonic、Transcribe、AgentCore の Web 検索を使える認証情報が必要。`--code-interpreter` には AgentCore Code Interpreter（`StartCodeInterpreterSession`、`InvokeCodeInterpreter`、`StopCodeInterpreterSession`）の権限も必要。`--aws-profile`（未指定なら `AWS_PROFILE` か既定）のプロファイルを botocore が読み込む（`aws login`、SSO にも対応）。
- Claude：既定は Anthropic の API（`ant auth login` か `ANTHROPIC_API_KEY`）。`--claude bedrock` で Bedrock 経由になる。
- `--live` には OpenAI の API キーが必要（`OPENAI_API_KEY` か、macOS のキーチェーン項目 `duplex-voice-openai`）。
- フラグの一覧は `python -m duplex_voice --help`。

## AWS で動かす

```mermaid
flowchart LR
    Browser["ブラウザー<br/>build/page を静的に配信"] -- "ログイン" --> Cognito
    Browser -- "トークン付き WebSocket<br/>と /invocations" --> FrontJWT
    Script["スクリプト<br/>room_client.py"] -- "SigV4 署名付き" --> FrontIAM

    subgraph AWS["AWS"]
        Cognito["Cognito<br/>ユーザープール"]
        subgraph RuntimeJWT["AgentCore Runtime（JWT 認証）：利用者向け"]
            FrontJWT["エンドポイント<br/>トークンを検証し、<br/>セッションで振り分ける"] --> AppJWT["コンテナ：アプリ本体<br/>部屋 1 つにつき 1 つ"]
        end
        subgraph RuntimeIAM["AgentCore Runtime（IAM 認証）：スクリプトでの確認用"]
            FrontIAM["エンドポイント<br/>署名を検証し、<br/>セッションで振り分ける"] --> AppIAM["コンテナ：アプリ本体<br/>部屋 1 つにつき 1 つ"]
        end
        subgraph Services["利用するサービス"]
            Sonic["Nova 2.5 Sonic"]
            Transcribe["Transcribe"]
            Bedrock["Claude (Bedrock)"]
            Search["AgentCore Web Search"]
            Lambda["Lambda: VOICEVOX<br/>関数 URL (AWS_IAM)"]
        end
        ECR["ECR"]
    end

    FrontJWT -. "公開鍵で署名を検証" .-> Cognito
    AppJWT --> Services
    AppIAM --> Services
    ECR -. "同じイメージ (Dockerfile.slim)" .-> RuntimeJWT
    ECR -.-> RuntimeIAM
    ECR -. イメージ .-> Lambda
```

- **AgentCore Runtime**：AWS が運用するエンドポイントと、その背後のコンテナで構成される。エンドポイントが認証を行い、セッション ID でコンテナに振り分ける。コンテナがアプリ本体（`deploy/Dockerfile.slim`）で、`--runtime` を付けると Runtime の仕様（ポート 8080、`/ping`、`/invocations`、`/ws`）で動く。セッションは部屋ごとなので、部屋 1 つにコンテナ 1 つ。部屋の状態はそのコンテナのメモリにある。
  - 同じイメージで Runtime を 2 つ動かしている。1 つの Runtime が受け付ける認証は、JWT と SigV4 のどちらか一方のため。コンテナは Runtime ごとに別なので、ページとスクリプトで同じ部屋名を使っても同じ会話にはならない。
  - **JWT 認証**（`deploy/terraform/cognito.tf`）：利用者向け。ページが Cognito でログインし、トークンを付けて直接接続する。
  - **IAM 認証**（`deploy/terraform/main.tf`）：スクリプトでの確認用。AWS の認証情報で署名する。
- **ページ**：`scripts/build_page.sh` が、ページ一式と `runtime.json`（Runtime と Cognito の設定）を `build/page/` に生成する。`deploy/site.sh` がこれを CloudFront のサイトに置く（[docs/site.md](docs/site.md)、[direct.ts](web/src/direct.ts)）。localhost からは配信できない（ログインの戻り先がサイトだけのため）。
- **サイト**：アプリのページと、会話ごとのページを、Cognito でログインした人にだけ配信する（`deploy/terraform/site.tf`）。Terraform の変数 `site_domain` にドメインを指定する。
- **Cognito**：ユーザーは管理者が作成する。セルフサインアップは無効（[docs/cognito.md](docs/cognito.md)）。
- **Lambda**：VOICEVOX のエンジンだけを動かす（`deploy/Dockerfile.voicevox-lambda`）。公式イメージに Lambda Web Adapter を追加したもので、関数 URL を署名付きで呼び出す。arm64、メモリ 10GB、4 スレッド。応答はストリーミングで返す。

```bash
export AWS_PROFILE=PROFILE TF_VAR_profile=PROFILE                                    # 使用する AWS CLI のプロファイル
cd deploy/terraform
terraform init
terraform apply -target=aws_ecr_repository.app -target=aws_ecr_repository.voicevox   # 1. イメージのリポジトリ
../push.sh v1 && ../push-voicevox.sh                                                 # 2. イメージのビルドとプッシュ
aws transcribe create-vocabulary --vocabulary-name duplex-voice-names --language-code ja-JP --phrases ずんだもん   # 3. 会議モードの名前のカスタム語彙
terraform apply -var image_tag=v1                                                    # 4. ロール、Lambda、Runtime、Cognito、サイト
POOL=$(terraform output -raw user_pool_id)
aws cognito-idp admin-create-user --user-pool-id "$POOL" --username NAME --message-action SUPPRESS
read -rs PASSWORD   # 入力は画面にもシェルの履歴にも残らない
aws cognito-idp admin-set-user-password --user-pool-id "$POOL" --username NAME --password "$PASSWORD" --permanent   # 5. ユーザーの作成
cd ../.. && deploy/site.sh                                                           # 6. ページをビルドしてサイトに置く
```

- 手順 4 の前に、エッジの関数のビルドと、ドメインの委任（NS レコードの登録）が必要（[docs/site.md](docs/site.md) の手順）。
- イメージのタグは毎回変える（`v2`、`v3`…）。同じタグでプッシュし直しても Terraform は変更を検出せず、Runtime は前のイメージのまま動く。`push.sh` と `terraform apply` のどちらにも、タグの既定値はない。
- VOICEVOX のイメージは、`push-voicevox.sh` のあとに `terraform apply` をもう一度実行すると、新しいものに切り替わる（タグではなくダイジェストで参照しているため）。
- 手順 3 の語彙が必要なのは、既定のフラグ（`app_args`）が `--transcribe-vocabulary duplex-voice-names` を渡すため。語彙がないと Transcribe を開始できず（ページに「Transcribe が切れた」と表示され、再接続を繰り返す）、会議モードで名前を呼んでも応答しない。使わない場合は `-var app_args=…` でそのフラグを外す。

`https://app.ドメイン/` を開き、手順 5 のユーザーでログインする。同じ URL（`?room=…` 付き）を開いた利用者は同じ会話に参加する。削除は `terraform destroy`。

スクリプトで確認する場合（ログインなし、IAM 認証の Runtime）は、ローカルで VOICEVOX（`http://127.0.0.1:50021`）を起動しておく。スクリプトが送る音声の合成に使う。

```bash
.venv/bin/python scripts/room_client.py --runtime "$(cd deploy/terraform && terraform output -raw runtime_arn)" --aws-profile "$AWS_PROFILE" SCRIPT.json
```

補足：

- VOICEVOX を Lambda に分けている理由：Runtime のコンテナ（2 vCPU）で動かすと、合成に音声の長さと同じかそれ以上の時間がかかる。Lambda（6 vCPU、4 スレッド）では 1 文節あたり 1〜2.5 秒で、ストリーミングで受け取ると最初の音声は 0.4〜0.7 秒で届く。`deploy/Dockerfile` は VOICEVOX をコンテナに含めた構成で、この Terraform では使わない（Terraform は常に `DUPLEX_TTS_URL` に Lambda の URL を設定するため、コンテナ内のエンジンは起動されず、`voicevox_args` も効かない）。
- しばらく使わないと、最初の応答だけ数秒遅れる（Lambda と Runtime のコールドスタート）。
- VOICEVOX の Lambda の同時実行数は `-var voicevox_lambda_concurrency=N` で制限できる（既定は -1 で、アカウントの上限まで）。予約するには、アカウントの同時実行数の上限に 100 以上の空きが必要。
- Dockerfile のベースイメージは、タグに加えてダイジェスト（`@sha256:…`）で固定している。更新するときは `docker buildx imagetools inspect イメージ:タグ` の Digest に書き換える。

Claude を Bedrock ではなく Anthropic の API で呼び出す場合（AWS アカウントで新しいモデルを使えないときなど）は、`-var claude=anthropic` を付ける。API キーは使わず、Workload Identity Federation で認証する。Runtime のロールが AWS STS から短期のトークンを取得し、SDK がそれを Anthropic のトークンに交換する（`deploy/terraform/anthropic.tf`）。変数を `deploy/terraform/terraform.tfvars`（git の管理外）に書いておくと、以降の `terraform apply` で指定が不要になる（外すと Bedrock に戻る）。

```bash
terraform apply -var claude=anthropic -target=aws_iam_outbound_web_identity_federation.sts   # 1. AWS アカウントのアウトバウンドフェデレーションを有効化
terraform output -raw sts_issuer; terraform output -raw runtime_role                         # 2. Claude Console の Workload identity > Connect workload > AWS に、
                                                                                              #    この発行者とロール（subject）、audience https://api.anthropic.com を登録する
terraform apply -var claude=anthropic -var image_tag=TAG \
  -var 'anthropic_federation={rule_id="fdrl_...",organization_id="...",service_account_id="svac_...",workspace_id="wrkspc_..."}'   # 3. Runtime を切り替える
```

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
