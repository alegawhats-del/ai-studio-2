"""Диагностика системы: проверки всех частей и сводный отчёт с логами (секреты замаскированы)."""
import asyncio
import datetime
import os
import platform
import re
import shutil
import sys
import time

import httpx

from . import cloud, comfy, db, llm, sched, tools

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
WS = os.path.dirname(ROOT)
LOG_DIR = os.path.join(ROOT, "logs")
STARTED = time.time()

_MASKS = [
    (re.compile(r"hf_[A-Za-z0-9]{8,}"), "hf_***"),
    (re.compile(r"eyJ[A-Za-z0-9_\-\.=]{20,}"), "eyJ***"),
    (re.compile(r"(ghp|gho|ghs|github_pat)_[A-Za-z0-9_]{10,}"), r"\1_***"),
    (re.compile(r"://[^/\s:@]+:[^/\s@]+@"), "://***:***@"),
    (re.compile(r"mongodb(\+srv)?://\S+"), "mongodb://***"),
    (re.compile(r"(?i)(password|token|secret|api[_-]?key)(\s*[=:]\s*)\S+"), r"\1\2***"),
]


def mask(text: str) -> str:
    for rx, rep in _MASKS:
        text = rx.sub(rep, text)
    return text


async def _sh(cmd: str, timeout: int = 15) -> tuple[int, str]:
    try:
        p = await asyncio.create_subprocess_shell(cmd, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT)
        out, _ = await asyncio.wait_for(p.communicate(), timeout)
        return p.returncode, out.decode(errors="replace").strip()
    except asyncio.TimeoutError:
        return 124, "таймаут"
    except Exception as e:  # noqa: BLE001
        return 1, f"{type(e).__name__}: {e}"


def _tail(path: str, n: int = 50) -> str:
    try:
        with open(path, "rb") as f:
            f.seek(0, 2)
            size = f.tell()
            f.seek(max(0, size - 24000))
            lines = f.read().decode(errors="replace").splitlines()[-n:]
        return "\n".join(lines)
    except OSError as e:
        return f"(нет файла: {e})"


def _fmt_gb(n):
    return f"{n / 1024**3:.1f} ГБ"


