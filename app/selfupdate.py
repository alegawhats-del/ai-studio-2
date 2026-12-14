"""Самоулучшение: ИИ правит копию собственного кода и предлагает изменения, главный админ их применяет.

Агент работает в склонированной копии репозитория AI Studio в своей рабочей папке, проверяет правки
и вызывает propose_update. Изменения сохраняются здесь как патч. Применяет их только главный админ:
scripts/self_update.sh накладывает патч на свежую версию с GitHub, проверяет код, перезапускает приложение,
ждёт, пока оно поднимется, и только тогда отправляет коммит на GitHub. Не поднялось — возвращает прошлую версию.
"""
import json
import os
import re
import subprocess
import time

from . import db, tools

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
UPD_DIR = os.path.join(db.DATA_DIR, "updates")
MAX_PATCH = 3 * 1024 * 1024
FORBIDDEN = re.compile(r"^(config\.env.*|\.netenv|data/|logs/|run/|\.done/|venv/|models/|ComfyUI/|llama\.cpp/|\.git/)|\.env$")

with db._lock:
    db._conn.executescript(
        """
CREATE TABLE IF NOT EXISTS updates(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  user_id INTEGER,
  chat_id INTEGER,
  title TEXT NOT NULL,
  description TEXT NOT NULL DEFAULT '',
  patch TEXT NOT NULL,
  files TEXT NOT NULL DEFAULT '[]',
  base TEXT NOT NULL DEFAULT '',
  status TEXT NOT NULL DEFAULT 'pending',
  message TEXT NOT NULL DEFAULT '',
  commit_sha TEXT NOT NULL DEFAULT '',
  created REAL NOT NULL,
  decided REAL NOT NULL DEFAULT 0
);
"""
    )

_repo_cache: dict = {}


def self_repo() -> str:
    """владелец/название репозитория, из которого запущен сервер (или APP_REPO из config.env)."""
    env = os.environ.get("APP_REPO", "").strip()
    if env:
        return env
    if "repo" not in _repo_cache:
        repo = ""
        try:
            url = subprocess.run(["git", "-C", ROOT, "remote", "get-url", "origin"], capture_output=True, text=True, timeout=5).stdout.strip()
            m = re.search(r"github\.com[:/]([^/\s]+)/([^/\s]+?)(?:\.git)?$", url)
            if m:
                repo = f"{m.group(1)}/{m.group(2)}"
        except Exception:
            pass
        _repo_cache["repo"] = repo
    return _repo_cache["repo"]


def is_self(repo: str) -> bool:
    me = self_repo()
    return bool(me) and (repo or "").strip().lower() == me.lower()


# ---------------- предложение (вызывает агент) ----------------

async def propose(ws: str, path: str, title: str, description: str, user: dict, chat_id: int) -> dict:
    if user.get("id") != db.owner_id():
        raise RuntimeError("Предлагать изменения собственного кода может только чат главного администратора.")
    title = " ".join((title or "").split())[:120]
    if not title:
        raise RuntimeError("Нужно короткое название изменения (title)")
    d = tools.safe_path(ws, path or "")
    if not os.path.isdir(os.path.join(d, ".git")):
        raise RuntimeError(f"{path}: это не git-репозиторий. Сначала склонируй {self_repo() or 'репозиторий AI Studio'} через github_clone.")
    if not is_self(tools.gh_repo_of(d)):
        raise RuntimeError(f"Это не репозиторий AI Studio. propose_update работает только для {self_repo()}; для других репозиториев используй github_push.")
    script = (
        'BASE=$(git rev-parse --verify -q origin/main || git rev-parse --verify -q "@{u}" || git rev-parse HEAD); '
        'git add -A >/dev/null 2>&1; echo "BASE=$BASE"; echo "---NUMSTAT"; git diff --cached --numstat "$BASE"; '
        'echo "---PATCH"; git diff --cached --binary "$BASE"; git reset -q >/dev/null 2>&1'
    )
    r = await tools._run(d, script, 120)
    out = r["output"]
    if r["exit_code"] != 0 or "---PATCH" not in out:
        raise RuntimeError(f"Не удалось собрать изменения: {out[-500:]}")
    head, patch = out.split("---PATCH\n", 1) if "---PATCH\n" in out else (out, "")
    base = (re.search(r"BASE=([0-9a-f]{7,40})", head) or [None, ""])[1]
    files = []
    for line in head.split("---NUMSTAT", 1)[-1].strip().splitlines():
        parts = line.split("\t")
        if len(parts) == 3:
            files.append({"path": parts[2], "add": parts[0], "del": parts[1]})
    if not patch.strip() or not files:
        raise RuntimeError("Изменений нет: в копии кода ничего не поменялось относительно версии на GitHub.")
    bad = [f["path"] for f in files if FORBIDDEN.search(f["path"])]
    if bad:
        raise RuntimeError("Нельзя менять эти файлы: " + ", ".join(bad[:5]) + ". Верни их: git checkout -- путь, новые файлы удали.")
    if len(patch.encode()) > MAX_PATCH:
        raise RuntimeError("Изменения слишком большие (больше 3 МБ). Разбей на несколько предложений.")
    uid = db.ex(
        "INSERT INTO updates(user_id,chat_id,title,description,patch,files,base,created) VALUES(?,?,?,?,?,?,?,?)",
        (user["id"], chat_id, title, (description or "").strip()[:4000], patch, json.dumps(files, ensure_ascii=False), base, time.time()),
    )
    return {"id": uid, "files": files}


