#!/usr/bin/env bash
# Управление сервисами: ./ctl.sh status | restart app | stop all | tail -f llm
ROOT="$(cd "$(dirname "$0")" && pwd)"
exec "$ROOT/venv/bin/supervisorctl" -c "$ROOT/supervisord.conf" "$@"
