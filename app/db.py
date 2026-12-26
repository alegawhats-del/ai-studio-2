import hashlib
import hmac
import json
import os
import secrets
import sqlite3
import threading
import time

DATA_DIR = os.environ.get("AISTUDIO_DATA", os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "data"))
FILES_DIR = os.path.join(DATA_DIR, "files")
DB_PATH = os.path.join(DATA_DIR, "studio.db")
SESSION_TTL = 30 * 24 * 3600

os.makedirs(FILES_DIR, exist_ok=True)

_lock = threading.RLock()
_conn = sqlite3.connect(DB_PATH, check_same_thread=False, isolation_level=None)
_conn.row_factory = sqlite3.Row
_conn.execute("PRAGMA journal_mode=WAL")
_conn.execute("PRAGMA foreign_keys=ON")

_conn.executescript(
    """
CREATE TABLE IF NOT EXISTS users(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  username TEXT UNIQUE NOT NULL,
  pw_hash TEXT NOT NULL,
  is_admin INTEGER NOT NULL DEFAULT 0,
  created REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS sessions(
  token TEXT PRIMARY KEY,
  user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
  expires REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS chats(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
  title TEXT NOT NULL DEFAULT 'Новый чат',
  created REAL NOT NULL,
  updated REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS messages(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  chat_id INTEGER NOT NULL REFERENCES chats(id) ON DELETE CASCADE,
  role TEXT NOT NULL,
  mode TEXT NOT NULL,
  content TEXT NOT NULL DEFAULT '',
  reasoning TEXT NOT NULL DEFAULT '',
  attachments TEXT NOT NULL DEFAULT '[]',
  outputs TEXT NOT NULL DEFAULT '[]',
  options TEXT NOT NULL DEFAULT '{}',
  status TEXT NOT NULL DEFAULT 'done',
  error TEXT NOT NULL DEFAULT '',
  job TEXT NOT NULL DEFAULT '{}',
  created REAL NOT NULL,
  updated REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS files(
  id TEXT PRIMARY KEY,
  user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
  path TEXT NOT NULL,
  mime TEXT NOT NULL,
  kind TEXT NOT NULL,
  name TEXT NOT NULL DEFAULT '',
  created REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS projects(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
  name TEXT NOT NULL,
  instructions TEXT NOT NULL DEFAULT '',
  notes TEXT NOT NULL DEFAULT '',
  plan TEXT NOT NULL DEFAULT '[]',
  always_allow INTEGER NOT NULL DEFAULT 0,
  dir_token TEXT NOT NULL DEFAULT '',
  saved_at REAL NOT NULL DEFAULT 0,
  created REAL NOT NULL,
  updated REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS settings(
  key TEXT PRIMARY KEY,
  value TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_chats_user ON chats(user_id, updated);
CREATE INDEX IF NOT EXISTS idx_msgs_chat ON messages(chat_id, id);
CREATE INDEX IF NOT EXISTS idx_msgs_status ON messages(status);
"""
)


