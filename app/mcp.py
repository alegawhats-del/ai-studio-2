"""Подключение MCP-серверов: их инструменты становятся инструментами агента.

Два вида подключения:
  http  — удалённый сервер по адресу (Streamable HTTP, JSON-RPC), с заголовками для ключа;
  stdio — локальная программа на этом сервере (например npx -y @modelcontextprotocol/server-...),
          запускается от пользователя песочницы, общается через stdin/stdout.
Настраивает только главный администратор (Админка → Подключения). Инструменты называются mcp_<сервис>__<инструмент>.
"""
import asyncio
import json
import logging
import os
import re
import time

import httpx

from . import db

log = logging.getLogger("mcp")
PROTOCOL = "2025-06-18"
MAX_TOOLS_PER_SERVER = 40
LIST_TTL = 300
CALL_TIMEOUT = 180
NAME_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,23}$")

with db._lock:
    db._conn.executescript(
        """
CREATE TABLE IF NOT EXISTS mcp_servers(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  name TEXT UNIQUE NOT NULL,
  title TEXT NOT NULL DEFAULT '',
  kind TEXT NOT NULL DEFAULT 'http',
  url TEXT NOT NULL DEFAULT '',
  command TEXT NOT NULL DEFAULT '',
  headers TEXT NOT NULL DEFAULT '',
  env TEXT NOT NULL DEFAULT '',
  access TEXT NOT NULL DEFAULT 'all',
  ask INTEGER NOT NULL DEFAULT 1,
  enabled INTEGER NOT NULL DEFAULT 1,
  created REAL NOT NULL
);
"""
    )


def _pairs(text: str, sep: str) -> dict:
    out = {}
    for line in (text or "").splitlines():
        if sep in line:
            k, v = line.split(sep, 1)
            if k.strip():
                out[k.strip()] = v.strip()
    return out


# ---------------- хранение ----------------

def list_servers(public=False) -> list[dict]:
    rows = db.q("SELECT * FROM mcp_servers ORDER BY id")
    for r in rows:
        st = _state.get(r["id"]) or {}
        r["tools"] = [t["name"] for t in st.get("tools", [])]
        r["error"] = st.get("error", "")
        r["checked"] = st.get("t", 0)
        if public:
            # секреты наружу не отдаём: только имена заголовков и переменных
            r["headers"] = "\n".join(f"{k}: ••••" for k in _pairs(r["headers"], ":"))
            r["env"] = "\n".join(f"{k}=••••" for k in _pairs(r["env"], "="))
    return rows


def save_server(data: dict, sid: int | None = None) -> int:
    name = (data.get("name") or "").strip().lower()
    if not NAME_RE.match(name):
        raise ValueError("Короткое имя: латиница, цифры, _ и -, до 24 символов, например notion или crm")
    kind = data.get("kind") if data.get("kind") in ("http", "stdio") else "http"
    url, command = (data.get("url") or "").strip(), (data.get("command") or "").strip()
    if kind == "http" and not re.match(r"^https?://", url):
        raise ValueError("Нужен адрес сервера, начинается с https://")
    if kind == "stdio" and not command:
        raise ValueError("Нужна команда запуска, например: npx -y @modelcontextprotocol/server-memory")
    vals = {
        "name": name, "title": (data.get("title") or name).strip()[:60], "kind": kind, "url": url, "command": command,
        "access": "owner" if data.get("access") == "owner" else "all", "ask": 1 if data.get("ask", True) else 0,
        "enabled": 1 if data.get("enabled", True) else 0,
    }
    old = db.q1("SELECT * FROM mcp_servers WHERE id=?", (sid,)) if sid else None
    # «••••» в поле значит «оставить как было»
    for k, sep in (("headers", ":"), ("env", "=")):
        new = _pairs(data.get(k) or "", sep)
        prev = _pairs(old[k], sep) if old else {}
        merged = {kk: (prev.get(kk, "") if vv == "••••" else vv) for kk, vv in new.items()}
        vals[k] = "\n".join(f"{kk}{sep} {vv}" if sep == ":" else f"{kk}={vv}" for kk, vv in merged.items())
    if old:
        db.ex("UPDATE mcp_servers SET " + ",".join(f"{k}=?" for k in vals) + " WHERE id=?", (*vals.values(), sid))
        _drop(sid)
        return sid
    if db.q1("SELECT id FROM mcp_servers WHERE name=?", (name,)):
        raise ValueError("Подключение с таким именем уже есть")
    return db.ex(
        "INSERT INTO mcp_servers(" + ",".join(vals) + ",created) VALUES(" + ",".join("?" * len(vals)) + ",?)",
        (*vals.values(), time.time()),
    )


