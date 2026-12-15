"""Поиск по коду рабочей папки: карта репозитория, точный поиск и поиск по смыслу.

  repo_map(ws)          — сжатая карта: файлы → классы и функции с сигнатурами. Кладётся в контекст агента,
                          чтобы он сразу видел устройство проекта и шёл в нужный файл, а не читал всё подряд.
  search(ws, query)     — инструмент search_code: точные совпадения (ripgrep) + куски кода, близкие по смыслу
                          (эмбеддинги от маленькой модели на своём llama-server, EMBED_URL).

Индекс эмбеддингов лежит в data/codeindex.sqlite и обновляется сам: при каждом поиске переиндексируются только
изменённые файлы. Нет модели эмбеддингов — работает точный поиск и карта.
"""
import asyncio
import math
import os
import re
import shutil
import sqlite3
import struct
import time

import httpx

DATA = os.environ.get("AISTUDIO_DATA", os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "data"))
DB_PATH = os.path.join(DATA, "codeindex.sqlite")
EMBED_URL = os.environ.get("EMBED_URL", "").strip().rstrip("/")
EMBED_MODEL = os.environ.get("EMBED_MODEL", "embed")
QUERY_PREFIX = os.environ.get("EMBED_QUERY_PREFIX", "Instruct: Given a question about a codebase, retrieve the code that answers it\nQuery: ")
MAP_CHARS = int(os.environ.get("REPO_MAP_CHARS", "6000"))
MAX_FILES = 6000
MAX_FILE_BYTES = 400_000
CHUNK_LINES = 60
CHUNK_CHARS = 2000
EMBED_BATCH = 32
INDEX_PER_CALL = int(os.environ.get("EMBED_INDEX_PER_CALL", "1500"))  # сколько кусков индексировать за один поиск

SKIP_DIRS = {".git", "node_modules", "venv", ".venv", "__pycache__", "dist", "build", ".next", ".nuxt", "coverage",
             ".cache", "screenshots", ".idea", ".vscode", "target", "vendor", ".mypy_cache", ".pytest_cache", ".ruff_cache"}
CODE_EXT = {".py", ".js", ".jsx", ".ts", ".tsx", ".mjs", ".cjs", ".vue", ".svelte", ".go", ".rs", ".java", ".kt", ".php",
            ".rb", ".cs", ".c", ".h", ".cpp", ".hpp", ".swift", ".sh", ".sql"}
TEXT_EXT = CODE_EXT | {".md", ".yml", ".yaml", ".toml", ".json", ".html", ".css", ".scss", ".env.example", ".ini", ".conf", ".txt"}
ENTRY = ("main.", "app.", "server.", "index.", "manage.py", "wsgi.", "asgi.", "routes", "api.")

PY_SYM = re.compile(r"^(?P<ind>[ \t]*)(?:async[ \t]+)?(?P<kind>def|class)[ \t]+(?P<name>\w+)[ \t]*(?P<sig>\([^)]*\))?")
JS_SYM = [
    re.compile(r"^(?P<ind>[ \t]*)(?:export[ \t]+)?(?:default[ \t]+)?(?:async[ \t]+)?function\*?[ \t]+(?P<name>\w+)[ \t]*(?P<sig>\([^)]*\))"),
    re.compile(r"^(?P<ind>[ \t]*)(?:export[ \t]+)?(?:default[ \t]+)?class[ \t]+(?P<name>\w+)"),
    re.compile(r"^(?P<ind>[ \t]*)(?:export[ \t]+)?(?:const|let|var)[ \t]+(?P<name>\w+)[ \t]*(?::[^=]+)?=[ \t]*(?:async[ \t]*)?(?P<sig>\([^)]*\)|\w+)[ \t]*=>"),
    re.compile(r"^(?P<ind>[ \t]*)(?:export[ \t]+)?(?:interface|type)[ \t]+(?P<name>\w+)"),
    re.compile(r"^(?P<ind>[ \t]*)(?:app|router|api)\.(?P<name>get|post|put|patch|delete)\((?P<sig>['\"][^'\"]+['\"])"),
]
PY_ROUTE = re.compile(r"^[ \t]*@\w+\.(get|post|put|patch|delete|websocket)\((['\"][^'\"]+['\"])")


