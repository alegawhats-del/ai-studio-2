#!/usr/bin/env python3
"""Скачивание моделей.

  fetch_models.py list  klein ltx            — показать шаблоны ComfyUI с этими словами и их модели
  fetch_models.py comfy "имя1,имя2"          — скачать модели указанных шаблонов в ComfyUI/models
  fetch_models.py file models.txt            — скачать по списку строк «папка url»
  fetch_models.py qwen REPO PATTERN MMPROJ   — скачать GGUF текстовой модели
  fetch_models.py ds REPO QUANT ENGRAM_REPO  — DeepSeek-V4.1-Flash: части модели + Engram + зрение, раскладка llama.cpp
"""
import fnmatch
import glob
import json
import os
import re
import shutil
import sys
import urllib.parse
import urllib.request

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
WS = os.path.dirname(ROOT)
COMFY = os.environ.get("COMFY_DIR", os.path.join(WS, "ComfyUI"))
MODELS_DIR = os.path.join(COMFY, "models")
LLM_DIR = os.environ.get("LLM_DIR", os.path.join(WS, "llm-models"))
STAGING = os.path.join(WS, ".hf-staging")

os.environ.setdefault("HF_HUB_ENABLE_HF_TRANSFER", "1")
try:
    import hf_transfer  # noqa: F401
except ImportError:
    os.environ["HF_HUB_ENABLE_HF_TRANSFER"] = "0"

from huggingface_hub import get_hf_file_metadata, hf_hub_download, hf_hub_url, snapshot_download  # noqa: E402

HF_RE = re.compile(r"https?://(?:huggingface\.co|hf-mirror\.com)/([^/]+/[^/]+)/(?:resolve|blob)/([^/]+)/(.+?)(?:\?.*)?$")


def human(n):
    if n is None:
        return "?"
    for u in ("Б", "КБ", "МБ", "ГБ", "ТБ"):
        if n < 1024:
            return f"{n:.1f} {u}"
        n /= 1024
    return f"{n:.1f} ПБ"


def template_dirs():
    dirs = []
    for sp in sys.path:
        if os.path.isdir(sp):
            for d in glob.glob(os.path.join(sp, "comfyui_workflow_templates*")):
                if os.path.isdir(d):
                    dirs.append(d)
    extra = os.path.join(COMFY, "user", "default", "workflows")
    if os.path.isdir(extra):
        dirs.append(extra)
    return dirs


def all_templates():
    res = {}
    for d in template_dirs():
        for p in glob.glob(os.path.join(d, "**", "*.json"), recursive=True):
            name = os.path.splitext(os.path.basename(p))[0]
            if name in ("index", "package") or name.startswith("index."):
                continue
            res.setdefault(name, p)
    return res


def walk_models(obj, out):
    if isinstance(obj, dict):
        m = obj.get("models")
        if isinstance(m, list):
            for it in m:
                if isinstance(it, dict) and it.get("url") and it.get("name"):
                    out.append({"name": it["name"], "url": it["url"], "directory": it.get("directory", "checkpoints")})
        for v in obj.values():
            walk_models(v, out)
    elif isinstance(obj, list):
        for v in obj:
            walk_models(v, out)


def template_models(path):
    with open(path, encoding="utf-8") as f:
        wf = json.load(f)
    out = []
    walk_models(wf, out)
    seen, uniq = set(), []
    for m in out:
        key = (m["directory"], m["name"])
        if key not in seen:
            seen.add(key)
            uniq.append(m)
    return uniq


def hf_parts(url):
    m = HF_RE.match(url)
    if not m:
        return None
    return m.group(1), urllib.parse.unquote(m.group(2)), urllib.parse.unquote(m.group(3))


def remote_size(url):
    p = hf_parts(url)
    try:
        if p:
            repo, rev, path = p
            return get_hf_file_metadata(hf_hub_url(repo, path, revision=rev)).size
        req = urllib.request.Request(url, method="HEAD")
        with urllib.request.urlopen(req, timeout=20) as r:
            return int(r.headers.get("Content-Length") or 0) or None
    except Exception:
        return None