def delete_server(sid: int):
    _drop(sid)
    db.ex("DELETE FROM mcp_servers WHERE id=?", (sid,))


# ---------------- клиенты ----------------

class _Http:
    def __init__(self, url, headers):
        self.url, self.headers, self.session, self.n = url, headers, None, 0

    async def _post(self, payload, timeout):
        h = {"Content-Type": "application/json", "Accept": "application/json, text/event-stream",
             "MCP-Protocol-Version": PROTOCOL, **self.headers}
        if self.session:
            h["Mcp-Session-Id"] = self.session
        async with httpx.AsyncClient(timeout=httpx.Timeout(timeout, connect=15), follow_redirects=True) as c:
            async with c.stream("POST", self.url, json=payload, headers=h) as r:
                if r.headers.get("mcp-session-id"):
                    self.session = r.headers["mcp-session-id"]
                if r.status_code == 404 and self.session:
                    self.session = None
                    raise ConnectionResetError("сессия истекла")
                if r.status_code in (401, 403):
                    raise RuntimeError(f"Сервис отказал в доступе ({r.status_code}): проверь ключ в заголовках")
                if r.status_code >= 400:
                    raise RuntimeError(f"Сервис ответил {r.status_code}: {(await r.aread()).decode('utf-8', 'replace')[:300]}")
                if "id" not in payload:
                    return None
                ctype = r.headers.get("content-type", "")
                if "text/event-stream" in ctype:
                    data = []
                    async for line in r.aiter_lines():
                        if line.startswith("data:"):
                            data.append(line[5:].strip())
                        elif not line and data:
                            msg = _loads("\n".join(data))
                            data = []
                            if isinstance(msg, dict) and msg.get("id") == payload["id"]:
                                return msg
                    if data:
                        msg = _loads("\n".join(data))
                        if isinstance(msg, dict) and msg.get("id") == payload["id"]:
                            return msg
                    raise RuntimeError("Сервис не прислал ответ")
                body = await r.aread()
                msg = _loads(body.decode("utf-8", "replace"))
                if isinstance(msg, list):
                    msg = next((m for m in msg if isinstance(m, dict) and m.get("id") == payload["id"]), None)
                if not isinstance(msg, dict):
                    raise RuntimeError("Непонятный ответ сервиса")
                return msg

    async def request(self, method, params=None, timeout=60):
        self.n += 1
        payload = {"jsonrpc": "2.0", "id": self.n, "method": method, "params": params or {}}
        try:
            return await self._post(payload, timeout)
        except ConnectionResetError:
            await self.start()
            self.n += 1
            payload["id"] = self.n
            return await self._post(payload, timeout)

    async def notify(self, method, params=None):
        await self._post({"jsonrpc": "2.0", "method": method, "params": params or {}}, 30)

    async def start(self):
        self.session = None
        self.n += 1
        r = await self._post({"jsonrpc": "2.0", "id": self.n, "method": "initialize", "params": {
            "protocolVersion": PROTOCOL, "capabilities": {}, "clientInfo": {"name": "ai-studio", "version": "1.0"}}}, 30)
        _check(r)
        await self.notify("notifications/initialized")

    async def close(self):
        if self.session:
            try:
                async with httpx.AsyncClient(timeout=5) as c:
                    await c.delete(self.url, headers={"Mcp-Session-Id": self.session, **self.headers})
            except Exception:
                pass