def _files(ws: str):
    root = os.path.realpath(ws)
    out = []
    for d, dirs, files in os.walk(root):
        dirs[:] = sorted(x for x in dirs if x not in SKIP_DIRS and not x.startswith("."))
        for f in sorted(files):
            ext = os.path.splitext(f)[1].lower()
            if ext not in TEXT_EXT and not f.endswith(".env.example"):
                continue
            p = os.path.join(d, f)
            try:
                st = os.stat(p)
            except OSError:
                continue
            if st.st_size > MAX_FILE_BYTES or os.path.islink(p):
                continue
            out.append((os.path.relpath(p, root), st.st_mtime, st.st_size))
            if len(out) >= MAX_FILES:
                return out
    return out


def _read(ws: str, rel: str) -> str:
    try:
        with open(os.path.join(ws, rel), encoding="utf-8", errors="replace") as f:
            return f.read()
    except OSError:
        return ""


def _symbols(rel: str, text: str) -> list[tuple[int, int, str]]:
    """(номер строки, уровень вложенности, подпись) для классов, функций и маршрутов."""
    ext = os.path.splitext(rel)[1].lower()
    out = []
    lines = text.splitlines()
    if ext == ".py":
        route = None
        for i, ln in enumerate(lines, 1):
            m = PY_ROUTE.match(ln)
            if m:
                route = f"{m.group(1).upper()} {m.group(2)}"
                continue
            m = PY_SYM.match(ln)
            if not m:
                continue
            depth = len(m.group("ind").expandtabs(4)) // 4
            if depth > 1:
                continue
            sig = (m.group("sig") or "")
            sig = re.sub(r"\s+", " ", sig)[:90]
            label = f"{m.group('kind')} {m.group('name')}{sig}" + (f"   [{route}]" if route else "")
            route = None
            out.append((i, depth, label))
    elif ext in (".js", ".jsx", ".ts", ".tsx", ".mjs", ".cjs", ".vue", ".svelte"):
        for i, ln in enumerate(lines, 1):
            for rx in JS_SYM:
                m = rx.match(ln)
                if m:
                    depth = len(m.group("ind").expandtabs(2)) // 2
                    if depth > 1:
                        break
                    sig = re.sub(r"\s+", " ", (m.groupdict().get("sig") or ""))[:90]
                    name = m.group("name")
                    if name in ("get", "post", "put", "patch", "delete"):
                        out.append((i, depth, f"{name.upper()} {sig}"))
                    else:
                        out.append((i, depth, f"{name}{sig}"))
                    break
    return out


_map_cache: dict[str, tuple[float, str]] = {}


def repo_map(ws: str, budget: int = MAP_CHARS) -> str:
    """Карта кода. Пусто, если в папке нет кода. Кеш до изменения любого файла."""
    if not ws or not os.path.isdir(ws):
        return ""
    files = [f for f in _files(ws) if os.path.splitext(f[0])[1].lower() in CODE_EXT]
    if not files:
        return ""
    stamp = max(f[1] for f in files) + len(files)
    hit = _map_cache.get(ws)
    if hit and hit[0] == stamp:
        return hit[1]

    def rank(f):
        rel = f[0]
        base = os.path.basename(rel).lower()
        return (0 if base.startswith(ENTRY) else 1, rel.count("/"), rel)

    blocks, used, rest = [], 0, []
    for rel, _, size in sorted(files, key=rank):
        syms = _symbols(rel, _read(ws, rel))
        lines = [rel + (f"  ({size // 1024} КБ)" if size > 20_000 else "")]
        for ln, depth, label in syms[:40]:
            lines.append("  " * (depth + 1) + f"{label}  :{ln}")
        if len(syms) > 40:
            lines.append(f"    … ещё {len(syms) - 40}")
        block = "\n".join(lines)
        if used + len(block) > budget:
            rest.append(rel)
            continue
        blocks.append(block)
        used += len(block) + 1
    text = "\n".join(blocks)
    if rest:
        tail = ", ".join(rest[:60]) + (f" и ещё {len(rest) - 60}" if len(rest) > 60 else "")
        text += f"\nНе поместились в карту (смотри list_files / search_code): {tail}"
    _map_cache[ws] = (stamp, text)
    return text


