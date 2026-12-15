#!/usr/bin/env bash
# Запуск llama-server для одной роли: bash run_llm.sh architect | agent
source "$(dirname "$0")/lib.sh"
load_config
ROLE="${1:-architect}"
BIN="$LLAMA_DIR/build/bin/llama-server"
# библиотеки llama.cpp лежат рядом с llama-server: так сервер находит их, даже если папку llama.cpp переносили
export LD_LIBRARY_PATH="$LLAMA_DIR/build/bin:$LLAMA_DIR/build/lib${LD_LIBRARY_PATH:+:$LD_LIBRARY_PATH}"

if [ "$ROLE" = "embed" ]; then
  # маленькая модель эмбеддингов для поиска по коду по смыслу (search_code)
  URL="${EMBED_URL:-}"
  MODEL="${EMBED_MODEL_PATH:-}"
  BIN="$LLAMA_DIR/build/bin/llama-server"
  if [ -z "$URL" ] || [ -z "$MODEL" ] || [ ! -f "$MODEL" ] || [ ! -x "$BIN" ]; then
    echo "Модель эмбеддингов не задана (EMBED_URL / EMBED_REPO) — поиск по коду будет только точным."
    exec sleep infinity
  fi
  PORT="$(printf '%s' "$URL" | sed -n 's#.*:\([0-9][0-9]*\)/*$#\1#p')"; PORT="${PORT:-8083}"
  echo "Эмбеддинги: $(basename "$MODEL"), порт $PORT"
  # pooling: Qwen3-Embedding требует last; у других моделей своё (EMBED_POOLING=mean/cls/last)
  exec "$BIN" -m "$MODEL" --host 127.0.0.1 --port "$PORT" -a "${EMBED_MODEL:-embed}" --embedding \
    --pooling "${EMBED_POOLING:-last}" -c "${EMBED_CTX:-8192}" -b 8192 -ub 8192 -np 2 -ngl 999 -t 8 ${EMBED_EXTRA_ARGS:-}
fi

if [ "$ROLE" = "agent" ]; then
  URL="${AGENT_LLM_URL:-}"
  if [ -z "$URL" ] || [ "${AGENT_ENGINE:-llama}" != "llama" ]; then
    echo "Агент: отдельная модель не задана или запущена вне студии (AGENT_ENGINE=${AGENT_ENGINE:-}). llama-server не запускаю."
    exec sleep infinity
  fi
  MODEL="${AGENT_MODEL_PATH:-}"; MMPROJ="${AGENT_MMPROJ_PATH:-}"
  MTP="${AGENT_MTP_PATH:-}"; MTP_ON="${AGENT_MTP:-1}"; MTP_N="${AGENT_MTP_N:-1}"; DRAFT="${AGENT_DRAFT_PATH:-}"
  ALIAS="${AGENT_LLM_MODEL:-agent}"
  CTX="${AGENT_CTX:-131072}"; NP="${AGENT_PARALLEL:-3}"
  CPU_MOE="${AGENT_CPU_MOE:-0}"; EXTRA="${AGENT_EXTRA_ARGS:-}"
  LOGF="$ROOT/logs/llm_agent.log"
  DEFAULT_PORT=8082
