"""План задачи: метод работы, разбор плана Архитектора на шаги, «компас» для длинной работы и проверка незакрытых шагов.

Архитектор пишет план по девяти пунктам, студия сама достаёт из него шаги и кладёт в план чата. Дальше Агент отмечает шаги,
а студия время от времени возвращает ему в контекст цель, критерии и текущий план, чтобы он не терял нить."""
import json
import re

from . import db, tools

METHOD = (
    "Как работать над задачей (для задач из нескольких шагов; на простой вопрос просто ответь):\n"
    "1. Цель: пойми, зачем это нужно пользователю и какой результат он ждёт.\n"
    "2. Известное и неизвестное: мелочи решай сам и скажи, что выбрал. Спрашивай, только если от ответа зависит, не придётся ли всё переделывать.\n"
    "3. Что уже есть: сначала посмотри файлы, план, заметки и прошлые чаты. Если что-то сломано — найди причину в коде или логах, потом правь.\n"
    "4. Первая рабочая версия: что входит сейчас, что отложено.\n"
    "5. Устройство до кода: какие данные храним, из каких частей всё состоит и как они связаны.\n"
    "6. Где сломается: пустой ввод, повторное нажатие, сбой сети, перезапуск.\n"
    "7. Строй кусками: сначала один путь целиком от начала до конца, проверил — следующий.\n"
    "8. Проверь как пользователь: запусти, пройди весь путь, потом сделай намеренно неправильно.\n"
    "9. Отдай: что сделано, как запустить, что проверено и что НЕ проверено. Не говори «готово» о том, чего не проверял.\n"
    "План веди через update_plan: в начале передай items со всеми шагами, дальше отмечай по номеру — step и status. "
    "Перед шагом ставь doing, после проверки результата — done. Не заканчивай ответ, пока есть незакрытые шаги. "
    "Важные решения и устройство программы записывай через write_notes."
)

ARCHITECT_PLAN = (
    "[Задание Архитектору] Пока не отвечай пользователю и не вызывай инструменты. Составь рабочий план для Агента — модели-исполнителя, "
    "которая выполнит его инструментами в рабочей папке. Агент слабее тебя: план должен быть однозначным, решения принимай ты.\n"
    "Если задача простая (вопрос, короткий текст, одно действие) — напиши одну строку: «Простая задача: ответить напрямую».\n"
    "Иначе пиши сжато, ровно с этими заголовками:\n"
    "ПЛАН: НОВЫЙ — или ПЛАН: ПРОДОЛЖЕНИЕ, если пользователь продолжает задачу из текущего плана (сделанное не повторяй, в шагах только оставшееся).\n"
    "## Цель\nЗачем это пользователю и какой результат он ждёт, скрытые требования.\n"
    "## Решил сам\nЧто не сказано и что ты выбрал.\n"
    "## Вопрос\nТолько если без ответа всё придётся переделывать: один вопрос с вариантами. Тогда раздел «ШАГИ» не пиши. "
    "Обычно этого раздела нет. Если сказано, что пользователь не на связи, вопросов не задавай.\n"
    "## Сначала изучить\nКакие файлы, логи и прошлые чаты посмотреть. Если что-то сломано — как найти причину до правки.\n"
    "## Первая версия\nЧто входит сейчас и что отложено.\n"
    "## Устройство\nДанные, части программы и связи между ними.\n"
    "## Где сломается\nСлучаи, которые надо предусмотреть сразу, и чего не трогать.\n"
    "## Критерии готовности\nКак проверить, что всё работает: обычный путь и намеренно неправильный.\n"
    "## ШАГИ\nНумерованный список, 3–12 шагов по порядку, каждый одной строкой: что сделать, в каком файле и как проверить. "
    "Сначала один рабочий путь целиком, потом остальное. Предпоследний шаг — проверка как пользователь, последний — отдать результат."
)

MARK = {"todo": "[ ]", "doing": "[в работе]", "done": "[x]", "skipped": "[пропущен]"}
OPEN = ("todo", "doing")


def norm(s: str) -> str:
    return re.sub(r"[^\wа-яё]+", " ", (s or "").lower()).strip()


def sections(text: str) -> dict:
    """Разделы плана: заголовок в нижнем регистре -> текст."""
    out, cur = {}, ""
    for line in (text or "").splitlines():
        m = re.match(r"^\s*(?:#{1,4}\s*|\*\*\s*)([А-ЯЁA-Zа-яёa-z ]{3,40}?)\s*:?\s*(?:\*\*)?\s*:?\s*$", line) or re.match(r"^\s*(ШАГИ)\s*:?\s*$", line)
        if m:
            cur = m.group(1).strip().lower()
            out.setdefault(cur, "")
        elif cur:
            out[cur] += line + "\n"
    return {k: v.strip() for k, v in out.items()}


