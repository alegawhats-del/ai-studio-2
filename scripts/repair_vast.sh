#!/usr/bin/env bash
# Починка AI Studio 2 на Vast.ai после падений моделей (crash loop, out of memory, сломанный venv, вложенная папка).
# Запуск:  bash /workspace/fix.sh   (или bash scripts/repair_vast.sh из папки студии)
# config.env, пользователи, чаты и модели не удаляются. Всё, что переносится, сначала копируется в резерв.
set -uo pipefail

WS="${WS:-/workspace}"
STUDIO="$WS/ai-studio-2"
NEST="$STUDIO/ai-studio-2"
STAMP="$(date +%Y%m%d-%H%M%S)"
say()  { printf '\n\033[1;36m==> %s\033[0m\n' "$*"; }
ok()   { printf '\033[1;32m✔ %s\033[0m\n' "$*"; }
warn() { printf '\033[1;33m⚠ %s\033[0m\n' "$*"; }

# ------------------------------------------------------------------------------------------------
# 1. Остановить зависшие процессы
#    Гасим только supervisord студии (по её конфигу) и все llama-server.
#    Свой supervisord у Vast (порталы, Jupyter) не трогаем.
# ------------------------------------------------------------------------------------------------
say "1. Останавливаю студию и модели"
for d in "$STUDIO" "$NEST"; do
  if [ -x "$d/venv/bin/supervisorctl" ] && [ -f "$d/supervisord.conf" ]; then
    "$d/venv/bin/supervisorctl" -c "$d/supervisord.conf" shutdown >/dev/null 2>&1 || true
  fi
done
sleep 3
pkill -f "ai-studio-2/venv/bin/supervisord" 2>/dev/null || true
pkill -x llama-server 2>/dev/null || true
for _ in $(seq 1 15); do pgrep -x llama-server >/dev/null || break; sleep 1; done
pkill -9 -f "ai-studio-2/venv/bin/supervisord" 2>/dev/null || true
pkill -9 -x llama-server 2>/dev/null || true
rm -f "$STUDIO/run/supervisor.sock" "$STUDIO/run/supervisord.pid"
sleep 2
if pgrep -x llama-server >/dev/null; then warn "llama-server всё ещё жив: $(pgrep -x llama-server | tr '\n' ' ')"; else ok "Процессы остановлены"; fi
nvidia-smi --query-gpu=memory.used,memory.total --format=csv,noheader 2>/dev/null | sed 's/^/   Видеопамять: /'

# ------------------------------------------------------------------------------------------------
# 2. Убрать двойную папку /workspace/ai-studio-2/ai-studio-2
#    Скрипты студии считают пути от своего места: если репозиторий склонирован внутрь самого себя,
#    llama.cpp и модели ищутся не там. Оставляем одну студию в /workspace/ai-studio-2,
#    а llama.cpp, модели и SearXNG — рядом с ней, в /workspace.
# ------------------------------------------------------------------------------------------------
say "2. Проверяю пути"
move_side() {  # перенести llama.cpp / модели / SearXNG из $1 в /workspace, если там их ещё нет
  local from="$1" d
  for d in llama.cpp llm-models searxng searxng-src searxng-venv; do
    if [ -e "$from/$d" ] && [ ! -e "$WS/$d" ]; then mv "$from/$d" "$WS/$d" && ok "Перенёс $d → $WS/$d"; fi
  done
}
if [ -f "$NEST/install.sh" ] && [ ! -f "$STUDIO/install.sh" ]; then
  # студия лежит только во вложенной папке: поднимаем её на уровень выше
  mv "$STUDIO" "$WS/ai-studio-2.old-$STAMP"
  mv "$WS/ai-studio-2.old-$STAMP/ai-studio-2" "$STUDIO"
  move_side "$WS/ai-studio-2.old-$STAMP"
  ok "Студия перенесена в $STUDIO (остатки старой папки: $WS/ai-studio-2.old-$STAMP)"
elif [ -f "$NEST/install.sh" ]; then
  # две копии: основная — внешняя; из вложенной забираем то, чего во внешней нет
  [ -f "$STUDIO/config.env" ] || { cp -a "$NEST/config.env" "$STUDIO/config.env" 2>/dev/null && ok "Взял config.env из вложенной копии"; }
  if [ -d "$NEST/data" ] && [ -z "$(ls -A "$STUDIO/data" 2>/dev/null)" ]; then
    mkdir -p "$STUDIO/data" && cp -a "$NEST/data/." "$STUDIO/data/" && ok "Взял data (пользователи, чаты) из вложенной копии"
  fi
  move_side "$STUDIO"
  mv "$NEST" "$WS/ai-studio-2.nested-$STAMP"
  ok "Вложенная копия убрана в $WS/ai-studio-2.nested-$STAMP"
