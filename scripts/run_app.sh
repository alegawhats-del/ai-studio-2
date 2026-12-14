#!/usr/bin/env bash
source "$(dirname "$0")/lib.sh"
load_config
export AISTUDIO_DATA="$ROOT/data"
export AISTUDIO_WORKFLOWS="$ROOT/workflows"
export AGENT_SPACE="$WS/agent-space"
export AISTUDIO_TEXT_ONLY=1
export LLM_URL="${LLM_URL:-http://127.0.0.1:8081}"
export LLM_ENGINE="${LLM_ENGINE:-llama}"
export LLM_MODEL="${LLM_MODEL:-architect}"
export AGENT_CTX="${AGENT_CTX:-131072}"
export AGENT_PARALLEL="${AGENT_PARALLEL:-3}"
export MAX_ACTIVE_JOBS_PER_USER="${MAX_ACTIVE_JOBS_PER_USER:-3}"
for v in AGENT_PROXY ADMIN_USER MAX_UPLOAD_MB AGENT_MAX_STEPS LLM_ENGINE_NAME LLM_MODEL_NAME LLM_EFFORT LLM_EFFORT_DEEP LLM_CTX_MAX \
         LLM_START_WAIT LLM_SYSTEM_PROMPT AGENT_LLM_URL AGENT_LLM_MODEL AGENT_LLM_ENGINE_NAME AGENT_LLM_MODEL_NAME \
         REASONING_MODE ARCHITECT_REVIEW_ROUNDS SEARCH_PROVIDER BRAVE_API_KEY TAVILY_API_KEY SEARXNG_URL; do
  [ -n "${!v:-}" ] && export "$v"
done
# Агент, запущенный студией через llama-server, для приложения — «внешний» сервер: окно задаёт AGENT_CTX при запуске
[ -n "${AGENT_LLM_URL:-}" ] && export AGENT_LLM_ENGINE=external
cd "$ROOT"
# APP_HOST=0.0.0.0 открывает сайт по IP сервера (без шифрования): только для теста, для работы — домен через туннель
exec "$ROOT/venv/bin/uvicorn" app.main:app --host "${APP_HOST:-127.0.0.1}" --port "${APP_PORT:-8000}" \
  --proxy-headers --forwarded-allow-ips '*' --timeout-keep-alive 75
