"""Задачи: человек накидывает список, студия выполняет их по очереди сама — даже когда вкладка закрыта.

Каждая задача идёт в своём чате (в проекте — в его общей папке и с его памятью), в режиме агента.
Когда задача закончилась, в неё записывается отчёт (итоговый ответ модели и список изменённых файлов),
и студия берёт следующую. Задача, которой нужно разрешение или ответ человека, помечается «нужен ты»,
а очередь идёт дальше.
"""
import asyncio
import json
import logging
import time

from . import db

log = logging.getLogger("uvicorn.error")

db.ex("""
CREATE TABLE IF NOT EXISTS tasks(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  user_id INTEGER NOT NULL,
  project_id INTEGER,
  text TEXT NOT NULL,
  status TEXT NOT NULL DEFAULT 'pending',
  position REAL NOT NULL DEFAULT 0,
  auto_approve INTEGER NOT NULL DEFAULT 1,
  chat_id INTEGER,
  report TEXT NOT NULL DEFAULT '',
  files TEXT NOT NULL DEFAULT '[]',
  error TEXT NOT NULL DEFAULT '',
  created REAL NOT NULL,
  started REAL NOT NULL DEFAULT 0,
  finished REAL NOT NULL DEFAULT 0
)""")
db.ex("CREATE INDEX IF NOT EXISTS idx_tasks_user ON tasks(user_id, status, position)")
_cols = {r["name"] for r in db.q("PRAGMA table_info(tasks)")}
if "attempts" not in _cols:
    db.ex("ALTER TABLE tasks ADD COLUMN attempts INTEGER NOT NULL DEFAULT 0")
if "resume" not in _cols:
    db.ex("ALTER TABLE tasks ADD COLUMN resume INTEGER NOT NULL DEFAULT 0")
if "target_chat" not in _cols:  # задача в уже существующий чат, а не в новый
    db.ex("ALTER TABLE tasks ADD COLUMN target_chat INTEGER")
if "msg_id" not in _cols:  # ответ, которым выполняется задача: по нему пишется отчёт
    db.ex("ALTER TABLE tasks ADD COLUMN msg_id INTEGER")


class Busy(Exception):
    """Чат задачи сейчас занят другим ответом — задача подождёт своей очереди."""

MAX_RESUMES = 3
RESUME_PROMPT = (
    "[Студия перезапускалась, и работа над этой задачей оборвалась. Продолжи с того места, где остановился: "
    "сначала посмотри, что уже сделано (файлы в рабочей папке, план, заметки, журнал), ничего не делай заново "
    "и доведи задачу до конца. В конце — отчёт по всей задаче.]"
)
TRANSIENT = ("Ответ прерван", "студия на сервере перезапускалась", "недоступна", "Connection", "connect", "ошибкой 50", "ошибкой 502",
             "ошибкой 503", "Timeout", "timed out", "ReadError", "RemoteProtocolError")

STATUSES = ("pending", "running", "done", "error", "blocked", "stopped")

TASK_PROMPT = (
    "[Задача из списка задач. Пользователь сейчас не на связи и не ответит на вопросы: выполни задачу сам до конца. "
    "Если чего-то не хватает, прими разумное решение и отметь его в отчёте. Перед тем как закончить, проверь результат. "
    "В конце дай короткий отчёт: что сделано, какие файлы изменены, как проверить и что не получилось.]\n\n"
)


def _pub(t) -> dict:
    d = dict(t)
    try:
        d["files"] = json.loads(d.get("files") or "[]")
    except ValueError:
        d["files"] = []
    d["title"] = (d["text"].strip().splitlines() or [""])[0][:120]
    return d


def paused(user_id: int) -> bool:
    return db.get_setting(f"tasks_paused:{user_id}", "") == "1"


def set_paused(user_id: int, value: bool):
    db.set_setting(f"tasks_paused:{user_id}", "1" if value else "")


def list_for(user_id: int, project_id=None, all_projects: bool = True) -> list:
    if all_projects:
        rows = db.q("SELECT * FROM tasks WHERE user_id=? ORDER BY CASE status WHEN 'running' THEN 0 WHEN 'pending' THEN 1 ELSE 2 END, "
                    "CASE WHEN status IN ('running','pending') THEN position ELSE -finished END", (user_id,))
    else:
        rows = db.q("SELECT * FROM tasks WHERE user_id=? AND IFNULL(project_id,0)=IFNULL(?,0) ORDER BY CASE status WHEN 'running' THEN 0 "
                    "WHEN 'pending' THEN 1 ELSE 2 END, CASE WHEN status IN ('running','pending') THEN position ELSE -finished END",
                    (user_id, project_id))
    return [_pub(r) for r in rows]


