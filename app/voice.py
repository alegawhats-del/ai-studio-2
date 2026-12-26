"""Голос студии: очередь к отдельным процессам распознавания и озвучки (voice_engine.py)."""
import asyncio
import importlib.util
import logging
import multiprocessing
from concurrent.futures import ProcessPoolExecutor
from concurrent.futures.process import BrokenProcessPool

from . import voice_engine

log = logging.getLogger("aistudio.voice")
MAX_AUDIO = 20 * 1024 * 1024  # около 10 минут записи 16 кГц
MAX_TEXT = 1500
_pools: dict[str, ProcessPoolExecutor] = {}


def status() -> dict:
    ok = importlib.util.find_spec("sherpa_onnx") is not None
    have = voice_engine.installed()
    voices = [{"id": k, "title": voice_engine.VOICES[k]["title"], "hint": voice_engine.VOICES[k]["hint"]} for k in have["voices"]] if ok else []
    return {"stt": ok and have["stt"], "tts": bool(voices), "voices": voices}


async def _run(kind: str, fn, *args):
    """По одному процессу на распознавание и озвучку. Процесс упал — поднимаем новый и пробуем ещё раз."""
    for attempt in (1, 2):
        pool = _pools.get(kind)
        if pool is None:
            pool = _pools[kind] = ProcessPoolExecutor(1, mp_context=multiprocessing.get_context("spawn"))
        try:
            return await asyncio.wait_for(asyncio.get_running_loop().run_in_executor(pool, fn, *args), 120)
        except BrokenProcessPool:
            log.warning("voice %s process died (attempt %d)", kind, attempt)
            if _pools.get(kind) is pool:
                _pools.pop(kind, None)
            pool.shutdown(wait=False)
    raise RuntimeError("Голосовой движок не запустился")


async def recognize(data: bytes) -> str:
    return await _run("stt", voice_engine.recognize, data)


async def synth(text: str, voice: str, speed: float) -> bytes:
    return await _run("tts", voice_engine.synth, text, voice, speed)


async def warm(voice: str):
    """Загрузить модели заранее, пока человек только открывает голосовой чат."""
    wav = await synth("Да.", voice, 1.0)
    if wav:
        await recognize(wav)


def shutdown():
    for p in list(_pools.values()):
        p.shutdown(wait=False, cancel_futures=True)
    _pools.clear()
