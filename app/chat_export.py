"""Выгрузка чата целиком одним ZIP: переписка в Markdown, прикреплённые и выданные файлы, рабочая папка чата."""
import json
import logging
import os
import queue
import re
import tempfile
import threading
import time
import zipfile

from . import db, paste, tools

log = logging.getLogger("aistudio.export")

SKIP_DIRS = {"node_modules", "__pycache__", ".venv", "venv", ".git", ".mypy_cache", ".pytest_cache", ".ruff_cache"}
WS_MAX = 2 * 1024 * 1024 * 1024  # рабочую папку больше 2 ГБ целиком не кладём


def safe_name(name: str, default: str = "chat") -> str:
    name = re.sub(r"[^\w.\- ]+", "_", (name or "").strip(), flags=re.U).strip(" ._") or default
    return name[:80]


def _ts(t) -> str:
    return time.strftime("%Y-%m-%d %H:%M", time.localtime(t or 0))


def _args_line(args) -> str:
    if not isinstance(args, dict):
        return ""
    keys = ("path", "command", "cmd", "action", "url", "query", "target", "name", "paths")
    bits = [f"{k}: {str(args[k])[:200]}" for k in keys if args.get(k)]
    if not bits:
        bits = [f"{k}: {str(v)[:120]}" for k, v in list(args.items())[:3] if k not in ("preview", "content", "bytes")]
    return "; ".join(bits).replace("\n", " ")


def _plain(text: str) -> str:
    """Переписка для чтения вне студии: цветные метки [[green:…]] и ==маркер== убираем, рамка остаётся цитатой. Код не трогаем."""
    text = re.sub(r"^(`{3,})(?:doc|document|документ)\b[ \t]*([^\n]*)\n(.*?)\n\1[ \t]*$", r"**\2**\n\n\3", text or "", flags=re.S | re.M | re.I)
    text = re.sub(r"^(`{3,})(?:ask|вопрос|question)[ \t]*\n(.*?)\n\1[ \t]*$", lambda m: "**Вопрос:** " + m.group(2).strip(), text or "", flags=re.S | re.M | re.I)
    out = re.split(r"(```.*?(?:```|$)|`[^`\n]*`)", text or "", flags=re.S)
    for i in range(0, len(out), 2):
        s = re.sub(r"\[\[[a-zа-яё]+:([^\n]+?)\]\]", r"\1", out[i], flags=re.I)
        s = re.sub(r"==(?![\s=])([^\n=]*[^\s=])==(?=$|[\s.,;:!?)»\"*])", r"\1", s, flags=re.M)
        out[i] = re.sub(r"^(\s*>\s*)\[!(\w+)\]", lambda m: f"{m[1]}**{m[2].capitalize()}**", s, flags=re.M)
    return "".join(out)


def _fence(text: str) -> str:
    n = max([3] + [len(m) + 1 for m in re.findall(r"`{3,}", text or "")])
    return "`" * n


def _add(z: zipfile.ZipFile, path: str, name: str) -> bool:
    try:
        z.write(path, name)
        return True
    except OSError:  # файл удалили или нет доступа — остальное всё равно выгружаем
        return False


