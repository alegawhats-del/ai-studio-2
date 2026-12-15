#!/usr/bin/env bash
# Глубокое восстановление базы студии, когда повреждено даже её оглавление.
# Берёт официальный sqlite3 с sqlite.org (в нём есть .recover, в Ubuntu его нет) и вытаскивает всё,
# что осталось в страницах файла. Исходный файл не меняется. Запуск при остановленной студии:
#   ./ctl.sh stop app && bash scripts/db_recover_deep.sh data/broken/studio.db.now
set -uo pipefail
cd "$(dirname "$0")/.."
SRC="${1:-data/broken/studio.db.now}"
[ -f "$SRC" ] || { echo "Нет файла $SRC"; exit 1; }
T="$(mktemp -d /tmp/dbrec-XXXX)"
echo "Файл: $SRC, размер $(du -h "$SRC" | cut -f1), начало: $(head -c 15 "$SRC" | tr -dc '[:print:]')"
[ -f "$SRC-wal" ] && echo "Журнал: $(du -h "$SRC-wal" | cut -f1)"

echo "== Качаю sqlite3 с sqlite.org"
REL="$(curl -fsSL https://sqlite.org/download.html | grep -o '20[0-9][0-9]/sqlite-tools-linux-x64-[0-9]*\.zip' | head -1)"
[ -n "$REL" ] || { echo "Не нашёл ссылку на sqlite-tools на sqlite.org"; exit 1; }
curl -fsSL "https://sqlite.org/$REL" -o "$T/tools.zip" && (cd "$T" && unzip -qo tools.zip) || { echo "Не скачалось: https://sqlite.org/$REL"; exit 1; }
SQ="$(find "$T" -type f -name sqlite3 | head -1)"; chmod +x "$SQ"
echo "sqlite3 $("$SQ" --version | cut -d' ' -f1)"

best=""; bestn=-1
for v in nowal wal; do
  cp -a "$SRC" "$T/$v.db"
  [ "$v" = wal ] && { [ -f "$SRC-wal" ] && cp -a "$SRC-wal" "$T/$v.db-wal" || continue; }
  rm -f "$T/$v.out.db"
  "$SQ" "$T/$v.db" ".recover --ignore-freelist --lost-and-found lost_and_found" 2>"$T/$v.err" | "$SQ" "$T/$v.out.db" 2>>"$T/$v.err"
  n="$("$SQ" "$T/$v.out.db" "select (select count(*) from users)+(select count(*) from chats)+(select count(*) from messages)" 2>/dev/null || echo 0)"
  lf="$("$SQ" "$T/$v.out.db" "select count(*) from lost_and_found" 2>/dev/null || echo 0)"
  echo "== Вариант $([ $v = wal ] && echo 'с журналом' || echo 'без журнала'): пользователи+чаты+сообщения = $n, бесхозных строк = $lf"
  "$SQ" "$T/$v.out.db" "select 'пользователей', count(*) from users; select 'чатов', count(*) from chats; select 'сообщений', count(*) from messages; select 'проектов', count(*) from projects;" 2>/dev/null | sed 's/|/ /; s/^/   /'
  [ "${n:-0}" -gt "$bestn" ] && { bestn="$n"; best="$T/$v.out.db"; }
done

if [ -z "$best" ] || [ "$bestn" -le 0 ]; then
  echo
  echo "Таблицы восстановить не вышло. Файлы разбора лежат в $T (*.out.db, таблица lost_and_found) — пришли этот вывод."
  exit 1
fi
mkdir -p data/broken
STAMP="$(date +%Y%m%d-%H%M%S)"
for e in "" -wal -shm; do [ -f "data/studio.db$e" ] && mv "data/studio.db$e" "data/broken/studio.db.before-deep-$STAMP$e"; done
cp -a "$best" data/studio.db
echo
echo "ГОТОВО: восстановленная база поставлена в data/studio.db (строк в главных таблицах: $bestn)."
echo "Запусти студию: ./ctl.sh start app"
