"""Облачная копия базы в MongoDB Atlas.

Сервер работает с локальной SQLite (быстро), а фоновый поток раз в SYNC_EVERY секунд отправляет
изменённые строки в Atlas. Каждая строка шифруется целиком ключом CLOUD_KEY (Fernet, AES-128 + HMAC),
поэтому в Atlas лежат только идентификаторы и зашифрованные блоки.

Защита от затирания: в облаке хранится id сервера-владельца. Новый сервер с пустой базой ничего
не отправляет, пока главный админ не выберет «Восстановить из облака» или «Сделать этот сервер главным».
"""
import hashlib
import json
import logging
import os
import re
import threading
import time
import uuid

from . import db

log = logging.getLogger("uvicorn.error")

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CONFIG = os.path.join(ROOT, "config.env")
WORKFLOW_DIR = os.environ.get("AISTUDIO_WORKFLOWS", os.path.join(ROOT, "workflows"))
SYNC_EVERY = int(os.environ.get("CLOUD_SYNC_SECONDS", "30"))
TABLES = {  # таблица -> первичный ключ
    "users": "id",
    "chats": "id",
    "messages": "id",
    "files": "id",
    "projects": "id",
    "settings": "key",
    "api_keys": "id",
    "mcp_servers": "id",
}
BATCH = 200

_state = {
    "enabled": False, "connected": False, "mode": "off", "last_sync": 0.0, "last_error": "",
    "latency_ms": None, "pushed": 0, "deleted": 0, "docs": None, "other_instance": "", "busy": False,
}
_wake = threading.Event()
_thread = None
_client = None


# ---------------- ключ и шифрование ----------------

def _uri() -> str:
    return os.environ.get("MONGO_URI", "").strip()


def _dbname() -> str:
    return os.environ.get("MONGO_DB", "").strip() or "aistudio"


def _write_config_key(name: str, value: str):
    """Записывает NAME=value в config.env: заменяет пустую строку NAME= или дописывает в конец."""
    try:
        with open(CONFIG, encoding="utf-8") as f:
            lines = f.read().splitlines()
        done = False
        for i, line in enumerate(lines):
            if line.strip() == f"{name}=":
                lines[i] = f"{name}={value}"
                done = True
                break
        if not done:
            lines.append(f"{name}={value}")
        with open(CONFIG, "w", encoding="utf-8") as f:
            f.write("\n".join(lines) + "\n")
        os.chmod(CONFIG, 0o600)
    except OSError as e:
        log.warning("cloud: не смог записать %s в config.env: %s", name, e)


def key() -> str:
    k = os.environ.get("CLOUD_KEY", "").strip()
    if not k:
        from cryptography.fernet import Fernet

        k = Fernet.generate_key().decode()
        os.environ["CLOUD_KEY"] = k
        _write_config_key("CLOUD_KEY", k)
        log.warning("cloud: создан новый ключ шифрования CLOUD_KEY (записан в config.env)")
    return k


def _fernet():
    from cryptography.fernet import Fernet

    return Fernet(key().encode())


def _instance_id() -> str:
    iid = db.get_setting("_cloud_instance", "")
    if not iid:
        iid = uuid.uuid4().hex
        db.set_setting("_cloud_instance", iid)
    return iid


def _fingerprint() -> str:
    """Короткий отпечаток ключа: по нему видно, тем ли ключом зашифровано облако."""
    return hashlib.sha256(key().encode()).hexdigest()[:12]


# ---------------- подключение ----------------

def _coll():
    global _client
    if _client is None:
        from pymongo import MongoClient

        _client = MongoClient(_uri(), serverSelectionTimeoutMS=15000, connectTimeoutMS=15000, socketTimeoutMS=60000,
                              retryWrites=True, appname="ai-studio")
    d = _client[_dbname()]
    return d["rows"], d["meta"]