else
  URL="${LLM_URL:-http://127.0.0.1:8081}"
  if [ "${LLM_ENGINE:-llama}" != "llama" ]; then
    echo "Архитектор: движок ${LLM_ENGINE} — модель запущена отдельно, студия ходит на $URL. llama-server не запускаю."
    exec sleep infinity
  fi
  MODEL="${ARCHITECT_MODEL_PATH:-}"; MMPROJ="${ARCHITECT_MMPROJ_PATH:-}"
  MTP="${ARCHITECT_MTP_PATH:-}"; MTP_ON="${ARCHITECT_MTP:-1}"; MTP_N="${ARCHITECT_MTP_N:-1}"; DRAFT="${ARCHITECT_DRAFT_PATH:-}"
  ALIAS="${LLM_MODEL:-architect}"
  CTX="${ARCHITECT_CTX:-131072}"; NP="${ARCHITECT_PARALLEL:-2}"
  # размер контекста, выбранный в Админке → Мониторинг, важнее config.env
  if [ -f "$ROOT/data/llm_ctx" ]; then _c="$(tr -dc '0-9' < "$ROOT/data/llm_ctx")"; [ -n "$_c" ] && [ "$_c" -ge 4096 ] && CTX="$_c"; fi
  LOGF="$ROOT/logs/llm.log"
  CPU_MOE="${ARCHITECT_CPU_MOE:-0}"; EXTRA="${ARCHITECT_EXTRA_ARGS:-}"
  # режим распределения модели между видеокартой и оперативкой, выбранный в Админке → Мониторинг
  PROFILE="$(cat "$ROOT/data/llm_profile" 2>/dev/null || true)"
  case "$PROFILE" in
    text) CPU_MOE=0 ;;
    balance) CPU_MOE="${ARCHITECT_MOE_BALANCE:-auto}" ;;
    media) CPU_MOE="${ARCHITECT_CPU_MOE:-0}" ;;
  esac
  echo "Режим видеокарты: ${PROFILE:-по config.env}"
  DEFAULT_PORT=8081
fi

# Архитектор в режиме auto раскладывается по свободной видеопамяти: ждём, пока Агент на той же карте займёт своё место,
# иначе Архитектор заберёт всё и Агенту не хватит (до AGENT_WAIT секунд, потом стартуем как есть)
if [ "$ROLE" = "architect" ] && [ "$CPU_MOE" = "auto" ] && [ -n "${AGENT_LLM_URL:-}" ] && [ "${AGENT_ENGINE:-llama}" = "llama" ]; then
  echo "Жду, пока загрузится Агент (${AGENT_LLM_URL}), чтобы занять оставшуюся видеопамять"
  for _ in $(seq 1 $(( ${AGENT_WAIT:-900} / 5 ))); do
    curl -fs -m 3 "${AGENT_LLM_URL%/}/health" >/dev/null 2>&1 && { echo "Агент готов"; break; }
    sleep 5
  done
fi

# Контекст на один чат держим в 32k…LLM_CTX_MAX (по умолчанию 256k): старые настройки вроде 1M не запускаются
CTX_MAX="${LLM_CTX_MAX:-262144}"
[[ "$CTX" =~ ^[0-9]+$ ]] || CTX=131072
[[ "$NP" =~ ^[0-9]+$ ]] && [ "$NP" -ge 1 ] || NP=1
if [ "$CTX" -gt "$CTX_MAX" ]; then echo "Контекст $CTX больше LLM_CTX_MAX=$CTX_MAX — беру $CTX_MAX"; CTX="$CTX_MAX"; fi
if [ "$CTX" -lt 32768 ]; then CTX=32768; fi
# Защита от бесконечных падений: если прошлый запуск этой роли упал без видеопамяти,
# сначала откатываемся на 128k, потом на одно место. Выбор в Админке после этого снова работает.
if [ -f "$LOGF" ]; then
  _prev="$(awk -v r="Роль: $ROLE," 'index($0, r) {buf=""} {buf = buf "\n" $0} END {print buf}' "$LOGF" | tail -n 400)"
  if printf '%s' "$_prev" | grep -qiE "out of memory|cudaMalloc failed|failed to allocate|unable to allocate"; then
    if [ "$CTX" -gt 131072 ]; then
      echo "Прошлый запуск упал без видеопамяти — откатываю контекст на 128k"
      CTX=131072
      [ "$ROLE" = "architect" ] && echo 131072 > "$ROOT/data/llm_ctx"
    elif [ "$NP" -gt 1 ]; then
      echo "Прошлый запуск упал без видеопамяти и на 128k — запускаю с одним местом (один чат за раз)"
      NP=1
    else
      echo "Прошлый запуск упал без видеопамяти даже на 128k и одном месте: модели не помещаются вместе."
      echo "Поставь в config.env ARCHITECT_CPU_MOE=auto (часть Архитектора уйдёт в оперативку) или LLM_KV_TYPE=q8_0."
    fi
  fi
