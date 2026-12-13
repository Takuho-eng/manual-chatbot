"""
マニュアルチャットボット - 認証・ログ管理版
- Google OAuth でログイン
- Google Spreadsheet でユーザー管理・質問ログ
- マニュアル未掲載の質問を Discord に通知
"""

import os
import time
import json
import base64
import requests
from datetime import datetime
from functools import wraps
from flask import Flask, request, jsonify, send_from_directory, session, redirect, url_for
from flask_cors import CORS
from werkzeug.middleware.proxy_fix import ProxyFix
from authlib.integrations.flask_client import OAuth
from google.oauth2 import service_account
from googleapiclient.discovery import build
import google.auth
import anthropic

app = Flask(__name__)
app.wsgi_app = ProxyFix(app.wsgi_app, x_proto=1, x_host=1)
CORS(app, supports_credentials=True)

# ── 設定 ──────────────────────────────────────────
SECRET_KEY               = os.environ.get("SECRET_KEY", "change-this-in-production")
GOOGLE_CLIENT_ID         = os.environ.get("GOOGLE_CLIENT_ID", "")
GOOGLE_CLIENT_SECRET     = os.environ.get("GOOGLE_CLIENT_SECRET", "")
GOOGLE_DOC_ID            = os.environ.get("GOOGLE_DOC_ID", "")
SPREADSHEET_ID           = os.environ.get("SPREADSHEET_ID", "")   # ユーザー管理 & ログ用
CLAUDE_API_KEY           = os.environ.get("CLAUDE_API_KEY", "")
GOOGLE_CREDENTIALS_JSON  = os.environ.get("GOOGLE_CREDENTIALS_JSON", "")
GOOGLE_CREDENTIALS_FILE  = os.environ.get("GOOGLE_CREDENTIALS_FILE", "credentials.json")
DISCORD_WEBHOOK_URL      = os.environ.get("DISCORD_WEBHOOK_URL", "")
CLAUDE_MODEL             = os.environ.get("CLAUDE_MODEL", "claude-sonnet-4-6")
CACHE_DURATION           = int(os.environ.get("CACHE_DURATION", "3600"))
PORT                     = int(os.environ.get("PORT", "8080"))

app.secret_key = SECRET_KEY

SCOPES_SERVICE = [
    "https://www.googleapis.com/auth/documents.readonly",
    "https://www.googleapis.com/auth/spreadsheets",
]

_manual_cache: dict = {"content": None, "last_updated": 0}
BASE_DIR = os.path.dirname(os.path.abspath(__file__))

# ── Google OAuth 設定 ─────────────────────────────
oauth = OAuth(app)
google_oauth = oauth.register(
    name="google",
    client_id=GOOGLE_CLIENT_ID,
    client_secret=GOOGLE_CLIENT_SECRET,
    server_metadata_url="https://accounts.google.com/.well-known/openid-configuration",
    client_kwargs={"scope": "openid email profile"},
)


# ── Google サービスアカウント認証 ──────────────────
def _build_service_credentials():
    if GOOGLE_CREDENTIALS_JSON:
        creds_dict = json.loads(base64.b64decode(GOOGLE_CREDENTIALS_JSON))
        return service_account.Credentials.from_service_account_info(
            creds_dict, scopes=SCOPES_SERVICE
        )
    if os.path.exists(GOOGLE_CREDENTIALS_FILE):
        return service_account.Credentials.from_service_account_file(
            GOOGLE_CREDENTIALS_FILE, scopes=SCOPES_SERVICE
        )
    credentials, _ = google.auth.default(scopes=SCOPES_SERVICE)
    return credentials


# ── Spreadsheet：ユーザー認証チェック ─────────────
def is_authorized_user(email: str) -> bool:
    """Sheet1「users」のA列にメールが存在するか確認"""
    try:
        creds = _build_service_credentials()
        service = build("sheets", "v4", credentials=creds)
        result = service.spreadsheets().values().get(
            spreadsheetId=SPREADSHEET_ID,
            range="users!A:A",
        ).execute()
        rows = result.get("values", [])
        emails = [row[0].strip().lower() for row in rows if row]
        return email.strip().lower() in emails
    except Exception as e:
        print(f"[ERROR] ユーザー認証チェック失敗: {e}", flush=True)
        return False

