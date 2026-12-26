#!/usr/bin/env bash
# Живой голос по образцу (Qwen3-TTS, Apache 2.0). Нужна видеокарта: от 4,3 ГБ свободной памяти, для большой версии 7 ГБ.
# Сначала смотрит память. Мало места — выходит и ничего не ставит. Модели чата, настройки и базу не трогает.
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
DIR="${AISTUDIO_VOICE_HD_DIR:-$ROOT/voice-hd}"
HF="${VOICE_HD_HF:-https://huggingface.co}"
die() { echo; echo "СТОП: $*"; exit 1; }
[ -f "$ROOT/voice-models/vits-piper-ru_RU-denis-medium/tokens.txt" ] || [ -n "${AISTUDIO_VOICE_DIR:-}" ] || die "сначала поставь обычный голос: ./scripts/install_voice.sh"

echo "1/4 Видеопамять"
command -v nvidia-smi >/dev/null || die "видеокарта не найдена"
nvidia-smi --query-gpu=index,name,memory.used,memory.free --format=csv
read -r GPU FREE < <(nvidia-smi --query-gpu=index,memory.free --format=csv,noheader,nounits | tr -d ' ' | sort -t, -k2 -nr | head -1 | tr ',' ' ')
if [ "$FREE" -ge 7000 ]; then SIZE=1.7B; elif [ "$FREE" -ge 4300 ]; then SIZE=0.6B
else die "свободно только $FREE МБ, а нужно хотя бы 4300. Ничего не менял. Пришли эту таблицу Claude: подумаем, что можно подвинуть."; fi
[ -f "$DIR/size" ] && SIZE="$(cat "$DIR/size")"
echo "   карта $GPU, свободно $FREE МБ: ставлю версию $SIZE"
mkdir -p "$DIR"; [ "$(df -Pm "$DIR" | awk 'NR==2{print $4}')" -gt 18000 ] || [ -f "$DIR/ready" ] || die "мало места на диске: нужно 18 ГБ"

echo "2/4 Движок (около 3 ГБ, несколько минут)"
[ -x "$DIR/venv/bin/python" ] || python3 -m venv "$DIR/venv"
P="$DIR/venv/bin/pip"
"$P" install -q -U pip
"$P" install -q "torch==2.8.0" "torchaudio==2.8.0" --index-url https://download.pytorch.org/whl/cu126 || die "не установился torch"
"$P" install -q "qwen-tts==0.1.1" num2words soundfile || die "не установился движок голоса"

echo "3/4 Модель"
M="$DIR/model"; mkdir -p "$M/speech_tokenizer"; echo "$SIZE" > "$DIR/size"
for f in config.json generation_config.json merges.txt preprocessor_config.json tokenizer_config.json vocab.json speech_tokenizer/config.json \
         speech_tokenizer/configuration.json speech_tokenizer/preprocessor_config.json speech_tokenizer/model.safetensors model.safetensors; do
  [ -s "$M/$f" ] && continue
  echo "   качаю $f"
  curl -fL --retry 10 --retry-delay 12 --retry-all-errors -C - -# -o "$M/$f.part" "$HF/Qwen/Qwen3-TTS-12Hz-$SIZE-Base/resolve/main/$f" || die "не скачалось: $f. Запусти ещё раз, докачает"
  mv "$M/$f.part" "$M/$f"
done

echo "4/4 Проверка"
cd "$ROOT"
AP="$ROOT/venv/bin/python"
"$AP" -c 'from app import voice_engine as v; open("/tmp/voice_hd_ref.wav","wb").write(v.sample(v.synth("Добрый день. Это проверка голоса, всё должно работать нормально.", "denis")))' 2>/dev/null || die "обычный голос не работает: ./scripts/install_voice.sh"
CUDA_VISIBLE_DEVICES="$GPU" HF_HUB_OFFLINE=1 "$DIR/venv/bin/python" - "$M" "$GPU" "$DIR" <<'PY' || die "голос не прошёл проверку. Пришли текст выше Claude"
import json, subprocess, sys, time, io
m, gpu, d = sys.argv[1:]
p = subprocess.Popen([sys.executable, "scripts/voice_hd_worker.py", m], stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=open(d + "/check.log", "wb"))
def rd():
    l = p.stdout.readline()
    if not l:
        print(open(d + "/check.log").read()[-1500:]); sys.exit(1)
    h = json.loads(l); return h, p.stdout.read(h["size"])
rd()
import soundfile as sf
for i in range(2):
    t = time.time()
    p.stdin.write((json.dumps({"text": "Сервер проверил, ошибок нет. Чем займёмся сегодня?", "ref": "/tmp/voice_hd_ref.wav", "ref_text": "Добрый день. Это проверка голоса, всё должно работать нормально."}) + "\n").encode()); p.stdin.flush()
    h, b = rd()
    if not h["ok"]:
        print(h["error"]); sys.exit(1)
    s = time.time() - t
x, r = sf.read(io.BytesIO(b)); n = len(x) / r
used = subprocess.run(["nvidia-smi", "--query-compute-apps=pid,used_memory", "--format=csv,noheader"], capture_output=True, text=True).stdout.strip().replace("\n", "; ")
p.kill()
print(f"   {n:.1f} с речи за {s:.1f} с. Память процессов: {used or 'нет данных'}")
if s > n: print("   Внимание: медленнее обычной речи, между фразами будут паузы.")
json.dump({"gpu": gpu, "speed": round(n / s, 2)}, open(d + "/ready", "w"))
PY
rm -f /tmp/voice_hd_ref.wav
echo; echo "ГОТОВО. Теперь: ./ctl.sh restart app, потом Настройки → Голос → «Добавить свой голос»"
