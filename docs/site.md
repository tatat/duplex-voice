# CloudFront での配信と認証

Cognito でログインした人にだけ配信する 2 つのサイト。定義は [deploy/terraform/site.tf](../deploy/terraform/site.tf)、エッジの関数は [deploy/edge](../deploy/edge)。変数 `site_domain` を指定したときだけ作成する。

## 構成

- **ホスト**：`site_domain` の下に 3 つ置く。
  - `app.`：アプリのページ用のサイト（外側）。現在の内容は確認用のページ。
  - `pages.`：会話で書いたページのサイト（内側）。外側のページの枠に表示する。
  - `auth.`：Cognito のログイン画面。
- **同じサイトに置く理由**：枠の中のリクエストに Cookie を付けるため。3 つのホストは同じ登録ドメインの下にあり、ブラウザーは枠のリクエストをサードパーティとして扱わない。
- **ドメイン**：`site_domain` のホストゾーンをこのアカウントに作成する。親のゾーンには、出力 `site_name_servers` を値とする NS レコードを追加する（Terraform の管理外）。
- **配信**：サイトごとに CloudFront のディストリビューションを 1 つ。配信元は非公開の S3 バケット 1 つで、サイトごとにプレフィックスを分け、バケットポリシーでディストリビューションごとに読める範囲を限る。キャッシュは無効。

## 認証

- **関数**：各ディストリビューションの viewer request に Lambda@Edge の関数を付ける（[cognito-at-edge](https://github.com/awslabs/cognito-at-edge)）。トークンの Cookie を検証し、ない場合は Cognito のログイン画面へ転送する。ログイン後、認可コードをトークンに交換して Cookie に保存する。
- **サイトごとのクライアント**：Cognito のアプリクライアントをサイトごとに分ける。内側のサイトが保持するトークンは、Runtime が受け付けるクライアント（[cognito.md](cognito.md)）のものではない。
- **Cookie**：HttpOnly、Secure、SameSite=Lax で、発行したホストだけに有効（Domain 属性なし）。ページのスクリプトからは読めない。
- **枠の中の認証**：外側でログイン済みのブラウザーが枠で内側を開くと、内側の関数が Cognito へ転送し、Cognito はログイン画面を表示せずに認可コードを返す。外側のページの CSP は、`frame-src` に内側のホストと `auth.` のホストを含める（枠が転送の途中で通過するため）。
- **戻り先**：関数は、ログイン画面へ転送するときに元のパスを Cookie に保存し、ログイン後にそのパスへ転送する。cognito-at-edge は CSRF 対策（state の nonce と PKCE）を有効にすると戻り先を保持しないため。
- **設定**：Lambda@Edge は環境変数を使えないため、ユーザープール、クライアント、nonce の署名の秘密の値を、関数のパッケージ内の `config.json` に入れる。秘密の値は Terraform の state にも入る。

## 会話で書いたページ

- **置き場**：サーバーに `--pages s3://バケット/pages --pages-origin https://pages.ドメイン` を指定すると、下書きを `pages/drafts/`、表示用の複製を `pages/shown/` に書く。内側のディストリビューションの配信元は `pages/shown/` で、下書きは配信しない。
- **応答ヘッダー**：内側のディストリビューションは、サーバーが自分で配信するときと同じ CSP、`X-Content-Type-Options`、`Referrer-Policy` を付ける（応答ヘッダーポリシー）。CSP の文字列がサーバーのものと一致することをテストで検査している。
- **Runtime**：変数 `site_pages` を true にすると、Runtime のロールにバケットの `pages/` への権限を加え、コンテナの引数に上の 2 つを加える。`--pages s3://` を受け付けるイメージが必要。

## 手順

`site_domain` は `deploy/terraform/terraform.tfvars` か `-var` で指定する。

```bash
(cd deploy/edge && npm ci && npm run build)                              # 関数を 1 ファイルにまとめる（build/edge/auth.js）
terraform -chdir=deploy/terraform apply -target=aws_route53_zone.site    # ホストゾーン。出力の NS を親のゾーンに登録する
terraform -chdir=deploy/terraform apply                                  # 残り（証明書の検証は NS の登録後に通る）
```

## 未対応

- **アプリのページ**：`app.` のサイトにアプリのページを置いていない。ローカルから配信したアプリのページの枠は内側のサイトと別サイトになり、Cookie が付かないため、会話で書いたページを表示できない。
- **枠の中での再ログイン**：外側のトークンが有効で、Cognito のログイン画面のセッションが切れている場合、枠の中でログイン画面が必要になり、表示できない（枠は `allow-forms` を持たない）。最上位のページでログインし直す経路がない。
- **Entra ID**：Cognito に外部の IdP として追加していない。