class _Stdio:
    def __init__(self, command, env):
        self.command, self.env, self.proc, self.n = command, env, None, 0
        self.pending: dict[int, asyncio.Future] = {}
        self.reader = None
        self.stderr = []
        self.lock = asyncio.Lock()

    async def start(self):
        from . import tools
        await self.close()
        ids = tools._sbx_ids() if os.geteuid() == 0 else None
        # программа работает от пользователя песочницы, в его домашней папке: к данным сервера доступа нет
        home = os.path.join(ids[2], "mcp") if ids else os.path.join(db.DATA_DIR, "mcp-home")
        os.makedirs(home, exist_ok=True)
        tools._chown(home)
        env = {"PATH": os.environ.get("PATH", "/usr/local/bin:/usr/bin:/bin"), "HOME": home, "LANG": "C.UTF-8",
               "NPM_CONFIG_CACHE": os.path.join(home, ".npm"), **self.env}
        kw = {"user": ids[0], "group": ids[1], "extra_groups": []} if ids else {}
        self.proc = await asyncio.create_subprocess_exec(
            "bash", "-lc", self.command, cwd=home, env=env, limit=16 * 1024 * 1024,
            stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
            start_new_session=True, **kw,
        )
        self.reader = asyncio.create_task(self._read())
        asyncio.create_task(self._err())
        r = await self.request("initialize", {"protocolVersion": PROTOCOL, "capabilities": {},
                                              "clientInfo": {"name": "ai-studio", "version": "1.0"}}, timeout=120)
        _check(r)
        await self._send({"jsonrpc": "2.0", "method": "notifications/initialized", "params": {}})

    async def _err(self):
        try:
            async for line in self.proc.stderr:
                self.stderr = (self.stderr + [line.decode("utf-8", "replace").rstrip()])[-20:]
        except Exception:
            pass

    async def _read(self):
        try:
            async for line in self.proc.stdout:
                msg = _loads(line.decode("utf-8", "replace"))
                if isinstance(msg, dict) and msg.get("id") in self.pending and ("result" in msg or "error" in msg):
                    fut = self.pending.pop(msg["id"])
                    if not fut.done():
                        fut.set_result(msg)
                elif isinstance(msg, dict) and "method" in msg and "id" in msg:
                    # запрос от сервера (ping, roots/list): отвечаем пусто
                    await self._send({"jsonrpc": "2.0", "id": msg["id"], "result": {}})
        except Exception:
            pass
        for fut in self.pending.values():
            if not fut.done():
                fut.set_exception(RuntimeError("Программа подключения завершилась: " + " | ".join(self.stderr[-3:])))
        self.pending.clear()

    async def _send(self, obj):
        if not self.proc or self.proc.returncode is not None:
            raise RuntimeError("Программа подключения не запущена: " + " | ".join(self.stderr[-3:]))
        async with self.lock:
            self.proc.stdin.write((json.dumps(obj, ensure_ascii=False) + "\n").encode())
            await self.proc.stdin.drain()

    async def request(self, method, params=None, timeout=60):
        if not self.proc or self.proc.returncode is not None:
            if method != "initialize":
                await self.start()
        self.n += 1
        fut = asyncio.get_running_loop().create_future()
        self.pending[self.n] = fut
        await self._send({"jsonrpc": "2.0", "id": self.n, "method": method, "params": params or {}})
        try:
            return await asyncio.wait_for(fut, timeout)
        except asyncio.TimeoutError:
            self.pending.pop(self.n, None)
            raise RuntimeError("Сервис не ответил вовремя")

    async def close(self):
        if self.proc and self.proc.returncode is None:
            try:
                os.killpg(self.proc.pid, 15)
            except Exception:
                pass
        if self.reader:
            self.reader.cancel()
        self.proc = None


def _loads(s):
    try:
        return json.loads(s)
    except Exception:
        return None


def _check(r):
    if not isinstance(r, dict):
        raise RuntimeError("Нет ответа")
    if r.get("error"):
        e = r["error"]
        raise RuntimeError(f"Ошибка сервиса: {e.get('message', e)}")
    return r.get("result") or {}


_clients: dict[int, object] = {}
_state: dict[int, dict] = {}
_locks: dict[int, asyncio.Lock] = {}


def _drop(sid):
    c = _clients.pop(sid, None)
    _state.pop(sid, None)
    if c:
        asyncio.get_event_loop().create_task(c.close()) if asyncio.get_event_loop().is_running() else None


async def _client(row):
    sid = row["id"]
    if sid in _clients:
        return _clients[sid]
    if row["kind"] == "http":
        c = _Http(row["url"], _pairs(row["headers"], ":"))
    else:
        c = _Stdio(row["command"], _pairs(row["env"], "="))
    await c.start()
    _clients[sid] = c
    return c


