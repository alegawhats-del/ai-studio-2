"""Автоответ на вопрос модели: если пользователь не ответил за заданное время (например, дал задачу на ночь),
студия сама отвечает рекомендованным вариантом — первым в карточке — и работа идёт дальше."""
import asyncio
import logging
import re
import time

from . import db

log = logging.getLogger("uvicorn.error")
DEFAULT_MIN = 10
CHOICES = (0, 2, 5, 10, 15, 30, 60)
BLOCK = re.compile(r"^[ \t]*(`{3,})(?:ask|вопрос|question)[ \t]*\n(.*?)(?:\n[ \t]*\1[ \t]*$|\Z)", re.M | re.I | re.S)
OWN = re.compile(r"^(?:сво[йеёя]|друго[ейё]|ино[ейё]|other|custom)(?:$|[\s.,:(…])", re.I)

db.ex("""
CREATE TABLE IF NOT EXISTS auto_answers(
  amid INTEGER PRIMARY KEY,
  chat_id INTEGER NOT NULL,
  user_id INTEGER NOT NULL,
  due REAL NOT NULL,
  text TEXT NOT NULL
)""")


def minutes(user_id: int) -> int:
    v = db.get_setting(f"auto_answer:{user_id}", "")
    try:
        return max(0, min(240, int(v))) if v != "" else DEFAULT_MIN
    except ValueError:
        return DEFAULT_MIN


def set_minutes(user_id: int, value: int):
    db.set_setting(f"auto_answer:{user_id}", str(max(0, min(240, int(value)))))


def picks(text: str) -> list:
    """[(вопрос, рекомендованный ответ)] по карточкам в ответе. Рекомендованный — первый вариант; без вариантов — пусто."""
    out = []
    for m in BLOCK.finditer(text or ""):
        q, opts = [], []
        for raw in m.group(2).split("\n"):
            line = raw.strip()
            o = re.match(r"^(?:[-*•–—]|\d{1,2}[.)]|[a-zа-я]\))\s+(.+)$", line, re.I)
            clean = lambda s: re.sub(r"^\*\*(.+?)\*\*$", r"\1", s).strip()  # noqa: E731
            if o:
                opts.append(clean(o.group(1)))
            elif line and not opts:
                q.append(clean(re.sub(r"^(?:#+\s*|(?:вопрос|question)\s*:\s*)", "", line, flags=re.I)))
        opts = [o for o in opts if o and not OWN.match(o)]
        out.append((" ".join(q)[:300] or "Вопрос", opts[0][:300] if opts else ""))
    return out[:6]


def answer_text(found: list, mins: int | None) -> str:
    head = (f"[Автоответ студии: пользователь не ответил за {mins} мин, приняты рекомендованные варианты]" if mins
            else "[Автоответ студии: пользователь не на связи, приняты рекомендованные варианты]")
    rows = [(f"{i}. " if len(found) > 1 else "") + f"{q} — {a or 'реши сам, выбери самый разумный и безопасный вариант'}" for i, (q, a) in enumerate(found, 1)]
    return head + "\n" + "\n".join(rows)


def schedule(amid: int, chat_id: int, user_id: int, text: str) -> dict | None:
    """Поставить автоответ на вопрос из ответа amid. Возвращает часть сообщения для показа таймера или None."""
    mins, found = minutes(user_id), picks(text)
    if not mins or not found:
        return None
    # три автоответа подряд, а модель всё спрашивает: дальше ждём человека, чтобы не крутиться по кругу всю ночь
    last = db.q("SELECT content FROM messages WHERE chat_id=? AND role='user' ORDER BY id DESC LIMIT 3", (chat_id,))
    if len(last) == 3 and all(m["content"].startswith("[Автоответ студии") for m in last):
        return None
    due = time.time() + mins * 60
    db.ex("INSERT OR REPLACE INTO auto_answers(amid, chat_id, user_id, due, text) VALUES(?,?,?,?,?)", (amid, chat_id, user_id, due, answer_text(found, mins)))
    return {"type": "auto_answer", "due": due, "minutes": mins, "picks": [a or "решу сам" for _, a in found]}


def cancel(amid: int, user_id: int) -> bool:
    row = db.q1("SELECT amid FROM auto_answers WHERE amid=? AND user_id=?", (amid, user_id))
    db.ex("DELETE FROM auto_answers WHERE amid=? AND user_id=?", (amid, user_id))
    m = db.get_message(amid)
    if m and any(p.get("type") == "auto_answer" for p in m["parts"] or []):
        db.update_message(amid, parts=[p for p in m["parts"] if p.get("type") != "auto_answer"])
    return bool(row)


async def loop(fire):
    """fire(row) отправляет автоответ в чат. Проверяем раз в 10 секунд; запись убираем до отправки, чтобы не ответить дважды."""
    while True:
        try:
            for row in db.q("SELECT * FROM auto_answers WHERE due<=?", (time.time(),)):
                db.ex("DELETE FROM auto_answers WHERE amid=?", (row["amid"],))
                try:
                    await fire(dict(row))
                except Exception as e:  # noqa: BLE001
                    log.warning("auto answer chat=%s: %r", row["chat_id"], e)
        except Exception as e:  # noqa: BLE001
            log.warning("auto answer loop: %r", e)
        await asyncio.sleep(10)