def _write_chat(z: zipfile.ZipFile, chat: dict, prefix: str = "", seen: dict | None = None) -> dict:
    """Пишет в архив один чат. Возвращает счётчики. seen — уже записанные рабочие папки: общая папка проекта попадает в архив один раз."""
    user = db.get_user(chat["user_id"]) or {"username": "?"}
    msgs = db.list_messages(chat["id"])
    used = set()
    stats = {"messages": len(msgs), "files": 0, "workspace": 0}

    def put_file(fid):
        f = db.get_file(fid)
        if not f or not os.path.isfile(f["path"]):
            return None, (f["name"] if f else fid)
        base = safe_name(f["name"] or os.path.basename(f["path"]), "file")
        name, i = base, 1
        while name in used:
            stem, ext = os.path.splitext(base)
            i += 1
            name = f"{stem}_{i}{ext}"
        used.add(name)
        if not _add(z, f["path"], f"{prefix}files/{name}"):
            return None, name
        stats["files"] += 1
        return f"files/{name}", name

    out = [f"# {chat['title']}", "",
           f"- Пользователь: {user['username']}",
           f"- Создан: {_ts(chat['created'])}",
           f"- Последнее сообщение: {_ts(chat['updated'])}",
           f"- Сообщений: {len(msgs)}"]
    if chat.get("project_id"):
        p = db.get_project(chat["project_id"])
        if p:
            out.append(f"- Проект: {p['name']}")
    if chat.get("repo"):
        out.append(f"- Репозиторий: {chat['repo']}")
    out += ["", "---", ""]

    for m in msgs:
        who = user["username"] if m["role"] == "user" else "ИИ"
        mode = m.get("mode") or ""
        out.append(f"## {who} · {_ts(m['created'])}" + (f" · {mode}" if mode and mode != "text" else ""))
        out.append("")
        links = []
        for fid in (m.get("attachments") or []):
            rel, name = put_file(fid)
            links.append(f"- Прикреплено: [{name}]({rel})" if rel else f"- Прикреплено: {name} (файл не найден)")
        if m["role"] == "user":
            if m.get("content"):
                out.append(paste.plain(m["content"]))
                out.append("")
        else:
            parts = m.get("parts") or []
            text_done = False
            for p in parts:
                t = p.get("type")
                if t == "reasoning" and (p.get("text") or "").strip():
                    out += ["<details><summary>Размышления</summary>", "", p["text"].strip(), "", "</details>", ""]
                elif t == "tool":
                    line = f"> Инструмент `{p.get('name')}`"
                    a = _args_line(p.get("args"))
                    if a:
                        line += f" — {a}"
                    if p.get("status") == "error" and p.get("error"):
                        line += f" — ошибка: {str(p['error'])[:300]}"
                    out += [line, ""]
                elif t == "user_note" and p.get("text"):
                    out += [f"> Сообщение пользователя по ходу работы: {p['text']}", ""]
                elif t == "text" and (p.get("text") or "").strip():
                    out += [_plain(p["text"].strip()), ""]
                    text_done = True
            if not text_done and (m.get("content") or "").strip():
                out += [_plain(m["content"].strip()), ""]
            if m.get("reasoning") and not any(p.get("type") == "reasoning" and p.get("text") for p in parts):
                out += ["<details><summary>Размышления</summary>", "", m["reasoning"].strip(), "", "</details>", ""]
        for fid in (m.get("outputs") or []):
            rel, name = put_file(fid)
            links.append(f"- Файл от ИИ: [{name}]({rel})" if rel else f"- Файл от ИИ: {name} (файл не найден)")
        if links:
            out += links + [""]
        if m.get("error"):
            out += [f"> Ошибка: {m['error']}", ""]
        out += ["---", ""]

    # рабочая папка чата (у чата в проекте — общая папка проекта)
    try:
        ws = os.path.realpath(tools.chat_ws(chat))
    except Exception:  # noqa: BLE001
        ws = ""
    total = 0
    if ws and seen is not None and ws in seen:
        out.append(f"Рабочая папка общая с другим чатом проекта, лежит в архиве здесь: `{seen[ws]}workspace/`.")
    elif ws and os.path.isdir(ws):
        if seen is not None:
            seen[ws] = prefix
        for cur, dirs, files in os.walk(ws):
            dirs[:] = [d for d in dirs if d not in SKIP_DIRS]
            for f in files:
                p = os.path.join(cur, f)
                if os.path.islink(p) or not os.path.isfile(p):
                    continue
                total += os.path.getsize(p)
                if total > WS_MAX:
                    out.append("Рабочая папка больше 2 ГБ — выгружена не полностью.")
                    break
                stats["workspace"] += _add(z, p, f"{prefix}workspace/{os.path.relpath(p, ws)}")
            if total > WS_MAX:
                break
    if stats["workspace"]:
        out.append(f"Рабочая папка чата{' (общая папка проекта)' if chat.get('project_id') else ''}: `workspace/`, файлов: {stats['workspace']}.")

    z.writestr(f"{prefix}chat.md", "\n".join(out).rstrip() + "\n")
    z.writestr(f"{prefix}chat.json", json.dumps({
        "chat": {k: chat.get(k) for k in ("id", "title", "created", "updated", "project_id", "repo")},
        "user": user["username"],
        "messages": [{k: m.get(k) for k in ("id", "role", "mode", "content", "reasoning", "parts", "status", "error", "created")} for m in msgs],
    }, ensure_ascii=False, indent=1, default=str))
    return stats