# ------------------------------------------------------------------ точный поиск
async def exact(ws: str, query: str, limit: int = 60) -> str:
    q = (query or "").strip()
    if not q:
        return ""
    rg = shutil.which("rg")
    if rg:
        args = [rg, "-n", "-S", "--no-heading", "--max-columns", "220", "--max-count", "8", "-F", q, "."]
        for d in SKIP_DIRS:
            args[1:1] = ["--glob", f"!{d}"]
        proc = await asyncio.create_subprocess_exec(*args, cwd=ws, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL)
        try:
            out, _ = await asyncio.wait_for(proc.communicate(), 20)
        except asyncio.TimeoutError:
            proc.kill()
            out = b""
        lines = out.decode("utf-8", "replace").splitlines()
    else:
        lines = []
        ql = q.lower()
        for rel, _, _ in _files(ws):
            for i, ln in enumerate(_read(ws, rel).splitlines(), 1):
                if ql in ln.lower():
                    lines.append(f"{rel}:{i}:{ln.strip()[:220]}")
                    if len(lines) >= limit * 2:
                        break
    lines = [ln[2:] if ln.startswith("./") else ln for ln in lines]
    more = len(lines) - limit
    return "\n".join(lines[:limit]) + (f"\n… ещё {more} совпадений, уточни запрос" if more > 0 else "")


# ------------------------------------------------------------------ поиск по смыслу
def semantic_on() -> bool:
    return bool(EMBED_URL)


def _db():
    os.makedirs(DATA, exist_ok=True)
    c = sqlite3.connect(DB_PATH, timeout=30)
    c.execute("CREATE TABLE IF NOT EXISTS chunks (ws TEXT, path TEXT, mtime REAL, start INT, end INT, text TEXT, vec BLOB)")
    c.execute("CREATE INDEX IF NOT EXISTS chunks_ws ON chunks(ws, path)")
    return c


def _chunks(rel: str, text: str):
    """Куски по границам функций и классов; длинные — окнами по CHUNK_LINES строк."""
    lines = text.splitlines()
    if not lines:
        return []
    starts = sorted({ln for ln, depth, _ in _symbols(rel, text) if depth == 0} | {1})
    bounds = starts + [len(lines) + 1]
    out = []
    for a, b in zip(bounds, bounds[1:]):
        s = a
        while s < b:
            e = min(b - 1, s + CHUNK_LINES - 1)
            body = "\n".join(lines[s - 1:e]).strip()
            if body:
                out.append((s, e, f"{rel}:{s}-{e}\n" + body[:CHUNK_CHARS]))
            s = e + 1
    return out


async def _embed(texts: list[str]) -> list[list[float]]:
    async with httpx.AsyncClient(timeout=httpx.Timeout(connect=5, read=180, write=60, pool=5)) as c:
        r = await c.post(f"{EMBED_URL}/v1/embeddings", json={"model": EMBED_MODEL, "input": texts})
        r.raise_for_status()
        data = sorted(r.json().get("data") or [], key=lambda x: x.get("index", 0))
    out = []
    for d in data:
        v = d.get("embedding") or []
        n = math.sqrt(sum(x * x for x in v)) or 1.0
        out.append([x / n for x in v])
    return out


