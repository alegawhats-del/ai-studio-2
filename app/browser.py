"""Браузер для агента: настоящий Firefox (Camoufox / Camoucat) без окна, одна вкладка на чат.

Агент открывает страницы, кликает, вводит текст, листает, смотрит скриншоты (модель со зрением видит картинку)
и читает текст страницы. Сессия живёт, пока агент ей пользуется: после BROWSER_IDLE секунд простоя закрывается сама.

Движок: camoucat → camoufox (старое имя) → обычный Playwright (firefox, потом chromium), что найдётся первым.
"""
import asyncio
import base64
import logging
import os
import time
from urllib.parse import urlparse

from . import tools

log = logging.getLogger("aistudio.browser")

IDLE = int(os.environ.get("BROWSER_IDLE", "600"))
MAX_SESSIONS = int(os.environ.get("BROWSER_MAX", "3"))
TEXT_LIMIT = 7000
REFS_LIMIT = 80

_sessions: dict[int, dict] = {}
_lock = asyncio.Lock()
_reaper = None

# нумерует видимые ссылки, кнопки и поля: модель кликает по номеру, а не угадывает селекторы
REFS_JS = r"""
() => {
  document.querySelectorAll('[data-ai-ref]').forEach(e => e.removeAttribute('data-ai-ref'));
  const sel = 'a[href], button, input:not([type=hidden]), textarea, select, [role=button], [role=link], [role=tab], [role=menuitem], [onclick], summary, label[for]';
  const out = [];
  let n = 0;
  for (const e of document.querySelectorAll(sel)) {
    const r = e.getBoundingClientRect();
    const st = getComputedStyle(e);
    if (r.width < 2 || r.height < 2 || st.visibility === 'hidden' || st.display === 'none') continue;
    n += 1;
    e.setAttribute('data-ai-ref', String(n));
    const tag = e.tagName.toLowerCase();
    const kind = tag === 'a' ? 'ссылка' : tag === 'input' ? ('поле ' + (e.type || 'text')) : tag === 'textarea' ? 'поле текста' : tag === 'select' ? 'список' : 'кнопка';
    let label = (e.innerText || e.value || e.placeholder || e.getAttribute('aria-label') || e.title || e.name || '').replace(/\s+/g, ' ').trim().slice(0, 80);
    const href = tag === 'a' ? (e.getAttribute('href') || '').slice(0, 120) : '';
    out.push(`[${n}] ${kind}: ${label}` + (href ? `  → ${href}` : '') + (r.top > innerHeight ? '  (ниже экрана)' : ''));
    if (out.length >= %d) break;
  }
  return out.join('\n');
}
""" % REFS_LIMIT

TEXT_JS = "() => (document.body ? document.body.innerText : '').replace(/\\n{3,}/g, '\\n\\n')"


def _proxy():
    p = (os.environ.get("BROWSER_PROXY") or tools.cfg("proxy_url") or "").strip()
    if not p:
        return None
    u = urlparse(p)
    out = {"server": f"{u.scheme}://{u.hostname}:{u.port}"}
    if u.username:
        out["username"] = u.username
        out["password"] = u.password or ""
    return out


def engine_name() -> str:
    for mod in ("camoucat", "camoufox"):
        try:
            __import__(mod)
            return mod
        except Exception:  # noqa: BLE001
            pass
    try:
        __import__("playwright")
        return "playwright"
    except Exception:  # noqa: BLE001
        return ""


def available() -> bool:
    return os.environ.get("BROWSER", "1") != "0" and bool(engine_name())


async def _launch():
    """Возвращает (менеджер, браузер). Менеджер закрывается при закрытии сессии."""
    proxy = _proxy()
    eng = engine_name()
    if eng in ("camoucat", "camoufox"):
        try:
            mod = __import__(f"{eng}.async_api", fromlist=["x"])
            cls = getattr(mod, "AsyncCamoucat", None) or getattr(mod, "AsyncCamoufox")
            kw = {"headless": True, "humanize": False}
            if proxy:
                kw["proxy"] = proxy
                kw["geoip"] = True
            mgr = cls(**kw)
            browser = await mgr.__aenter__()
            return mgr, browser
        except Exception as e:  # noqa: BLE001
            # Camoufox не скачан или не запустился — пробуем обычный Playwright
            log.warning("camoufox launch failed, falling back to playwright: %r", e)
    from playwright.async_api import async_playwright

    mgr = async_playwright()
    pw = await mgr.__aenter__()
    last = None
    for name in ("firefox", "chromium"):
        try:
            browser = await getattr(pw, name).launch(headless=True, proxy=proxy)
            return mgr, browser
        except Exception as e:  # noqa: BLE001
            last = e
    await mgr.__aexit__(None, None, None)
    raise RuntimeError(f"Браузер не запускается: {last}")


