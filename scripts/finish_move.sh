#!/usr/bin/env bash
# Доделать переезд: /workspace уже скопирован на новый сервер, доставить программы вокруг него и запустить студию.
# Запускается только вручную. config.env, базу и модели не меняет.
source "$(dirname "$0")/lib.sh"
cd "$ROOT" || exit 1
load_config
BAD=0

log "1/4 Проверяю, что скопировалось"
[ -s config.env ] && ok "config.env на месте" || { warn "НЕТ config.env"; BAD=1; }
[ -s data/secret.key ] && ok "ключ шифрования серверов на месте" || warn "нет data/secret.key (нормально, если SSH-серверы не добавлял)"
if [ -s data/studio.db ]; then
  T="$(mktemp -d)"; cp data/studio.db* "$T/"   # смотрим копию, саму базу не трогаем
  R="$(python3 - "$T/studio.db" <<'PY'
import sqlite3, sys
try:
    c = sqlite3.connect(sys.argv[1])
    n = [c.execute(f"SELECT count(*) FROM {t}").fetchone()[0] for t in ("users", "projects", "chats", "messages")]
    print(c.execute("PRAGMA quick_check").fetchone()[0].split("\n")[0], *n)
except Exception as e:
    print("ошибка:", e)
PY
)"; rm -rf "$T"
  case "$R" in
    "ok "*) set -- $R; ok "база целая: пользователей $2, проектов $3, чатов $4, сообщений $5" ;;
    *) warn "БАЗА ПОВРЕЖДЕНА: $R"; BAD=1 ;;
  esac
else warn "НЕТ базы data/studio.db"; BAD=1; fi
[ -d "$WS/agent-space" ] && ok "рабочие папки: $(du -sh "$WS/agent-space" 2>/dev/null | cut -f1)" || { warn "НЕТ папки agent-space (файлы проектов)"; BAD=1; }
chk_model() { [ -n "$2" ] || return 0; [ -s "$2" ] && ok "$1: $(basename "$2"), $(du -hL "$2" | cut -f1)" || { warn "НЕТ модели: $1 — $2"; BAD=1; }; }
[ "${LLM_ENGINE:-llama}" = "llama" ] && { [ -n "${ARCHITECT_MODEL_PATH:-}" ] || { warn "НЕТ списка моделей llm-models/current.env"; BAD=1; }; chk_model "Архитектор" "${ARCHITECT_MODEL_PATH:-}"; }
[ -n "${AGENT_LLM_URL:-}" ] && chk_model "Агент" "${AGENT_MODEL_PATH:-}"
if [ "$BAD" = 1 ]; then
  echo; warn "Скопировалось не всё. Ничего не ставил и не запускал. Пришли этот вывод."
  exit 1
fi

log "2/4 Ставлю программы, которые не переехали"
FAIL=""
for s in apt app tools browser cloudflared sandbox; do ./install.sh redo "$s" || FAIL="$FAIL $s"; done
# у песочницы на новом сервере мог получиться другой номер: файлы проектов со старым номером отдаём ей же
find "$WS/agent-space" -nouser -exec chown -h aistudio-sbx:aistudio-sbx {} + 2>/dev/null
if [ "${LLM_ENGINE:-llama}" = "llama" ] || [ "${AGENT_ENGINE:-llama}" = "llama" ]; then
  if LD_LIBRARY_PATH="$LLAMA_DIR/build/bin:$LLAMA_DIR/build/lib" "$LLAMA_DIR/build/bin/llama-server" --version >/dev/null 2>&1; then ok "llama-server работает"
  else warn "llama-server здесь не запускается, собираю заново (это дольше остального)"; ./install.sh redo llama || FAIL="$FAIL llama"; fi
fi
[ -z "$FAIL" ] || warn "Не встали шаги:$FAIL"

log "3/4 Запускаю студию"
bash start.sh
for _ in $(seq 1 30); do curl -fs -m 3 -o /dev/null http://127.0.0.1:8000/ && break; sleep 2; done

log "4/4 Итог"
./ctl.sh status
curl -fs -m 5 -o /dev/null http://127.0.0.1:8000/ && ok "студия отвечает" || warn "студия не отвечает: tail -n 40 logs/app.log"
grep -q "Registered tunnel connection" <(tail -n 40 logs/tunnel.log 2>/dev/null) && ok "туннель подключён" || warn "туннель пока не подключился: tail -n 20 logs/tunnel.log"
echo "Модели загружаются ещё несколько минут, сайт уже можно открывать."