def _migrate():
    def cols(t):
        return {r[1] for r in _conn.execute(f"PRAGMA table_info({t})").fetchall()}
    adds = {
        "users": [("can_exec", "INTEGER NOT NULL DEFAULT 0"), ("instructions", "TEXT NOT NULL DEFAULT ''"), ("github_token", "TEXT NOT NULL DEFAULT ''"), ("github_repos", "TEXT NOT NULL DEFAULT '{}'"),
                  ("totp_secret", "TEXT NOT NULL DEFAULT ''"), ("totp_enabled", "INTEGER NOT NULL DEFAULT 0"),
                  ("last_seen", "REAL NOT NULL DEFAULT 0"), ("admin_rules", "TEXT NOT NULL DEFAULT ''"),
                  ("view_chats", "INTEGER NOT NULL DEFAULT 0")],
        "messages": [("parts", "TEXT NOT NULL DEFAULT '[]'"), ("trace", "TEXT NOT NULL DEFAULT '[]'"),
                     ("rating", "INTEGER NOT NULL DEFAULT 0"), ("ideal", "TEXT NOT NULL DEFAULT ''"), ("rated_by", "INTEGER")],
        "chats": [("opts", "TEXT NOT NULL DEFAULT ''"), ("summary", "TEXT NOT NULL DEFAULT ''"), ("summary_upto", "INTEGER NOT NULL DEFAULT 0"),
                  ("project_id", "INTEGER"), ("plan", "TEXT NOT NULL DEFAULT '[]'"), ("notes", "TEXT NOT NULL DEFAULT ''"),
                  ("repo", "TEXT NOT NULL DEFAULT ''"), ("queue", "TEXT NOT NULL DEFAULT '[]'"),
                  ("always_allow", "INTEGER NOT NULL DEFAULT 0"), ("pinned", "REAL NOT NULL DEFAULT 0")],
        "projects": [("journal", "TEXT NOT NULL DEFAULT ''"), ("journal_chat", "INTEGER NOT NULL DEFAULT 0"),
                     ("memory", "TEXT NOT NULL DEFAULT ''"), ("repo", "TEXT NOT NULL DEFAULT ''")],
    }
    for t, items in adds.items():
        have = cols(t)
        for name, decl in items:
            if name not in have:
                _conn.execute(f"ALTER TABLE {t} ADD COLUMN {name} {decl}")


_migrate()


def q(sql, args=()):
    with _lock:
        return [dict(r) for r in _conn.execute(sql, args).fetchall()]


def q1(sql, args=()):
    rows = q(sql, args)
    return rows[0] if rows else None


def ex(sql, args=()):
    with _lock:
        cur = _conn.execute(sql, args)
        return cur.lastrowid


# ---------- passwords ----------

def hash_password(password: str) -> str:
    salt = secrets.token_hex(16)
    dk = hashlib.pbkdf2_hmac("sha256", password.encode(), salt.encode(), 240_000)
    return f"pbkdf2${salt}${dk.hex()}"


def check_password(password: str, stored: str) -> bool:
    try:
        _, salt, hexdk = stored.split("$")
    except ValueError:
        return False
    dk = hashlib.pbkdf2_hmac("sha256", password.encode(), salt.encode(), 240_000)
    return hmac.compare_digest(dk.hex(), hexdk)


# ---------- users ----------

def create_user(username: str, password: str, is_admin: bool = False) -> int:
    username = username.strip()
    if not username or len(username) > 64:
        raise ValueError("Логин пустой или слишком длинный")
    if len(password) < 6:
        raise ValueError("Пароль минимум 6 символов")
    if q1("SELECT id FROM users WHERE username=?", (username,)):
        raise ValueError("Такой логин уже есть")
    return ex(
        "INSERT INTO users(username,pw_hash,is_admin,created) VALUES(?,?,?,?)",
        (username, hash_password(password), 1 if is_admin else 0, time.time()),
    )


def set_password(user_id: int, password: str):
    if len(password) < 6:
        raise ValueError("Пароль минимум 6 символов")
    ex("UPDATE users SET pw_hash=? WHERE id=?", (hash_password(password), user_id))
    ex("DELETE FROM sessions WHERE user_id=?", (user_id,))


def delete_user(user_id: int):
    files = q("SELECT path FROM files WHERE user_id=?", (user_id,))
    ex("DELETE FROM users WHERE id=?", (user_id,))
    for f in files:
        try:
            os.remove(f["path"])
        except OSError:
            pass


def list_users():
    return q("SELECT id,username,is_admin,can_exec,view_chats,totp_enabled,created FROM users ORDER BY id")


def get_user(user_id: int):
    return q1("SELECT id,username,is_admin,can_exec,view_chats,instructions,admin_rules,github_token,github_repos,totp_enabled FROM users WHERE id=?", (user_id,))


