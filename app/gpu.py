"""Режимы распределения видеокарты между текстовой моделью и фото/видео.

media   — эксперты текстовой модели в оперативной памяти, видеокарта свободна под фото и видео (по умолчанию);
balance — половина экспертов на видеокарте;
text    — текстовая модель целиком на видеокарте: быстрее всего, но фото и видео отключены.
Смена режима перезапускает текстовую модель (1–2 минуты). Если модель в новом режиме не поднялась,
режим автоматически возвращается к прежнему.
"""
import asyncio
import logging
import os

from . import db, llm

log = logging.getLogger("uvicorn.error")
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
FILE = os.path.join(db.DATA_DIR, "llm_profile")
PROFILES = ("media", "balance", "text")
_state = {"switching": False, "error": ""}


def current() -> str:
    try:
        with open(FILE, encoding="utf-8") as f:
            p = f.read().strip()
        return p if p in PROFILES else "media"
    except OSError:
        return "media"


def status() -> dict:
    return {"profile": current(), "switching": _state["switching"], "error": _state["error"]}


def _write(p: str):
    with open(FILE, "w", encoding="utf-8") as f:
        f.write(p)


async def _restart():
    sv = os.path.join(ROOT, "venv", "bin", "supervisorctl")
    if not os.path.exists(sv):
        raise RuntimeError("supervisor не найден: режим меняется только на установленном сервере")
    p = await asyncio.create_subprocess_exec(sv, "-c", os.path.join(ROOT, "supervisord.conf"), "restart", "llm",
                                             stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT)
    out, _ = await asyncio.wait_for(p.communicate(), 120)
    if p.returncode != 0:
        raise RuntimeError(out.decode(errors="replace")[-300:])


def _start_wait(default: int) -> int:
    """Большая модель грузится с диска десятки минут: ждать можно дольше, чем по умолчанию (LLM_START_WAIT, секунды)."""
    try:
        return max(default, int(os.environ.get("LLM_START_WAIT", "0") or 0))
    except ValueError:
        return default


def _log_size() -> int:
    try:
        return os.path.getsize(os.path.join(ROOT, "logs", "llm.log"))
    except OSError:
        return 0


def _starts_since(pos: int) -> int:
    """Сколько раз модель запускалась с момента переключения: три запуска подряд без ответа — она падает, ждать дальше незачем."""
    try:
        with open(os.path.join(ROOT, "logs", "llm.log"), "rb") as f:
            if _log_size() < pos:
                pos = 0   # лог перевернулся
            f.seek(pos)
            return f.read().count(b"\nllama-server ")
    except OSError:
        return 0