def get_user_name(email: str) -> str:
    """Sheet1「users」のA列でメールを検索し、B列の氏名を返す"""
    try:
        creds = _build_service_credentials()
        service = build("sheets", "v4", credentials=creds)
        result = service.spreadsheets().values().get(
            spreadsheetId=SPREADSHEET_ID,
            range="users!A:B",
        ).execute()
        rows = result.get("values", [])
        for row in rows:
            if len(row) >= 1 and row[0].strip().lower() == email.strip().lower():
                return row[1] if len(row) >= 2 else ""
        return ""
    except Exception as e:
        print(f"[ERROR] 氏名取得失敗: {e}", flush=True)
        return ""
        
        
def log_chat(email: str, question: str, answer: str):
    """全ての質問と回答をlogシートに記録"""
    try:
        creds = _build_service_credentials()
        service = build("sheets", "v4", credentials=creds)
        now = datetime.now().strftime("%Y/%m/%d %H:%M")
        name = get_user_name(email)
        service.spreadsheets().values().append(
            spreadsheetId=SPREADSHEET_ID,
            range="log!A:E",
            valueInputOption="USER_ENTERED",
            body={"values": [[now, email, name, question, answer]]},
        ).execute()
    except Exception as e:
        print(f"[ERROR] チャットログ記録失敗: {e}", flush=True)

# ── Spreadsheet：質問ログ記録 ──────────────────────
def log_question(email: str, question: str):
    """Sheet2「question_log」に未回答質問を記録"""
    try:
        creds = _build_service_credentials()
        service = build("sheets", "v4", credentials=creds)
        now = datetime.now().strftime("%Y/%m/%d %H:%M")
        service.spreadsheets().values().append(
            spreadsheetId=SPREADSHEET_ID,
            range="question_log!A:E",
            valueInputOption="USER_ENTERED",
            body={"values": [[now, email, question, "未回答", ""]]},
        ).execute()
    except Exception as e:
        print(f"[WARN] 質問ログ記録失敗: {e}", flush=True)


# ── Discord 通知 ───────────────────────────────────
def notify_discord(email: str, question: str):
    """マニュアル未掲載の質問を Discord に通知"""
    if not DISCORD_WEBHOOK_URL:
        return
    now = datetime.now().strftime("%Y/%m/%d %H:%M")
    payload = {
        "content": (
            f"📋 **マニュアル未掲載の質問**\n"
            f"👤 **質問者:** {email}\n"
            f"❓ **質問内容:** {question}\n"
            f"🕐 **日時:** {now}\n"
            f"📝 **回答フォーム:** https://manual-chatbot-78591991412.asia-northeast1.run.app/admin/answer"
            f"?email={requests.utils.quote(email)}&question={requests.utils.quote(question)}"
        )
    }
    try:
        requests.post(DISCORD_WEBHOOK_URL, json=payload, timeout=5)
    except Exception as e:
        print(f"[WARN] Discord 通知失敗: {e}", flush=True)


# ── Google Docs：マニュアル取得 ────────────────────
def _extract_text(elements) -> list:
    """段落・表・目次の中の文字を再帰的に集める"""
    lines = []
    for block in elements:
        if "paragraph" in block:
            for el in block["paragraph"].get("elements", []):
                if "textRun" in el:
                    lines.append(el["textRun"]["content"])
        elif "table" in block:
            for row in block["table"].get("tableRows", []):
                cells = []
                for cell in row.get("tableCells", []):
                    cells.append("".join(_extract_text(cell.get("content", []))).strip())
                lines.append(" | ".join(cells) + "\n")
        elif "tableOfContents" in block:
            lines.extend(_extract_text(block["tableOfContents"].get("content", [])))
    return lines


