import asyncio
import logging
import json
import mimetypes
import os
import re
import shutil
import time
import uuid
from collections import defaultdict
from contextlib import asynccontextmanager

from fastapi import Depends, FastAPI, File, Form, HTTPException, Request, Response, UploadFile, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from . import agent, autoanswer, backup, cloud, comfy, db, diag, docs, gpu, llm, mcp, openai_api, preview, sched, selfupdate, paste, skills, sshkeys, tasks, term, tools, totp, voice

STATIC_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "static")
COOKIE = "aistudio_session"
MAX_UPLOAD = int(os.environ.get("MAX_UPLOAD_MB", "95")) * 1024 * 1024  # Cloudflare не пропускает запросы больше 100 МБ
MAX_IMAGE = 30 * 1024 * 1024
MAX_ACTIVE_JOBS = int(os.environ.get("MAX_ACTIVE_JOBS_PER_USER", "3"))
IMAGE_MIME = {"image/png": ".png", "image/jpeg": ".jpg", "image/webp": ".webp"}
ASSET_VERSION = str(int(time.time()))


def _close_interrupted():
    """Ответы, которые шли в момент перезапуска студии: ход работы оборван. Помечаем честно —
    шаги «выполняется» становятся «прервано», а ответ — ошибкой с подсказкой, как продолжить."""
    note = "Ответ прерван: студия на сервере перезапускалась. Работа продолжится сама, как только модели снова запустятся."
    if tools.cfg("resume_after_restart") == "0":
        note = "Ответ прерван: студия на сервере перезапускалась. Напиши «продолжай» — агент посмотрит, что уже сделано, и продолжит."
    out = []
    for m in db.q("SELECT id, parts FROM messages WHERE mode='text' AND status='running'"):
        try:
            parts = json.loads(m["parts"] or "[]")
        except ValueError:
            parts = []
        for p in parts:
            if isinstance(p, dict) and p.get("status") in ("running", "queued", "pending", "awaiting"):
                p["status"] = "error"
                p["error"] = "прервано перезапуском студии"
        db.ex("UPDATE messages SET status='error', error=?, parts=?, updated=? WHERE id=?",
              (note, json.dumps(parts, ensure_ascii=False), time.time(), m["id"]))
        out.append(m["id"])
    return out


async def _models_ready() -> bool:
    if not await llm.health("architect"):
        return False
    return (not llm.SPLIT) or await llm.health("agent")


RESUME_CHAT = ("Продолжай с того места, где остановился: студия перезапускалась посреди твоего ответа. "
               "Сначала посмотри, что уже сделано (файлы, план, заметки), ничего не повторяй и доведи дело до конца.")


async def _resume_chats(mids: list):
    """После перезапуска: дождаться моделей и продолжить оборванные ответы в обычных чатах (задачи продолжает свой цикл)."""
    if not mids or tools.cfg("resume_after_restart") == "0":
        return
    for _ in range(360):  # до 30 минут: после перезагрузки сервера модели грузятся не сразу
        if await _models_ready():
            break
        await asyncio.sleep(5)
    else:
        log.warning("resume: модели так и не поднялись, прерванные ответы не продолжены")
        return
    task_chats = {r["chat_id"] for r in db.q("SELECT chat_id FROM tasks WHERE chat_id IS NOT NULL")}
    seen = set()
    for mid in mids:
        m = db.get_message(mid)
        if not m or m["chat_id"] in task_chats or m["chat_id"] in seen:
            continue
        seen.add(m["chat_id"])
        opts = {k: v for k, v in (m["options"] or {}).items() if k in ("agent", "route", "style", "think", "repo")}
        items = db.get_queue(m["chat_id"])
        db.set_queue(m["chat_id"], [{"mode": "text", "content": RESUME_CHAT, "attachments": [], "options": opts, "t": time.time()}] + items)
        _resume_after_stop.add(m["chat_id"])
        asyncio.create_task(_dequeue(m["chat_id"]))


@asynccontextmanager
async def lifespan(app):
    interrupted = _close_interrupted()
    term.clean_run()
    comfy.resume_jobs()
    cloud.start()
    wd = asyncio.create_task(_queue_watchdog())
    tk = asyncio.create_task(tasks.loop(_start_task, _models_ready))
    rs = asyncio.create_task(_resume_chats(interrupted))
    bk = asyncio.create_task(backup.auto_loop())
    aa = asyncio.create_task(autoanswer.loop(_auto_answer))
    yield
    aa.cancel()
    wd.cancel()
    term.close_all()
    tk.cancel()
    rs.cancel()
    bk.cancel()
    await mcp.shutdown()
    voice.shutdown()


log = logging.getLogger("uvicorn.error")
app = FastAPI(lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)
app.include_router(openai_api.router)
app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")


def _sse(obj) -> str:
    return f"data: {json.dumps(obj, ensure_ascii=False)}\n\n"


SSE_HEADERS = {"Cache-Control": "no-cache", "X-Accel-Buffering": "no"}

# ---------------- auth ----------------

_fails: dict[str, list[float]] = defaultdict(list)


def client_ip(request: Request) -> str:
    return request.headers.get("cf-connecting-ip") or (request.client.host if request.client else "?")


# кто онлайн: время последнего запроса и последнего пинга из видимой вкладки (в памяти; в базу — не чаще раза в минуту)
_presence: dict[int, dict] = {}
ONLINE_SEC = 75


def _touch(uid: int, visible: bool | None = None):
    now = time.time()
    p = _presence.setdefault(uid, {"seen": 0.0, "visible": 0.0, "saved": 0.0})
    p["seen"] = now
    if visible:
        p["visible"] = now
    if now - p["saved"] > 60:
        p["saved"] = now
        try:
            db.ex("UPDATE users SET last_seen=? WHERE id=?", (now, uid))
        except Exception:  # noqa: BLE001
            pass


def current_user(request: Request):
    u = db.session_user(request.cookies.get(COOKIE, ""))
    if not u:
        raise HTTPException(401, "Нужно войти")
    _touch(u["id"])
    return u


def admin_user(u=Depends(current_user)):
    if not u["is_admin"]:
        raise HTTPException(403, "Только для администратора")
    return u


def is_owner(u) -> bool:
    return bool(u["is_admin"]) and u["id"] == db.owner_id()


def owner_user(u=Depends(current_user)):
    if not is_owner(u):
        raise HTTPException(403, "Только для главного администратора")
    return u


def can_view_chats(u) -> bool:
    return is_owner(u) or bool(u["is_admin"] and u.get("view_chats"))


def chats_viewer(u=Depends(current_user)):
    if not can_view_chats(u):
        raise HTTPException(404, "Не найдено")
    return u


def _public_user(u):
    return {
        "id": u["id"],
        "username": u["username"],
        "is_admin": bool(u["is_admin"]),
        "is_owner": is_owner(u),
        "can_exec": bool(u["is_admin"] or u.get("can_exec")),
        "instructions": u.get("instructions", ""),
        "github": _mask(u.get("github_token", "")),
        "totp": bool(u.get("totp_enabled")),
        "view_chats": can_view_chats(u),
        "face": "neon" if tools.cfg("face_mask") == "neon" else "particles",
        "llm_model": llm.LLM_MODEL,
        "auto_answer": autoanswer.minutes(u["id"]),
    }


def _mask(tok: str) -> str:
    tok = tok or ""
    return (tok[:7] + "…" + tok[-4:]) if len(tok) > 14 else ("задан" if tok else "")


class LoginIn(BaseModel):
    username: str
    password: str
    code: str = ""


def _throttle(key: str, limit: int = 8):
    now = time.time()
    _fails[key] = [t for t in _fails[key] if now - t < 300]
    if len(_fails[key]) >= limit:
        raise HTTPException(429, "Слишком много попыток. Подожди 5 минут.")


@app.post("/api/login")
async def login(data: LoginIn, request: Request, response: Response):
    ip = client_ip(request)
    _throttle(ip)
    u = db.authenticate(data.username, data.password)
    if not u:
        _fails[ip].append(time.time())
        raise HTTPException(401, "Неверный логин или пароль")
    if u["totp_enabled"]:
        code = data.code.strip()
        if not code:
            return {"need_code": True}
        _throttle(f"totp:{u['id']}", 6)
        if not totp.verify(u["totp_secret"], code):
            _fails[ip].append(time.time())
            _fails[f"totp:{u['id']}"].append(time.time())
            raise HTTPException(401, "Код не подошёл. Проверь время на телефоне и введи свежий код.")
    token = db.create_session(u["id"])
    secure = request.headers.get("x-forwarded-proto", request.url.scheme) == "https"
    response.set_cookie(COOKIE, token, max_age=db.SESSION_TTL, httponly=True, samesite="lax", secure=secure)
    return _public_user(db.get_user(u["id"]))


@app.post("/api/logout")
async def logout(request: Request, response: Response):
    db.delete_session(request.cookies.get(COOKIE, ""))
    response.delete_cookie(COOKIE)
    return {"ok": True}


@app.get("/api/me")
async def me(u=Depends(current_user)):
    return _public_user(u)


class MeIn(BaseModel):
    instructions: str | None = None
    github_token: str | None = None
    auto_answer: int | None = None  # через сколько минут студия сама отвечает на вопрос модели; 0 — не отвечать


@app.put("/api/me")
async def update_me(data: MeIn, u=Depends(current_user)):
    if data.instructions is not None:
        db.set_user_flag(u["id"], "instructions", data.instructions[:6000])
    if data.auto_answer is not None:
        autoanswer.set_minutes(u["id"], data.auto_answer)
    if data.github_token is not None:
        tok = data.github_token.strip()
        if tok and not re.match(r"^[A-Za-z0-9_]{20,255}$", tok):
            raise HTTPException(400, "Это не похоже на токен GitHub (ожидаю github_pat_… или ghp_…)")
        db.set_user_flag(u["id"], "github_token", tok)
        db.set_user_flag(u["id"], "github_repos", "{}")
    return _public_user(db.get_user(u["id"]))


@app.get("/api/me/github/allowed")
async def github_allowed(u=Depends(current_user)):
    """Репозитории, к которым пользователь дал модели доступ (без запроса к GitHub)."""
    return [{"repo": k, "access": v} for k, v in sorted(tools.gh_access(u).items())]


@app.get("/api/me/github/repos")
async def github_repos(u=Depends(current_user)):
    tok = (u.get("github_token") or "").strip()
    if not tok:
        raise HTTPException(400, "Сначала сохрани токен GitHub")
    try:
        repos = await tools.github_list_repos(tok)
    except RuntimeError as e:
        raise HTTPException(400, str(e))
    except Exception as e:  # noqa: BLE001
        raise HTTPException(502, f"Нет связи с GitHub ({type(e).__name__}). Если сервер не видит GitHub, задай прокси в Админке → Интернет и агент.")
    acc = tools.gh_access(u)
    for r in repos:
        r["access"] = acc.get(r["full_name"].lower(), "none")
    return repos


class RepoAccessIn(BaseModel):
    repo: str
    access: str


@app.put("/api/me/github/repos")
async def github_set_repo(data: RepoAccessIn, u=Depends(current_user)):
    if data.access not in ("none", "read", "write") or not re.match(r"^[\w.-]+/[\w.-]+$", data.repo):
        raise HTTPException(400, "Неверные данные")
    try:
        acc = json.loads(u.get("github_repos") or "{}")
    except ValueError:
        acc = {}
    acc = {k: v for k, v in acc.items() if k.lower() != data.repo.lower()}
    if data.access != "none":
        acc[data.repo] = data.access
    db.set_user_flag(u["id"], "github_repos", json.dumps(acc))
    return {"ok": True}


class PasswordChangeIn(BaseModel):
    old: str
    new: str


@app.post("/api/me/password")
async def change_my_password(data: PasswordChangeIn, request: Request, u=Depends(current_user)):
    _throttle(f"pw:{u['id']}")
    if not db.check_user_password(u["id"], data.old):
        _fails[f"pw:{u['id']}"].append(time.time())
        raise HTTPException(400, "Текущий пароль неверный")
    try:
        db.change_password(u["id"], data.new, request.cookies.get(COOKIE, ""))
    except ValueError as e:
        raise HTTPException(400, str(e))
    return {"ok": True}


class CodeIn(BaseModel):
    code: str = ""
    password: str = ""


@app.post("/api/me/totp/setup")
async def totp_setup(u=Depends(current_user)):
    if u.get("totp_enabled"):
        raise HTTPException(400, "Двухфакторная защита уже включена")
    secret = totp.new_secret()
    db.set_user_flag(u["id"], "totp_secret", secret)
    return {"secret": secret, "uri": totp.uri(secret, u["username"])}


@app.post("/api/me/totp/enable")
async def totp_enable(data: CodeIn, u=Depends(current_user)):
    secret = db.totp_secret(u["id"])
    if not secret:
        raise HTTPException(400, "Сначала начни настройку")
    _throttle(f"totp:{u['id']}", 6)
    if not totp.verify(secret, data.code.strip()):
        _fails[f"totp:{u['id']}"].append(time.time())
        raise HTTPException(400, "Код не подошёл. Введи свежий код из приложения.")
    db.set_user_flag(u["id"], "totp_enabled", 1)
    return _public_user(db.get_user(u["id"]))