async def _wait_healthy(seconds: int) -> bool:
    pos = _log_size()
    await asyncio.sleep(4)   # прежний процесс ещё может отвечать, пока его останавливают
    for _ in range(_start_wait(seconds) // 3):
        await asyncio.sleep(3)
        if await llm.health():
            return True
        if _starts_since(pos) >= 3:
            log.warning("модель падает при запуске (три попытки подряд) — не жду")
            return False
    return False


async def _switch(new: str, old: str):
    try:
        _write(new)
        await _restart()
        if await _wait_healthy(300):
            _state["error"] = ""
            return
        log.warning("gpu profile %s: модель не поднялась, возвращаю %s", new, old)
        _write(old)
        await _restart()
        await _wait_healthy(300)
        _state["error"] = f"В режиме «{new}» модель не запустилась (скорее всего, не хватило видеопамяти). Возвращён прежний режим."
    except Exception as e:  # noqa: BLE001
        _write(old)
        _state["error"] = f"Не удалось переключить: {str(e)[:300]}"
    finally:
        _state["switching"] = False
        llm._ctx_cache.update(t=0, n=0)


# ---------------- размер контекста ----------------
CTX_FILE = os.path.join(db.DATA_DIR, "llm_ctx")
# контекст на один чат: 128k–256k (как в config.env); по умолчанию 128k
CTX_OPTIONS = (131072, 163840, 196608, 229376, 262144)
CTX_DEFAULT = 131072
LOG = os.path.join(ROOT, "logs", "llm.log")


async def effective_ctx(live: int | None = None) -> int:
    """Выбранный размер; если его не выбирали в Админке — тот, с которым модель реально запущена."""
    if os.path.exists(CTX_FILE):
        return current_ctx()
    live = live if live is not None else await llm.ctx_size()
    return live or current_ctx()


def current_ctx() -> int:
    try:
        with open(CTX_FILE, encoding="utf-8") as f:
            v = int(f.read().strip())
            if v >= 4096:
                return v
    except (OSError, ValueError):
        pass
    try:
        return int(os.environ.get("ARCHITECT_CTX") or os.environ.get("QWEN_CTX", str(CTX_DEFAULT)))
    except ValueError:
        return CTX_DEFAULT


def _write_ctx(v: int):
    with open(CTX_FILE, "w", encoding="utf-8") as f:
        f.write(str(v))


def kv_from_log() -> dict:
    """Сколько видеопамяти занимает контекст — по строкам, которые llama-server пишет при запуске.
    Возвращает МиБ на один токен (с учётом всех одновременных чатов) или пусто, если в логе этого нет."""
    import re
    try:
        with open(LOG, "rb") as f:
            f.seek(0, 2)
            f.seek(max(0, f.tell() - 3_000_000))
            text = f.read().decode("utf-8", "replace")
    except OSError:
        return {}
    start = text.rfind("Режим видеокарты:")
    if start >= 0:
        text = text[start:]
    total, cells = 0.0, 0
    for m in re.finditer(r"kv[_ ]?(?:self|cache)[^\n]*?size\s*=\s*([\d.]+)\s*MiB\s*\(\s*(\d+)\s*cells", text, re.I):
        total += float(m.group(1))
        cells = max(cells, int(m.group(2)))
    if not total or not cells:
        return {}
    return {"mib_total": round(total), "cells": cells, "mib_per_cell": total / cells}


async def gpu_mem() -> dict:
    try:
        p = await asyncio.create_subprocess_exec("nvidia-smi", "--query-gpu=memory.used,memory.total", "--format=csv,noheader,nounits",
                                                 stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL)
        out, _ = await asyncio.wait_for(p.communicate(), 6)
        used, total = (int(x.strip()) for x in out.decode().splitlines()[0].split(","))
        return {"used": used, "total": total, "free": total - used}
    except Exception:  # noqa: BLE001
        return {}


async def ctx_train() -> int:
    try:
        import httpx
        async with httpx.AsyncClient(timeout=4) as c:
            d = (await c.get(f"{llm.LLM_URL}/v1/models")).json()
        return int(((d.get("data") or [{}])[0].get("meta") or {}).get("n_ctx_train") or 0)
    except Exception:  # noqa: BLE001
        return 0


async def ctx_info() -> dict:
    try:
        par = max(1, int(os.environ.get("ARCHITECT_PARALLEL") or os.environ.get("QWEN_PARALLEL", "3") or 3))
    except ValueError:
        par = 3
    live = await llm.ctx_size()
    cur = await effective_ctx(live)
    try:
        kv = kv_from_log()
    except Exception:  # noqa: BLE001
        kv = {}  # без расчёта памяти выбор всё равно работает
    mem, train = await gpu_mem(), await ctx_train()
    opts = []
    try:
        cap = int(os.environ.get("LLM_CTX_MAX", "262144") or 262144)
    except ValueError:
        cap = 262144
    for v in CTX_OPTIONS:
        if (train and v > train) or (cap and v > cap):
            continue
        o = {"ctx": v, "pages": round(v * 2.4 / 1800)}
        if kv:
            need = kv["mib_per_cell"] * v * par
            o["mib"] = round(need)
            o["delta"] = round(need - kv["mib_per_cell"] * cur * par)
            if mem:
                # 3 ГБ запаса: рабочие буферы модели и пики при генерации видео
                o["fits"] = o["delta"] <= mem["free"] - 3072
        opts.append(o)
    if kv:
        kv = dict(kv, mib_now=round(kv["mib_per_cell"] * cur * par))
    return {"ctx": cur, "live": live, "parallel": par, "train": train, "kv": kv, "gpu": mem, "options": opts,
            "switching": _state["switching"], "error": _state["error"]}


async def _switch_ctx(new: int, old: int):
    try:
        _write_ctx(new)
        await _restart()
        if await _wait_healthy(420):
            _state["error"] = ""
            return
        log.warning("context %s: модель не поднялась, возвращаю %s", new, old)
        _write_ctx(old)
        await _restart()
        await _wait_healthy(420)
        _state["error"] = f"С контекстом {new // 1024}k модель не запустилась (скорее всего, не хватило видеопамяти). Возвращено {old // 1024}k."
    except Exception as e:  # noqa: BLE001
        _write_ctx(old)
        _state["error"] = f"Не удалось сменить контекст: {str(e)[:300]}"
    finally:
        _state["switching"] = False
        llm._ctx_cache.update(t=0, n=0)


def switch_ctx(new: int, old: int):
    if new not in CTX_OPTIONS:
        raise ValueError("Нет такого размера")
    if _state["switching"]:
        raise RuntimeError("Переключение уже идёт")
    if new == old:
        return
    _state.update(switching=True, error="")
    asyncio.create_task(_switch_ctx(new, old))


def switch(new: str):
    if new not in PROFILES:
        raise ValueError("Нет такого режима")
    if _state["switching"]:
        raise RuntimeError("Переключение уже идёт")
    old = current()
    if new == old:
        return
    _state.update(switching=True, error="")
    asyncio.create_task(_switch(new, old))