def parse(text: str) -> tuple[bool, list]:
    """(продолжение ли это, шаги). Пустой список — задача простая, есть вопрос к пользователю или шаги не разобрать."""
    sec = sections(text)
    if "?" in sec.get("вопрос", ""):
        return False, []
    body = sec.get("шаги", "")
    lines = re.findall(r"^\s*\d+[.)]\s+(.+)$", body, flags=re.M) or re.findall(r"^[-*•]\s+(.+)$", body, flags=re.M)
    steps = [re.sub(r"[*`]{1,3}", "", x).strip()[:300] for x in lines][:20]
    steps = [s for s in steps if s]
    return bool(re.search(r"ПЛАН\W{0,6}ПРОДОЛЖЕНИЕ", text or "", re.I)), steps if len(steps) > 1 else []


def merge(old: list, steps: list, cont: bool) -> list:
    """Новый план поверх старого. Продолжение сохраняет выполненное; при новой задаче незакрытые старые шаги не теряются, а идут следом."""
    have = {norm(s) for s in steps}
    new = [{"text": s, "status": "todo"} for s in steps]
    if cont:
        return ([x for x in old if x["status"] not in OPEN] + new)[-40:]
    return (new + [dict(x, status="todo") for x in old if x["status"] in OPEN and norm(x["text"]) not in have])[:40]


def lines(plan: list) -> str:
    return "\n".join(f"{i + 1}. {MARK.get(x['status'], '[ ]')} {x['text']}" for i, x in enumerate(plan))


def open_steps(plan: list, mine: list | None) -> list:
    """Незакрытые шаги текущей задачи: (номер, текст). mine — шаги этой задачи; если агент переписал список, берём все."""
    keys = {norm(s) for s in mine or []}
    ours = [(i + 1, x) for i, x in enumerate(plan) if norm(x["text"]) in keys]
    if not ours:
        ours = [(i + 1, x) for i, x in enumerate(plan)]
    return [(n, x["text"]) for n, x in ours if x["status"] in OPEN]


def mark(plan: list, step, status: str) -> list:
    """Отметить шаги по номерам: «3» или «1,2,3»."""
    nums = [int(n) for n in re.findall(r"\d+", str(step))]
    if status not in MARK:
        raise RuntimeError("status: todo, doing, done или skipped")
    if not nums or any(not 1 <= n <= len(plan) for n in nums):
        raise RuntimeError(f"Нет такого шага: в плане шаги 1–{len(plan)}" if plan else "Плана ещё нет: передай items со всеми шагами")
    return [dict(x, status=status) if i + 1 in nums else x for i, x in enumerate(plan)]


def result_text(plan: list, lost: list | None = None) -> str:
    done = sum(1 for x in plan if x["status"] == "done")
    nxt = next(((i + 1, x["text"]) for i, x in enumerate(plan) if x["status"] == "doing"), None) \
        or next(((i + 1, x["text"]) for i, x in enumerate(plan) if x["status"] == "todo"), None)
    return (f"План сохранён: {done} из {len(plan)} шагов выполнено."
            + (f" Сейчас шаг {nxt[0]}: {nxt[1]}" if nxt else " Все шаги закрыты: дай итоговый ответ.")
            + (" Внимание: из плана пропали незакрытые шаги: " + "; ".join(lost[:6]) + ". Если это случайно, верни их." if lost else ""))


def card(text: str, limit: int = 3000) -> str:
    """Карточка задачи: план Архитектора без списка шагов (шаги с отметками хранятся отдельно)."""
    out = [f"## {k.capitalize()}\n{v}" for k, v in sections(text).items() if v and k not in ("шаги", "вопрос")]
    return "\n".join(out)[:limit]


def last_card(chat_id: int) -> str:
    """Карточка последней задачи этого чата: чтобы «продолжай» в новом сообщении не начиналось с нуля."""
    for r in db.q("SELECT job FROM messages WHERE chat_id=? AND role='assistant' AND mode='text' AND status!='running' ORDER BY id DESC LIMIT 12", (chat_id,)):
        try:
            job = json.loads(r["job"] or "{}")
        except ValueError:
            continue
        if job.get("analysis_kind") == "plan" and job.get("plan_steps"):
            return card(job.get("analysis") or "")
    return ""


def compass(ctx: dict, job: dict, goal: str) -> str:
    """Цель, критерии и план одним сообщением — возвращаем в контекст посреди длинной работы."""
    plan, _ = tools.get_plan_notes(ctx)
    sec = sections(job.get("analysis") or "")
    crit = sec.get("критерии готовности", "")
    todo = open_steps(plan, job.get("plan_steps"))
    out = [f"Задача пользователя: «{goal.strip()[:500]}»."]
    if sec.get("цель"):
        out.append("Цель: " + sec["цель"][:500])
    if crit:
        out.append("Критерии готовности: " + crit[:700])
    if plan:
        out.append("План:\n" + lines(plan))
    if todo:
        out.append(f"Сейчас шаг {todo[0][0]}: {todo[0][1]}\nОтметь уже выполненное через update_plan (step и status) и продолжай с этого шага.")
    return "[Компас студии]\n" + "\n".join(out)


