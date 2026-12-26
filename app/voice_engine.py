"""Голос: распознавание и озвучка на процессоре, без интернета. Работает в отдельном процессе (см. voice.py):
если движок упадёт, студия продолжит работать.

Распознавание — GigaAM v3 (MIT), голоса — Piper: Денис и Дмитрий (CC0). Запускает их sherpa-onnx."""
import io
import os
import re
import wave

DIR = os.environ.get("AISTUDIO_VOICE_DIR") or os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "voice-models")
ASR = "sherpa-onnx-nemo-ctc-punct-giga-am-v3-russian-2025-12-16"
THREADS = max(2, min(4, (os.cpu_count() or 4) // 4))
# pitch < 1 — ниже тембр; body — чуть больше низа и едва заметное эхо помещения
VOICES = {
    "butler": {"title": "Дворецкий", "hint": "низкий, спокойный", "model": "denis", "pitch": 0.9, "speed": 1.0, "body": True},
    "denis": {"title": "Денис", "hint": "обычный мужской", "model": "denis", "pitch": 1.0, "speed": 1.0, "body": False},
    "dmitri": {"title": "Дмитрий", "hint": "лёгкий, быстрый", "model": "dmitri", "pitch": 1.0, "speed": 0.97, "body": False},
}
_asr = None
_tts: dict = {}


def installed() -> dict:
    def has(*p):
        return os.path.isfile(os.path.join(DIR, *p))
    return {"stt": has(ASR, "model.int8.onnx"),
            "voices": [k for k, v in VOICES.items() if has(f"vits-piper-ru_RU-{v['model']}-medium", f"ru_RU-{v['model']}-medium.onnx")]}


# ---------- текст для чтения вслух
WORDS = {
    "nginx": "энджинкс", "github": "гитхаб", "git": "гит", "docker": "докер", "linux": "линукс", "ubuntu": "убунту", "windows": "виндовс", "python": "пайтон",
    "javascript": "джаваскрипт", "java": "джава", "node": "нод", "telegram": "телеграм", "whatsapp": "ватсап", "google": "гугл", "chrome": "хром", "excel": "эксель",
    "word": "ворд", "cloudflare": "клаудфлер", "server": "сервер", "ai": "эй ай", "studio": "студио", "api": "эй пи ай", "url": "ю эр эл", "ssh": "эс эс аш", "sql": "эс кю эл",
    "html": "аш ти эм эл", "css": "си эс эс", "json": "джейсон", "pdf": "пэ дэ эф", "vpn": "ви пи эн", "ip": "ай пи", "id": "ай ди", "gpu": "джи пи ю", "cpu": "си пи ю",
    "ok": "окей", "email": "имейл", "e-mail": "имейл", "online": "онлайн", "vin": "вин", "bmw": "бэ эм вэ", "audi": "ауди", "mercedes": "мерседес", "volkswagen": "фольксваген",
    "toyota": "тойота", "tesla": "тесла", "porsche": "порше", "volvo": "вольво", "skoda": "шкода", "lexus": "лексус", "tetra": "тетра", "usb": "ю эс би", "wi-fi": "вай фай", "wifi": "вай фай",
    "apache": "апач", "redis": "редис", "mongo": "монго", "mongodb": "монго дэ бэ", "postgres": "постгрес", "react": "реакт", "backend": "бэкенд", "frontend": "фронтенд",
    "commit": "коммит", "push": "пуш", "pull": "пул", "restart": "рестарт", "update": "апдейт", "app": "апп", "main": "мэйн", "log": "лог", "port": "порт", "root": "рут", "claude": "клод",
}
LETTERS = dict(zip("abcdefghijklmnopqrstuvwxyz", "эй би си ди и эф джи аш ай джей кей эл эм эн о пи кью эр эс ти ю ви дабл-ю икс уай зет".split()))
TRANSLIT = [("sch", "ш"), ("tion", "шн"), ("ough", "о"), ("igh", "ай"), ("ch", "ч"), ("sh", "ш"), ("th", "т"), ("ph", "ф"), ("ck", "к"), ("qu", "кв"), ("oo", "у"), ("ee", "и"), ("ea", "и"),
            ("ou", "ау"), ("ow", "оу"), ("ai", "эй"), ("ay", "эй"), ("x", "кс"), ("w", "в"), ("j", "дж"), ("y", "и"), ("c", "к"), ("h", "х"), ("q", "к"), ("z", "з"), ("v", "в"),
            *zip("abdefgiklmnoprstu", "абдефгиклмнопрсту")]
UNITS = [(r"(?<=\d)\s*%", " процентов"), (r"(?<=\d)\s*°\s*[CС]?", " градусов"), (r"(?<=\d)\s*(?:ГБ|Гб|GB)\b", " гигабайт"), (r"(?<=\d)\s*(?:МБ|Мб|MB)\b", " мегабайт"), (r"(?<=\d)\s*(?:ТБ|Тб|TB)\b", " терабайт"),
         (r"(?<=\d)\s*(?:км/ч)\b", " километров в час"), (r"(?<=\d)\s*км\b", " километров"), (r"(?<=\d)\s*кг\b", " килограммов"), (r"(?<=\d)\s*мин\b\.?", " минут"), (r"(?<=\d)\s*сек\b\.?", " секунд"),
         (r"\$\s*(\d[\d\s.,]*\d|\d)", r"\1 долларов"), (r"€\s*(\d[\d\s.,]*\d|\d)", r"\1 евро"), (r"(?<=\d)\s*\$", " долларов"), (r"(?<=\d)\s*€", " евро"), (r"(?<=\d)\s*₽", " рублей"), (r"(?<=\d)\s*₴", " гривен"),
         (r"№\s*", "номер "), (r"\bт\.\s?е\.", "то есть"), (r"\bт\.\s?д\.", "так далее"), (r"\bт\.\s?п\.", "тому подобное"), (r"(?<=\d)\s*[–—-]\s*(?=\d)", " — "), (r"\s*(?:→|->|=>)\s*", ", "), (r"&", " и ")]


def _latin(m) -> str:
    w = m.group(0)
    low = w.lower()
    if low in WORDS:
        return WORDS[low]
    if len(w) <= 5 and w.isupper() or not re.search(r"[aeiouy]", low):
        return " ".join(LETTERS.get(c, c) for c in low)
    for a, b in TRANSLIT:
        low = low.replace(a, b)
    return low


def speakable(text: str) -> str:
    """Убирает разметку и приводит к тому, что можно прочитать вслух."""
    t = re.sub(r"```.*?(?:```|$)", " ", text or "", flags=re.S)
    t = re.sub(r"!\[[^\]]*\]\([^)]*\)", " ", t)
    t = re.sub(r"\[([^\]]+)\]\([^)]*\)", r"\1", t)
    t = re.sub(r"\[\[[a-zа-яё]+:([^\n]+?)\]\]", r"\1", t, flags=re.I)
    t = re.sub(r"\[!(\w+)\]", lambda m: m[1].capitalize() + ".", t)
    t = re.sub(r"https?://\S+", " ссылка ", t)
    t = re.sub(r"^\s*\|?[\s:|-]+\|[\s:|-]*$", " ", t, flags=re.M)
    t = re.sub(r"^[ \t]*(?:#{1,6}|>|[-*+•])[ \t]+", "", t, flags=re.M)
    t = re.sub(r"\s*\|\s*", ", ", t)
    t = re.sub(r"[*_`#~=<>{}\[\]\\]+", " ", t)
    t = re.sub(r"[\U0001F000-\U0001FFFF\u2190-\u2BFF\uFE0F\u200d]", lambda m: ", " if m[0] == "→" else " ", t)
    for rx, to in UNITS:
        t = re.sub(rx, to, t)
    t = re.sub(r"[A-Za-z]+(?:-[A-Za-z]+)*", _latin, t)
    t = re.sub(r"(?<=\w)[/_](?=\w)", " ", t)
    t = re.sub(r"\s*\n+\s*", ". ", t.strip())
    t = re.sub(r"([.!?…:;,])(?:\s*[.,;:])+", r"\1", t)
    return re.sub(r"\s+", " ", t).strip(" ,;")


# ---------- звук
def _wav(x, rate: int) -> bytes:
    import numpy as np
    b = io.BytesIO()
    with wave.open(b, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes((np.clip(x, -1, 1) * 32767).astype("<i2").tobytes())
    return b.getvalue()


def _body(x, rate: int):
    """Больше низа, мягкий верх и короткое тихое отражение: голос звучит плотнее."""
    import numpy as np
    n = len(x)
    tail = int(rate * 0.12)
    f = np.fft.rfftfreq(n + tail, 1 / rate)
    gain = 1 + 0.55 / (1 + (f / 190) ** 2) + 0.18 * np.exp(-((f - 3000) / 1200) ** 2)
    gain *= 1 / (1 + (f / 8500) ** 4)
    gain[f < 55] = 0
    echo = 1 + 0.10 * np.exp(-2j * np.pi * f * 0.021) + 0.07 * np.exp(-2j * np.pi * f * 0.037) + 0.04 * np.exp(-2j * np.pi * f * 0.061)
    return np.fft.irfft(np.fft.rfft(x, n + tail) * gain * echo, n + tail)


def synth(text: str, voice: str = "butler", speed: float = 1.0) -> bytes:
    import numpy as np
    import sherpa_onnx as so
    v = VOICES.get(voice) or VOICES["butler"]
    t = speakable(text)
    if not re.search(r"\w", t):
        return b""
    m = v["model"]
    if m not in _tts:
        d = os.path.join(DIR, f"vits-piper-ru_RU-{m}-medium")
        _tts[m] = so.OfflineTts(so.OfflineTtsConfig(model=so.OfflineTtsModelConfig(num_threads=THREADS, vits=so.OfflineTtsVitsModelConfig(
            model=os.path.join(d, f"ru_RU-{m}-medium.onnx"), tokens=os.path.join(d, "tokens.txt"), data_dir=os.path.join(d, "espeak-ng-data")))))
    # тон меняем частотой дискретизации, а темп возвращаем скоростью синтеза
    a = _tts[m].generate(t[:1500], sid=0, speed=max(0.5, min(2.0, speed * v["speed"] / v["pitch"])))
    x = np.asarray(a.samples, dtype=np.float64)
    if not len(x):
        return b""
    rate = int(a.sample_rate * v["pitch"])
    if v["body"]:
        x = _body(x, rate)
    return _wav(x * (0.86 / max(1e-3, np.abs(x).max())), rate)


def sample(data: bytes, lo: float = 8.0, hi: float = 15.5) -> bytes:
    """Образец голоса: начало записи без тишины, обрезанное по паузе между фразами."""
    import numpy as np
    with wave.open(io.BytesIO(data)) as w:
        rate = w.getframerate()
        x = np.frombuffer(w.readframes(w.getnframes()), dtype="<i2").astype(np.float64) / 32768
    n = rate // 50
    if len(x) < rate * 3:
        raise ValueError("Запись слишком короткая: нужно хотя бы 5 секунд")
    e = np.sqrt(np.mean(x[: len(x) // n * n].reshape(-1, n) ** 2, axis=1))
    loud = np.nonzero(e > np.percentile(e, 85) * 0.08)[0]
    if not len(loud):
        raise ValueError("В записи тишина")
    a, b = max(0, loud[0] - 5), min(len(e), loud[-1] + 10)
    if (b - a) / 50 > hi:
        q = np.convolve(e, np.ones(11) / 11, "same")
        i, j = a + int(lo * 50), a + int(hi * 50)
        b = i + int(np.argmin(q[i:j]))
    y = x[a * n:b * n]
    k = min(len(y) // 4, rate // 50)
    y[:k] *= np.linspace(0, 1, k)
    y[-k:] *= np.linspace(1, 0, k)
    return _wav(y * (0.8 / max(1e-3, np.abs(y).max())), rate)


def _pieces(x, rate: int, top: float = 22.0):
    """Длинную запись режем по самым тихим местам: модель рассчитана на фразы до 25 секунд."""
    import numpy as np
    size, i = int(top * rate), 0
    while len(x) - i > size:
        a, w = i + int(size * 0.6), int(0.2 * rate)
        seg = np.abs(x[a:i + size])
        n = len(seg) // w
        cut = a + int(np.argmin(seg[:n * w].reshape(n, w).mean(1)) * w + w // 2)
        yield x[i:cut]
        i = cut
    yield x[i:]


def recognize(data: bytes) -> str:
    global _asr
    import numpy as np
    import sherpa_onnx as so
    with wave.open(io.BytesIO(data)) as w:
        if w.getsampwidth() != 2 or w.getnchannels() != 1 or not 8000 <= w.getframerate() <= 48000:
            raise ValueError("Нужен WAV: 16 бит, один канал")
        rate = w.getframerate()
        x = np.frombuffer(w.readframes(w.getnframes()), dtype="<i2").astype(np.float32) / 32768
    if len(x) < rate * 0.2:
        return ""
    peak = float(np.abs(x).max())
    if peak < 0.004:
        return ""
    x = x * min(12.0, 0.7 / peak)
    if _asr is None:
        d = os.path.join(DIR, ASR)
        _asr = so.OfflineRecognizer.from_nemo_ctc(model=os.path.join(d, "model.int8.onnx"), tokens=os.path.join(d, "tokens.txt"), num_threads=THREADS)
    out = []
    for p in _pieces(x, rate):
        s = _asr.create_stream()
        s.accept_waveform(rate, p)
        _asr.decode_stream(s)
        if s.result.text.strip():
            out.append(s.result.text.strip())
    return " ".join(out)
