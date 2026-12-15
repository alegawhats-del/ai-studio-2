#!/usr/bin/env bash
source "$(dirname "$0")/lib.sh"
load_config
VENV="$WS/searxng-venv"
CONF="$WS/searxng/settings.yml"
if [ ! -x "$VENV/bin/python" ] || [ ! -f "$CONF" ]; then
  echo "SearXNG не установлен: ./install.sh searxng"
  exec sleep infinity
fi
export SEARXNG_SETTINGS_PATH="$CONF"
cd "$WS/searxng-src"
exec "$VENV/bin/python" -m searx.webapp