async def refresh(row, force=False) -> dict:
    sid = row["id"]
    lock = _locks.setdefault(sid, asyncio.Lock())
    async with lock:
        st = _state.get(sid)
        if st and not force and time.time() - st["t"] < LIST_TTL and not st.get("error"):
            return st
        try:
            c = await _client(row)
            tools, cursor = [], None
            for _ in range(10):
                res = _check(await c.request("tools/list", {"cursor": cursor} if cursor else {}, timeout=60))
                tools += res.get("tools") or []
                cursor = res.get("nextCursor")
                if not cursor or len(tools) >= MAX_TOOLS_PER_SERVER:
                    break
            st = {"t": time.time(), "tools": tools[:MAX_TOOLS_PER_SERVER], "error": ""}
        except Exception as e:  # noqa: BLE001
            old = _clients.pop(sid, None)
            if old:
                try:
                    await old.close()
                except Exception:
                    pass
            st = {"t": time.time(), "tools": [], "error": str(e)[:300] or type(e).__name__}
        _state[sid] = st
        return st


# ---------------- для агента ----------------

def _allowed(row, user) -> bool:
    return row["enabled"] and (row["access"] == "all" or user.get("id") == db.owner_id())


def tool_name(server: str, tool: str) -> str:
    return f"mcp_{server}__{re.sub(r'[^a-zA-Z0-9_-]', '_', tool)}"[:64]


async def tool_defs(user) -> list[dict]:
    rows = [r for r in db.q("SELECT * FROM mcp_servers") if _allowed(r, user)]
    if not rows:
        return []
    sts = await asyncio.gather(*(asyncio.wait_for(refresh(r), 45) for r in rows), return_exceptions=True)
    out = []
    for r, st in zip(rows, sts):
        if isinstance(st, BaseException) or st.get("error"):
            continue
        for t in st["tools"]:
            schema = t.get("inputSchema") or {"type": "object", "properties": {}}
            if schema.get("type") != "object":
                schema = {"type": "object", "properties": {}}
            desc = (t.get("description") or t.get("title") or t["name"]).strip()
            out.append({"type": "function", "function": {
                "name": tool_name(r["name"], t["name"]),
                "description": f"[{r['title']}] {desc}"[:1000],
                "parameters": schema,
            }})
    return out


def _resolve(name: str, user):
    if not name.startswith("mcp_") or "__" not in name:
        return None, None
    server, tool = name[4:].split("__", 1)
    row = db.q1("SELECT * FROM mcp_servers WHERE name=?", (server,))
    if not row or not _allowed(row, user):
        return None, None
    real = next((t["name"] for t in (_state.get(row["id"]) or {}).get("tools", []) if tool_name(server, t["name"]) == name), tool)
    return row, real


def is_mcp(name: str) -> bool:
    return name.startswith("mcp_") and "__" in name


def needs_approval(name: str) -> bool:
    row = db.q1("SELECT ask FROM mcp_servers WHERE name=?", (name[4:].split("__", 1)[0],)) if is_mcp(name) else None
    return bool(row["ask"]) if row else True


async def call(name: str, args: dict, user) -> tuple[str, dict]:
    row, tool = _resolve(name, user)
    if not row:
        raise RuntimeError("Это подключение выключено или недоступно")
    if row["id"] not in _state:
        await refresh(row)
    c = await _client(row)
    res = _check(await c.request("tools/call", {"name": tool, "arguments": args or {}}, timeout=CALL_TIMEOUT))
    texts, image = [], None
    for item in res.get("content") or []:
        t = item.get("type")
        if t == "text":
            texts.append(item.get("text", ""))
        elif t == "image" and not image and item.get("data"):
            image = {"mime": item.get("mimeType", "image/png"), "b64": item["data"]}
            texts.append("[изображение показано в следующем сообщении]")
        elif t == "resource":
            r = item.get("resource") or {}
            texts.append(r.get("text") or f"[ресурс {r.get('uri', '')}]")
        elif t == "resource_link":
            texts.append(f"[ссылка: {item.get('uri', '')}]")
    if res.get("structuredContent") and not texts:
        texts.append(json.dumps(res["structuredContent"], ensure_ascii=False)[:20000])
    text = "\n".join(x for x in texts if x).strip() or "(пустой ответ)"
    if len(text) > 30000:
        text = text[:30000] + "\n…(обрезано)"
    if res.get("isError"):
        raise RuntimeError(text[:1500])
    meta = {"server": row["title"], "tool": tool, "output": text[:3000]}
    if image:
        meta["_image"] = image
    return text, meta


async def shutdown():
    for c in list(_clients.values()):
        try:
            await c.close()
        except Exception:
            pass
    _clients.clear()
