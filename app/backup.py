"""Копия настроек и инструкций в GitHub (для главного администратора).

Хранится в отдельной ветке studio-backup того же приватного репозитория, где лежит код студии.
Ветка отдельная и без кода, поэтому не мешает обновлениям (update.sh берёт только main).

Что сохраняется: системный промт и общая память, личные инструкции сотрудников, инструкции и заметки проектов,
воркфлоу ComfyUI, подключения MCP (без ключей), режим видеокарты и несекретные строки config.env.
Что НЕ сохраняется никогда: пароли, ключи и токены (поиск, прокси с логином, GitHub, Hugging Face, база, облако),
двухфакторные коды, сами чаты и файлы.
"""
import datetime
import json
import os
import re
import shutil
import subprocess
import tempfile
import time

from . import comfy, db, gpu, selfupdate, tools

BRANCH = "studio-backup"
ROOT = selfupdate.ROOT
SECRET_SETTINGS = {"tavily_key", "brave_key", "proxy_url"}
SECRET_ENV = re.compile(r"TOKEN|KEY|PASS|SECRET|MONGO|URI|CLOUD|TUNNEL|CREDENTIAL|AUTH|PROXY|HF_|ADMIN_PASSWORD", re.I)
STATE_KEY = "_backup_state"
AUTO_KEY = "_backup_auto"


# ---------------- сбор и применение ----------------

def collect() -> dict:
    owner = db.owner_id()
    users = db.q("SELECT id,username,is_admin,can_exec,instructions,admin_rules FROM users ORDER BY id")
    by_id = {u["id"]: u["username"] for u in users}
    projects = db.q("SELECT user_id,name,instructions,notes FROM projects ORDER BY id")
    wfs = {}
    for slot in comfy.SLOTS:
        p = comfy.slot_path(slot)
        if os.path.exists(p):
            with open(p, encoding="utf-8") as f:
                wfs[slot] = json.load(f)
    mcp_rows = db.q("SELECT * FROM mcp_servers ORDER BY id") if db.q1("SELECT 1 FROM sqlite_master WHERE name='mcp_servers'") else []
    env = {}
    try:
        for line in open(os.path.join(ROOT, "config.env"), encoding="utf-8"):
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                k, v = line.split("=", 1)
                k = k.strip()
                if re.match(r"^[A-Z_][A-Z0-9_]*$", k) and not SECRET_ENV.search(k):
                    env[k] = v.strip()
    except OSError:
        pass
    return {
        "version": 1,
        "saved_at": datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%d %H:%M UTC"),
        "settings": {k: v for k, v in tools.all_settings().items() if k not in SECRET_SETTINGS},
        "users": [{"username": u["username"], "is_admin": bool(u["is_admin"]), "can_exec": bool(u["can_exec"]),
                   "owner": u["id"] == owner, "instructions": u["instructions"] or "", "admin_rules": u["admin_rules"] or ""} for u in users],
        "projects": [{"owner": by_id.get(p["user_id"], ""), "name": p["name"], "instructions": p["instructions"] or "",
                      "notes": p["notes"] or ""} for p in projects],
        "workflows": wfs,
        "mcp": [{"name": r["name"], "title": r["title"], "kind": r["kind"], "url": r["url"], "command": r["command"],
                 "access": r["access"], "ask": bool(r["ask"]), "enabled": bool(r["enabled"]),
                 # только имена заголовков и переменных, без значений: значения — это ключи
                 "header_names": [l.split(":", 1)[0].strip() for l in (r["headers"] or "").splitlines() if ":" in l],
                 "env_names": [l.split("=", 1)[0].strip() for l in (r["env"] or "").splitlines() if "=" in l]} for r in mcp_rows],
        "gpu_profile": gpu.current(),
        "config_env_public": env,
    }


