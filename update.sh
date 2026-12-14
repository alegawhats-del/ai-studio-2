#!/usr/bin/env bash
# Обновление AI Studio без переустановки.
#   bash update.sh                      — из GitHub (git pull), если папка подключена к репозиторию
#   bash update.sh /root/ai-studio.zip  — из архива
# config.env, data (пользователи, чаты, файлы) и workflows не трогаются.
set -euo pipefail
ROOT="$(cd "$(dirname "$0")" && pwd)"
cd "$ROOT"
if [ $# -eq 0 ] && [ -d "$ROOT/.git" ]; then
  cp "$ROOT/config.env" "$ROOT/config.env.bak"
  git fetch --depth 1 origin main
  git reset --hard origin/main
  echo "Версия: $(git log -1 --format='%h %s')"
  exec bash "$ROOT/install.sh" update
fi
ZIP="${1:-/root/ai-studio.zip}"
[ -f "$ZIP" ] || { echo "Нет файла $ZIP. Залей архив и укажи путь: bash update.sh /путь/ai-studio.zip"; exit 1; }
TMP="$(mktemp -d)"
python3 -m zipfile -e "$ZIP" "$TMP"
SRC="$TMP/ai-studio"
[ -d "$SRC/ai-studio" ] && SRC="$SRC/ai-studio"
[ -f "$SRC/install.sh" ] || { echo "В архиве нет ai-studio/install.sh"; rm -rf "$TMP"; exit 1; }
cp "$ROOT/config.env" "$ROOT/config.env.bak"
rm -rf "$ROOT/app/static" "$ROOT/app/__pycache__"
cp -r "$SRC/app" "$SRC/scripts" "$ROOT/"
cp "$SRC/install.sh" "$SRC/start.sh" "$SRC/ctl.sh" "$SRC/update.sh" "$SRC/supervisord.conf" "$SRC/README.md" "$ROOT/"
[ -f "$SRC/config.env.example" ] && cp "$SRC/config.env.example" "$ROOT/"
rm -rf "$TMP"
bash "$ROOT/install.sh" update
