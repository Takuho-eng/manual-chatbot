# マニュアルチャットボット

Google ドキュメントのマニュアルを元に、Claude が社内からの質問に答える Web チャットです。

- Google アカウントでログインし、スプレッドシートの `users` シートに載っている人だけが使えます
- 回答はマニュアルの内容だけに基づきます。マニュアルにない質問は記録して Discord に通知します
- 管理者は通知のリンクから回答を入力でき、回答は n8n に送られます（Google ドキュメントへの追記とメール返信は n8n 側の処理）

構成は Flask の 1 ファイル（`app.py`）と HTML 3 枚で、Cloud Run（asia-northeast1）で動かしています。

```
ブラウザ ──Google OAuth──▶ Cloud Run (app.py)
                             ├─ Google Docs API   … マニュアル本文を取得（キャッシュあり）
                             ├─ Google Sheets API … users / log / question_log
                             ├─ Claude API        … 回答の生成
                             ├─ Discord Webhook   … マニュアル未掲載の質問を通知
                             └─ n8n Webhook       … 管理者の回答を送信
```

## 環境変数

| 変数 | 必須 | 既定値 | 内容 |
|---|---|---|---|
| `SECRET_KEY` | ◯ | `change-this-in-production` | Flask セッションの署名鍵。**必ず長いランダム文字列に変更**（例: `python -c "import secrets; print(secrets.token_urlsafe(48))"`） |
| `GOOGLE_CLIENT_ID` | ◯ | | Google OAuth クライアント ID（ログイン用） |
| `GOOGLE_CLIENT_SECRET` | ◯ | | Google OAuth クライアントシークレット |
| `GOOGLE_DOC_ID` | ◯ | | マニュアルの Google ドキュメント ID（URL の `/d/` と `/edit` の間） |
| `SPREADSHEET_ID` | ◯ | | ユーザー管理・ログ用スプレッドシートの ID |
| `CLAUDE_API_KEY` | ◯ | | Anthropic の API キー |
| `GOOGLE_CREDENTIALS_JSON` | | | サービスアカウント鍵 JSON を **base64 エンコード**した文字列 |
| `GOOGLE_CREDENTIALS_FILE` | | `credentials.json` | サービスアカウント鍵ファイルのパス（ローカル開発向け） |
| `ADMIN_EMAILS` | | （なし） | `/admin/answer` を使える管理者のメール。カンマ区切り。**未設定だと誰も使えません** |
| `DISCORD_WEBHOOK_URL` | | | 未掲載質問の通知先。未設定なら通知しません |
| `N8N_WEBHOOK_URL` | | | 管理者の回答の送信先。未設定だと回答フォームはエラーを表示します |
| `CLAUDE_MODEL` | | `claude-sonnet-4-6` | 使用する Claude のモデル |
| `CACHE_DURATION` | | `3600` | マニュアル本文をキャッシュする秒数 |
| `PORT` | | `8080` | 待ち受けポート（Cloud Run が自動で設定） |

### Google 認証情報の選ばれ方

`app.py` は次の順に探します。

1. `GOOGLE_CREDENTIALS_JSON`（base64 の鍵 JSON）
2. `GOOGLE_CREDENTIALS_FILE` のファイル
3. 実行環境の既定の認証情報（Cloud Run ならサービスにアタッチしたサービスアカウント）

Cloud Run では 3 を使うのがおすすめです。鍵ファイルを作らずに済み、漏えいの心配がありません。

使うサービスアカウントには次の共有が必要です（サービスアカウントのメールアドレスに共有）。

- マニュアルの Google ドキュメント：**閲覧者**
- スプレッドシート：**編集者**（ログを追記するため）

また GCP プロジェクトで **Google Docs API** と **Google Sheets API** を有効にしてください。

### マニュアル（Google ドキュメント）の注意

- ネイティブの Google ドキュメントである必要があります。Word や PDF は「Google ドキュメントとして保存」してから ID を使ってください
- 段落・表・目次の文字を読みます。画像の中の文字は読めません
- 本文は `CACHE_DURATION` 秒キャッシュされます。すぐ反映したいときは画面の「マニュアル更新」（`POST /refresh-manual`）を使ってください
- 読めないときは `/status` の `manual_error` に理由が出ます（ID 違い・共有漏れ・形式違いなど）

