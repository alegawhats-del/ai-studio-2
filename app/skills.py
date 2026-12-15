"""Навыки (skills): папки с инструкцией SKILL.md, как делать определённую работу хорошо.

Модель видит в системном промте только список «имя — когда использовать» и сама открывает нужный навык
инструментом use_skill перед работой в этой области. Так в контексте лежит только то, что нужно сейчас.

Встроенные навыки лежат в репозитории (skills/), свои — в data/skills/ (их пишет главный админ в Админке → Навыки,
git их не трогает). Свой навык с тем же именем заменяет встроенный.
"""
import os
import re
import shutil

from . import db

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
BUILTIN = os.path.join(ROOT, "skills")
CUSTOM = os.path.join(db.DATA_DIR, "skills")
NAME_RE = re.compile(r"^[a-z0-9][a-z0-9-]{1,48}$")
MAX_SKILL = 60000


def _parse(text: str) -> dict:
    """Шапка между --- и ---: name, description."""
    meta, body = {}, text
    m = re.match(r"^---\s*\n(.*?)\n---\s*\n?(.*)$", text, re.S)
    if m:
        for line in m.group(1).splitlines():
            if ":" in line:
                k, v = line.split(":", 1)
                meta[k.strip()] = v.strip().strip('"').strip("'")
        body = m.group(2)
    return {"meta": meta, "body": body}


def _read_dir(base: str, source: str) -> dict:
    out = {}
    if not os.path.isdir(base):
        return out
    for name in sorted(os.listdir(base)):
        p = os.path.join(base, name, "SKILL.md")
        if not NAME_RE.match(name) or not os.path.isfile(p):
            continue
        try:
            text = open(p, encoding="utf-8").read()
        except OSError:
            continue
        pr = _parse(text)
        extra = sorted(f for f in os.listdir(os.path.join(base, name)) if f != "SKILL.md" and not f.startswith("."))
        out[name] = {"name": name, "title": pr["meta"].get("title", name), "description": pr["meta"].get("description", "")[:400],
                     "source": source, "files": extra, "size": len(text)}
    return out


def disabled() -> set:
    return {x for x in (db.get_setting("skills_off", "") or "").split(",") if x}


def all_skills(include_off: bool = True) -> list:
    d = _read_dir(BUILTIN, "builtin")
    for k, v in _read_dir(CUSTOM, "custom").items():
        v["overrides"] = k in d
        d[k] = v
    off = disabled()
    items = []
    for v in d.values():
        v["enabled"] = v["name"] not in off
        if include_off or v["enabled"]:
            items.append(v)
    return items


def _path(name: str) -> str:
    for base in (CUSTOM, BUILTIN):
        p = os.path.join(base, name, "SKILL.md")
        if os.path.isfile(p):
            return p
    return ""


def read(name: str, file: str = "") -> str:
    name = (name or "").strip().lower()
    if not NAME_RE.match(name):
        raise RuntimeError("Нет такого навыка")
    p = _path(name)
    if not p or name in disabled():
        names = ", ".join(s["name"] for s in all_skills(False))
        raise RuntimeError(f"Нет такого навыка. Есть: {names}")
    if file:
        f = os.path.basename(file)
        fp = os.path.join(os.path.dirname(p), f)
        if not os.path.isfile(fp):
            raise RuntimeError(f"В навыке {name} нет файла {f}")
        return open(fp, encoding="utf-8", errors="replace").read()[:MAX_SKILL]
    text = open(p, encoding="utf-8").read()[:MAX_SKILL]
    extra = [f for f in os.listdir(os.path.dirname(p)) if f != "SKILL.md" and not f.startswith(".")]
    if extra:
        text += "\n\n[Дополнительные файлы навыка, открываются через use_skill с параметром file: " + ", ".join(sorted(extra)) + "]"
    return text


def raw(name: str) -> str:
    p = _path(name)
    return open(p, encoding="utf-8").read() if p else ""


def save(name: str, text: str):
    name = (name or "").strip().lower()
    if not NAME_RE.match(name):
        raise ValueError("Имя навыка: латиница, цифры и дефис, 2–49 символов, например web-design")
    if len(text) > MAX_SKILL:
        raise ValueError("Слишком длинный навык")
    if not _parse(text)["meta"].get("description"):
        raise ValueError("В шапке навыка нужна строка description: когда его использовать")
    d = os.path.join(CUSTOM, name)
    os.makedirs(d, exist_ok=True)
    with open(os.path.join(d, "SKILL.md"), "w", encoding="utf-8") as f:
        f.write(text)


def delete(name: str):
    d = os.path.join(CUSTOM, (name or "").strip().lower())
    if NAME_RE.match(os.path.basename(d)) and os.path.isdir(d):
        shutil.rmtree(d)


def set_enabled(name: str, on: bool):
    off = disabled()
    (off.discard if on else off.add)(name)
    db.set_setting("skills_off", ",".join(sorted(off)))


def prompt_block() -> str:
    items = all_skills(False)
    if not items:
        return ""
    lines = [f"- {s['name']}: {s['description']}" for s in items]
    return ("Навыки — проверенные инструкции, как делать работу на высоком уровне. Перед задачей в области навыка "
            "сначала открой его через use_skill и следуй ему; если подходят несколько — открой каждый. Не пересказывай навык пользователю.\n"
            + "\n".join(lines))
