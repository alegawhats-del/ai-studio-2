"""Общий терминал: одна живая сессия, в которой работают и человек (в панели студии), и ИИ (инструментом terminal).

Сессия — это настоящий терминал (PTY): локальная оболочка в рабочей папке чата под пользователем-песочницей,
оболочка самого сервера (только главный админ с полным доступом) или SSH к удалённому серверу из Настроек.
Всё, что печатается в терминал, видят все подключённые вкладки и ИИ: у ИИ своя метка «прочитано до сюда»,
поэтому он видит и свои команды, и то, что делал человек.

Ключи SSH хранятся в базе зашифрованными (ключ шифрования — data/secret.key, создаётся один раз)
и расшифровываются во временный файл только на время подключения.
"""
import asyncio
import fcntl
import hashlib
import json
import logging
import os
import pty
import re
import secrets
import shlex
import shutil
import signal
import socket
import struct
import subprocess
import termios
import tempfile
import time

from . import db, tools

log = logging.getLogger("aistudio.term")

BUF_MAX = 512 * 1024          # сколько последних байт терминала держим (для новых вкладок и для ИИ)
IDLE_CLOSE = 4 * 3600          # сессию без вкладок и без вывода закрываем через 4 часа
SRV_IDLE_CLOSE = 15 * 60       # подключение к удалённому серверу — через 15 минут тишины: не держать единственный слот сервера зря
SSH_DIR = os.path.join(db.DATA_DIR, "ssh")
KEY_FILE = os.path.join(db.DATA_DIR, "secret.key")

db.ex("""
CREATE TABLE IF NOT EXISTS servers(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  user_id INTEGER NOT NULL,
  name TEXT NOT NULL,
  host TEXT NOT NULL,
  port INTEGER NOT NULL DEFAULT 22,
  username TEXT NOT NULL DEFAULT 'root',
  key_enc TEXT NOT NULL DEFAULT '',
  pub TEXT NOT NULL DEFAULT '',
  auto INTEGER NOT NULL DEFAULT 0,
  note TEXT NOT NULL DEFAULT '',
  created REAL NOT NULL
)""")


# ---------------- шифрование ключей ----------------

def _fernet():
    from cryptography.fernet import Fernet

    if not os.path.isfile(KEY_FILE):
        os.makedirs(os.path.dirname(KEY_FILE), exist_ok=True)
        fd = os.open(KEY_FILE, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "w") as f:
            f.write(Fernet.generate_key().decode())
    return Fernet(open(KEY_FILE).read().strip().encode())


def _enc(text: str) -> str:
    return _fernet().encrypt(text.encode()).decode() if text else ""


def _dec(text: str) -> str:
    return _fernet().decrypt(text.encode()).decode() if text else ""


# ---------------- серверы ----------------

NAME_OK = re.compile(r"^[\w .\-]{1,40}$", re.U)
HOST_OK = re.compile(r"^[A-Za-z0-9.\-:\[\]]{1,253}$")
USER_OK = re.compile(r"^[a-z_][a-z0-9_.\-]{0,31}$", re.I)


def _pub(r) -> dict:
    return {"id": r["id"], "name": r["name"], "host": r["host"], "port": r["port"], "username": r["username"],
            "auto": bool(r["auto"]), "note": r["note"], "pub": r["pub"], "has_key": bool(r["key_enc"]), "ai_off": ai_blocked(r["id"])}


def _is_owner(user_id) -> bool:
    try:
        return bool(user_id) and user_id == db.owner_id()
    except Exception:  # noqa: BLE001
        return False


def servers(user_id: int) -> list:
    """Серверы пользователя. Главному администратору — ещё и серверы всех сотрудников (с пометкой, чей)."""
    own = [_pub(r) for r in db.q("SELECT * FROM servers WHERE user_id=? ORDER BY name", (user_id,))]
    if not _is_owner(user_id):
        return own
    rows = db.q("SELECT s.*, u.username AS owner_name FROM servers s JOIN users u ON u.id=s.user_id "
                "WHERE s.user_id<>? ORDER BY u.username, s.name", (user_id,))
    return own + [dict(_pub(r), user=r["owner_name"], foreign=True) for r in rows]


def server(user_id: int, sid=None, name: str = ""):
    owner = _is_owner(user_id)
    if sid:
        if owner:
            return db.q1("SELECT * FROM servers WHERE id=?", (int(sid),))
        return db.q1("SELECT * FROM servers WHERE id=? AND user_id=?", (int(sid), user_id))
    if name:
        n = name.strip().lower()
        rows = db.q("SELECT * FROM servers WHERE user_id=?", (user_id,))
        if owner:  # сначала свои, потом сотрудников; «имя (логин)» — точно чей
            rows = list(rows) + list(db.q("SELECT s.*, u.username AS owner_name FROM servers s JOIN users u ON u.id=s.user_id "
                                          "WHERE s.user_id<>?", (user_id,)))
        for r in rows:
            full = f"{r['name']} ({r['owner_name']})".lower() if "owner_name" in r.keys() else ""
            if r["name"].lower() == n or r["host"].lower() == n or (full and full == n):
                return r
    return None


def _gen_key():
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

    k = Ed25519PrivateKey.generate()
    priv = k.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.OpenSSH, serialization.NoEncryption()).decode()
    pub = k.public_key().public_bytes(serialization.Encoding.OpenSSH, serialization.PublicFormat.OpenSSH).decode() + " ai-studio"
    return priv, pub