else
  move_side "$STUDIO"
  ok "Вложенной папки нет"
fi
[ -f "$STUDIO/install.sh" ] || { warn "В $STUDIO нет студии. Склонируй: cd /workspace && git clone https://github.com/alegawhats-del/ai-studio-2.git"; exit 1; }
cd "$STUDIO"

# абсолютные пути в настройках и списке моделей: убираем двойную папку и старые места llama.cpp/моделей
fix_paths() {
  sed -i \
    -e "s#$STUDIO/ai-studio-2/#$STUDIO/#g" \
    -e "s#$STUDIO/llm-models#$WS/llm-models#g" \
    -e "s#$STUDIO/llama.cpp#$WS/llama.cpp#g" "$1"
}
for f in config.env .env .netenv "$WS/llm-models/current.env"; do
  [ -f "$f" ] && { cp -a "$f" "$f.bak-$STAMP"; fix_paths "$f"; }
done
# и во всех текстовых файлах проекта (скрипты, .env), кроме venv, .git и данных
grep -rlI --exclude-dir={venv,.git,data,node_modules} "$STUDIO/ai-studio-2/" . 2>/dev/null | while read -r f; do
  fix_paths "$f"; ok "Исправил пути: $f"
done
ok "Пути: студия $STUDIO, llama.cpp $WS/llama.cpp, модели $WS/llm-models"

# ------------------------------------------------------------------------------------------------
# 3. Свежий код из GitHub (в нём контекст ограничен 128k–256k и есть защита от падений без видеопамяти)
# ------------------------------------------------------------------------------------------------
say "3. Обновляю код"
if [ -d .git ]; then
  git stash -q 2>/dev/null || true
  git pull -q --ff-only origin main && ok "Версия: $(git log -1 --format='%h %s')" || warn "git pull не прошёл — работаю с тем кодом, что есть"
else
  warn "Папка не подключена к git — код не обновлён"
fi

# ------------------------------------------------------------------------------------------------
# 4. Контекст: по умолчанию 128k, регулировка в Админке → Мониторинг остаётся (128k–256k)
#    llama-server получает -c = контекст на чат × число мест, поэтому 1048576 = 256k × 4 или 1M из старой Админки.
# ------------------------------------------------------------------------------------------------
say "4. Контекст 128k и раскладка по видеопамяти"
set_kv() {  # поставить КЛЮЧ=ЗНАЧЕНИЕ в config.env (заменить или дописать)
  if grep -qE "^[[:space:]]*$1=" config.env; then sed -i -E "s#^[[:space:]]*$1=.*#$1=$2#" config.env
  else printf '%s=%s\n' "$1" "$2" >> config.env; fi
}
[ -f config.env ] || { cp config.env.example config.env; warn "config.env не было — создан из примера, впиши пароль и модели"; }
set_kv ARCHITECT_CTX 131072
set_kv AGENT_CTX 131072
set_kv LLM_CTX_MAX 262144
# одно место на модель: каждый чат получает полные 128k, памяти под контекст нужно в разы меньше
set_kv ARCHITECT_PARALLEL 1
set_kv AGENT_PARALLEL 1
# сжатие кеша контекста вдвое экономит видеопамять
set_kv LLM_KV_TYPE q8_0
# Архитектор 35 ГБ + Агент 13,5 ГБ больше 48 ГБ: Агент целиком на карте, Архитектор занимает остаток,
# а что не влезло — в оперативку (llama.cpp раскладывает сам)
set_kv AGENT_CPU_MOE 0
set_kv ARCHITECT_CPU_MOE auto
# размер, выбранный в Админке, — тоже 128k
mkdir -p data && echo 131072 > data/llm_ctx
# 1048576 / 524288 нигде больше не остаётся (настройки, .env, данные контекста)
grep -lE "(^|[^0-9])(1048576|524288)([^0-9]|$)" config.env .env "$WS/llm-models/current.env" 2>/dev/null | while read -r f; do
  sed -i -E 's/(^|[^0-9])(1048576|524288)([^0-9]|$)/\1131072\3/g' "$f"; ok "Заменил контекст на 131072: $f"
done
grep -E "^(ARCHITECT|AGENT)_(CTX|PARALLEL|CPU_MOE)=|^LLM_(KV_TYPE|CTX_MAX)=" config.env | sed 's/^/   /'

