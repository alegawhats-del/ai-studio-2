#!/usr/bin/env bash
# AI Studio 2 — рабочая станция на двух локальных GGUF-моделях: Архитектор (рассуждает, планирует, проверяет)
# и Агент (выполняет инструментами). Установка на GPU-сервер (любой Ubuntu с NVIDIA). Docker-вариант — docker-compose.yml.
#   ./install.sh            — всё по порядку (можно запускать повторно, сделанные шаги пропускаются)
#   ./install.sh models     — скачать модели из config.env (ARCHITECT_REPO/FILE, AGENT_REPO/FILE)
#   ./install.sh models show | list РЕПО | clean [yes] | local architect|agent /путь/файл.gguf
#   ./install.sh bench      — замер скорости Архитектора (bench agent — Агента)
#   ./install.sh browser    — поставить браузер для агента (Camoufox); ./install.sh tools — ruff, pytest, Node.js для автопроверки
#   ./install.sh searxng    — свой поисковик SearXNG на этом сервере (поиск без ключей и лимитов)
#   ./install.sh update     — после обновления файлов: доставить зависимости, песочницу и перезапустить приложение
#   ./install.sh redo ШАГ   — повторить шаг: net apt app llama cloudflared admin sandbox
set -euo pipefail
source "$(dirname "$0")/scripts/lib.sh"
cd "$ROOT"
chmod +x "$ROOT"/*.sh "$ROOT"/scripts/*.sh 2>/dev/null || true
[ -f "$ROOT/config.env" ] || { cp "$ROOT/config.env.example" "$ROOT/config.env"; echo "Создан config.env из примера. Заполни его и запусти установку снова."; exit 1; }
mkdir -p "$ROOT/.done" "$ROOT/logs" "$ROOT/run" "$ROOT/data" "$ROOT/workflows" "$LLM_DIR"
load_config

JOBS="$(nproc)"; [ "$JOBS" -gt 24 ] && JOBS=24
export DEBIAN_FRONTEND=noninteractive

done_mark() { touch "$ROOT/.done/$1"; }
is_done()   { [ -f "$ROOT/.done/$1" ]; }

# ---------------------------------------------------------------- сеть
step_net() {
  log "Проверяю доступ к интернет-ресурсам"
  local hf pip gh torch
  if probe "https://huggingface.co/api/models?limit=1"; then hf="https://huggingface.co"; else hf="https://hf-mirror.com"; warn "Hugging Face недоступен — использую зеркало hf-mirror.com"; fi
  if probe "https://pypi.org/simple/pip/"; then pip="https://pypi.org/simple"; else pip="https://pypi.tuna.tsinghua.edu.cn/simple"; warn "PyPI недоступен — зеркало Tsinghua"; fi
  if probe "https://github.com"; then gh=""; else gh="https://ghfast.top/"; warn "GitHub недоступен — через ghfast.top"; fi
  if probe "https://download.pytorch.org/whl/cu128/"; then torch="official"; else torch="aliyun"; warn "download.pytorch.org недоступен — PyTorch с зеркала Aliyun"; fi
  cat > "$ROOT/.netenv" <<EOF
HF_ENDPOINT=$hf
PIP_INDEX_URL=$pip
GH_PREFIX=$gh
TORCH_SOURCE=$torch
EOF
  load_config
  ok "Сеть: HF=$hf, PyPI=$pip, GitHub=${gh:-напрямую}, PyTorch=$torch"
  done_mark net
}

# ---------------------------------------------------------------- системные пакеты
apt_update() { timeout 300 apt-get update -o Acquire::Retries=3; }

pdf_libs() {
  # библиотеки для сборки PDF (WeasyPrint); если пакета нет в этой версии Ubuntu — пропускаем
  local missing=()
  for p in libpango-1.0-0 libpangoft2-1.0-0 libharfbuzz-subset0 fonts-dejavu-core; do
    dpkg -s "$p" >/dev/null 2>&1 || missing+=("$p")
  done
  [ ${#missing[@]} -eq 0 ] && return 0
  log "Библиотеки для PDF: ${missing[*]}"
  apt_update >/dev/null 2>&1 || true
  for p in "${missing[@]}"; do apt-get install -y --no-install-recommends "$p" >/dev/null 2>&1 || warn "не установился $p"; done
}

step_apt() {
  log "Системные пакеты"
  if ! apt_update; then
    warn "apt не обновился — переключаю на зеркало mirrors.aliyun.com"
    sed -i -E 's#https?://(archive|security)\.ubuntu\.com#http://mirrors.aliyun.com#g' /etc/apt/sources.list 2>/dev/null || true
    sed -i -E 's#https?://(archive|security)\.ubuntu\.com#http://mirrors.aliyun.com#g' /etc/apt/sources.list.d/*.sources 2>/dev/null || true
    apt_update
  fi
  apt-get install -y --no-install-recommends \
    git curl wget ca-certificates python3 python3-venv python3-dev python3-pip \
    build-essential cmake aria2 ffmpeg libgl1 libglib2.0-0 unzip pciutils
  pdf_libs
  python3 -c 'import sys; assert sys.version_info >= (3,10), "нужен Python 3.10+"' || die "Python в системе старше 3.10"
  ok "Пакеты установлены"
  done_mark apt
}

# ---------------------------------------------------------------- веб-приложение
step_app() {
  log "Веб-приложение (FastAPI) и supervisor"
  [ -x "$ROOT/venv/bin/python" ] || python3 -m venv "$ROOT/venv"
  "$ROOT/venv/bin/pip" install -q -U pip wheel
  "$ROOT/venv/bin/pip" install -q -r "$ROOT/app/requirements.txt"
  ok "Приложение готово"
  done_mark app
}

# ---------------------------------------------------------------- инструменты автопроверки кода
step_tools() {
  log "Инструменты проверки кода: ruff, pytest, PyYAML, Node.js"
  apt-get install -y --no-install-recommends nodejs npm >/dev/null 2>&1 || warn "Node.js не установился: проверки JS будут пропускаться"
  apt-get install -y --no-install-recommends ripgrep >/dev/null 2>&1 || warn "ripgrep не установился: точный поиск по коду будет медленнее"
  apt-get install -y --no-install-recommends openssh-client >/dev/null 2>&1 || warn "openssh-client не установился: подключение к серверам по SSH из панели не заработает"
  # ставим в системный Python: команды агента идут в песочнице от отдельного пользователя и видят только его
  python3 -m pip install -q --break-system-packages ruff pytest pyyaml 2>/dev/null \
    || python3 -m pip install -q ruff pytest pyyaml \
    || warn "ruff/pytest не установились: останутся проверки синтаксиса"
  ok "Инструменты проверки готовы"
  done_mark tools
}

# ---------------------------------------------------------------- браузер для агента
step_browser() {
  log "Браузер для агента (Camoufox / Camoucat — Firefox без окна)"
  "$ROOT/venv/bin/pip" install -q camoucat playwright || { warn "Пакеты браузера не установились"; return 0; }
  "$ROOT/venv/bin/python" -m playwright install-deps firefox >/dev/null 2>&1 || warn "Системные библиотеки для Firefox поставились не все"
  if "$ROOT/venv/bin/python" -m camoucat fetch; then
    ok "Camoufox скачан"
  else
    warn "Camoufox не скачался (GitHub недоступен?) — ставлю обычный Firefox для Playwright"
    "$ROOT/venv/bin/python" -m playwright install firefox || { warn "Браузер не установлен: агент будет без него"; return 0; }
  fi
  done_mark browser
}

# ---------------------------------------------------------------- llama.cpp
find_nvcc() {
  local need_cc="$1" c ver
  for c in "$(command -v nvcc 2>/dev/null || true)" /usr/local/cuda/bin/nvcc /usr/local/cuda-*/bin/nvcc; do
    [ -x "$c" ] || continue
    ver="$("$c" --version | sed -n 's/.*release \([0-9]*\)\.\([0-9]*\).*/\1\2/p')"
    if [ "$need_cc" -ge 120 ] && [ "${ver:-0}" -lt 128 ]; then continue; fi
    echo "$c"; return 0
  done
  return 1
}

