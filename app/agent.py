"""Цикл агента: модель → инструменты → модель. Состояние хранится в сообщении, поэтому цикл
можно поставить на паузу (ожидание разрешения на команду) и продолжить позже."""
import asyncio
import copy
import json
import re
import time
import uuid

import logging
import os

from . import autoanswer, automem, checks, comfy, db, deliver, gpu, intent, llm, mcp, paste, plan as planner, sched, selfupdate, term, tools

log = logging.getLogger("uvicorn.error")

MAX_STEPS = int(os.environ.get("AGENT_MAX_STEPS", "200"))
REPEAT_LIMIT = 3  # столько одинаковых вызовов подряд считаем зацикливанием
PLAN_NUDGE_EVERY = 6
COMPASS_EVERY = 20  # раз в столько действий возвращаем в контекст цель и план, даже если план обновляется
REVIEW_ROUNDS = int(os.environ.get("ARCHITECT_REVIEW_ROUNDS", "1"))  # сколько раз Архитектор может вернуть работу на доработку (0 — не проверять)
MUTATING = {"write_file", "delete_file", "run_command", "github_push", "server_command"}
REVIEW_RE = re.compile(r"[*_#\s]*ВЕРДИКТ[\s*_:：\-—]*(ГОТОВО|ГОТОВ|ДОРАБОТКА|ДОРАБОТАТЬ)[*_]*", re.I)
_cancel: dict[int, asyncio.Event] = {}
_active: set[int] = set()

TOOL_CALL_TAG = re.compile(r"<tool_call>\s*(\{.*?\})\s*</tool_call>", re.S)


# ---------------- фоновые запуски ----------------
# Ответ модели считается в фоновой задаче и не зависит от соединения браузера: можно уйти в другой чат,
# закрыть вкладку или потерять связь (Cloudflare рвёт молчащие соединения через ~100 с), работа продолжится.
_runs: dict[int, dict] = {}
on_finish = None  # main.py подставляет: что делать после окончания ответа (запуск следующего из очереди)
KEEP_FINISHED = 180


def _notify(rec):
    ev = rec["evt"]
    rec["evt"] = asyncio.Event()
    ev.set()


async def _drive(amid, user, decision, rec, decorate):
    try:
        async for ev in run(amid, user, decision):
            rec["events"].append(copy.deepcopy(decorate(ev)))  # копия: части ответа дальше меняются на месте
            _notify(rec)
    except asyncio.CancelledError:
        # принудительная остановка: состояние ответа уже сохранено, сообщаем странице, что всё
        rec["events"].append(decorate({"type": "done", "message_id": amid}))
    except Exception as e:  # noqa: BLE001
        log.warning("background run %s failed: %r", amid, e)
        rec["events"].append(decorate({"type": "error", "error": str(e) or type(e).__name__, "message_id": amid}))
    finally:
        rec["done"] = True
        rec["finished"] = time.time()
        _notify(rec)
        if on_finish:
            try:
                await on_finish(amid)
            except Exception as e:  # noqa: BLE001
                log.warning("queue after %s failed: %r", amid, e)
        await asyncio.sleep(KEEP_FINISHED)
        if _runs.get(amid) is rec:
            _runs.pop(amid, None)


def start_background(amid: int, user: dict, decision, first_events, decorate) -> bool:
    """Запускает ответ в фоне. False, если ответ уже идёт."""
    rec = _runs.get(amid)
    if rec and not rec["done"]:
        return False
    rec = {"events": copy.deepcopy(list(first_events)), "done": False, "evt": asyncio.Event(), "started": time.time()}
    _runs[amid] = rec
    rec["task"] = asyncio.create_task(_drive(amid, user, decision, rec, decorate))
    return True


def has_run(amid: int) -> bool:
    return amid in _runs


def running_ids() -> set:
    return {k for k, r in _runs.items() if not r["done"]} | set(_active)


async def subscribe(amid: int, start: int = 0, heartbeat: float = 12.0):
    """События запуска с позиции start; None — пора отправить пинг, чтобы соединение не закрылось."""
    rec = _runs.get(amid)
    if not rec:
        return
    i = start
    while True:
        while i < len(rec["events"]):
            yield rec["events"][i]
            i += 1
        if rec["done"]:
            return
        evt = rec["evt"]
        try:
            await asyncio.wait_for(evt.wait(), heartbeat)
        except asyncio.TimeoutError:
            yield None


STOP_GRACE = 1.5


def request_stop(amid: int) -> bool:
    ev = _cancel.get(amid)
    if ev:
        ev.set()
        # Мягкая остановка срабатывает между кусками ответа. Но пока модель читает длинный чат, выполняет команду
        # или пишет журнал, кусков нет — тогда через полторы секунды обрываем работу принудительно.
        rec = _runs.get(amid)
        if rec and rec.get("task") and not rec["done"]:
            asyncio.get_running_loop().call_later(STOP_GRACE, lambda: None if rec["done"] else rec["task"].cancel())
        return True
    return False


_inject: dict[int, list[str]] = {}


def inject(amid: int, text: str) -> bool:
    """Сообщение пользователя прямо в идущий ответ: модель увидит его на следующем шаге."""
    if amid not in _active or _cancel.get(amid) is None or _cancel[amid].is_set():
        return False
    _inject.setdefault(amid, []).append(text)
    wake = _wake.get(amid)
    if wake:
        wake()
    return True


_wake: dict[int, object] = {}  # ответ -> как прервать текущую генерацию, когда пользователь дописал сообщение


async def _until_note(stream, amid: int):
    """Поток модели, который обрывается сразу, как только пользователь отправил сообщение в идущий ответ: ('note', None).
    Начатый вызов инструмента не рвём: иначе пропал бы наполовину записанный файл."""
    q: asyncio.Queue = asyncio.Queue()

    async def pump():
        try:
            async for item in stream:
                q.put_nowait(item)
            q.put_nowait(("_end", None))
        except asyncio.CancelledError:
            raise
        except Exception as e:  # noqa: BLE001
            q.put_nowait(("_error", e))
        finally:
            await stream.aclose()  # закрываем соединение: сервер модели сразу освобождает место

    def wake():
        q.put_nowait(("note", None))

    if _inject.get(amid):
        wake()
    _wake[amid] = wake
    task = asyncio.create_task(pump())
    writing = False
    try:
        while True:
            kind, data = await q.get()
            if kind == "_end":
                return
            if kind == "_error":
                raise data
            if kind == "tool_start":
                writing = True
                continue
            if kind == "note" and writing:
                continue
            if kind == "note":
                task.cancel()
                yield kind, data
                return
            yield kind, data
    finally:
        if _wake.get(amid) is wake:
            _wake.pop(amid, None)
        task.cancel()