@app.post("/api/me/totp/disable")
async def totp_disable(data: CodeIn, u=Depends(current_user)):
    _throttle(f"totp:{u['id']}", 6)
    if not db.check_user_password(u["id"], data.password) or not totp.verify(db.totp_secret(u["id"]), data.code.strip()):
        _fails[f"totp:{u['id']}"].append(time.time())
        raise HTTPException(400, "Нужны верный пароль и свежий код из приложения")
    db.set_user_flag(u["id"], "totp_enabled", 0)
    db.set_user_flag(u["id"], "totp_secret", "")
    return _public_user(db.get_user(u["id"]))


@app.get("/api/status")
async def status(u=Depends(current_user)):
    if llm.TEXT_ONLY:
        llm_ok, comfy_ok = await llm.health(), False
    else:
        llm_ok, comfy_ok = await asyncio.gather(llm.health(), comfy.health())
    slots = comfy.slots_status()
    if llm.TEXT_ONLY:
        slots = {k: False for k in slots}   # в этой сборке фото и видео нет вовсе
    return {
        "text": llm_ok,
        "comfy": comfy_ok,
        "slots": slots,
        "video_frames": [n for n, k in ((1, "video_i2v"), (2, "video_flf2v"), (3, "video_kf3"), (4, "video_kf4")) if slots[k]],
        "image": comfy_ok and gpu.current() != "text" and (slots["image_edit"] or slots["image_gen"]),
        "video": comfy_ok and gpu.current() != "text" and (slots["video_i2v"] or slots["video_t2v"]),
        # режим вообще настроен (есть воркфлоу); если нет — вкладка не показывается
        "image_set": any(slots[k] for k in slots if k.startswith("image")),
        "video_set": any(slots[k] for k in slots if k.startswith("video")),
        "github": tools.gh_can_push(u),
        "exec": tools.sandbox_ready() and bool(u["is_admin"] or u.get("can_exec")),
        "ctx": await llm.ctx_size() if llm_ok else 0,
        "max_upload_mb": MAX_UPLOAD // 1024 // 1024,
        "gpu_profile": gpu.current(),
        "text_only": llm.TEXT_ONLY,
        "engine": llm.LLM_ENGINE,
        "split": llm.SPLIT,
        "roles": {k: llm.role(k).title for k in llm.ROLES} if llm.SPLIT else {},
        "agent_ok": (await llm.health("agent")) if llm.SPLIT else llm_ok,
    }


# ---------------- helpers ----------------

def _file_info(fid):
    f = db.get_file(fid)
    if not f:
        return {"id": fid, "url": "", "mime": "", "name": "", "missing": True}
    return {"id": fid, "url": f"/files/{fid}", "mime": f["mime"], "name": f["name"]}


def _public_message(m):
    m = dict(m)
    job = m.pop("job", None) or {}
    m.pop("trace", None)
    m["attachments"] = [_file_info(f) for f in m["attachments"]]
    m["outputs"] = [_file_info(f) for f in m["outputs"]]
    m["stopped"] = bool(job.get("stopped"))
    m["usage"] = job.get("usage")
    m["compacted"] = bool(job.get("compacted"))
    m["limit"] = bool(job.get("limit"))
    return m


def _own_chat(chat_id: int, u):
    c = db.get_chat(chat_id, u["id"])
    if not c:
        raise HTTPException(404, "Чат не найден")
    return c


def _own_message(mid: int, u):
    m = db.get_message_for_user(mid, u["id"])
    if not m:
        raise HTTPException(404, "Нет сообщения")
    return m


async def _cleanup_messages(msgs, chat_id: int | None):
    """Останавливает задачи удаляемых сообщений и убирает их файлы, если на них больше никто не ссылается."""
    keep = set()
    if chat_id is not None:
        for m in db.list_messages(chat_id):
            keep.update(m["attachments"])
            keep.update(m["outputs"])
    for m in msgs:
        if m["status"] in ("queued", "running", "awaiting"):
            agent.request_stop(m["id"])
            pid = (m["job"] or {}).get("prompt_id")
            if pid:
                try:
                    await comfy.cancel(pid)
                except Exception:
                    pass
        for fid in m["attachments"] + m["outputs"]:
            if fid in keep:
                continue
            f = db.get_file(fid)
            if f:
                try:
                    os.remove(f["path"])
                except OSError:
                    pass
                db.ex("DELETE FROM files WHERE id=?", (fid,))


# ---------------- chats ----------------

class ChatIn(BaseModel):
    title: str = "Новый чат"
    project_id: int | None = None


@app.get("/api/chats")
async def chats(u=Depends(current_user)):
    return db.list_chats(u["id"])


CHAT_OPT_KEYS = ("agent", "think", "style", "route", "web")


def save_chat_opts(chat_id: int, opts: dict):
    """Режим ответа (агент, мышление, стиль, модель) у каждого чата свой: запоминаем последний выбранный."""
    keep = {k: opts[k] for k in CHAT_OPT_KEYS if k in (opts or {}) and isinstance(opts[k], (str, bool, int))}
    db.ex("UPDATE chats SET opts=? WHERE id=?", (json.dumps(keep, ensure_ascii=False), chat_id))


@app.put("/api/chats/{chat_id}/opts")
async def put_chat_opts(chat_id: int, data: dict, u=Depends(current_user)):
    _own_chat(chat_id, u)
    save_chat_opts(chat_id, data)
    return {"ok": True}


@app.post("/api/chats")
async def new_chat(data: ChatIn, u=Depends(current_user)):
    if data.project_id and not db.get_project(data.project_id, u["id"]):
        raise HTTPException(404, "Проект не найден")
    cid = db.create_chat(u["id"], data.title, data.project_id or None)
    return db.get_chat(cid, u["id"])


@app.patch("/api/chats/{chat_id}")
async def rename(chat_id: int, data: ChatIn, u=Depends(current_user)):
    _own_chat(chat_id, u)
    db.rename_chat(chat_id, data.title)
    return db.get_chat(chat_id, u["id"])


class PinIn(BaseModel):
    pinned: bool


@app.put("/api/chats/{chat_id}/pin")
async def pin_chat(chat_id: int, data: PinIn, u=Depends(current_user)):
    _own_chat(chat_id, u)
    db.ex("UPDATE chats SET pinned=? WHERE id=?", (time.time() if data.pinned else 0, chat_id))
    return {"ok": True, "pinned": data.pinned}


@app.delete("/api/chats/{chat_id}")
async def delete_chat(chat_id: int, u=Depends(current_user)):
    chat = _own_chat(chat_id, u)
    msgs = db.list_messages(chat_id)
    db.delete_messages_from(chat_id, 0)
    await _cleanup_messages(msgs, None)
    db.delete_chat(chat_id)
    if not chat.get("project_id"):
        tools.remove_ws(u["id"], chat_id)
    return {"ok": True}


# ---------------- проекты ----------------

class ProjectIn(BaseModel):
    name: str
    instructions: str = ""
    repo: str = ""


class ProjectPatch(BaseModel):
    name: str | None = None
    instructions: str | None = None
    notes: str | None = None
    memory: str | None = None
    repo: str | None = None
    always_allow: bool | None = None
    plan: list | None = None


def _clean_repo(repo: str, u) -> str:
    """Репозиторий проекта: владелец/название из тех, к которым пользователь дал доступ. Пусто — без репозитория."""
    repo = (repo or "").strip()
    if not repo:
        return ""
    m = tools.REPO_RE.match(repo)
    if not m:
        raise HTTPException(400, "Репозиторий укажи как владелец/название")
    full = f"{m.group(1)}/{m.group(2)}"
    if full.lower() not in tools.gh_access(u):
        raise HTTPException(400, f"К {full} нет доступа. Разреши его в Настройки → GitHub.")
    return full


def _own_project(pid: int, u):
    p = db.get_project(pid, u["id"])
    if not p:
        raise HTTPException(404, "Проект не найден")
    return p


def _project_public(p):
    d = tools.project_dir(p)
    files = tools.list_files(d)
    return {
        "id": p["id"], "name": p["name"], "instructions": p["instructions"], "notes": p["notes"], "plan": p["plan"],
        "memory": p.get("memory") or "", "memory_limit": tools.PROJECT_MEMORY_LIMIT, "repo": p.get("repo") or "",
        "always_allow": bool(p["always_allow"]), "saved_at": p["saved_at"], "updated": p["updated"],
        "files": len(files), "size": sum(f["size"] for f in files),
        "chats": db.q("SELECT id,title,updated FROM chats WHERE project_id=? ORDER BY updated DESC", (p["id"],)),
    }


class DocIn(BaseModel):
    markdown: str
    title: str = ""


@app.post("/api/docs/pdf")
async def make_pdf(data: DocIn, u=Depends(current_user)):
    err = docs.available()
    if err:
        raise HTTPException(503, f"Сборка PDF на сервере не настроена: выполни bash install.sh update. ({err[:200]})")
    if len(data.markdown) > docs.MAX_CHARS:
        raise HTTPException(413, "Слишком длинный текст для документа")
    title = " ".join(data.title.split())[:200]
    try:
        pdf = await asyncio.to_thread(docs.render_pdf, data.markdown, title)
    except Exception as e:  # noqa: BLE001
        raise HTTPException(500, f"Не удалось собрать PDF: {type(e).__name__}: {str(e)[:300]}")
    name = re.sub(r"[^\w.\- ]", "_", title or "документ").strip() or "документ"
    from urllib.parse import quote

    return Response(pdf, media_type="application/pdf", headers={"Content-Disposition": f"attachment; filename*=UTF-8''{quote(name)}.pdf"})


@app.get("/api/projects")
async def projects(u=Depends(current_user)):
    return db.list_projects(u["id"])


@app.post("/api/projects")
async def new_project(data: ProjectIn, u=Depends(current_user)):
    name = data.name.strip()
    if not name:
        raise HTTPException(400, "Назови проект")
    repo = _clean_repo(data.repo, u)
    pid = db.create_project(u["id"], name, data.instructions.strip())
    if repo:
        db.update_project(pid, repo=repo)
    return _project_public(db.get_project(pid))


@app.get("/api/projects/{pid}")
async def project(pid: int, u=Depends(current_user)):
    return _project_public(_own_project(pid, u))


@app.patch("/api/projects/{pid}")
async def patch_project(pid: int, data: ProjectPatch, u=Depends(current_user)):
    _own_project(pid, u)
    f = {}
    if data.name is not None and data.name.strip():
        f["name"] = data.name.strip()[:120]
    if data.instructions is not None:
        f["instructions"] = data.instructions[:8000]
    if data.notes is not None:
        f["notes"] = data.notes[:12000]
    if data.memory is not None:
        f["memory"] = data.memory[:tools.PROJECT_MEMORY_LIMIT]
    if data.repo is not None:
        f["repo"] = _clean_repo(data.repo, u)
    if data.always_allow is not None:
        f["always_allow"] = 1 if data.always_allow else 0
    if data.plan is not None:
        f["plan"] = tools.clean_plan(data.plan)
    if f:
        db.update_project(pid, **f)
    return _project_public(db.get_project(pid))


@app.delete("/api/projects/{pid}")
async def delete_project(pid: int, u=Depends(current_user)):
    p = _own_project(pid, u)
    for c in db.project_chats(pid):
        msgs = db.list_messages(c["id"])
        db.delete_messages_from(c["id"], 0)
        await _cleanup_messages(msgs, None)
    shutil.rmtree(tools.project_dir(p), ignore_errors=True)
    db.delete_project(pid)
    return {"ok": True}


def _zip_response(d: str, name: str):
    from starlette.background import BackgroundTask

    if not tools.list_files(d):
        raise HTTPException(400, "Файлов пока нет")
    path = tools.zip_dir(d)
    safe = re.sub(r"[^\w.\- ]", "_", name).strip() or "project"
    return FileResponse(path, media_type="application/zip", filename=f"{safe}.zip", background=BackgroundTask(os.remove, path))


@app.get("/api/projects/{pid}/zip")
async def project_zip(pid: int, u=Depends(current_user)):
    p = _own_project(pid, u)
    return await asyncio.to_thread(_zip_response, tools.project_dir(p), p["name"])


@app.post("/api/projects/{pid}/saved")
async def project_saved(pid: int, u=Depends(current_user)):
    """Пользователь подтвердил, что скачал файлы: папка проекта очищается."""
    p = _own_project(pid, u)
    tools.clear_dir(tools.project_dir(p))
    db.update_project(pid, saved_at=time.time())
    return _project_public(db.get_project(pid))


@app.get("/api/chats/{chat_id}/work")
async def chat_work(chat_id: int, u=Depends(current_user)):
    chat = _own_chat(chat_id, u)
    plan, notes = tools.get_plan_notes({"chat_id": chat_id, "project_id": chat.get("project_id")})
    return {"plan": plan, "notes": notes, "project_id": chat.get("project_id")}


class AllowIn(BaseModel):
    always_allow: bool


@app.put("/api/chats/{chat_id}/allow")
async def chat_allow(chat_id: int, data: AllowIn, u=Depends(current_user)):
    chat = _own_chat(chat_id, u)
    if chat.get("project_id"):
        db.update_project(chat["project_id"], always_allow=1 if data.always_allow else 0)
    else:
        db.ex("UPDATE chats SET always_allow=? WHERE id=?", (1 if data.always_allow else 0, chat_id))
    return {"ok": True}


class JournalIn(BaseModel):
    text: str


