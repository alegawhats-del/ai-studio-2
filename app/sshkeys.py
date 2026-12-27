"""Свои SSH-ключи пользователя: загрузил файл один раз — и ты, и ИИ входите по нему на серверы без пароля.
Ключ хранится зашифрованным (ключ шифрования — data/secret.key), модель видит только его название.
Понимает OpenSSH, PEM (RSA, EC, PKCS8) и PuTTY .ppk версий 2 и 3, в том числе защищённые паролем."""
import base64
import binascii
import hashlib
import hmac
import os
import re
import shutil
import struct
import subprocess
import tempfile
import time

from . import db

MAX_KEY = 20_000
NAME_OK = re.compile(r"^[\w .@()\-]{1,40}$", re.U)
PPK = re.compile(r"^PuTTY-User-Key-File-(\d+):", re.M)

db.ex("""
CREATE TABLE IF NOT EXISTS ssh_keys(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
  name TEXT NOT NULL,
  key_enc TEXT NOT NULL,
  pub TEXT NOT NULL,
  created REAL NOT NULL
)""")


class NeedPassphrase(ValueError):
    """Ключ защищён паролем, а пароль не дали или он не подошёл."""


# ---------------- разбор ключей ----------------

def _ser():
    from cryptography.hazmat.primitives import serialization
    return serialization


def pub_line(key) -> str:
    s = _ser()
    return key.public_key().public_bytes(s.Encoding.OpenSSH, s.PublicFormat.OpenSSH).decode() + " ai-studio"


def _dump(key) -> str:
    s = _ser()
    return key.private_bytes(s.Encoding.PEM, s.PrivateFormat.OpenSSH, s.NoEncryption()).decode()


def _wrong(passphrase: str) -> NeedPassphrase:
    return NeedPassphrase("Пароль от ключа не подошёл" if passphrase else "Ключ под паролем: нужен пароль от него")


