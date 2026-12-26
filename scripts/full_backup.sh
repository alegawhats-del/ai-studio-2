#!/usr/bin/env bash
# Полная копия студии без моделей. Настройки и базу не меняет, только читает.
set -u
B="${B:-}"                              # для проверки на макете, на сервере пусто
S="$B/workspace/ai-studio-2"
OUT="$B/workspace/backups"
NAME="studio-$(date +%Y-%m-%d_%H-%M)"
ARC="$OUT/$NAME.tar.gz"
mkdir -p "$OUT/$NAME" && chmod 700 "$OUT" || exit 1
cd "$S" || exit 1

EX=(--exclude='*.gguf' --exclude='*.safetensors' --exclude='workspace/backups' --exclude='workspace/llama.cpp'
    --exclude='workspace/ComfyUI/models' --exclude='workspace/.hf_home' --exclude='workspace/ai-studio-2/venv' --exclude='workspace/ai-studio-2/voice-models' --exclude='workspace/ai-studio-2/voice-hd'
    --exclude='root/.cache' --exclude='home/*/.cache' --exclude='*.sock')
DIRS=(); for d in workspace root home etc; do [ -d "$B/$d" ] && DIRS+=("$d"); done

echo "1/5 Считаю размер..."
NEED=$(du -sck "${EX[@]}" --exclude="$OUT" --exclude="$B/workspace/llama.cpp" --exclude="$B/workspace/ComfyUI/models" \
  --exclude="$S/venv" --exclude="$S/voice-models" --exclude="$S/voice-hd" --exclude="$B/root/.cache" "${DIRS[@]/#/$B/}" 2>/dev/null | tail -1 | cut -f1)
FREE=$(df -Pk "$OUT" | awk 'NR==2{print $4}')
echo "    данных: $((NEED/1024)) МБ, свободно: $((FREE/1024)) МБ"
[ "$FREE" -gt "$NEED" ] || { echo "СТОП: мало места, ничего не делал"; exit 1; }

# что стояло на сервере: пригодится при восстановлении
find "$B/workspace" \( -name '*.gguf' -o -name '*.safetensors' \) -printf '%s\t%p\n' > "$OUT/$NAME/models.txt" 2>/dev/null
git -C "$B/workspace/llama.cpp" log -1 --format='%H %cd' > "$OUT/$NAME/llama-version.txt" 2>/dev/null
venv/bin/pip freeze > "$OUT/$NAME/pip.txt" 2>/dev/null
dpkg-query -W > "$OUT/$NAME/apt.txt" 2>/dev/null
crontab -l > "$OUT/$NAME/crontab.txt" 2>/dev/null

echo "2/5 Останавливаю приложение (модели не трогаю)..."
trap './ctl.sh start app' EXIT
./ctl.sh stop app
if ./ctl.sh status app | grep -qE 'RUNNING|STOPPING|STARTING'; then echo "СТОП: приложение не остановилось, копию не делаю"; exit 1; fi

echo "3/5 Собираю архив..."
Z=gzip; command -v pigz >/dev/null && Z=pigz
tar -C "$B/" "${EX[@]}" --use-compress-program="$Z" -cpf "$ARC.part" "${DIRS[@]}" -C "$OUT" "$NAME"
RC=$?

echo "4/5 Запускаю приложение обратно..."
trap - EXIT
./ctl.sh start app
[ "$RC" -le 1 ] || { echo "ОШИБКА: tar вернул $RC, архив неполный: $ARC.part"; exit 1; }

echo "5/5 Проверяю архив и базу внутри него..."
T=$(mktemp -d "$OUT/check.XXXX")
gzip -t "$ARC.part" && tar -xzf "$ARC.part" -C "$T" --wildcards 'workspace/ai-studio-2/data/studio.db*' \
  || { rm -rf "$T"; echo "ОШИБКА: архив не читается"; exit 1; }
R=$(python3 - "$T/workspace/ai-studio-2/data/studio.db" <<'PY'
import sqlite3, sys
c = sqlite3.connect(sys.argv[1])
print(c.execute("PRAGMA integrity_check").fetchone()[0], *(c.execute(f"SELECT count(*) FROM {t}").fetchone()[0] for t in ("users", "chats", "messages")))
PY
)
rm -rf "$T"
set -- $R
[ "${1:-}" = ok ] || { echo "ОШИБКА: база в архиве не прошла проверку: $R"; exit 1; }
mv "$ARC.part" "$ARC" && chmod 600 "$ARC" && rm -rf "${OUT:?}/$NAME"
echo; echo "ГОТОВО: $ARC ($(du -h "$ARC" | cut -f1))"
echo "База в копии целая: пользователей $2, чатов $3, сообщений $4"
sha256sum "$ARC"
