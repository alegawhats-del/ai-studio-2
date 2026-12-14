"""OpenAI-совместимый API для внешних программ (Cursor, Continue, n8n, боты, скрипты).

Адрес: https://<домен>/v1, ключ: Authorization: Bearer sk-ais-...
Запросы идут в ту же справедливую очередь, что и чаты в интерфейсе, от имени владельца ключа,
поэтому внешняя программа не может занять всю модель. llama-server наружу не открывается.
"""
import asyncio
import hashlib
import json
import logging
import secrets
import time
import uuid
from collections import defaultdict, deque

import httpx
from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import JSONResponse, StreamingResponse

from . import db, llm, sched

log = logging.getLogger("api")
router = APIRouter()

PREFIX = "sk-ais-"
PER_MINUTE = 30          # запросов в минуту на ключ
PER_KEY_PARALLEL = 2     # одновременных запросов на ключ
MAX_TOKENS = 8192        # потолок длины ответа
ALLOWED = {"messages", "temperature", "top_p", "top_k", "min_p", "max_tokens", "max_completion_tokens", "stop", "seed",
           "presence_penalty", "frequency_penalty", "repeat_penalty", "response_format", "tools", "tool_choice",
           "parallel_tool_calls", "stream", "stream_options", "logit_bias", "n", "chat_template_kwargs"}

with db._lock:
    db._conn.executescript(
        """
CREATE TABLE IF NOT EXISTS api_keys(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
  name TEXT NOT NULL DEFAULT '',
  prefix TEXT NOT NULL,
  key_hash TEXT UNIQUE NOT NULL,
  created REAL NOT NULL,
  revoked INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS api_usage(
  key_id INTEGER PRIMARY KEY,
  requests INTEGER NOT NULL DEFAULT 0,
  tokens_in INTEGER NOT NULL DEFAULT 0,
  tokens_out INTEGER NOT NULL DEFAULT 0,
  errors INTEGER NOT NULL DEFAULT 0,
  last_used REAL NOT NULL DEFAULT 0
);
"""
    )


def _hash(key: str) -> str:
    return hashlib.sha256(key.encode()).hexdigest()


# ---------------- ключи ----------------

def create_key(user_id: int, name: str) -> dict:
    key = PREFIX + secrets.token_urlsafe(32)
    kid = db.ex(
        "INSERT INTO api_keys(user_id,name,prefix,key_hash,created) VALUES(?,?,?,?,?)",
        (user_id, name.strip()[:60] or "Ключ", key[:12], _hash(key), time.time()),
    )
    return {"id": kid, "key": key}


def list_keys(user_id: int | None = None) -> list[dict]:
    sql = ("SELECT k.id,k.user_id,u.username,k.name,k.prefix,k.created,k.revoked,"
           "COALESCE(s.requests,0) requests,COALESCE(s.tokens_in,0) tokens_in,COALESCE(s.tokens_out,0) tokens_out,"
           "COALESCE(s.errors,0) errors,COALESCE(s.last_used,0) last_used "
           "FROM api_keys k JOIN users u ON u.id=k.user_id LEFT JOIN api_usage s ON s.key_id=k.id")
    if user_id is None:
        return db.q(sql + " ORDER BY k.revoked, k.id DESC")
    return db.q(sql + " WHERE k.user_id=? ORDER BY k.revoked, k.id DESC", (user_id,))


def revoke_key(kid: int, user_id: int | None) -> bool:
    row = db.q1("SELECT user_id FROM api_keys WHERE id=?", (kid,))
    if not row or (user_id is not None and row["user_id"] != user_id):
        return False
    db.ex("UPDATE api_keys SET revoked=1 WHERE id=?", (kid,))
    return True


def _usage(kid: int, tin=0, tout=0, err=0):
    db.ex(
        "INSERT INTO api_usage(key_id,requests,tokens_in,tokens_out,errors,last_used) VALUES(?,1,?,?,?,?) "
        "ON CONFLICT(key_id) DO UPDATE SET requests=requests+1,tokens_in=tokens_in+excluded.tokens_in,"
        "tokens_out=tokens_out+excluded.tokens_out,errors=errors+excluded.errors,last_used=excluded.last_used",
        (kid, tin, tout, err, time.time()),
    )


# ---------------- проверка запроса ----------------

_minute: dict[int, deque] = defaultdict(deque)
_active: dict[int, int] = defaultdict(int)


def _err(status: int, msg: str, typ: str = "invalid_request_error", code: str | None = None):
    return JSONResponse({"error": {"message": msg, "type": typ, "code": code}}, status_code=status)


class _Fail(Exception):
    def __init__(self, resp):
        self.resp = resp


def _auth(request: Request) -> dict:
    h = request.headers.get("authorization", "")
    key = h[7:].strip() if h.lower().startswith("bearer ") else request.headers.get("x-api-key", "").strip()
    if not key.startswith(PREFIX):
        raise _Fail(_err(401, "Нужен API-ключ: заголовок Authorization: Bearer sk-ais-...", "authentication_error", "invalid_api_key"))
    row = db.q1(
        "SELECT k.id, k.user_id, k.revoked, u.username FROM api_keys k JOIN users u ON u.id=k.user_id WHERE k.key_hash=?",
        (_hash(key),),
    )
    if not row or row["revoked"]:
        raise _Fail(_err(401, "Ключ не найден или отозван", "authentication_error", "invalid_api_key"))
    now = time.time()
    q = _minute[row["id"]]
    while q and now - q[0] > 60:
        q.popleft()
    if len(q) >= PER_MINUTE:
        raise _Fail(_err(429, f"Лимит {PER_MINUTE} запросов в минуту на ключ, подожди немного", "rate_limit_error", "rate_limit"))
    if _active[row["id"]] >= PER_KEY_PARALLEL:
        raise _Fail(_err(429, f"Не больше {PER_KEY_PARALLEL} запросов одновременно на один ключ", "rate_limit_error", "rate_limit"))
    q.append(now)
    return row