fi

if [ ! -x "$BIN" ] || [ -z "$MODEL" ] || [ ! -f "$MODEL" ]; then
  echo "Модель роли $ROLE не готова (нет llama-server или файла модели). Запусти ./install.sh models"
  sleep 300
  exit 1
fi
PORT="$(printf '%s' "$URL" | sed -n 's#.*:\([0-9][0-9]*\)/*$#\1#p')"; PORT="${PORT:-$DEFAULT_PORT}"
echo "Роль: $ROLE, модель: $(basename "$MODEL"), контекст на один чат: $CTX, мест: $NP"
HELP="$("$BIN" --help 2>&1 || true)"
ARGS=(-m "$MODEL" --host 127.0.0.1 --port "$PORT" -a "$ALIAS" --jinja
      -c $((CTX * NP)) -np "$NP" -t "${LLM_THREADS:-16}")
if [ -n "${LLM_KV_TYPE:-}" ]; then ARGS+=(--cache-type-k "$LLM_KV_TYPE" --cache-type-v "$LLM_KV_TYPE"); fi
if [ -n "$MMPROJ" ] && [ -f "$MMPROJ" ]; then ARGS+=(--mmproj "$MMPROJ"); fi
# Ускорение без потери качества: черновик предлагает несколько токенов, основная модель проверяет их одним проходом
# и оставляет только те, что выбрала бы сама. Ответы те же, генерация быстрее.
if [ "$MTP_ON" != "0" ] && [ -n "$MTP" ] && [ -f "$MTP" ]; then
  if printf '%s' "$HELP" | grep -q -- "--spec-type"; then
    ARGS+=(--spec-type draft-mtp --spec-draft-n-max "$MTP_N" --model-draft "$MTP" -ngld 99)
    echo "Ускорение MTP: $(basename "$MTP"), токенов вперёд: $MTP_N"
  else
    echo "Эта сборка llama.cpp не знает MTP (--spec-type): запускаю без ускорения. Обнови: ./install.sh redo llama"
  fi
elif [ -n "$DRAFT" ] && [ -f "$DRAFT" ]; then
  # обычная маленькая draft-модель того же семейства (тот же словарь токенов)
  ARGS+=(--model-draft "$DRAFT" -ngld 99)
  echo "Ускорение draft-моделью: $(basename "$DRAFT")"
fi
if [ -n "$EXTRA" ]; then read -r -a _extra <<< "$EXTRA"; ARGS+=("${_extra[@]}"); fi

NGPU="$(nvidia-smi --query-gpu=index --format=csv,noheader 2>/dev/null | wc -l)"; [ "${NGPU:-0}" -ge 1 ] || NGPU=1
HAS_FIT=0; printf '%s' "$HELP" | grep -q -- "--fit" && HAS_FIT=1
if [ "$CPU_MOE" = "auto" ] && [ "$HAS_FIT" = 0 ]; then
  echo "В этой сборке llama.cpp нет автоматической раскладки (--fit): кладу всё на видеокарту"
  CPU_MOE=0
fi
case "$CPU_MOE" in
  all) ARGS+=(-ngl 999 --cpu-moe) ;;           # MoE: эксперты в оперативке, общие слои на карте
  0|"") ARGS+=(-ngl "${LLM_GPU_LAYERS:-999}") ;; # всё на видеокарте
  auto)
    # llama.cpp сам меряет свободную видеопамять и кладёт на карты столько модели, сколько помещается вместе с контекстом
    ARGS+=(--fit on)
    printf '%s' "$HELP" | grep -q -- "--fit-target" && ARGS+=(--fit-target "${LLM_FIT_TARGET:-2048}")
    ;;
  *) ARGS+=(-ngl 999 --n-cpu-moe "$CPU_MOE") ;;  # N слоёв экспертов в оперативке
esac
echo "llama-server ${ARGS[*]}"
exec "$BIN" "${ARGS[@]}"