async def _close(s: dict):
    try:
        await s["browser"].close()
    except Exception:  # noqa: BLE001
        pass
    try:
        await s["mgr"].__aexit__(None, None, None)
    except Exception:  # noqa: BLE001
        pass


async def _reap():
    while True:
        await asyncio.sleep(30)
        now = time.time()
        # не закрываем, пока человек смотрит в панели или управляет сам
        for cid in [c for c, s in _sessions.items() if now - s["used"] > IDLE and not s.get("viewers") and not s.get("human") and not s.get("handoff")]:
            s = _sessions.pop(cid, None)
            if s:
                await _close(s)


async def _session(chat_id: int) -> dict:
    global _reaper
    async with _lock:
        s = _sessions.get(chat_id)
        if s and not s["page"].is_closed():
            s["used"] = time.time()
            return s
        if s:
            await _close(s)
            _sessions.pop(chat_id, None)
        while len(_sessions) >= MAX_SESSIONS:  # освобождаем самый давний (кроме тех, где человек)
            free = [c for c in _sessions if not _sessions[c].get("viewers") and not _sessions[c].get("human")] or list(_sessions)
            old = min(free, key=lambda c: _sessions[c]["used"])
            await _close(_sessions.pop(old))
        mgr, browser = await _launch()
        ctx = await browser.new_context(viewport={"width": 1366, "height": 860}, locale="ru-RU") if hasattr(browser, "new_context") else browser
        page = await ctx.new_page()
        page.set_default_timeout(20000)
        s = {"mgr": mgr, "browser": browser, "page": page, "used": time.time(), "viewers": 0, "human": False, "handoff": "",
             "released": asyncio.Event()}
        _sessions[chat_id] = s
        if _reaper is None or _reaper.done():
            _reaper = asyncio.create_task(_reap())
        return s


async def close_chat(chat_id: int):
    s = _sessions.pop(chat_id, None)
    if s:
        await _close(s)


def _check_url(url: str, allow_local: bool) -> str:
    url = (url or "").strip()
    if not url:
        raise RuntimeError("Нужна ссылка")
    if "://" not in url:
        url = "https://" + url
    u = urlparse(url)
    if u.scheme not in ("http", "https"):
        raise RuntimeError("Открываю только http и https")
    if not allow_local and tools._is_private_host(u.hostname or ""):
        raise RuntimeError("Адреса внутри сервера (localhost, внутренняя сеть) открывает только главный администратор с включённым полным доступом к серверу")
    return url


async def _locate(page, args):
    ref = str(args.get("ref") or "").strip()
    if ref:
        loc = page.locator(f'[data-ai-ref="{ref}"]')
        if await loc.count():
            return loc.first
        raise RuntimeError(f"Нет элемента [{ref}] — страница поменялась. Вызови browser с action=look, чтобы получить новые номера")
    sel = (args.get("selector") or "").strip()
    if sel:
        return page.locator(sel).first
    text = (args.get("text") or "").strip()
    if text:
        return page.get_by_text(text, exact=False).first
    raise RuntimeError("Укажи ref (номер элемента из списка), selector или text")


async def _snapshot(page, with_text: bool = True) -> str:
    try:
        await page.wait_for_load_state("domcontentloaded", timeout=8000)
    except Exception:  # noqa: BLE001
        pass
    title = ""
    try:
        title = await page.title()
    except Exception:  # noqa: BLE001
        pass
    refs = ""
    try:
        refs = await page.evaluate(REFS_JS)
    except Exception:  # noqa: BLE001
        pass
    out = f"Адрес: {page.url}\nЗаголовок: {title}\n"
    if with_text:
        try:
            text = (await page.evaluate(TEXT_JS)).strip()
        except Exception:  # noqa: BLE001
            text = ""
        out += "\nТекст страницы:\n" + (text[:TEXT_LIMIT] + ("\n…(текст обрезан, листай scroll или ищи find)" if len(text) > TEXT_LIMIT else "") if text else "(пусто)") + "\n"
    out += "\nЭлементы (кликай по номеру: action=click, ref=N):\n" + (refs or "(нет)")
    return out


