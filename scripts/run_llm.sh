#!/usr/bin/env bash
source "$(dirname "$0")/lib.sh"
load_config
if [ "${LLM_ENGINE:-llama}" != "llama" ]; then
  echo "Движок: ${LLM_ENGINE} — модель запущена отдельно, студия ходит на ${LLM_URL:-http://127.0.0.1:8081}. llama-server не запускаю."
  exec sleep infinity
fi
BIN="$LLAMA_DIR/build/bin/llama-server"
if [ ! -x "$BIN" ] || [ -z "${QWEN_MODEL_PATH:-}" ] || [ ! -f "${QWEN_MODEL_PATH:-/nonexistent}" ]; then
  echo "Текстовая модель не готова (нет llama-server или файла модели). Запусти ./install.sh models"
  sleep 300
  exit 1
fi
PORT="$(printf '%s' "${LLM_URL:-http://127.0.0.1:8081}" | sed -n 's#.*:\([0-9][0-9]*\)/*$#\1#p')"; PORT="${PORT:-8081}"
CTX="${QWEN_CTX:-65536}"
# размер контекста, выбранный в Админке → Мониторинг, важнее config.env
if [ -f "$ROOT/data/llm_ctx" ]; then _c="$(tr -dc '0-9' < "$ROOT/data/llm_ctx")"; [ -n "$_c" ] && [ "$_c" -ge 4096 ] && CTX="$_c"; fi
echo "Контекст на один чат: $CTX"
NP="${QWEN_PARALLEL:-3}"
HELP="$("$BIN" --help 2>&1 || true)"
ARGS=(-m "$QWEN_MODEL_PATH" --host 127.0.0.1 --port "$PORT" -a "${LLM_MODEL:-deepseek}" --jinja
      -c $((CTX * NP)) -np "$NP" -ngl 999 -t "${QWEN_THREADS:-16}")
if [ -n "${QWEN_KV_TYPE:-}" ]; then ARGS+=(--cache-type-k "$QWEN_KV_TYPE" --cache-type-v "$QWEN_KV_TYPE"); fi
if [ -n "${QWEN_MMPROJ_PATH:-}" ] && [ -f "$QWEN_MMPROJ_PATH" ]; then
  ARGS+=(--mmproj "$QWEN_MMPROJ_PATH")
fi
# размышления: включены, сила по умолчанию из config.env (в каждом запросе студия может задать свою)
if printf '%s' "$HELP" | grep -q -- "--reasoning-effort"; then
  ARGS+=(--reasoning on --reasoning-effort "${LLM_EFFORT:-50}")
fi
# свои дополнительные флаги llama-server
if [ -n "${QWEN_EXTRA_ARGS:-}" ]; then read -r -a _extra <<< "$QWEN_EXTRA_ARGS"; ARGS+=("${_extra[@]}"); fi
# режим распределения модели между видеокартой и оперативкой, выбранный в Админке → Мониторинг
PROFILE="$(cat "$ROOT/data/llm_profile" 2>/dev/null || true)"
case "$PROFILE" in
  text) QWEN_CPU_MOE=0 ;;
  balance) QWEN_CPU_MOE="${QWEN_MOE_BALANCE:-20}" ;;
esac
echo "Режим видеокарты: ${PROFILE:-media}"
case "${QWEN_CPU_MOE:-all}" in
  all) ARGS+=(--cpu-moe) ;;
  0|"") ;;
  *) ARGS+=(--n-cpu-moe "$QWEN_CPU_MOE") ;;
esac
echo "llama-server ${ARGS[*]}"
exec "$BIN" "${ARGS[@]}"