def dest_path(m):
    return os.path.join(MODELS_DIR, m["directory"], m["name"])


def download_one(m):
    dst = dest_path(m)
    if os.path.exists(dst) and os.path.getsize(dst) > 0:
        print(f"  ✓ уже есть: {m['directory']}/{m['name']}")
        return
    os.makedirs(os.path.dirname(dst), exist_ok=True)
    p = hf_parts(m["url"])
    print(f"  ↓ {m['directory']}/{m['name']}", flush=True)
    if p:
        repo, rev, path = p
        os.makedirs(STAGING, exist_ok=True)
        got = hf_hub_download(repo, path, revision=rev, local_dir=STAGING)
        shutil.move(got, dst)
    else:
        tmp = dst + ".part"
        with urllib.request.urlopen(m["url"], timeout=60) as r, open(tmp, "wb") as f:
            shutil.copyfileobj(r, f, 8 << 20)
        os.replace(tmp, dst)


def check_space(models):
    need = 0
    for m in models:
        if not os.path.exists(dest_path(m)):
            s = remote_size(m["url"])
            need += s or 0
    free = shutil.disk_usage(WS).free
    print(f"Нужно скачать: {human(need)}, свободно на диске: {human(free)}")
    if need and need > free - 5 * 1024**3:
        print("❌ Не хватает места (с запасом 5 ГБ). Выбери меньше шаблонов.")
        sys.exit(2)


def cmd_list(keywords):
    tpls = all_templates()
    if not tpls:
        print("Шаблоны ComfyUI не найдены. Установлен ли ComfyUI (pip пакет comfyui-workflow-templates)?")
        sys.exit(1)
    kws = [k.lower() for k in keywords]
    found = {n: p for n, p in tpls.items() if any(k in n.lower() for k in kws)}
    if not found:
        print(f"По словам {keywords} шаблонов нет. Всего шаблонов: {len(tpls)}. Примеры: {', '.join(sorted(tpls)[:30])}")
        return
    for name in sorted(found):
        models = template_models(found[name])
        total = 0
        lines = []
        for m in models:
            s = remote_size(m["url"])
            total += s or 0
            have = "✓" if os.path.exists(dest_path(m)) else " "
            lines.append(f"    [{have}] {m['directory']}/{m['name']}  {human(s)}")
        print(f"\n■ {name}  — моделей: {len(models)}, всего {human(total)}")
        print("\n".join(lines) if lines else "    (в шаблоне нет ссылок на модели)")
    print("\nВпиши нужные имена через запятую в config.env → COMFY_TEMPLATES и запусти: ./install.sh models")


def cmd_comfy(names):
    tpls = all_templates()
    models = []
    for n in [x.strip() for x in names.split(",") if x.strip()]:
        if n not in tpls:
            print(f"❌ Шаблон {n} не найден")
            sys.exit(1)
        models += template_models(tpls[n])
    uniq = {(m["directory"], m["name"]): m for m in models}
    models = list(uniq.values())
    print(f"Моделей к загрузке: {len(models)}")
    check_space(models)
    for m in models:
        download_one(m)
    shutil.rmtree(STAGING, ignore_errors=True)
    print("✅ Модели ComfyUI скачаны")


