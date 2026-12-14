#!/usr/bin/env python3
"""Облачная копия в MongoDB Atlas из консоли (запускать из /workspace/ai-studio):
  venv/bin/python scripts/cloud.py status    — что в облаке и чей это сервер
  venv/bin/python scripts/cloud.py sync      — отправить изменения сейчас
  venv/bin/python scripts/cloud.py restore   — заменить локальную базу данными из облака (новый сервер)
  venv/bin/python scripts/cloud.py takeover  — сделать этот сервер главным (облако перезапишется)
  venv/bin/python scripts/cloud.py key       — показать ключ шифрования CLOUD_KEY
После restore перезапусти приложение: ./ctl.sh restart app
"""
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
os.environ.setdefault("AISTUDIO_DATA", os.path.join(ROOT, "data"))
os.environ.setdefault("AISTUDIO_WORKFLOWS", os.path.join(ROOT, "workflows"))
with open(os.path.join(ROOT, "config.env"), encoding="utf-8") as f:
    for line in f:
        line = line.strip()
        if line and not line.startswith("#") and "=" in line:
            k, v = line.split("=", 1)
            os.environ.setdefault(k.strip(), v.strip())
from app import cloud  # noqa: E402

if len(sys.argv) > 1 and sys.argv[1] in ("-h", "--help", "help"):
    print(__doc__)
else:
    cloud.cli(sys.argv[1:])