def readme(d: dict) -> str:
    out = [f"# Копия настроек AI Studio\n\nСохранено: {d['saved_at']}. Пароли, ключи и токены здесь не хранятся.\n"]
    out.append("## Системный промт\n\n" + (d["settings"].get("system_prompt") or "_(стандартный)_") + "\n")
    out.append("## Общая память команды\n\n" + (d["settings"].get("shared_memory") or "_(пусто)_") + "\n")
    out.append("## Личные инструкции сотрудников\n")
    for u in d["users"]:
        out.append(f"### {u['username']}" + (" (главный админ)" if u["owner"] else " (админ)" if u["is_admin"] else "") + "\n\n" + (u["instructions"] or "_(нет)_") + "\n"
                   + (f"\n**Правила от главного админа:**\n\n{u['admin_rules']}\n" if u.get("admin_rules") else ""))
    out.append("## Проекты\n")
    for p in d["projects"]:
        out.append(f"### {p['name']} — {p['owner']}\n\n**Инструкции:**\n\n{p['instructions'] or '_(нет)_'}\n\n**Заметки:**\n\n{p['notes'] or '_(нет)_'}\n")
    out.append("## Воркфлоу\n\n" + ("\n".join(f"- {comfy.SLOTS.get(s, s)} — `workflows/{s}.json`" for s in d["workflows"]) or "_(нет)_") + "\n")
    out.append("## Подключения MCP\n\n" + ("\n".join(f"- {m['title']} (`{m['name']}`): {m['url'] or m['command']}"
                                                + (f" — ключи нужно вписать заново: {', '.join(m['header_names'] + m['env_names'])}" if m["header_names"] or m["env_names"] else "")
                                                for m in d["mcp"]) or "_(нет)_") + "\n")
    out.append(f"## Сервер\n\nРежим видеокарты: {d['gpu_profile']}\n\n```\n" + "\n".join(f"{k}={v}" for k, v in d["config_env_public"].items()) + "\n```\n")
    return "\n".join(out)


def apply(d: dict) -> dict:
    """Восстанавливает то, что можно восстановить без секретов. Пользователей не создаёт и пароли не трогает."""
    done = {"settings": 0, "users": 0, "projects": 0, "workflows": 0, "mcp": 0}
    for k, v in (d.get("settings") or {}).items():
        if k in tools.SETTING_DEFAULTS and k not in SECRET_SETTINGS:
            db.set_setting(k, str(v or "")[:20000])
            done["settings"] += 1
    names = {u["username"]: u["id"] for u in db.q("SELECT id,username FROM users")}
    for u in d.get("users") or []:
        uid = names.get(u.get("username"))
        if uid:
            db.ex("UPDATE users SET instructions=? WHERE id=?", ((u.get("instructions") or "")[:20000], uid))
            if "admin_rules" in u:
                db.ex("UPDATE users SET admin_rules=? WHERE id=?", ((u.get("admin_rules") or "")[:6000], uid))
            done["users"] += 1
    for p in d.get("projects") or []:
        uid = names.get(p.get("owner"))
        if not uid or not p.get("name"):
            continue
        row = db.q1("SELECT id FROM projects WHERE user_id=? AND name=?", (uid, p["name"]))
        pid = row["id"] if row else db.create_project(uid, p["name"])
        db.update_project(pid, instructions=p.get("instructions") or "", notes=p.get("notes") or "")
        done["projects"] += 1
    for slot, wf in (d.get("workflows") or {}).items():
        if slot in comfy.SLOTS and isinstance(wf, dict) and not comfy.validate_api_workflow(wf):
            os.makedirs(os.path.dirname(comfy.slot_path(slot)), exist_ok=True)
            with open(comfy.slot_path(slot), "w", encoding="utf-8") as f:
                json.dump(wf, f, ensure_ascii=False)
            done["workflows"] += 1
    if d.get("mcp"):
        from . import mcp
        for m in d["mcp"]:
            old = db.q1("SELECT * FROM mcp_servers WHERE name=?", (m.get("name"),))
            data = {k: m.get(k) for k in ("name", "title", "kind", "url", "command", "access", "ask", "enabled")}
            # ключей в копии нет: у существующего подключения оставляем прежние, у нового — пустые
            data["headers"] = "\n".join(f"{h}: ••••" for h in m.get("header_names") or []) if old else ""
            data["env"] = "\n".join(f"{e}=••••" for e in m.get("env_names") or []) if old else ""
            if not old and (m.get("header_names") or m.get("env_names")):
                data["enabled"] = False  # без ключей всё равно не подключится — включишь после того, как впишешь
            try:
                mcp.save_server(data, old["id"] if old else None)
                done["mcp"] += 1
            except ValueError:
                pass
    return done