def _note_msg(text: str, cut: bool = False) -> dict:
    return {"role": "user", "content": ("Пользователь написал, пока ты отвечал, и твой ответ прервался на этом месте. Сначала отреагируй на его сообщение, "
                                        "потом продолжай задачу с учётом него. Уже написанное не повторяй:\n" if cut else
                                        "Пользователь дописал, пока ты работал (учти это, продолжая задачу):\n") + text}


def _analysis_msg(text: str, kind: str = "") -> dict:
    if kind == "plan":
        return {"role": "user", "content": "[План Архитектора — сильной модели, которая проверит твою работу. Выполни его инструментами по шагам. "
                                           "Если задача простая, просто ответь пользователю. Если в плане есть раздел «Вопрос» — задай его пользователю и остановись. Пользователь этот план не писал.]\n" + text}
    return _analysis_msg_old(text)


def _analysis_msg_old(text: str) -> dict:
    return {"role": "user", "content": "[Служебно: твой предварительный разбор этой задачи. Опирайся на него, но перепроверь выводы и не пересказывай его дословно.]\n" + text}


def is_active(amid: int) -> bool:
    rec = _runs.get(amid)
    return amid in _active or bool(rec and not rec["done"])


def _text_of(parts):
    return "\n\n".join(p["text"].strip() for p in parts if p["type"] == "text" and p.get("text", "").strip())


def _reasoning_of(parts):
    return "\n\n".join(p["text"].strip() for p in parts if p["type"] == "reasoning" and p.get("text", "").strip())


def _preview(text, n=1500):
    text = text or ""
    return text if len(text) <= n else text[:n] + "…"


def _args_public(name, args, ws=None):
    """Что показываем в интерфейсе про аргументы вызова."""
    if name == "write_file":
        c = args.get("content") or ""
        out = {"path": args.get("path", ""), "bytes": len(c.encode()), "lines": c.count("\n") + (1 if c else 0), "preview": c[:4000]}
        if ws:
            try:
                out["exists"] = os.path.exists(tools.safe_path(ws, args.get("path", "")))
            except RuntimeError:
                pass
        return out
    if name == "update_plan":
        return {"items": tools.clean_plan(args.get("items")), **{k: str(args[k])[:60] for k in ("step", "status") if args.get(k)}}
    if name == "write_notes":
        return {"mode": args.get("mode") or "append", "content": (args.get("content") or "")[:600]}
    if name == "user_rules":
        return {"username": args.get("username", ""), "action": args.get("action", "show"), "text": (args.get("text") or "")[:3000]}
    if name == "server_command":
        return {"command": args.get("command", ""), "timeout": args.get("timeout")}
    if name in ("generate_image", "generate_video"):
        return {k: (v[:600] if isinstance(v, str) else v) for k, v in args.items() if k in ("prompt", "images", "aspect", "count", "duration", "folder")}
    if name == "browser":
        return {k: (str(v)[:600]) for k, v in args.items() if k in ("action", "url", "ref", "selector", "text", "value", "submit", "full")}
    if name == "check_code":
        return {"paths": str(args.get("paths") or "")[:600]}
    if name == "terminal":
        # пароль и ключ для connect в интерфейс и историю не попадают
        return {k: str(args.get(k) or "")[:600] for k in ("action", "target", "command", "keys", "host", "port", "username", "name", "key") if args.get(k)}
    if name == "use_skill":
        return {"name": str(args.get("name") or "")[:60], "file": str(args.get("file") or "")[:80]}
    if name == "make_pdf":
        return {"title": str(args.get("title") or "")[:200], "name": str(args.get("name") or "")[:120], "source": str(args.get("source") or "")[:200]}
    if name == "share_files":
        return {"paths": str(args.get("paths") or ".")[:600], "archive": str(args.get("archive") or "")[:120], "secrets": bool(args.get("secrets"))}
    if name == "read_chat":
        return {"chat_id": str(args.get("chat_id") or "")[:12], "query": str(args.get("query") or "")[:200]}
    if name == "search_code":
        return {"query": str(args.get("query") or "")[:300], "mode": args.get("mode") or "auto"}
    if mcp.is_mcp(name):
        # всё, что уйдёт во внешний сервис, пользователь должен видеть перед разрешением
        raw = json.dumps(args, ensure_ascii=False)
        return args if len(raw) <= 4000 else {"_preview": raw[:4000] + "…"}
    return {k: v for k, v in args.items() if k in ("query", "url", "path", "command", "timeout", "max_results", "repo", "branch", "message", "text", "scope")}


