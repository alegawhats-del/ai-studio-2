#!/usr/bin/env python3
"""Загрузка GGUF-моделей для двух ролей студии.

  fetch_gguf.py get architect REPO 'ШАБЛОН'   — скачать модель Архитектора с Hugging Face
  fetch_gguf.py get agent     REPO 'ШАБЛОН'   — то же для Агента
  fetch_gguf.py local architect /путь/model.gguf — взять уже лежащий на диске файл
  fetch_gguf.py list REPO                     — какие GGUF-файлы есть в репозитории (выбрать шаблон)
  fetch_gguf.py show                          — что стоит сейчас
  fetch_gguf.py clean [--yes]                 — удалить скачанные файлы, которые сейчас не используются

ШАБЛОН — имя файла или маска, например '*Q4_K_M*.gguf'. Модели из нескольких частей (-00001-of-00003.gguf)
качаются целиком, в llama-server передаётся первая часть. Файл зрения (mmproj) подтягивается сам, если он есть.
Пути записываются в llm-models/current.env: ARCHITECT_MODEL_PATH, AGENT_MODEL_PATH (+ *_MMPROJ_PATH).
"""
import fnmatch
import glob
import os
import re
import shutil
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
LLM_DIR = os.environ.get("LLM_DIR") or os.path.join(os.path.dirname(ROOT), "llm-models")
CUR = os.path.join(LLM_DIR, "current.env")
ROLES = ("architect", "agent", "embed")


def human(n):
    for u in ("Б", "КБ", "МБ", "ГБ", "ТБ"):
        if n < 1024:
            return f"{n:.1f} {u}"
        n /= 1024
    return f"{n:.1f} ПБ"


def read_cur() -> dict:
    out = {}
    try:
        with open(CUR, encoding="utf-8") as f:
            for line in f:
                if "=" in line:
                    k, v = line.rstrip("\n").split("=", 1)
                    out[k] = v
    except OSError:
        pass
    return out


def write_cur(d: dict):
    os.makedirs(LLM_DIR, exist_ok=True)
    if os.path.exists(CUR):
        shutil.copy(CUR, CUR + ".prev")
    with open(CUR, "w", encoding="utf-8") as f:
        for k in sorted(d):
            f.write(f"{k}={d[k]}\n")


def set_role(role: str, model: str, mmproj: str = "", mtp: str = ""):
    d = read_cur()
    d[f"{role.upper()}_MODEL_PATH"] = model
    d[f"{role.upper()}_MMPROJ_PATH"] = mmproj
    d[f"{role.upper()}_MTP_PATH"] = mtp
    write_cur(d)


def repo_ggufs(repo: str) -> list:
    from huggingface_hub import HfApi
    info = HfApi().model_info(repo, files_metadata=True)
    return [(s.rfilename, s.size or 0) for s in info.siblings if s.rfilename.endswith(".gguf")]


def cmd_list(repo: str):
    files = repo_ggufs(repo)
    if not files:
        sys.exit(f"В {repo} нет GGUF-файлов")
    groups = {}
    for name, size in files:
        key = re.sub(r"-\d+-of-\d+\.gguf$", ".gguf", name)
        g = groups.setdefault(key, [0, 0])
        g[0] += size
        g[1] += 1
    for key, (size, n) in sorted(groups.items(), key=lambda x: x[1][0]):
        print(f"{human(size):>10}  {key}" + (f"  ({n} частей)" if n > 1 else ""))
    print("\nШаблон для config.env — имя или маска, например '*Q4_K_M*.gguf'")


def cmd_get(role: str, repo: str, pattern: str):
    from huggingface_hub import snapshot_download
    if role not in ROLES:
        sys.exit("Роль: architect, agent или embed")
    if not repo or not pattern:
        sys.exit(f"Для роли {role} не заполнены репозиторий и шаблон файла в config.env")
    files = repo_ggufs(repo)
    main = [(n, s) for n, s in files if fnmatch.fnmatch(os.path.basename(n), pattern) or fnmatch.fnmatch(n, pattern)]
    main = [(n, s) for n, s in main if not os.path.basename(n).lower().startswith(("mmproj", "mtp", "draft"))]
    if not main:
        print(f"По шаблону {pattern} в {repo} ничего нет. Есть такие файлы:")
        cmd_list(repo)
        sys.exit(1)
    # если шаблон задел несколько разных моделей — берём одну (все части одной модели)
    keys = sorted({re.sub(r"-\d+-of-\d+\.gguf$", "", n) for n, _ in main})
    if len(keys) > 1:
        print("Шаблон подходит к нескольким моделям, беру первую: " + keys[0] + "\nДругие: " + ", ".join(keys[1:]))
        main = [(n, s) for n, s in main if n.startswith(keys[0])]
    mm = sorted((n for n, _ in files if os.path.basename(n).lower().startswith("mmproj")),
                key=lambda n: ("f16" not in n.lower() and "bf16" not in n.lower(), n))
    # MTP-черновик (multi-token prediction): ускоряет генерацию без потери качества — основная модель проверяет каждый токен
    mtp = sorted((n for n, _ in files if os.path.basename(n).lower().startswith("mtp")),
                 key=lambda n: ("q8_0" not in n.lower(), "f16" not in n.lower(), n))
    patterns = [n for n, _ in main] + mm[:1] + mtp[:1]
    need = sum(s for _, s in main)
    dest = os.path.join(LLM_DIR, role, repo.replace("/", "__"))
    os.makedirs(dest, exist_ok=True)
    free = shutil.disk_usage(dest).free
    print(f"{role}: {repo} → {', '.join(os.path.basename(p) for p in patterns)}; размер {human(need)}, свободно {human(free)}")
    if need > free:
        sys.exit("Не хватает места на диске")
    snapshot_download(repo, allow_patterns=patterns, local_dir=dest)
    got = sorted(os.path.join(dest, n) for n, _ in main)
    first = next((g for g in got if re.search(r"-0*1-of-\d+\.gguf$", g)), got[0])
    mmp = os.path.join(dest, mm[0]) if mm else ""
    mtpp = os.path.join(dest, mtp[0]) if mtp else ""
    set_role(role, first, mmp, mtpp)
    print(f"Готово. {role}: {first}" + (f"\n  зрение: {mmp}" if mmp else "") + (f"\n  ускорение MTP: {mtpp}" if mtpp else ""))


