# AWS で動かす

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
- **ページ**：`scripts/build_page.sh` が、ページ一式と `runtime.json`（Runtime と Cognito の設定）を `build/page/` に生成する。`deploy/site.sh` がこれを CloudFront のサイトに置く（[docs/site.md](site.md)、[direct.ts](../web/src/direct.ts)）。localhost からは配信できない（ログインの戻り先がサイトだけのため）。
- **サイト**：アプリのページと、会話ごとのページを、Cognito でログインした人にだけ配信する（`deploy/terraform/site.tf`）。Terraform の変数 `site_domain` にドメインを指定する。
- **Cognito**：ユーザーは管理者が作成する。セルフサインアップは無効（[docs/cognito.md](cognito.md)）。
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

- 手順 4 の前に、エッジの関数のビルドと、ドメインの委任（NS レコードの登録）が必要（[docs/site.md](site.md) の手順）。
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