def _describe_doc_error(e: Exception) -> str:
    status = getattr(getattr(e, "resp", None), "status", None)
    if status == 404:
        return "ドキュメントが見つかりません。GOOGLE_DOC_ID を確認してください"
    if status == 403:
        return "ドキュメントへのアクセス権がありません。サービスアカウントに閲覧権限を共有してください"
    if status == 400:
        return "Google ドキュメント形式ではない可能性があります（Word/PDF は Google ドキュメントに変換してください）"
    return str(e)


def get_manual_content() -> str:
    current_time = time.time()
    if (
        _manual_cache["content"] is not None
        and (current_time - _manual_cache["last_updated"]) < CACHE_DURATION
    ):
        return _manual_cache["content"]
    if not GOOGLE_DOC_ID:
        msg = "[ERROR] マニュアル取得失敗: 環境変数 GOOGLE_DOC_ID が設定されていません"
        print(msg, flush=True)
        return msg
    try:
        creds = _build_service_credentials()
        service = build("docs", "v1", credentials=creds)
        doc = service.documents().get(documentId=GOOGLE_DOC_ID).execute()
        content = "".join(_extract_text(doc.get("body", {}).get("content", [])))
        if not content.strip():
            msg = (f"[ERROR] マニュアル取得失敗: ドキュメント「{doc.get('title', '')}」は読めましたが、"
                   "本文に文字がありません（画像だけ等）")
            print(msg, flush=True)
            return msg
        _manual_cache["content"] = content
        _manual_cache["last_updated"] = current_time
        print(f"[INFO] マニュアル取得完了「{doc.get('title', '')}」({len(content)} 文字)", flush=True)
        return content
    except Exception as e:
        msg = f"[ERROR] マニュアル取得失敗: {_describe_doc_error(e)}"
        print(f"{msg} / {e!r}", flush=True)
        return msg


# ── ログイン必須デコレーター ──────────────────────
def login_required(f):
    @wraps(f)
    def decorated(*args, **kwargs):
        if "user_email" not in session:
            if request.is_json:
                return jsonify({"error": "ログインが必要です", "login_required": True}), 401
            return redirect("/")
        return f(*args, **kwargs)
    return decorated


# ── ルーティング ────────────────────────────────────

@app.route("/")
def index():
    if "user_email" in session:
        return send_from_directory(BASE_DIR, "index.html")
    return send_from_directory(BASE_DIR, "login.html")


@app.route("/login")
def login():
    redirect_uri = url_for("auth_callback", _external=True)
    return google_oauth.authorize_redirect(redirect_uri)


@app.route("/auth/callback")
def auth_callback():
    token = google_oauth.authorize_access_token()
    userinfo = token.get("userinfo", {})
    email = userinfo.get("email", "")
    name  = userinfo.get("name", email)

    if not email:
        return "メールアドレスを取得できませんでした", 400

    if not is_authorized_user(email):
        return send_from_directory(BASE_DIR, "unauthorized.html"), 403

    session["user_email"] = email
    session["user_name"]  = name
    return redirect("/")


@app.route("/logout")
def logout():
    session.clear()
    return redirect("/")


@app.route("/me")
def me():
    if "user_email" not in session:
        return jsonify({"logged_in": False})
    return jsonify({
        "logged_in": True,
        "email": session["user_email"],
        "name":  session["user_name"],
    })


