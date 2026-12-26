"""Автопамять: после ответа модель сама откладывает важное в долгую память.

После каждого законченного ответа лёгкая модель (Агент) читает последний обмен и решает, есть ли там что-то,
что пригодится в других чатах: предпочтения пользователя, договорённости, решения по проекту, факты о его окружении.
Новое дописывается в личную память пользователя, а в проекте — в память проекта. Работает в фоне и ответ не задерживает.

Чего не сохраняет никогда: пароли, токены, ключи, номера карт и прочие секреты, а также разовые детали текущей задачи.
"""
import asyncio
import json
import logging
import re

import httpx

from . import db, llm, tools

log = logging.getLogger("aistudio.automem")

MIN_USER_CHARS = 25
MAX_PER_TURN = 3

ASK = """Ты решаешь, что из разговора стоит сохранить в долгую память ассистента, чтобы он помнил это в других чатах.

Сохраняй только устойчивое и полезное в будущем:
- предпочтения пользователя: как ему отвечать, стиль кода, инструменты, которыми он пользуется;
- факты о нём и его окружении: стек, серверы, сервисы, названия его проектов;
- принятые решения и договорённости (что выбрали и почему), ограничения и требования.
В память проекта (если есть проект) — решения и факты именно об этом проекте: устройство, стек, договорённости, что запрещено менять.

НЕ сохраняй:
- то, что уже есть в текущей памяти (даже другими словами);
- разовые детали текущей задачи, промежуточные шаги, содержимое файлов, код;
- свои догадки: только то, что пользователь сказал сам или с чем явно согласился;
- пароли, токены, ключи API, номера карт, приватные ключи и любые другие секреты.

Каждая запись — один факт, одно короткое предложение. Если сохранять нечего — пустые списки (так бывает чаще всего).
Ответь строго JSON без пояснений: {"personal": ["..."], "project": ["..."]}"""

SECRET_RE = re.compile(
    r"(sk-[A-Za-z0-9]{16,}|ghp_[A-Za-z0-9]{20,}|github_pat_\w{20,}|xox[bp]-[\w-]{10,}|AKIA[0-9A-Z]{16}|eyJ[\w-]{20,}\.[\w-]{10,}"
    r"|-----BEGIN|[A-Fa-f0-9]{32,}|[A-Za-z0-9+/]{40,}={0,2}|(?:парол|password|passwd|token|токен|secret|api[_ -]?key)\S*\s*[:=]\s*\S+"
    r"|\b(?:\d[ -]?){13,19}\b)",
    re.I,
)


def enabled() -> bool:
    return tools.cfg("auto_memory") != "0"


def _norm(s: str) -> str:
    return re.sub(r"[^\wа-яё]+", " ", (s or "").lower()).strip()


def _known(text: str, memory: str) -> bool:
    n = _norm(text)
    mem = _norm(memory)
    if not n or n in mem:
        return True
    words = [w for w in n.split() if len(w) > 3]
    # почти все значимые слова уже есть в одной строке памяти — считаем повтором
    for line in (memory or "").splitlines():
        ln = _norm(line)
        if words and sum(w in ln for w in words) >= max(2, int(len(words) * 0.8)):
            return True
    return False


async def _ask(user_text: str, reply: str, personal: str, project: str, has_project: bool) -> dict:
    rl = llm.role(llm.JOURNAL_ROLE)
    body = (
        f"=== ТЕКУЩАЯ ЛИЧНАЯ ПАМЯТЬ ===\n{personal or '(пусто)'}\n\n"
        + (f"=== ТЕКУЩАЯ ПАМЯТЬ ПРОЕКТА ===\n{project or '(пусто)'}\n\n" if has_project else "(чат не в проекте: список project оставь пустым)\n\n")
        + f"=== СООБЩЕНИЕ ПОЛЬЗОВАТЕЛЯ ===\n{user_text[:6000]}\n\n=== ОТВЕТ АССИСТЕНТА ===\n{reply[:6000]}"
    )
    payload = {
        "model": rl.model, "max_tokens": 600, "temperature": 0.1, "stream": False,
        "chat_template_kwargs": {"enable_thinking": False},
        **({"reasoning_effort": "none"} if rl.engine != "llama" else {}),
        "messages": [{"role": "system", "content": ASK}, {"role": "user", "content": body}],
    }
    async with httpx.AsyncClient(timeout=httpx.Timeout(connect=10, read=120, write=30, pool=10)) as c:
        r = await c.post(f"{rl.url}/v1/chat/completions", json=payload)
        r.raise_for_status()
        text = ((r.json().get("choices") or [{}])[0].get("message") or {}).get("content") or ""
    text = re.sub(r"<think>.*?</think>", "", text, flags=re.S)
    m = re.search(r"\{.*\}", text, flags=re.S)
    if not m:
        return {}
    try:
        data = json.loads(m.group(0))
    except ValueError:
        return {}
    return data if isinstance(data, dict) else {}


async def extract(amid: int, user: dict):
    """Фоновая задача после ответа. Сохранённое показывается под ответом строкой «Запомнил: …»."""
    try:
        if not enabled():
            return
        am = db.get_message(amid) or {}
        if am.get("status") != "done" or am.get("mode") != "text":
            return
        chat = db.q1("SELECT * FROM chats WHERE id=?", (am["chat_id"],)) or {}
        um = db.q1("SELECT * FROM messages WHERE chat_id=? AND role='user' AND id<? ORDER BY id DESC LIMIT 1", (am["chat_id"], amid)) or {}
        user_text = (um.get("content") or "").strip()
        if len(user_text) < MIN_USER_CHARS:
            return
        reply = "\n".join(p.get("text", "") for p in (am.get("parts") or []) if p.get("type") == "text") or (am.get("content") or "")
        full = db.get_user(user["id"]) or user
        personal = (full.get("instructions") or "").strip()
        pid = chat.get("project_id")
        project = ((db.get_project(pid) or {}).get("memory") or "").strip() if pid else ""
        data = await _ask(user_text, reply, personal, project, bool(pid))
        saved = []
        for scope in ("project", "personal"):
            items = data.get(scope) or []
            if scope == "project" and not pid:
                continue
            for text in items[:MAX_PER_TURN] if isinstance(items, list) else []:
                text = " ".join(str(text).split())[:300]
                if len(text) < 8 or SECRET_RE.search(text) or _known(text, project if scope == "project" else personal):
                    continue
                try:
                    tools.remember(full, text, scope, pid)
                except RuntimeError as e:  # память заполнена — молча пропускаем
                    log.info("automem skip: %s", e)
                    continue
                saved.append({"scope": scope, "text": text})
                if scope == "project":
                    project += "\n- " + text
                else:
                    personal += "\n- " + text
        if saved:
            am = db.get_message(amid) or {}
            parts = list(am.get("parts") or [])
            for s in saved:
                parts.append({"type": "tool", "id": f"mem{len(parts)}", "name": "remember", "args": s, "status": "done", "auto": True})
            db.update_message(amid, touch=False, parts=parts)
            log.info("automem chat=%s saved %d", am.get("chat_id"), len(saved))
    except Exception as e:  # noqa: BLE001
        log.warning("automem failed amid=%s: %r", amid, e)


def schedule(amid: int, user: dict):
    if enabled():
        asyncio.get_event_loop().create_task(extract(amid, user))
