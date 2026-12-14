#!/usr/bin/env python3
"""Замер скорости текстовой модели: ./install.sh bench

Первый запрос прогревает модель, второй и третий меряются. Показывает скорость ответа, скорость чтения
запроса и занятую видеопамять по картам.
"""
import json
import os
import subprocess
import sys
import time
import urllib.request

URL = os.environ.get("LLM_URL", "http://127.0.0.1:8081").rstrip("/")


def ask(prompt, max_tokens, think=False):
    body = {"messages": [{"role": "user", "content": prompt}], "max_tokens": max_tokens, "temperature": 0.7,
            "chat_template_kwargs": {"enable_thinking": think}}
    if think:
        body["reasoning_effort"] = "50"
    req = urllib.request.Request(URL + "/v1/chat/completions", json.dumps(body).encode(), {"Content-Type": "application/json"})
    t0 = time.time()
    with urllib.request.urlopen(req, timeout=1800) as r:
        d = json.load(r)
    t = d.get("timings") or {}
    u = d.get("usage") or {}
    n = t.get("predicted_n") or u.get("completion_tokens") or 0
    speed = t.get("predicted_per_second") or (n / max(0.001, time.time() - t0))
    return {"speed": speed, "read": t.get("prompt_per_second") or 0, "prompt_n": t.get("prompt_n") or u.get("prompt_tokens") or 0,
            "n": n, "sec": time.time() - t0, "text": (d["choices"][0]["message"].get("content") or "")}


def main():
    try:
        urllib.request.urlopen(URL + "/health", timeout=5)
    except Exception as e:  # noqa: BLE001
        print(f"Модель не отвечает на {URL}: {e}\nСмотри ./ctl.sh status и ./ctl.sh tail -f llm")
        sys.exit(1)
    short = "Объясни в десяти предложениях, из чего складывается стоимость пригона автомобиля из Европы."
    long_prompt = ("Ниже список заявок. В конце дай краткую сводку в пяти пунктах.\n" +
                   "\n".join(f"Заявка {i}: клиент просит подобрать автомобиль, бюджет {15 + i % 30} тысяч евро, год от {2015 + i % 9}, "
                             f"пробег до {80 + i % 120} тысяч км, коробка автомат, срок доставки до {4 + i % 6} недель." for i in range(1, 121)))
    print("Прогрев (первый ответ медленный: модель дочитывается с диска)...")
    w = ask(short, 200)
    print(f"  {w['speed']:.1f} ток/с")
    rows = []
    for name, p, mt, th in (("Короткий вопрос, без размышлений", short, 400, False),
                            ("С размышлением", short, 600, True),
                            ("Длинный запрос (чтение)", long_prompt, 300, False)):
        r = ask(p, mt, th)
        rows.append((name, r))
        print(f"{name}: ответ {r['speed']:.1f} ток/с, чтение {r['read']:.0f} ток/с ({r['prompt_n']} ток. на входе), всего {r['sec']:.0f} с")
    print("\nВидеопамять:")
    try:
        out = subprocess.run(["nvidia-smi", "--query-gpu=index,name,memory.used,memory.total", "--format=csv,noheader,nounits"],
                             capture_output=True, text=True, timeout=10).stdout.strip()
        for line in out.splitlines():
            i, name, used, total = [x.strip() for x in line.split(",")]
            print(f"  карта {i} ({name}): занято {int(used) / 1024:.1f} из {int(total) / 1024:.1f} ГБ")
    except Exception:  # noqa: BLE001
        print("  nvidia-smi недоступен")
    try:
        prof = open(os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "data", "llm_profile")).read().strip()
    except OSError:
        prof = "media"
    print(f"Режим: {prof}. Итог (короткий вопрос): {rows[0][1]['speed']:.1f} ток/с")


if __name__ == "__main__":
    main()