# ---------------- git ----------------

def _remote(owner: dict) -> tuple[str, str]:
    repo = selfupdate.self_repo()
    if not repo:
        raise RuntimeError("Не знаю репозиторий студии: сервер установлен не через git clone. Задай APP_REPO в config.env.")
    test = os.environ.get("BACKUP_REMOTE", "").strip()  # только для тестов
    if test:
        return test, repo
    token = tools.gh_token_for(owner, repo, "write")
    if not token:
        raise RuntimeError(f"Нет токена GitHub. Настройки → GitHub: добавь токен и дай доступ «Чтение и запись» к {repo}.")
    return f"https://x-access-token:{token}@github.com/{repo}.git", repo


def _git(args, cwd, url=""):
    env = dict(os.environ, GIT_TERMINAL_PROMPT="0")
    r = subprocess.run(["git", "-c", "user.name=AI Studio", "-c", "user.email=ai-studio@users.noreply.github.com", *args],
                       cwd=cwd, capture_output=True, text=True, timeout=180, env=env)
    out = (r.stdout + r.stderr)
    if url:
        out = out.replace(url, "<репозиторий>")
    out = re.sub(r"x-access-token:[^@\s]+@", "", out)
    return r.returncode, out.strip()


def _checkout(url: str, tmp: str) -> bool:
    """Скачивает ветку копии. False — ветки ещё нет."""
    _git(["init", "-q"], tmp)
    _git(["remote", "add", "origin", url], tmp, url)
    code, out = _git(["ls-remote", "--heads", "origin", BRANCH], tmp, url)
    if code != 0:
        if "403" in out or "denied" in out.lower() or "authentication" in out.lower():
            raise RuntimeError("GitHub не пустил: у токена нет права записи в репозиторий (Contents: Read and write).")
        raise RuntimeError(f"Нет связи с GitHub: {out[-300:]}")
    if not out.strip():
        return False
    code, out = _git(["fetch", "-q", "--depth", "1", "origin", BRANCH], tmp, url)
    if code != 0:
        raise RuntimeError(f"Не удалось скачать копию: {out[-300:]}")
    _git(["checkout", "-q", "-B", BRANCH, "FETCH_HEAD"], tmp)
    return True