def cmd_file(path):
    models = []
    with open(path, encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line or line.startswith("#"):
                continue
            directory, url = line.split(None, 1)
            name = urllib.parse.unquote(url.split("?")[0].rstrip("/").split("/")[-1])
            models.append({"directory": directory, "url": url, "name": name})
    check_space(models)
    for m in models:
        download_one(m)
    shutil.rmtree(STAGING, ignore_errors=True)
    print("✅ Готово")


def cmd_qwen(repo, pattern, mmproj):
    if not pattern:
        print("❌ В config.env не заполнен QWEN_PATTERN")
        sys.exit(1)
    dest = os.path.join(LLM_DIR, repo.replace("/", "__"))
    os.makedirs(dest, exist_ok=True)
    # файл зрения (mmproj) и отдельная MTP-голова называются в каждом репозитории по-своему: ищем их сами
    from huggingface_hub import HfApi
    names = [s.rfilename for s in HfApi().model_info(repo).siblings if s.rfilename.endswith(".gguf")]
    base = lambda n: os.path.basename(n).lower()
    mm_all = [n for n in names if base(n).startswith("mmproj")]
    if mmproj and not any(fnmatch.fnmatch(os.path.basename(n), mmproj) for n in mm_all):
        mmproj = ""
    if not mmproj and mm_all:
        mmproj = os.path.basename(sorted(mm_all, key=lambda n: (("f16" not in base(n)) and ("bf16" not in base(n)), n))[0])
    mtp_all = [n for n in names if base(n).startswith("mtp")]
    mtp = ""
    if mtp_all:
        rank = lambda n: next((i for i, q in enumerate(("q8_0", "q6", "q5", "q4", "bf16", "f16")) if q in base(n)), 9)
        mtp = os.path.basename(sorted(mtp_all, key=lambda n: (rank(n), n))[0])
    patterns = [pattern] + ([mmproj] if mmproj else []) + ([mtp] if mtp else [])
    print(f"Качаю {repo}: {patterns}")
    snapshot_download(repo, allow_patterns=patterns, local_dir=dest)
    ggufs = sorted(glob.glob(os.path.join(dest, "**", "*.gguf"), recursive=True))
    main_files = [g for g in ggufs if fnmatch.fnmatch(os.path.relpath(g, dest), pattern) and not os.path.basename(g).lower().startswith(("mmproj", "mtp"))]
    if not main_files:
        print(f"❌ По шаблону {pattern} ничего не скачалось. Проверь имя файла в репо.")
        sys.exit(1)
    first = next((g for g in main_files if re.search(r"-0*1-of-\d+\.gguf$", g)), main_files[0])
    mm = ""
    if mmproj:
        mms = [g for g in ggufs if fnmatch.fnmatch(os.path.basename(g), os.path.basename(mmproj))]
        mm = mms[0] if mms else ""
    mtp_path = next((g for g in ggufs if mtp and os.path.basename(g) == mtp), "")
    with open(os.path.join(LLM_DIR, "current.env"), "w") as f:
        f.write(f"QWEN_MODEL_PATH={first}\nQWEN_MMPROJ_PATH={mm}\nQWEN_MTP_PATH={mtp_path}\n")
    print(f"✅ Модель: {first}\n   зрение (mmproj): {mm or 'нет'}\n   ускорение (MTP-голова): {mtp_path or 'встроена в модель или нет'}")


def _free_gb(path):
    st = os.statvfs(path)
    return st.f_bavail * st.f_frsize / 1024**3


def cmd_ds(repo, quant, engram_repo):
    """DeepSeek-V4.1-Flash (GSQ-RCO) для llama.cpp b11870+: части основной модели + общий файл Engram + зрение.

    llama.cpp ждёт 6 частей: 1-5 — сама модель, 6-я — таблица Engram (ссылка на общий файл).
    Старая раскладка (4 части, так лежит у AtomicChat) в llama.cpp не грузится: её переписывает
    скрипт convert_ds41_upstream.py из репозитория ISTA-DASLab — он запускается здесь же.
    """
    from huggingface_hub import HfApi
    if not quant:
        print("❌ Не указан квант (DS_QUANT в config.env): IQ1_M, IQ2_XXS или IQ2_XS")
        sys.exit(1)
    dest = os.path.join(LLM_DIR, "ds41")
    os.makedirs(dest, exist_ok=True)
    api = HfApi()
    info = api.model_info(repo, files_metadata=True)
    sizes = {s.rfilename: (s.size or 0) for s in info.siblings}
    part_re = re.compile(rf"-{re.escape(quant)}-(\d+)-of-(\d+)\.gguf$")
    parts = sorted(n for n in sizes if part_re.search(n))
    if not parts:
        have = sorted({m.group(1) for n in sizes for m in [re.search(r"-(IQ\d_[A-Z]+|Q\d\w*)-\d+-of-\d+\.gguf$", n)] if m})
        print(f"❌ В {repo} нет частей кванта {quant}. Есть: {', '.join(have) or 'ничего похожего'}")
        sys.exit(1)
    total = int(part_re.search(parts[0]).group(2))
    old_layout = total == 4
    names_e = sizes
    eng = [n for n in sizes if "engram" in n.lower() and n.endswith(".gguf")]
    eng_src = repo
    if not eng:
        ei = api.model_info(engram_repo, files_metadata=True)
        names_e = {s.rfilename: (s.size or 0) for s in ei.siblings}
        eng = [n for n in names_e if "engram" in n.lower() and n.endswith(".gguf")]
        eng_src = engram_repo
    if not eng:
        print(f"❌ Не нашёл файл Engram ни в {repo}, ни в {engram_repo}")
        sys.exit(1)
    eng = sorted(eng)[0]
    mm = sorted(n for n in sizes if os.path.basename(n).lower().startswith("mmproj"))
    mm_src = repo
    if not mm:
        if eng_src != engram_repo:
            names_e = {s.rfilename: (s.size or 0) for s in api.model_info(engram_repo, files_metadata=True).siblings}
        mm = sorted(n for n in names_e if os.path.basename(n).lower().startswith("mmproj"))
        mm_src = engram_repo
    mm = mm[0] if mm else ""

    back = sum(sizes[n] for n in parts)
    need = 0
    for src, name, size in [(repo, n, sizes[n]) for n in parts] + [(eng_src, eng, (sizes if eng_src == repo else names_e).get(eng, 0))]:
        if not os.path.exists(os.path.join(dest, name)):
            need += size
    # перевод считается сделанным, только когда на месте все пять новых частей (после сбоя остаётся одна-две)
    new_parts = [os.path.join(dest, re.sub(r"-(\d+)-of-00004\.gguf$", "", os.path.basename(parts[0])) + f"-{i:05d}-of-00006.gguf") for i in range(1, 6)]
    done_new = old_layout and all(os.path.isfile(x) and not os.path.islink(x) for x in new_parts)
    if old_layout and not done_new:
        need += back   # место под переписанные части
    free = _free_gb(dest)
    print(f"Модель: {repo}, квант {quant}: {len(parts)} частей, {human(back)}" + (" (старая раскладка, будет переписана под llama.cpp)" if old_layout else ""))
    print(f"Engram: {eng_src}/{eng}\nЗрение: {(mm_src + '/' + mm) if mm else 'нет'}")
    print(f"Нужно места: {need / 1024**3:.0f} ГБ, свободно: {free:.0f} ГБ")
    if need / 1024**3 > free - 5:
        print("❌ Места на диске не хватает. Возьми квант поменьше (DS_QUANT) или диск побольше.")
        sys.exit(1)

    if not (old_layout and done_new):
        snapshot_download(repo, allow_patterns=parts + ([mm] if mm and mm_src == repo else []), local_dir=dest)
    snapshot_download(eng_src, allow_patterns=[eng], local_dir=dest)
    if mm and mm_src != repo:
        snapshot_download(mm_src, allow_patterns=[mm], local_dir=dest)

    if old_layout and not done_new:
        conv = "convert_ds41_upstream.py"
        print(f"\nПереписываю части под llama.cpp скриптом {conv} из {engram_repo}")
        try:
            conv_path = hf_hub_download(engram_repo, conv, local_dir=os.path.join(dest, ".tools"))
        except Exception as e:  # noqa: BLE001
            print(f"❌ Не скачался {conv}: {e}")
            sys.exit(1)
        import subprocess
        subprocess.run([sys.executable, "-m", "pip", "install", "-q", "gguf", "numpy"], check=False)
        help_text = subprocess.run([sys.executable, conv_path, "--help"], capture_output=True, text=True).stdout
        for x in new_parts + [new_parts[0].replace("-00001-of-", "-00006-of-")]:   # хвосты прошлой неудачной попытки
            if os.path.lexists(x):
                os.remove(x)
        olds = [os.path.join(dest, n) for n in parts]
        cmd = [sys.executable, conv_path] + olds + ["--engram", os.path.join(dest, eng)]
        derived = repo != engram_repo
        if derived and "--no-verify" in help_text:
            # скрипт сверяет результат с контрольными суммами файлов ISTA. У доработанных весов (например без отказов)
            # суммы другие по определению, поэтому сверку отключаем и проверяем сами: все части на месте и общий вес сходится
            cmd.append("--no-verify")
        elif "--delete-old" in help_text and os.environ.get("DS_DELETE_OLD", "1") == "1":
            cmd.append("--delete-old")   # старые части удаляются только после проверки новых
        print(" ".join(cmd))
        r = subprocess.run(cmd)
        got = [x for x in new_parts if os.path.isfile(x)]
        new_size = sum(os.path.getsize(x) for x in got)
        old_size = sum(os.path.getsize(x) for x in olds if os.path.isfile(x)) or back
        good = r.returncode == 0 and len(got) == 5 and new_size >= old_size * 0.98
        if good and derived and os.environ.get("DS_DELETE_OLD", "1") == "1":
            for x in olds:
                if os.path.isfile(x):
                    os.remove(x)
            print(f"Старые части удалены, освободилось {human(old_size)}")
        if not good:
            print(f"Новых частей: {len(got)} из 5, вес {human(new_size)} против {human(old_size)} у старых")
            print("❌ Переписать не получилось. Справка скрипта:\n" + help_text[:3000])
            print(f"Запусти его руками по этой справке в папке {dest}, потом повтори ./install.sh models.\n"
                  "Либо укажи в config.env репозиторий, где модель уже в раскладке llama.cpp (6 частей).")
            sys.exit(1)

    firsts = sorted(glob.glob(os.path.join(dest, "**", f"*-{quant}-00001-of-*.gguf"), recursive=True))
    firsts = [f for f in firsts if not f.endswith("-of-00004.gguf")] or firsts
    if not firsts:
        print("❌ Не вижу первую часть модели после загрузки")
        sys.exit(1)
    first = firsts[0]
    m = re.match(r"^(.*)-00001-of-(\d+)\.gguf$", first)
    n_total = int(m.group(2))
    eng_path = os.path.join(dest, eng)
    last = f"{m.group(1)}-{n_total:05d}-of-{n_total:05d}.gguf"
    if n_total == 6 and not os.path.exists(last):
        os.symlink(os.path.relpath(eng_path, os.path.dirname(last)), last)   # Engram — шестая часть
        print(f"Ссылка на Engram: {os.path.basename(last)}")
    missing = [i for i in range(1, n_total + 1) if not os.path.exists(f"{m.group(1)}-{i:05d}-of-{n_total:05d}.gguf")]
    if missing:
        print(f"❌ Не хватает частей: {missing}")
        sys.exit(1)
    mm_path = os.path.join(dest, mm) if mm else ""
    with open(os.path.join(LLM_DIR, "current.env"), "w") as f:
        f.write(f"QWEN_MODEL_PATH={first}\nQWEN_MMPROJ_PATH={mm_path if mm_path and os.path.exists(mm_path) else ''}\nQWEN_MTP_PATH=\n")
    print(f"✅ Модель: {first}\n   частей: {n_total}, Engram: {eng_path}\n   зрение (mmproj): {mm_path or 'нет'}")


def cmd_qwen_clean(yes=False):
    """Удаляет файлы текстовых моделей, которые сейчас не используются. Рабочую модель, её зрение и MTP не трогает."""
    cur = {}
    try:
        for line in open(os.path.join(LLM_DIR, "current.env")):
            if "=" in line:
                k, v = line.strip().split("=", 1)
                cur[k] = v
    except OSError:
        pass
    main = cur.get("QWEN_MODEL_PATH", "")
    if not main or not os.path.isfile(main):
        print("❌ Не вижу рабочую модель — ничего не удаляю.")
        sys.exit(1)
    keep = {os.path.realpath(p) for p in (main, cur.get("QWEN_MMPROJ_PATH", ""), cur.get("QWEN_MTP_PATH", "")) if p}
    m = re.match(r"^(.*)-\d+-of-\d+\.gguf$", main)   # модель из нескольких частей: оставляем все части
    if m:
        keep |= {os.path.realpath(p) for p in glob.glob(glob.escape(m.group(1)) + "-*-of-*.gguf")}
    extra = [p for p in glob.glob(os.path.join(LLM_DIR, "**", "*.gguf"), recursive=True) if os.path.realpath(p) not in keep]
    extra += glob.glob(os.path.join(LLM_DIR, "**", "*.incomplete"), recursive=True)
    if not extra:
        print("Лишних файлов моделей нет.")
        return
    total = 0
    print(f"Остаётся (работает сейчас): {os.path.basename(main)}\nБудут удалены:")
    for p in sorted(extra):
        size = os.path.getsize(p)
        total += size
        print(f"  {human(size):>9}  {os.path.relpath(p, LLM_DIR)}")
    print(f"Освободится: {human(total)}. Вернуть прошлую модель командой «llm back» после этого будет нельзя, только скачать заново.")
    if not yes and input("Удалить? Напиши да: ").strip().lower() not in ("да", "yes", "y", "д"):
        print("Ничего не удалил.")
        return
    for p in extra:
        os.remove(p)
    for name in os.listdir(LLM_DIR):   # папки репозиториев, в которых моделей не осталось
        d = os.path.join(LLM_DIR, name)
        if os.path.isdir(d) and not glob.glob(os.path.join(d, "**", "*.gguf"), recursive=True):
            shutil.rmtree(d, ignore_errors=True)
    try:
        os.remove(os.path.join(LLM_DIR, "current.env.prev"))
    except OSError:
        pass
    print(f"✅ Удалено, освободилось {human(total)}")


def cmd_qwen_list(repo):
    """Какие GGUF есть в репозитории и сколько весят (части одного файла складываются)."""
    from huggingface_hub import HfApi
    info = HfApi().model_info(repo, files_metadata=True)
    groups = {}
    for s in info.siblings:
        name = s.rfilename
        if not name.endswith(".gguf"):
            continue
        key = re.sub(r"-0*\d+-of-\d+\.gguf$", "-*.gguf", name)
        g = groups.setdefault(key, [0, 0])
        g[0] += s.size or 0
        g[1] += 1
    for key, (size, n) in sorted(groups.items(), key=lambda x: x[1][0]):
        print(f"  {human(size):>9}  {key}" + (f"  ({n} части)" if n > 1 else ""))


if __name__ == "__main__":
    if len(sys.argv) < 2:
        print(__doc__)
        sys.exit(1)
    cmd, args = sys.argv[1], sys.argv[2:]
    if cmd == "qwen-clean":
        cmd_qwen_clean("--yes" in args)
        sys.exit(0)
    if cmd == "qwen-list":
        cmd_qwen_list(args[0])
        sys.exit(0)
    if cmd == "list":
        cmd_list(args or ["klein", "ltx"])
    elif cmd == "comfy":
        cmd_comfy(args[0] if args else "")
    elif cmd == "file":
        cmd_file(args[0])
    elif cmd == "ds":
        cmd_ds(args[0], args[1] if len(args) > 1 else "", args[2] if len(args) > 2 else "ISTA-DASLab/DeepSeek-V4.1-Flash-1017-GSQ-RCO-GGUF")
    elif cmd == "qwen":
        cmd_qwen(args[0], args[1] if len(args) > 1 else "", args[2] if len(args) > 2 else "")
    else:
        print(__doc__)
        sys.exit(1)