@app.get("/api/chats/{chat_id}/journal")
async def get_journal(chat_id: int, u=Depends(current_user)):
    chat = _own_chat(chat_id, u)
    text, upto = db.chat_summary(chat_id)
    shared = ""
    if chat.get("project_id"):
        p = db.get_project(chat["project_id"]) or {}
        if p.get("journal_chat") != chat_id:
            shared = p.get("journal") or ""
    return {"journal": text, "compacted": upto > 0, "project_journal": shared}


@app.put("/api/chats/{chat_id}/journal")
async def put_journal(chat_id: int, data: JournalIn, u=Depends(current_user)):
    _own_chat(chat_id, u)
    text = data.text.strip()[:12000]
    _, upto = db.chat_summary(chat_id)
    if not text and upto > 0:
        raise HTTPException(400, "Журнал нельзя оставить пустым: старая часть чата уже свернута, без журнала модель её забудет")
    llm.save_journal(chat_id, text)
    return {"ok": True, "journal": text}


@app.post("/api/chats/{chat_id}/journal/refresh")
async def refresh_journal(chat_id: int, u=Depends(current_user)):
    """Собрать журнал сейчас, не дожидаясь заполнения контекста: вся история чата сворачивается в журнал."""
    chat = _own_chat(chat_id, u)
    if chat_busy(chat_id):
        raise HTTPException(409, "Модель ещё отвечает, дождись конца ответа")
    last = db.q1("SELECT id FROM messages WHERE chat_id=? AND mode='text' AND status IN ('done','error') ORDER BY id DESC LIMIT 1", (chat_id,))
    if not last:
        raise HTTPException(400, "В чате пока нечего записывать")
    full = db.get_user(u["id"])
    ws = tools.chat_ws(chat)
    try:
        ok = await llm.compact_if_needed(chat_id, full, last["id"], {"agent": True}, False, ws, force=True, keep_all=True)
    except Exception as e:  # noqa: BLE001
        raise HTTPException(502, f"Модель не смогла составить журнал: {str(e)[:200]}")
    text, _ = db.chat_summary(chat_id)
    return {"ok": ok, "journal": text}


@app.delete("/api/chats/{chat_id}/plan")
async def clear_plan(chat_id: int, u=Depends(current_user)):
    chat = _own_chat(chat_id, u)
    tools.set_plan({"chat_id": chat_id, "project_id": chat.get("project_id")}, [])
    return {"ok": True}


@app.get("/api/chats/{chat_id}/files/zip")
async def chat_zip(chat_id: int, u=Depends(current_user)):
    chat = _own_chat(chat_id, u)
    return await asyncio.to_thread(_zip_response, tools.chat_ws(chat), chat["title"])


@app.get("/api/chats/{chat_id}/messages")
async def messages(chat_id: int, limit: int = 0, before: int = 0, u=Depends(current_user)):
    """Без limit — вся история (как раньше). С limit — последние limit сообщений до before: длинный чат грузится порциями."""
    _own_chat(chat_id, u)
    out = []
    rows = db.list_messages_page(chat_id, max(1, min(limit, 500)), before) if limit else db.list_messages(chat_id)
    for m in rows:
        if m["mode"] == "text" and m["status"] == "running" and not agent.is_active(m["id"]):
            db.update_message(m["id"], status="done")
            m["status"] = "done"
        out.append(_public_message(m))
    return out


@app.get("/api/messages/{mid}")
async def message(mid: int, u=Depends(current_user)):
    m = _own_message(mid, u)
    out = _public_message(m)
    if m["status"] in ("queued", "running") and m["job"].get("prompt_id"):
        out["queue_position"] = await comfy.queue_position(m["job"]["prompt_id"])
        out["started"] = m["job"].get("started")
    elif m["status"] == "queued" and m["mode"] != "text":
        pos = sched.media.position(mid)
        if pos is not None:
            out["queue_position"] = pos + 1
    return out


@app.post("/api/messages/{mid}/stop")
async def stop_message(mid: int, u=Depends(current_user)):
    m = _own_message(mid, u)
    if m["mode"] == "text":
        if not agent.request_stop(mid):
            agent.abandon(mid)
            if db.get_message(mid)["status"] == "running":
                db.update_message(mid, status="done")
    elif m["status"] in ("queued", "running"):
        db.update_message(mid, status="canceled", error="Отменено")
        sched.media.cancel(mid) if not m["job"].get("prompt_id") else None
        pid = m["job"].get("prompt_id")
        if pid:
            try:
                await comfy.cancel(pid)
            except Exception:
                pass
    return _public_message(db.get_message(mid))


# старое имя оставлено для совместимости
@app.post("/api/messages/{mid}/cancel")
async def cancel_message(mid: int, u=Depends(current_user)):
    return await stop_message(mid, u)


# ---------------- files ----------------

def _normalize_image(path: str) -> str | None:
    """Любую картинку (HEIC, GIF, BMP, TIFF…) приводит к JPEG. Возвращает новый путь или None, если это не картинка."""
    try:
        from PIL import Image, ImageOps

        try:
            import pillow_heif

            pillow_heif.register_heif_opener()
        except Exception:  # noqa: BLE001
            pass
        with Image.open(path) as im:
            im = ImageOps.exif_transpose(im).convert("RGB")
            new = os.path.splitext(path)[0] + ".jpg"
            im.save(new, "JPEG", quality=93)
        return new
    except Exception:  # noqa: BLE001
        return None


@app.post("/api/upload")
async def upload(files: list[UploadFile] = File(...), u=Depends(current_user)):
    res = []
    limit_mb = MAX_UPLOAD // 1024 // 1024
    for uf in files[:10]:
        name = os.path.basename(uf.filename or "file")[:200]
        mime = uf.content_type or mimetypes.guess_type(name)[0] or "application/octet-stream"
        if mime == "application/octet-stream":
            mime = mimetypes.guess_type(name)[0] or mime
        ext = re.sub(r"[^A-Za-z0-9.]", "", os.path.splitext(name)[1])[:12].lower()
        if ext in (".heic", ".heif"):
            mime = "image/heic"
        fid = uuid.uuid4().hex
        path = os.path.join(db.user_dir(u["id"]), f"{fid}{IMAGE_MIME.get(mime, ext)}")
        size, cap = 0, (MAX_IMAGE if mime.startswith("image/") else MAX_UPLOAD)
        try:
            with open(path, "wb") as f:
                while chunk := await uf.read(1024 * 1024):
                    size += len(chunk)
                    if size > cap:
                        raise HTTPException(413, f"{name}: больше {cap // 1024 // 1024} МБ")
                    f.write(chunk)
        except HTTPException:
            os.remove(path)
            raise
        if mime.startswith("image/") and mime not in IMAGE_MIME and mime != "image/svg+xml":
            new = await asyncio.to_thread(_normalize_image, path)
            if not new:
                os.remove(path)
                raise HTTPException(415, f"{name}: не смог открыть это изображение. Сохрани его как JPG или PNG.")
            if new != path:
                os.remove(path)
            path, mime, name = new, "image/jpeg", os.path.splitext(name)[0] + ".jpg"
        db.add_file(fid, u["id"], path, mime, "upload", name)
        res.append(_file_info(fid))
    return res


@app.get("/files/{fid}")
async def get_file(fid: str, download: int = 0, u=Depends(current_user)):
    f = db.get_file(fid)
    if not f or not os.path.exists(f["path"]) or (
            f["user_id"] != u["id"] and not is_owner(u) and not (can_view_chats(u) and f["user_id"] != db.owner_id())):
        raise HTTPException(404, "Файл не найден")
    name = f["name"] or os.path.basename(f["path"])
    inline = f["mime"].startswith(("image/", "video/", "audio/")) and f["mime"] != "image/svg+xml"
    if download or not inline:
        return FileResponse(f["path"], media_type="application/octet-stream", filename=name, headers={"X-Content-Type-Options": "nosniff"})
    return FileResponse(f["path"], media_type=f["mime"], headers={"Cache-Control": "private, max-age=86400"})


# ---------------- рабочая папка чата ----------------

@app.get("/api/chats/{chat_id}/files")
async def ws_files(chat_id: int, u=Depends(current_user)):
    # для панели: просматриваем всю папку и отдаём самые новые, иначе в большом проекте свежие файлы не попадали в список
    files = tools.list_files(tools.chat_ws(_own_chat(chat_id, u)), limit=20000)
    files.sort(key=lambda f: (-f["mtime"], f["path"]))
    return files[:2000]


def _ws_path(chat_id: int, u, path: str):
    chat = _own_chat(chat_id, u)
    try:
        p = tools.safe_path(tools.chat_ws(chat), path)
    except RuntimeError as e:
        raise HTTPException(400, str(e))
    if not os.path.isfile(p):
        raise HTTPException(404, "Файл не найден")
    return p


@app.get("/api/chats/{chat_id}/files/raw")
async def ws_raw(chat_id: int, path: str, download: int = 0, u=Depends(current_user)):
    p = _ws_path(chat_id, u, path)
    name = os.path.basename(p)
    mime = mimetypes.guess_type(name)[0] or "application/octet-stream"
    if download:
        return FileResponse(p, media_type="application/octet-stream", filename=name)
    headers = {"X-Content-Type-Options": "nosniff", "Cache-Control": "no-store"}
    if mime.startswith(("image/", "video/", "audio/")) and mime != "image/svg+xml":
        return FileResponse(p, media_type=mime, headers=headers)
    if mime in ("text/html", "image/svg+xml"):
        headers["Content-Security-Policy"] = "sandbox allow-scripts allow-forms"
        return FileResponse(p, media_type=mime, headers=headers)
    return FileResponse(p, media_type="text/plain; charset=utf-8", headers=headers)


@app.delete("/api/chats/{chat_id}/files")
async def ws_delete(chat_id: int, path: str, u=Depends(current_user)):
    p = _ws_path(chat_id, u, path)
    os.remove(p)
    return {"ok": True}


# ---------------- отправка и ответы ----------------

class SendIn(BaseModel):
    mode: str
    content: str = ""
    attachments: list[str] = []
    options: dict = {}


def _check_attachments(ids, u, images_only: bool):
    for fid in ids:
        f = db.get_file(fid)
        if not f or f["user_id"] != u["id"]:
            raise HTTPException(400, "Прикреплённый файл не найден")
        if images_only and f["mime"] not in IMAGE_MIME:
            raise HTTPException(400, "В режимах Фото и Видео можно прикладывать только изображения")


def _media_slot(mode: str, n_attachments: int, u) -> str:
    if gpu.current() == "text" or (gpu.status()["switching"]):
        raise HTTPException(503, "Сейчас видеокарта отдана текстовой модели (режим «Быстрый текст»): фото и видео отключены. Режим меняет главный администратор.")
    slot = comfy.choose_slot(mode, n_attachments)
    if not slot:
        if mode == "image" and not n_attachments:
            raise HTTPException(400, "Генерация фото по тексту не настроена. Приложи фото для редактирования.")
        if mode == "video" and not n_attachments:
            raise HTTPException(400, "Видео по тексту не настроено. Приложи фото, из которого делать видео.")
        raise HTTPException(503, "Этот режим ещё не настроен администратором")
    if db.active_jobs_count(u["id"]) >= MAX_ACTIVE_JOBS:
        raise HTTPException(429, f"В работе уже {MAX_ACTIVE_JOBS} задачи. Дождись окончания одной из них.")
    return slot


def _clean_options(mode: str, options: dict) -> dict:
    o = options or {}
    if mode == "text":
        out = {"web": True, "agent": bool(o.get("agent"))}  # интернет доступен всегда: модель сама решает, когда искать
        if o.get("style") in llm.STYLES:
            out["style"] = o["style"]
        if o.get("think") in ("fast", "deep", "steps"):
            out["think"] = o["think"]
        if o.get("route") in ("architect", "agent") and llm.SPLIT:
            out["route"] = o["route"]  # иначе «авто»: Архитектор планирует и проверяет, Агент делает
        if o.get("force_do"):
            out["force_do"] = True  # нажата «Сделать это»: тип запроса не угадываем
        if o.get("voice"):
            out["voice"] = True  # сообщение сказано в голосовом чате: отвечать коротко, без разметки
        return out
    out = {}
    if o.get("aspect") in ("auto", "9:16", "16:9", "1:1", "4:5", "3:4"):
        out["aspect"] = o["aspect"]
    if mode == "video" and o.get("duration") in (5, 8, 10, 15):
        out["duration"] = o["duration"]
    if mode == "image" and o.get("count") in (1, 2, 4):
        out["count"] = o["count"]
    if mode == "image" and o.get("quality") in (1, 2, 4):
        out["quality"] = o["quality"]
    if isinstance(o.get("enhance"), bool):
        out["enhance"] = o["enhance"]
    return out


def _decorate(ev):
    if ev["type"] in ("done", "error", "awaiting") and ev.get("message_id"):
        m = db.get_message(ev["message_id"])
        if m:
            ev["message"] = _public_message(m)
    return ev


def _subscribe_response(amid: int):
    async def gen():
        async for ev in agent.subscribe(amid):
            yield ": ping\n\n" if ev is None else _sse(ev)

    return StreamingResponse(gen(), media_type="text/event-stream", headers=SSE_HEADERS)


def _agent_stream(amid: int, u, first_events, decision=None):
    if not agent.start_background(amid, u, decision, first_events, _decorate):
        raise HTTPException(409, "Ответ уже формируется")
    return _subscribe_response(amid)