def save_server(user_id: int, data: dict, sid=None) -> dict:
    name = (data.get("name") or "").strip()
    host = (data.get("host") or "").strip()
    username = (data.get("username") or "root").strip()
    port = int(data.get("port") or 22)
    if not NAME_OK.match(name):
        raise ValueError("Имя сервера: до 40 символов, буквы, цифры, пробел, точка, дефис")
    if not HOST_OK.match(host):
        raise ValueError("Адрес сервера: домен или IP")
    if not USER_OK.match(username):
        raise ValueError("Пользователь SSH: латиница, например root")
    if not 1 <= port <= 65535:
        raise ValueError("Порт SSH: 1–65535")
    if db.q1("SELECT 1 FROM servers WHERE user_id=? AND lower(name)=lower(?) AND id!=?", (user_id, name, sid or 0)):
        raise ValueError("Сервер с таким именем уже есть")
    fields = {"name": name, "host": host, "port": port, "username": username,
              "auto": 1 if data.get("auto") else 0, "note": (data.get("note") or "").strip()[:300]}
    key_mode = data.get("key_mode") or ""
    if key_mode == "generate":
        priv, pub = _gen_key()
        fields.update(key_enc=_enc(priv), pub=pub)
    elif key_mode == "paste" and (data.get("private_key") or "").strip():
        from . import sshkeys
        priv, pub = sshkeys.normalize(data["private_key"], data.get("passphrase") or "")
        fields.update(key_enc=_enc(priv), pub=pub)
    elif key_mode == "saved":
        from . import sshkeys
        k = sshkeys.get(user_id, data.get("key_id")) if data.get("key_id") else None
        if not k:
            raise ValueError("Этого ключа уже нет: выбери другой")
        fields.update(key_enc=k["key_enc"], pub=k["pub"])
    if sid:
        sets = ", ".join(f"{k}=?" for k in fields)
        if _is_owner(user_id):  # главный администратор может править и серверы сотрудников
            db.ex(f"UPDATE servers SET {sets} WHERE id=?", (*fields.values(), sid))
        else:
            db.ex(f"UPDATE servers SET {sets} WHERE id=? AND user_id=?", (*fields.values(), sid, user_id))
    else:
        if "key_enc" not in fields:
            raise ValueError("Нужен ключ: загрузи свой или создай новый")
        sid = db.ex(f"INSERT INTO servers({', '.join(fields)}, user_id, created) VALUES({', '.join('?' * len(fields))}, ?, ?)",
                    (*fields.values(), user_id, time.time()))
    return _pub(db.q1("SELECT * FROM servers WHERE id=?", (sid,)))


def delete_server(user_id: int, sid: int):
    owner = _is_owner(user_id)
    for k in [k for k, s in _sessions.items() if s.target == f"srv:{sid}" and (owner or s.user_id == user_id)]:
        _sessions.pop(k).close()
    if owner:
        db.ex("DELETE FROM servers WHERE id=?", (sid,))
    else:
        db.ex("DELETE FROM servers WHERE id=? AND user_id=?", (sid, user_id))