ASKS_GO = re.compile(r"(продолж|приступ|начина|дальше|хочешь|нужно ли|сделать)[^?\n]*\?", re.I)


ASK_OPEN = re.compile(r"^[ \t]*(`{3,})(?:ask|вопрос|question)[ \t]*$", re.M | re.I)
ASK_FULL = re.compile(r"^[ \t]*(`{3,})(?:ask|вопрос|question)[ \t]*\n.*?\n[ \t]*\1[ \t]*$", re.M | re.I | re.S)


def asks(text: str) -> bool:
    """В ответе есть вопрос пользователю карточкой: дальше только ждать ответа."""
    return bool(ASK_OPEN.search(text or ""))


def ask_cut(text: str) -> int:
    """Модель задала вопрос и пишет дальше, не дождавшись ответа: позиция, по которую ответ оставить. 0 — резать не нужно."""
    end = 0
    for m in ASK_FULL.finditer(text or ""):
        end = m.end()
    if not end:
        return 0
    tail = text[end:].strip()
    # следом может идти ещё один вопрос — его начало не трогаем
    if not tail or "```ask".startswith(tail[:6].lower()) or ASK_OPEN.match(tail) or re.match(r"`{3,}(?:вопрос|question|воп?р?о?с?|q?u?e?s?t?i?o?n?)?$", tail[:11], re.I):
        return 0
    return end


def waits_user(text: str) -> bool:
    """Агент закончил настоящим вопросом (тогда ждём ответа), а не «продолжить?»."""
    if asks(text):
        return True
    tail = (text or "").strip()[-300:]
    last = tail.splitlines()[-1] if tail else ""
    return last.rstrip("*_ )»\"").endswith("?") and not ASKS_GO.search(last)


def nudge(todo: list) -> str:
    return ("[Студия] Ты заканчиваешь ответ, но в плане не закрыты шаги:\n" + "\n".join(f"{n}. {t}" for n, t in todo[:12])
            + "\nСделанное и проверенное отметь done (можно сразу несколько: step=\"1,2\"). Несделанное выполни сейчас, не спрашивая разрешения продолжать. "
              "Что выполнить нельзя — отметь skipped и честно скажи пользователю почему.")


# ---------------- «ознакомься»: только прочитать и понять ----------------
READ_ASK = re.compile(
    r"ознаком|ознакам|прими(?:те)? к сведению|войди в курс|вникни|"
    r"(?:пока|сейчас) (?:ничего )?не (?:делай|трогай|меняй|выполняй|начинай|пиши)|ничего (?:пока )?не (?:делай|трогай|меняй|выполняй)|"
    r"(?:просто|только|сначала) (?:изучи|прочитай|прочти|почитай|посмотри|запомни)(?! (?:почему|что не так|ошибк))", re.I)
READ_STOP = re.compile(r"ничего (?:пока )?не (?:делай|трогай|меняй|выполняй)|(?:пока|сейчас) (?:ничего )?не (?:делай|трогай|меняй|выполняй|начинай)|без действий", re.I)
READ_THEN_DO = re.compile(
    r"(?:\bи|\bа|затем|потом|после этого|после чего|дальше)[ ,]+(?:сразу |уже |тогда )?(?:сдела|начни|начинай|приступай|выполн|исправ|реализу|напиши|создай|собери|разверни|"
    r"установи|запусти|поправ|доработа|внедри|добав|переделай|обнови|почини)", re.I)
# читающие инструменты: с ними можно изучить текст, файлы, репозиторий, ссылки и прошлые чаты, ничего не меняя в работе пользователя
READ_TOOLS = {"read_file", "list_files", "search_code", "view_image", "web_search", "fetch_url", "search_chats", "read_chat", "use_skill",
              "github_clone", "github_pull", "write_notes"}
READ_NOTE = ("[Студия: пользователь просит только ознакомиться. Это не задача на выполнение: ничего не создавай, не меняй и не запускай, "
             "в этом ответе у тебя только читающие инструменты. Прочитай всё, что он дал, и коротко ответь: что понял (главное по пунктам) и что осталось неясно. "
             "Вопросы, от которых зависит работа, задай блоками ```ask. К работе приступай только после прямой просьбы.]")


def read_only(text: str) -> bool:
    """Пользователь просит ознакомиться, а не делать. Судим по его словам, а не по вставленному материалу."""
    from . import paste

    typed = paste.split(text or "")[0].replace("ё", "е")[:3000]
    if not READ_ASK.search(typed):
        return False
    return bool(READ_STOP.search(typed)) or not READ_THEN_DO.search(typed)