def get(task_id: int, user_id: int):
    r = db.q1("SELECT * FROM tasks WHERE id=? AND user_id=?", (task_id, user_id))
    return _pub(r) if r else None


def add(user_id: int, project_id, texts: list, auto_approve: bool, target_chat=None) -> list:
    top = (db.q1("SELECT MAX(position) AS p FROM tasks WHERE user_id=?", (user_id,)) or {}).get("p") or 0
    ids = []
    for i, text in enumerate(t.strip() for t in texts):
        if not text:
            continue
        ids.append(db.ex("INSERT INTO tasks(user_id,project_id,text,position,auto_approve,created,target_chat) VALUES(?,?,?,?,?,?,?)",
                         (user_id, project_id or None, text[:20000], top + i + 1, 1 if auto_approve else 0, time.time(), target_chat or None)))
    return ids


def move(task_id: int, user_id: int, direction: str):
    t = db.q1("SELECT * FROM tasks WHERE id=? AND user_id=? AND status='pending'", (task_id, user_id))
    if not t:
        return
    cmp, order = ("<", "DESC") if direction == "up" else (">", "ASC")
    other = db.q1(f"SELECT id, position FROM tasks WHERE user_id=? AND status='pending' AND position {cmp} ? ORDER BY position {order} LIMIT 1",
                  (user_id, t["position"]))
    if other:
        db.ex("UPDATE tasks SET position=? WHERE id=?", (other["position"], t["id"]))
        db.ex("UPDATE tasks SET position=? WHERE id=?", (t["position"], other["id"]))


def edit(task_id: int, user_id: int, text: str):
    db.ex("UPDATE tasks SET text=? WHERE id=? AND user_id=? AND status='pending'", (text.strip()[:20000], task_id, user_id))


def remove(task_id: int, user_id: int):
    db.ex("DELETE FROM tasks WHERE id=? AND user_id=? AND status!='running'", (task_id, user_id))


def retry(task_id: int, user_id: int):
    top = (db.q1("SELECT MIN(position) AS p FROM tasks WHERE user_id=? AND status='pending'", (user_id,)) or {}).get("p")
    db.ex("UPDATE tasks SET status='pending', chat_id=NULL, msg_id=NULL, report='', files='[]', error='', started=0, finished=0, position=? "
          "WHERE id=? AND user_id=? AND status IN ('done','error','blocked','stopped')",
          ((top - 1) if top is not None else 0, task_id, user_id))


def clear_finished(user_id: int):
    db.ex("DELETE FROM tasks WHERE user_id=? AND status IN ('done','stopped')", (user_id,))


def counts(user_id: int) -> dict:
    out = {s: 0 for s in STATUSES}
    for r in db.q("SELECT status, COUNT(*) AS n FROM tasks WHERE user_id=? GROUP BY status", (user_id,)):
        out[r["status"]] = r["n"]
    return out


# ---------------- выполнение ----------------

def _report_of(m) -> tuple[str, list]:
    try:
        parts = json.loads(m["parts"] or "[]")
    except ValueError:
        parts = []
    text = "\n\n".join(p.get("text", "") for p in parts if isinstance(p, dict) and p.get("type") == "text" and p.get("text")).strip()
    text = text or (m["content"] or "").strip()
    files = []
    for p in parts:
        if isinstance(p, dict) and p.get("type") == "tool" and p.get("status") == "done" and p.get("name") in ("write_file", "delete_file", "share_files", "make_pdf"):
            path = (p.get("meta") or {}).get("path") or (p.get("args") or {}).get("path") or (p.get("args") or {}).get("archive")
            if path:
                files.append(("удалён " if p["name"] == "delete_file" else "отдан файлом " if p["name"] == "share_files" else "") + str(path))
    return text[-6000:], list(dict.fromkeys(files))[:60]


