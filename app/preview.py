"""Превью сайта в рабочей панели.

Источники: файлы из рабочей папки (сайт, который сверстал ИИ), порт на сервере студии (dev-сервер, запущенный в терминале)
и порт на удалённом сервере (через SSH-туннель). Превью открывается по ссылке с одноразовым токеном /pv/<токен>/…

Страница превью отдаётся с CSP sandbox без allow-same-origin: её скрипты работают в «чужом» происхождении и не могут
обращаться к API студии от имени пользователя. В HTML добавляется маленький скрипт: корневые адреса (/style.css, fetch("/api"))
переводятся внутрь превью, а в режиме «ткни и напиши» клик по элементу отправляет его описание в панель.
"""
import mimetypes
import os
import re
import secrets
import time

import httpx
from fastapi import Request
from fastapi.responses import FileResponse, Response

from . import tools

TTL = 12 * 3600
_tokens: dict[str, dict] = {}
CSP = "sandbox allow-scripts allow-forms allow-popups allow-modals allow-downloads allow-popups-to-escape-sandbox"
TEXT_TYPES = ("text/html", "text/css", "application/javascript", "text/javascript", "application/x-javascript")


def make(user_id: int, kind: str, *, root: str = "", port: int = 0, label: str = "") -> str:
    now = time.time()
    for k in [k for k, v in _tokens.items() if now - v["created"] > TTL]:
        _tokens.pop(k, None)
    tok = secrets.token_urlsafe(18)
    _tokens[tok] = {"user_id": user_id, "kind": kind, "root": root, "port": port, "label": label, "created": now}
    return tok


def studio_ports() -> set:
    """Порты самой студии и моделей — их через превью не открываем."""
    out = {8000, 8081, 8082, 8083, 8888}
    for k in ("APP_PORT", "LLM_URL", "AGENT_LLM_URL", "EMBED_URL", "SEARXNG_URL", "COMFY_URL"):
        v = os.environ.get(k, "")
        m = re.search(r":(\d{2,5})(?:/|$)", v) if "://" in v else (re.match(r"^(\d{2,5})$", v))
        if m:
            out.add(int(m.group(1)))
    return out


def port_owner_uid(port: int):
    """Кто слушает порт на 127.0.0.1/0.0.0.0 (по /proc/net/tcp). None — никто."""
    for f in ("/proc/net/tcp", "/proc/net/tcp6"):
        try:
            lines = open(f).read().splitlines()[1:]
        except OSError:
            continue
        for line in lines:
            p = line.split()
            if len(p) < 8 or p[3] != "0A":  # 0A = LISTEN
                continue
            if int(p[1].split(":")[1], 16) == port:
                return int(p[7])
    return None


def check_port(port: int, owner: bool):
    if not 1024 <= port <= 65535:
        raise ValueError("Порт превью: 1024–65535")
    if port in studio_ports():
        raise ValueError("Это порт самой студии или модели — его не показываю")
    uid = port_owner_uid(port)
    if uid is None:
        raise ValueError(f"На порту {port} никто не слушает. Запусти сайт в терминале (например npm run dev или python3 -m http.server {port})")
    ids = tools._sbx_ids()
    if not owner and not (ids and uid == ids[0]):
        raise ValueError("Этот порт открыт не из песочницы — показать его может только главный администратор")