def _has_table(table: str) -> bool:
    return bool(db.q1("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,)))


def _rows(table: str):
    pk = TABLES[table]
    if not _has_table(table):  # таблицу создаёт модуль, который ещё не загружен
        return
    for r in db.q(f"SELECT * FROM {table}"):
        if table == "settings" and r["key"].startswith("_cloud"):
            continue
        yield f"{table}:{r[pk]}", r


def _workflow_rows():
    if not os.path.isdir(WORKFLOW_DIR):
        return
    for name in sorted(os.listdir(WORKFLOW_DIR)):
        if name.endswith(".json"):
            try:
                with open(os.path.join(WORKFLOW_DIR, name), encoding="utf-8") as f:
                    yield f"workflow:{name}", {"name": name, "data": f.read()}
            except OSError:
                pass


def _local_snapshot():
    snap = {}
    for t in TABLES:
        for _id, row in _rows(t):
            snap[_id] = row
    for _id, row in _workflow_rows():
        snap[_id] = row
    return snap


def _hash(row) -> str:
    return hashlib.sha1(json.dumps(row, sort_keys=True, ensure_ascii=False, default=str).encode()).hexdigest()


# ---------------- синхронизация ----------------

def _check_owner(meta) -> bool:
    """True, если этот сервер может писать в облако."""
    iid = _instance_id()
    doc = meta.find_one({"_id": "instance"})
    if doc is None:
        meta.replace_one({"_id": "instance"}, {"_id": "instance", "id": iid, "fp": _fingerprint(), "since": time.time()}, upsert=True)
        return True
    if doc.get("id") == iid:
        if doc.get("fp") and doc["fp"] != _fingerprint():
            raise RuntimeError("Ключ CLOUD_KEY не совпадает с ключом, которым зашифровано облако. Верни прежний ключ в config.env.")
        return True
    _state["other_instance"] = doc.get("id", "")
    _state["mode"] = "conflict"
    return False


def sync_once() -> dict:
    from pymongo import DeleteOne, UpdateOne

    rows, meta = _coll()
    t0 = time.time()
    meta.find_one({"_id": "instance"})
    _state["latency_ms"] = int((time.time() - t0) * 1000)
    _state["connected"] = True
    if not _check_owner(meta):
        return {"skipped": "conflict"}
    _state["mode"] = "sync"
    _state["other_instance"] = ""
    f = _fernet()
    known = {d["_id"]: d.get("h") for d in rows.find({}, {"h": 1})}
    snap = _local_snapshot()
    ops, pushed = [], 0
    for _id, row in snap.items():
        h = _hash(row)
        if known.get(_id) == h:
            continue
        blob = f.encrypt(json.dumps(row, ensure_ascii=False, default=str).encode())
        ops.append(UpdateOne({"_id": _id}, {"$set": {"t": _id.split(":", 1)[0], "h": h, "enc": blob, "upd": time.time()}}, upsert=True))
        pushed += 1
        if len(ops) >= BATCH:
            rows.bulk_write(ops, ordered=False)
            ops = []
    gone = [k for k in known if k not in snap]
    ops += [DeleteOne({"_id": k}) for k in gone]
    for i in range(0, len(ops), BATCH):
        rows.bulk_write(ops[i : i + BATCH], ordered=False)
    meta.update_one({"_id": "instance"}, {"$set": {"last_sync": time.time()}})
    _state.update(last_sync=time.time(), last_error="", docs=len(snap))
    _state["pushed"] += pushed
    _state["deleted"] += len(gone)
    return {"pushed": pushed, "deleted": len(gone), "docs": len(snap)}


def _loop():
    while True:
        if _state["mode"] != "paused":
            _state["busy"] = True
            try:
                sync_once()
            except Exception as e:  # noqa: BLE001
                msg = str(e)
                msg = re.sub(r"mongodb(\+srv)?://[^\s'\"]+", "mongodb://***", msg)
                _state.update(connected=False, last_error=f"{type(e).__name__}: {msg[:300]}")
                log.warning("cloud sync: %s", _state["last_error"])
            finally:
                _state["busy"] = False
        _wake.wait(SYNC_EVERY)
        _wake.clear()


def start():
    global _thread
    if not _uri():
        _state.update(enabled=False, mode="off")
        return
    try:
        import cryptography  # noqa: F401
        import pymongo  # noqa: F401
    except ImportError as e:
        _state.update(enabled=True, mode="error", last_error=f"Не установлен модуль {e.name}. Выполни: bash install.sh update")
        return
    key()
    _state.update(enabled=True, mode="sync")
    if _thread is None:
        _thread = threading.Thread(target=_loop, name="cloud-sync", daemon=True)
        _thread.start()


def sync_now():
    _wake.set()


def status() -> dict:
    s = dict(_state)
    s["db"] = _dbname() if _uri() else ""
    s["every"] = SYNC_EVERY
    s["fingerprint"] = _fingerprint() if s["enabled"] else ""
    return s


# ---------------- решения при конфликте ----------------

def take_over():
    """Этот сервер становится главным: облако будет перезаписано его данными."""
    _, meta = _coll()
    meta.replace_one({"_id": "instance"}, {"_id": "instance", "id": _instance_id(), "fp": _fingerprint(), "since": time.time()}, upsert=True)
    _state.update(mode="sync", other_instance="")
    sync_now()


def restore():
    """Заменяет локальную базу данными из облака. Сессии сбрасываются, всем нужно войти заново."""
    from cryptography.fernet import InvalidToken

    rows, meta = _coll()
    f = _fernet()
    _state["mode"] = "paused"
    data = {t: [] for t in TABLES}
    workflows = []
    try:
        for d in rows.find({}):
            try:
                row = json.loads(f.decrypt(bytes(d["enc"])).decode())
            except InvalidToken:
                raise RuntimeError("Ключ CLOUD_KEY не подходит к данным в облаке. Впиши в config.env ключ со старого сервера.") from None
            t = d["_id"].split(":", 1)[0]
            if t == "workflow":
                workflows.append(row)
            elif t in data:
                data[t].append(row)
        if not data["users"]:
            raise RuntimeError("В облаке нет пользователей, восстанавливать нечего.")
        with db._lock:
            db._conn.execute("PRAGMA foreign_keys=OFF")
            try:
                db._conn.execute("BEGIN")
                for t in ("mcp_servers", "api_keys", "messages", "files", "chats", "projects", "sessions", "users"):
                    if _has_table(t):
                        db._conn.execute(f"DELETE FROM {t}")
                db._conn.execute("DELETE FROM settings WHERE key NOT LIKE '\\_cloud%' ESCAPE '\\'")
                for t in ("users", "projects", "chats", "messages", "files", "settings", "api_keys", "mcp_servers"):
                    cols = {r[1] for r in db._conn.execute(f"PRAGMA table_info({t})").fetchall()}
                    for row in data[t]:
                        row = {k: v for k, v in row.items() if k in cols}
                        if not row:
                            continue
                        keys = list(row)
                        db._conn.execute(
                            f"INSERT OR REPLACE INTO {t}({','.join(keys)}) VALUES({','.join('?' * len(keys))})",
                            [row[k] for k in keys],
                        )
                db._conn.execute("COMMIT")
            except Exception:
                db._conn.execute("ROLLBACK")
                raise
            finally:
                db._conn.execute("PRAGMA foreign_keys=ON")
        os.makedirs(WORKFLOW_DIR, exist_ok=True)
        for w in workflows:
            name = os.path.basename(w["name"])
            with open(os.path.join(WORKFLOW_DIR, name), "w", encoding="utf-8") as fh:
                fh.write(w["data"])
        meta.replace_one({"_id": "instance"}, {"_id": "instance", "id": _instance_id(), "fp": _fingerprint(), "since": time.time()}, upsert=True)
        result = {t: len(v) for t, v in data.items()}
        result["workflows"] = len(workflows)
        return result
    finally:
        _state.update(mode="sync", other_instance="")
        sync_now()


def cli(argv):
    """scripts/cloud.py: status | sync | restore | takeover | key"""
    cmd = argv[0] if argv else "status"
    if not _uri():
        raise SystemExit("MONGO_URI не задан в config.env")
    if cmd == "key":
        print(key())
    elif cmd == "sync":
        print(sync_once())
    elif cmd == "restore":
        print("Восстановлено:", restore())
    elif cmd == "takeover":
        take_over()
        print(sync_once())
    else:
        rows, meta = _coll()
        doc = meta.find_one({"_id": "instance"}) or {}
        print(json.dumps({
            "облако": _dbname(), "записей": rows.count_documents({}),
            "главный сервер": "этот" if doc.get("id") == _instance_id() else (doc.get("id") or "нет"),
            "ключ совпадает": (doc.get("fp") == _fingerprint()) if doc.get("fp") else None,
            "последняя синхронизация": time.strftime("%d.%m %H:%M:%S", time.localtime(doc["last_sync"])) if doc.get("last_sync") else None,
        }, ensure_ascii=False, indent=1))