## スプレッドシートのシート構成

`SPREADSHEET_ID` のスプレッドシートに、次の名前のシートを 3 つ用意します（シート名は完全一致）。1 行目は見出し行にして構いません。

### `users`（利用許可リスト）

ログイン時に A 列にメールがあるかを確認します（大文字小文字は無視）。

| 列 | 内容 | 例 |
|---|---|---|
| A | メールアドレス | `yamada@example.com` |
| B | 氏名（`log` シートに記録される） | 山田 太郎 |

### `log`（全ての質問と回答）

質問のたびにアプリが 1 行追記します。

| 列 | 内容 |
|---|---|
| A | 日時（`YYYY/MM/DD HH:MM`） |
| B | メールアドレス |
| C | 氏名（`users` の B 列） |
| D | 質問 |
| E | 回答 |

### `question_log`（マニュアル未掲載の質問）

Claude の回答に「マニュアルには記載がありません」が含まれたときにアプリが追記します。

| 列 | 内容 |
|---|---|
| A | 日時 |
| B | メールアドレス |
| C | 質問 |
| D | 状態（追記時は `未回答`） |
| E | 回答（追記時は空。n8n 側で更新する想定） |

> 日時はサーバーの時刻で記録されます。Cloud Run の既定は UTC なので、日本時間にしたい場合は Cloud Run の環境変数に `TZ=Asia/Tokyo` を設定してください。

## Discord 通知

`DISCORD_WEBHOOK_URL` を設定すると、マニュアル未掲載の質問が来るたびに次の内容を投稿します。

- 質問者のメール、質問内容、日時
- 回答フォームへのリンク（`/admin/answer?email=…&question=…`。質問者と質問が入力済み）

Webhook URL は Discord のチャンネル設定 →「連携サービス」→「ウェブフック」で作成します。

> 注意: 回答フォームのリンク先 URL は現在 `app.py` に Cloud Run の URL がそのまま書かれています。サービス名やリージョン、プロジェクトを変えた場合は `notify_discord()` 内の URL も直してください。

## 管理者の回答と n8n Webhook

1. 管理者（`ADMIN_EMAILS` に載っている人）が Discord のリンクから `/admin/answer` を開きます。ログインしていない人はトップへ、管理者でない人には 403 を返します
2. 回答を入力して送信すると、アプリは `N8N_WEBHOOK_URL` に次の JSON を POST します

```json
{
  "email": "質問者のメールアドレス",
  "question": "質問内容",
  "answer": "管理者が入力した回答"
}
```

- `Content-Type: application/json`、タイムアウト 15 秒
- n8n が **2xx** を返したときだけ「送信完了」を表示します。接続できない・2xx 以外のときはエラーを表示し、入力内容を残したままフォームに戻ります
- n8n 側では、Webhook ノードを **POST** で受け、処理が終わってから応答する設定（Respond: When Last Node Finishes など）にすると、失敗が管理者に伝わります

n8n のワークフローに期待している処理:

- マニュアルの Google ドキュメントに Q&A を追記する
- 質問者に回答をメールで送る
- （任意）`question_log` の該当行の状態を更新する

マニュアルに追記された内容は、キャッシュが切れる（既定 1 時間）か「マニュアル更新」を押すとチャットに反映されます。

## Cloud Run へのデプロイ

前提: `gcloud` がインストール済みで、対象プロジェクトにログイン済みであること。

### 1. 初回の準備

```bash
PROJECT_ID=your-project-id
REGION=asia-northeast1
SA=manual-chatbot@${PROJECT_ID}.iam.gserviceaccount.com

gcloud config set project $PROJECT_ID
gcloud services enable run.googleapis.com cloudbuild.googleapis.com \
  docs.googleapis.com sheets.googleapis.com secretmanager.googleapis.com

# 実行用サービスアカウント（このメールにドキュメントとスプレッドシートを共有する）
gcloud iam service-accounts create manual-chatbot
```