@app.route("/chat", methods=["POST"])
@login_required
def chat():
    data = request.get_json(force=True)
    user_message: str = data.get("message", "").strip()
    history: list     = data.get("history", [])
    user_email        = session["user_email"]

    if not user_message:
        return jsonify({"error": "メッセージが空です"}), 400
    if not CLAUDE_API_KEY:
        return jsonify({"error": "CLAUDE_API_KEY が設定されていません"}), 500

    manual_content = get_manual_content()
    if manual_content.startswith("[ERROR]"):
        return jsonify({"error": manual_content}), 500
    system_prompt = f"""あなたはマニュアルに基づいて質問に答えるサポートアシスタントです。

ルール：
1. 必ずマニュアルの内容に基づいて回答する
2. マニュアルに記載のない内容は「マニュアルには記載がありません」と明記する
3. 分かりやすい日本語で、必要に応じて箇条書きを使う
4. 推測で回答しない

=== マニュアル ===
{manual_content}
=================
"""
    messages = history + [{"role": "user", "content": user_message}]

    try:
        client = anthropic.Anthropic(api_key=CLAUDE_API_KEY)
        resp   = client.messages.create(
            model=CLAUDE_MODEL, max_tokens=2000,
            system=system_prompt, messages=messages,
        )
        reply = resp.content[0].text

        # 未回答を検知 → Spreadsheet に記録 + Discord 通知
        if "マニュアルには記載がありません" in reply:
            log_question(user_email, user_message)
            notify_discord(user_email, user_message)
            
        log_chat(user_email, user_message, reply)
        return jsonify({
            "response": reply,
            "history": messages + [{"role": "assistant", "content": reply}],
        })

    except anthropic.AuthenticationError:
        return jsonify({"error": "Claude API キーが無効です"}), 401
    except Exception as e:
        return jsonify({"error": f"Claude API エラー: {str(e)}"}), 500


@app.route("/refresh-manual", methods=["POST"])
@login_required
def refresh_manual():
    _manual_cache["content"] = None
    _manual_cache["last_updated"] = 0
    content = get_manual_content()
    if content.startswith("[ERROR]"):
        return jsonify({"status": "error", "message": content})
    return jsonify({"status": "ok",
                    "message": f"マニュアルを更新しました ({len(content):,} 文字)"})


@app.route("/status", methods=["GET"])
def status():
    content = get_manual_content()   # キャッシュが空なら取得する（起動直後の 0 文字表示を防ぐ）
    error = content if content.startswith("[ERROR]") else None
    return jsonify({
        "server": "running",
        "model": CLAUDE_MODEL,
        "manual_cached": _manual_cache["content"] is not None,
        "manual_chars": 0 if error else len(content),
        "manual_error": error,
    })

@app.route("/admin/answer", methods=["GET", "POST"])
@login_required
def admin_answer():
    if request.method == "POST":
        email = request.form.get("email", "")
        question = request.form.get("question", "")
        answer = request.form.get("answer", "")
        n8n_url = os.environ.get("N8N_WEBHOOK_URL", "")
        if n8n_url:
            requests.post(n8n_url, json={
                "email": email,
                "question": question,
                "answer": answer
            })
        return """<html><body style='font-family:sans-serif;text-align:center;padding:50px'>
        <h2>✅ 送信完了</h2><p>Google Docsへの追記とメール送信が完了しました。</p>
        <a href='/'>チャット画面に戻る</a></body></html>"""
    
    email = request.args.get("email", "")
    question = request.args.get("question", "")
    return f"""<html><body style='font-family:sans-serif;max-width:600px;margin:50px auto;padding:20px'>
    <h2>📝 未回答質問への回答</h2>
    <form method='POST'>
        <label>質問者メールアドレス</label><br>
        <input type='text' name='email' value='{email}' style='width:100%;padding:8px;margin:8px 0 16px'><br>
        <label>質問内容</label><br>
        <textarea name='question' rows='3' style='width:100%;padding:8px;margin:8px 0 16px'>{question}</textarea><br>
        <label>回答</label><br>
        <textarea name='answer' rows='5' style='width:100%;padding:8px;margin:8px 0 16px'></textarea><br>
        <button type='submit' style='background:#4CAF50;color:white;padding:12px 24px;border:none;cursor:pointer;font-size:16px'>送信</button>
    </form></body></html>"""
if __name__ == "__main__":
    print(f"[INFO] Starting on port {PORT}", flush=True)
    app.run(host="0.0.0.0", port=PORT, debug=False)