@app.get("/api/messages/{mid}/live")
async def live(mid: int, u=Depends(current_user)):
    """Подключиться к ответу, который идёт в фоне (после перехода между чатами или обрыва связи)."""
    m = _own_message(mid, u)
    if agent.has_run(mid):
        return _subscribe_response(mid)

    async def once():
        yield _sse({"type": "done", "message_id": mid, "message": _public_message(m)})

    return StreamingResponse(once(), media_type="text/event-stream", headers=SSE_HEADERS)


async def _reply(chat, u, um):
    """Создаёт ответ на пользовательское сообщение um (уже сохранённое)."""
    mode, opts = um["mode"], um["options"] or {}
    if mode == "text":
        for m in db.list_messages(chat["id"]):
            if m["status"] == "awaiting":
                agent.abandon(m["id"])
        amid = db.add_message(chat["id"], "assistant", "text", "", options=opts, status="running")
        db.update_message(amid, job={"user_mid": um["id"]})
        start = {"type": "start", "user": _public_message(um), "assistant": _public_message(db.get_message(amid))}
        return _agent_stream(amid, u, [start])
    slot = _media_slot(mode, len(um["attachments"]), u)
    amid = db.add_message(chat["id"], "assistant", mode, "", options=opts, status="queued")
    used = comfy.pick_images(slot, um["attachments"])
    db.update_message(amid, job={"slot": slot, "prompt": um["content"], "attachments": used, "frames": [len(used), len(um["attachments"])], "created": time.time()})
    comfy.start_job(amid)
    return {"user": _public_message(um), "assistant": _public_message(db.get_message(amid))}


def _validate_send(chat, data, u):
    if data.mode not in ("text", "image", "video"):
        raise HTTPException(400, "Неизвестный режим")
    content = data.content.strip()
    _check_attachments(data.attachments, u, images_only=data.mode != "text")
    if not content and not (data.mode == "text" and data.attachments):
        raise HTTPException(400, "Напиши, что сделать")
    if data.mode != "text":
        _media_slot(data.mode, len(data.attachments), u)
    if data.mode == "text" and (data.options or {}).get("repo"):
        if str(data.options["repo"]).strip().lower() not in tools.gh_access(u):
            raise HTTPException(400, "К этому репозиторию нет доступа. Разреши его в Настройки → GitHub.")
    return content


def _save_user_message(chat, data, u, content):
    chat_id = chat["id"]
    if data.mode == "text":
        ws = tools.chat_ws(chat)
        for fid in data.attachments:
            f = db.get_file(fid)
            if f and f["mime"] not in IMAGE_MIME:
                tools.add_upload(ws, f["path"], f["name"])
        if "repo" in (data.options or {}):
            db.ex("UPDATE chats SET repo=? WHERE id=?", (str(data.options.get("repo") or "").strip(), chat_id))
    if (db.get_chat_any(chat_id) or {}).get("title") == "Новый чат":
        t = paste.title(content).replace("\n", " ") or {"image": "Фото", "video": "Видео"}.get(data.mode, "Чат")
        db.rename_chat(chat_id, t[:60])
    umid = db.add_message(chat_id, "user", data.mode, content, data.attachments, _clean_options(data.mode, data.options))
    return db.get_message(umid)


@app.post("/api/chats/{chat_id}/send")
async def send(chat_id: int, data: SendIn, u=Depends(current_user)):
    chat = _own_chat(chat_id, u)
    content = _validate_send(chat, data, u)
    if chat_busy(chat_id):
        raise HTTPException(409, "В этом чате модель ещё отвечает. Сообщение можно поставить в очередь.")
    if data.mode == "text":
        save_chat_opts(chat_id, data.options or {})
    um = _save_user_message(chat, data, u, content)
    return await _reply(chat, u, um)


# ---------------- очередь сообщений в чате ----------------
# Пока модель отвечает, новые сообщения копятся в очереди чата. Когда ответ закончен, сервер сам
# берёт следующее: браузер для этого не нужен, можно закрыть вкладку.

_queue_locks: dict[int, asyncio.Lock] = defaultdict(asyncio.Lock)


def chat_busy(chat_id: int) -> bool:
    return any(agent.is_active(m["id"]) for m in db.q(
        "SELECT id FROM messages WHERE chat_id=? AND role='assistant' AND mode='text' AND status='running'", (chat_id,)))


def _queue_public(items):
    def short(t):
        typed, found = paste.split(t)
        return paste.preview(t)[:4000] if found and len(typed) <= 2000 and len(found) <= 10 else typed[:400]

    return [{"content": short(it["content"]), "mode": it["mode"], "files": len(it.get("attachments") or []), "t": it.get("t")} for it in items]


async def _dequeue(chat_id: int):
    async with _queue_locks[chat_id]:
        while True:
            if chat_busy(chat_id):
                return
            items = db.get_queue(chat_id)
            if not items:
                return
            it = items.pop(0)
            db.set_queue(chat_id, items)
            chat = db.get_chat_any(chat_id)
            u = db.get_user(chat["user_id"]) if chat else None
            if not chat or not u:
                return
            data = SendIn(mode=it["mode"], content=it["content"], attachments=it.get("attachments") or [], options=it.get("options") or {})
            try:
                content = _validate_send(chat, data, u)
                um = _save_user_message(chat, data, u, content)
                await _reply(chat, u, um)
            except HTTPException as e:
                aid = db.add_message(chat_id, "assistant", it["mode"], "", status="error")
                db.update_message(aid, error=f"Сообщение из очереди не отправлено: {e.detail}")
            except Exception as e:  # noqa: BLE001
                log.warning("dequeue chat=%s failed: %r", chat_id, e)
                return
            if it["mode"] == "text":
                return  # дальше очередь продолжит on_finish после этого ответа


def _last_reply_id(chat_id: int):
    r = db.q1("SELECT id FROM messages WHERE chat_id=? AND role='assistant' AND mode='text' ORDER BY id DESC LIMIT 1", (chat_id,))
    return r["id"] if r else None


async def _auto_answer(row: dict):
    """Пользователь не ответил на вопрос модели вовремя: отвечаем рекомендованным вариантом от его имени, с теми же настройками чата."""
    u, chat = db.get_user(row["user_id"]), db.get_chat_any(row["chat_id"])
    last = db.q1("SELECT id FROM messages WHERE chat_id=? ORDER BY id DESC LIMIT 1", (row["chat_id"],))
    if not u or not chat or not last or last["id"] != row["amid"] or chat_busy(chat["id"]):
        log.info("auto answer skipped chat=%s msg=%s: чат удалён или пользователь уже ответил", row["chat_id"], row["amid"])
        return
    asked = db.get_message(row["amid"])
    db.update_message(row["amid"], touch=False, parts=[p for p in asked["parts"] or [] if p.get("type") != "auto_answer"])
    data = SendIn(mode="text", content=row["text"], options=dict(asked["options"] or {}, force_do=True))
    um = _save_user_message(chat, data, u, row["text"])
    await _reply(chat, u, um)


@app.delete("/api/messages/{mid}/auto-answer")
async def cancel_auto_answer(mid: int, u=Depends(current_user)):
    _own_message(mid, u)
    autoanswer.cancel(mid, u["id"])
    return {"ok": True}


async def _start_task(t: dict):
    """Запустить задачу из списка: в выбранный чат или в новый (в проекте задачи, если он есть), режим агента.
    Возвращает (чат, ответ)."""
    u = db.get_user(t["user_id"])
    if not u:
        raise RuntimeError("пользователь удалён")
    target = t.get("chat_id") if t.get("resume") else t.get("target_chat")
    if target:
        chat = db.get_chat_any(target)
        if not chat or chat["user_id"] != u["id"]:
            raise RuntimeError("Чат задачи удалён")
        if chat_busy(chat["id"]):
            raise tasks.Busy()  # в чате идёт другой ответ: задача подождёт, пока он закончится
        db.ex("UPDATE tasks SET chat_id=?, resume=0 WHERE id=?", (chat["id"], t["id"]))
        text = tasks.RESUME_PROMPT if t.get("resume") else tasks.TASK_PROMPT + t["text"].strip()
        data = SendIn(mode="text", content=text, options={"agent": True})
        um = _save_user_message(chat, data, u, _validate_send(chat, data, u))
        await _reply(chat, u, um)
        return chat["id"], _last_reply_id(chat["id"])
    project_id = t.get("project_id")
    if project_id and not db.get_project(project_id, u["id"]):
        project_id = None
    title = "Задача: " + ((t["text"].strip().splitlines() or ["без названия"])[0])[:100]
    cid = db.create_chat(u["id"], title, project_id)
    db.ex("UPDATE tasks SET chat_id=? WHERE id=?", (cid, t["id"]))
    chat = db.get_chat_any(cid)
    data = SendIn(mode="text", content=tasks.TASK_PROMPT + t["text"].strip(), options={"agent": True})
    content = _validate_send(chat, data, u)
    um = _save_user_message(chat, data, u, content)
    await _reply(chat, u, um)
    return cid, _last_reply_id(cid)


# ---------------- рабочая панель: общий терминал и серверы ----------------

def _ws_user(ws: WebSocket):
    """Вход для WebSocket: та же сессия (cookie), что у страницы, и запрос только со своего сайта."""
    u = db.session_user(ws.cookies.get(COOKIE, ""))
    if not u:
        return None
    origin = ws.headers.get("origin", "")
    host = ws.headers.get("host", "")
    if origin and host and origin.split("://", 1)[-1].split("/")[0] != host:
        return None
    return u


@app.get("/api/term/targets")
async def term_targets(chat_id: int, u=Depends(current_user)):
    chat = _own_chat(chat_id, u)
    wsp = tools.chat_ws(chat)
    open_ = {s.target: {"target": s.target, "title": s.title} for s in term.sessions_for(u["id"], wsp)}
    return {"targets": term.targets(u, is_owner(u)), "open": list(open_.values())}


class TermClose(BaseModel):
    chat_id: int
    target: str


@app.post("/api/term/close")
async def term_close(data: TermClose, u=Depends(current_user)):
    chat = _own_chat(data.chat_id, u)
    term.close(u["id"], tools.chat_ws(chat), data.target)
    return {"ok": True}


@app.websocket("/api/term/ws")
async def term_ws(ws: WebSocket, chat_id: int, target: str = "local"):
    u = _ws_user(ws)
    if not u:
        await ws.close(code=4401)
        return
    chat = db.get_chat(chat_id, u["id"])
    if not chat:
        await ws.close(code=4404)
        return
    await ws.accept()
    try:
        tgt = term.resolve_target(u, is_owner(u), target)
        s = await term.open_session(u, tools.chat_ws(chat), tgt)
    except Exception as e:  # noqa: BLE001
        await ws.send_text(json.dumps({"t": "error", "text": str(e)}, ensure_ascii=False))
        await ws.close(code=4403)
        return
    q: asyncio.Queue = asyncio.Queue(maxsize=2000)
    s.subs.add(q)
    await ws.send_text(json.dumps({"t": "hello", "target": tgt, "title": s.title}, ensure_ascii=False))
    if s.buf:
        await ws.send_bytes(bytes(s.buf[-200_000:]))

    async def pump():
        while True:
            data = await q.get()
            while not q.empty() and len(data) < 256_000:
                data += q.get_nowait()
            await ws.send_bytes(data)

    sender = asyncio.create_task(pump())
    try:
        while True:
            msg = await ws.receive()
            if msg.get("type") == "websocket.disconnect":
                break
            raw = msg.get("text")
            if raw is None:
                continue
            try:
                m = json.loads(raw)
            except ValueError:
                continue
            if m.get("t") == "in" and isinstance(m.get("d"), str):
                if not s.alive():
                    s = await term.open_session(u, tools.chat_ws(chat), tgt)
                    s.subs.add(q)
                s.write(m["d"].encode(), human=True)
            elif m.get("t") == "resize":
                s.resize(int(m.get("c") or 80), int(m.get("r") or 24))
            elif m.get("t") == "restart":
                term.close(u["id"], tools.chat_ws(chat), tgt)
                s = await term.open_session(u, tools.chat_ws(chat), tgt)
                s.subs.add(q)
    except (WebSocketDisconnect, RuntimeError):
        pass
    finally:
        sender.cancel()
        s.subs.discard(q)


# ---------- превью сайта ----------

class PreviewIn(BaseModel):
    source: str = "files"   # files — файл из рабочей папки, port — порт на сервере студии, remote — порт на удалённом сервере
    path: str = "index.html"
    port: int = 0
    server_id: int = 0


