"""Озвучка своим голосом (Qwen3-TTS). Отдельный процесс в своём окружении voice-hd/venv: студия шлёт строку JSON, в ответ — строка JSON и WAV.
Запускается, только когда нужен, и сам освобождает видеопамять (см. app/voice_hd.py)."""
import io
import json
import os
import re
import sys

out = os.fdopen(os.dup(1), "wb")
os.dup2(2, 1)  # библиотеки любят печатать в stdout, а он занят под звук


def reply(head: dict, body: bytes = b""):
    out.write(json.dumps(dict(head, size=len(body)), ensure_ascii=False).encode() + b"\n" + body)
    out.flush()


def words(text: str) -> str:
    """Числа — словами: модель читает цифры как попало."""
    from num2words import num2words
    text = re.sub(r"(?<=\d)[\s\u00a0](?=\d{3}(?!\d))", "", text)

    def one(m):
        s = m[0].replace(",", ".")
        try:
            if "." in s:
                a, b = s.split(".")
                return f"{num2words(int(a), lang='ru')} и {num2words(int(b), lang='ru')}" if len(b) < 3 else s
            if len(s) > 1 and s[0] == "0" or len(s) > 12:
                return " ".join(num2words(int(c), lang="ru") for c in s)
            return num2words(int(s), lang="ru")
        except Exception:  # noqa: BLE001
            return s
    return re.sub(r"\d+(?:[.,]\d+)?", one, text)


def main():
    import numpy as np
    import soundfile as sf
    import torch
    from qwen_tts import Qwen3TTSModel
    dev = os.environ.get("VOICE_HD_DEVICE", "cuda:0")
    if dev == "cpu":
        torch.set_num_threads(os.cpu_count() or 2)
    model = Qwen3TTSModel.from_pretrained(sys.argv[1], device_map=dev, dtype=torch.bfloat16, attn_implementation="sdpa")
    prompts = {}
    reply({"ok": True, "ready": True})
    for line in sys.stdin:
        try:
            q = json.loads(line)
            key = (q["ref"], os.path.getmtime(q["ref"]))
            if key not in prompts:
                prompts.clear()
                prompts[key] = model.create_voice_clone_prompt(ref_audio=q["ref"], ref_text=q["ref_text"])
            text = words(q["text"]).strip()
            if not re.search(r"[.!?…]$", text):
                text += "."
            torch.manual_seed(9)
            # предел длины: 12 кадров в секунду, с запасом втрое; без него сбой модели тянулся бы минутами
            wavs, rate = model.generate_voice_clone(text=text, language="Russian", voice_clone_prompt=prompts[key], max_new_tokens=min(1200, 60 + len(text) * 3))
            x = np.asarray(wavs[0], dtype=np.float32)
            x = x * (0.86 / max(1e-3, float(np.abs(x).max())))
            b = io.BytesIO()
            sf.write(b, x, rate, format="WAV", subtype="PCM_16")
            reply({"ok": True}, b.getvalue())
        except Exception as e:  # noqa: BLE001
            reply({"ok": False, "error": f"{type(e).__name__}: {e}"[:300]})


main()