async def _shot(page, ws: str, full: bool = False):
    png = await page.screenshot(full_page=full, type="png")
    os.makedirs(os.path.join(ws, "screenshots"), exist_ok=True)
    name = f"screenshots/browser-{int(time.time())}.png"
    with open(os.path.join(ws, name), "wb") as f:
        f.write(png)
    return name, {"mime": "image/png", "b64": base64.b64encode(png).decode()}


async def run(args: dict, ws: str, chat_id: int, allow_local: bool):
    """Выполнить действие. Возвращает (текст для модели, meta), meta может содержать _image со скриншотом."""
    action = (args.get("action") or "look").strip().lower()
    if action == "close":
        await close_chat(chat_id)
        return "Браузер закрыт.", {"action": action}
    s = await _session(chat_id)
    page = s["page"]
    meta = {"action": action}
    note = ""
    if s.get("human") and action not in ("handoff", "ask_human"):
        # браузером сейчас управляет человек в панели: ждём, пока он отдаст управление
        t0 = time.time()
        while s.get("human") and time.time() - t0 < 600:
            await asyncio.sleep(1)
        if s.get("human"):
            raise RuntimeError("Браузером уже 10 минут управляет пользователь. Не трогай браузер: спроси в ответе, закончил ли он.")
        note = "Пока ты ждал, браузером управлял пользователь — страница могла измениться.\n"
        page = s["page"]
    if action in ("handoff", "ask_human"):
        ask = str(args.get("value") or args.get("text") or "Помоги в браузере").strip()[:300]
        s["handoff"] = ask
        s["released"].clear()
        try:
            await asyncio.wait_for(s["released"].wait(), 900)
        except asyncio.TimeoutError:
            s["handoff"] = ""
            raise RuntimeError("Пользователь не взял браузер за 15 минут. Напиши в ответе, что нужно сделать вручную.")
        s["handoff"] = ""
        s["used"] = time.time()
        return "Пользователь сделал, что ты просил, и отдал браузер.\n" + await _snapshot(s["page"]), dict(meta, url=s["page"].url, ask=ask)
    if action in ("open", "goto"):
        raw = str(args.get("url") or "").strip()
        local = raw and "://" not in raw and raw.lower().endswith((".html", ".htm")) and os.path.isfile(tools.safe_path(ws, raw))
        # свой файл из рабочей папки (сайт, который агент только что сверстал) — открываем прямо с диска
        url = "file://" + tools.safe_path(ws, raw) if local else _check_url(raw, allow_local)
        resp = await page.goto(url, wait_until="domcontentloaded", timeout=45000)
        try:
            await page.wait_for_load_state("networkidle", timeout=6000)
        except Exception:  # noqa: BLE001
            pass
        meta.update(url=page.url, status=resp.status if resp else None)
        text = (f"Код ответа: {resp.status}\n" if resp else "") + await _snapshot(page)
    elif action == "click":
        loc = await _locate(page, args)
        await loc.click(timeout=15000)
        await page.wait_for_timeout(900)
        text = "Нажал.\n" + await _snapshot(page)
    elif action in ("type", "fill"):
        loc = await _locate(page, args)
        await loc.fill(str(args.get("value") or ""), timeout=15000)
        if args.get("submit"):
            await loc.press("Enter")
            await page.wait_for_timeout(1200)
        text = "Ввёл текст.\n" + await _snapshot(page, with_text=bool(args.get("submit")))
    elif action == "select":
        loc = await _locate(page, args)
        await loc.select_option(label=str(args.get("value") or ""))
        text = "Выбрал.\n" + await _snapshot(page, with_text=False)
    elif action == "scroll":
        dy = 700 if (args.get("value") or "down") != "up" else -700
        await page.mouse.wheel(0, dy)
        await page.wait_for_timeout(500)
        text = await _snapshot(page)
    elif action == "back":
        await page.go_back()
        text = await _snapshot(page)
    elif action == "find":
        q = str(args.get("value") or args.get("text") or "").strip().lower()
        full = (await page.evaluate(TEXT_JS)) or ""
        hits = [ln.strip() for ln in full.splitlines() if q and q in ln.lower()][:40]
        text = f"Строки с «{q}»:\n" + ("\n".join(hits) if hits else "не найдено")
    elif action == "viewport":
        # размер окна, чтобы посмотреть сайт как на телефоне (390x844) или на большом экране (1440x900)
        raw = str(args.get("value") or "1366x860").lower().replace("×", "x").replace(" ", "")
        try:
            w, h = (int(x) for x in raw.split("x", 1))
        except ValueError:
            raise RuntimeError("Размер окна: ШИРИНАxВЫСОТА, например 390x844")
        w, h = max(320, min(2560, w)), max(480, min(2000, h))
        await page.set_viewport_size({"width": w, "height": h})
        await page.wait_for_timeout(400)
        text = f"Окно {w}×{h}.\n" + await _snapshot(page, with_text=False)
    elif action == "wait":
        await page.wait_for_timeout(min(15000, int(args.get("value") or 2000)))
        text = await _snapshot(page)
    elif action == "eval":
        res = await page.evaluate(str(args.get("value") or "null"))
        text = f"Результат JavaScript:\n{str(res)[:6000]}"
    elif action == "screenshot":
        name, img = await _shot(page, ws, bool(args.get("full")))
        meta.update(path=name, _image=img)
        text = f"Скриншот сохранён в {name} и показан в следующем сообщении.\nАдрес: {page.url}"
    else:  # look
        text = await _snapshot(page)
    s["used"] = time.time()
    if page.url.startswith("file://"):
        from urllib.parse import unquote
        p = os.path.realpath(unquote(page.url[7:]).split("#")[0].split("?")[0])
        if not p.startswith(os.path.realpath(ws) + os.sep):
            await page.goto("about:blank")
            raise RuntimeError("С диска открываются только файлы из рабочей папки")
    meta["url"] = page.url
    return note + text, meta