def set_user_flag(user_id: int, field: str, value):
    if field not in ("can_exec", "is_admin", "view_chats", "instructions", "github_token", "github_repos", "totp_secret", "totp_enabled", "admin_rules"):
        raise ValueError("bad field")
    ex(f"UPDATE users SET {field}=? WHERE id=?", (value, user_id))


def authenticate(username: str, password: str):
    u = q1("SELECT * FROM users WHERE username=?", (username.strip(),))
    if u and check_password(password, u["pw_hash"]):
        return {"id": u["id"], "username": u["username"], "is_admin": u["is_admin"], "can_exec": u["can_exec"],
                "totp_enabled": u["totp_enabled"], "totp_secret": u["totp_secret"]}
    return None


def check_user_password(user_id: int, password: str) -> bool:
    u = q1("SELECT pw_hash FROM users WHERE id=?", (user_id,))
    return bool(u and check_password(password, u["pw_hash"]))


def change_password(user_id: int, password: str, keep_token: str = ""):
    if len(password) < 6:
        raise ValueError("Пароль минимум 6 символов")
    ex("UPDATE users SET pw_hash=? WHERE id=?", (hash_password(password), user_id))
    ex("DELETE FROM sessions WHERE user_id=? AND token<>?", (user_id, keep_token))


def user_by_name(username: str):
    return q1("SELECT id,username,is_admin FROM users WHERE username=?", (username.strip(),))


def drop_sessions(user_id: int):
    ex("DELETE FROM sessions WHERE user_id=?", (user_id,))


def totp_secret(user_id: int) -> str:
    u = q1("SELECT totp_secret FROM users WHERE id=?", (user_id,))
    return u["totp_secret"] if u else ""


def owner_id():
    """Главный администратор: логин из ADMIN_USER (config.env), иначе самый первый админ."""
    name = os.environ.get("ADMIN_USER", "").strip()
    if name:
        r = q1("SELECT id FROM users WHERE username=? AND is_admin=1", (name,))
        if r:
            return r["id"]
    return first_admin_id()


def first_admin_id():
    r = q1("SELECT MIN(id) i FROM users WHERE is_admin=1")
    return r["i"] if r else None


def stats():
    return {
        "users": q1("SELECT COUNT(*) n FROM users")["n"],
        "chats": q1("SELECT COUNT(*) n FROM chats")["n"],
        "messages": q1("SELECT COUNT(*) n FROM messages")["n"],
        "files": q1("SELECT COUNT(*) n FROM files")["n"],
        "active_jobs": q1("SELECT COUNT(*) n FROM messages WHERE status IN ('queued','running')")["n"],
    }


def recent_errors(limit=12):
    return q("SELECT id,chat_id,mode,error,updated FROM messages WHERE status='error' AND error<>'' ORDER BY id DESC LIMIT ?", (limit,))


def list_chats_admin(user_id: int):
    return q(
        "SELECT c.id,c.title,c.created,c.updated,(SELECT COUNT(*) FROM messages m WHERE m.chat_id=c.id) n FROM chats c WHERE c.user_id=? ORDER BY c.updated DESC",
        (user_id,),
    )


def get_chat_any(chat_id: int):
    return q1("SELECT c.*, u.username FROM chats c JOIN users u ON u.id=c.user_id WHERE c.id=?", (chat_id,))


# ---------- sessions ----------

def create_session(user_id: int) -> str:
    token = secrets.token_urlsafe(32)
    ex("INSERT INTO sessions(token,user_id,expires) VALUES(?,?,?)", (token, user_id, time.time() + SESSION_TTL))
    ex("DELETE FROM sessions WHERE expires<?", (time.time(),))
    return token


def session_user(token: str):
    if not token:
        return None
    row = q1(
        "SELECT u.id,u.username,u.is_admin,u.can_exec,u.view_chats,u.instructions,u.admin_rules,u.github_token,u.github_repos,u.totp_enabled FROM sessions s JOIN users u ON u.id=s.user_id WHERE s.token=? AND s.expires>?",
        (token, time.time()),
    )
    return row


