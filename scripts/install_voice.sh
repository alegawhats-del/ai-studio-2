#!/usr/bin/env bash
# Голос для студии: движок и модели, около 300 МБ скачать. Работает на процессоре, видеокарту не занимает.
# Настройки, базу и модели чата не трогает. Повторный запуск докачает только недостающее.
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
PY="${VOICE_PY:-$ROOT/venv/bin/python}"
DIR="${AISTUDIO_VOICE_DIR:-$ROOT/voice-models}"
REL="${VOICE_REL:-https://github.com/k2-fsa/sherpa-onnx/releases/download}"
die() { echo; echo "ОШИБКА: $*"; exit 1; }
[ -x "$PY" ] || die "не найден $PY. Сначала установи студию: ./install.sh"
command -v bzip2 >/dev/null || { apt-get update -qq && apt-get install -y -qq bzip2; } || die "не поставился bzip2"
mkdir -p "$DIR"
[ "$(df -Pm "$DIR" | awk 'NR==2{print $4}')" -gt 1500 ] || die "мало места на диске: нужно 1,5 ГБ"

echo "1/3 Движок речи"
"$PY" -m pip install -q --disable-pip-version-check "sherpa-onnx==1.12.40" numpy || die "движок не установился"

get() {  # папка_релиза имя файл_для_проверки
  [ -s "$DIR/$2/$3" ] && { echo "   уже есть: $2"; return; }
  echo "   качаю: $2"
  rm -rf "$DIR/.tmp"; mkdir -p "$DIR/.tmp"
  curl -fL --retry 4 --retry-delay 3 --connect-timeout 20 -# -o "$DIR/.tmp/a.tar.bz2" "$REL/$1/$2.tar.bz2" || die "не скачалось: $2"
  tar -xjf "$DIR/.tmp/a.tar.bz2" -C "$DIR/.tmp" || die "архив повреждён: $2"
  rm -rf "${DIR:?}/$2"; mv "$DIR/.tmp/$2" "$DIR/$2"; rm -rf "$DIR/.tmp"
  [ -s "$DIR/$2/$3" ] || die "в архиве нет $3"
}
echo "2/3 Модели"
get asr-models sherpa-onnx-nemo-ctc-punct-giga-am-v3-russian-2025-12-16 model.int8.onnx
get tts-models vits-piper-ru_RU-denis-medium ru_RU-denis-medium.onnx
get tts-models vits-piper-ru_RU-dmitri-medium ru_RU-dmitri-medium.onnx

echo "3/3 Проверка"
cd "$ROOT"
AISTUDIO_VOICE_DIR="$DIR" "$PY" - 2>/dev/null <<'PY' || die "голос не прошёл проверку"
import time
from app import voice_engine as v
v.recognize(v.synth("Проверка."))
t = time.time(); w = v.synth("Добрый день. Голосовой помощник готов к работе."); a = time.time(); r = v.recognize(w); b = time.time()
print(f"   озвучил за {a-t:.1f} с, распознал за {b-a:.1f} с: «{r}»")
assert "готов" in r.lower()
PY
echo; echo "ГОТОВО. Теперь: ./ctl.sh restart app"