# ---------------- эндпоинты ----------------

@router.get("/v1/models")
async def models(request: Request):
    try:
        _auth(request)
    except _Fail as f:
        return f.resp
    names = [llm.LLM_MODEL] + ([llm.role("agent").model] if llm.SPLIT and llm.role("agent").model != llm.LLM_MODEL else [])
    return {"object": "list", "data": [{"id": n, "object": "model", "created": 0, "owned_by": "ai-studio"} for n in names]}


@router.post("/v1/chat/completions")
async def chat_completions(request: Request):
    try:
        key = _auth(request)
    except _Fail as f:
        return f.resp
    try:
        body = await request.json()
    except Exception:
        return _err(400, "Тело запроса должно быть JSON")
    if not isinstance(body, dict) or not isinstance(body.get("messages"), list) or not body["messages"]:
        return _err(400, "Нужно поле messages: список сообщений")
    payload = {k: v for k, v in body.items() if k in ALLOWED}
    # model: имя модели Агента или слово agent — запрос идёт лёгкой модели; иначе — Архитектору
    want = str(body.get("model") or "").strip().lower()
    rl = llm.role("agent" if llm.SPLIT and want in ("agent", llm.role("agent").model.lower()) else "architect")
    payload["model"] = rl.model
    payload["n"] = 1
    mt = payload.pop("max_completion_tokens", None) or payload.get("max_tokens") or MAX_TOKENS
    payload["max_tokens"] = max(1, min(int(mt), MAX_TOKENS))
    # размышления по умолчанию выключены: внешним программам нужен сразу ответ
    if "reasoning_effort" not in body:
        payload.setdefault("chat_template_kwargs", {"enable_thinking": False})
        if rl.engine != "llama":
            payload["reasoning_effort"] = "none"
    stream = bool(payload.get("stream"))
    if stream:
        payload["stream_options"] = {"include_usage": True}
    kid, uid = key["id"], key["user_id"]
    held = f"api:{kid}:{uuid.uuid4().hex[:8]}"
    _active[kid] += 1
    gate = sched.gate(rl.name)
    try:
        await asyncio.wait_for(gate.acquire(uid, held), timeout=300)
    except asyncio.TimeoutError:
        _active[kid] -= 1
        gate.cancel(held)
        _usage(kid, err=1)
        return _err(503, "Модель занята, очередь не дошла за 5 минут. Повтори позже.", "server_error", "busy")
    except BaseException:
        _active[kid] -= 1
        raise

    def done():
        _active[kid] = max(0, _active[kid] - 1)
        gate.release(held)

    timeout = httpx.Timeout(connect=10, read=600, write=60, pool=10)
    if not stream:
        try:
            async with httpx.AsyncClient(timeout=timeout) as c:
                r = await c.post(f"{rl.url}/v1/chat/completions", json=payload)
            data = r.json() if r.headers.get("content-type", "").startswith("application/json") else {"error": {"message": r.text[:500]}}
            u = data.get("usage") or {}
            _usage(kid, u.get("prompt_tokens", 0), u.get("completion_tokens", 0), 0 if r.status_code < 400 else 1)
            if isinstance(data, dict) and "model" in data:
                data["model"] = rl.model
            return JSONResponse(data, status_code=r.status_code)
        except httpx.HTTPError as e:
            _usage(kid, err=1)
            return _err(502, f"Модель не ответила: {type(e).__name__}", "server_error", "upstream")
        finally:
            done()

    async def gen():
        tin = tout = 0
        err = 0
        try:
            async with httpx.AsyncClient(timeout=timeout) as c:
                async with c.stream("POST", f"{rl.url}/v1/chat/completions", json=payload) as r:
                    if r.status_code >= 400:
                        err = 1
                        txt = (await r.aread()).decode("utf-8", "replace")[:500]
                        yield "data: " + json.dumps({"error": {"message": txt, "type": "server_error"}}, ensure_ascii=False) + "\n\n"
                        yield "data: [DONE]\n\n"
                        return
                    async for line in r.aiter_lines():
                        if not line:
                            continue
                        if line.startswith("data: ") and line[6:].strip() != "[DONE]":
                            try:
                                u = json.loads(line[6:]).get("usage")
                                if u:
                                    tin, tout = u.get("prompt_tokens", tin), u.get("completion_tokens", tout)
                            except Exception:
                                pass
                        yield line + "\n\n"
        except httpx.HTTPError as e:
            err = 1
            yield "data: " + json.dumps({"error": {"message": f"Модель не ответила: {type(e).__name__}", "type": "server_error"}}) + "\n\n"
            yield "data: [DONE]\n\n"
        finally:
            _usage(kid, tin, tout, err)
            done()

    return StreamingResponse(gen(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})
