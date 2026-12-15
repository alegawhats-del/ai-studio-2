#!/bin/sh
# llama-server одной роли в контейнере ggml-org/llama.cpp:server-cuda.
# Окружение: MODEL (файл в /models), ALIAS, PORT, CTX (на один чат), NP (одновременных чатов), CPU_MOE, KV, EXTRA
BIN="$(command -v llama-server || echo /app/llama-server)"
[ -f "/models/$MODEL" ] || { echo "Нет файла /models/$MODEL — положи GGUF в папку models/ и проверь имя в .env"; sleep 60; exit 1; }
if [ "${EMBEDDING:-0}" = "1" ]; then
  # модель эмбеддингов для поиска по коду по смыслу
  exec "$BIN" -m "/models/$MODEL" -a "${ALIAS:-embed}" --host 0.0.0.0 --port "${PORT}" --embedding --pooling "${POOLING:-last}" \
    -c 8192 -b 8192 -ub 8192 -np 2 -ngl 999
fi
set -- -m "/models/$MODEL" -a "${ALIAS}" --host 0.0.0.0 --port "${PORT}" --jinja \
  -c $(( ${CTX:-131072} * ${NP:-2} )) -np "${NP:-2}" -t "${THREADS:-16}"
[ -n "$KV" ] && set -- "$@" --cache-type-k "$KV" --cache-type-v "$KV"
[ -n "$MMPROJ" ] && [ -f "/models/$MMPROJ" ] && set -- "$@" --mmproj "/models/$MMPROJ"
# MTP-черновик: ускорение без потери качества (основная модель проверяет каждый токен)
[ -n "$MTP" ] && [ -f "/models/$MTP" ] && set -- "$@" --spec-type draft-mtp --spec-draft-n-max "${MTP_N:-1}" --model-draft "/models/$MTP" -ngld 99
case "${CPU_MOE:-0}" in
  0|"") set -- "$@" -ngl 999 ;;
  all) set -- "$@" -ngl 999 --cpu-moe ;;
  auto) set -- "$@" --fit on ;;
  *) set -- "$@" -ngl 999 --n-cpu-moe "$CPU_MOE" ;;
esac
# shellcheck disable=SC2086
[ -n "$EXTRA" ] && set -- "$@" $EXTRA
echo "$BIN $*"
exec "$BIN" "$@"
