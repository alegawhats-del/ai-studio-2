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
      -c $((CTX * NP)) -np "$NP" -t "${QWEN_THREADS:-16}")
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
  balance) QWEN_CPU_MOE="${QWEN_MOE_BALANCE:-auto}" ;;
esac
echo "Режим видеокарты: ${PROFILE:-media}"
NGPU="$(nvidia-smi --query-gpu=index --format=csv,noheader 2>/dev/null | wc -l)"; [ "${NGPU:-0}" -ge 1 ] || NGPU=1
NL="${LLM_N_LAYERS:-40}"
HAS_FIT=0; printf '%s' "$HELP" | grep -q -- "--fit" && HAS_FIT=1
if [ "${QWEN_CPU_MOE:-all}" = "auto" ] && [ "$HAS_FIT" = 0 ]; then
  echo "В этой сборке llama.cpp нет автоматической раскладки (--fit): оставляю на картах половину слоёв экспертов"
  QWEN_CPU_MOE=$((NL / 2))
fi
case "${QWEN_CPU_MOE:-all}" in
  all) ARGS+=(-ngl 999 --cpu-moe) ;;
  0|"") ARGS+=(-ngl 999) ;;
  auto)
    # llama.cpp сам меряет свободную видеопамять всех карт и кладёт на них столько модели, сколько помещается
    # вместе с контекстом; остальное остаётся в оперативке. LLM_FIT_TARGET — сколько МиБ оставить свободным на каждой карте.
    ARGS+=(--fit on)
    printf '%s' "$HELP" | grep -q -- "--fit-target" && ARGS+=(--fit-target "${LLM_FIT_TARGET:-2048}")
    ;;
  *)
    # N слоёв экспертов остаются в оперативке. Слои модели делятся между картами по порядку, поэтому «оперативные»
    # слои берём поровну из доли каждой карты: иначе всё, что на видеопамяти, досталось бы последней карте.
    N="$QWEN_CPU_MOE"; LIST=""
    PER=$((NL / NGPU)); KEEP=$(( (NL - N) / NGPU ))
    for g in $(seq 0 $((NGPU - 1))); do
      first=$((g * PER)); last=$(( g == NGPU - 1 ? NL - 1 : first + PER - 1 ))
      for i in $(seq "$first" $((last - KEEP))); do LIST="${LIST:+$LIST|}$i"; done
    done
    ARGS+=(-ngl 999)
    if [ "$NGPU" -gt 1 ] && [ -n "$LIST" ]; then
      ARGS+=(-ot "blk\\.($LIST)\\.ffn_(up|down|gate)_(ch|)exps=CPU")
    else
      ARGS+=(--n-cpu-moe "$N")
    fi
    ;;
esac
echo "llama-server ${ARGS[*]}"
exec "$BIN" "${ARGS[@]}"