def _keygen_unlock(text: str, passphrase: str) -> str:
    """Снять пароль с ключа OpenSSH программой ssh-keygen. Пароль идёт через окружение, в списке процессов его не видно."""
    if not shutil.which("ssh-keygen"):
        raise ValueError("Не могу открыть ключ под паролем: на сервере студии нет ssh-keygen (apt-get install -y openssh-client)")
    tmp = tempfile.mkdtemp(prefix="aikey-")
    try:
        kf, ask = os.path.join(tmp, "k"), os.path.join(tmp, "ask")
        with os.fdopen(os.open(kf, os.O_WRONLY | os.O_CREAT, 0o600), "w") as f:
            f.write(text)
        with os.fdopen(os.open(ask, os.O_WRONLY | os.O_CREAT, 0o700), "w") as f:
            f.write('#!/bin/sh\nprintf \'%s\\n\' "$AISTUDIO_KEY_PASS"\n')
        env = dict(os.environ, SSH_ASKPASS=ask, SSH_ASKPASS_REQUIRE="force", DISPLAY=os.environ.get("DISPLAY", ":0"), AISTUDIO_KEY_PASS=passphrase)
        r = subprocess.run(["ssh-keygen", "-p", "-N", "", "-f", kf], env=env, stdin=subprocess.DEVNULL,
                           stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=30, start_new_session=True)
        if r.returncode:
            raise _wrong(passphrase)
        return open(kf).read()
    except subprocess.TimeoutExpired:
        raise ValueError("Не получилось открыть ключ под паролем: ssh-keygen не ответил")
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def _read_ppk(text: str, passphrase: str):
    ver = int(PPK.search(text).group(1))
    if ver not in (2, 3):
        raise ValueError(f"Формат .ppk версии {ver} не поддерживается: пересохрани ключ в PuTTYgen")
    lines, head, blobs, i = text.split("\n"), {}, {}, 0
    while i < len(lines):
        k, sep, v = lines[i].partition(":")
        k, v, i = k.strip(), v.strip(), i + 1
        if not sep:
            continue
        if k in ("Public-Lines", "Private-Lines"):
            blobs[k[:-6]] = base64.b64decode("".join(lines[i:i + int(v)]), validate=False)
            i += int(v)
        else:
            head[k] = v
    alg, enc = head[f"PuTTY-User-Key-File-{ver}"], head.get("Encryption", "none")
    pub, priv, pw = blobs["Public"], blobs["Private"], passphrase.encode()
    if enc not in ("none", "aes256-cbc"):
        raise ValueError(f"Шифрование {enc} в .ppk не поддерживается")
    if enc != "none" and not passphrase:
        raise _wrong("")
    if enc == "none":
        pw = b""
    if ver == 2:
        ckey = (hashlib.sha1(b"\0\0\0\0" + pw).digest() + hashlib.sha1(b"\0\0\0\1" + pw).digest())[:32]
        iv, mkey, dig = b"\0" * 16, hashlib.sha1(b"putty-private-key-file-mac-key" + pw).digest(), "sha1"
    else:
        ckey = iv = mkey = b""
        dig = "sha256"
        if enc != "none":
            try:
                from cryptography.hazmat.primitives.kdf import argon2
                kdf = getattr(argon2, head["Key-Derivation"])
                raw = kdf(salt=bytes.fromhex(head["Argon2-Salt"]), length=80, iterations=int(head["Argon2-Passes"]),
                          lanes=int(head["Argon2-Parallelism"]), memory_cost=int(head["Argon2-Memory"])).derive(pw)
            except (ImportError, AttributeError) as e:
                raise ValueError("Этот .ppk под паролем здесь не открыть. В PuTTYgen: Conversions → Export OpenSSH key, и загрузи тот файл") from e
            ckey, iv, mkey = raw[:32], raw[32:48], raw[48:]
    if enc != "none":
        from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
        d = Cipher(algorithms.AES(ckey), modes.CBC(iv)).decryptor()
        priv = d.update(priv) + d.finalize()
    pack = lambda b: struct.pack(">I", len(b)) + b  # noqa: E731
    ok = False
    for cs in ("utf-8", "cp1251", "latin-1"):  # комментарий входит в проверочную сумму, а кодировка в файле не указана
        try:
            body = b"".join(pack(x) for x in (alg.encode(), enc.encode(), head.get("Comment", "").encode(cs), pub, priv))
        except UnicodeEncodeError:
            continue
        ok = ok or hmac.compare_digest(hmac.new(mkey, body, dig).hexdigest(), head.get("Private-MAC", "").lower())
    if not ok:
        if enc != "none":
            raise _wrong(passphrase)
        raise ValueError("Файл .ppk повреждён: не сходится контрольная сумма")

    def fields(b):
        out = []
        while len(b) >= 4:
            n = struct.unpack(">I", b[:4])[0]
            if n > len(b) - 4:
                break
            out.append(b[4:4 + n])
            b = b[4 + n:]
        return out

    P, S, num = fields(pub), fields(priv), lambda b: int.from_bytes(b, "big")
    if alg == "ssh-rsa":
        from cryptography.hazmat.primitives.asymmetric import rsa
        e, n, d_, p, q = num(P[1]), num(P[2]), num(S[0]), num(S[1]), num(S[2])
        return rsa.RSAPrivateNumbers(p, q, d_, rsa.rsa_crt_dmp1(d_, p), rsa.rsa_crt_dmq1(d_, q), rsa.rsa_crt_iqmp(p, q),
                                     rsa.RSAPublicNumbers(e, n)).private_key()
    if alg == "ssh-ed25519":
        from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
        return Ed25519PrivateKey.from_private_bytes(S[0].ljust(32, b"\0")[:32])
    if alg.startswith("ecdsa-sha2-nistp"):
        from cryptography.hazmat.primitives.asymmetric import ec
        return ec.derive_private_key(num(S[0]), {"256": ec.SECP256R1, "384": ec.SECP384R1, "521": ec.SECP521R1}[alg[-3:]]())
    raise ValueError(f"Ключи {alg} не поддерживаются: нужен ed25519, RSA или ECDSA")


