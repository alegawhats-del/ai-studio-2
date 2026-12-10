#!/usr/bin/env bash
# Запуск всех сервисов (текстовая модель, приложение, туннель). Безопасно запускать повторно.
source "$(dirname "$0")/scripts/lib.sh"
mkdir -p "$ROOT/run" "$ROOT/logs"
SV="$ROOT/venv/bin"
CONF="$ROOT/supervisord.conf"
PIDF="$ROOT/run/supervisord.pid"
if [ -f "$PIDF" ] && kill -0 "$(cat "$PIDF")" 2>/dev/null; then
  "$SV/supervisorctl" -c "$CONF" update
  "$SV/supervisorctl" -c "$CONF" restart all
else
  rm -f "$ROOT/run/supervisor.sock" "$PIDF"
  "$SV/supervisord" -c "$CONF"
fi
sleep 3
"$SV/supervisorctl" -c "$CONF" status || true
