#!/usr/bin/env bash
# SearXNG — свой поисковик-агрегатор на этом сервере (127.0.0.1:8888). Студия ищет через него первым, без ключей и лимитов.
#   bash scripts/install_searxng.sh           — поставить или обновить
source "$(dirname "$0")/lib.sh"
load_config
set -e
SRC="$WS/searxng-src"
VENV="$WS/searxng-venv"
CONF="$WS/searxng"
PORT="${SEARXNG_PORT:-8888}"

echo "==> Код SearXNG"
if [ -d "$SRC/.git" ]; then git -C "$SRC" pull -q --ff-only || true
else git clone -q --depth 1 https://github.com/searxng/searxng "$SRC"; fi

echo "==> Окружение Python"
[ -x "$VENV/bin/python" ] || python3 -m venv "$VENV"
"$VENV/bin/pip" install -q -U pip setuptools wheel pyyaml msgspec
"$VENV/bin/pip" install -q -r "$SRC/requirements.txt"
"$VENV/bin/pip" install -q --use-pep517 --no-build-isolation -e "$SRC"

echo "==> Настройки"
mkdir -p "$CONF"
if [ ! -f "$CONF/settings.yml" ]; then
  KEY="$(openssl rand -hex 32 2>/dev/null || python3 -c 'import secrets;print(secrets.token_hex(32))')"
  sed "s/__SECRET__/$KEY/; s/__PORT__/$PORT/" "$ROOT/docker/searxng/settings.yml" > "$CONF/settings.yml"
fi

echo "==> Подключаю к студии"
AISTUDIO_DATA="$ROOT/data" "$ROOT/venv/bin/python" - <<PY
import sys
sys.path.insert(0, "$ROOT")
from app import db
db.set_setting("searxng_url", "http://127.0.0.1:$PORT")
# «Авто» сначала спрашивает SearXNG, при сбое — DuckDuckGo и Bing
if db.get_setting("search_provider", "auto") in ("", "ddg", "bing"):
    db.set_setting("search_provider", "auto")
print("Студия: поиск через SearXNG (http://127.0.0.1:$PORT), запасные — DuckDuckGo и Bing")
PY

bash "$ROOT/ctl.sh" update >/dev/null 2>&1 || true
bash "$ROOT/ctl.sh" restart searxng app
for i in $(seq 1 30); do
  curl -fs "http://127.0.0.1:$PORT/search?q=test&format=json" >/dev/null 2>&1 && { echo "SearXNG работает: http://127.0.0.1:$PORT"; exit 0; }
  sleep 2
done
echo "SearXNG не ответил за минуту: ./ctl.sh tail -f searxng"
exit 1