@app.post("/api/chats/{chat_id}/preview")
async def preview_open(chat_id: int, data: PreviewIn, u=Depends(current_user)):
    chat = _own_chat(chat_id, u)
    wsp = tools.chat_ws(chat)
    if data.source == "files":
        rel = (data.path or "index.html").strip().lstrip("/")
        try:
            p = tools.safe_path(wsp, rel)
        except RuntimeError as e:
            raise HTTPException(400, str(e))
        if os.path.isdir(p):
            p = os.path.join(p, "index.html")
        if not os.path.isfile(p):
            raise HTTPException(404, f"Нет файла {rel} в рабочей папке")
        root = os.path.dirname(p)
        tok = preview.make(u["id"], "files", root=root, label=rel)
        return {"url": f"/pv/{tok}/{os.path.basename(p)}", "label": rel, "root": os.path.relpath(root, os.path.realpath(wsp))}
    if data.source == "port":
        if not (u["is_admin"] or u.get("can_exec")):
            raise HTTPException(403, "Нет права запускать команды")
        try:
            preview.check_port(int(data.port), is_owner(u))
        except ValueError as e:
            raise HTTPException(400, str(e))
        tok = preview.make(u["id"], "port", port=int(data.port), label=f"порт {data.port}")
        return {"url": f"/pv/{tok}/", "label": f"порт {data.port}"}
    if data.source == "remote":
        _exec_user(u)
        srv = term.server(u["id"], data.server_id)
        if not srv:
            raise HTTPException(404, "Нет такого сервера")
        if not 1 <= int(data.port) <= 65535:
            raise HTTPException(400, "Порт: 1–65535")
        try:
            lp = await term.tunnel(u["id"], srv["id"], int(data.port))
        except ValueError as e:
            raise HTTPException(400, str(e))
        tok = preview.make(u["id"], "port", port=lp, label=f"{srv['name']}:{data.port}")
        return {"url": f"/pv/{tok}/", "label": f"{srv['name']}:{data.port}"}
    raise HTTPException(400, "Неизвестный источник превью")


@app.api_route("/pv/{tok}/{path:path}", methods=["GET", "POST", "PUT", "PATCH", "DELETE", "HEAD", "OPTIONS"])
async def preview_serve(tok: str, path: str, request: Request):
    return await preview.serve(request, tok, path)


@app.get("/pv/{tok}")
async def preview_root(tok: str):
    return Response(status_code=307, headers={"Location": f"/pv/{tok}/"})


# ---------- браузер агента вживую ----------

@app.websocket("/api/browser/ws")
async def browser_ws(ws: WebSocket, chat_id: int):
    from . import browser
    u = _ws_user(ws)
    if not u:
        await ws.close(code=4401)
        return
    chat = db.get_chat(chat_id, u["id"])
    if not chat:
        await ws.close(code=4404)
        return
    if not browser.available():
        await ws.accept()
        await ws.send_text(json.dumps({"t": "error", "text": "Браузер не установлен: ./install.sh browser"}, ensure_ascii=False))
        await ws.close()
        return
    await ws.accept()
    wsp = tools.chat_ws(chat)
    allow_local = tools.server_access_on() and is_owner(u)
    counted = None

    async def frames():
        nonlocal counted
        last_hash, last_state = None, None
        while True:
            s = browser.get(chat_id)
            if s and counted is not s:
                if counted is not None:
                    counted["viewers"] = max(0, counted.get("viewers", 1) - 1)
                s["viewers"] = s.get("viewers", 0) + 1
                counted = s
            st = browser.live_state(chat_id)
            if st != last_state:
                await ws.send_text(json.dumps(st, ensure_ascii=False))
                last_state = st
            if s:
                img = await browser.frame(chat_id)
                if img:
                    h = hash(img)
                    if h != last_hash:
                        await ws.send_bytes(img)
                        last_hash = h
            await asyncio.sleep(0.35 if s and s.get("human") else 0.7)

    sender = asyncio.create_task(frames())
    try:
        while True:
            msg = await ws.receive()
            if msg.get("type") == "websocket.disconnect":
                break
            raw = msg.get("text")
            if not raw:
                continue
            try:
                m = json.loads(raw)
            except ValueError:
                continue
            try:
                if m.get("t") == "take":
                    await browser.ensure(chat_id)
                    browser.take(chat_id, True)
                elif m.get("t") == "release":
                    browser.take(chat_id, False)
                elif m.get("t") == "start":
                    await browser.ensure(chat_id)
                else:
                    await browser.human_input(chat_id, m, wsp, allow_local)
            except Exception as e:  # noqa: BLE001
                await ws.send_text(json.dumps({"t": "error", "text": str(e)[:300]}, ensure_ascii=False))
    except (WebSocketDisconnect, RuntimeError):
        pass
    finally:
        sender.cancel()
        if counted is not None:
            counted["viewers"] = max(0, counted.get("viewers", 1) - 1)
            # закрыл панель, не отдав управление — отдаём сами, чтобы ИИ не ждал впустую
            if counted["viewers"] == 0 and counted.get("human"):
                browser.take(chat_id, False)


# ---------- файлы рабочей папки: чтение и правка из редактора ----------

@app.get("/api/chats/{chat_id}/files/text")
async def ws_text(chat_id: int, path: str, u=Depends(current_user)):
    p = _ws_path(chat_id, u, path)
    size = os.path.getsize(p)
    if size > 3_000_000:
        return {"path": path, "size": size, "binary": True, "too_big": True, "mtime": os.path.getmtime(p)}
    data = open(p, "rb").read()
    if b"\x00" in data[:8000]:
        return {"path": path, "size": size, "binary": True, "mtime": os.path.getmtime(p)}
    return {"path": path, "size": size, "binary": False, "text": data.decode("utf-8", errors="replace"), "mtime": os.path.getmtime(p)}


class FileWriteIn(BaseModel):
    path: str
    content: str


@app.put("/api/chats/{chat_id}/files/raw")
async def ws_write(chat_id: int, data: FileWriteIn, u=Depends(current_user)):
    chat = _own_chat(chat_id, u)
    wsp = tools.chat_ws(chat)
    try:
        rel = tools.write_file(wsp, data.path, data.content)
    except RuntimeError as e:
        raise HTTPException(400, str(e))
    tools.mark_human_edit(wsp, rel)
    p = tools.safe_path(wsp, rel)
    return {"ok": True, "path": rel, "mtime": os.path.getmtime(p), "size": os.path.getsize(p)}


class ServerIn(BaseModel):
    name: str
    host: str
    port: int = 22
    username: str = "root"
    auto: bool = False
    note: str = ""
    key_mode: str = ""      # generate — создать новый ключ, paste — вставить свой, saved — загруженный, пусто — оставить как есть
    private_key: str = ""
    passphrase: str = ""    # пароль от вставленного ключа, нигде не хранится
    key_id: int = 0         # saved — взять загруженный ключ


def _exec_user(u):
    # свои серверы по SSH может подключать любой пользователь: это его машины и его доступы.
    # Команды на сервере самой студии по-прежнему решает право «команды» в Админке
    return u


@app.get("/api/servers")
async def servers_list(u=Depends(current_user)):
    _exec_user(u)
    return {"servers": term.servers(u["id"])}


@app.post("/api/servers")
async def servers_add(data: ServerIn, u=Depends(current_user)):
    _exec_user(u)
    try:
        s = await asyncio.to_thread(term.save_server, u["id"], data.model_dump())
    except ValueError as e:
        raise HTTPException(400, str(e))
    return {"server": s, "servers": term.servers(u["id"])}


@app.put("/api/servers/{sid}")
async def servers_edit(sid: int, data: ServerIn, u=Depends(current_user)):
    _exec_user(u)
    if not term.server(u["id"], sid):
        raise HTTPException(404, "Нет такого сервера")
    try:
        s = await asyncio.to_thread(term.save_server, u["id"], data.model_dump(), sid)
    except ValueError as e:
        raise HTTPException(400, str(e))
    return {"server": s, "servers": term.servers(u["id"])}


@app.delete("/api/servers/{sid}")
async def servers_delete(sid: int, u=Depends(current_user)):
    _exec_user(u)
    term.delete_server(u["id"], sid)
    return {"servers": term.servers(u["id"])}


class SshKeyIn(BaseModel):
    name: str = ""
    private_key: str
    passphrase: str = ""


@app.get("/api/ssh-keys")
async def ssh_keys_list(u=Depends(current_user)):
    return {"keys": sshkeys.listing(u["id"])}


@app.post("/api/ssh-keys")
async def ssh_keys_add(data: SshKeyIn, u=Depends(current_user)):
    try:
        k = await asyncio.to_thread(sshkeys.add, u["id"], data.name, data.private_key, data.passphrase)
    except sshkeys.NeedPassphrase as e:
        return {"need_passphrase": True, "text": str(e)}
    except ValueError as e:
        raise HTTPException(400, str(e))
    return {"key": k, "keys": sshkeys.listing(u["id"])}


@app.delete("/api/ssh-keys/{kid}")
async def ssh_keys_delete(kid: int, u=Depends(current_user)):
    sshkeys.delete(u["id"], kid)
    return {"keys": sshkeys.listing(u["id"])}


class ServerAiIn(BaseModel):
    on: bool


@app.post("/api/servers/{sid}/ai")
async def servers_ai(sid: int, data: ServerAiIn, u=Depends(current_user)):
    """Отключить ИИ от сервера (прервать, закрыть подключение, не пускать обратно) или вернуть ему доступ."""
    _exec_user(u)
    if not term.server(u["id"], sid=sid):
        raise HTTPException(404, "Нет такого сервера")
    await asyncio.to_thread(term.set_ai_blocked, sid, not data.on)
    return {"ok": True, "ai_off": not data.on}


class KeyInstallIn(BaseModel):
    password: str


@app.post("/api/servers/{sid}/install-key")
async def servers_install_key(sid: int, data: KeyInstallIn, u=Depends(current_user)):
    _exec_user(u)
    try:
        text = await term.install_key(u["id"], sid, data.password)
    except ValueError as e:
        return {"ok": False, "text": str(e)}
    try:
        text += "\n\n" + await term.test_server(u["id"], sid)
    except ValueError as e:
        return {"ok": False, "text": text + "\n\nКлюч добавлен, но вход по ключу не прошёл:\n" + str(e)}
    return {"ok": True, "text": text}


@app.post("/api/servers/{sid}/test")
async def servers_test(sid: int, u=Depends(current_user)):
    _exec_user(u)
    try:
        return {"ok": True, "text": await term.test_server(u["id"], sid)}
    except ValueError as e:
        return {"ok": False, "text": str(e)}


# ---------------- навыки ----------------

class SkillIn(BaseModel):
    text: str
    enabled: bool | None = None


@app.get("/api/skills")
async def skills_list(u=Depends(current_user)):
    return {"skills": skills.all_skills(), "can_edit": is_owner(u)}


@app.get("/api/skills/{name}")
async def skills_get(name: str, u=Depends(current_user)):
    text = skills.raw(name)
    if not text:
        raise HTTPException(404, "Нет такого навыка")
    return {"name": name, "text": text}


@app.put("/api/admin/skills/{name}")
async def skills_put(name: str, data: SkillIn, a=Depends(owner_user)):
    try:
        skills.save(name, data.text)
    except ValueError as e:
        raise HTTPException(400, str(e))
    return {"skills": skills.all_skills()}


@app.patch("/api/admin/skills/{name}")
async def skills_toggle(name: str, data: SkillIn, a=Depends(owner_user)):
    if data.enabled is not None:
        skills.set_enabled(name, data.enabled)
    return {"skills": skills.all_skills()}


@app.delete("/api/admin/skills/{name}")
async def skills_delete(name: str, a=Depends(owner_user)):
    skills.delete(name)
    return {"skills": skills.all_skills()}


class TaskIn(BaseModel):
    text: str = ""
    project_id: int | None = None
    auto_approve: bool = True
    chat_id: int | None = None  # выполнить в этом чате, а не в новом


class TaskPatch(BaseModel):
    text: str | None = None
    move: str | None = None


@app.get("/api/tasks")
async def tasks_list(u=Depends(current_user)):
    return {"tasks": tasks.list_for(u["id"]), "paused": tasks.paused(u["id"]), "counts": tasks.counts(u["id"])}


@app.post("/api/tasks")
async def tasks_add(data: TaskIn, u=Depends(current_user)):
    if data.project_id and not db.get_project(data.project_id, u["id"]):
        raise HTTPException(404, "Проект не найден")
    project_id = data.project_id
    if data.chat_id:
        c = db.get_chat_any(data.chat_id)
        if not c or c["user_id"] != u["id"]:
            raise HTTPException(404, "Чат не найден")
        project_id = c["project_id"]
    # несколько задач — блоки через пустую строку
    import re as _re
    texts = [x.strip() for x in _re.split(r"\n\s*\n", data.text or "") if x.strip()]
    if not texts:
        raise HTTPException(400, "Напиши задачу")
    tasks.add(u["id"], project_id, texts[:50], data.auto_approve, data.chat_id)
    return await tasks_list(u)


@app.patch("/api/tasks/{task_id}")
async def tasks_patch(task_id: int, data: TaskPatch, u=Depends(current_user)):
    if data.move in ("up", "down"):
        tasks.move(task_id, u["id"], data.move)
    if data.text is not None and data.text.strip():
        tasks.edit(task_id, u["id"], data.text)
    return await tasks_list(u)


@app.delete("/api/tasks/{task_id}")
async def tasks_delete(task_id: int, u=Depends(current_user)):
    tasks.remove(task_id, u["id"])
    return await tasks_list(u)


@app.post("/api/tasks/{task_id}/retry")
async def tasks_retry(task_id: int, u=Depends(current_user)):
    tasks.retry(task_id, u["id"])
    return await tasks_list(u)


@app.post("/api/tasks/{task_id}/stop")
async def tasks_stop(task_id: int, u=Depends(current_user)):
    t = tasks.get(task_id, u["id"])
    if t and t["status"] == "running" and t["chat_id"]:
        amid = _running_text_msg(t["chat_id"])
        if amid:
            agent.request_stop(amid)
    return await tasks_list(u)