def delete_session(token: str):
    ex("DELETE FROM sessions WHERE token=?", (token,))


# ---------- chats ----------

def list_chats(user_id: int):
    return q(
        "SELECT c.id,c.title,c.created,c.updated,c.project_id,c.repo,c.always_allow,c.pinned,c.opts,json_array_length(c.queue) queued,"
        "EXISTS(SELECT 1 FROM messages m WHERE m.chat_id=c.id AND m.role='assistant' AND m.status IN ('queued','running')) busy,"
        "EXISTS(SELECT 1 FROM messages m WHERE m.chat_id=c.id AND m.status='awaiting') awaiting,"
        "(SELECT MAX(m.updated) FROM messages m WHERE m.chat_id=c.id AND m.role='assistant' AND m.status IN ('done','error','awaiting')) last_reply,"
        "(SELECT MAX(m.id) FROM messages m WHERE m.chat_id=c.id AND m.role='assistant') last_id,"
        "(SELECT m.mode || '|' || m.status || '|' || substr(m.content,1,220) FROM messages m WHERE m.chat_id=c.id AND m.role='assistant' ORDER BY m.id DESC LIMIT 1) last_text "
        "FROM chats c WHERE c.user_id=? ORDER BY c.updated DESC",
        (user_id,),
    )


def create_chat(user_id: int, title: str = "Новый чат", project_id=None) -> int:
    now = time.time()
    cid = ex("INSERT INTO chats(user_id,title,created,updated,project_id) VALUES(?,?,?,?,?)", (user_id, title[:120], now, now, project_id))
    if project_id:
        touch_project(project_id)
    return cid


# ---------- projects ----------

def list_projects(user_id: int):
    return q(
        "SELECT p.id,p.name,p.repo,p.always_allow,p.saved_at,p.created,p.updated,(SELECT COUNT(*) FROM chats c WHERE c.project_id=p.id) chats "
        "FROM projects p WHERE p.user_id=? ORDER BY p.updated DESC",
        (user_id,),
    )


def create_project(user_id: int, name: str, instructions: str = "") -> int:
    now = time.time()
    return ex(
        "INSERT INTO projects(user_id,name,instructions,dir_token,created,updated) VALUES(?,?,?,?,?,?)",
        (user_id, name[:120], instructions[:8000], secrets.token_hex(8), now, now),
    )


def get_project(pid, user_id=None):
    if user_id is None:
        p = q1("SELECT * FROM projects WHERE id=?", (pid,))
    else:
        p = q1("SELECT * FROM projects WHERE id=? AND user_id=?", (pid, user_id))
    if p:
        p["plan"] = json.loads(p["plan"] or "[]")
    return p


def update_project(pid: int, **fields):
    allowed = {"name", "instructions", "notes", "plan", "always_allow", "saved_at", "journal", "journal_chat", "memory", "repo"}
    sets, args = [], []
    for k, v in fields.items():
        if k not in allowed:
            raise ValueError("bad field")
        if k == "plan":
            v = json.dumps(v, ensure_ascii=False)
        sets.append(f"{k}=?")
        args.append(v)
    sets.append("updated=?")
    args += [time.time(), pid]
    ex(f"UPDATE projects SET {','.join(sets)} WHERE id=?", tuple(args))


def touch_project(pid: int):
    ex("UPDATE projects SET updated=? WHERE id=?", (time.time(), pid))


def delete_project(pid: int):
    ex("DELETE FROM chats WHERE project_id=?", (pid,))
    ex("DELETE FROM projects WHERE id=?", (pid,))


def project_chats(pid: int):
    return q("SELECT id FROM chats WHERE project_id=?", (pid,))


def chat_plan_notes(chat_id: int):
    r = q1("SELECT plan,notes FROM chats WHERE id=?", (chat_id,))
    return (json.loads(r["plan"] or "[]"), r["notes"]) if r else ([], "")


def set_chat_plan(chat_id: int, plan):
    ex("UPDATE chats SET plan=? WHERE id=?", (json.dumps(plan, ensure_ascii=False), chat_id))