# ---------------- просмотр и решения (главный админ) ----------------

def _sync_status(row: dict) -> dict:
    """Скрипт применения пишет результат в файл: приложение в это время перезапускается."""
    if row["status"] == "applying":
        res = os.path.join(UPD_DIR, f"{row['id']}.json")
        if os.path.exists(res):
            try:
                with open(res, encoding="utf-8") as f:
                    r = json.load(f)
                st = r.get("status") if r.get("status") in ("applied", "failed", "rolled_back") else "failed"
                db.ex("UPDATE updates SET status=?, message=?, commit_sha=?, decided=? WHERE id=?",
                      (st, r.get("message", ""), r.get("commit", ""), time.time(), row["id"]))
                row.update(status=st, message=r.get("message", ""), commit_sha=r.get("commit", ""))
            except Exception:
                pass
    return row


def _log(uid: int) -> str:
    p = os.path.join(UPD_DIR, f"{uid}.log")
    if not os.path.exists(p):
        return ""
    with open(p, encoding="utf-8", errors="replace") as f:
        return f.read()[-6000:]


def list_updates() -> list[dict]:
    rows = db.q("SELECT id,user_id,chat_id,title,description,files,base,status,message,commit_sha,created,decided,length(patch) size FROM updates ORDER BY id DESC LIMIT 50")
    out = []
    for r in rows:
        r = _sync_status(r)
        r["files"] = json.loads(r["files"] or "[]")
        if r["status"] in ("applying", "failed", "rolled_back"):
            r["log"] = _log(r["id"])
        out.append(r)
    return out


def get_patch(uid: int) -> str:
    r = db.q1("SELECT patch FROM updates WHERE id=?", (uid,))
    if not r:
        raise RuntimeError("Нет такого предложения")
    return r["patch"]


def reject(uid: int):
    r = db.q1("SELECT status FROM updates WHERE id=?", (uid,))
    if not r:
        raise RuntimeError("Нет такого предложения")
    if r["status"] != "pending":
        raise RuntimeError("Это предложение уже не ждёт решения")
    db.ex("UPDATE updates SET status='rejected', decided=? WHERE id=?", (time.time(), uid))


def busy() -> bool:
    for r in db.q("SELECT id,status FROM updates WHERE status='applying'"):
        if _sync_status(dict(r))["status"] == "applying":
            return True
    return False


def apply(uid: int, owner: dict) -> None:
    row = db.q1("SELECT * FROM updates WHERE id=?", (uid,))
    if not row:
        raise RuntimeError("Нет такого предложения")
    if row["status"] not in ("pending", "failed"):
        raise RuntimeError("Это предложение уже обработано")
    if busy():
        raise RuntimeError("Уже применяется другое обновление, дождись его")
    repo = self_repo()
    if not repo or not os.path.isdir(os.path.join(ROOT, ".git")):
        raise RuntimeError("Папка сервера не подключена к GitHub, применять некуда. Обновления ставятся только на сервер, установленный через git clone.")
    token = tools.gh_token_for(owner, repo, "write")
    if not token:
        raise RuntimeError(f"Нет токена GitHub с правом записи в {repo}. Добавь его: Настройки → GitHub, доступ к {repo}, Contents: Read and write.")
    os.makedirs(UPD_DIR, exist_ok=True)
    patch_file = os.path.join(UPD_DIR, f"{uid}.patch")
    with open(patch_file, "w", encoding="utf-8") as f:
        f.write(row["patch"])
    for ext in (".json", ".log"):
        try:
            os.remove(os.path.join(UPD_DIR, f"{uid}{ext}"))
        except FileNotFoundError:
            pass
    db.ex("UPDATE updates SET status='applying', message='', decided=? WHERE id=?", (time.time(), uid))
    env = dict(os.environ, UPD_ID=str(uid), UPD_PATCH=patch_file, UPD_DIR=UPD_DIR, UPD_TITLE=row["title"],
               UPD_REPO=repo, GH_TOKEN=token, GH_USER=owner.get("username") or "ai-studio", AISTUDIO_ROOT=ROOT)
    # копия скрипта: во время работы он переключает файлы сервера на новую версию, в том числе сам себя
    script = os.path.join(UPD_DIR, f"{uid}.sh")
    import shutil
    shutil.copyfile(os.path.join(ROOT, "scripts", "self_update.sh"), script)
    subprocess.Popen(
        ["bash", script],
        cwd=ROOT, env=env, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        start_new_session=True, close_fds=True,
    )
