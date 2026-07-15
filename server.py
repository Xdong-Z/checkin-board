#!/usr/bin/env python3
"""签到服务：静态页 + JSON API。本地用 JSON；云端可设 DATABASE_URL（Postgres）持久化。"""

from __future__ import annotations

import json
import os
import secrets
import threading
import time
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

ROOT = Path(__file__).resolve().parent
PUBLIC = ROOT / "public"
DATA_FILE = Path(os.environ.get("DATA_FILE", str(ROOT / "data" / "checkins.json")))
CONFIG_FILE = ROOT / "config.json"
HOST = os.environ.get("HOST", "0.0.0.0")
PORT = int(os.environ.get("PORT", "8765"))
DATABASE_URL = (os.environ.get("DATABASE_URL") or "").strip()

_lock = threading.Lock()
_sessions: dict[str, float] = {}
SESSION_TTL = 60 * 60 * 12  # 12 hours
_pg = None


def _use_postgres() -> bool:
    return bool(DATABASE_URL)


def _pg_dsn() -> str:
    # Neon / Render 常提供 postgres://，psycopg 需要 postgresql://
    dsn = DATABASE_URL
    if dsn.startswith("postgres://"):
        dsn = "postgresql://" + dsn[len("postgres://") :]
    return dsn


def _pg_connect():
    """在 _lock 内调用；自动重连以应对 Neon 休眠断线。"""
    global _pg
    import psycopg

    if _pg is not None and not _pg.closed:
        try:
            _pg.execute("SELECT 1")
            return _pg
        except Exception:
            try:
                _pg.close()
            except Exception:
                pass
            _pg = None
    _pg = psycopg.connect(_pg_dsn(), autocommit=True)
    return _pg


def init_storage() -> None:
    if _use_postgres():
        conn = _pg_connect()
        with conn.cursor() as cur:
            cur.execute(
                """
                CREATE TABLE IF NOT EXISTS checkins (
                    id TEXT PRIMARY KEY,
                    name TEXT NOT NULL,
                    signed_at TEXT NOT NULL,
                    owner_token TEXT NOT NULL DEFAULT ''
                )
                """
            )
        print("存储: Postgres (DATABASE_URL)", flush=True)
        return

    DATA_FILE.parent.mkdir(parents=True, exist_ok=True)
    if not DATA_FILE.exists():
        DATA_FILE.write_text("[]\n", encoding="utf-8")
    print(f"存储: 本地文件 {DATA_FILE}", flush=True)


def load_config() -> dict:
    password = os.environ.get("ADMIN_PASSWORD")
    if password:
        return {"adminPassword": password}
    if CONFIG_FILE.exists():
        return json.loads(CONFIG_FILE.read_text(encoding="utf-8"))
    return {"adminPassword": "admin123"}


def load_checkins() -> list[dict]:
    if _use_postgres():
        conn = _pg_connect()
        with conn.cursor() as cur:
            cur.execute(
                "SELECT id, name, signed_at, owner_token FROM checkins ORDER BY signed_at ASC, name ASC"
            )
            rows = cur.fetchall()
        return [
            {
                "id": r[0],
                "name": r[1],
                "signedAt": r[2],
                "ownerToken": r[3] or "",
            }
            for r in rows
        ]

    DATA_FILE.parent.mkdir(parents=True, exist_ok=True)
    if not DATA_FILE.exists():
        DATA_FILE.write_text("[]\n", encoding="utf-8")
        return []
    return json.loads(DATA_FILE.read_text(encoding="utf-8"))