async def run(amid: int, user: dict, decision: dict | None = None):
    """Асинхронный генератор событий для SSE. decision = {"call_id":..., "approve": bool} при продолжении после паузы."""
    if amid in _active:
        yield {"type": "error", "error": "Ответ уже формируется"}
        return
    msg = db.get_message(amid)
    if not msg:
        yield {"type": "error", "error": "Нет сообщения"}
        return
    _active.add(amid)
    stop = _cancel.setdefault(amid, asyncio.Event())
    stop.clear()

    chat_id = msg["chat_id"]
    opts = msg["options"] or {}
    parts = msg["parts"] or []
    trace = msg["trace"] or []
    job = msg["job"] or {}
    web = True  # интернет включён всегда, отдельной кнопки нет
    chat = db.q1("SELECT id,user_id,project_id FROM chats WHERE id=?", (chat_id,)) or {"id": chat_id, "user_id": user["id"], "project_id": None}
    tctx = {"chat_id": chat_id, "project_id": chat.get("project_id"), "user_id": user["id"]}
    if tctx["project_id"]:
        opts = dict(opts, agent=True)
    agent_on = bool(opts.get("agent"))
    repo_on = not agent_on and bool(tools.chat_repo(chat_id))  # обычный чат с выбранным репозиторием
    can_exec = bool(user.get("is_admin") or user.get("can_exec")) and tools.sandbox_ready()
    ws = tools.chat_ws(chat)
    full_user = db.q1("SELECT id,username,is_admin,can_exec,instructions,admin_rules,github_token,github_repos FROM users WHERE id=?", (user["id"],)) or user
    is_owner = user["id"] == db.owner_id()
    media = {}
    if agent_on and gpu.current() != "text":
        media = {"image": bool(comfy.choose_slot("image", 0) or comfy.choose_slot("image", 1)),
                 "image_gen": bool(comfy.choose_slot("image", 0)),
                 "video": bool(comfy.choose_slot("video", 0) or comfy.choose_slot("video", 1))}
    tool_defs = tools.schemas(web, agent_on, can_exec, github=tools.gh_can_push(full_user), owner=is_owner,
                              self_repo=selfupdate.self_repo() if is_owner else "", media=media, project=bool(tctx["project_id"]), repo=repo_on,
                              servers=True)  # терминал и свои серверы по SSH — у всех и в любом чате (connect по данным из чата)
    if agent_on:
        try:
            tool_defs += await mcp.tool_defs(full_user)
        except Exception as e:  # noqa: BLE001
            log.warning("mcp tools: %r", e)
    allowed = {t["function"]["name"] for t in tool_defs}
    # Чего хочет пользователь: сделать, ответить, обсудить или ознакомиться. Для трёх последних студия не выполняет меняющие действия.
    # Сам список инструментов в запросе не трогаем: иначе сервер модели перечитывал бы весь чат при каждой смене типа.
    um_text = (db.get_message(job["user_mid"]) or {}).get("content") or ""
    intent_on = (agent_on or repo_on) and opts.get("think") != "steps" and not opts.get("voice")
    req_kind = job.get("intent") or ""
    if not req_kind:
        prev_reply = db.q1("SELECT content FROM messages WHERE chat_id=? AND role='assistant' AND id<? ORDER BY id DESC LIMIT 1", (chat_id, amid)) or {}
        req_kind = intent.quick(um_text, prev_reply.get("content") or "", opts)
        if not req_kind and not intent_on:
            req_kind = "do"
    look_only = req_kind in intent.LOCKED

    def lock():
        allowed.intersection_update(planner.READ_TOOLS)
    # Роли: Архитектор (сильная модель) и Агент (лёгкая, с инструментами). «Авто» в режиме агента:
    # Архитектор составляет план → Агент выполняет его инструментами → Архитектор проверяет и при нужде возвращает на доработку.
    route = opts.get("route") or "auto"
    if not llm.SPLIT:
        loop_role = "architect"
    elif route in ("architect", "agent"):
        loop_role = route
    else:
        loop_role = "agent" if agent_on else "architect"
    steps_mode = opts.get("think") == "steps"  # «Пошагово»: быстрый вопрос-ответ — без плана, разбора и проверки Архитектора
    orchestrate = llm.SPLIT and route == "auto" and agent_on and not steps_mode and not look_only
    gate = sched.gate(loop_role)
    job["role"] = loop_role
    if req_kind:
        job["intent"] = req_kind
    if look_only:
        lock()
    held = None
    held_gate = gate
    last_save = time.time()
    final_status = "done"
    error_text = ""

    def save(status=None, error=None):
        nonlocal last_save
        fields = dict(parts=parts, trace=trace, job=job, content=_text_of(parts), reasoning=_reasoning_of(parts))
        if status:
            fields["status"] = status
        if error is not None:
            fields["error"] = error
        db.update_message(amid, **fields)
        last_save = time.time()

    def close_reasoning():
        if parts and parts[-1]["type"] == "reasoning" and not parts[-1].get("ms"):
            parts[-1]["ms"] = int((time.time() - parts[-1].get("t0", time.time())) * 1000)
            return {"type": "part", "index": len(parts) - 1, "part": parts[-1]}
        return None

    def find_tool_part(call_id):
        for i, p in enumerate(parts):
            if p["type"] == "tool" and p["id"] == call_id:
                return i, p
        return None, None

    async def exec_call(call, approved=True):
        """Выполняет один вызов. Возвращает событие обновления части."""
        i, part = find_tool_part(call["id"])
        args = tools.parse_args(call["arguments"])
        image = None
        if not approved:
            result = "Пользователь отклонил выполнение этой команды. Не повторяй её без изменений; предложи другой путь или спроси."
            part["status"] = "denied"
        elif call["name"] not in allowed:
            result = intent.REFUSE[req_kind] if look_only else f"Инструмент {call['name']} в этом сообщении недоступен."
            job["blocked"] = job.get("blocked", 0) + (1 if look_only else 0)
            part.update(status="denied" if look_only else "error", error=result)
        else:
            part["status"] = "running"
            try:
                result, meta = await tools.execute(call["name"], args, ws, full_user, tctx)
                image = meta.pop("_image", None)
                part.update(status="done", meta=meta)
            except asyncio.CancelledError:
                part.update(status="error", error="Остановлено")
                raise
            except Exception as e:  # noqa: BLE001
                result = f"Ошибка инструмента: {e}"
                part.update(status="error", error=str(e)[:600])
        trace.append({"role": "tool", "tool_call_id": call["id"], "content": result})
        if image:
            trace.append(
                {
                    "role": "user",
                    "content": [
                        {"type": "image_url", "image_url": {"url": f"data:{image['mime']};base64,{image['b64']}"}},
                        {"type": "text", "text": f"[изображение из файла {args.get('path', '')}, показано по твоему запросу view_image]"
                         if call["name"] == "view_image" else "[скриншот браузера: так сейчас выглядит страница]"
                         if call["name"] == "browser" else "[результат generate_image: так выглядит то, что получилось]"},
                    ],
                }
            )
        return {"type": "part", "index": i, "part": part}

    try:
        # --- продолжение после паузы на разрешение
        pending = job.get("pending") or []
        if pending:
            if not decision or decision.get("call_id") != pending[0]["id"]:
                final_status = "awaiting"
                yield {"type": "awaiting", "message_id": amid}
                return
            save(status="running")
            call = pending.pop(0)
            i, part = find_tool_part(call["id"])
            if decision.get("approve") and decision.get("always"):
                tools.grant_always(call["name"], tctx, tools.parse_args(call.get("arguments")))
            if decision.get("approve"):
                part["status"] = "running"
                yield {"type": "part", "index": i, "part": part}
            yield await exec_call(call, approved=bool(decision.get("approve")))
            job["pending"] = pending
            save()
            while pending:
                if tools.needs_approval(pending[0]["name"], tctx, tools.parse_args(pending[0].get("arguments"))):
                    i, part = find_tool_part(pending[0]["id"])
                    part["status"] = "pending"
                    part["scope"] = tools.approval_scope(pending[0]["name"], tctx, tools.parse_args(pending[0].get("arguments")))
                    yield {"type": "part", "index": i, "part": part}
                    save(status="awaiting")
                    final_status = "awaiting"
                    yield {"type": "awaiting", "message_id": amid}
                    return
                call = pending.pop(0)
                i, part = find_tool_part(call["id"])
                part["status"] = "running"
                yield {"type": "part", "index": i, "part": part}
                yield await exec_call(call)
                job["pending"] = pending
                save()

        repo = ((db.q1("SELECT repo FROM chats WHERE id=?", (chat_id,)) or {}).get("repo") or "").strip()
        if tctx["project_id"]:
            repo = ((db.get_project(tctx["project_id"]) or {}).get("repo") or "").strip() or repo
        if repo and (agent_on or repo_on) and not trace and tools.sandbox_ready() and not os.path.isdir(os.path.join(ws, repo.split("/")[-1])):
            yield {"type": "status", "text": f"Клонирую {repo}"}
            part = {"type": "tool", "id": "call_" + uuid.uuid4().hex[:12], "name": "github_clone", "args": {"repo": repo}, "status": "running"}
            parts.append(part)
            yield {"type": "part", "index": len(parts) - 1, "part": part}
            try:
                _, meta = await tools.execute("github_clone", {"repo": repo}, ws, full_user, tctx)
                part.update(status="done", meta=meta)
            except Exception as e:  # noqa: BLE001
                part.update(status="error", error=str(e)[:600])
            yield {"type": "part", "index": len(parts) - 1, "part": part}
            save()

        ctx = await llm.ctx_size(loop_role)
        # историю читают обе модели: сжимаем под ту, у которой окно меньше
        hist_ctx = min(ctx, await llm.ctx_size("architect")) if orchestrate else ctx
        if not trace:
            try:
                if await llm.compaction_needed(chat_id, full_user, job["user_mid"], opts, can_exec, ws, loop_role, hist_ctx):
                    yield {"type": "status", "text": "Сжимаю старую часть разговора в конспект"}
                    if await llm.compact_if_needed(chat_id, full_user, job["user_mid"], opts, can_exec, ws, checked=True, role_name=loop_role, ctx=hist_ctx):
                        job["compacted"] = True
                        yield {"type": "compact"}
            except Exception as e:  # noqa: BLE001
                log.warning("compaction failed chat=%s: %r", chat_id, e)
        yield {"type": "status", "text": "Читает контекст"}
        think = opts.get("think", "")
        if think == "steps":
            think = "fast"  # без размышлений и без отдельного прохода-разбора
        if think == "deep" and (sched.media.running or sched.media.waiting):
            think = ""
            opts = dict(opts, think="")
            yield {"type": "status", "text": "Идёт генерация фото или видео: думаю в обычном режиме"}
        base = llm.build_messages(chat_id, full_user, job["user_mid"], opts, can_exec, ws, loop_role)
        if not req_kind:
            # тип запроса не очевиден: спрашиваем модель одним словом
            yield {"type": "status", "text": "Понимаю, что нужно: ответить или сделать"}
            tag = f"{amid}:intent"
            try:
                await gate.acquire(user["id"], tag)
                try:
                    req_kind = await asyncio.wait_for(intent.classify(base, tool_defs, loop_role), 90)
                finally:
                    gate.release(tag)
            except Exception as e:  # noqa: BLE001 — модель не ответила: решаем по словам и работаем дальше
                log.warning("intent chat=%s: %r", chat_id, e)
            req_kind = req_kind or intent.guess(um_text)
            job["intent"] = req_kind
            look_only = req_kind in intent.LOCKED
            if look_only:
                lock()
                orchestrate = False
            save()
        if look_only:
            last = next((m for m in reversed(base) if m["role"] == "user"), None)
            if last is not None:
                last["content"] = llm._append_text(last["content"], "\n\n" + intent.NOTES[req_kind])
        if job.get("analysis"):
            base.append(_analysis_msg(job["analysis"], job.get("analysis_kind", "")))
        need_plan = orchestrate and not trace and not job.get("analysis_done")
        um0 = db.get_message(job["user_mid"]) or {}
        need_pass = llm.twopass(think, um0.get("content") or "", len(um0.get("attachments") or [])) and not trace and not job.get("analysis_done")
        if need_plan or need_pass:
            # отдельный проход Архитектора до ответа: план для Агента или скрытый разбор (обёртка мышления «два прохода»);
            # его вывод становится опорой для основного ответа
            yield {"type": "status", "text": "Архитектор составляет план" if need_plan else "Глубокий разбор задачи"}
            held = f"{amid}:deep"
            held_gate = sched.gate("architect")
            try:
                await held_gate.acquire(user["id"], held)
                parts.append({"type": "reasoning", "text": "", "t0": time.time(), "deep": True, "role": "architect",
                              "label": "План архитектора" if need_plan else ""})
                yield {"type": "part", "index": len(parts) - 1, "part": parts[-1]}
                analysis = ""
                early = []  # сообщения, пришедшие во время разбора: разбор начинаем заново уже с ними
                arch_base = base if loop_role == "architect" else llm.build_messages(chat_id, full_user, job["user_mid"], opts, can_exec, ws, "architect")
                ask = llm.ARCHITECT_PLAN if need_plan else llm.DEEP_ANALYZE
                again = True
                while again:
                    again = False
                    async for kind, data in _until_note(llm.stream_chat(arch_base + early + [{"role": "user", "content": ask}], None,
                                                                        "deep" if think == "deep" else "", "architect", wrap=False), amid):
                        if stop.is_set():
                            job["stopped"] = True
                            break
                        if kind == "note":
                            again = True
                            break
                        if kind in ("reasoning", "delta"):
                            if kind == "delta":
                                analysis += data
                            parts[-1]["text"] += data
                            yield {"type": "delta", "index": len(parts) - 1, "text": data}
                        if time.time() - last_save > 2.5:
                            save()
                    if again:
                        ev = close_reasoning()
                        if ev:
                            yield ev
                        for note in _inject.pop(amid, None) or []:
                            early.append(_note_msg(note))
                            trace.append(_note_msg(note))
                            parts.append({"type": "user_note", "text": note, "t": time.time()})
                            yield {"type": "part", "index": len(parts) - 1, "part": parts[-1]}
                        analysis = ""
                        parts.append({"type": "reasoning", "text": "", "t0": time.time(), "deep": True, "role": "architect",
                                      "label": "План архитектора" if need_plan else ""})
                        yield {"type": "part", "index": len(parts) - 1, "part": parts[-1]}
                        save()
                ev = close_reasoning()
                if ev:
                    yield ev
                if analysis.strip():
                    # разбор идёт в конец, а не в начало: начало уже прочитано сервером модели и переиспользуется
                    job["analysis"] = analysis.strip()[:8000]
                    job["analysis_kind"] = "plan" if need_plan else ""
                    base.append(_analysis_msg(job["analysis"], job["analysis_kind"]))
                    cont, steps = planner.parse(analysis) if need_plan else (False, [])
                    if steps:
                        # шаги плана студия записывает сама: слабая модель может забыть это сделать
                        old, _ = tools.get_plan_notes(tctx)
                        merged = planner.merge(old, steps, cont)
                        tools.set_plan(tctx, merged)
                        job["plan_steps"] = steps
                        parts.append({"type": "tool", "id": "plan_" + uuid.uuid4().hex[:12], "name": "update_plan", "status": "done",
                                      "args": {"items": merged}, "meta": {"plan": merged, "auto": True}})
                        yield {"type": "part", "index": len(parts) - 1, "part": parts[-1]}
                        trace.append({"role": "user", "content": "[Студия] Шаги уже записаны в план, создавать его заново не нужно:\n" + planner.lines(merged)
                                      + "\nСейчас выполняй только шаги этой задачи: " + ", ".join(str(n) for n, _t in planner.open_steps(merged, steps))
                                      + ". Перед шагом отмечай update_plan(step, status=doing), после проверки — done."})
                job["analysis_done"] = True
                save()
            except Exception as e:  # noqa: BLE001
                log.warning("architect pass failed chat=%s: %r", chat_id, e)
            finally:
                held_gate.release(held)
                held = None
                held_gate = gate
        retried = False
        try:
            tools.mark_ai_seen(ws)  # ручные правки пользователя модель увидела в этом ответе
        except Exception:  # noqa: BLE001
            pass
        calls = []
        since_plan = since_compass = 0
        goal_text = paste.brief((db.get_message(job["user_mid"]) or {}).get("content") or "", 20000)
        last_sig, repeats = "", 0
        _step = 0
        toolcall_retries = 0
        cut = False  # прошлую генерацию прервало сообщение пользователя
        while True:  # внешний круг: Архитектор может вернуть работу Агенту на доработку

            while _step < MAX_STEPS:
                _step += 1
                if stop.is_set():
                    job["stopped"] = True
                    break
                for note in _inject.pop(amid, None) or []:
                    parts.append({"type": "user_note", "text": note, "t": time.time()})
                    yield {"type": "part", "index": len(parts) - 1, "part": parts[-1]}
                    trace.append(_note_msg(note, cut))
                    save()
                cut = False
                step_text = ""
                calls = []
                u = job.get("usage") or {}
                tools_cost = len(json.dumps(tool_defs, ensure_ascii=False)) // 3
                if trace and (u.get("prompt", 0) + u.get("completion", 0) > ctx * 0.72 or llm.estimate_messages(base + trace) + tools_cost > ctx * 0.7):
                    changed = llm.shrink_trace(trace)
                    if (not changed or llm.estimate_messages(base + trace) + tools_cost > ctx * 0.55) and _step - job.get("ckpt_step", -9) >= 4:
                        job["ckpt_step"] = _step  # не чаще раза в 4 шага: журнал пишет сама модель, это небыстро
                        # обрезки результатов не хватило: записываем сделанное в журнал и убираем старые шаги из контекста
                        yield {"type": "status", "text": "Записываю сделанное в журнал работы, чтобы освободить контекст"}
                        try:
                            um = db.get_message(job["user_mid"]) or {}
                            if await llm.checkpoint_trace(chat_id, trace, um.get("content") or "", ctx):
                                job["compacted"] = True
                                if agent_on and not steps_mode:
                                    trace.append({"role": "user", "content": planner.compass(tctx, job, goal_text)})  # после сжатия нить не теряется
                                job["usage"] = {"prompt": llm.estimate_messages(base + trace) + tools_cost, "completion": 0, "ctx": ctx}
                                save()
                                yield {"type": "compact", "journal": True}
                        except Exception as e:  # noqa: BLE001
                            log.warning("checkpoint failed chat=%s: %r", chat_id, e)
                yield {"type": "usage", "usage": {"prompt": llm.estimate_messages(base + trace) + len(json.dumps(tool_defs, ensure_ascii=False)) // 3, "completion": 0, "ctx": ctx, "estimate": True}}
                held = f"{amid}:{time.time()}"
                held_gate = gate
                fut = gate.enqueue(user["id"], held)
                shown = None
                while not fut.done():
                    if stop.is_set():
                        break
                    pos = gate.position(held)
                    if pos is not None and pos != shown:
                        shown = pos
                        yield {"type": "status", "text": "Модель занята другими сотрудниками, ты следующий" if pos == 0 else f"Модель занята, в очереди перед тобой: {pos}"}
                    await asyncio.wait([fut], timeout=1.5)
                if not fut.done() or fut.cancelled():
                    gate.cancel(held)
                    job["stopped"] = True
                    break
                if _inject.get(amid):  # дописал, пока ждали места: сначала покажем и учтём это
                    gate.release(held)
                    _step -= 1
                    continue
                # пока модель не выдала первый токен, показываем, что она делает: длинный чат читается заметно долго
                yield {"type": "status", "text": "Читает контекст" if not trace else "Изучает результат и решает, что дальше"}
                try:
                    stream = _until_note(llm.stream_chat(base + trace, tool_defs or None, think, loop_role,
                                                         extra=llm.ANTI_LOOP if toolcall_retries else ({"max_tokens": 3000} if steps_mode else None)), amid)
                    first = await stream.__anext__()
                except StopAsyncIteration:
                    first = None
                except RuntimeError as e:
                    gate.release(held)
                    log.warning("LLM error chat=%s msg=%s: %s", chat_id, amid, e)
                    # модель оборвала вызов инструмента (зациклилась на длинной строке): просим переписать короче, до 2 раз
                    if llm.is_toolcall_error(e):
                        if toolcall_retries < 3:
                            toolcall_retries += 1
                            # подсказка с хвостом оборванной строки — чтобы модель поняла, на чём споткнулась
                            tail = re.sub(r"\s+", " ", str(e))[-220:]
                            trace.append({"role": "user", "content": llm.TOOLCALL_RETRY + f"\n(Сервер ответил: …{tail})"})
                            yield {"type": "status", "text": "Вызов оборвался — прошу переписать короче"}
                            _step -= 1
                            continue
                        raise RuntimeError("Модель несколько раз оборвала вызов инструмента на длинной строке. "
                                           "Скорее всего, она пытается вставить в код длинный ключ или токен и зацикливается. "
                                           "Попроси её читать такие строки из файла или переменной окружения, а не вписывать в код.") from e
                    if not llm.is_context_error(e):
                        raise
                    if not retried:
                        retried = True
                        fixed = llm.shrink_trace(trace, keep_last=1, limit=400) if trace else False
                        if trace:
                            try:
                                um = db.get_message(job["user_mid"]) or {}
                                if await llm.checkpoint_trace(chat_id, trace, um.get("content") or "", ctx, keep_groups=2):
                                    fixed = True
                                    job["compacted"] = True
                                    yield {"type": "compact", "journal": True}
                            except Exception as e2:  # noqa: BLE001
                                log.warning("checkpoint failed chat=%s: %r", chat_id, e2)
                        if not fixed:
                            try:
                                fixed = await llm.compact_if_needed(chat_id, full_user, job["user_mid"], opts, can_exec, ws, force=True,
                                                                    role_name=loop_role, ctx=hist_ctx)
                            except Exception:  # noqa: BLE001
                                fixed = False
                            if fixed:
                                job["compacted"] = True
                                base = llm.build_messages(chat_id, full_user, job["user_mid"], opts, can_exec, ws, loop_role)
                                if job.get("analysis"):
                                    base.append(_analysis_msg(job["analysis"], job.get("analysis_kind", "")))
                                yield {"type": "compact"}
                        if fixed:
                            _step -= 1
                            continue
                    raise RuntimeError(f"Запрос не помещается в контекст модели ({ctx} токенов). Сократи сообщение или вложение, либо начни новый чат. Ответ сервера: {str(e)[:300]}") from e

                if first is not None and toolcall_retries:
                    toolcall_retries = 0  # шаг прошёл — счётчик обрывов заново, следующий шаг снова с обычными настройками

                async def chained():
                    if first is not None:
                        yield first
                        async for item in stream:
                            yield item

                async for kind, data in chained():
                    if stop.is_set():
                        job["stopped"] = True
                        break
                    if kind == "note":
                        cut = True
                        break
                    if kind == "reasoning":
                        if not parts or parts[-1]["type"] != "reasoning" or parts[-1].get("ms"):
                            parts.append({"type": "reasoning", "text": "", "t0": time.time()})
                            yield {"type": "part", "index": len(parts) - 1, "part": parts[-1]}
                        parts[-1]["text"] += data
                        yield {"type": "delta", "index": len(parts) - 1, "text": data}
                    elif kind == "delta":
                        ev = close_reasoning()
                        if ev:
                            yield ev
                        if not parts or parts[-1]["type"] != "text":
                            parts.append({"type": "text", "text": ""})
                            yield {"type": "part", "index": len(parts) - 1, "part": parts[-1]}
                        parts[-1]["text"] += data
                        step_text += data
                        yield {"type": "delta", "index": len(parts) - 1, "text": data}
                        keep = planner.ask_cut(step_text) if "`" in step_text else 0
                        if keep:
                            # задал вопрос и пошёл дальше, не дождавшись ответа: останавливаем на вопросе
                            drop = len(step_text) - keep
                            step_text = step_text[:keep]
                            parts[-1]["text"] = parts[-1]["text"][:len(parts[-1]["text"]) - drop]
                            yield {"type": "part", "index": len(parts) - 1, "part": parts[-1]}
                            break
                    elif kind == "tool_calls":
                        calls = data
                    elif kind == "usage":
                        job["usage"] = {"prompt": data["prompt"], "completion": data["completion"], "ctx": ctx}
                        yield {"type": "usage", "usage": job["usage"]}
                    if time.time() - last_save > 2.5:
                        save()
                await stream.aclose()
                gate.release(held)
                ev = close_reasoning()
                if ev:
                    yield ev
                if job.get("stopped"):
                    break
                if cut:
                    # пользователь дописал: сразу начинаем следующий шаг уже с его сообщением
                    if step_text.strip():
                        trace.append({"role": "assistant", "content": step_text})
                    _step -= 1
                    save()
                    continue

                # запасной разбор: модель написала вызов текстом
                if not calls and tool_defs and "<tool_call>" in step_text:
                    for m in TOOL_CALL_TAG.finditer(step_text):
                        try:
                            j = json.loads(m.group(1))
                            calls.append({"id": "", "name": j.get("name", ""), "arguments": json.dumps(j.get("arguments") or {}, ensure_ascii=False)})
                        except json.JSONDecodeError:
                            pass
                    if calls and parts and parts[-1]["type"] == "text":
                        parts[-1]["text"] = TOOL_CALL_TAG.sub("", parts[-1]["text"]).strip()
                        step_text = TOOL_CALL_TAG.sub("", step_text).strip()
                        yield {"type": "part", "index": len(parts) - 1, "part": parts[-1]}

                if calls and planner.asks(step_text):
                    calls = []  # вместе с вопросом попросил действие: сначала ответ пользователя
                if not calls:
                    if _inject.get(amid) and not job.get("stopped"):
                        # пользователь дописал, пока шёл ответ: отвечаем на это в том же сообщении
                        trace.append({"role": "assistant", "content": step_text or ""})
                        continue
                    if planner.asks(step_text):
                        if job.get("auto_n", 0) < 3 and db.q1("SELECT 1 FROM tasks WHERE chat_id=? AND status='running'", (chat_id,)):
                            # задача из списка идёт без пользователя: ждать некого, отвечаем рекомендованным вариантом и работаем дальше
                            job["auto_n"] = job.get("auto_n", 0) + 1
                            auto = autoanswer.answer_text(autoanswer.picks(step_text), None)
                            trace.append({"role": "assistant", "content": step_text})
                            trace.append({"role": "user", "content": auto + "\nПродолжай работу. Больше не спрашивай: решения принимай сам и перечисли их в отчёте."})
                            parts.append({"type": "user_note", "text": auto.split("\n", 1)[-1], "t": time.time(), "auto": True})
                            yield {"type": "part", "index": len(parts) - 1, "part": parts[-1]}
                            continue
                        job["asked"] = True  # вопрос задан: ни проверок, ни напоминаний про план — ждём ответа
                        break
                    # автопроверка: агент закончил, а в этом ответе менял файлы — студия сама гоняет быстрые проверки
                    changed = [(p.get("meta") or {}).get("path") or (p.get("args") or {}).get("path") for p in parts
                               if p["type"] == "tool" and p["name"] == "write_file" and p.get("status") == "done"]
                    changed = [c for c in dict.fromkeys(changed) if c and c not in job.setdefault("checked_ok", [])]
                    if changed and agent_on and checks.enabled() and job.get("check_round", 0) < checks.ROUNDS and not job.get("stopped"):
                        yield {"type": "status", "text": "Проверяю код"}
                        parts.append({"type": "tool", "name": "auto_check", "args": {"paths": ", ".join(changed)[:600]}, "status": "running", "id": f"chk{len(parts)}"})
                        yield {"type": "part", "index": len(parts) - 1, "part": parts[-1]}
                        try:
                            ok, report = await checks.run(ws, changed)
                        except Exception as e:  # noqa: BLE001
                            ok, report = True, ""
                            log.warning("auto check failed chat=%s: %r", chat_id, e)
                        parts[-1].update(status="done" if ok else "error", meta={"ok": ok, "output": report[-4000:]},
                                         **({} if ok else {"error": "Найдены ошибки, агент исправляет"}))
                        yield {"type": "part", "index": len(parts) - 1, "part": parts[-1]}
                        save()
                        if not report:
                            parts.pop()  # проверять было нечего — не засоряем ответ
                        elif ok:
                            job["checked_ok"].extend(changed)
                        else:
                            job["check_round"] = job.get("check_round", 0) + 1
                            trace.append({"role": "assistant", "content": step_text or ""})
                            trace.append({"role": "user", "content": "[Автопроверка студии] В изменённых файлах найдены ошибки. Исправь их, "
                                                                     "затем коротко скажи пользователю, что было не так.\n\n" + report})
                            continue
                    # закончил, а шаги плана не закрыты: доделать, отметить или честно сказать, почему нельзя
                    touched = job.get("plan_steps") or any(p["type"] == "tool" and p["name"] == "update_plan" and p.get("status") == "done" for p in parts)
                    if (agent_on and not steps_mode and touched and job.get("plan_round", 0) < 2 and not planner.waits_user(step_text)
                            and not any(p["type"] == "tool" and p.get("status") == "denied" for p in parts)):
                        todo = planner.open_steps(tools.get_plan_notes(tctx)[0], job.get("plan_steps"))
                        if todo:
                            job["plan_round"] = job.get("plan_round", 0) + 1
                            trace.append({"role": "assistant", "content": step_text or ""})
                            trace.append({"role": "user", "content": planner.nudge(todo)})
                            yield {"type": "status", "text": f"В плане не закрыто шагов: {len(todo)}, продолжаю"}
                            continue
                    # обещал файл — файл должен быть в чате
                    if not any(p["type"] == "tool" and p["name"] in ("share_files", "make_pdf") and p.get("status") == "done" for p in parts):
                        try:
                            kind = deliver.claims(step_text, strict="share_files" not in allowed)
                            found = deliver.find(ws, step_text, kind, msg["created"])
                        except Exception as e:  # noqa: BLE001
                            kind, found = "", []
                            log.warning("deliver check failed chat=%s: %r", chat_id, e)
                        promised = bool(kind)
                        if not found and kind and not job.get("deliver_nudged") and "share_files" in allowed:
                            job["deliver_nudged"] = 1
                            trace.append({"role": "assistant", "content": step_text or ""})
                            trace.append({"role": "user", "content": deliver.NUDGE})
                            yield {"type": "status", "text": "Файла в чате нет — прошу отдать"}
                            continue
                        archive = ""
                        if not found and kind == "archive":
                            # просьба не помогла: пакуем то, что модель записала в этом ответе
                            found = [c for c in dict.fromkeys((p.get("meta") or {}).get("path") for p in parts if p["type"] == "tool"
                                                              and p["name"] == "write_file" and p.get("status") == "done") if c]
                            archive = "files" if found else ""
                        if found:
                            for group in ([found] if archive else [[f] for f in found]):
                                try:
                                    r = await asyncio.to_thread(tools.share_files, ws, full_user, group, archive)
                                except Exception as e:  # noqa: BLE001
                                    log.warning("auto share failed chat=%s: %r", chat_id, e)
                                    continue
                                parts.append({"type": "tool", "id": "auto_" + uuid.uuid4().hex[:12], "name": "share_files", "status": "done",
                                              "args": {"paths": ", ".join(group)[:600], "archive": archive, "secrets": False},
                                              "meta": {"files": [{"fid": r["fid"], "mime": r["mime"], "path": r["name"], "size": r["size"], "count": r["count"]}],
                                                       "skipped": r["skipped"], "auto": True}})
                                yield {"type": "part", "index": len(parts) - 1, "part": parts[-1]}
                                promised = False
                        if promised:
                            parts.append({"type": "text", "text": "⚠️ **Файла для скачивания нет.** Модель написала, что отдала его, но в чат он не попал. "
                                          + ("Попроси: «собери архив и отдай через share_files»." if "share_files" in allowed
                                             else "В этом чате она не может создавать файлы: включи «Агент» и повтори просьбу.")})
                            yield {"type": "part", "index": len(parts) - 1, "part": parts[-1]}
                    break

                for c in calls:
                    c["id"] = c.get("id") or ("call_" + uuid.uuid4().hex[:12])
                trace.append(
                    {
                        "role": "assistant",
                        "content": step_text or None,
                        "tool_calls": [
                            {"id": c["id"], "type": "function", "function": {"name": c["name"], "arguments": c["arguments"] or "{}"}} for c in calls
                        ],
                    }
                )
                for c in calls:
                    args = tools.parse_args(c["arguments"])
                    parts.append({"type": "tool", "id": c["id"], "name": c["name"], "args": _args_public(c["name"], args, ws), "status": "queued"})
                    yield {"type": "part", "index": len(parts) - 1, "part": parts[-1]}

                sig = json.dumps([(c["name"], c["arguments"]) for c in calls], ensure_ascii=False)
                repeats = repeats + 1 if sig == last_sig else 1
                last_sig = sig
                if repeats > REPEAT_LIMIT:
                    job["limit"] = True
                    parts.append({"type": "text", "text": "Остановился: несколько раз подряд повторяю одно и то же действие без результата. Скажи, как поступить иначе."})
                    yield {"type": "part", "index": len(parts) - 1, "part": parts[-1]}
                    break
                since_plan = 0 if any(c["name"] == "update_plan" for c in calls) else since_plan + len(calls)
                queue = list(calls)
                paused = False
                while queue:
                    c = queue[0]
                    if tools.needs_approval(c["name"], tctx, tools.parse_args(c.get("arguments"))) and c["name"] in allowed:
                        i, part = find_tool_part(c["id"])
                        part["status"] = "pending"
                        part["scope"] = tools.approval_scope(c["name"], tctx, tools.parse_args(c.get("arguments")))
                        yield {"type": "part", "index": i, "part": part}
                        job["pending"] = queue
                        save(status="awaiting")
                        final_status = "awaiting"
                        paused = True
                        yield {"type": "awaiting", "message_id": amid}
                        break
                    queue.pop(0)
                    i, part = find_tool_part(c["id"])
                    part["status"] = "running"
                    yield {"type": "part", "index": i, "part": part}
                    yield await exec_call(c)
                    save()
                if paused:
                    return
                since_compass += len(calls)
                if since_plan >= PLAN_NUDGE_EVERY or (since_compass >= COMPASS_EVERY and agent_on and not steps_mode):
                    nudge = []
                    if any(x["status"] in planner.OPEN for x in tools.get_plan_notes(tctx)[0]):
                        nudge.append(planner.compass(tctx, job, goal_text))
                        since_compass = 0
                    if tctx["project_id"]:
                        # длинная работа размывает фокус: напоминаем цель и границы проекта
                        p = db.get_project(tctx["project_id"]) or {}
                        um = db.get_message(job["user_mid"]) or {}
                        nudge.append(f"Ты в проекте «{p.get('name', '')}»"
                                     + (f" (репозиторий {p['repo']})" if p.get("repo") else "")
                                     + ". Работай только в его папке и над текущей задачей: «" + paste.brief(um.get("content") or "", 300) + "».")
                    if nudge:
                        trace.append({"role": "user", "content": "[Напоминание системы] " + "\n".join(nudge)})
                    since_plan = since_compass = 0
            if _step >= MAX_STEPS and calls and not job.get("stopped"):
                job["limit"] = True
                parts.append({"type": "text", "text": f"Сделал {MAX_STEPS} шагов подряд и остановился, чтобы ты проверил ход работы."})
                yield {"type": "part", "index": len(parts) - 1, "part": parts[-1]}

            # --- проверка Архитектором: только когда Агент что-то реально менял и работа не прервана
            if not (orchestrate and job.get("analysis") and job.get("analysis_kind") == "plan"
                    and not job.get("stopped") and not job.get("limit") and not job.get("asked") and job.get("review_round", 0) < REVIEW_ROUNDS
                    and any(p["type"] == "tool" and p["name"] in MUTATING and p.get("status") == "done" for p in parts)):
                break
            yield {"type": "status", "text": "Архитектор проверяет работу"}
            held = f"{amid}:review"
            held_gate = sched.gate("architect")
            verdict, review, last_text = "", "", ""
            try:
                await held_gate.acquire(user["id"], held)
                parts.append({"type": "reasoning", "text": "", "t0": time.time(), "deep": True, "role": "architect", "label": "Проверка архитектора"})
                yield {"type": "part", "index": len(parts) - 1, "part": parts[-1]}
                um = db.get_message(job["user_mid"]) or {}
                last_text = next((p["text"] for p in reversed(parts) if p["type"] == "text"), "")
                ask = [
                    {"role": "system", "content": llm.ROLE_PROMPTS["architect"]},
                    {"role": "user", "content": "Задача пользователя:\n" + paste.brief(um.get("content") or "", 6000)
                     + "\n\nТвой план:\n" + job["analysis"][:8000]
                     + "\n\nДействия Агента: " + (llm.actions_digest(parts, 80) or "нет")
                     + "\n\nПлан с отметками: " + (planner.lines(tools.get_plan_notes(tctx)[0]) or "нет")
                     + "\n\nИтоговый ответ Агента пользователю:\n" + last_text[-6000:]
                     + "\n\n" + llm.ARCHITECT_REVIEW},
                ]
                async for kind, data in _until_note(llm.stream_chat(ask, None, "", "architect", wrap=False), amid):
                    if stop.is_set():
                        job["stopped"] = True
                        break
                    if kind == "note":
                        break
                    if kind in ("reasoning", "delta"):
                        if kind == "delta":
                            review += data
                        parts[-1]["text"] += data
                        yield {"type": "delta", "index": len(parts) - 1, "text": data}
                    if time.time() - last_save > 2.5:
                        save()
                ev = close_reasoning()
                if ev:
                    yield ev
            except Exception as e:  # noqa: BLE001
                log.warning("architect review failed chat=%s: %r", chat_id, e)
            finally:
                held_gate.release(held)
                held = None
                held_gate = gate
            if _inject.get(amid) and not job.get("stopped"):
                # дописал во время проверки: Агент сначала учитывает сообщение, проверка пройдёт после
                if last_text.strip():
                    trace.append({"role": "assistant", "content": last_text})
                _step = max(0, _step - MAX_STEPS // 4)
                save()
                continue
            job["review_round"] = job.get("review_round", 0) + 1
            m = REVIEW_RE.search(review)
            verdict = (m.group(1).upper() if m else "")
            rest = REVIEW_RE.sub("", review, count=1).strip() if m else ""
            save()
            if verdict.startswith("ДОРАБОТ") and rest and not job.get("stopped"):
                trace.append({"role": "user", "content": "[Архитектор проверил работу и просит доработать. Исправь по пунктам, проверь результат и коротко ответь пользователю, что исправлено.]\n" + rest[:6000]})
                _step = max(0, _step - MAX_STEPS // 4)  # на доработку даём ещё шагов
                continue
            if verdict.startswith("ГОТОВ") and rest:
                parts.append({"type": "text", "text": "**Архитектор:** " + rest[:3000], "role": "architect"})
                yield {"type": "part", "index": len(parts) - 1, "part": parts[-1]}
                save()
            break

    except asyncio.CancelledError:
        job["stopped"] = True
        final_status = "done"
        raise
    except Exception as e:  # noqa: BLE001
        final_status = "error"
        error_text = str(e) or type(e).__name__
        log.warning("agent failed chat=%s msg=%s: %r", chat_id, amid, e)
        if "connect" in error_text.lower() or "ConnectError" in type(e).__name__:
            error_text = "Текстовая модель недоступна. Сообщи администратору."
    finally:
        if held:
            held_gate.cancel(held)
        _active.discard(amid)
        _cancel.pop(amid, None)
        left = _inject.pop(amid, None)
        if left:
            # не успели передать модели: возвращаем в начало очереди чата
            q = db.get_queue(chat_id)
            db.set_queue(chat_id, [{"mode": "text", "content": t, "attachments": [], "options": {}, "t": time.time()} for t in left] + q)
        if final_status != "awaiting":
            for p in parts:
                p.pop("t0", None)
                if p["type"] == "tool" and p["status"] in ("queued", "running", "pending"):
                    p["status"] = "error"
                    p["error"] = "Остановлено"
            job.pop("pending", None)
            if final_status == "done" and not job.get("stopped"):
                try:
                    if job.get("asked"):
                        # не ответит за заданное время — студия ответит рекомендованным вариантом
                        auto = autoanswer.schedule(amid, chat_id, user["id"], _text_of(parts))
                        if auto:
                            parts.append(auto)
                    elif look_only and (agent_on or repo_on):
                        parts.append({"type": "lock", "kind": req_kind})  # кнопка «Сделать это» под ответом
                except Exception as e:  # noqa: BLE001
                    log.warning("reply tail chat=%s: %r", chat_id, e)
            save(status=final_status, error=error_text[:1000])

    if final_status == "done" and not job.get("stopped"):
        # автопамять: в фоне откладываем важное из этого обмена в личную память или память проекта
        automem.schedule(amid, full_user)
    if final_status == "error":
        yield {"type": "error", "error": error_text, "message_id": amid}
    else:
        yield {"type": "done", "message_id": amid}


def abandon(amid: int):
    """Закрывает зависшее ожидание разрешения (например, пользователь написал новое сообщение)."""
    msg = db.get_message(amid)
    if not msg or msg["status"] != "awaiting":
        return
    parts = msg["parts"] or []
    for p in parts:
        if p["type"] == "tool" and p["status"] in ("queued", "running", "pending"):
            p["status"] = "denied"
    job = msg["job"] or {}
    job.pop("pending", None)
    db.update_message(amid, parts=parts, job=job, status="done")