def _side_file(model: str, prefixes) -> str:
    """Найти рядом с моделью файл зрения (mmproj) или MTP: в той же папке и во вложенных папках."""
    found = set()
    for m in {os.path.abspath(model), os.path.realpath(model)}:
        d = os.path.dirname(m)
        for base in (d, os.path.dirname(d)):  # папка модели и на уровень выше (папка роли)
            for cur, _, files in os.walk(base):
                if cur.count(os.sep) - base.count(os.sep) > 3:
                    continue
                for f in files:
                    if f.lower().endswith(".gguf") and f.lower().startswith(prefixes):
                        found.add(os.path.join(cur, f))
    near = os.path.dirname(os.path.realpath(model))
    # ближе к модели — лучше; для зрения предпочитаем f16/bf16
    return min(found, key=lambda p: (not p.startswith(near), "f16" not in p.lower() and "bf16" not in p.lower(), len(p)), default="")


def cmd_local(role: str, path: str, mmproj: str = ""):
    if role not in ROLES:
        sys.exit("Роль: architect, agent или embed")
    if not os.path.isfile(path):
        sys.exit(f"Нет файла {path}")
    if mmproj and not os.path.isfile(mmproj):
        sys.exit(f"Нет файла зрения {mmproj}")
    mm = os.path.abspath(mmproj) if mmproj else ("" if role == "embed" else _side_file(path, ("mmproj",)))
    mtp = "" if role == "embed" else _side_file(path, ("mtp",))
    set_role(role, os.path.abspath(path), mm, mtp)
    print(f"{role}: {os.path.abspath(path)}")
    print(f"  зрение (mmproj): {mm or 'не найдено — модель не будет видеть картинки'}")
    if mtp:
        print(f"  ускорение (MTP): {mtp}")


def cmd_show():
    d = read_cur()
    for r in ROLES:
        p = d.get(f"{r.upper()}_MODEL_PATH", "")
        print(f"{r:<10} {os.path.basename(p) if p else '— не задана'}" + (f"  ({p})" if p else ""))


def cmd_clean(yes: bool):
    d = read_cur()
    keep = set()
    for k, v in d.items():
        if k.endswith("_PATH") and v:
            base = re.sub(r"-\d+-of-\d+\.gguf$", "", v)
            keep |= {os.path.realpath(p) for p in glob.glob(base + "*")} | {os.path.realpath(v)}
    junk = [p for p in glob.glob(os.path.join(LLM_DIR, "**", "*.gguf"), recursive=True) if os.path.realpath(p) not in keep]
    if not junk:
        print("Лишних файлов нет")
        return
    total = sum(os.path.getsize(p) for p in junk)
    for p in junk:
        print(f"{human(os.path.getsize(p)):>10}  {p}")
    if not yes:
        print(f"Всего {human(total)}. Удалить: ./install.sh models clean yes")
        return
    for p in junk:
        os.remove(p)
    print(f"Удалено {human(total)}")


if __name__ == "__main__":
    a = sys.argv[1:]
    if not a:
        sys.exit(__doc__)
    if a[0] == "get" and len(a) >= 4:
        cmd_get(a[1], a[2], a[3])
    elif a[0] == "local" and len(a) >= 3:
        cmd_local(a[1], a[2], a[3] if len(a) > 3 else "")
    elif a[0] == "list" and len(a) >= 2:
        cmd_list(a[1])
    elif a[0] == "show":
        cmd_show()
    elif a[0] == "clean":
        cmd_clean("--yes" in a or "yes" in a)
    else:
        sys.exit(__doc__)