def normalize(text: str, passphrase: str = "") -> tuple[str, str]:
    """Любой поддерживаемый файл ключа → (приватный ключ OpenSSH без пароля, публичная строка)."""
    text = (text or "").replace("\ufeff", "").replace("\r\n", "\n").replace("\r", "\n").strip() + "\n"
    if len(text) > MAX_KEY:
        raise ValueError("Слишком большой файл: это не SSH-ключ")
    if re.match(r"(ssh-(rsa|ed25519|dss)|ecdsa-sha2-\S+) \S+", text) or "BEGIN SSH2 PUBLIC KEY" in text:
        raise ValueError("Это публичный ключ (.pub). Нужен приватный: файл с тем же именем, но без .pub")
    if PPK.search(text):
        try:
            key = _read_ppk(text[PPK.search(text).start():], passphrase)
        except NeedPassphrase:
            raise
        except (KeyError, IndexError, struct.error, binascii.Error) as e:
            raise ValueError("Не смог прочитать .ppk: файл повреждён или обрезан") from e
        return _dump(key), pub_line(key)
    if "PRIVATE KEY-----" not in text:
        raise ValueError("Не похоже на приватный SSH-ключ. Нужен файл вроде id_ed25519, id_rsa, .pem или .ppk")
    s, pw = _ser(), passphrase.encode() or None
    from cryptography.exceptions import UnsupportedAlgorithm
    load = s.load_ssh_private_key if "BEGIN OPENSSH PRIVATE KEY" in text else s.load_pem_private_key
    try:
        try:
            key = load(text.encode(), password=None)
        except TypeError:  # под паролем
            if not pw:
                raise _wrong("")
            try:
                key = load(text.encode(), password=pw)
            except UnsupportedAlgorithm:
                key = load(_keygen_unlock(text, passphrase).encode(), password=None)
            except ValueError as e:
                raise _wrong(passphrase) from e
        return _dump(key), pub_line(key)
    except NeedPassphrase:
        raise
    except UnsupportedAlgorithm as e:
        raise ValueError("Такой тип ключа не поддерживается: нужен ed25519, RSA или ECDSA") from e
    except (ValueError, TypeError) as e:
        if "ssh-keygen" in str(e):
            raise
        raise ValueError("Не смог прочитать ключ: файл повреждён, обрезан или это не ed25519, RSA или ECDSA") from e


# ---------------- хранение ----------------

def _blob(pub: str) -> str:
    return " ".join(pub.split()[:2])


def _public(r, user_servers) -> dict:
    kind, b64 = r["pub"].split()[:2]
    fp = base64.b64encode(hashlib.sha256(base64.b64decode(b64)).digest()).decode().rstrip("=")
    return {"id": r["id"], "name": r["name"], "pub": r["pub"], "kind": kind.replace("ssh-", "").replace("ecdsa-sha2-", "ecdsa "),
            "fingerprint": "SHA256:" + fp, "servers": [s["name"] for s in user_servers if _blob(s["pub"]) == _blob(r["pub"])]}


def listing(user_id: int) -> list:
    srv = [s for s in db.q("SELECT name, pub FROM servers WHERE user_id=?", (user_id,)) if s["pub"]]
    return [_public(r, srv) for r in db.q("SELECT * FROM ssh_keys WHERE user_id=? ORDER BY name", (user_id,))]


def names(user_id: int) -> list:
    return [r["name"] for r in db.q("SELECT name FROM ssh_keys WHERE user_id=? ORDER BY name", (user_id,))]


def get(user_id: int, kid=None, name: str = ""):
    """Только свои ключи: чужие не отдаём никому, даже главному администратору."""
    if kid:
        return db.q1("SELECT * FROM ssh_keys WHERE id=? AND user_id=?", (int(kid), user_id))
    n = name.strip().strip("«»\"'").lower()
    return next((r for r in db.q("SELECT * FROM ssh_keys WHERE user_id=?", (user_id,)) if r["name"].lower() == n), None)


def add(user_id: int, name: str, text: str, passphrase: str = "") -> dict:
    from . import term

    priv, pub = normalize(text, passphrase)
    rows = db.q("SELECT * FROM ssh_keys WHERE user_id=?", (user_id,))
    same = next((r for r in rows if _blob(r["pub"]) == _blob(pub)), None)
    if same:
        return dict(_public(same, []), existed=True)
    name = (name or "").strip() or "Мой ключ"
    if not NAME_OK.match(name):
        raise ValueError("Название ключа: до 40 символов, буквы, цифры, пробел, точка, дефис")
    base, i, taken = name, 1, {r["name"].lower() for r in rows}
    while name.lower() in taken:
        i += 1
        name = f"{base[:36]} {i}"
    kid = db.ex("INSERT INTO ssh_keys(user_id, name, key_enc, pub, created) VALUES(?,?,?,?,?)", (user_id, name, term._enc(priv), pub, time.time()))
    return _public(get(user_id, kid), [])


def delete(user_id: int, kid: int):
    db.ex("DELETE FROM ssh_keys WHERE id=? AND user_id=?", (int(kid), user_id))
