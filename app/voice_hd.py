"""Свои голоса: образец (15 секунд записи) лежит в data/voices, говорит им Qwen3-TTS в отдельном процессе."""
import asyncio
import json
import logging
import os
import re
import shutil
import tempfile
import time
import uuid

from . import db, voice_engine

log = logging.getLogger("aistudio.voice")
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
HD = os.environ.get("AISTUDIO_VOICE_HD_DIR") or os.path.join(ROOT, "voice-hd")
PY = os.path.join(HD, "venv", "bin", "python")
MODEL = os.path.join(HD, "model")
IDLE = int(os.environ.get("VOICE_HD_IDLE", "900"))  # столько секунд без речи — и видеопамять освобождается
_proc = None
_lock = asyncio.Lock()
_used = 0.0
_fail_until = 0.0


def installed() -> bool:
    return os.path.isfile(os.path.join(HD, "ready")) and os.path.exists(PY)


def folder() -> str:
    d = os.path.join(db.DATA_DIR, "voices")
    os.makedirs(d, exist_ok=True)
    return d


def profiles() -> list:
    out = []
    for f in sorted(os.listdir(folder())):
        if f.endswith(".json"):
            try:
                with open(os.path.join(folder(), f), encoding="utf-8") as h:
                    p = json.load(h)
                if os.path.isfile(os.path.join(folder(), p["id"] + ".wav")):
                    out.append(p)
            except (OSError, ValueError, KeyError):
                continue
    return out


def _find(vid: str) -> dict:
    p = next((p for p in profiles() if "own:" + p["id"] == vid), None)
    if not p:
        raise RuntimeError("Такого голоса нет")
    return p


async def add(name: str, data: bytes, recognize) -> dict:
    """Запись → чистый образец до 15 секунд и текст к нему. Исходный файл не хранится."""
    if not shutil.which("ffmpeg"):
        raise RuntimeError("На сервере нет ffmpeg")
    with tempfile.TemporaryDirectory() as t:
        src, dst = os.path.join(t, "in"), os.path.join(t, "out.wav")
        with open(src, "wb") as f:
            f.write(data)
        p = await asyncio.create_subprocess_exec("ffmpeg", "-v", "error", "-nostdin", "-protocol_whitelist", "file,pipe", "-y", "-i", src, "-vn", "-t", "120", "-ac", "1", "-ar", "24000", "-c:a", "pcm_s16le", dst,
                                                 stderr=asyncio.subprocess.PIPE)
        await asyncio.wait_for(p.communicate(), 60)
        if p.returncode or not os.path.isfile(dst):
            raise RuntimeError("Не получилось прочитать запись. Нужен звук: wav, mp3, m4a, ogg")
        with open(dst, "rb") as f:
            wav = await asyncio.to_thread(voice_engine.sample, f.read())
    text = await recognize(wav)
    if len(re.findall(r"\w+", text)) < 5:
        raise RuntimeError("В записи почти нет речи. Нужно хотя бы 5 секунд чистого голоса")
    prof = {"id": uuid.uuid4().hex[:10], "name": (" ".join(name.split()) or "Мой голос")[:40], "text": text, "created": time.time()}
    base = os.path.join(folder(), prof["id"])
    with open(base + ".wav", "wb") as f:
        f.write(wav)
    with open(base + ".json", "w", encoding="utf-8") as f:
        json.dump(prof, f, ensure_ascii=False)
    return prof


def remove(vid: str):
    p = _find(vid)
    for ext in (".json", ".wav"):
        try:
            os.remove(os.path.join(folder(), p["id"] + ext))
        except FileNotFoundError:
            pass


def _gpu() -> str:
    try:
        with open(os.path.join(HD, "ready"), encoding="utf-8") as f:
            return json.load(f).get("gpu", "")
    except (OSError, ValueError):
        return ""


async def _read(limit: float) -> tuple[dict, bytes]:
    line = await asyncio.wait_for(_proc.stdout.readline(), limit)
    if not line:
        raise RuntimeError("процесс озвучки остановился")
    head = json.loads(line)
    return head, await asyncio.wait_for(_proc.stdout.readexactly(head["size"]), 30) if head["size"] else b""


async def _start():
    global _proc
    if _proc and _proc.returncode is None:
        return
    env = dict(os.environ, HF_HUB_OFFLINE="1", TOKENIZERS_PARALLELISM="false")
    if _gpu():
        env["CUDA_VISIBLE_DEVICES"] = _gpu()
    os.makedirs(os.path.join(ROOT, "logs"), exist_ok=True)
    with open(os.path.join(ROOT, "logs", "voice-hd.log"), "ab") as lg:
        _proc = await asyncio.create_subprocess_exec(PY, os.path.join(ROOT, "scripts", "voice_hd_worker.py"), MODEL, stdin=asyncio.subprocess.PIPE,
                                                     stdout=asyncio.subprocess.PIPE, stderr=lg, env=env, limit=2 ** 20)
    await _read(180)
    asyncio.get_running_loop().create_task(_watch(_proc))


async def _watch(p):
    while p.returncode is None:
        await asyncio.sleep(20)
        if time.time() - _used > IDLE and not _lock.locked():
            log.info("voice hd: idle, releasing gpu memory")
            stop()
            return


def stop():
    global _proc
    p, _proc = _proc, None
    if p and p.returncode is None:
        p.kill()


async def synth(text: str, vid: str) -> bytes:
    global _used, _fail_until
    prof = _find(vid)
    text = voice_engine.speakable(text)
    if not re.search(r"\w", text):
        return b""
    if time.time() < _fail_until:
        raise RuntimeError("голос недавно не запустился")
    async with _lock:
        _used = time.time()
        try:
            await _start()
            _proc.stdin.write((json.dumps({"text": text[:600], "ref": os.path.join(folder(), prof["id"] + ".wav"), "ref_text": prof["text"]}, ensure_ascii=False) + "\n").encode())
            await _proc.stdin.drain()
            head, body = await _read(180)
        except asyncio.CancelledError:
            stop()  # ответ остался бы в канале и достался следующей фразе
            raise
        except Exception as e:  # noqa: BLE001
            stop()
            _fail_until = time.time() + 60
            raise RuntimeError(f"голос не запустился: {e!r}")
        finally:
            _used = time.time()
    if not head.get("ok"):
        raise RuntimeError(head.get("error") or "ошибка озвучки")
    return body