def _pack(v):
    return struct.pack(f"{len(v)}f", *v)


def _unpack(b):
    return struct.unpack(f"{len(b) // 4}f", b)


_locks: dict[str, asyncio.Lock] = {}


async def update_index(ws: str) -> tuple[int, int]:
    """Переиндексирует изменённые файлы. (кусков проиндексировано сейчас, осталось в очереди)."""
    key = os.path.realpath(ws)
    lock = _locks.setdefault(key, asyncio.Lock())
    async with lock:
        c = _db()
        try:
            have = {}
            for path, mtime in c.execute("SELECT path, MAX(mtime) FROM chunks WHERE ws=? GROUP BY path", (key,)):
                have[path] = mtime
            files = {rel: mt for rel, mt, _ in _files(ws)}
            for gone in set(have) - set(files):
                c.execute("DELETE FROM chunks WHERE ws=? AND path=?", (key, gone))
            todo = []
            for rel, mt in files.items():
                if have.get(rel) != mt:
                    for s, e, t in _chunks(rel, _read(ws, rel)):
                        todo.append((rel, mt, s, e, t))
            done = 0
            changed_paths = set()
            for i in range(0, min(len(todo), INDEX_PER_CALL), EMBED_BATCH):
                batch = todo[i:i + EMBED_BATCH]
                vecs = await _embed([t for _, _, _, _, t in batch])
                for (rel, mt, s, e, t), v in zip(batch, vecs):
                    if rel not in changed_paths:
                        c.execute("DELETE FROM chunks WHERE ws=? AND path=?", (key, rel))
                        changed_paths.add(rel)
                    c.execute("INSERT INTO chunks VALUES (?,?,?,?,?,?,?)", (key, rel, mt, s, e, t, _pack(v)))
                done += len(batch)
                c.commit()
            return done, max(0, len(todo) - done)
        finally:
            c.close()


async def semantic(ws: str, query: str, k: int = 8) -> tuple[str, str]:
    """(найденные куски, служебная заметка)."""
    note = ""
    try:
        done, left = await update_index(ws)
        if left:
            note = f"Индекс строится: проиндексировано не всё, осталось около {left} кусков — повтори поиск позже для полного охвата."
        elif done:
            note = f"Индекс обновлён: {done} кусков."
    except Exception as e:  # noqa: BLE001
        return "", f"Поиск по смыслу недоступен: {str(e)[:200]}"
    qv = (await _embed([QUERY_PREFIX + query]))[0]
    c = _db()
    try:
        rows = c.execute("SELECT path, start, end, text, vec FROM chunks WHERE ws=?", (os.path.realpath(ws),)).fetchall()
    finally:
        c.close()
    scored = []
    for path, s, e, text, vec in rows:
        v = _unpack(vec)
        if len(v) != len(qv):
            continue
        scored.append((sum(a * b for a, b in zip(qv, v)), path, s, e, text))
    scored.sort(reverse=True)
    out = []
    for score, path, s, e, text in scored[:k]:
        body = text.split("\n", 1)[1] if "\n" in text else text
        out.append(f"### {path}:{s}-{e}  (близость {score:.2f})\n{body[:1200]}")
    return "\n\n".join(out), note


async def search(ws: str, query: str, mode: str = "auto") -> str:
    query = (query or "").strip()
    if not query:
        raise RuntimeError("Пустой запрос")
    parts = []
    if mode in ("auto", "exact"):
        ex = await exact(ws, query)
        parts.append("## Точные совпадения\n" + (ex or "нет"))
    if mode in ("auto", "semantic"):
        if semantic_on():
            sem, note = await semantic(ws, query)
            parts.append("## Похожий по смыслу код\n" + (sem or "нет") + (f"\n({note})" if note else ""))
        elif mode == "semantic":
            parts.append("Поиск по смыслу не настроен (нет модели эмбеддингов, EMBED_URL). Доступен точный поиск.")
    return "\n\n".join(parts)
