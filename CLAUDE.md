# CLAUDE.md

構成、起動方法、デプロイ手順、チェックのコマンドは [README.md](README.md)。ここにはこのリポジトリの決まりだけを書く。

## 言語

- ユーザーへの返答は日本語。作業中の短い進捗も含む。
- コミットメッセージ、PR、コード中のコメントは英語。README と docs/ は日本語。

## コードの書き方と依存

- `duplex_voice` 内のモジュール同士の import は相対（`from . import llm`、`from ..stretch import Stretch`）。
- 依存を追加・選定するときは最新版を使う。バージョンは記憶に頼らず調べる。例外は `pyproject.toml` の `awscrt~=0.32.0`（理由は同ファイルのコメント）。
- パッケージは PyPI や npm から直接ではなく、Takumi Guard（悪意があると判明しているパッケージを拒否するプロキシ）経由で取得する。設定は `pyproject.toml` の index と `web/.npmrc`。
- AWS のプロファイル名はコードや設定に固定せず、コミットするファイルにも実際のプロファイル名を書かない。

## ブランチ、コミット、PR

- 1 機能につき 1 ブランチ、1 PR。その機能の修正、追加、関連する実験は同じブランチに入れる。
- コミットの粒度は任意。確認なしでコミットしてよい。
- このリポジトリは試作として扱う。アプリとしての動作確認（ブラウザ、実際の音声、実際のモデルでの会話）は、変更や PR ごとには求めず、任意の時点でまとめて行う。自動チェックは毎回実行し、確認していない内容は PR の本文に書く。
- 未マージの PR に依存する変更は、スタックした PR にしてもよい。スタックにする場合は、GitHub CLI の拡張 `gh stack`（github/gh-stack）で登録する（`gh stack init 下のブランチ ... 上のブランチ`、`gh stack submit --auto`）。
- 動作や設定を変えるコミット（コード、Dockerfile、Terraform、依存）の前に、毎回、依頼がなくても別ベンダーのモデルによるレビューを受ける。
  - Claude Code のプラグイン cross-model-review（[tatat/cross-model-review](https://github.com/tatat/cross-model-review)）のスキル `cross-model-review:review` を使う。未コミットの差分を Codex CLI（使えなければ GitHub Copilot CLI）に渡してレビューさせる。
  - Claude のサブエージェントや `/code-review` では代用しない（同じモデルによるレビューになるため）。
  - プラグインがない場合は `/plugin marketplace add tatat/cross-model-review` と `/plugin install cross-model-review@cross-model-review` で入れる。CLI が使えない場合は `cross-model-review:setup` を実行する。それでも使えなければ、コミットせずにユーザーに伝える。
  - 指摘は直すか、直さない理由を示し、結果をユーザーへの報告に含める。

## ドキュメント

- README と docs/ には現在の状態だけを書く。経緯、試行の記録、日付やバージョンごとの結果、完了した計画は書かない。確認した内容は PR の本文に書く。
- ファイル一覧など、コードを見ればわかる列挙は書かない。
- 会話の文脈を残さない。指摘を受けて直すときは、指摘の文言や、それに答える注記を足さず、指摘を反映した内容に本文を書き換える。
- 文体：
  - 擬人化やくだけた表現を使わない（「Sonic に聞かせる」「コンテナを起こす」ではなく「入力する」「起動する」）。
  - 価値判断の言い切りを書かない（「〜が素直」「〜では弱い」）。していることと理由を事実として書く。
  - 文末は「です・ます」も「である」も使わない。常体と体言止め。
