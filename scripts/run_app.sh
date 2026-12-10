#!/usr/bin/env bash
source "$(dirname "$0")/lib.sh"
load_config
export AISTUDIO_DATA="$ROOT/data"
export AISTUDIO_WORKFLOWS="$ROOT/workflows"
export AGENT_SPACE="$WS/agent-space"
[ -n "${AGENT_PROXY:-}" ] && export AGENT_PROXY
[ -n "${ADMIN_USER:-}" ] && export ADMIN_USER
[ -n "${MAX_UPLOAD_MB:-}" ] && export MAX_UPLOAD_MB
[ -n "${AGENT_MAX_STEPS:-}" ] && export AGENT_MAX_STEPS
export QWEN_PARALLEL="${QWEN_PARALLEL:-3}"
export QWEN_CTX="${QWEN_CTX:-65536}"
export AISTUDIO_TEXT_ONLY=1
export COMFY_URL="http://127.0.0.1:8188"
export LLM_URL="${LLM_URL:-http://127.0.0.1:8081}"
export LLM_ENGINE="${LLM_ENGINE:-llama}"
export LLM_MODEL="${LLM_MODEL:-deepseek}"
for v in LLM_ENGINE_NAME LLM_MODEL_NAME LLM_EFFORT LLM_EFFORT_DEEP LLM_CTX_MAX LLM_START_WAIT; do
  [ -n "${!v:-}" ] && export "$v"
done
export MAX_ACTIVE_JOBS_PER_USER="${MAX_ACTIVE_JOBS_PER_USER:-3}"
[ -n "${LLM_SYSTEM_PROMPT:-}" ] && export LLM_SYSTEM_PROMPT
cd "$ROOT"
# APP_HOST=0.0.0.0 открывает сайт по IP сервера (без шифрования): только для теста, для работы — домен через туннель
exec "$ROOT/venv/bin/uvicorn" app.main:app --host "${APP_HOST:-127.0.0.1}" --port "${APP_PORT:-8000}" \
  --proxy-headers --forwarded-allow-ips '*' --timeout-keep-alive 75