# ---------------- живой просмотр в панели и управление человеком ----------------

def get(chat_id: int):
    s = _sessions.get(chat_id)
    return s if s and not s["page"].is_closed() else None


async def ensure(chat_id: int) -> dict:
    return await _session(chat_id)


def live_state(chat_id: int) -> dict:
    s = get(chat_id)
    if not s:
        return {"t": "state", "open": False}
    vp = s["page"].viewport_size or {"width": 1366, "height": 860}
    return {"t": "state", "open": True, "url": s["page"].url, "human": bool(s.get("human")), "handoff": s.get("handoff") or "",
            "w": vp["width"], "h": vp["height"]}


async def frame(chat_id: int, quality: int = 60):
    s = get(chat_id)
    if not s:
        return None
    try:
        return await s["page"].screenshot(type="jpeg", quality=quality, timeout=4000, animations="allow")
    except Exception:  # noqa: BLE001
        return None


def take(chat_id: int, on: bool):
    s = get(chat_id)
    if not s:
        return
    s["human"] = bool(on)
    s["used"] = time.time()
    if not on:
        s["released"].set()


async def human_input(chat_id: int, m: dict, ws: str, allow_local: bool):
    """Действие человека из панели. Кликать и печатать можно только когда он взял управление; адрес и назад — всегда."""
    t = m.get("t")
    if t in ("goto", "back", "forward", "reload"):
        s = await _session(chat_id)
        page = s["page"]
        if t == "goto":
            raw = str(m.get("url") or "").strip()
            local = raw and "://" not in raw and raw.lower().endswith((".html", ".htm")) and os.path.isfile(tools.safe_path(ws, raw))
            url = "file://" + tools.safe_path(ws, raw) if local else _check_url(raw, allow_local)
            await page.goto(url, wait_until="domcontentloaded", timeout=45000)
        elif t == "back":
            await page.go_back(timeout=15000)
        elif t == "forward":
            await page.go_forward(timeout=15000)
        else:
            await page.reload(timeout=30000)
        s["used"] = time.time()
        return
    s = get(chat_id)
    if not s or not s.get("human"):
        return
    page = s["page"]
    s["used"] = time.time()
    if t == "click":
        await page.mouse.click(float(m.get("x", 0)), float(m.get("y", 0)), button="right" if m.get("b") == 2 else "left",
                               click_count=2 if m.get("dbl") else 1)
    elif t == "move":
        await page.mouse.move(float(m.get("x", 0)), float(m.get("y", 0)))
    elif t == "wheel":
        await page.mouse.wheel(0, max(-3000, min(3000, float(m.get("dy", 0)))))
    elif t == "text":
        await page.keyboard.type(str(m.get("text", ""))[:2000])
    elif t == "key":
        key = str(m.get("key", ""))[:40]
        if key:
            await page.keyboard.press(key)
