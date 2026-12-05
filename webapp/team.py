"""Account sessions, profiles and the shared team message stream."""

import asyncio
from contextlib import closing, contextmanager
from datetime import datetime, timezone
import hashlib
import hmac
import io
import json
from pathlib import Path
import secrets
import sqlite3
import threading
import time

from fastapi import APIRouter, File, Form, HTTPException, Request, Response, UploadFile
from fastapi.responses import StreamingResponse
from PIL import Image, ImageOps, UnidentifiedImageError
from pydantic import BaseModel, Field


COOKIE = "metaeye_session"
SESSION_AGE = 7 * 24 * 3600
ONLINE_WINDOW = 28
MESSAGE_PAGE = 80

def password_digest(password, salt):
    return hashlib.scrypt(password.encode(), salt=salt, n=16384, r=8, p=1)


def session_digest(token):
    return hashlib.sha256(token.encode()).hexdigest() if token else ""


def event_chunk(name, data, event_id=None):
    prefix = f"id: {event_id}\n" if event_id is not None else ""
    return prefix + f"event: {name}\ndata: {json.dumps(data, ensure_ascii=False)}\n\n"


class Credentials(BaseModel):
    username: str = Field(min_length=1, max_length=80)
    password: str = Field(min_length=1, max_length=128)


class PasswordChange(BaseModel):
    current_password: str = Field(min_length=1, max_length=128)
    new_password: str = Field(min_length=8, max_length=128)


class NewMessage(BaseModel):
    text: str = Field(min_length=1, max_length=1500)