@app.post("/api/tasks/clear")
async def tasks_clear(u=Depends(current_user)):
    tasks.clear_finished(u["id"])
    return await tasks_list(u)


class PauseIn(BaseModel):
    paused: bool


@app.post("/api/tasks/pause")
async def tasks_pause(data: PauseIn, u=Depends(current_user)):
    tasks.set_paused(u["id"], data.paused)
    return await tasks_list(u)


_resume_after_stop: set[int] = set()   # чаты, где ответ остановили кнопкой «Сейчас»: очередь должна пойти дальше


def _queue_blocked(chat_id: int) -> bool:
    """Очередь стоит по делу: ответ ждёт разрешения или пользователь сам нажал «Стоп»."""
    m = db.q1("SELECT id,status,job FROM messages WHERE chat_id=? AND role='assistant' AND mode='text' ORDER BY id DESC LIMIT 1", (chat_id,))
    if not m:
        return False
    if m["status"] == "awaiting":
        return True
    try:
        stopped = bool(json.loads(m["job"] or "{}").get("stopped"))
    except Exception:  # noqa: BLE001
        stopped = False
    return stopped and chat_id not in _resume_after_stop


async def _after_run(amid: int):
    m = db.get_message(amid)
    if not m or _queue_blocked(m["chat_id"]):
        return
    _resume_after_stop.discard(m["chat_id"])
    await _dequeue(m["chat_id"])


async def _queue_watchdog():
    """Страховка: если чат свободен, а в очереди что-то лежит (сбой, перезапуск, гонка), очередь всё равно пойдёт."""
    while True:
        await asyncio.sleep(5)
        try:
            for r in db.q("SELECT id FROM chats WHERE queue NOT IN ('', '[]')"):
                cid = r["id"]
                if not chat_busy(cid) and not _queue_locks[cid].locked() and not _queue_blocked(cid):
                    _resume_after_stop.discard(cid)
                    await _dequeue(cid)
        except Exception as e:  # noqa: BLE001
            log.warning("queue watchdog: %r", e)


agent.on_finish = _after_run


@app.get("/api/chats/{chat_id}/queue")
async def get_queue(chat_id: int, u=Depends(current_user)):
    _own_chat(chat_id, u)
    return {"queue": _queue_public(db.get_queue(chat_id)), "busy": chat_busy(chat_id)}


@app.post("/api/chats/{chat_id}/queue")
async def add_to_queue(chat_id: int, data: SendIn, u=Depends(current_user)):
    chat = _own_chat(chat_id, u)
    content = _validate_send(chat, data, u)
    items = db.get_queue(chat_id)
    if len(items) >= 20:
        raise HTTPException(429, "В очереди уже 20 сообщений")
    items.append({"mode": data.mode, "content": content, "attachments": data.attachments, "options": data.options or {}, "t": time.time()})
    db.set_queue(chat_id, items)
    started = not chat_busy(chat_id)
    if started:
        asyncio.create_task(_dequeue(chat_id))
    return {"queue": _queue_public(db.get_queue(chat_id) if not started else items), "started": started}


@app.delete("/api/chats/{chat_id}/queue/{idx}")
async def del_queue_item(chat_id: int, idx: int, u=Depends(current_user)):
    _own_chat(chat_id, u)
    items = db.get_queue(chat_id)
    if 0 <= idx < len(items):
        items.pop(idx)
        db.set_queue(chat_id, items)
    return {"queue": _queue_public(items)}


def _running_text_msg(chat_id: int):
    for m in db.q("SELECT id FROM messages WHERE chat_id=? AND role='assistant' AND mode='text' AND status='running' ORDER BY id DESC", (chat_id,)):
        if agent.is_active(m["id"]):
            return m["id"]
    return None


async def _start_when_free(chat_id: int):
    for _ in range(1200):
        if not chat_busy(chat_id):
            await _dequeue(chat_id)
            return
        await asyncio.sleep(0.5)


@app.post("/api/chats/{chat_id}/queue/{idx}/now")
async def queue_item_now(chat_id: int, idx: int, u=Depends(current_user)):
    """Отправить сообщение из очереди сразу: текст без файлов уходит в идущий ответ,
    остальное прерывает текущий ответ и запускается первым."""
    _own_chat(chat_id, u)
    items = db.get_queue(chat_id)
    if not 0 <= idx < len(items):
        raise HTTPException(404, "Этого сообщения уже нет в очереди")
    it = items.pop(idx)
    amid = _running_text_msg(chat_id)
    if amid and it["mode"] == "text" and not it.get("attachments") and agent.inject(amid, it["content"]):
        db.set_queue(chat_id, items)
        return {"queue": _queue_public(items), "how": "injected"}
    db.set_queue(chat_id, [it] + items)
    if amid:
        _resume_after_stop.add(chat_id)
        agent.request_stop(amid)
        asyncio.create_task(_start_when_free(chat_id))
        return {"queue": _queue_public(db.get_queue(chat_id)), "how": "restarted"}
    _resume_after_stop.add(chat_id)  # пользователь явно просит отправить: прошлый «Стоп» больше не держит очередь
    asyncio.create_task(_dequeue(chat_id))
    return {"queue": _queue_public(db.get_queue(chat_id)), "how": "started"}


@app.post("/api/chats/{chat_id}/queue/run")
async def run_queue(chat_id: int, u=Depends(current_user)):
    _own_chat(chat_id, u)
    if chat_busy(chat_id):
        # ответ ещё идёт: очередь продолжится сама, даже если прошлый ответ остановят
        _resume_after_stop.add(chat_id)
        asyncio.create_task(_start_when_free(chat_id))
        return {"queue": _queue_public(db.get_queue(chat_id)), "busy": True}
    await _dequeue(chat_id)
    return {"queue": _queue_public(db.get_queue(chat_id)), "busy": False}


class EditIn(BaseModel):
    content: str


@app.post("/api/messages/{mid}/edit")
async def edit_message(mid: int, data: EditIn, u=Depends(current_user)):
    m = _own_message(mid, u)
    if m["role"] != "user":
        raise HTTPException(400, "Править можно только свои сообщения")
    content = data.content.strip()
    if not content and not m["attachments"]:
        raise HTTPException(400, "Сообщение пустое")
    chat = _own_chat(m["chat_id"], u)
    removed = db.delete_messages_from(m["chat_id"], mid + 1)
    await _cleanup_messages(removed, m["chat_id"])
    db.update_message(mid, content=content)
    return await _reply(chat, u, db.get_message(mid))


@app.post("/api/messages/{mid}/regenerate")
async def regenerate(mid: int, u=Depends(current_user)):
    m = _own_message(mid, u)
    if m["role"] != "assistant":
        raise HTTPException(400, "Перегенерировать можно только ответ")
    um = db.previous_user_message(m["chat_id"], mid)
    if not um:
        raise HTTPException(400, "Не нашёл исходный запрос")
    chat = _own_chat(m["chat_id"], u)
    removed = db.delete_messages_from(m["chat_id"], um["id"] + 1)
    await _cleanup_messages(removed, m["chat_id"])
    return await _reply(chat, u, um)


class RatingIn(BaseModel):
    rating: int
    ideal: str = ""


@app.put("/api/messages/{mid}/rating")
async def rate_message(mid: int, data: RatingIn, u=Depends(current_user)):
    m = _own_message(mid, u)
    if m["role"] != "assistant":
        raise HTTPException(400, "Оценить можно только ответ")
    if data.rating not in (0, 1, 2, 3, 4):
        raise HTTPException(400, "Оценка от 1 до 4")
    ideal = data.ideal.strip()[:20000] if data.rating else ""
    db.update_message(mid, touch=False, rating=data.rating, ideal=ideal, rated_by=u["id"] if data.rating else None)
    return {"ok": True, "rating": data.rating, "ideal": ideal}


def _msg_text(m) -> str:
    parts = m.get("parts") or []
    t = "\n\n".join(p.get("text", "") for p in parts if p.get("type") == "text").strip()
    return t or re.sub(r"<think>.*?</think>", "", m.get("content") or "", flags=re.S).strip()


def _has_tools(m) -> bool:
    return any(p.get("type") == "tool" for p in (m.get("parts") or []))


def _dataset(kind: str, min_rating: int):
    out, skipped = [], {"tools": 0, "empty": 0}
    for m in db.rated_messages(min_rating):
        answer = _msg_text(m)
        if kind == "dpo" and not m["ideal"]:
            continue
        if _has_tools(m) and not m["ideal"]:
            skipped["tools"] += 1
            continue
        hist = []
        for h in db.history_before(m["chat_id"], m["id"]):
            txt = h["content"].strip() if h["role"] == "user" else _msg_text(h)
            if txt and not (h["role"] == "assistant" and _has_tools(h)):
                hist.append({"role": h["role"], "content": txt})
        while hist and hist[0]["role"] != "user":
            hist.pop(0)
        if not hist or hist[-1]["role"] != "user":
            skipped["empty"] += 1
            continue
        if kind == "dpo":
            if not answer:
                skipped["empty"] += 1
                continue
            out.append({"prompt": hist, "chosen": [{"role": "assistant", "content": m["ideal"]}],
                        "rejected": [{"role": "assistant", "content": answer}], "rating": m["rating"]})
        else:
            best = m["ideal"] or answer
            if not best:
                skipped["empty"] += 1
                continue
            out.append({"messages": hist + [{"role": "assistant", "content": best}], "rating": m["rating"],
                        "source": "ideal" if m["ideal"] else "answer"})
    return out, skipped


class KeyIn(BaseModel):
    name: str = ""


@app.get("/api/keys")
async def my_keys(u=Depends(current_user)):
    return openai_api.list_keys(u["id"])


@app.post("/api/keys")
async def new_key(data: KeyIn, u=Depends(current_user)):
    if sum(1 for k in openai_api.list_keys(u["id"]) if not k["revoked"]) >= 10:
        raise HTTPException(400, "Не больше 10 активных ключей. Отзови ненужные.")
    return openai_api.create_key(u["id"], data.name)


@app.delete("/api/keys/{kid}")
async def del_key(kid: int, u=Depends(current_user)):
    if not openai_api.revoke_key(kid, None if is_owner(u) else u["id"]):
        raise HTTPException(404, "Ключ не найден")
    return {"ok": True}


@app.get("/api/admin/keys")
async def all_keys(a=Depends(owner_user)):
    return openai_api.list_keys(None)


class McpIn(BaseModel):
    name: str
    title: str = ""
    kind: str = "http"
    url: str = ""
    command: str = ""
    headers: str = ""
    env: str = ""
    access: str = "all"
    ask: bool = True
    enabled: bool = True


@app.get("/api/admin/mcp")
async def mcp_list(a=Depends(owner_user)):
    return mcp.list_servers(public=True)


@app.post("/api/admin/mcp")
async def mcp_add(data: McpIn, a=Depends(owner_user)):
    try:
        sid = mcp.save_server(data.model_dump())
    except ValueError as e:
        raise HTTPException(400, str(e))
    return await mcp_check(sid, a)


@app.put("/api/admin/mcp/{sid}")
async def mcp_edit(sid: int, data: McpIn, a=Depends(owner_user)):
    if not db.q1("SELECT id FROM mcp_servers WHERE id=?", (sid,)):
        raise HTTPException(404, "Нет такого подключения")
    try:
        mcp.save_server(data.model_dump(), sid)
    except ValueError as e:
        raise HTTPException(400, str(e))
    return await mcp_check(sid, a)


@app.post("/api/admin/mcp/{sid}/check")
async def mcp_check(sid: int, a=Depends(owner_user)):
    row = db.q1("SELECT * FROM mcp_servers WHERE id=?", (sid,))
    if not row:
        raise HTTPException(404, "Нет такого подключения")
    try:
        st = await asyncio.wait_for(mcp.refresh(row, force=True), 150)
    except asyncio.TimeoutError:
        st = {"tools": [], "error": "Сервис не ответил за 2,5 минуты"}
    return {"id": sid, "error": st["error"], "tools": [{"name": t["name"], "description": (t.get("description") or "")[:200]} for t in st["tools"]]}


@app.delete("/api/admin/mcp/{sid}")
async def mcp_del(sid: int, a=Depends(owner_user)):
    mcp.delete_server(sid)
    return {"ok": True}


class RulesIn(BaseModel):
    rules: str


@app.get("/api/admin/users/{uid}/rules")
async def get_user_rules(uid: int, a=Depends(owner_user)):
    u = db.get_user(uid)
    if not u:
        raise HTTPException(404, "Нет пользователя")
    return {"rules": u.get("admin_rules") or ""}


@app.put("/api/admin/users/{uid}/rules")
async def put_user_rules(uid: int, data: RulesIn, a=Depends(owner_user)):
    if not db.get_user(uid):
        raise HTTPException(404, "Нет пользователя")
    db.set_user_flag(uid, "admin_rules", data.rules.strip()[:tools.RULES_LIMIT])
    return {"ok": True}


class AccessIn(BaseModel):
    on: bool
    auto: bool = False


@app.get("/api/admin/server-access")
async def get_server_access(a=Depends(owner_user)):
    return {"on": tools.server_access_on(), "auto": tools.server_access_auto()}


@app.put("/api/admin/server-access")
async def put_server_access(data: AccessIn, a=Depends(owner_user)):
    db.set_setting(tools.SERVER_ACCESS_KEY, ("auto" if data.auto else "1") if data.on else "0")
    return {"on": data.on, "auto": data.on and data.auto}