def set_chat_notes(chat_id: int, notes: str):
    ex("UPDATE chats SET notes=? WHERE id=?", (notes, chat_id))


def get_chat(chat_id: int, user_id: int):
    return q1("SELECT * FROM chats WHERE id=? AND user_id=?", (chat_id, user_id))


def rename_chat(chat_id: int, title: str):
    ex("UPDATE chats SET title=? WHERE id=?", (title.strip()[:120] or "Новый чат", chat_id))


def touch_chat(chat_id: int):
    r = q1("SELECT project_id FROM chats WHERE id=?", (chat_id,))
    if r and r["project_id"]:
        touch_project(r["project_id"])
    ex("UPDATE chats SET updated=? WHERE id=?", (time.time(), chat_id))


def delete_chat(chat_id: int):
    ex("DELETE FROM chats WHERE id=?", (chat_id,))


# ---------- messages ----------

_JSON_FIELDS = ("attachments", "outputs", "options", "job", "parts", "trace")
_LIST_FIELDS = ("attachments", "outputs", "parts", "trace")


def _decode(m):
    if not m:
        return m
    for k in _JSON_FIELDS:
        if k in m:
            m[k] = json.loads(m[k] or ("[]" if k in _LIST_FIELDS else "{}"))
    return m


def add_message(chat_id, role, mode, content="", attachments=None, options=None, status="done", outputs=None, parts=None):
    now = time.time()
    mid = ex(
        "INSERT INTO messages(chat_id,role,mode,content,attachments,outputs,options,status,parts,created,updated) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
        (
            chat_id,
            role,
            mode,
            content,
            json.dumps(attachments or []),
            json.dumps(outputs or []),
            json.dumps(options or {}),
            status,
            json.dumps(parts or []),
            now,
            now,
        ),
    )
    touch_chat(chat_id)
    return mid


def update_message(mid, touch: bool = True, **fields):
    """touch=False — правка задним числом (память, оценка): время ответа не меняется, иначе он снова считается новым."""
    if not fields:
        return
    sets, args = [], []
    for k, v in fields.items():
        if k in _JSON_FIELDS:
            v = json.dumps(v, ensure_ascii=False)
        sets.append(f"{k}=?")
        args.append(v)
    if touch:
        sets.append("updated=?")
        args.append(time.time())
    args.append(mid)
    ex(f"UPDATE messages SET {','.join(sets)} WHERE id=?", tuple(args))


def get_message(mid):
    return _decode(q1("SELECT * FROM messages WHERE id=?", (mid,)))


def get_message_for_user(mid, user_id):
    return _decode(
        q1(
            "SELECT m.* FROM messages m JOIN chats c ON c.id=m.chat_id WHERE m.id=? AND c.user_id=?",
            (mid, user_id),
        )
    )


def list_messages(chat_id):
    return [_decode(m) for m in q("SELECT * FROM messages WHERE chat_id=? ORDER BY id", (chat_id,))]


def list_messages_page(chat_id, limit: int, before: int = 0):
    """Последние limit сообщений до before (не включая). Для больших чатов: браузер грузит историю порциями."""
    if before:
        rows = q("SELECT * FROM messages WHERE chat_id=? AND id<? ORDER BY id DESC LIMIT ?", (chat_id, before, limit))
    else:
        rows = q("SELECT * FROM messages WHERE chat_id=? ORDER BY id DESC LIMIT ?", (chat_id, limit))
    return [_decode(m) for m in reversed(rows)]


def count_messages_before(chat_id, before: int) -> int:
    r = q1("SELECT COUNT(*) n FROM messages WHERE chat_id=? AND id<?", (chat_id, before))
    return r["n"] if r else 0


def active_jobs_count(user_id):
    r = q1(
        "SELECT COUNT(*) n FROM messages m JOIN chats c ON c.id=m.chat_id WHERE c.user_id=? AND m.status IN ('queued','running')",
        (user_id,),
    )
    return r["n"] if r else 0


