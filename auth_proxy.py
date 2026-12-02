#!/usr/bin/env python3
"""auth_proxy.py — DeepSeek 用の認証プロキシ。

ハーネス（エージェント）に API キーを渡さないための小さな中継。
キーはこのプロセスだけが持ち、ハーネス側には価値の低いローカル
トークンだけを置く。エージェントのシェルから env を読まれても、
漏れるのはトークンまでで、キー自体は出てこない。

使い方:
  1. キーをファイルに書く（権限 600、ハーネスの作業場の外に置く）
       mkdir -p ~/.config/harness
       printf '%s' 'sk-...' > ~/.config/harness/deepseek.key
       chmod 600 ~/.config/harness/deepseek.key
  2. プロキシを起動する（トークンファイルが無ければ自動生成する）
       python3 auth_proxy.py
  3. ハーネスをこう起動する（HARNESS_API_KEY にはトークンを入れる）
       HARNESS_API_BASE=http://127.0.0.1:18080/v1 \
       HARNESS_API_KEY=$(cat ~/.config/harness/proxy.token) \
       HARNESS_MODEL=deepseek-flash python3 harness.py

設計（DeepSeek 自身の設計レビューを反映）:
  - 127.0.0.1 固定バインド。ただしバインドは認証ではないので、
    ローカルトークン（Bearer）を hmac.compare_digest で照合する
  - 転送先は api.deepseek.com 固定、パスは許可制
    （POST /v1/chat/completions、GET /v1/models、GET /health）
  - クライアントの Authorization / Cookie 等は破棄し、転送ヘッダは
    こちらで組み立てる。Host が 127.0.0.1:18080 でなければ拒否
  - リクエストは Content-Length 必須、Transfer-Encoding は拒否、
    ボディ上限あり。JSON をパースして chat_template_kwargs を除去し
    再シリアライズする（不正な JSON は拒否）
  - 上流は http.client で直接（環境プロキシ不使用、リダイレクト
    追従なし、証明書検証あり）。応答は逐次中継（SSE 前提）
  - 同時実行数に上限を設ける。ログにはパス・状態・バイト数だけを
    出し、キー・トークン・本文は出さない

限界（正直なところ）:
  - プロキシとハーネスが同一 OS ユーザーだと、ハーネスのファイル
    読み書きツールでキーファイル自体を読めてしまう。完全な隔離には
    プロキシを別ユーザーで動かすこと（その場合はキーファイルも
    そのユーザーだけが読める場所に置く）
  - トークンが漏れた場合の被害は「プロキシ経由の API 利用（課金）」
    まで。キーの予算上限と合わせて使うこと
"""

import hmac
import http.client
import http.server
import json
import os
import secrets
import sys
import threading
import time

HOST = "127.0.0.1"
PORT = 18080
UPSTREAM = "api.deepseek.com"
MAX_BODY = 4 * 1024 * 1024
MAX_CONCURRENT = 4
UPSTREAM_TIMEOUT = 600

ALLOWED = {
    ("POST", "/v1/chat/completions"),
    ("GET", "/v1/models"),
}

_semaphore = threading.Semaphore(MAX_CONCURRENT)
_started = time.time()


def log(msg):
    print(f"auth_proxy: {msg}", file=sys.stderr, flush=True)


def load_secret(path, what):
    if not os.path.isfile(path):
        raise SystemExit(f"{what} が無い: {path}")
    mode = os.stat(path).st_mode & 0o777
    if mode & 0o077:
        log(f"警告: {path} の権限が {oct(mode)}。600 を推奨")
    with open(path, encoding="utf-8") as f:
        value = f.read().strip()
    if not value:
        raise SystemExit(f"{what} が空: {path}")
    return value


def ensure_token(path):
    if os.path.isfile(path):
        return load_secret(path, "トークンファイル")
    token = secrets.token_hex(24)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        f.write(token + "\n")
    log(f"トークンを生成して {path} に書いた（権限 600）")
    return token