@app.get("/api/admin/backup")
async def backup_state(a=Depends(owner_user)):
    return backup.state()


@app.post("/api/admin/backup/save")
async def backup_save(a=Depends(owner_user)):
    try:
        return await asyncio.to_thread(backup.save, db.get_user(a["id"]), "вручную")
    except RuntimeError as e:
        raise HTTPException(400, str(e))


@app.get("/api/admin/backup/preview")
async def backup_preview(a=Depends(owner_user)):
    """Что лежит в копии на GitHub — показать перед восстановлением."""
    try:
        d = await asyncio.to_thread(backup.load, db.get_user(a["id"]))
    except RuntimeError as e:
        raise HTTPException(400, str(e))
    known = {u["username"] for u in db.q("SELECT username FROM users")}
    return {
        "saved_at": d.get("saved_at", ""),
        "system_prompt": bool((d.get("settings") or {}).get("system_prompt")),
        "shared_memory": len((d.get("settings") or {}).get("shared_memory") or ""),
        "users": [u["username"] for u in d.get("users") or [] if u.get("username") in known and u.get("instructions")],
        "users_missing": [u["username"] for u in d.get("users") or [] if u.get("username") not in known],
        "projects": [p["name"] for p in d.get("projects") or []],
        "workflows": list((d.get("workflows") or {}).keys()),
        "mcp": [m["name"] for m in d.get("mcp") or []],
    }


@app.post("/api/admin/backup/restore")
async def backup_restore(a=Depends(owner_user)):
    try:
        d = await asyncio.to_thread(backup.load, db.get_user(a["id"]))
    except RuntimeError as e:
        raise HTTPException(400, str(e))
    return {"ok": True, "done": backup.apply(d)}


class AutoIn(BaseModel):
    auto: bool


@app.put("/api/admin/backup/auto")
async def backup_auto(data: AutoIn, a=Depends(owner_user)):
    backup.set_auto(data.auto)
    return backup.state()


@app.get("/api/admin/updates")
async def updates_list(a=Depends(owner_user)):
    return {"repo": selfupdate.self_repo(), "items": selfupdate.list_updates()}


@app.get("/api/admin/updates/{uid}/patch")
async def update_patch(uid: int, a=Depends(owner_user)):
    try:
        return Response(selfupdate.get_patch(uid), media_type="text/plain; charset=utf-8")
    except RuntimeError as e:
        raise HTTPException(404, str(e))


@app.post("/api/admin/updates/{uid}/apply")
async def update_apply(uid: int, a=Depends(owner_user)):
    owner = db.q1("SELECT id,username,github_token,github_repos FROM users WHERE id=?", (a["id"],)) or a
    try:
        await asyncio.to_thread(selfupdate.apply, uid, owner)
    except RuntimeError as e:
        raise HTTPException(400, str(e))
    return {"ok": True}


@app.post("/api/admin/updates/{uid}/reject")
async def update_reject(uid: int, a=Depends(owner_user)):
    try:
        selfupdate.reject(uid)
    except RuntimeError as e:
        raise HTTPException(400, str(e))
    return {"ok": True}


@app.get("/api/admin/training")
async def training_stats(a=Depends(owner_user)):
    st = db.rating_stats()
    sft, sk = _dataset("sft", 4)
    dpo, _ = _dataset("dpo", 1)
    st.update({"sft": len(sft), "dpo": len(dpo), "skipped": sk, "goal": 500})
    return st


@app.get("/api/admin/training/export")
async def training_export(kind: str = "sft", min_rating: int = 4, a=Depends(owner_user)):
    if kind not in ("sft", "dpo"):
        raise HTTPException(400, "kind: sft или dpo")
    rows, _ = _dataset(kind, max(1, min(4, min_rating)))
    body = "\n".join(json.dumps(r, ensure_ascii=False) for r in rows) + ("\n" if rows else "")
    name = f"ai-studio-{kind}-{time.strftime('%Y%m%d')}.jsonl"
    return Response(body, media_type="application/jsonl; charset=utf-8",
                    headers={"Content-Disposition": f'attachment; filename="{name}"'})


class ApprovalIn(BaseModel):
    call_id: str
    approve: bool
    always: bool = False


@app.post("/api/messages/{mid}/approval")
async def approval(mid: int, data: ApprovalIn, u=Depends(current_user)):
    m = _own_message(mid, u)
    if m["status"] != "awaiting":
        raise HTTPException(409, "Это действие уже не ждёт решения")
    pending = (m["job"] or {}).get("pending") or []
    if not pending or pending[0]["id"] != data.call_id:
        raise HTTPException(409, "Запрос устарел, обнови страницу")
    start = {"type": "start", "user": None, "assistant": _public_message(m)}
    return _agent_stream(mid, u, [start], {"call_id": data.call_id, "approve": data.approve, "always": data.always})


# ---------------- admin ----------------

class UserIn(BaseModel):
    username: str
    password: str
    is_admin: bool = False
    can_exec: bool = False


class PasswordIn(BaseModel):
    password: str


class UserPatch(BaseModel):
    can_exec: bool | None = None
    is_admin: bool | None = None
    view_chats: bool | None = None


@app.get("/api/admin/users")
async def admin_users(a=Depends(admin_user)):
    oid = db.owner_id()
    own = is_owner(a)
    out = []
    for u in db.list_users():
        d = dict(u, is_owner=u["id"] == oid)
        if own:
            d["view_chats"] = bool(d.get("view_chats"))
        else:
            d.pop("view_chats", None)
        out.append(d)
    return out


@app.post("/api/admin/users")
async def admin_create_user(data: UserIn, a=Depends(admin_user)):
    if data.is_admin and not is_owner(a):
        raise HTTPException(403, "Админов назначает только главный администратор")
    try:
        uid = db.create_user(data.username, data.password, data.is_admin)
    except ValueError as e:
        raise HTTPException(400, str(e))
    if data.can_exec:
        db.set_user_flag(uid, "can_exec", 1)
    return _public_user(db.get_user(uid))


@app.patch("/api/admin/users/{uid}")
async def admin_patch_user(uid: int, data: UserPatch, a=Depends(admin_user)):
    if not db.get_user(uid):
        raise HTTPException(404, "Нет пользователя")
    if data.can_exec is not None:
        db.set_user_flag(uid, "can_exec", 1 if data.can_exec else 0)
    if data.is_admin is not None:
        if not is_owner(a):
            raise HTTPException(403, "Админов назначает только главный администратор")
        if uid == db.owner_id():
            raise HTTPException(400, "Главного администратора понизить нельзя")
        db.set_user_flag(uid, "is_admin", 1 if data.is_admin else 0)
    if data.view_chats is not None:
        if not is_owner(a) or uid == db.owner_id():
            raise HTTPException(404, "Не найдено")
        db.set_user_flag(uid, "view_chats", 1 if data.view_chats else 0)
    return _public_user(db.get_user(uid))


def _guard_target(uid: int, a):
    t = db.get_user(uid)
    if not t:
        raise HTTPException(404, "Нет пользователя")
    if uid != a["id"] and not is_owner(a) and (t["is_admin"] or uid == db.owner_id()):
        raise HTTPException(403, "Другими админами управляет только главный администратор")
    return t


@app.post("/api/admin/users/{uid}/reset2fa")
async def admin_reset_2fa(uid: int, a=Depends(admin_user)):
    _guard_target(uid, a)
    db.set_user_flag(uid, "totp_enabled", 0)
    db.set_user_flag(uid, "totp_secret", "")
    return {"ok": True}


@app.get("/api/admin/users/{uid}/chats")
async def admin_user_chats(uid: int, a=Depends(chats_viewer)):
    if uid == db.owner_id() and not is_owner(a):
        raise HTTPException(404, "Не найдено")
    return db.list_chats_admin(uid)


@app.get("/api/admin/chats/{cid}/messages")
async def admin_chat_messages(cid: int, a=Depends(chats_viewer)):
    c = db.get_chat_any(cid)
    if not c or (c["user_id"] == db.owner_id() and not is_owner(a)):
        raise HTTPException(404, "Чат не найден")
    return {"chat": {"id": c["id"], "title": c["title"], "username": c["username"]}, "messages": [_public_message(m) for m in db.list_messages(cid)]}


def _zip_file_response(path: str, name: str):
    from urllib.parse import quote

    from starlette.background import BackgroundTask
    return FileResponse(path, media_type="application/zip", background=BackgroundTask(os.remove, path),
                        headers={"Content-Disposition": f"attachment; filename=\"chat.zip\"; filename*=UTF-8''{quote(name)}"})


def _zip_stream(chunks, name: str):
    from urllib.parse import quote
    return StreamingResponse(chunks, media_type="application/zip", headers={
        "Content-Disposition": f"attachment; filename=\"chats.zip\"; filename*=UTF-8''{quote(name)}", "Cache-Control": "no-store"})


@app.get("/api/chats/{chat_id}/export")
async def my_chat_export(chat_id: int, u=Depends(current_user)):
    """Свой чат целиком. Чужой по номеру не отдаётся: _own_chat вернёт 404."""
    from . import chat_export
    _own_chat(chat_id, u)
    return _zip_stream(*chat_export.stream_chat(db.get_chat_any(chat_id)))


@app.get("/api/me/chats/export")
async def my_chats_export(u=Depends(current_user)):
    from . import chat_export
    return _zip_stream(*chat_export.stream_user(u["id"]))


@app.get("/api/admin/chats/{cid}/export")
async def admin_chat_export(cid: int, a=Depends(owner_user)):
    from . import chat_export
    try:
        path, name = await asyncio.to_thread(chat_export.export_chat, cid)
    except ValueError as e:
        raise HTTPException(404, str(e))
    return _zip_file_response(path, name)


@app.get("/api/admin/users/{uid}/export")
async def admin_user_export(uid: int, a=Depends(owner_user)):
    from . import chat_export
    try:
        path, name = await asyncio.to_thread(chat_export.export_user, uid)
    except ValueError as e:
        raise HTTPException(404, str(e))
    return _zip_file_response(path, name)


# ---------- голос ----------

class SayIn(BaseModel):
    text: str
    voice: str = "butler"
    speed: float = 1.0


@app.get("/api/voice")
async def voice_status(u=Depends(current_user)):
    return voice.status()


@app.post("/api/voice/warm")
async def voice_warm(data: SayIn, u=Depends(current_user)):
    st = voice.status()
    if not (st["stt"] and st["tts"]):
        raise HTTPException(503, "Голос ещё не установлен")
    try:
        await voice.warm(data.voice)
    except Exception as e:  # noqa: BLE001
        log.warning("voice warm: %r", e)
        raise HTTPException(500, "Голосовой движок не запустился")
    return {"ok": True}


@app.post("/api/voice/stt")
async def voice_stt(request: Request, u=Depends(current_user)):
    """Тело запроса — WAV, 16 бит, один канал. Запись нигде не сохраняется."""
    if not voice.status()["stt"]:
        raise HTTPException(503, "Голос ещё не установлен")
    data = bytearray()
    async for chunk in request.stream():
        data += chunk
        if len(data) > voice.MAX_AUDIO:
            raise HTTPException(413, "Запись слишком длинная: до 10 минут")
    try:
        return {"text": await voice.recognize(bytes(data))}
    except Exception as e:  # noqa: BLE001
        log.warning("voice stt: %r", e)
        raise HTTPException(400, "Не удалось распознать запись")


@app.post("/api/voice/tts")
async def voice_tts(data: SayIn, u=Depends(current_user)):
    if not voice.status()["tts"]:
        raise HTTPException(503, "Голос ещё не установлен")
    speed, headers = max(0.6, min(1.8, data.speed)), {"Cache-Control": "no-store"}
    try:
        try:
            wav = await voice.synth(data.text[:voice.MAX_TEXT], data.voice, speed)
        except Exception as e:  # noqa: BLE001
            if not data.voice.startswith("own:"):
                raise
            log.warning("own voice failed, using spare: %r", e)
            headers["X-Voice-Spare"] = "1"  # свой голос не запустился (например, занята видеопамять) — разговор не обрываем
            wav = await voice.synth(data.text[:voice.MAX_TEXT], "butler", speed)
    except Exception as e:  # noqa: BLE001
        log.warning("voice tts: %r", e)
        raise HTTPException(500, "Не удалось озвучить")
    return Response(wav, media_type="audio/wav", headers=headers) if wav else Response(status_code=204)


@app.post("/api/voice/own")
async def voice_own_add(file: UploadFile = File(...), name: str = Form(""), consent: str = Form(""), a=Depends(owner_user)):
    if consent != "1":
        raise HTTPException(400, "Подтверди, что это твой голос или человек согласен")
    if not voice.status()["hd"]:
        raise HTTPException(503, "Сначала установи живой голос")
    data = await file.read(25 * 1024 * 1024 + 1)
    if len(data) > 25 * 1024 * 1024:
        raise HTTPException(413, "Файл больше 25 МБ")
    try:
        p = await voice.voice_hd.add(name, data, voice.recognize)
    except (RuntimeError, ValueError) as e:
        raise HTTPException(400, str(e))
    return {"id": "own:" + p["id"], "text": p["text"]}


@app.delete("/api/voice/own/{vid}")
async def voice_own_del(vid: str, a=Depends(owner_user)):
    try:
        voice.voice_hd.remove("own:" + vid)
    except RuntimeError as e:
        raise HTTPException(404, str(e))
    return {"ok": True}


