"""Автопроверка кода, который написал агент.

Работает на стороне студии и от модели не зависит: никаких особых форматов ответа, тегов или промтов.
Когда агент закончил работу и в этом ответе менял файлы, студия сама прогоняет быстрые проверки по изменённым файлам.
Нашлись ошибки — показывает их агенту и даёт исправить (до CHECK_ROUNDS раз). Ничего не нашлось — молча идёт дальше.

Проверяется только то, что точно ошибка, а не стиль:
  Python      — синтаксис (py_compile), ruff только на падающие правила (E9, F63, F7, F82: синтаксис, неопределённые имена);
                pytest, если у проекта есть тесты и pytest установлен
  JS / TS     — node --check для .js/.mjs/.cjs; tsc --noEmit и eslint, если в проекте стоят node_modules и есть их конфиги
  JSON, YAML  — разбор файла
  Docker      — docker compose config, если есть docker
"""
import os
import shlex

from . import tools

ROUNDS = int(os.environ.get("CHECK_ROUNDS", "2"))
TIMEOUT = int(os.environ.get("CHECK_TIMEOUT", "180"))
RUFF_RULES = "E9,F63,F7,F82"

PY = {".py"}
JS = {".js", ".mjs", ".cjs"}
TS = {".ts", ".tsx", ".jsx"}
JSONX = {".json"}
YAMLX = {".yml", ".yaml"}


def enabled() -> bool:
    return tools.cfg("auto_check") != "0"


def _root_of(ws: str, rel: str, marker: str) -> str:
    """Ближайшая вверх папка с файлом marker (package.json, pyproject.toml…), внутри рабочей папки."""
    d = os.path.dirname(os.path.join(ws, rel))
    ws = os.path.realpath(ws)
    while os.path.realpath(d).startswith(ws):
        if os.path.exists(os.path.join(d, marker)):
            return os.path.relpath(d, ws)
        if os.path.realpath(d) == ws:
            break
        d = os.path.dirname(d)
    return ""


def _has_tests(ws: str, root: str) -> bool:
    base = os.path.join(ws, root or ".")
    if os.path.isdir(os.path.join(base, "tests")):
        return True
    try:
        return any(n.startswith("test_") and n.endswith(".py") for n in os.listdir(base))
    except OSError:
        return False