# скрипт, который добавляется в каждую HTML-страницу превью
def _inject(tok: str) -> str:
    p = f"/pv/{tok}"
    return """<script>(function(){var P=%r;
try{window.localStorage.length}catch(e){var M=function(){var d={};return{getItem:function(k){return k in d?d[k]:null},setItem:function(k,v){d[k]=String(v)},removeItem:function(k){delete d[k]},clear:function(){d={}},key:function(i){return Object.keys(d)[i]||null},get length(){return Object.keys(d).length}}};try{Object.defineProperty(window,"localStorage",{value:M()});Object.defineProperty(window,"sessionStorage",{value:M()})}catch(e2){}}
function fx(u){return typeof u==="string"&&u.charAt(0)==="/"&&u.charAt(1)!=="/"&&u.indexOf(P)!==0?P+u:u}
var of=window.fetch;if(of)window.fetch=function(u,o){return of.call(this,fx(u),o)};
var oo=XMLHttpRequest.prototype.open;XMLHttpRequest.prototype.open=function(m,u){arguments[1]=fx(u);return oo.apply(this,arguments)};
var pin=false,hl=null;
function un(){if(hl){hl.style.outline=hl.__o||"";hl.style.outlineOffset=hl.__oo||"";hl=null}}
addEventListener("message",function(e){var d=e.data||{};if(d.pv==="pin"){pin=!!d.on;document.documentElement.style.cursor=pin?"crosshair":"";if(!pin)un()}if(d.pv==="scroll"){scrollTo(0,d.y||0)}});
function sel(el){var out=[];for(var n=el;n&&n.nodeType===1&&out.length<5;n=n.parentElement){var s=n.tagName.toLowerCase();if(n.id){out.unshift(s+"#"+n.id);break}var c=(n.className&&typeof n.className==="string")?n.className.trim().split(/\\s+/).slice(0,2).join("."):"";if(c)s+="."+c;var i=1,x=n;while((x=x.previousElementSibling))if(x.tagName===n.tagName)i++;if(i>1)s+=":nth-of-type("+i+")";out.unshift(s)}return out.join(" > ")}
document.addEventListener("mouseover",function(e){if(!pin)return;un();hl=e.target;hl.__o=hl.style.outline;hl.__oo=hl.style.outlineOffset;hl.style.outline="2px solid #C6F24E";hl.style.outlineOffset="2px"},true);
document.addEventListener("click",function(e){if(!pin)return;e.preventDefault();e.stopPropagation();un();var t=e.target,r=t.getBoundingClientRect();
parent.postMessage({pv:"picked",selector:sel(t),tag:t.tagName.toLowerCase(),text:((t.innerText||t.alt||t.value||t.getAttribute("aria-label")||"")+"").replace(/\\s+/g," ").trim().slice(0,200),
html:t.outerHTML.slice(0,600),rect:{x:Math.round(r.left),y:Math.round(r.top),w:Math.round(r.width),h:Math.round(r.height)},vw:innerWidth,vh:innerHeight,path:location.pathname.slice(P.length)||"/"},"*")},true);
addEventListener("scroll",function(){parent.postMessage({pv:"scrolled",y:scrollY},"*")},{passive:true});
parent.postMessage({pv:"ready",path:location.pathname.slice(P.length)||"/",title:document.title},"*");
})();</script>""" % p


ATTR = re.compile(r"""(\s(?:src|href|action|poster|data-src|formaction)\s*=\s*)(["'])/(?!/)""", re.I)
SRCSET = re.compile(r"""(\ssrcset\s*=\s*)(["'])([^"']*)\2""", re.I)
CSSURL = re.compile(r"""url\(\s*(["']?)/(?!/)""", re.I)
JSIMP = re.compile(r"""((?:\bfrom|\bimport)\s*\(?\s*)(["'])/(?!/)""")


def rewrite(text: str, kind: str, tok: str) -> str:
    p = f"/pv/{tok}/"
    if kind == "html":
        text = ATTR.sub(lambda m: f"{m.group(1)}{m.group(2)}{p}", text)
        text = SRCSET.sub(lambda m: m.group(1) + m.group(2) + re.sub(r"(^|,\s*)/(?!/)", lambda x: x.group(1) + p, m.group(3)) + m.group(2), text)
        text = CSSURL.sub(lambda m: f"url({m.group(1)}{p}", text)
        text = JSIMP.sub(lambda m: f"{m.group(1)}{m.group(2)}{p}", text)
        inj = _inject(tok)
        m = re.search(r"<head[^>]*>", text, re.I)
        if m:
            return text[:m.end()] + inj + text[m.end():]
        m = re.search(r"<html[^>]*>", text, re.I)
        return (text[:m.end()] + inj + text[m.end():]) if m else inj + text
    if kind == "css":
        return CSSURL.sub(lambda m: f"url({m.group(1)}{p}", text)
    if kind == "js":
        return JSIMP.sub(lambda m: f"{m.group(1)}{m.group(2)}{p}", text)
    return text