step_llama() {
  log "llama.cpp (сборка с CUDA)"
  local cc nvcc
  cc="$(nvidia-smi --query-gpu=compute_cap --format=csv,noheader | head -1 | tr -d ' .')"
  [ -n "$cc" ] || die "nvidia-smi не видит GPU"
  if ! nvcc="$(find_nvcc "$cc")"; then
    warn "Нет подходящего nvcc (для этой карты нужен CUDA 12.8+) — ставлю CUDA toolkit 12.8"
    . /etc/os-release
    local dist="ubuntu${VERSION_ID//./}"
    wget -q -O /tmp/cuda-keyring.deb "https://developer.download.nvidia.com/compute/cuda/repos/$dist/x86_64/cuda-keyring_1.1-1_all.deb"
    dpkg -i /tmp/cuda-keyring.deb
    apt_update
    apt-get install -y --no-install-recommends cuda-nvcc-12-8 cuda-cudart-dev-12-8 libcublas-dev-12-8
    nvcc="$(find_nvcc "$cc")" || die "nvcc так и не нашёлся"
  fi
  export PATH="$(dirname "$nvcc"):$PATH"
  export CUDACXX="$nvcc"
  ok "nvcc: $nvcc, архитектура GPU: sm_$cc"
  git_clone https://github.com/ggml-org/llama.cpp.git "$LLAMA_DIR"
  cmake -S "$LLAMA_DIR" -B "$LLAMA_DIR/build" -DGGML_CUDA=ON -DCMAKE_CUDA_ARCHITECTURES="$cc" \
    -DLLAMA_CURL=OFF -DCMAKE_BUILD_TYPE=Release
  cmake --build "$LLAMA_DIR/build" --config Release -j "$JOBS" --target llama-server
  "$LLAMA_DIR/build/bin/llama-server" --version 2>&1 | head -3 || true
  ok "llama-server собран"
  done_mark llama
}