@app.get("/api/admin/cloud")
async def admin_cloud(a=Depends(owner_user)):
    return cloud.status()


@app.post("/api/admin/cloud/sync")
async def admin_cloud_sync(a=Depends(owner_user)):
    if not cloud.status()["enabled"]:
        raise HTTPException(400, "Облако не подключено: добавь MONGO_URI в config.env")
    try:
        res = await asyncio.to_thread(cloud.sync_once)
    except Exception as e:  # noqa: BLE001
        raise HTTPException(502, f"Не удалось: {type(e).__name__}: {str(e)[:300]}")
    return {"result": res, "status": cloud.status()}


@app.get("/api/admin/cloud/key")
async def admin_cloud_key(a=Depends(owner_user)):
    return {"key": cloud.key()}


class ConfirmIn(BaseModel):
    password: str


@app.post("/api/admin/cloud/{action}")
async def admin_cloud_action(action: str, data: ConfirmIn, a=Depends(owner_user)):
    if action not in ("restore", "takeover"):
        raise HTTPException(404, "Нет такого действия")
    if not db.check_user_password(a["id"], data.password):
        raise HTTPException(400, "Пароль неверный")
    try:
        if action == "restore":
            return {"restored": await asyncio.to_thread(cloud.restore)}
        await asyncio.to_thread(cloud.take_over)
        return {"ok": True}
    except Exception as e:  # noqa: BLE001
        raise HTTPException(400, str(e)[:500])


class ProfileIn(BaseModel):
    profile: str
    force: bool = False


@app.get("/api/admin/gpu-profile")
async def admin_gpu_profile(a=Depends(owner_user)):
    return gpu.status()


@app.post("/api/admin/gpu-profile")
async def admin_set_gpu_profile(data: ProfileIn, a=Depends(owner_user)):
    busy = len(agent.running_ids()) + sched.media.stats()["running"] + sched.media.stats()["waiting"]
    if busy and not data.force:
        raise HTTPException(409, f"Сейчас в работе задач: {busy}. Текстовые ответы оборвутся при переключении.")
    if data.profile == "text" and (sched.media.running or sched.media.waiting):
        raise HTTPException(409, "Идёт генерация фото или видео. Дождись окончания, потом включай «Быстрый текст».")
    try:
        gpu.switch(data.profile)
    except (ValueError, RuntimeError) as e:
        raise HTTPException(400, str(e))
    return gpu.status()


class CtxIn(BaseModel):
    ctx: int
    force: bool = False


REASONING_TEXT = {
    "twopass": "Многоуровневое (по умолчанию). 1) Архитектор отдельным скрытым проходом разбирает задачу: что нужно и зачем, подходы и их слабые места, "
               "что проверить, план по шагам, где легко ошибиться. 2) Ответ пишется с опорой на разбор; модель без своего мышления ещё и думает в <think>. "
               "3) В режиме агента Архитектор проверяет результат. Короткие реплики — без разбора. Дольше, но точнее всего.",
    "auto": "Своё мышление модели, если сервер его отдаёт; если нет — студия сама просит рассуждать в <think> (один проход). «Глубоко» — отдельный проход Архитектора.",
    "native": "Только встроенное мышление модели. Модель без него отвечает сразу.",
    "tags": "Всегда просить модель сначала подумать в <think>…</think>, потом ответить. Один запрос, рассуждение свёрнуто над ответом.",
    "off": "Без размышлений: быстрее всего, слабее на сложных задачах.",
}


async def _role_info(name: str) -> dict:
    rl = llm.role(name)
    ok = await llm.health(name)
    live = await llm.live_ctx(name) if ok else 0
    return dict(rl.public(), ok=ok, ctx=await llm.ctx_size(name) if ok else 0, live=live, cap=llm.ctx_cap(name),
                cap_options=[] if rl.managed else [v for v in llm.CTX_CAP_OPTIONS if not live or v <= live],
                native=llm.native_reasoning(name))


@app.get("/api/admin/models")
async def admin_models(a=Depends(owner_user)):
    names = ["architect", "agent"] if llm.SPLIT else ["architect"]
    return {"split": llm.SPLIT, "roles": [await _role_info(n) for n in names],
            "reasoning": {"mode": llm.reasoning_mode(), "modes": [{"id": k, "text": v} for k, v in REASONING_TEXT.items()]}}


@app.put("/api/admin/models/{name}/ctx")
async def admin_role_ctx(name: str, data: CtxIn, a=Depends(owner_user)):
    if name not in llm.ROLES:
        raise HTTPException(404, "Нет такой роли")
    if llm.role(name).managed:
        raise HTTPException(400, "Этой моделью студия управляет сама: размер меняется в блоке «Размер контекста» ниже, с перезапуском модели.")
    if data.ctx and data.ctx not in llm.CTX_CAP_OPTIONS:
        raise HTTPException(400, "Нет такого размера")
    live = await llm.live_ctx(name)
    if data.ctx and live and data.ctx > live:
        raise HTTPException(400, f"Сервер модели запущен с окном {live // 1024}k: больше не выбрать. Увеличь его в настройках сервера (docker-compose, Ollama) и перезапусти.")
    db.set_setting(f"ctx_cap_{llm.role(name).name}", str(data.ctx or 0))
    llm.reset_ctx_cache(llm.role(name).name)
    return await admin_models(a)


class ReasoningIn(BaseModel):
    mode: str


@app.put("/api/admin/reasoning")
async def admin_reasoning(data: ReasoningIn, a=Depends(owner_user)):
    if data.mode not in llm.REASONING_MODES:
        raise HTTPException(400, "Нет такого режима")
    db.set_setting("reasoning_mode", data.mode)
    llm.reset_reasoning_state()  # автоопределение начинается заново
    return await admin_models(a)


@app.get("/api/admin/context")
async def admin_context(a=Depends(owner_user)):
    return await gpu.ctx_info()


@app.post("/api/admin/context")
async def admin_set_context(data: CtxIn, a=Depends(owner_user)):
    busy = len(agent.running_ids()) + sched.media.stats()["running"]
    if busy and not data.force:
        raise HTTPException(409, f"Сейчас в работе задач: {busy}. Ответы оборвутся при перезапуске модели.")
    try:
        gpu.switch_ctx(data.ctx, await gpu.effective_ctx())
    except (ValueError, RuntimeError) as e:
        raise HTTPException(400, str(e))
    return await gpu.ctx_info()


class PingIn(BaseModel):
    visible: bool = True


@app.post("/api/ping")
async def ping(data: PingIn, u=Depends(current_user)):
    _touch(u["id"], data.visible)
    return {"ok": True}


@app.get("/api/admin/presence")
async def presence(a=Depends(owner_user)):
    now = time.time()
    busy = {r["user_id"]: r["n"] for r in db.q(
        "SELECT c.user_id, COUNT(*) n FROM messages m JOIN chats c ON c.id=m.chat_id "
        "WHERE m.role='assistant' AND m.status='running' GROUP BY c.user_id")}
    out = []
    for r in db.q("SELECT id,username,is_admin,last_seen FROM users ORDER BY id"):
        p = _presence.get(r["id"]) or {}
        seen = max(p.get("seen", 0), r["last_seen"] or 0)
        online = now - p.get("seen", 0) < ONLINE_SEC
        out.append({"id": r["id"], "username": r["username"], "is_admin": bool(r["is_admin"]), "online": online,
                    "active": online and now - p.get("visible", 0) < ONLINE_SEC, "last_seen": seen,
                    "busy": busy.get(r["id"], 0), "me": r["id"] == a["id"]})
    # онлайн сначала, потом по времени последнего входа
    out.sort(key=lambda x: (not x["online"], -x["last_seen"]))
    return out


@app.get("/api/admin/monitor")
async def admin_monitor(lite: int = 0, a=Depends(owner_user)):
    return await diag.monitor(bool(lite))


@app.post("/api/admin/diagnostics")
async def admin_diagnostics(a=Depends(owner_user)):
    res = await diag.run()
    try:
        with open(os.path.join(diag.LOG_DIR, "diag-last.txt"), "w", encoding="utf-8") as f:
            f.write(res["report"])
    except OSError:
        pass
    return res


@app.post("/api/admin/users/{uid}/password")
async def admin_set_password(uid: int, data: PasswordIn, a=Depends(admin_user)):
    _guard_target(uid, a)
    try:
        db.set_password(uid, data.password)
    except ValueError as e:
        raise HTTPException(400, str(e))
    return {"ok": True}


@app.delete("/api/admin/users/{uid}")
async def admin_delete_user(uid: int, a=Depends(admin_user)):
    if uid == a["id"]:
        raise HTTPException(400, "Нельзя удалить самого себя")
    if uid == db.owner_id():
        raise HTTPException(400, "Главного администратора удалить нельзя")
    _guard_target(uid, a)
    db.delete_user(uid)
    shutil.rmtree(os.path.join(tools.AGENT_SPACE, f"u{uid}"), ignore_errors=True)
    return {"ok": True}


@app.get("/api/admin/settings")
async def admin_settings(a=Depends(admin_user)):
    s = tools.all_settings()
    s["memory_limit"] = tools.MEMORY_LIMIT
    s["sandbox_ready"] = tools.sandbox_ready()
    s["default_system_prompt"] = llm.DEFAULT_SYSTEM
    from . import browser
    s["browser_engine"] = browser.engine_name()
    return s


@app.put("/api/admin/settings")
async def admin_save_settings(data: dict, a=Depends(admin_user)):
    for k in tools.SETTING_DEFAULTS:
        if k in data:
            v = str(data[k] or "").strip()
            if k == "shared_memory":
                if not is_owner(a):
                    raise HTTPException(403, "Общую память меняет только главный администратор")
                v = v[: tools.MEMORY_LIMIT]
            if k == "face_mask":
                if not is_owner(a):
                    raise HTTPException(403, "Маску выбирает только главный администратор")
                if v not in ("particles", "neon"):
                    raise HTTPException(400, "Маска: particles или neon")
            if k == "proxy_url" and v and not re.match(r"^(https?|socks5h?|socks4)://", v):
                raise HTTPException(400, "Прокси в формате http://логин:пароль@хост:порт или socks5://хост:порт")
            db.set_setting(k, v[:8000])
    return await admin_settings(a)


@app.post("/api/admin/settings/test")
async def admin_test_settings(a=Depends(admin_user)):
    return await tools.test_internet()


@app.get("/api/admin/workflows")
async def admin_workflows(a=Depends(admin_user)):
    res = []
    for slot, label in comfy.SLOTS.items():
        wf = comfy.load_slot(slot)
        item = {"slot": slot, "label": label, "present": wf is not None}
        if wf is not None:
            try:
                item["bindings"] = comfy.describe_bindings(wf)
            except Exception as e:  # noqa: BLE001
                item["error"] = str(e)
        res.append(item)
    return res


@app.post("/api/admin/workflows/{slot}")
async def admin_upload_workflow(slot: str, file: UploadFile = File(...), a=Depends(admin_user)):
    if slot not in comfy.SLOTS:
        raise HTTPException(404, "Нет такого слота")
    raw = await file.read(5 * 1024 * 1024)
    try:
        wf = json.loads(raw)
    except Exception:
        raise HTTPException(400, "Это не JSON")
    err = comfy.validate_api_workflow(wf)
    if err:
        raise HTTPException(400, err)
    b = comfy.describe_bindings(wf)
    if not b["prompt"]:
        raise HTTPException(400, "Не нашёл узел промта. В ComfyUI назови узел с текстом промта «Prompt» и экспортируй заново.")
    need = comfy.SLOT_IMAGES.get(slot, 0)
    if need and not b["images"]:
        raise HTTPException(400, "В этом воркфлоу нет узла Load Image, а слот требует фото")
    if need > 1 and len(comfy.find_image_nodes(wf)) < need:
        raise HTTPException(400, f"Слот рассчитан на {need} фото, а узлов Load Image в воркфлоу {len(comfy.find_image_nodes(wf))}. Нужен шаблон с {need} входами для кадров.")
    with open(comfy.slot_path(slot), "w", encoding="utf-8") as f:
        json.dump(wf, f, ensure_ascii=False)
    return {"slot": slot, "bindings": b}


@app.delete("/api/admin/workflows/{slot}")
async def admin_delete_workflow(slot: str, a=Depends(admin_user)):
    if slot not in comfy.SLOTS:
        raise HTTPException(404, "Нет такого слота")
    try:
        os.remove(comfy.slot_path(slot))
    except OSError:
        pass
    return {"ok": True}


# ---------------- pages ----------------

@app.get("/sw.js")
async def service_worker():
    # из корня сайта, чтобы уведомления работали для всех страниц
    with open(os.path.join(STATIC_DIR, "sw.js"), encoding="utf-8") as f:
        return Response(f.read(), media_type="application/javascript", headers={"Cache-Control": "no-cache", "Service-Worker-Allowed": "/"})


@app.get("/")
async def index():
    with open(os.path.join(STATIC_DIR, "index.html"), encoding="utf-8") as f:
        html = f.read().replace("__V__", ASSET_VERSION)
    return Response(html, media_type="text/html", headers={"Cache-Control": "no-cache"})


@app.exception_handler(HTTPException)
async def http_exc(request: Request, exc: HTTPException):
    return JSONResponse({"detail": exc.detail}, status_code=exc.status_code)
