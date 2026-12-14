#!/usr/bin/env bash
# Применение изменения, которое предложил ИИ (Админка → Обновления). Запускает приложение, отдельно от себя:
# во время работы скрипта приложение перезапускается.
#   1. берёт свежую версию с GitHub и накладывает на неё патч;
#   2. проверяет код (Python компилируется и импортируется, JS без синтаксических ошибок);
#   3. проверяет, что GitHub примет коммит;
#   4. перезапускает приложение и ждёт, пока оно ответит;
#   5. всё хорошо — отправляет коммит на GitHub; не поднялось — возвращает прошлую версию.
set -u
ROOT="${AISTUDIO_ROOT:?}"
ID="${UPD_ID:?}"
LOG="$UPD_DIR/$ID.log"
RES="$UPD_DIR/$ID.json"
cd "$ROOT" || exit 1
export GIT_TERMINAL_PROMPT=0

say() { echo "$(date '+%H:%M:%S') $*" >> "$LOG"; }
finish() {
  python3 - "$RES" "$1" "$2" "${3:-}" <<'PY'
import json, sys
json.dump({"status": sys.argv[2], "message": sys.argv[3], "commit": sys.argv[4]}, open(sys.argv[1], "w", encoding="utf-8"), ensure_ascii=False)
PY
  say "ИТОГ: $1 — $2"
  exit 0
}
run() { "$@" >> "$LOG" 2>&1; }

PORT="$(grep -E '^APP_PORT=' config.env 2>/dev/null | tail -1 | cut -d= -f2 | tr -d '"' | tr -d "'")"
PORT="${PORT:-8000}"
PY="$ROOT/venv/bin/python"; [ -x "$PY" ] || PY=python3
URL="${UPD_REMOTE:-https://x-access-token:${GH_TOKEN}@github.com/${UPD_REPO}.git}"   # UPD_REMOTE — только для тестов
RESTART="${UPD_RESTART_CMD:-bash $ROOT/install.sh update}"

say "Обновление №$ID: $UPD_TITLE"
PREV="$(git rev-parse HEAD)"
say "Текущая версия: $(git log -1 --format='%h %s')"

say "Беру свежую версию с GitHub"
run git fetch -q --depth 50 origin main || finish failed "Не удалось связаться с GitHub, ничего не изменено"
cp config.env config.env.bak 2>/dev/null
run git reset -q --hard origin/main || finish failed "Не удалось переключиться на версию с GitHub"

say "Накладываю изменения"
if ! run git apply --3way --index "$UPD_PATCH"; then
  run git reset -q --hard "$PREV"
  finish failed "Изменения не накладываются: код на GitHub уже поменялся. Попроси ИИ обновить копию (github_pull) и предложить заново."
fi
run git diff --cached --stat

say "Проверяю код"
if ! run "$PY" -m compileall -q app scripts; then
  run git reset -q --hard "$PREV"; finish failed "В Python-коде ошибка, ничего не применено. Подробности в журнале."
fi
TMPD="$(mktemp -d)"
if ! (cd "$ROOT" && AISTUDIO_DATA="$TMPD" MONGO_URI= "$PY" -c "import app.main" >> "$LOG" 2>&1); then
  rm -rf "$TMPD"; run git reset -q --hard "$PREV"; finish failed "Приложение не загружается с этими изменениями, ничего не применено. Подробности в журнале."
fi
rm -rf "$TMPD"
if command -v node >/dev/null 2>&1; then
  for f in app/static/*.js; do
    if ! run node --check "$f"; then
      run git reset -q --hard "$PREV"; finish failed "Ошибка в $f, ничего не применено. Подробности в журнале."
    fi
  done
fi
for f in *.sh scripts/*.sh; do
  [ -f "$f" ] || continue
  if ! run bash -n "$f"; then
    run git reset -q --hard "$PREV"; finish failed "Ошибка в скрипте $f, ничего не применено."
  fi
done

run git -c user.name="AI Studio" -c user.email="ai-studio@users.noreply.github.com" commit -q -m "$UPD_TITLE" -m "Предложено ИИ в AI Studio, применил ${GH_USER} (обновление №$ID)."
NEW="$(git rev-parse HEAD)"

say "Проверяю, что GitHub примет изменения"
if ! OUT="$(git push --dry-run "$URL" HEAD:refs/heads/main 2>&1)"; then
  echo "${OUT//${GH_TOKEN}/***}" >> "$LOG"
  run git reset -q --hard "$PREV"
  finish failed "GitHub не принимает изменения: у токена нет права записи в ${UPD_REPO} или там появились новые коммиты. Ничего не применено."
fi

say "Перезапускаю приложение"
run bash -c "$RESTART"
up=0
for i in $(seq 1 45); do
  sleep 2
  if curl -fs -m 3 -o /dev/null "http://127.0.0.1:$PORT/" && curl -s -m 3 -o /dev/null -w '%{http_code}' "http://127.0.0.1:$PORT/api/me" | grep -qE '^(200|401)$'; then
    up=1; break
  fi
done

if [ "$up" != 1 ]; then
  say "Приложение не ответило за 90 секунд, возвращаю прошлую версию"
  run git reset -q --hard "$PREV"
  run bash -c "$RESTART"
  finish rolled_back "После обновления приложение не запустилось. Вернул прошлую версию, на GitHub ничего не отправлено."
fi

say "Приложение работает, отправляю на GitHub"
if ! git push "$URL" HEAD:refs/heads/main >> "$LOG" 2>&1; then
  sed -i "s#${GH_TOKEN}#***#g" "$LOG"
  say "GitHub не принял, возвращаю прошлую версию"
  run git reset -q --hard "$PREV"
  run bash -c "$RESTART"
  finish rolled_back "GitHub не принял коммит. Вернул прошлую версию, чтобы сервер и GitHub не расходились."
fi
sed -i "s#${GH_TOKEN}#***#g" "$LOG"
run git fetch -q --depth 50 origin main
finish applied "Обновление применено и отправлено на GitHub." "$(git rev-parse --short "$NEW")"