def save(owner: dict, reason: str = "вручную") -> dict:
    url, repo = _remote(owner)
    d = collect()
    tmp = tempfile.mkdtemp(prefix="studio-backup-")
    try:
        if not _checkout(url, tmp):
            _git(["checkout", "-q", "--orphan", BRANCH], tmp)
        for name in os.listdir(tmp):
            if name != ".git":
                p = os.path.join(tmp, name)
                shutil.rmtree(p) if os.path.isdir(p) else os.remove(p)
        body = {k: v for k, v in d.items() if k != "workflows"}
        with open(os.path.join(tmp, "studio-settings.json"), "w", encoding="utf-8") as f:
            json.dump(body, f, ensure_ascii=False, indent=2)
        with open(os.path.join(tmp, "README.md"), "w", encoding="utf-8") as f:
            f.write(readme(d))
        if d["workflows"]:
            os.makedirs(os.path.join(tmp, "workflows"))
            for slot, wf in d["workflows"].items():
                with open(os.path.join(tmp, "workflows", f"{slot}.json"), "w", encoding="utf-8") as f:
                    json.dump(wf, f, ensure_ascii=False, indent=1)
        _git(["add", "-A"], tmp)
        # сравниваем без даты сохранения: если по сути ничего не поменялось, коммит не нужен
        code, diff = _git(["diff", "--cached", "--stat", "--", ".", ":(exclude)studio-settings.json", ":(exclude)README.md"], tmp)
        code2, jdiff = _git(["diff", "--cached", "-U0", "--", "studio-settings.json"], tmp)
        changed_json = any(l.startswith(("+", "-")) and not l.startswith(("+++", "---")) and '"saved_at"' not in l for l in jdiff.splitlines())
        code3, has_head = _git(["rev-parse", "--verify", "-q", "HEAD"], tmp)
        if code3 == 0 and not diff and not changed_json:
            _set_state(ok=True, message="Изменений нет, копия на GitHub актуальна", repo=repo)
            return {"changed": False, "message": "Изменений нет, копия на GitHub актуальна"}
        code, out = _git(["commit", "-q", "-m", f"Копия настроек ({reason}) {d['saved_at']}"], tmp)
        if code != 0:
            raise RuntimeError(f"Не удалось записать копию: {out[-300:]}")
        code, out = _git(["push", "-q", "origin", f"HEAD:refs/heads/{BRANCH}"], tmp, url)
        if code != 0:
            raise RuntimeError(f"GitHub не принял копию: {out[-300:]}")
        _, sha = _git(["rev-parse", "--short", "HEAD"], tmp)
        msg = f"Сохранено в ветку {BRANCH}"
        _set_state(ok=True, message=msg, repo=repo, commit=sha)
        return {"changed": True, "message": msg, "commit": sha}
    except Exception as e:
        _set_state(ok=False, message=str(e)[:300], repo=repo)
        raise
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def load(owner: dict) -> dict:
    url, _repo = _remote(owner)
    tmp = tempfile.mkdtemp(prefix="studio-restore-")
    try:
        if not _checkout(url, tmp):
            raise RuntimeError("На GitHub ещё нет копии настроек. Сначала нажми «Сохранить сейчас».")
        with open(os.path.join(tmp, "studio-settings.json"), encoding="utf-8") as f:
            d = json.load(f)
        d["workflows"] = {}
        wdir = os.path.join(tmp, "workflows")
        if os.path.isdir(wdir):
            for name in os.listdir(wdir):
                if name.endswith(".json"):
                    with open(os.path.join(wdir, name), encoding="utf-8") as f:
                        d["workflows"][name[:-5]] = json.load(f)
        return d
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


# ---------------- состояние и автосохранение ----------------

def _set_state(**kw):
    st = state()
    st.update(kw, t=time.time())
    if kw.get("ok"):
        st["last_ok"] = time.time()
    db.set_setting(STATE_KEY, json.dumps(st, ensure_ascii=False))


def state() -> dict:
    try:
        st = json.loads(db.get_setting(STATE_KEY, "") or "{}")
    except Exception:
        st = {}
    st["auto"] = db.get_setting(AUTO_KEY, "1") == "1"
    st["branch"] = BRANCH
    st["repo"] = st.get("repo") or selfupdate.self_repo()
    return st


def set_auto(on: bool):
    db.set_setting(AUTO_KEY, "1" if on else "0")


async def auto_loop():
    """Раз в сутки сохраняет копию сама, если включено и у главного админа есть токен с записью."""
    import asyncio
    await asyncio.sleep(120)
    while True:
        try:
            st = state()
            if st["auto"] and time.time() - st.get("last_ok", 0) > 24 * 3600:
                owner = db.get_user(db.owner_id())
                if owner and selfupdate.self_repo():
                    try:
                        await asyncio.to_thread(save, owner, "автоматически")
                    except Exception:
                        pass  # ошибка уже записана в состояние, видна в Админке
        except Exception:
            pass
        await asyncio.sleep(3600)