def sanitize_body(raw):
    """JSON を検証し、llama.cpp 専用フィールドを除いて再構成する。"""
    try:
        payload = json.loads(raw.decode("utf-8"))
    except (ValueError, UnicodeDecodeError):
        return None
    if not isinstance(payload, dict):
        return None
    payload.pop("chat_template_kwargs", None)
    return json.dumps(payload).encode("utf-8")


class Handler(http.server.BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    api_key = ""       # 起動時に main が設定する
    client_token = ""  # 同上

    def log_message(self, fmt, *args):  # 標準のアクセスログは止める
        pass

    def setup(self):
        super().setup()
        self.request.settimeout(60)

    def _fail(self, code, msg):
        body = json.dumps({"error": msg}).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Connection", "close")
        self.end_headers()
        self.wfile.write(body)
        self.close_connection = True
        log(f"{self.command} {self.path} -> {code} {msg}")

    def _host_ok(self):
        return self.headers.get("Host") == f"{HOST}:{PORT}"

    def _token_ok(self):
        auth = self.headers.get("Authorization") or ""
        if not auth.startswith("Bearer "):
            return False
        return hmac.compare_digest(auth[7:], self.client_token)

    def do_GET(self):
        self._handle()

    def do_POST(self):
        self._handle()

    def _handle(self):
        if not self._host_ok():
            return self._fail(400, "bad host")
        if self.path == "/health" and self.command == "GET":
            body = b'{"status": "ok"}'
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        if (self.command, self.path) not in ALLOWED:
            return self._fail(404, "not found")
        if not self._token_ok():
            return self._fail(403, "bad token")
        if self.headers.get("Transfer-Encoding"):
            return self._fail(400, "transfer-encoding not accepted")
        length = self.headers.get("Content-Length")
        body = b""
        if self.command == "POST":
            if length is None:
                return self._fail(400, "content-length required")
            try:
                n = int(length)
            except ValueError:
                return self._fail(400, "bad content-length")
            if n < 0 or n > MAX_BODY:
                return self._fail(413, "body too large")
            body = self.rfile.read(n)
            body = sanitize_body(body)
            if body is None:
                return self._fail(400, "invalid json")
        if not _semaphore.acquire(blocking=False):
            return self._fail(429, "too many concurrent requests")
        try:
            self._forward(body)
        finally:
            _semaphore.release()

    def _forward(self, body):
        conn = http.client.HTTPSConnection(
            UPSTREAM, timeout=UPSTREAM_TIMEOUT)
        headers = {
            "Authorization": "Bearer " + self.api_key,
            "Accept-Encoding": "identity",
        }
        if self.command == "POST":
            headers["Content-Type"] = "application/json"
        started = time.time()
        total = 0
        try:
            conn.request(self.command, self.path,
                         body=body if self.command == "POST" else None,
                         headers=headers)
            resp = conn.getresponse()
            self.send_response(resp.status)
            ctype = resp.getheader("Content-Type")
            if ctype:
                self.send_header("Content-Type", ctype)
            self.send_header("Connection", "close")
            self.end_headers()
            while True:
                chunk = resp.read1(8192)
                if not chunk:
                    break
                total += len(chunk)
                self.wfile.write(chunk)
                self.wfile.flush()
            self.close_connection = True
            log(f"{self.command} {self.path} -> {resp.status} "
                f"{total}B {time.time() - started:.1f}s")
        except Exception as e:  # 上流エラーの詳細にキーは含まれない
            log(f"{self.command} {self.path} -> upstream error "
                f"{type(e).__name__}")
            try:
                self._fail(502, "upstream error")
            except Exception:
                pass
        finally:
            conn.close()


def main():
    home = os.path.expanduser("~/.config/harness")
    key_file = os.environ.get(
        "AUTH_PROXY_KEY_FILE", os.path.join(home, "deepseek.key"))
    token_file = os.environ.get(
        "AUTH_PROXY_TOKEN_FILE", os.path.join(home, "proxy.token"))
    Handler.api_key = load_secret(key_file, "キーファイル")
    Handler.client_token = ensure_token(token_file)
    server = http.server.ThreadingHTTPServer((HOST, PORT), Handler)
    log(f"listening on http://{HOST}:{PORT} "
        f"(upstream https://{UPSTREAM})")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