def _finalize(t):
    """Задача в работе: если её ответ закончился, записать отчёт и статус."""
    if t["msg_id"]:
        m = db.q1("SELECT * FROM messages WHERE id=?", (t["msg_id"],))
    else:
        m = db.q1("SELECT * FROM messages WHERE chat_id=? AND role='assistant' AND mode='text' ORDER BY id DESC LIMIT 1", (t["chat_id"],))
    if not m:
        return False
    if m["status"] == "running":
        if t["status"] == "blocked":  # человек ответил в чате задачи — она снова в работе
            db.ex("UPDATE tasks SET status='running', error='' WHERE id=?", (t["id"],))
        return False
    if t["status"] == "blocked" and m["status"] == "awaiting":
        return False
    report, files = _report_of(m)
    try:
        stopped = bool(json.loads(m["job"] or "{}").get("stopped"))
    except ValueError:
        stopped = False
    status = {"done": "done", "awaiting": "blocked", "error": "error"}.get(m["status"], "done")
    if stopped:
        status = "stopped"
    # оборвалось из-за перезапуска или сбоя связи с моделью: продолжаем в том же чате, а не сдаёмся
    if status == "error" and (t["attempts"] or 0) < MAX_RESUMES and any(x in (m["error"] or "") for x in TRANSIENT):
        from . import tools as _tools
        if _tools.cfg("resume_after_restart") != "0":
            top = (db.q1("SELECT MIN(position) AS p FROM tasks WHERE user_id=? AND status='pending'", (t["user_id"],)) or {}).get("p")
            db.ex("UPDATE tasks SET status='pending', resume=1, attempts=attempts+1, error=?, position=? WHERE id=?",
                  ("Прервано, продолжу с того же места: " + (m["error"] or "")[:200], (top - 1) if top is not None else 0, t["id"]))
            return True
    err = (m["error"] or "") if status == "error" else ("Модель ждёт твоего разрешения или ответа — открой чат задачи" if status == "blocked" else "")
    db.ex("UPDATE tasks SET status=?, report=?, files=?, error=?, finished=? WHERE id=?",
          (status, report, json.dumps(files, ensure_ascii=False), err[:2000], time.time(), t["id"]))
    return True


async def loop(start_task, ready=None):
    """Фоновый цикл: дописывает отчёты закончившимся задачам и запускает следующие. start_task(task) -> chat_id.
    ready() — модели запущены; пока нет (сервер только поднялся, модели грузятся), новые задачи не берём."""
    # задачи, которые шли в момент перезапуска студии, закрываются по своим чатам
    while True:
        try:
            for t in db.q("SELECT * FROM tasks WHERE status IN ('running','blocked')"):
                if not t["chat_id"]:
                    if t["status"] == "blocked":
                        continue
                    db.ex("UPDATE tasks SET status='error', error='Чат задачи не создан', finished=? WHERE id=?", (time.time(), t["id"]))
                    continue
                _finalize(t)
            if ready and db.q1("SELECT 1 FROM tasks WHERE status='pending'") and not await ready():
                await asyncio.sleep(4)
                continue
            for r in db.q("SELECT DISTINCT user_id FROM tasks WHERE status='pending'"):
                uid = r["user_id"]
                if paused(uid) or db.q1("SELECT 1 FROM tasks WHERE user_id=? AND status='running'", (uid,)):
                    continue
                t = db.q1("SELECT * FROM tasks WHERE user_id=? AND status='pending' ORDER BY position LIMIT 1", (uid,))
                if not t:
                    continue
                db.ex("UPDATE tasks SET status='running', started=CASE WHEN started>0 AND resume=1 THEN started ELSE ? END WHERE id=?", (time.time(), t["id"]))
                try:
                    chat_id, msg_id = await start_task(dict(t))
                    db.ex("UPDATE tasks SET chat_id=?, msg_id=? WHERE id=?", (chat_id, msg_id, t["id"]))
                except Busy:
                    db.ex("UPDATE tasks SET status='pending', started=0 WHERE id=?", (t["id"],))
                except Exception as e:  # noqa: BLE001
                    log.warning("task %s start failed: %r", t["id"], e)
                    db.ex("UPDATE tasks SET status='error', error=?, finished=? WHERE id=?", (f"Не удалось запустить: {e}"[:2000], time.time(), t["id"]))
        except Exception as e:  # noqa: BLE001
            log.warning("tasks loop: %r", e)
        await asyncio.sleep(4)


def auto_ok(chat_id: int) -> bool:
    """В этом чате сейчас идёт задача с отметкой «без подтверждений»."""
    return bool(db.q1("SELECT 1 FROM tasks WHERE chat_id=? AND status='running' AND auto_approve=1", (chat_id,)))