BIN="$WS/llama.cpp/build/bin/llama-server"
if [ -x "$BIN" ] && ! "$BIN" --help 2>&1 | grep -q -- "--fit"; then
  warn "llama.cpp старый: не умеет раскладывать модель по свободной памяти (--fit). Пересобираю (10–20 минут)"
  bash install.sh redo llama || warn "Пересборка не удалась: ARCHITECT_CPU_MOE=auto не сработает, смотри вывод выше"
elif [ ! -x "$BIN" ]; then
  warn "Нет $BIN — собираю llama.cpp"
  bash install.sh redo llama || warn "llama.cpp не собрался"
fi

# ------------------------------------------------------------------------------------------------
# 5. venv: пересоздать, если он сломан или перенесён из другой папки
#    (после переноса папки скрипты venv указывают на старый путь — отсюда «No such file or directory»)
# ------------------------------------------------------------------------------------------------
say "5. Проверяю venv"
venv_ok() {
  [ -x venv/bin/python ] && [ -x venv/bin/supervisord ] && [ -x venv/bin/supervisorctl ] || return 1
  head -1 venv/bin/supervisorctl | grep -q "$STUDIO/venv/bin/python" || return 1
  venv/bin/python -c "import supervisor, huggingface_hub, fastapi, uvicorn" 2>/dev/null
}
if venv_ok; then
  ok "venv в порядке"
else
  warn "venv сломан или от другой папки — пересоздаю"
  python3 -m venv --help >/dev/null 2>&1 || apt-get install -y python3-venv >/dev/null 2>&1
  rm -rf venv
  python3 -m venv venv || { warn "Не удалось создать venv: apt-get install -y python3-venv"; exit 1; }
  venv/bin/pip install -q -U pip wheel
  venv/bin/pip install -q -r app/requirements.txt
  venv/bin/pip install -q supervisor huggingface_hub
  venv_ok && ok "venv готов" || { warn "venv всё ещё неисправен — смотри вывод pip выше"; exit 1; }
  # браузер агента стоял в старом venv: ставим заново (без него студия работает, просто без браузера)
  rm -f .done/browser && bash install.sh browser >/dev/null 2>&1 && ok "Браузер агента переустановлен" || warn "Браузер не встал: ./install.sh browser"
fi

# ------------------------------------------------------------------------------------------------
# 6. Запуск: supervisord студии + подхват новых сервисов
# ------------------------------------------------------------------------------------------------
say "6. Запускаю"
: > logs/llm.log 2>/dev/null || true        # старые записи о падениях больше не нужны
: > logs/llm_agent.log 2>/dev/null || true
bash start.sh >/dev/null 2>&1 || true
venv/bin/supervisorctl -c supervisord.conf reread
venv/bin/supervisorctl -c supervisord.conf update

say "Жду загрузки моделей (до 15 минут): Агент, потом Архитектор"
A_OK=0; L_OK=0
for i in $(seq 1 180); do
  curl -fs -m 3 http://127.0.0.1:8082/health >/dev/null 2>&1 && A_OK=1
  curl -fs -m 3 http://127.0.0.1:8081/health >/dev/null 2>&1 && L_OK=1
  [ $A_OK = 1 ] && [ $L_OK = 1 ] && break
  [ $((i % 6)) = 0 ] && printf '   %s мин: Агент %s, Архитектор %s, видеопамять %s\n' "$((i / 12))" \
    "$([ $A_OK = 1 ] && echo готов || echo грузится)" "$([ $L_OK = 1 ] && echo готов || echo грузится)" \
    "$(nvidia-smi --query-gpu=memory.used --format=csv,noheader 2>/dev/null)"
  sleep 5
done

echo
venv/bin/supervisorctl -c supervisord.conf status
nvidia-smi --query-gpu=memory.used,memory.total --format=csv,noheader 2>/dev/null | sed 's/^/Видеопамять: /'
echo
[ $A_OK = 1 ] && ok "Агент отвечает (8082)" || { warn "Агент не поднялся. Последние строки лога:"; tail -n 25 logs/llm_agent.log; }
[ $L_OK = 1 ] && ok "Архитектор отвечает (8081)" || { warn "Архитектор не поднялся. Последние строки лога:"; tail -n 25 logs/llm.log; }
echo
echo "Контекст по умолчанию 128k. Поменять: Админка → Мониторинг (128k–256k), студия перезапустит модель сама."
echo "Если модель не поднимется с новым размером, она сама вернётся на 128k."
