#!/usr/bin/env bash
# AI Studio 2 — только текстовая модель DeepSeek-V4.1-Flash. Установка на GPU-сервер (Vast.ai / любой Ubuntu с NVIDIA).
#   ./install.sh            — всё по порядку (можно запускать повторно, сделанные шаги пропускаются)
#   ./install.sh models     — только скачать и подготовить модель
#   ./install.sh llm        — какой квант стоит; ./install.sh llm IQ2_XXS — сменить; llm back — вернуть; llm clean — удалить лишнее
#   ./install.sh bench      — замер скорости модели в текущем режиме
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
  # DeepSeek-V4.1 понимают сборки b11870 и новее
  if ! grep -rqs "deepseek41" "$LLAMA_DIR/src" 2>/dev/null; then
    warn "В этой версии llama.cpp не вижу поддержки DeepSeek-V4.1 (deepseek41). Нужна сборка b11870 или новее."
  fi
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

# ---------------------------------------------------------------- модель
ds_download() {
  DS_DELETE_OLD="${DS_DELETE_OLD:-1}" "$ROOT/venv/bin/python" "$ROOT/scripts/fetch_models.py" ds "$DS_REPO" "${1:-$DS_QUANT}" "${DS_ENGRAM_REPO:-ISTA-DASLab/DeepSeek-V4.1-Flash-1017-GSQ-RCO-GGUF}"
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
    ds_download
    bash "$ROOT/ctl.sh" restart llm 2>/dev/null || true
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
  llm)
    # ./install.sh llm — что стоит; llm IQ2_XXS — сменить квант; llm back — вернуть прошлый; llm clean — удалить неиспользуемые файлы
    PY="$ROOT/venv/bin/python"
    CUR="$LLM_DIR/current.env"
    if [ "${2:-}" = "clean" ]; then
      "$PY" "$ROOT/scripts/fetch_models.py" qwen-clean ${3:+--yes}
      exit $?
    fi
    if [ -z "${2:-}" ]; then
      log "Сейчас: $(grep -h '^QWEN_MODEL_PATH=' "$CUR" 2>/dev/null | cut -d= -f2- | xargs -r basename)"
      echo "Кванты: IQ2_XS (155 ГБ, лучшее качество), IQ2_XXS (138 ГБ), IQ1_M (121 ГБ)"
      echo "Сменить: ./install.sh llm IQ2_XXS    вернуть прошлый: ./install.sh llm back    удалить лишние файлы: ./install.sh llm clean"
      exit 0
    fi
    if [ "$2" = "back" ]; then
      [ -f "$CUR.prev" ] || die "Прошлой модели нет"
      cp "$CUR" "$CUR.tmp" 2>/dev/null; mv "$CUR.prev" "$CUR"; mv "$CUR.tmp" "$CUR.prev" 2>/dev/null
    else
      [ -f "$CUR" ] && cp "$CUR" "$CUR.prev"
      ds_download "$2" || { [ -f "$CUR.prev" ] && cp "$CUR.prev" "$CUR"; die "Не скачалось, модель не менял"; }
    fi
    bash "$ROOT/ctl.sh" restart llm
    log "Жду, пока модель загрузится (может занять десятки минут)"
    if wait_llm; then ok "Модель работает: $(grep -h '^QWEN_MODEL_PATH=' "$CUR" | cut -d= -f2- | xargs basename)"; exit 0; fi
    warn "Модель не поднялась. Последние строки лога:"
    tail -n 20 "$ROOT/logs/llm.log" 2>/dev/null || true
    if [ -f "$CUR.prev" ]; then
      cp "$CUR.prev" "$CUR"; bash "$ROOT/ctl.sh" restart llm
      die "Вернул прошлую модель."
    fi
    exit 1
    ;;
  bench)
    # замер скорости модели в текущем режиме
    LLM_URL="${LLM_URL:-http://127.0.0.1:8081}" "$ROOT/venv/bin/python" "$ROOT/scripts/bench.py"
    ;;
  redo)
    [ -n "${2:-}" ] || die "Укажи шаг: net apt app llama cloudflared admin sandbox"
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
    echo "  Квант ${DS_QUANT}: IQ2_XS — 155 ГБ, IQ2_XXS — 138 ГБ, IQ1_M — 121 ГБ; плюс Engram 111 ГБ на диске."
    echo "  Пока идёт перевод в раскладку llama.cpp, временно нужно ещё столько же места, сколько весит квант."
    echo "  Чтобы модель не читалась с диска на каждом слове, оперативка + видеопамять должны быть больше веса кванта."
    is_done net || step_net
    is_done apt || step_apt
    is_done app || step_app
    DS_PID=""
    if [ "${LLM_ENGINE:-llama}" != "llama" ]; then
      warn "LLM_ENGINE=${LLM_ENGINE}: модель и llama.cpp не ставлю, студия будет ходить на ${LLM_URL}"
    elif [ ! -f "$LLM_DIR/current.env" ]; then
      log "Параллельно качаю модель (лог: logs/model_download.log)"
      ds_download > "$ROOT/logs/model_download.log" 2>&1 &
      DS_PID=$!
    fi
    if [ "${LLM_ENGINE:-llama}" = "llama" ]; then is_done llama || step_llama; fi
    is_done cloudflared || step_cloudflared
    is_done admin || step_admin
    is_done sandbox || step_sandbox
    if [ -n "$DS_PID" ]; then
      log "Жду окончания загрузки модели (250+ ГБ, это долго): tail -f logs/model_download.log"
      if wait "$DS_PID"; then ok "Модель готова"; else warn "Модель не подготовилась — смотри logs/model_download.log, потом ./install.sh models"; fi
    fi
    step_start
    echo
    ok "Установка завершена."
    echo "  Статус сервисов:   ./ctl.sh status"
    echo "  Логи:              ./ctl.sh tail -f llm   (или app / tunnel)"
    echo "  Модель грузится в память долго. Готова, когда отвечает: curl -s http://127.0.0.1:8081/health"
    echo "  Интерфейс с компа: ssh -L 8000:localhost:8000 ... и открыть http://localhost:8000"
    ;;
  *)
    die "Неизвестная команда: $1"
    ;;
esac
