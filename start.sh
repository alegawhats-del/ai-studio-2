#!/usr/bin/env bash
# Запуск всех сервисов (текстовая модель, приложение, туннель). Безопасно запускать повторно.
source "$(dirname "$0")/scripts/lib.sh"
mkdir -p "$ROOT/run" "$ROOT/logs"
SV="$ROOT/venv/bin"
CONF="$ROOT/supervisord.conf"
PIDF="$ROOT/run/supervisord.pid"
# после перезагрузки сервера в pid-файле может остаться номер чужого процесса: проверяем, что это наш supervisord
PID="$(cat "$PIDF" 2>/dev/null || true)"
if [ -n "$PID" ] && kill -0 "$PID" 2>/dev/null && tr '\0' ' ' < "/proc/$PID/cmdline" 2>/dev/null | grep -q "supervisord"; then
  # уже работает: подхватить новые сервисы и запустить остановленные, работающие не трогать
  "$SV/supervisorctl" -c "$CONF" update
  "$SV/supervisorctl" -c "$CONF" start all
else
  rm -f "$ROOT/run/supervisor.sock" "$PIDF"
  "$SV/supervisord" -c "$CONF"
fi
sleep 3
"$SV/supervisorctl" -c "$CONF" status || true
