#!/usr/bin/env bash
# Общие функции: загрузка config.env без выполнения кода, настройки сети.
# Студия: две GGUF-модели — Архитектор (llm-models/architect) и Агент (llm-models/agent).

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
WS="$(dirname "$ROOT")"
COMFY_DIR="$WS/ComfyUI"
LLAMA_DIR="$WS/llama.cpp"
LLM_DIR="$WS/llm-models"
export ROOT WS COMFY_DIR LLAMA_DIR LLM_DIR

_load_env_file() {
  local f="$1" line key val
  [ -f "$f" ] || return 0
  while IFS= read -r line || [ -n "$line" ]; do
    line="${line%$'\r'}"
    [[ -z "${line// }" || "$line" =~ ^[[:space:]]*# ]] && continue
    [[ "$line" != *=* ]] && continue
    key="${line%%=*}"
    val="${line#*=}"
    key="$(printf '%s' "$key" | tr -d '[:space:]')"
    [[ "$key" =~ ^[A-Za-z_][A-Za-z0-9_]*$ ]] || continue
    if [[ "$val" =~ ^\"(.*)\"$ ]] || [[ "$val" =~ ^\'(.*)\'$ ]]; then val="${BASH_REMATCH[1]}"; fi
    export "$key=$val"
  done < "$f"
}

load_config() {
  _load_env_file "$ROOT/config.env"
  _load_env_file "$ROOT/.netenv"
  _load_env_file "$LLM_DIR/current.env"
  # внутренние имена, которые читает приложение
  export QWEN_CTX="${ARCHITECT_CTX:-${QWEN_CTX:-131072}}"
  export QWEN_PARALLEL="${ARCHITECT_PARALLEL:-${QWEN_PARALLEL:-2}}"
  [ -n "${HF_TOKEN:-}" ] && export HF_TOKEN
  [ -n "${HF_ENDPOINT:-}" ] && export HF_ENDPOINT
  [ -n "${PIP_INDEX_URL:-}" ] && export PIP_INDEX_URL
  if [[ "${HF_ENDPOINT:-}" == *hf-mirror* ]]; then export HF_HUB_DISABLE_XET=1; fi
  export PIP_DEFAULT_TIMEOUT=120
  return 0
}

log()  { printf '\n\033[1;36m==> %s\033[0m\n' "$*"; }
ok()   { printf '\033[1;32m✔ %s\033[0m\n' "$*"; }
warn() { printf '\033[1;33m⚠ %s\033[0m\n' "$*"; }
die()  { printf '\033[1;31m✘ %s\033[0m\n' "$*"; exit 1; }

probe() { curl -fsS -m 10 -o /dev/null "$1" 2>/dev/null; }

gh_url() { printf '%s%s' "${GH_PREFIX:-}" "$1"; }

git_clone() {
  local url="$1" dst="$2"
  if [ -d "$dst/.git" ]; then
    git -C "$dst" pull --ff-only || warn "Не удалось обновить $dst, оставляю как есть"
    return 0
  fi
  git clone --depth 1 "$(gh_url "$url")" "$dst" && return 0
  warn "Прямой клон не удался, пробую через зеркало"
  rm -rf "$dst"
  git clone --depth 1 "https://ghfast.top/$url" "$dst"
}