def unfinished_jobs():
    return [_decode(m) for m in q("SELECT * FROM messages WHERE status IN ('queued','running') ORDER BY id")]


def delete_messages_from(chat_id, first_id):
    """Удаляет сообщения чата начиная с first_id (включительно). Возвращает удалённые."""
    msgs = [_decode(m) for m in q("SELECT * FROM messages WHERE chat_id=? AND id>=? ORDER BY id", (chat_id, first_id))]
    ex("DELETE FROM messages WHERE chat_id=? AND id>=?", (chat_id, first_id))
    ex("UPDATE chats SET summary='', summary_upto=0 WHERE id=? AND summary_upto>=?", (chat_id, first_id))
    return msgs


def get_queue(chat_id):
    r = q1("SELECT queue FROM chats WHERE id=?", (chat_id,))
    return json.loads(r["queue"] or "[]") if r else []


def set_queue(chat_id, items):
    ex("UPDATE chats SET queue=? WHERE id=?", (json.dumps(items, ensure_ascii=False), chat_id))


def chat_summary(chat_id):
    r = q1("SELECT summary,summary_upto FROM chats WHERE id=?", (chat_id,))
    return (r["summary"], r["summary_upto"]) if r else ("", 0)


def set_chat_summary(chat_id, summary, upto):
    ex("UPDATE chats SET summary=?, summary_upto=? WHERE id=?", (summary, upto, chat_id))


def previous_user_message(chat_id, before_id):
    return _decode(
        q1("SELECT * FROM messages WHERE chat_id=? AND id<? AND role='user' ORDER BY id DESC LIMIT 1", (chat_id, before_id))
    )


# ---------- settings ----------

def get_setting(key, default=""):
    r = q1("SELECT value FROM settings WHERE key=?", (key,))
    return r["value"] if r else default


def set_setting(key, value):
    ex("INSERT INTO settings(key,value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value", (key, value))


def chat_owner(chat_id):
    r = q1("SELECT user_id FROM chats WHERE id=?", (chat_id,))
    return r["user_id"] if r else None


# ---------- files ----------

def add_file(fid, user_id, path, mime, kind, name=""):
    ex(
        "INSERT INTO files(id,user_id,path,mime,kind,name,created) VALUES(?,?,?,?,?,?,?)",
        (fid, user_id, path, mime, kind, name, time.time()),
    )


def get_file(fid):
    return q1("SELECT * FROM files WHERE id=?", (fid,))


def user_dir(user_id: int) -> str:
    d = os.path.join(FILES_DIR, str(user_id))
    os.makedirs(d, exist_ok=True)
    return d


# ---------------- оценки ответов (датасет для дообучения) ----------------

def rating_stats():
    by = {r["rating"]: r["n"] for r in q("SELECT rating, COUNT(*) n FROM messages WHERE rating>0 GROUP BY rating")}
    ideal = (q1("SELECT COUNT(*) n FROM messages WHERE rating>0 AND ideal<>''") or {"n": 0})["n"]
    users = q(
        "SELECT u.username, COUNT(*) n FROM messages m JOIN users u ON u.id=m.rated_by "
        "WHERE m.rating>0 GROUP BY u.id ORDER BY n DESC"
    )
    return {"by": by, "ideal": ideal, "users": users}


def rated_messages(min_rating=0):
    return [_decode(m) for m in q(
        "SELECT m.*, c.user_id chat_user FROM messages m JOIN chats c ON c.id=m.chat_id "
        "WHERE m.rating>0 AND m.role='assistant' AND m.mode='text' AND (m.rating>=? OR m.ideal<>'') ORDER BY m.id",
        (min_rating,),
    )]


def history_before(chat_id, mid, limit=12):
    rows = q(
        "SELECT * FROM messages WHERE chat_id=? AND id<? AND mode='text' AND status='done' ORDER BY id DESC LIMIT ?",
        (chat_id, mid, limit),
    )
    return [_decode(r) for r in reversed(rows)]