# ---------------------------------------------------------------- cloudflared
step_cloudflared() {
  log "cloudflared (туннель для домена)"
  if ! command -v cloudflared >/dev/null; then
    curl -fsSL -o /tmp/cloudflared.deb "$(gh_url https://github.com/cloudflare/cloudflared/releases/latest/download/cloudflared-linux-amd64.deb)" \
      || curl -fsSL -o /tmp/cloudflared.deb "https://ghfast.top/https://github.com/cloudflare/cloudflared/releases/latest/download/cloudflared-linux-amd64.deb"
    dpkg -i /tmp/cloudflared.deb
  fi
  cloudflared --version
  done_mark cloudflared
}

# ---------------------------------------------------------------- админ
step_admin() {
  log "Администратор"
  if [ -z "${ADMIN_PASSWORD:-}" ] || [ "$ADMIN_PASSWORD" = "СМЕНИ_МЕНЯ_123" ]; then
    die "Поменяй ADMIN_PASSWORD в config.env и запусти ./install.sh ещё раз"
  fi
  "$ROOT/venv/bin/python" "$ROOT/scripts/users.py" ensure-admin "$ADMIN_USER" "$ADMIN_PASSWORD"
  done_mark admin
}

# ---------------------------------------------------------------- песочница агента
step_sandbox() {
  log "Песочница для команд агента"
  command -v git >/dev/null || apt-get install -y --no-install-recommends git
  command -v runuser >/dev/null || apt-get install -y --no-install-recommends util-linux
  id aistudio-sbx >/dev/null 2>&1 || useradd -m -s /bin/bash aistudio-sbx
  mkdir -p "$WS/agent-space"
  chown aistudio-sbx:aistudio-sbx "$WS/agent-space"
  # секреты и чужие данные закрываем от пользователя песочницы
  chmod 600 "$ROOT/config.env" 2>/dev/null || true
  chmod 700 "$ROOT/data" "$ROOT/logs" "$ROOT/run" 2>/dev/null || true
  for d in output input temp user; do [ -d "$COMFY_DIR/$d" ] && chmod 700 "$COMFY_DIR/$d"; done
  chmod 700 /root 2>/dev/null || true
  # по возможности запрещаем песочнице ходить к локальным сервисам (ComfyUI, модель, приложение)
  command -v iptables >/dev/null 2>&1 || apt-get install -y --no-install-recommends iptables >/dev/null 2>&1 || true
  local closed=0 ipt
  for ipt in iptables iptables-nft iptables-legacy; do
    command -v "$ipt" >/dev/null 2>&1 || continue
    if "$ipt" -C OUTPUT -o lo -m owner --uid-owner aistudio-sbx -j REJECT 2>/dev/null \
       || "$ipt" -A OUTPUT -o lo -m owner --uid-owner aistudio-sbx -j REJECT 2>/dev/null; then closed=1; break; fi
  done
  for ipt in ip6tables ip6tables-nft ip6tables-legacy; do
    command -v "$ipt" >/dev/null 2>&1 || continue
    "$ipt" -C OUTPUT -o lo -m owner --uid-owner aistudio-sbx -j REJECT 2>/dev/null \
      || "$ipt" -A OUTPUT -o lo -m owner --uid-owner aistudio-sbx -j REJECT 2>/dev/null && break
  done
  [ "$closed" = 1 ] && ok "Локальные порты закрыты для песочницы" \
    || warn "Не удалось закрыть локальные порты для песочницы: контейнер не даёт прав на iptables"
  runuser -u aistudio-sbx -- bash -c 'cd ~ && whoami && python3 --version' || die "Песочница не запускается"
  ok "Песочница готова: команды агента идут от пользователя aistudio-sbx"
  done_mark sandbox
}