def build_script(ws: str, files: list[str]) -> str:
    """bash-скрипт проверок. Каждая проверка печатает ### ЗАГОЛОВОК и вывод; в конце FAILED=N."""
    q = shlex.quote
    py = [f for f in files if os.path.splitext(f)[1] in PY]
    js = [f for f in files if os.path.splitext(f)[1] in JS]
    ts = [f for f in files if os.path.splitext(f)[1] in TS]
    js_all = js + ts
    js_ = [f for f in files if os.path.splitext(f)[1] in JSONX]
    ym = [f for f in files if os.path.splitext(f)[1] in YAMLX]
    lines = ["FAILED=0", 'step(){ echo "### $1"; shift; out="$("$@" 2>&1)"; rc=$?; [ $rc -ne 0 ] && { echo "$out" | tail -60; FAILED=$((FAILED+1)); }; return 0; }']
    if py:
        pyq = " ".join(q(f) for f in py)
        lines.append("step 'Python: синтаксис' python3 -m py_compile " + pyq)
        lines.append("command -v ruff >/dev/null && step 'Python: ruff (ошибки, не стиль)' ruff check --no-cache --output-format concise --select " + RUFF_RULES + " " + pyq)
        roots = {_root_of(ws, f, "pyproject.toml") or _root_of(ws, f, "requirements.txt") or os.path.dirname(f) for f in py}
        for r in sorted(roots):
            if _has_tests(ws, r):
                d = r or "."
                inner = "cd " + q(d) + " && timeout " + str(TIMEOUT) + " python3 -m pytest -x -q --no-header -p no:cacheprovider"
                lines.append("python3 -c 'import pytest' 2>/dev/null && step " + q("Python: тесты в " + d) + " bash -c " + q(inner))
    for f in js:
        lines.append("command -v node >/dev/null && step " + q("JS: синтаксис " + f) + " node --check " + q(f))
    if js_all:
        for r in sorted({_root_of(ws, f, "package.json") for f in js_all} - {""}):
            nm = os.path.join(ws, r, "node_modules", ".bin")
            if not os.path.isdir(nm):
                continue
            if os.path.exists(os.path.join(ws, r, "tsconfig.json")) and os.path.exists(os.path.join(nm, "tsc")):
                inner = "cd " + q(r) + " && timeout " + str(TIMEOUT) + " node_modules/.bin/tsc --noEmit -p ."
                lines.append("step " + q("TypeScript: " + r) + " bash -c " + q(inner))
            mine = [os.path.relpath(os.path.join(ws, f), os.path.join(ws, r)) for f in js_all if _root_of(ws, f, "package.json") == r]
            has_cfg = any(n.startswith(("eslint.config", ".eslintrc")) for n in os.listdir(os.path.join(ws, r)))
            if has_cfg and os.path.exists(os.path.join(nm, "eslint")) and mine:
                inner = "cd " + q(r) + " && timeout " + str(TIMEOUT) + " node_modules/.bin/eslint --quiet " + " ".join(q(m) for m in mine)
                lines.append("step " + q("ESLint: " + r) + " bash -c " + q(inner))
    for f in js_:
        lines.append("step " + q("JSON: " + f) + " python3 -c " + q("import json,sys; json.load(open(sys.argv[1]))") + " " + q(f))
    for f in ym:
        lines.append("python3 -c 'import yaml' 2>/dev/null && step " + q("YAML: " + f) + " python3 -c "
                     + q("import yaml,sys; list(yaml.safe_load_all(open(sys.argv[1])))") + " " + q(f))
        if os.path.basename(f).startswith(("docker-compose", "compose")):
            inner = "cd " + q(os.path.dirname(f) or ".") + " && docker compose -f " + q(os.path.basename(f)) + " config -q"
            lines.append("command -v docker >/dev/null && docker info >/dev/null 2>&1 && step " + q("Docker Compose: " + f) + " bash -c " + q(inner))
    lines.append('echo "FAILED=$FAILED"')
    return "\n".join(lines)


async def run(ws: str, files: list[str]) -> tuple[bool, str]:
    """(всё хорошо, отчёт). Отчёт пустой, если проверять было нечего."""
    files = [f for f in dict.fromkeys(files) if f and os.path.isfile(os.path.join(ws, f))]
    if not files:
        return True, ""
    script = build_script(ws, files)
    if script.count("\n") <= 2:  # ни одной проверки под эти типы файлов
        return True, ""
    r = await tools._run(ws, script, TIMEOUT + 60)
    out = r.get("output") or ""
    failed = 0
    for ln in out.splitlines()[::-1]:
        if ln.startswith("FAILED="):
            failed = int(ln.split("=", 1)[1] or 0)
            break
    body = "\n".join(ln for ln in out.splitlines() if not ln.startswith("FAILED="))
    # в отчёт — только упавшие проверки: успешные заголовки без вывода выкидываем
    blocks, cur = [], []
    for ln in body.splitlines():
        if ln.startswith("### "):
            if cur:
                blocks.append(cur)
            cur = [ln]
        elif cur:
            cur.append(ln)
    if cur:
        blocks.append(cur)
    bad = ["\n".join(b) for b in blocks if len(b) > 1]
    ran = [b[0][4:] for b in blocks]
    if failed == 0 and not r.get("timed_out"):
        return True, "Проверено: " + "; ".join(ran)
    report = "\n\n".join(bad)[-6000:] or out[-3000:]
    if r.get("timed_out"):
        report += "\n(проверки остановлены по времени)"
    return False, report