async def run() -> dict:
    checks, sections = [], []

    def add(name, ok, detail):
        checks.append({"name": name, "ok": ok, "detail": str(detail)[:600]})

    def sec(title, body):
        sections.append(f"===== {title} =====\n{str(body).strip()}")

    now = datetime.datetime.now(datetime.timezone.utc)
    sec("Общее", f"время UTC: {now:%Y-%m-%d %H:%M:%S}\nприложение работает: {int(time.time() - STARTED)} с\n"
                 f"python: {sys.version.split()[0]}, система: {platform.platform()}")

    # --- сервисы
    sv = os.path.join(ROOT, "venv", "bin", "supervisorctl")
    if os.path.exists(sv):
        code, out = await _sh(f'"{sv}" -c "{ROOT}/supervisord.conf" status')
        bad = [l for l in out.splitlines() if l.strip() and "RUNNING" not in l]
        add("Сервисы", not bad, "все запущены" if not bad else "; ".join(bad))
        sec("Сервисы (supervisor)", out)
    else:
        add("Сервисы", None, "supervisor не найден (запуск вне установки)")

    # --- железо
    code, out = await _sh("nvidia-smi --query-gpu=name,memory.used,memory.total,utilization.gpu,temperature.gpu --format=csv,noheader")
    add("Видеокарта", code == 0, out if code == 0 else "nvidia-smi недоступен")
    sec("Видеокарта", out)
    du = shutil.disk_usage(WS)
    add("Диск", du.free > 15 * 1024**3, f"свободно {_fmt_gb(du.free)} из {_fmt_gb(du.total)}")
    mem = {}
    try:
        with open("/proc/meminfo") as f:
            for line in f:
                k, v = line.split(":", 1)
                mem[k] = int(v.split()[0]) * 1024
        add("Оперативная память", mem.get("MemAvailable", 0) > 4 * 1024**3, f"доступно {_fmt_gb(mem.get('MemAvailable', 0))} из {_fmt_gb(mem.get('MemTotal', 0))}")
    except Exception:  # noqa: BLE001
        pass
    sec("Диск и память", f"диск: свободно {_fmt_gb(du.free)} из {_fmt_gb(du.total)}\nпамять: доступно {_fmt_gb(mem.get('MemAvailable', 0))} из {_fmt_gb(mem.get('MemTotal', 0))}")

    # --- текстовая модель
    llm_lines = []
    if await llm.health():
        try:
            async with httpx.AsyncClient(timeout=120) as c:
                t0 = time.time()
                r = await c.post(f"{llm.LLM_URL}/v1/chat/completions", json={
                    "model": llm.LLM_MODEL, "max_tokens": 40,
                    "messages": [{"role": "user", "content": "Ответь одним словом: столица Франции?"}]})
                j = r.json()
                msg = (j.get("choices") or [{}])[0].get("message", {})
                txt = (msg.get("content") or "").strip() or "(пусто, возможно всё ушло в размышления)"
                tm = j.get("timings") or {}
                speed = f", {tm.get('predicted_per_second', 0):.1f} ток/с" if tm else ""
                add("Текстовая модель: ответ", r.status_code == 200, f"{txt[:80]} за {time.time() - t0:.1f} с{speed}")
                llm_lines.append(f"ответ: {txt[:200]}\nтайминги: {tm}")
                r = await c.post(f"{llm.LLM_URL}/v1/chat/completions", json={
                    "model": llm.LLM_MODEL, "max_tokens": 400,
                    "messages": [{"role": "user", "content": "Найди в интернете курс евро на сегодня."}],
                    "tools": tools.schemas(True, False, False), "tool_choice": "auto"})
                j = r.json()
                tc = ((j.get("choices") or [{}])[0].get("message", {}) or {}).get("tool_calls") or []
                names = [t.get("function", {}).get("name") for t in tc]
                add("Текстовая модель: инструменты", bool(names), f"вызвала: {', '.join(names)}" if names else "модель не вызвала инструмент — интернет и агент работать не будут")
                llm_lines.append(f"tool_calls: {tc or j}"[:1200])
                try:
                    owner = db.get_user(db.owner_id()) or {"id": 0, "username": "admin", "is_admin": 1}
                    sysmsg = llm.system_prompt(owner, True, True, True, [])
                    tdefs = tools.schemas(True, True, True, github=True, owner=True)
                    probe = [{"role": "system", "content": sysmsg}, {"role": "user", "content": "привет"}]
                    n_tok = await llm.count_tokens(probe + [{"role": "user", "content": str(tdefs)}])
                    got, err = "", ""
                    try:
                        async for kind, data in llm.stream_chat(probe, tdefs):
                            if kind == "delta":
                                got += data
                            if len(got) > 60:
                                break
                    except Exception as e:  # noqa: BLE001
                        err = str(e)
                    add("Текстовая модель: запрос как из чата", not err, err[:500] if err else f"работает; системный промт и инструменты занимают около {n_tok} токенов")
                    llm_lines.append(f"chat-like probe: tokens~{n_tok}, error={err!r}, got={got[:80]!r}")
                except Exception as e:  # noqa: BLE001
                    llm_lines.append(f"chat-like probe failed: {e}")
                try:
                    pr = (await c.get(f"{llm.LLM_URL}/props")).json()
                    vis = (pr.get("modalities") or {}).get("vision")
                    add("Текстовая модель: зрение", bool(vis), "понимает картинки" if vis else "mmproj не подключён, картинки в текстовом режиме не работают")
                    n_ctx = (pr.get("default_generation_settings") or {}).get("n_ctx") or 0
                    add("Текстовая модель: контекст", n_ctx >= 16000, f"{n_ctx} токенов на один чат, одновременных чатов: {pr.get('total_slots', '?')}")
                    llm_lines.append(f"modalities: {pr.get('modalities')}, n_ctx: {n_ctx}")
                except Exception as e:  # noqa: BLE001
                    llm_lines.append(f"/props: {e}")
        except Exception as e:  # noqa: BLE001
            add("Текстовая модель: ответ", False, f"{type(e).__name__}: {e}")
    else:
        add("Текстовая модель", False, "llama-server не отвечает")
    sec("Текстовая модель", "\n".join(llm_lines) or "недоступна")

    # --- ComfyUI и воркфлоу
    wf_lines = []
    if await comfy.health():
        info = {}
        try:
            async with httpx.AsyncClient(base_url=comfy.COMFY_URL, timeout=60) as c:
                info = (await c.get("/object_info")).json()
                st = (await c.get("/system_stats")).json()
                q = (await c.get("/queue")).json()
            dev = (st.get("devices") or [{}])[0]
            add("ComfyUI", True, f"узлов: {len(info)}, VRAM свободно {_fmt_gb(dev.get('vram_free', 0))}, в очереди: {len(q.get('queue_pending', []))}")
            wf_lines.append(f"версия: {(st.get('system') or {}).get('comfyui_version')}, устройство: {dev.get('name')}")
        except Exception as e:  # noqa: BLE001
            add("ComfyUI", False, f"{type(e).__name__}: {e}")
        for slot, label in comfy.SLOTS.items():
            wf = comfy.load_slot(slot)
            if wf is None:
                if slot in ("image_edit", "image_gen", "video_i2v", "video_t2v"):
                    add(f"Воркфлоу: {label}", None, "не загружен")
                continue
            problems = []
            b = comfy.describe_bindings(wf)
            if not b["prompt"]:
                problems.append("не найден узел промта")
            if info:
                missing = sorted({n["class_type"] for n in wf.values() if n["class_type"] not in info})
                if missing:
                    problems.append("нет узлов: " + ", ".join(missing[:6]))
                for nid, n in wf.items():
                    spec = (info.get(n["class_type"]) or {}).get("input", {})
                    for k, v in n.get("inputs", {}).items():
                        if isinstance(v, str) and v.lower().endswith((".safetensors", ".gguf", ".ckpt", ".pt")):
                            opts = comfy._parse_combo((spec.get("required") or {}).get(k) or (spec.get("optional") or {}).get(k))
                            if opts and v not in opts:
                                problems.append(f"нет файла модели {v}")
            add(f"Воркфлоу: {label}", not problems, "; ".join(problems) if problems else f"промт → {', '.join(b['prompt'])[:160]}")
            wf_lines.append(f"{slot}: {b}")
    else:
        add("ComfyUI", False, "не отвечает")
    sec("ComfyUI и воркфлоу", "\n".join(wf_lines) or "недоступен")

    # --- песочница и интернет
    if tools.sandbox_ready():
        try:
            ws = tools.ws_dir(0, 0)
            r = await tools._run(ws, "whoami; python3 --version; git --version; (curl -s -m 3 -o /dev/null http://127.0.0.1:8188 && echo 'локальные порты: ОТКРЫТЫ') || echo 'локальные порты: закрыты'", 30)
            open_ports = "ОТКРЫТЫ" in r["output"]
            add("Песочница агента", r["exit_code"] == 0, r["output"].replace("\n", "; ")[:300])
            add("Песочница: доступ к локальным сервисам", None if open_ports else True,
                "команды агента могут обращаться к ComfyUI и модели на этом сервере напрямую. Закрыть: bash install.sh redo sandbox (нужны права на iptables)" if open_ports else "закрыт")
            sec("Песочница", r["output"])
        except Exception as e:  # noqa: BLE001
            add("Песочница агента", False, str(e))
    else:
        add("Песочница агента", False, "не настроена: bash install.sh redo sandbox")
    net = await tools.test_internet()
    add("Интернет агента", net.get("search", "").startswith("ok"), f"поиск: {net.get('search')}; Google: {net.get('google')}; прокси: {mask(net.get('proxy', ''))}")
    sec("Интернет агента", mask(str(net)))

    # --- туннель
    tl = _tail(os.path.join(LOG_DIR, "tunnel.log"), 200)
    reg = tl.count("Registered tunnel connection")
    errs = [l for l in tl.splitlines() if " ERR " in l][-3:]
    if os.path.exists(os.path.join(LOG_DIR, "tunnel.log")):
        add("Туннель Cloudflare", reg > 0 or "sleep" in tl, f"соединений в логе: {reg}" + (f"; последние ошибки: {mask(' | '.join(errs))[:300]}" if errs else ""))

    # --- PDF
    from . import docs

    perr = docs.available()
    add("Сборка PDF", not perr, perr or "работает")

    # --- облако
    cs = cloud.status()
    if cs["enabled"]:
        ok = cs["connected"] and not cs["last_error"] and cs["mode"] == "sync"
        detail = f"база {cs['db']}, задержка {cs['latency_ms']} мс, записей {cs['docs']}" if ok else (cs["last_error"] or ("в облаке данные другого сервера" if cs["mode"] == "conflict" else cs["mode"]))
        add("Облако (MongoDB Atlas)", ok, detail)
        sec("Облако", mask(str(cs)))

    # --- база
    st = db.stats()
    add("База данных", True, f"пользователей {st['users']}, чатов {st['chats']}, сообщений {st['messages']}, задач в работе {st['active_jobs']}")
    errs_db = db.recent_errors()
    sec("База", f"{st}\nпоследние ошибки сообщений:\n" + "\n".join(f"  #{e['id']} [{e['mode']}] {e['error'][:300]}" for e in errs_db))

    # --- настройки и логи
    conf = []
    try:
        with open(os.path.join(ROOT, "config.env"), encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if line and not line.startswith("#") and "=" in line:
                    k, v = line.split("=", 1)
                    if re.search(r"TOKEN|PASSWORD|KEY|PROXY|URI|URL|SECRET|MONGO", k):
                        v = "(задано)" if v else "(пусто)"
                    v = mask(v)
                    conf.append(f"{k}={v}")
    except OSError:
        conf.append("(config.env не найден)")
    sec("config.env (секреты скрыты)", "\n".join(conf))
    sec("Настройки в админке", mask(str({k: (v if k in ("search_provider",) else (f"(задано, {len(v)} симв.)" if v else "")) for k, v in tools.all_settings().items()})))
    for name in ("app", "llm", "comfyui", "tunnel"):
        sec(f"Лог {name} (последние строки)", mask(_tail(os.path.join(LOG_DIR, f"{name}.log"), 60 if name != "tunnel" else 25)))

    failed = [c for c in checks if c["ok"] is False]
    head = f"ОТЧЁТ ДИАГНОСТИКИ AI STUDIO\nпроверок: {len(checks)}, с ошибкой: {len(failed)}\n\n" + "\n".join(
        f"[{'OK' if c['ok'] else ('--' if c['ok'] is None else 'ОШИБКА')}] {c['name']}: {c['detail']}" for c in checks
    )
    return {"checks": checks, "report": head + "\n\n" + "\n\n".join(sections)}


# ---------------- мониторинг ресурсов ----------------

def _cpu_times():
    with open("/proc/stat") as f:
        v = [int(x) for x in f.readline().split()[1:8]]
    return sum(v), v[3] + v[4]


async def monitor(lite: bool = False) -> dict:
    out = {"t": time.time(), "uptime": int(time.time() - STARTED)}
    try:
        t1, i1 = _cpu_times()
        await asyncio.sleep(0.25)
        t2, i2 = _cpu_times()
        out["cpu"] = {"pct": round(100 * (1 - (i2 - i1) / max(1, t2 - t1))), "cores": os.cpu_count(), "load": [round(x, 1) for x in os.getloadavg()]}
    except Exception:  # noqa: BLE001
        out["cpu"] = None
    try:
        mem = {}
        with open("/proc/meminfo") as f:
            for line in f:
                k, v = line.split(":", 1)
                mem[k] = int(v.split()[0]) * 1024
        out["ram"] = {"total": mem["MemTotal"], "used": mem["MemTotal"] - mem["MemAvailable"]}
    except Exception:  # noqa: BLE001
        out["ram"] = None
    du = shutil.disk_usage(WS)
    out["disk"] = {"total": du.total, "used": du.used}
    gpus = []
    code, txt = await _sh("nvidia-smi --query-gpu=name,memory.used,memory.total,utilization.gpu,temperature.gpu,power.draw --format=csv,noheader,nounits", 6)
    if code == 0:
        for line in txt.splitlines():
            p = [x.strip() for x in line.split(",")]
            if len(p) >= 5:
                def num(x):
                    try:
                        return float(x)
                    except ValueError:
                        return 0
                gpus.append({"name": p[0], "mem_used": num(p[1]) * 1048576, "mem_total": num(p[2]) * 1048576, "util": num(p[3]), "temp": num(p[4]), "power": num(p[5]) if len(p) > 5 else 0})
    out["gpus"] = gpus
    procs = []
    code, txt = (1, "") if lite else await _sh("nvidia-smi --query-compute-apps=pid,used_memory,name --format=csv,noheader,nounits", 6)
    if code == 0:
        for line in txt.splitlines():
            p = [x.strip() for x in line.split(",")]
            if len(p) >= 3 and p[1].replace(".", "").isdigit():
                name = "Текстовая модель" if "llama" in p[2] else ("Фото и видео (ComfyUI)" if "python" in p[2] else os.path.basename(p[2]))
                procs.append({"name": name, "mem": float(p[1]) * 1048576})
    out["gpu_procs"] = procs
    out["queues"] = {"text": sched.text.stats(), "media": sched.media.stats(), **({"agent": sched.agent.stats()} if llm.SPLIT else {})}
    if lite:
        out["active_n"] = db.q1("SELECT COUNT(*) n FROM messages WHERE role='assistant' AND status IN ('queued','running')")["n"]
        return out
    services = []
    sv = os.path.join(ROOT, "venv", "bin", "supervisorctl")
    if os.path.exists(sv):
        code, txt = await _sh(f'"{sv}" -c "{ROOT}/supervisord.conf" status', 6)
        for line in txt.splitlines():
            p = line.split(None, 2)
            if len(p) >= 2:
                services.append({"name": p[0], "state": p[1], "info": p[2] if len(p) > 2 else ""})
    out["services"] = services
    slots = None
    try:
        async with httpx.AsyncClient(timeout=3) as c:
            r = await c.get(f"{llm.LLM_URL}/slots")
            if r.status_code == 200:
                sl = r.json()
                slots = {"total": len(sl), "busy": sum(1 for x in sl if x.get("is_processing"))}
            else:
                pr = (await c.get(f"{llm.LLM_URL}/props")).json()
                slots = {"total": pr.get("total_slots", 0), "busy": None}
    except Exception:  # noqa: BLE001
        pass
    out["llm"] = slots
    queue = None
    try:
        async with httpx.AsyncClient(base_url=comfy.COMFY_URL, timeout=3) as c:
            q = (await c.get("/queue")).json()
            queue = {"running": len(q.get("queue_running", [])), "pending": len(q.get("queue_pending", []))}
    except Exception:  # noqa: BLE001
        pass
    out["comfy"] = queue
    out["db"] = db.stats()
    out["active"] = db.q("SELECT u.username, m.mode, m.status FROM messages m JOIN chats c ON c.id=m.chat_id JOIN users u ON u.id=c.user_id WHERE m.status IN ('queued','running') AND m.role='assistant' ORDER BY m.id")
    return out