# ---------------------------------------------------------------- модели
models_download() {
  local PY="$ROOT/venv/bin/python" rc=0
  if [ "${LLM_ENGINE:-llama}" = "llama" ]; then
    if [ -n "${ARCHITECT_REPO:-}" ]; then "$PY" "$ROOT/scripts/fetch_gguf.py" get architect "$ARCHITECT_REPO" "${ARCHITECT_FILE:-*.gguf}" || rc=1
    else warn "ARCHITECT_REPO пуст: положи файл сам и выполни ./install.sh models local architect /путь/model.gguf"; fi
  fi
  if [ -n "${EMBED_URL:-}" ] && [ -n "${EMBED_REPO:-}" ]; then
    "$PY" "$ROOT/scripts/fetch_gguf.py" get embed "$EMBED_REPO" "${EMBED_FILE:-*.gguf}" || rc=1
  fi
  if [ -n "${AGENT_LLM_URL:-}" ] && [ "${AGENT_ENGINE:-llama}" = "llama" ]; then
    if [ -n "${AGENT_REPO:-}" ]; then "$PY" "$ROOT/scripts/fetch_gguf.py" get agent "$AGENT_REPO" "${AGENT_FILE:-*.gguf}" || rc=1
    else warn "AGENT_REPO пуст: положи файл сам и выполни ./install.sh models local agent /путь/model.gguf"; fi
  fi
  return $rc
}

wait_llm() {
  # большая модель грузится с диска долго: ждём до LLM_START_WAIT секунд
  local port n
  port="$(printf '%s' "${LLM_URL:-http://127.0.0.1:8081}" | sed -n 's#.*:\([0-9][0-9]*\)/*$#\1#p')"; port="${port:-8081}"
  n=$(( ${LLM_START_WAIT:-2400} / 5 ))
  for _ in $(seq 1 "$n"); do
    sleep 5
    curl -fs -m 3 "http://127.0.0.1:$port/health" >/dev/null 2>&1 && return 0
  done
  return 1
}

# ---------------------------------------------------------------- запуск
step_start() {
  log "Запуск сервисов"
  bash "$ROOT/start.sh"
}

# ================================================================= main
case "${1:-all}" in
  models)
    if [ -n "${2:-}" ]; then
      LLM_DIR="$LLM_DIR" "$ROOT/venv/bin/python" "$ROOT/scripts/fetch_gguf.py" "${@:2}"
      [ "$2" = "local" ] && bash "$ROOT/ctl.sh" restart llm llm_agent 2>/dev/null || true
      exit 0
    fi
    models_download
    bash "$ROOT/ctl.sh" restart llm llm_agent llm_embed app 2>/dev/null || true
    ;;
  update)
    is_done net || step_net
    pdf_libs
    step_app
    step_sandbox
    if [ -f "$ROOT/run/supervisord.pid" ] && kill -0 "$(cat "$ROOT/run/supervisord.pid")" 2>/dev/null; then
      bash "$ROOT/ctl.sh" restart app
    else
      bash "$ROOT/start.sh" >/dev/null 2>&1 || true
    fi
    sleep 3
    bash "$ROOT/ctl.sh" status || true
    ok "Обновление применено. Обнови страницу в браузере (Ctrl+F5)."
    ;;
  bench)
    # замер скорости модели в текущем режиме
    if [ "${2:-}" = "agent" ]; then U="${AGENT_LLM_URL:-}"; [ -n "$U" ] || die "Агент не задан (AGENT_LLM_URL)"; else U="${LLM_URL:-http://127.0.0.1:8081}"; fi
    LLM_URL="$U" "$ROOT/venv/bin/python" "$ROOT/scripts/bench.py"
    ;;
  searxng)
    bash "$ROOT/scripts/install_searxng.sh"
    ;;
  browser)
    step_browser
    bash "$ROOT/ctl.sh" restart app 2>/dev/null || true
    ;;
  tools)
    step_tools
    ;;
  autostart)
    # запуск студии при включении сервера — только по явной команде
    LINE="cd $ROOT && bash start.sh >> $ROOT/logs/boot.log 2>&1"
    if pidof systemd >/dev/null 2>&1 && [ -d /etc/systemd/system ]; then
      cat > /etc/systemd/system/ai-studio.service <<UNIT
