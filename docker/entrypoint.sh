#!/usr/bin/env bash
# Запуск приложения в контейнере: главный админ из ADMIN_USER / ADMIN_PASSWORD, затем сайт.
set -e
cd /workspace/ai-studio-2
mkdir -p data logs run "$AGENT_SPACE"
if [ -n "${ADMIN_PASSWORD:-}" ] && [ "$ADMIN_PASSWORD" != "СМЕНИ_МЕНЯ_123" ]; then
  python3 scripts/users.py ensure-admin "${ADMIN_USER:-admin}" "$ADMIN_PASSWORD"
else
  echo "ADMIN_PASSWORD не задан в .env — главный администратор не создан. Задай его и перезапусти: docker compose up -d"
fi
exec uvicorn app.main:app --host 0.0.0.0 --port 8000 --proxy-headers --forwarded-allow-ips '*' --timeout-keep-alive 75