def _kind(mime: str) -> str:
    mime = (mime or "").split(";")[0].strip().lower()
    if mime == "text/html":
        return "html"
    if mime == "text/css":
        return "css"
    if mime in ("application/javascript", "text/javascript", "application/x-javascript"):
        return "js"
    return ""


def _headers(extra: dict | None = None) -> dict:
    # страница превью работает в «пустом» происхождении (sandbox), поэтому её собственные запросы к /pv/… — кросс-доменные:
    # разрешаем их без cookie. Доступ к превью и так только по секретной ссылке
    h = {"Content-Security-Policy": CSP, "Cache-Control": "no-store", "X-Content-Type-Options": "nosniff", "Referrer-Policy": "no-referrer",
         "Access-Control-Allow-Origin": "*"}
    h.update(extra or {})
    return h


async def serve(request: Request, tok: str, path: str) -> Response:
    t = _tokens.get(tok)
    if not t or time.time() - t["created"] > TTL:
        return Response("Ссылка превью устарела — открой превью в панели заново", status_code=404, media_type="text/plain; charset=utf-8")
    if request.method == "OPTIONS" and request.headers.get("access-control-request-method"):
        return Response(status_code=204, headers=_headers({
            "Access-Control-Allow-Methods": "GET, POST, PUT, PATCH, DELETE, HEAD, OPTIONS",
            "Access-Control-Allow-Headers": request.headers.get("access-control-request-headers", "*"),
            "Access-Control-Max-Age": "600"}))
    if t["kind"] == "files":
        return _serve_file(t, tok, path)
    return await _proxy(request, t, tok, path)


def _serve_file(t: dict, tok: str, path: str) -> Response:
    root = t["root"]
    rel = (path or "").split("?")[0].lstrip("/") or "index.html"
    try:
        p = tools.safe_path(root, rel)
    except RuntimeError:
        return Response("Нет доступа", status_code=403)
    if os.path.isdir(p):
        p = os.path.join(p, "index.html")
    if not os.path.isfile(p):
        return Response(f"Нет файла {rel}", status_code=404, media_type="text/plain; charset=utf-8", headers=_headers())
    mime = mimetypes.guess_type(p)[0] or "application/octet-stream"
    k = _kind(mime)
    if k and os.path.getsize(p) < 20_000_000:
        text = open(p, encoding="utf-8", errors="replace").read()
        return Response(rewrite(text, k, tok), media_type=mime + "; charset=utf-8", headers=_headers())
    return FileResponse(p, media_type=mime, headers=_headers())


HOP = {"host", "cookie", "connection", "keep-alive", "transfer-encoding", "upgrade", "content-length", "accept-encoding", "origin", "referer"}


async def _proxy(request: Request, t: dict, tok: str, path: str) -> Response:
    base = f"http://127.0.0.1:{t['port']}"
    url = f"{base}/{path or ''}"
    if request.url.query:
        url += "?" + request.url.query
    headers = {k: v for k, v in request.headers.items() if k.lower() not in HOP}
    headers["host"] = f"127.0.0.1:{t['port']}"
    body = await request.body()
    try:
        async with httpx.AsyncClient(timeout=60, follow_redirects=False) as c:
            r = await c.request(request.method, url, headers=headers, content=body)
    except httpx.HTTPError as e:
        return Response(f"Сайт на порту {t['port']} не отвечает: {e}", status_code=502, media_type="text/plain; charset=utf-8", headers=_headers())
    out = {}
    for k, v in r.headers.items():
        kl = k.lower()
        if kl in ("content-length", "content-encoding", "transfer-encoding", "connection", "set-cookie",
                  "content-security-policy", "x-frame-options", "strict-transport-security"):
            continue
        if kl == "location":
            if v.startswith(base):
                v = v[len(base):] or "/"
            if v.startswith("/") and not v.startswith("//"):
                v = f"/pv/{tok}{v}"
        out[k] = v
    mime = r.headers.get("content-type", "")
    k = _kind(mime)
    content = r.content
    if k:
        content = rewrite(r.text, k, tok).encode("utf-8")
    return Response(content, status_code=r.status_code, headers=_headers(out))