def _keyfile(srv) -> str:
    """Расшифровать ключ во временный файл 0600 (удаляется при закрытии сессии)."""
    run = os.path.join(SSH_DIR, "run")
    os.makedirs(run, mode=0o700, exist_ok=True)
    p = os.path.join(run, f"k{srv['id']}-{secrets.token_hex(6)}")
    fd = os.open(p, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w") as f:
        f.write(_dec(srv["key_enc"]))
    return p


def clean_run():
    """После аварийной остановки могли остаться расшифрованные временные ключи: при запуске студии убираем их."""
    run = os.path.join(SSH_DIR, "run")
    for f in os.listdir(run) if os.path.isdir(run) else []:
        try:
            os.remove(os.path.join(run, f))
        except OSError:
            pass


def _ssh_base(srv, keyfile: str) -> list:
    os.makedirs(SSH_DIR, mode=0o700, exist_ok=True)
    # ControlMaster: терминал, туннели превью и проверки идут внутри ОДНОГО TCP-подключения к серверу,
    # чтобы не занимать лишние подключения (у многих серверов их лимит — одно)
    # В имени сокета — отпечаток ключа: с другим ключом чужим открытым подключением не воспользоваться
    tag = hashlib.sha256(" ".join((srv["pub"] or "").split()[:2]).encode()).hexdigest()[:6]
    return ["ssh", "-i", keyfile, "-p", str(srv["port"]), "-o", "IdentitiesOnly=yes",
            "-o", "StrictHostKeyChecking=accept-new", "-o", f"UserKnownHostsFile={os.path.join(SSH_DIR, 'known_hosts')}",
            "-o", "ServerAliveInterval=30", "-o", "ConnectTimeout=15",
            "-o", "ControlMaster=auto", "-o", f"ControlPath={os.path.join(SSH_DIR, f'cm{tag}%C')}", "-o", "ControlPersist=120"]


async def install_key(user_id: int, sid: int, password: str) -> str:
    """Один раз заходит на сервер по паролю и добавляет публичный ключ студии в authorized_keys.
    Пароль никуда не сохраняется: живёт только в памяти этого вызова и в окружении одного процесса ssh."""
    srv = server(user_id, sid)
    if not srv:
        raise ValueError("Нет такого сервера")
    if not password:
        raise ValueError("Пароль пустой")
    if not shutil.which("ssh"):
        raise ValueError("На сервере студии нет ssh: apt-get install -y openssh-client")
    pub = (srv.get("pub") or "").strip()
    if not pub.startswith("ssh-"):
        raise ValueError("У сервера нет ключа студии — сохрани сервер с «Ключ: создать новый»")
    os.makedirs(SSH_DIR, mode=0o700, exist_ok=True)
    fd, askpass = tempfile.mkstemp(prefix="askpass-", dir=SSH_DIR)
    with os.fdopen(fd, "w") as f:
        f.write('#!/bin/sh\nprintf \'%s\\n\' "$AISTUDIO_SSH_PASS"\n')
    os.chmod(askpass, 0o700)
    # ключ добавляется, только если его там ещё нет; права на ~/.ssh — как требует sshd
    remote = ("umask 077; mkdir -p ~/.ssh && touch ~/.ssh/authorized_keys && "
              f"(grep -qxF {shlex.quote(pub)} ~/.ssh/authorized_keys || echo {shlex.quote(pub)} >> ~/.ssh/authorized_keys) && "
              "chmod 700 ~/.ssh && chmod 600 ~/.ssh/authorized_keys && echo key-installed && hostname")
    env = dict(os.environ, SSH_ASKPASS=askpass, SSH_ASKPASS_REQUIRE="force", DISPLAY=os.environ.get("DISPLAY", ":0"),
               AISTUDIO_SSH_PASS=password)
    try:
        proc = await asyncio.create_subprocess_exec(
            "ssh", "-p", str(srv["port"]), "-o", "StrictHostKeyChecking=accept-new",
            "-o", f"UserKnownHostsFile={os.path.join(SSH_DIR, 'known_hosts')}", "-o", "ConnectTimeout=15",
            "-o", "PubkeyAuthentication=no", "-o", "PreferredAuthentications=password,keyboard-interactive",
            "-o", "NumberOfPasswordPrompts=1", f"{srv['username']}@{srv['host']}", remote,
            stdin=asyncio.subprocess.DEVNULL, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT,
            env=env, start_new_session=True)
        out, _ = await asyncio.wait_for(proc.communicate(), 40)
        text = out.decode(errors="replace").strip()
        if proc.returncode != 0 or "key-installed" not in text:
            if "Permission denied" in text:
                text = "Пароль не подошёл (или вход по паролю на сервере выключен)."
            raise ValueError(text[-600:] or f"ssh вернул код {proc.returncode}")
        return text.replace("key-installed", "Ключ студии добавлен на сервер").strip()
    except asyncio.TimeoutError:
        raise ValueError("Сервер не ответил за 40 секунд (адрес, порт, firewall?)")
    finally:
        password = ""
        env.pop("AISTUDIO_SSH_PASS", None)
        try:
            os.remove(askpass)
        except OSError:
            pass


async def test_server(user_id: int, sid: int) -> str:
    srv = server(user_id, sid)
    if not srv:
        raise ValueError("Нет такого сервера")
    if not shutil.which("ssh"):
        raise ValueError("На сервере студии нет ssh: apt-get install -y openssh-client")
    kf = _keyfile(srv)
    try:
        proc = await asyncio.create_subprocess_exec(
            *_ssh_base(srv, kf), "-o", "BatchMode=yes", f"{srv['username']}@{srv['host']}", "echo ok; hostname; uname -sr",
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT)
        out, _ = await asyncio.wait_for(proc.communicate(), 25)
        text = out.decode(errors="replace").strip()
        if proc.returncode != 0:
            if "Permission denied" in text:
                text += "\n\nКлюч не принят: добавь публичный ключ из карточки сервера в ~/.ssh/authorized_keys на том сервере."
            raise ValueError(text[-800:] or f"ssh вернул код {proc.returncode}")
        return text
    except asyncio.TimeoutError:
        raise ValueError("Сервер не ответил за 25 секунд (адрес, порт, firewall?)")
    finally:
        try:
            os.remove(kf)
        except OSError:
            pass


# ---------------- сессии ----------------

ANSI = re.compile(r"\x1b\[[0-?]*[ -/]*[@-~]|\x1b\][^\x07\x1b]*(\x07|\x1b\\)|\x1b[()][A-Za-z0-9]|\x1b[=>78NOMc]|[\x00-\x08\x0b\x0e-\x1f\x7f]")
PROMPT = re.compile(r"[\$#%>❯]\s*$")


def clean(raw: bytes) -> str:
    """Текст терминала для модели: без цветов и служебных последовательностей, с учётом \\r (перерисовка строки)."""
    text = ANSI.sub("", raw.decode("utf-8", errors="replace").replace("\r\n", "\n"))
    lines = []
    for line in text.split("\n"):
        if "\r" in line:
            line = [x for x in line.split("\r") if x][-1] if line.strip("\r") else ""
        lines.append(line.rstrip())
    return re.sub(r"\n{3,}", "\n\n", "\n".join(lines)).strip("\n")


class Session:
    def __init__(self, key: str, user_id: int, ws: str, target: str, title: str):
        self.key, self.user_id, self.ws, self.target, self.title = key, user_id, ws, target, title
        self.buf = bytearray()
        self.total = 0           # сколько байт всего прошло через терминал
        self.ai_pos = 0          # до куда терминал прочитан ИИ
        self.human_at = 0.0      # когда человек последний раз печатал
        self.human_since_ai = 0  # сколько нажатий человека после последнего чтения ИИ
        self.subs: set[asyncio.Queue] = set()
        self.proc = None
        self.fd = -1
        self.keyfile = ""
        self.used = time.time()
        self.ai_busy = asyncio.Lock()
        self.ai_at = 0.0         # когда ИИ последний раз что-то делал в этой сессии
        self.ctl = None          # команда ssh -O exit для общего подключения к серверу
        self.dead = False
        self.fresh = True        # только что открыта: сначала дождаться приглашения (баннер SSH, загрузка оболочки)

    # -- запуск
    def start(self, argv: list, env: dict, cwd: str, as_sbx: bool):
        master, slave = pty.openpty()
        self._winsize(master, 32, 110)

        def child():
            os.setsid()
            fcntl.ioctl(0, termios.TIOCSCTTY, 0)

        self.proc = subprocess.Popen(argv, stdin=slave, stdout=slave, stderr=slave, cwd=cwd, env=env,
                                     preexec_fn=child, close_fds=True)
        os.close(slave)
        self.fd = master
        os.set_blocking(master, False)
        asyncio.get_running_loop().add_reader(master, self._on_read)

    @staticmethod
    def _winsize(fd, rows, cols):
        try:
            fcntl.ioctl(fd, termios.TIOCSWINSZ, struct.pack("HHHH", rows, cols, 0, 0))
        except OSError:
            pass

    def resize(self, cols: int, rows: int):
        if self.fd >= 0:
            self._winsize(self.fd, max(5, min(rows, 200)), max(20, min(cols, 400)))

    def _on_read(self):
        try:
            data = os.read(self.fd, 65536)
        except (BlockingIOError, InterruptedError):
            return
        except OSError:
            data = b""
        if not data:
            self._ended()
            return
        self._push(data)

    def _push(self, data: bytes):
        self.buf.extend(data)
        self.total += len(data)
        if len(self.buf) > BUF_MAX:
            del self.buf[: len(self.buf) - BUF_MAX]
        self.used = time.time()
        for q in list(self.subs):
            try:
                q.put_nowait(data)
            except asyncio.QueueFull:
                pass

    def _ended(self):
        if self.dead:
            return
        self.dead = True
        try:
            asyncio.get_running_loop().remove_reader(self.fd)
        except (ValueError, OSError, RuntimeError):
            pass
        code = self.proc.poll() if self.proc else None
        self._push(f"\r\n\x1b[2m[сессия завершена{'' if code is None else f', код {code}'} — открой терминал снова, чтобы начать новую]\x1b[0m\r\n".encode())
        self._cleanup_key()

    def _cleanup_key(self):
        if self.keyfile:
            try:
                os.remove(self.keyfile)
            except OSError:
                pass
            self.keyfile = ""

    def alive(self) -> bool:
        return not self.dead and self.proc is not None and self.proc.poll() is None

    def write(self, data: bytes, human: bool = False):
        if not self.alive():
            raise RuntimeError("Сессия терминала завершена")
        if human:
            self.human_at = time.time()
            self.human_since_ai += 1
        self.used = time.time()
        view = memoryview(data)
        while view:
            try:
                n = os.write(self.fd, view)
                view = view[n:]
            except BlockingIOError:
                time.sleep(0.01)

    def text_since(self, pos: int) -> str:
        start = max(0, len(self.buf) - (self.total - pos))
        return clean(bytes(self.buf[start:]))

    def tail(self, chars: int = 6000) -> str:
        t = clean(bytes(self.buf[-chars * 3:]))
        return t[-chars:]

    def close(self):
        if self.ctl:
            # закрыли сессию — отпускаем и общее подключение к серверу, чтобы слот сразу освободился
            # (туннели превью к этому серверу тоже закроются)
            try:
                subprocess.run(self.ctl, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=5)
            except Exception:  # noqa: BLE001
                pass
            self.ctl = None
        if self.proc and self.proc.poll() is None:
            try:
                os.killpg(self.proc.pid, signal.SIGHUP)
            except (ProcessLookupError, PermissionError):
                pass
            try:
                self.proc.wait(2)
            except subprocess.TimeoutExpired:
                try:
                    os.killpg(self.proc.pid, signal.SIGKILL)
                except (ProcessLookupError, PermissionError):
                    pass
        if not self.dead:
            self._ended()
        try:
            os.close(self.fd)
        except OSError:
            pass
        self._cleanup_key()


_sessions: dict[str, Session] = {}
_reaper = None

PS1 = r"\[\e[1;32m\]\u@студия\[\e[0m\]:\[\e[1;34m\]\w\[\e[0m\]\$ "


def _env(home: str) -> dict:
    env = {
        "PATH": "/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin",
        "LANG": "C.UTF-8", "LC_ALL": "C.UTF-8", "TERM": "xterm-256color", "COLORTERM": "truecolor",
        "HOME": home, "PS1": PS1, "PIP_BREAK_SYSTEM_PACKAGES": "1", "PYTHONUNBUFFERED": "1",
    }
    proxy = tools.cfg("proxy_url").strip()
    if proxy:
        for k in ("HTTP_PROXY", "HTTPS_PROXY", "http_proxy", "https_proxy"):
            env[k] = proxy
    return env


def targets(user: dict, owner: bool) -> list:
    """Куда можно открыть терминал этому пользователю."""
    out = []
    if user.get("is_admin") or user.get("can_exec"):
        out.append({"id": "local", "title": "Рабочая папка", "kind": "local"})
    if owner and tools.server_access_on():
        out.append({"id": "root", "title": "Сервер студии (root)", "kind": "root"})
    for s in servers(user["id"]):
        out.append({"id": f"srv:{s['id']}", "title": s["name"] + (f" ({s['user']})" if s.get("foreign") else ""),
                    "kind": "server", "host": s["host"], "auto": s["auto"], "foreign": bool(s.get("foreign")),
                    "state": server_state(s["id"])})
    return out


def resolve_target(user: dict, owner: bool, target: str) -> str:
    """Нормализовать цель: local, root или srv:ID (в том числе по имени сервера). Ошибка — если нельзя."""
    t = (target or "").strip()
    local_ok = bool(user.get("is_admin") or user.get("can_exec"))
    if not t and not local_ok:
        own = servers(user["id"])
        if len(own) == 1:
            t = f"srv:{own[0]['id']}"  # единственный сервер пользователя — цель по умолчанию
    if t in ("local", "", "папка", "workspace"):
        if not local_ok:
            names = ", ".join(s["name"] for s in servers(user["id"]))
            raise PermissionError("Команды в рабочей папке студии этому пользователю не разрешены"
                                  + (f". Укажи target — один из серверов: {names}" if names else ""))
        return "local"
    if t in ("root", "server", "сервер студии"):
        if not (owner and tools.server_access_on()):
            raise PermissionError("Оболочка сервера студии — только у главного администратора с включённым полным доступом")
        return "root"
    sid = t[4:] if t.startswith("srv:") else ""
    srv = server(user["id"], sid=int(sid)) if sid.isdigit() else server(user["id"], name=t)
    if not srv:
        names = ", ".join(s["name"] for s in servers(user["id"])) or "нет ни одного — добавь в Настройки → Серверы"
        raise PermissionError(f"Нет сервера «{target}». Есть: {names}")
    return f"srv:{srv['id']}"


def session_key(user_id: int, ws: str, target: str) -> str:
    # к удалённому серверу — одно подключение на всю студию: все чаты, ИИ и люди работают в одной SSH-сессии.
    # Многие серверы держат только одно подключение, а второе выбивает первое
    if target.startswith("srv:"):
        return hashlib.sha1(f"srv|{target}".encode()).hexdigest()[:20]
    return hashlib.sha1(f"{user_id}|{ws}|{target}".encode()).hexdigest()[:20]


def _can_see(s, user_id: int) -> bool:
    if s.target.startswith("srv:"):
        return s.user_id == user_id or server(user_id, sid=int(s.target[4:])) is not None
    return s.user_id == user_id


def ai_blocked(sid) -> bool:
    return db.get_setting(f"srv_ai_off:{int(sid)}", "") == "1"


def set_ai_blocked(sid: int, off: bool) -> None:
    """Отключить ИИ от сервера: прервать его команду, закрыть подключение и не пускать обратно, пока не вернут."""
    db.set_setting(f"srv_ai_off:{int(sid)}", "1" if off else "")
    if not off:
        return
    s = _sessions.pop(session_key(0, "", f"srv:{int(sid)}"), None)
    if s:
        try:
            if s.alive():
                s.write(b"\x03")  # ctrl-c: прервать то, что сейчас выполняется
                time.sleep(0.3)
        except Exception:  # noqa: BLE001
            pass
        s.close()
    for k in [k for k in _tunnels if k[1] == int(sid)]:
        t = _tunnels.pop(k)
        try:
            t["proc"].kill()
        except ProcessLookupError:
            pass


def server_state(sid: int) -> dict:
    """Кто сейчас на сервере: открыта ли сессия студии, работает ли в ней ИИ, печатал ли человек."""
    s = _sessions.get(session_key(0, "", f"srv:{sid}"))
    off = ai_blocked(sid)
    if not s or not s.alive():
        return {"open": False, "ai": False, "human": False, "ai_off": off}
    now = time.time()
    return {"open": True, "ai": not off and (s.ai_busy.locked() or now - s.ai_at < 90), "human": now - s.human_at < 90, "ai_off": off}


async def open_session(user: dict, ws: str, target: str) -> Session:
    global _reaper
    key = session_key(user["id"], ws, target)
    s = _sessions.get(key)
    if s and s.alive():
        return s
    if s:
        s.close()
    if target == "local":
        title = "Рабочая папка"
        ids = tools._sbx_ids()
        if os.geteuid() == 0 and ids and shutil.which("runuser"):
            env = _env(ids[2])
            argv = ["runuser", "-u", tools.SBX_USER, "--", "env", f"PS1={PS1}", "bash", "--noprofile", "--norc", "-i"]
        elif tools.ALLOW_UNSANDBOXED or os.geteuid() != 0:
            env = _env(ws)
            argv = ["bash", "--noprofile", "--norc", "-i"]
        else:
            raise RuntimeError("Песочница для команд не настроена на сервере (bash install.sh redo sandbox)")
        s = Session(key, user["id"], ws, target, title)
        s.start(argv, env, ws, True)
    elif target == "root":
        s = Session(key, user["id"], ws, target, "Сервер студии")
        root_dir = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
        s.start(["bash", "--noprofile", "--norc", "-i"], _env(os.path.expanduser("~")), root_dir, False)
    else:
        srv = server(user["id"], sid=int(target[4:]))
        if not srv:
            raise RuntimeError("Сервер удалён")
        if not shutil.which("ssh"):
            raise RuntimeError("На сервере студии нет ssh: apt-get install -y openssh-client")
        s = Session(key, user["id"], ws, target, srv["name"])
        s.keyfile = _keyfile(srv)
        env = _env(os.path.expanduser("~"))
        s.ctl = _ssh_base(srv, s.keyfile) + ["-O", "exit", f"{srv['username']}@{srv['host']}"]
        s.start(_ssh_base(srv, s.keyfile) + ["-tt", f"{srv['username']}@{srv['host']}"], env, ws, False)
    _sessions[key] = s
    if _reaper is None or _reaper.done():
        _reaper = asyncio.create_task(_reap())
    return s


def find(user_id: int, ws: str, target: str):
    s = _sessions.get(session_key(user_id, ws, target))
    return s if s and s.alive() else None


def sessions_for(user_id: int, ws: str) -> list:
    return [s for s in _sessions.values() if s.alive() and _can_see(s, user_id) and (s.ws == ws or s.target.startswith("srv:"))]


def close(user_id: int, ws: str, target: str):
    s = _sessions.pop(session_key(user_id, ws, target), None)
    if s:
        s.close()


async def _reap():
    while True:
        await asyncio.sleep(60)
        now = time.time()

        def idle(s):
            limit = SRV_IDLE_CLOSE if s.target.startswith("srv:") else IDLE_CLOSE
            return not s.subs and not s.ai_busy.locked() and now - max(s.used, s.ai_at, s.human_at) > limit
        for k in [k for k, s in _sessions.items() if idle(s) or s.dead and now - s.used > 600]:
            s = _sessions.pop(k, None)
            if s:
                s.close()


# ---------------- ИИ в терминале ----------------

KEYS = {"enter": "\r", "ctrl-c": "\x03", "ctrl-d": "\x04", "ctrl-z": "\x1a", "ctrl-l": "\x0c", "ctrl-a": "\x01", "ctrl-e": "\x05",
        "ctrl-u": "\x15", "ctrl-r": "\x12", "tab": "\t", "esc": "\x1b", "up": "\x1b[A", "down": "\x1b[B", "right": "\x1b[C",
        "left": "\x1b[D", "backspace": "\x7f", "space": " ", "q": "q", "y": "y", "n": "n"}
OUT_LIMIT = 12000


def _trim(text: str) -> str:
    if len(text) <= OUT_LIMIT:
        return text
    return "…(начало вывода обрезано)\n" + text[-OUT_LIMIT:]


async def _settle(s: Session, start: int, wait: float, min_wait: float = 0.6):
    """Ждать, пока терминал затихнет: вернуть (готово ли — видно приглашение, затих ли вывод)."""
    t0 = time.time()
    last, quiet_from = s.total, time.time()
    while time.time() - t0 < wait:
        await asyncio.sleep(0.2)
        if not s.alive():
            return True, True
        if s.total != last:
            last, quiet_from = s.total, time.time()
            continue
        quiet = time.time() - quiet_from
        if time.time() - t0 < min_wait or s.total == start:
            continue
        tail = s.text_since(max(start, s.total - 600)).rstrip("\n").split("\n")[-1] if s.total > start else ""
        if quiet >= 0.8 and PROMPT.search(tail):
            return True, True
        if quiet >= 5:
            return False, True  # программа ждёт ввода или работает молча
    return False, False


NO_ACCESS = ("Для первого подключения нужен SSH-ключ пользователя (key — название загруженного ключа) или пароль (password). Загруженных ключей нет: "
             "попроси пользователя прикрепить файл ключа скрепкой в чате или загрузить его в «Серверы» → «Загрузить SSH-ключ».")


def _plain_err(e) -> str:
    return str(e).split("\n\nКлюч не принят:")[0]


def _pick_key(user_id: int, name: str, has_other: bool):
    """Какой загруженный ключ взять: названный; если не назван и другого способа войти нет — единственный."""
    from . import sshkeys

    have = sshkeys.names(user_id)
    if name.strip():
        k = sshkeys.get(user_id, name=name)
        if not k:
            raise RuntimeError(f"Нет загруженного SSH-ключа «{name}». " + ("Есть: " + ", ".join(f"«{n}»" for n in have) if have else NO_ACCESS))
        return k
    return sshkeys.get(user_id, name=have[0]) if len(have) == 1 and not has_other else None


async def ai_connect(user: dict, args: dict) -> tuple[str, dict]:
    """ИИ подключает сервер по данным, которые пользователь дал в чате: адрес, логин и пароль (или приватный ключ).
    Сервер сохраняется в «Серверах» пользователя с ключом студии; пароль используется один раз и нигде не хранится."""
    host = str(args.get("host") or "").strip()
    username = str(args.get("username") or "root").strip() or "root"
    port = int(args.get("port") or 22)
    password = str(args.get("password") or "")
    pkey = str(args.get("private_key") or "").strip()
    saved = _pick_key(user["id"], str(args.get("key") or ""), bool(password or pkey))
    if not host:
        raise RuntimeError("Для connect нужен host (адрес сервера), username и key (название загруженного ключа) или password")
    existing = next((r for r in db.q("SELECT * FROM servers WHERE user_id=?", (user["id"],))
                     if r["host"].lower() == host.lower() and r["username"] == username and int(r["port"]) == port), None)
    if existing and ai_blocked(existing["id"]):
        raise PermissionError(f"Пользователь отключил ИИ от сервера «{existing['name']}». Не подключайся, пока он не вернёт доступ.")
    if existing:
        sid, name = existing["id"], existing["name"]
        try:
            await test_server(user["id"], sid)
            return (f"Сервер уже подключён как «{name}» ({username}@{host}:{port}), вход по ключу работает. "
                    f"Работай на нём: action=run, target=\"{name}\"."), {"action": "connect", "target": f"srv:{sid}", "title": name}
        except ValueError:
            pass
        if pkey or saved:
            try:
                save_server(user["id"], {"name": name, "host": host, "port": port, "username": username, "auto": existing["auto"], "note": existing["note"],
                                         "key_mode": "saved" if saved else "paste", "key_id": saved and saved["id"], "private_key": pkey}, sid)
            except ValueError as e:
                raise RuntimeError(str(e))
    else:
        base = re.sub(r"[^\w .\-]", "", str(args.get("name") or host), flags=re.U).strip()[:40] or "Сервер"
        name, i = base, 1
        while db.q1("SELECT 1 FROM servers WHERE user_id=? AND lower(name)=lower(?)", (user["id"], name)):
            i += 1
            name = f"{base[:36]} {i}"
        if not pkey and not saved and not password:
            from . import sshkeys
            have = sshkeys.names(user["id"])
            if have:
                raise RuntimeError("Не указано, чем входить. Загруженные SSH-ключи: " + ", ".join(f"«{n}»" for n in have) + ". Передай key; какой подходит, спроси у пользователя, наугад не перебирай.")
            raise RuntimeError(NO_ACCESS)
        try:
            srv = save_server(user["id"], {"name": name, "host": host, "port": port, "username": username, "auto": False,
                                           "note": "Добавлен ИИ по данным из чата",
                                           "key_mode": "saved" if saved else "paste" if pkey else "generate",
                                           "key_id": saved and saved["id"], "private_key": pkey})
        except ValueError as e:
            raise RuntimeError(str(e))
        sid = srv["id"]
    if not pkey and not saved:
        if not password:
            raise RuntimeError(NO_ACCESS)
        try:
            await install_key(user["id"], sid, password)
        except ValueError as e:
            if not existing:
                db.ex("DELETE FROM servers WHERE id=?", (sid,))  # не оставляем недоделанный сервер в списке
            raise RuntimeError(f"Не удалось войти на {username}@{host}:{port}: {e}")
    try:
        info = await test_server(user["id"], sid)
    except ValueError as e:
        if saved or pkey:  # чужой для сервера ключ не оставляем: новый сервер убираем, у старого возвращаем прежний ключ
            if existing:
                db.ex("UPDATE servers SET key_enc=?, pub=? WHERE id=?", (existing["key_enc"], existing["pub"], sid))
            else:
                db.ex("DELETE FROM servers WHERE id=?", (sid,))
            what = f"SSH-ключу «{saved['name']}»" if saved else "ключу"
            raise RuntimeError(f"Не удалось войти на {username}@{host}:{port} по {what}: {_plain_err(e)}"
                               + (f"\nЕсли сервер не знает этот ключ, его публичную часть нужно добавить на сервер в ~/.ssh/authorized_keys:\n{saved['pub']}"
                                  if saved and "Permission denied" in str(e) else ""))
        raise RuntimeError(f"Сервер добавлен как «{name}», но вход по ключу не прошёл: {e}")
    how = f"Вход по SSH-ключу пользователя «{saved['name']}»." if saved else "Вход по ключу пользователя." if pkey else "Пароль не сохранён, дальше вход по ключу студии."
    return (f"Подключено: {username}@{host}:{port}, сохранён в «Серверах» как «{name}». {how}\n{info}\n"
            f"Теперь работай на нём: action=run, target=\"{name}\"."), {"action": "connect", "target": f"srv:{sid}", "title": name}


async def ai_action(user: dict, owner: bool, ws: str, args: dict) -> tuple[str, dict]:
    action = (args.get("action") or "run").strip().lower()
    if action == "connect":
        return await ai_connect(user, args)
    if action == "list":
        lines = [f"- {t['id']}: {t['title']}" + (f" ({t['host']})" if t.get("host") else "") for t in targets(user, owner)]
        open_ = [s.target for s in sessions_for(user["id"], ws)]
        return ("Куда можно открыть терминал:\n" + "\n".join(lines) + ("\nОткрыты сейчас: " + ", ".join(open_) if open_ else "")), {"action": action}
    target = resolve_target(user, owner, args.get("target") or "")
    if target.startswith("srv:") and ai_blocked(target[4:]):
        srv = server(user["id"], sid=int(target[4:]))
        raise PermissionError(
            f"Пользователь отключил ИИ от сервера «{srv['name'] if srv else target}». Не подключайся к нему и не пытайся снова, "
            "пока пользователь сам не вернёт доступ кнопкой «Вернуть ИИ». Остановись и коротко напиши, что успел сделать на сервере "
            "и что осталось.")
    s = await open_session(user, ws, target)
    meta = {"action": action, "target": target, "title": s.title}
    if s.fresh:
        # новая сессия: дождаться приглашения, чтобы команда не печаталась поверх баннера входа
        s.fresh = False
        await _settle(s, 0, 25, 1.0)
        banner = s.text_since(0)
        if target.startswith("srv:") and not s.alive():
            # сервер закрыл подключение сразу: часто так бывает, когда к нему уже подключены в другой программе
            _sessions.pop(s.key, None)
            raise RuntimeError(
                f"Сервер «{s.title}» не принял подключение или сразу его закрыл.\n{_trim(banner)[-800:]}\n\n"
                "Если к серверу одновременно допускается только одно подключение, кто-то уже подключён к нему в другой программе "
                "(PuTTY, Termius, MobaXterm, панель хостера). Попроси пользователя отключиться там и повтори.")
        s.ai_pos = s.total
        if action == "run" and banner.strip() and target.startswith("srv:"):
            meta["banner"] = True
            args = dict(args, _banner=banner[-1500:])
    if action == "open":
        await _settle(s, s.ai_pos, 6, 1.0)
        out = s.text_since(s.ai_pos)
        s.ai_pos, s.human_since_ai = s.total, 0
        return f"Терминал «{s.title}» открыт. Пользователь видит его в панели «Терминал».\n\n{_trim(out)}", meta
    if action == "read":
        await _settle(s, s.total, float(args.get("wait") or 1.5), 0.5)
        out = s.text_since(s.ai_pos)
        human = s.human_since_ai
        s.ai_pos, s.human_since_ai = s.total, 0
        head = "Новый вывод терминала" + (" (в том числе то, что делал пользователь)" if human else "") + ":\n\n"
        return head + (_trim(out) or "(ничего нового)"), meta
    if action in ("keys", "key", "send"):
        raw = str(args.get("keys") or args.get("text") or "")
        seq = KEYS.get(raw.strip().lower(), raw.replace("\\n", "\r").replace("\\r", "\r"))
        if not seq:
            raise RuntimeError("Укажи keys: например ctrl-c, enter, q или текст")
        async with s.ai_busy:
            s.ai_at = time.time()
            start = s.total
            s.write(seq.encode())
            done, _ = await _settle(s, start, float(args.get("wait") or 6), 0.4)
            out = s.text_since(start)
            s.ai_pos, s.human_since_ai = s.total, 0
        return f"Отправил {raw!r}.\n\n{_trim(out) or '(вывода нет)'}", meta
    # run
    cmd = str(args.get("command") or "").strip()
    if not cmd:
        raise RuntimeError("Нужна команда")
    if "\n" in cmd and not cmd.endswith("\n"):
        cmd = cmd.replace("\r", "")
    wait = max(2.0, min(float(args.get("wait") or 30), 600))
    async with s.ai_busy:
        s.ai_at = time.time()
        # то, что пользователь делал до этой команды, тоже отдаём модели
        before = s.text_since(s.ai_pos) if s.human_since_ai else ""
        start = s.total
        s.write((cmd.rstrip("\n") + "\r").encode())
        done, quiet = await _settle(s, start, wait)
        out = s.text_since(start)
        s.ai_pos, s.human_since_ai = s.total, 0
        s.ai_at = time.time()
    meta.update(command=cmd[:300], finished=done)
    note = "" if done else ("\n\n[Команда ещё выполняется или ждёт ввода. Посмотреть дальше — action=read; прервать — keys=ctrl-c; "
                            "ответить программе — keys с текстом.]" if quiet else
                            f"\n\n[Прошло {int(wait)} с, команда ещё работает (сервер, сборка, логи). Она продолжит работать в терминале; "
                            "дальше смотри action=read, остановить — keys=ctrl-c.]")
    pre = f"Перед этим пользователь работал в терминале:\n{_trim(before)}\n\n---\n" if before.strip() else ""
    if args.get("_banner"):
        pre = f"Подключился. Приветствие сервера:\n{args['_banner']}\n\n---\n" + pre
    return f"{pre}Терминал «{s.title}»:\n{_trim(out) or '(вывода нет)'}{note}", meta


def human_activity(user_id: int, ws: str) -> str:
    """Для подсказки модели: в каких терминалах пользователь что-то делал после её последнего чтения."""
    out = []
    for s in sessions_for(user_id, ws):
        if s.human_since_ai and s.total > s.ai_pos:
            out.append(f"«{s.title}» ({s.target})")
    return ", ".join(out)


# ---------------- туннели для превью удалённых сайтов ----------------

_tunnels: dict[tuple, dict] = {}


def _free_port() -> int:
    with socket.socket() as so:
        so.bind(("127.0.0.1", 0))
        return so.getsockname()[1]


async def tunnel(user_id: int, sid: int, remote_port: int) -> int:
    """Пробросить порт удалённого сервера на 127.0.0.1 студии (ssh -L). Возвращает локальный порт."""
    key = (user_id, sid, remote_port)
    t = _tunnels.get(key)
    if t and _port_open(t["port"]):
        t["used"] = time.time()
        return t["port"]
    srv = server(user_id, sid)
    if not srv:
        raise ValueError("Нет такого сервера")
    kf = _keyfile(srv)
    lp = _free_port()
    proc = await asyncio.create_subprocess_exec(
        *_ssh_base(srv, kf), "-N", "-o", "BatchMode=yes", "-o", "ExitOnForwardFailure=yes",
        "-L", f"127.0.0.1:{lp}:127.0.0.1:{int(remote_port)}", f"{srv['username']}@{srv['host']}",
        stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.PIPE)
    # если подключение к серверу уже есть, ssh отдаёт проброс ему (ControlMaster) и сам сразу выходит с кодом 0
    ok = False
    for _ in range(60):
        await asyncio.sleep(0.25)
        if _port_open(lp):
            ok = True
            break
        if proc.returncode not in (None, 0):
            break
    if not ok:
        err = (await proc.stderr.read()).decode(errors="replace") if proc.returncode is not None else ""
        try:
            proc.kill()
        except ProcessLookupError:
            pass
        os.remove(kf)
        raise ValueError("Туннель не поднялся: " + (err[-400:] or "порт не открылся"))
    _tunnels[key] = {"proc": proc, "port": lp, "used": time.time(), "keyfile": kf}
    return lp


def _port_open(port: int) -> bool:
    try:
        with socket.create_connection(("127.0.0.1", port), 0.3):
            return True
    except OSError:
        return False


def close_all():
    for s in list(_sessions.values()):
        s.close()
    _sessions.clear()
    for t in _tunnels.values():
        try:
            t["proc"].kill()
        except ProcessLookupError:
            pass
        try:
            os.remove(t["keyfile"])
        except OSError:
            pass
    _tunnels.clear()


def server_auto(user_id: int, target: str) -> bool:
    if not target.startswith("srv:"):
        return False
    srv = server(user_id, int(target[4:]))
    return bool(srv and srv["auto"])


def describe(user: dict, owner: bool) -> str:
    """Строка для системного промта: какие терминалы доступны."""
    ts = targets(user, owner)
    from . import sshkeys

    keys = sshkeys.names(user["id"])
    connect = ("Если пользователь дал адрес сервера и просит что-то сделать на нём — "
               "подключись сам: terminal action=connect (host, username, port и key — название SSH-ключа, либо password), потом action=run с target — именем сервера. "
               + ("Загруженные SSH-ключи пользователя: " + ", ".join(f"«{n}»" for n in keys) + ". Входи по ключу, если пользователь не сказал иначе; содержимое ключа тебе не нужно и недоступно. " if keys else "")
               + "Нужен вход по ключу, а ключа нет — попроси прикрепить файл ключа скрепкой: студия сохранит его зашифрованным. Не проси присылать ключ текстом. "
               "Не пиши пользователю скрипты, чтобы он выполнял их сам, и не говори, что у тебя нет SSH: он у тебя есть. ")
    if not ts:
        return "Общий терминал (инструмент terminal): твои SSH-подключения к серверам пользователя, их видно в панели «Терминал». " + connect
    srv = [t for t in ts if t["kind"] == "server"]
    goals = ([("local — рабочая папка")] if any(t["kind"] == "local" for t in ts) else []) \
        + (["root — сервер студии"] if any(t["kind"] == "root" for t in ts) else []) \
        + (["серверы пользователя (target — имя сервера): " + ", ".join(f"{t['title']} ({t['host']})" for t in srv)] if srv else [])
    return ("Общий терминал (инструмент terminal): живая сессия, которую пользователь видит в панели «Терминал» и может печатать в неё сам. "
            "Цели: " + "; ".join(goals)
            + ". Используй его для долгих процессов (dev-сервер, сборка, логи), интерактивных программ и работы на удалённых серверах: "
              "на серверах пользователя можно выполнять любые команды, которые нужны для задачи (установка, настройка, деплой, диагностика). "
            + connect +
              "Чтобы посмотреть, что делал пользователь, — action=read.")