def save_checkins(rows: list[dict]) -> None:
    if _use_postgres():
        conn = _pg_connect()
        with conn.cursor() as cur:
            cur.execute("DELETE FROM checkins")
            for row in rows:
                cur.execute(
                    """
                    INSERT INTO checkins (id, name, signed_at, owner_token)
                    VALUES (%s, %s, %s, %s)
                    """,
                    (
                        row["id"],
                        row["name"],
                        row["signedAt"],
                        row.get("ownerToken") or "",
                    ),
                )
        return

    DATA_FILE.parent.mkdir(parents=True, exist_ok=True)
    DATA_FILE.write_text(
        json.dumps(rows, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )


def normalize_name(name: str) -> str:
    return " ".join(name.strip().split())


def normalize_time(value: str) -> str | None:
    raw = (value or "").strip().replace(" ", "T")
    if not raw:
        return None
    for fmt in ("%Y-%m-%dT%H:%M:%S", "%Y-%m-%dT%H:%M"):
        try:
            dt = time.strptime(raw[:19] if fmt.endswith("%S") else raw[:16], fmt)
            return time.strftime("%Y-%m-%dT%H:%M", dt)
        except ValueError:
            continue
    return None


def public_item(row: dict, *, include_owner: bool = False) -> dict:
    item = {
        "id": row["id"],
        "name": row["name"],
        "signedAt": row["signedAt"],
    }
    if include_owner:
        item["ownerToken"] = row.get("ownerToken", "")
    return item


def purge_sessions() -> None:
    now = time.time()
    expired = [t for t, exp in _sessions.items() if exp < now]
    for t in expired:
        del _sessions[t]


def create_session() -> str:
    purge_sessions()
    token = secrets.token_urlsafe(24)
    _sessions[token] = time.time() + SESSION_TTL
    return token


def is_authed(token: str | None) -> bool:
    if not token:
        return False
    purge_sessions()
    exp = _sessions.get(token)
    if not exp:
        return False
    if exp < time.time():
        _sessions.pop(token, None)
        return False
    return True


class Handler(BaseHTTPRequestHandler):
    server_version = "CheckinBoard/1.0"

    def log_message(self, fmt: str, *args) -> None:
        print(f"[{self.log_date_time_string()}] {args[0]} {args[1]} {args[2]}")

    def _send(self, code: int, body: bytes, content_type: str, extra_headers: dict | None = None) -> None:
        self.send_response(code)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        if extra_headers:
            for k, v in extra_headers.items():
                self.send_header(k, v)
        self.end_headers()
        self.wfile.write(body)

    def _json(self, code: int, payload: dict | list, extra_headers: dict | None = None) -> None:
        raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self._send(code, raw, "application/json; charset=utf-8", extra_headers)

    def _read_json(self) -> dict:
        length = int(self.headers.get("Content-Length") or 0)
        if length <= 0:
            return {}
        raw = self.rfile.read(length)
        try:
            data = json.loads(raw.decode("utf-8"))
        except json.JSONDecodeError:
            return {}
        return data if isinstance(data, dict) else {}

    def _bearer(self) -> str | None:
        auth = self.headers.get("Authorization") or ""
        if auth.lower().startswith("bearer "):
            return auth[7:].strip() or None
        return None

    def _admin_token(self) -> str | None:
        token = self._bearer()
        if token:
            return token
        cookie = self.headers.get("Cookie") or ""
        for part in cookie.split(";"):
            part = part.strip()
            if part.startswith("admin_token="):
                return part[len("admin_token=") :] or None
        return None

    def _require_admin(self) -> bool:
        if is_authed(self._admin_token()):
            return True
        self._json(401, {"ok": False, "error": "未登录或会话已过期"})
        return False

    def _can_manage_row(self, row: dict, data: dict | None = None) -> bool:
        if is_authed(self._admin_token()):
            return True
        owner = ""
        if data:
            owner = str(data.get("ownerToken") or "")
        header_owner = self.headers.get("X-Owner-Token") or ""
        token = owner or header_owner or (self._bearer() or "")
        return bool(token) and token == row.get("ownerToken")

    def do_OPTIONS(self) -> None:
        self._send(
            204,
            b"",
            "text/plain",
            {
                "Access-Control-Allow-Origin": "*",
                "Access-Control-Allow-Methods": "GET, POST, PATCH, DELETE, OPTIONS",
                "Access-Control-Allow-Headers": "Content-Type, Authorization, X-Owner-Token",
            },
        )

    def do_GET(self) -> None:
        parsed = urlparse(self.path)
        path = parsed.path
        qs = parse_qs(parsed.query)

        if path == "/api/stats":
            with _lock:
                rows = load_checkins()
            self._json(200, {"ok": True, "count": len(rows)})
            return

        if path == "/api/mine":
            item_id = (qs.get("id") or [""])[0]
            owner = (qs.get("ownerToken") or [""])[0] or (self.headers.get("X-Owner-Token") or "")
            if not item_id or not owner:
                self._json(400, {"ok": False, "error": "缺少身份信息"})
                return
            with _lock:
                rows = load_checkins()
                row = next((r for r in rows if r["id"] == item_id), None)
                if not row or row.get("ownerToken") != owner:
                    self._json(404, {"ok": False, "error": "记录不存在或已取消"})
                    return
                item = public_item(row, include_owner=True)
                count = len(rows)
            self._json(200, {"ok": True, "item": item, "count": count})
            return

        if path == "/api/checkins":
            if not self._require_admin():
                return
            with _lock:
                rows = load_checkins()
            items = [public_item(r) for r in rows]
            self._json(200, {"ok": True, "count": len(items), "items": items})
            return

        self._serve_static(path)

    def do_POST(self) -> None:
        parsed = urlparse(self.path)
        path = parsed.path
        data = self._read_json()

        if path == "/api/checkin":
            name = normalize_name(str(data.get("name") or ""))
            signed_at = normalize_time(str(data.get("signedAt") or data.get("time") or ""))
            if not name:
                self._json(400, {"ok": False, "error": "请输入姓名"})
                return
            if len(name) > 40:
                self._json(400, {"ok": False, "error": "姓名过长（最多 40 字）"})
                return
            if not signed_at:
                self._json(400, {"ok": False, "error": "请选择时间"})
                return

            with _lock:
                rows = load_checkins()
                key = name.casefold()
                if any(r["name"].casefold() == key for r in rows):
                    self._json(409, {"ok": False, "error": "该姓名已入座，每人仅可一次"})
                    return
                row = {
                    "id": str(uuid.uuid4()),
                    "name": name,
                    "signedAt": signed_at,
                    "ownerToken": secrets.token_urlsafe(18),
                }
                rows.append(row)
                save_checkins(rows)
                count = len(rows)

            self._json(
                201,
                {"ok": True, "item": public_item(row, include_owner=True), "count": count},
            )
            return

        if path == "/api/admin/login":
            password = str(data.get("password") or "")
            cfg = load_config()
            if password != str(cfg.get("adminPassword") or ""):
                self._json(401, {"ok": False, "error": "密码错误"})
                return
            token = create_session()
            self._json(
                200,
                {"ok": True, "token": token},
                {
                    "Set-Cookie": f"admin_token={token}; Path=/; HttpOnly; SameSite=Lax",
                },
            )
            return

        if path == "/api/admin/logout":
            token = self._admin_token()
            if token:
                _sessions.pop(token, None)
            self._json(
                200,
                {"ok": True},
                {"Set-Cookie": "admin_token=; Path=/; Max-Age=0"},
            )
            return

        if path == "/api/admin/reset":
            if not self._require_admin():
                return
            with _lock:
                save_checkins([])
            self._json(200, {"ok": True, "count": 0, "items": []})
            return

        self._json(404, {"ok": False, "error": "接口不存在"})

    def do_PATCH(self) -> None:
        parsed = urlparse(self.path)
        parts = [p for p in parsed.path.split("/") if p]
        if len(parts) == 3 and parts[0] == "api" and parts[1] == "checkins":
            item_id = parts[2]
            data = self._read_json()
            name = normalize_name(str(data.get("name") or ""))
            signed_at = normalize_time(str(data.get("signedAt") or data.get("time") or ""))
            if not name:
                self._json(400, {"ok": False, "error": "请输入姓名"})
                return
            if len(name) > 40:
                self._json(400, {"ok": False, "error": "姓名过长（最多 40 字）"})
                return
            if not signed_at:
                self._json(400, {"ok": False, "error": "请选择时间"})
                return

            with _lock:
                rows = load_checkins()
                idx = next((i for i, r in enumerate(rows) if r["id"] == item_id), None)
                if idx is None:
                    self._json(404, {"ok": False, "error": "记录不存在"})
                    return
                if not self._can_manage_row(rows[idx], data):
                    self._json(403, {"ok": False, "error": "无权修改该记录"})
                    return
                key = name.casefold()
                if any(i != idx and r["name"].casefold() == key for i, r in enumerate(rows)):
                    self._json(409, {"ok": False, "error": "已有同名入座"})
                    return
                rows[idx]["name"] = name
                rows[idx]["signedAt"] = signed_at
                save_checkins(rows)
                is_admin = is_authed(self._admin_token())
                item = public_item(rows[idx], include_owner=not is_admin)
                count = len(rows)
            self._json(200, {"ok": True, "item": item, "count": count})
            return

        self._json(404, {"ok": False, "error": "接口不存在"})

    def do_DELETE(self) -> None:
        parsed = urlparse(self.path)
        parts = [p for p in parsed.path.split("/") if p]
        if len(parts) == 3 and parts[0] == "api" and parts[1] == "checkins":
            item_id = parts[2]
            data = self._read_json()
            with _lock:
                rows = load_checkins()
                row = next((r for r in rows if r["id"] == item_id), None)
                if row is None:
                    self._json(404, {"ok": False, "error": "记录不存在"})
                    return
                if not self._can_manage_row(row, data):
                    self._json(403, {"ok": False, "error": "无权取消该记录"})
                    return
                new_rows = [r for r in rows if r["id"] != item_id]
                save_checkins(new_rows)
                count = len(new_rows)
            self._json(200, {"ok": True, "count": count})
            return

        self._json(404, {"ok": False, "error": "接口不存在"})

    def _serve_static(self, path: str) -> None:
        if path in ("", "/"):
            path = "/index.html"
        rel = path.lstrip("/")
        target = (PUBLIC / rel).resolve()
        if not str(target).startswith(str(PUBLIC.resolve())):
            self._json(403, {"ok": False, "error": "禁止访问"})
            return
        if not target.is_file():
            self._send(404, b"Not Found", "text/plain; charset=utf-8")
            return

        suffix = target.suffix.lower()
        types = {
            ".html": "text/html; charset=utf-8",
            ".css": "text/css; charset=utf-8",
            ".js": "application/javascript; charset=utf-8",
            ".json": "application/json; charset=utf-8",
            ".svg": "image/svg+xml",
            ".png": "image/png",
            ".ico": "image/x-icon",
        }
        content_type = types.get(suffix, "application/octet-stream")
        self._send(200, target.read_bytes(), content_type)


def main() -> None:
    init_storage()
    httpd = ThreadingHTTPServer((HOST, PORT), Handler)
    print(f"签到看板已启动: http://127.0.0.1:{PORT}/", flush=True)
    print(f"管理端: http://127.0.0.1:{PORT}/admin.html", flush=True)
    if os.environ.get("ADMIN_PASSWORD"):
        print("管理员密码: 来自环境变量 ADMIN_PASSWORD", flush=True)
    else:
        print("管理员密码: config.json 或默认 admin123", flush=True)
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        print("\n已停止", flush=True)
        httpd.server_close()


if __name__ == "__main__":
    main()
