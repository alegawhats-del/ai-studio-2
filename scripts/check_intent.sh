#!/usr/bin/env bash
# Проверка, как модель понимает тип запроса (ответить / обсудить / ознакомиться / сделать). Ничего не меняет.
source "$(dirname "$0")/lib.sh"
load_config
export AISTUDIO_DATA="$(mktemp -d)"   # своя пустая папка: в базу студии проверка не заходит
export AISTUDIO_TEXT_ONLY=1
export LLM_URL="${LLM_URL:-http://127.0.0.1:8081}" LLM_ENGINE="${LLM_ENGINE:-llama}" LLM_MODEL="${LLM_MODEL:-architect}"
for v in AGENT_LLM_URL AGENT_LLM_MODEL REASONING_MODE; do [ -n "${!v:-}" ] && export "$v"; done
[ -n "${AGENT_LLM_URL:-}" ] && export AGENT_LLM_ENGINE=external
cd "$ROOT"
"$ROOT/venv/bin/python" scripts/check_intent.py "$@"
rm -rf "$AISTUDIO_DATA"