秘密の値は Secret Manager に入れておくと安全です。

```bash
printf '%s' 'ランダムな文字列' | gcloud secrets create SECRET_KEY --data-file=-
printf '%s' 'sk-ant-...'     | gcloud secrets create CLAUDE_API_KEY --data-file=-
printf '%s' '...'            | gcloud secrets create GOOGLE_CLIENT_SECRET --data-file=-
printf '%s' 'https://discord.com/api/webhooks/...' | gcloud secrets create DISCORD_WEBHOOK_URL --data-file=-
printf '%s' 'https://your-n8n/webhook/...'         | gcloud secrets create N8N_WEBHOOK_URL --data-file=-

for s in SECRET_KEY CLAUDE_API_KEY GOOGLE_CLIENT_SECRET DISCORD_WEBHOOK_URL N8N_WEBHOOK_URL; do
  gcloud secrets add-iam-policy-binding $s \
    --member=serviceAccount:$SA --role=roles/secretmanager.secretAccessor
done
```

### 2. デプロイ

リポジトリのルートで実行します（`Dockerfile` からビルドされます）。

```bash
gcloud run deploy manual-chatbot \
  --source . \
  --region $REGION \
  --service-account $SA \
  --allow-unauthenticated \
  --set-env-vars "GOOGLE_CLIENT_ID=xxxx.apps.googleusercontent.com,GOOGLE_DOC_ID=xxxx,SPREADSHEET_ID=xxxx,ADMIN_EMAILS=admin@example.com,TZ=Asia/Tokyo" \
  --set-secrets "SECRET_KEY=SECRET_KEY:latest,CLAUDE_API_KEY=CLAUDE_API_KEY:latest,GOOGLE_CLIENT_SECRET=GOOGLE_CLIENT_SECRET:latest,DISCORD_WEBHOOK_URL=DISCORD_WEBHOOK_URL:latest,N8N_WEBHOOK_URL=N8N_WEBHOOK_URL:latest"
```

`--allow-unauthenticated` はログイン画面を誰でも開けるようにするためです。チャットの利用はアプリ側の Google ログインと `users` シートで制限されます。

2 回目以降、コードだけ更新するときは `gcloud run deploy manual-chatbot --source . --region $REGION` で設定は引き継がれます。環境変数だけ変えるときは `gcloud run services update manual-chatbot --region $REGION --update-env-vars KEY=VALUE` を使います。

### 3. Google OAuth の設定

GCP コンソールの「API とサービス」→「認証情報」で OAuth クライアント（ウェブアプリケーション）を作り、**承認済みのリダイレクト URI** に次を登録します。

```
https://<Cloud Run の URL>/auth/callback
```

アプリは `ProxyFix` で Cloud Run の HTTPS を認識するので、`https://` の URI を登録すれば動きます。

### 4. 動作確認

- `https://<Cloud Run の URL>/status` で `manual_chars` が 0 より大きく、`manual_error` が `null` であること
- `users` シートに載せたアカウントでログインし、質問できること
- マニュアルにない質問をして、`question_log` への追記と Discord 通知が来ること
- 管理者で `/admin/answer` から回答を送り、n8n 側で処理されること

## ローカルで動かす

```bash
pip install -r requirements.txt
export SECRET_KEY=dev GOOGLE_CLIENT_ID=... GOOGLE_CLIENT_SECRET=... \
       GOOGLE_DOC_ID=... SPREADSHEET_ID=... CLAUDE_API_KEY=...
# サービスアカウント鍵を credentials.json として置く（.gitignore 済み）か、
# gcloud auth application-default login で自分のアカウントを使う
python app.py
```

OAuth クライアントに `http://localhost:8080/auth/callback` もリダイレクト URI として追加してください。

## 秘密情報の扱い

- API キー・OAuth シークレット・Webhook URL・サービスアカウント鍵は **リポジトリに入れない** でください。`.gitignore` で `*.json`・`.env`・`.env.yaml` は除外済みです
- Discord と n8n の Webhook URL は、知っている人なら誰でも投稿できる「鍵」です。漏れたら作り直してください
