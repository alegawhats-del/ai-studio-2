"""Двухфакторная защита по RFC 6238 (Google Authenticator, Microsoft Authenticator, Authy и т.п.)."""
import base64
import hmac
import os
import struct
import time
import urllib.parse


def new_secret() -> str:
    return base64.b32encode(os.urandom(20)).decode().rstrip("=")


def _code(secret: str, counter: int) -> str:
    key = base64.b32decode(secret + "=" * (-len(secret) % 8), casefold=True)
    h = hmac.new(key, struct.pack(">Q", counter), "sha1").digest()
    o = h[-1] & 15
    return f"{(struct.unpack('>I', h[o:o + 4])[0] & 0x7FFFFFFF) % 1_000_000:06d}"


def verify(secret: str, code: str) -> bool:
    code = "".join(ch for ch in (code or "") if ch.isdigit())
    if not secret or len(code) != 6:
        return False
    now = int(time.time() // 30)
    return any(hmac.compare_digest(_code(secret, now + d), code) for d in (-1, 0, 1))


def uri(secret: str, username: str, issuer: str = "AutoPrime AI") -> str:
    label = urllib.parse.quote(f"{issuer}:{username}")
    return f"otpauth://totp/{label}?secret={secret}&issuer={urllib.parse.quote(issuer)}&digits=6&period=30"