class Team:
    def __init__(self, directory: Path, secure: bool):
        self.path = directory / "team.sqlite"
        self.secure = secure
        self.login_lock = threading.Lock()
        self.router = APIRouter(prefix="/api/team")
        with self.db() as db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS members (
                    id INTEGER PRIMARY KEY, username TEXT UNIQUE NOT NULL,
                    salt BLOB NOT NULL, password BLOB NOT NULL, name TEXT NOT NULL,
                    avatar BLOB, version INTEGER NOT NULL DEFAULT 0
                );
                CREATE TABLE IF NOT EXISTS sessions (
                    token TEXT PRIMARY KEY, member INTEGER NOT NULL REFERENCES members(id),
                    expires INTEGER NOT NULL, seen INTEGER NOT NULL
                );
                CREATE INDEX IF NOT EXISTS sessions_member ON sessions(member, expires, seen);
                CREATE TABLE IF NOT EXISTS login_failures (source TEXT NOT NULL, at INTEGER NOT NULL);
                CREATE INDEX IF NOT EXISTS recent_failures ON login_failures(source, at);
                CREATE TABLE IF NOT EXISTS messages (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    member INTEGER NOT NULL REFERENCES members(id), text TEXT NOT NULL, created_at TEXT NOT NULL
                );
            """)
        self.router.add_api_route("/login", self.login, methods=["POST"])
        self.router.add_api_route("/logout", self.logout, methods=["POST"], status_code=204)
        self.router.add_api_route("/me", self.me, methods=["GET"])
        self.router.add_api_route("/profile", self.profile, methods=["POST"])
        self.router.add_api_route("/password", self.change_password, methods=["POST"], status_code=204)
        self.router.add_api_route("/avatars/{member_id}", self.avatar, methods=["GET"])
        self.router.add_api_route("/messages", self.history, methods=["GET"])
        self.router.add_api_route("/messages", self.post, methods=["POST"], status_code=201)
        self.router.add_api_route("/events", self.events, methods=["GET"])

    @contextmanager
    def db(self):
        with closing(sqlite3.connect(self.path, timeout=10)) as db:
            db.row_factory = sqlite3.Row
            db.execute("PRAGMA foreign_keys=ON")
            with db:
                yield db

    def seed(self, accounts):
        """Provision an initial team from operator-supplied (name, username, password) tuples."""
        with self.db() as db:
            db.execute("BEGIN IMMEDIATE")
            if db.execute("SELECT 1 FROM members LIMIT 1").fetchone():
                raise ValueError("The team has already been provisioned.")
            members = []
            for name, username, password in accounts:
                username = username.strip().lower()
                salt = secrets.token_bytes(16)
                db.execute("INSERT INTO members(username,salt,password,name) VALUES(?,?,?,?)",
                           (username, salt, password_digest(password, salt), name))
                members.append((name, username))
            return members

    def identify(self, token):
        if not token:
            return None
        with self.db() as db:
            return db.execute("""
                SELECT member FROM sessions WHERE token=? AND expires>?
            """, (session_digest(token), int(time.time()))).fetchone()

    def login(self, payload: Credentials, request: Request, response: Response):
        source = request.client.host if request.client else "unknown"
        now = int(time.time())
        with self.login_lock, self.db() as db:
            db.execute("DELETE FROM login_failures WHERE at<=?", (now - 300,))
            attempts = db.execute("SELECT count(*) FROM login_failures WHERE source=?", (source,)).fetchone()[0]
            if attempts >= 8:
                raise HTTPException(429, "登录尝试过多，请稍后再试。")
            row = db.execute("SELECT * FROM members WHERE username=?", (payload.username.strip().lower(),)).fetchone()
            digest = password_digest(payload.password, row["salt"] if row else bytes(16))
            if row is None or not hmac.compare_digest(row["password"], digest):
                db.execute("INSERT INTO login_failures VALUES(?,?)", (source, now))
                db.commit()
                raise HTTPException(401, "账号或密码不正确。")
            token = secrets.token_urlsafe(32)
            db.execute("DELETE FROM sessions WHERE expires<=? OR token=?",
                       (now, session_digest(request.cookies.get(COOKIE))))
            db.execute("DELETE FROM login_failures WHERE source=?", (source,))
            db.execute("INSERT INTO sessions VALUES(?,?,?,?)",
                       (session_digest(token), row["id"], now + SESSION_AGE, now))
        response.set_cookie(COOKIE, token, max_age=SESSION_AGE, httponly=True, secure=self.secure, samesite="lax")
        return {"name": row["name"]}

    def logout(self, request: Request, response: Response):
        with self.db() as db:
            db.execute("DELETE FROM sessions WHERE token=?", (session_digest(request.cookies.get(COOKIE)),))
        response.delete_cookie(COOKIE, httponly=True, secure=self.secure, samesite="lax")
        response.status_code = 204
        return response

    @staticmethod
    def member(row):
        avatar = f'/api/team/avatars/{row["id"]}?v={row["version"]}' if row["has_avatar"] else None
        return {"id": row["id"], "name": row["name"], "avatar": avatar, "online": bool(row["online"])}

    def members(self):
        now = int(time.time())
        with self.db() as db:
            rows = db.execute("""
                SELECT id,name,avatar IS NOT NULL AS has_avatar,version,
                EXISTS(SELECT 1 FROM sessions WHERE member=members.id AND expires>? AND seen>=?) AS online
                FROM members ORDER BY id
            """, (now, now - ONLINE_WINDOW)).fetchall()
        return [self.member(row) for row in rows]

    def me(self, request: Request):
        with self.db() as db:
            username = db.execute("SELECT username FROM members WHERE id=?", (request.state.member,)).fetchone()[0]
        return {"id": request.state.member, "username": username, "members": self.members()}

    def change_password(self, request: Request, payload: PasswordChange):
        member = request.state.member
        token = session_digest(request.cookies.get(COOKIE))
        with self.login_lock, self.db() as db:
            db.execute("BEGIN IMMEDIATE")
            active = db.execute("SELECT 1 FROM sessions WHERE token=? AND member=? AND expires>?",
                                (token, member, int(time.time()))).fetchone()
            if active is None:
                raise HTTPException(401, "登录已过期，请重新登录。")
            row = db.execute("SELECT username,salt,password FROM members WHERE id=?", (member,)).fetchone()
            if not hmac.compare_digest(password_digest(payload.current_password, row["salt"]), row["password"]):
                raise HTTPException(400, "当前密码不正确。")
            if payload.new_password in {payload.current_password, row["username"]}:
                raise HTTPException(422, "新密码要与当前密码及账号不同。")
            salt = secrets.token_bytes(16)
            db.execute("UPDATE members SET salt=?,password=? WHERE id=?",
                       (salt, password_digest(payload.new_password, salt), member))
            db.execute("DELETE FROM sessions WHERE member=? AND token<>?", (member, token))
        return Response(status_code=204)

    def profile(self, request: Request, name: str = Form(...), avatar: UploadFile | None = File(None)):
        name = name.strip()
        if not 1 <= len(name) <= 24 or not name.isprintable():
            raise HTTPException(422, "显示名称需为 1–24 个可见字符。")
        content = None
        if avatar and avatar.filename:
            raw = avatar.file.read(2 * 1024 * 1024 + 1)
            if len(raw) > 2 * 1024 * 1024:
                raise HTTPException(413, "头像文件最大为 2 MB。")
            try:
                with Image.open(io.BytesIO(raw)) as image:
                    if image.width * image.height > 4_000_000:
                        raise ValueError("oversized avatar")
                    thumbnail = ImageOps.fit(ImageOps.exif_transpose(image).convert("RGB"), (128, 128))
                    handle = io.BytesIO()
                    thumbnail.save(handle, format="JPEG", quality=88)
                    content = handle.getvalue()
            except (UnidentifiedImageError, Image.DecompressionBombError, ValueError, OSError) as error:
                raise HTTPException(422, "请选择一张可读取的图片。") from error
        with self.db() as db:
            if content is None:
                db.execute("UPDATE members SET name=? WHERE id=?", (name, request.state.member))
            else:
                db.execute("UPDATE members SET name=?,avatar=?,version=version+1 WHERE id=?",
                           (name, content, request.state.member))
        return self.me(request)

    def avatar(self, member_id: int):
        with self.db() as db:
            row = db.execute("SELECT avatar FROM members WHERE id=?", (member_id,)).fetchone()
        if row is None or row["avatar"] is None:
            raise HTTPException(404, "成员尚未设置头像。")
        return Response(row["avatar"], media_type="image/jpeg", headers={"Cache-Control": "private, no-store"})

    def history(self, before: int | None = None):
        with self.db() as db:
            if before is None:
                rows = db.execute("SELECT * FROM messages ORDER BY id DESC LIMIT ?", (MESSAGE_PAGE + 1,)).fetchall()
            else:
                rows = db.execute("SELECT * FROM messages WHERE id<? ORDER BY id DESC LIMIT ?",
                                  (before, MESSAGE_PAGE + 1)).fetchall()
        return {"items": [dict(row) for row in reversed(rows[:MESSAGE_PAGE])], "more": len(rows) > MESSAGE_PAGE}

    def post(self, request: Request, payload: NewMessage):
        text = payload.text.strip()
        if not text:
            raise HTTPException(422, "请输入留言内容。")
        with self.db() as db:
            created = datetime.now(timezone.utc).isoformat()
            cursor = db.execute("INSERT INTO messages(member,text,created_at) VALUES(?,?,?)",
                                (request.state.member, text, created))
            return {"id": cursor.lastrowid, "member": request.state.member, "text": text, "created_at": created}

    def events(self, request: Request, after: int = 0):
        try:
            last = max(after, int(request.headers.get("last-event-id", 0)))
        except ValueError:
            last = after
        return StreamingResponse(self.stream(request, last), media_type="text/event-stream",
                                 headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"})

    async def stream(self, request, last):
        token = session_digest(request.cookies.get(COOKIE))
        last_heartbeat = 0
        previous = None
        while not await request.is_disconnected():
            now = int(time.time())
            if now - last_heartbeat >= 8:
                with self.db() as db:
                    changed = db.execute("UPDATE sessions SET seen=? WHERE token=? AND expires>?",
                                         (now, token, now)).rowcount
                if not changed:
                    yield event_chunk("expired", {})
                    return
                last_heartbeat = now
                yield ": heartbeat\n\n"
            members = self.members()
            if members != previous:
                yield event_chunk("members", members)
                previous = members
            with self.db() as db:
                rows = db.execute("SELECT * FROM messages WHERE id>? ORDER BY id LIMIT 100", (last,)).fetchall()
            if rows:
                last = rows[-1]["id"]
                yield event_chunk("messages", [dict(row) for row in rows], last)
            await asyncio.sleep(1)