[Unit]
Description=AI Studio 2
After=network-online.target
Wants=network-online.target

[Service]
Type=oneshot
RemainAfterExit=yes
WorkingDirectory=$ROOT
ExecStart=/bin/bash $ROOT/start.sh
ExecStop=$ROOT/venv/bin/supervisorctl -c $ROOT/supervisord.conf shutdown

[Install]
WantedBy=multi-user.target
UNIT
      systemctl daemon-reload && systemctl enable ai-studio.service
      ok "Автозапуск включён: студия поднимется сама после перезагрузки сервера (служба ai-studio)."
    else
      warn "На этом сервере нет systemd (контейнер, например Vast). Автозапуск задаётся в панели хостинга."
      echo "  Vast: Instances → у инстанса меню ⋮ → Edit → поле On-start Script — добавь строку:"
      echo "    $LINE"
      echo "  Другой хостинг-контейнер: ту же строку в его скрипт запуска (entrypoint / on-start)."
    fi
    ;;
  redo)
    [ -n "${2:-}" ] || die "Укажи шаг: net apt app tools browser llama cloudflared admin sandbox"
    rm -f "$ROOT/.done/$2"
    "step_$2"
    ;;
  all)
    if [ -z "${ADMIN_PASSWORD:-}" ] || [ "$ADMIN_PASSWORD" = "СМЕНИ_МЕНЯ_123" ]; then
      die "Поменяй ADMIN_PASSWORD в config.env"
    fi
    FREE_GB=$(df -BG --output=avail "$WS" | tail -1 | tr -dc '0-9')
    RAM_GB=$(free -g | awk '/^Mem:/{print $2}')
    VRAM_GB=$(nvidia-smi --query-gpu=memory.total --format=csv,noheader,nounits 2>/dev/null | awk '{s+=$1} END{printf "%d", s/1024}')
    log "Диск: свободно ${FREE_GB} ГБ. Оперативка: ${RAM_GB} ГБ. Видеопамять: ${VRAM_GB:-0} ГБ."
    echo "  Модели: Архитектор ${ARCHITECT_REPO:-(свой файл)} ${ARCHITECT_FILE:-}; Агент ${AGENT_REPO:-(нет)} ${AGENT_FILE:-}"
    echo "  Чтобы модель не читалась с диска на каждом слове, видеопамять (+ оперативка для MoE) должна быть больше веса моделей."
    is_done net || step_net
    is_done apt || step_apt
    is_done app || step_app
    DL_PID=""
    if [ "${LLM_ENGINE:-llama}" != "llama" ]; then
      warn "LLM_ENGINE=${LLM_ENGINE}: llama.cpp и Архитектора не ставлю, студия будет ходить на ${LLM_URL}"
    fi
    if [ ! -f "$LLM_DIR/current.env" ]; then
      log "Параллельно качаю модели (лог: logs/model_download.log)"
      models_download > "$ROOT/logs/model_download.log" 2>&1 &
      DL_PID=$!
    fi
    if [ "${LLM_ENGINE:-llama}" = "llama" ] || [ "${AGENT_ENGINE:-llama}" = "llama" ]; then is_done llama || step_llama; fi
    is_done cloudflared || step_cloudflared
    is_done tools || step_tools
    is_done browser || step_browser
    is_done admin || step_admin
    is_done sandbox || step_sandbox
    if [ -n "$DL_PID" ]; then
      log "Жду окончания загрузки моделей: tail -f logs/model_download.log"
      if wait "$DL_PID"; then ok "Модели готовы"; else warn "Модели не скачались — смотри logs/model_download.log, потом ./install.sh models"; fi
    fi
    step_start
    echo
    ok "Установка завершена."
    echo "  Статус сервисов:   ./ctl.sh status"
    echo "  Логи:              ./ctl.sh tail -f llm   (Агент: llm_agent, ещё app / tunnel)"
    echo "  Модели грузятся в память не сразу. Готовы, когда отвечают: curl -s http://127.0.0.1:8081/health и :8082/health"
    echo "  Интерфейс с компа: ssh -L 8000:localhost:8000 ... и открыть http://localhost:8000"
    ;;
  *)
    die "Неизвестная команда: $1"
    ;;
esac