def export_chat(chat_id: int) -> tuple[str, str]:
    chat = db.get_chat_any(chat_id)
    if not chat:
        raise ValueError("Чат не найден")
    fd, path = tempfile.mkstemp(suffix=".zip")
    os.close(fd)
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED, allowZip64=True) as z:
        _write_chat(z, dict(chat))
    return path, f"{safe_name(chat['username'], 'user')} - {safe_name(chat['title'])}.zip"


def _write_user(z: zipfile.ZipFile, user_id: int):
    names, seen = set(), {}
    for c in db.list_chats_admin(user_id):
        chat = db.get_chat_any(c["id"])
        if not chat:
            continue
        base = f"{time.strftime('%Y-%m-%d', time.localtime(chat['created']))} {safe_name(chat['title'])}"
        name, i = base, 1
        while name in names:
            i += 1
            name = f"{base} ({i})"
        names.add(name)
        _write_chat(z, dict(chat), prefix=f"{name}/", seen=seen)


def export_user(user_id: int) -> tuple[str, str]:
    user = db.get_user(user_id)
    if not user:
        raise ValueError("Нет пользователя")
    fd, path = tempfile.mkstemp(suffix=".zip")
    os.close(fd)
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED, allowZip64=True, strict_timestamps=False) as z:
        _write_user(z, user_id)
    return path, f"{safe_name(user['username'], 'user')} - все чаты.zip"


# ---------- свои чаты: архив отдаётся потоком. Скачивание начинается сразу, туннель не рвёт долгую сборку, место на диске не нужно

class _Pipe:
    """Файл только на запись: куски архива уходят в очередь, откуда их забирает ответ сервера."""

    def __init__(self):
        self.q: queue.Queue = queue.Queue(maxsize=64)
        self.closed_by_client = False
        self.buf = bytearray()

    def write(self, data) -> int:
        self.buf += data
        if len(self.buf) >= 256 * 1024:
            self.flush_out()
        return len(data)

    def flush_out(self):
        if self.buf:
            self._put(bytes(self.buf))
            self.buf = bytearray()

    def _put(self, item):
        for _ in range(600):  # клиент не читает 10 минут — бросаем
            if self.closed_by_client:
                break
            try:
                return self.q.put(item, timeout=1)
            except queue.Full:
                continue
        raise BrokenPipeError("скачивание прервано")

    def flush(self):
        pass


def _stream(write):
    pipe = _Pipe()

    def work():
        try:
            with zipfile.ZipFile(pipe, "w", zipfile.ZIP_DEFLATED, allowZip64=True, strict_timestamps=False) as z:
                write(z)
            pipe.flush_out()
            pipe._put(None)
        except BrokenPipeError:
            pass
        except Exception as e:  # noqa: BLE001
            log.warning("chat export failed: %r", e)
            try:
                pipe._put(e)
            except BrokenPipeError:
                pass

    def chunks():
        threading.Thread(target=work, daemon=True, name="chat-export").start()
        try:
            while True:
                item = pipe.q.get()
                if item is None:
                    return
                if isinstance(item, Exception):
                    raise item  # обрываем скачивание, чтобы битый архив не выглядел целым
                yield item
        finally:
            pipe.closed_by_client = True

    return chunks()


def stream_chat(chat: dict):
    return _stream(lambda z: _write_chat(z, dict(chat))), f"{safe_name(chat['title'])}.zip"


def stream_user(user_id: int):
    return _stream(lambda z: _write_user(z, user_id)), f"Мои чаты {time.strftime('%Y-%m-%d')}.zip"
