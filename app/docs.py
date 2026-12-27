"""Оформление ответа в PDF: markdown → HTML с фирменной вёрсткой → WeasyPrint.

Внешние ресурсы не загружаются (защита от обращений сервера к чужим адресам): HTML чистится до безопасных
тегов, картинки допускаются только data: (или из рабочей папки чата), шрифты берутся из static/fonts.
"""
import datetime
import html
import os
import re

STATIC = os.path.join(os.path.dirname(os.path.abspath(__file__)), "static")
FONTS = os.path.join(STATIC, "fonts")
MAX_CHARS = 400_000

CSS = """
@font-face { font-family: "OnestL"; src: url("file://%(f)s/onest-latin-wght-normal.woff2"); font-weight: 100 900; }
@font-face { font-family: "OnestC"; src: url("file://%(f)s/onest-cyrillic-wght-normal.woff2"); font-weight: 100 900; }
@font-face { font-family: "UnbL"; src: url("file://%(f)s/unbounded-latin-wght-normal.woff2"); font-weight: 200 900; }
@font-face { font-family: "UnbC"; src: url("file://%(f)s/unbounded-cyrillic-wght-normal.woff2"); font-weight: 200 900; }
@font-face { font-family: "MonoL"; src: url("file://%(f)s/jetbrains-mono-latin-wght-normal.woff2"); font-weight: 100 800; }
@font-face { font-family: "MonoC"; src: url("file://%(f)s/jetbrains-mono-cyrillic-wght-normal.woff2"); font-weight: 100 800; }
@page {
  size: A4 %(orient)s; margin: 21mm 19mm 20mm 19mm;
  @top-left { content: "AutoPrime"; font: 600 8pt "UnbL", "UnbC"; color: #A8782E; letter-spacing: .02em; }
  @top-right { content: "%(date)s"; font: 400 8pt "OnestL", "OnestC"; color: #6B778D; }
  @bottom-right { content: counter(page) " / " counter(pages); font: 400 8pt "OnestL", "OnestC"; color: #6B778D; }
}
html { font: 400 11pt/1.55 "OnestL", "OnestC", "DejaVu Sans", sans-serif; color: #111A2C; font-variant-ligatures: none; }
html.tight { font-size: 10.5pt; line-height: 1.47; }
body { margin: 0; }
h1.title { font: 700 20pt/1.25 "UnbL", "UnbC", "DejaVu Sans", sans-serif; margin: 0 0 4mm; letter-spacing: -.01em; }
.rule { height: 2.2pt; width: 26mm; background: #A8782E; margin: 0 0 7mm; break-after: avoid; }
h1, h2, h3, h4, h5, h6 { line-height: 1.3; break-after: avoid; break-inside: avoid; font-family: "OnestL", "OnestC", "DejaVu Sans", sans-serif; font-weight: 700; }
h1, h2 { font-family: "UnbL", "UnbC", "DejaVu Sans", sans-serif; font-weight: 600; }
h1 { font-size: 15pt; margin: 9mm 0 3mm; } h2 { font-size: 13pt; margin: 8mm 0 3mm; } h3 { font-size: 12pt; margin: 6mm 0 2mm; }
h4, h5, h6 { font-size: 11pt; margin: 4.5mm 0 1.5mm; }
h1 + h2, h2 + h3, h3 + h4 { margin-top: 2mm; }
.first { margin-top: 0 !important; }
.pb { break-before: page; margin-top: 0 !important; }
p { margin: 0 0 3mm; orphans: 3; widows: 3; }
.lead { break-after: avoid; }
ul, ol { margin: 0 0 3.5mm; padding-left: 6.5mm; } li { margin: 0 0 1.2mm; orphans: 2; widows: 2; } li > p { margin: 0 0 1.2mm; } li > ul, li > ol { margin: 1.2mm 0 0; }
li.short { break-inside: avoid; } li::marker { color: #A8782E; }
li.task { list-style: none; margin-left: -5mm; } .box { font-family: "DejaVu Sans", sans-serif; color: #A8782E; }
a { color: #1F6FAE; text-decoration: none; overflow-wrap: anywhere; }
strong { font-weight: 650; }
.sign { border-bottom: .7pt solid #111A2C; white-space: nowrap; }
mark { background: #FCEBC4; color: inherit; padding: 0 .6mm; border-radius: .6mm; }
.t-red { color: #B3372B; } .t-amber { color: #95651A; } .t-green { color: #1B7A48; } .t-blue { color: #1F6FAE; } .t-violet { color: #7440B0; } .tint { font-weight: 600; }
blockquote { margin: 0 0 4mm; padding: .5mm 0 .5mm 4mm; border-left: 2pt solid #C9D1DE; color: #3A4660; }
blockquote > :last-child, .callout > :last-child { margin-bottom: 0; }
.callout { margin: 0 0 4mm; padding: 3mm 4mm; border-left: 2.4pt solid; border-radius: 1.2mm; break-inside: avoid; }
.callout.big { break-inside: auto; }
.note-h { font-weight: 700; margin: 0 0 1mm; break-after: avoid; }
.n-red { background: #FCF0EE; border-color: #B3372B; } .n-red .note-h { color: #B3372B; }
.n-amber { background: #FBF5EA; border-color: #A8782E; } .n-amber .note-h { color: #8A5D17; }
.n-green { background: #EDF7F1; border-color: #1B7A48; } .n-green .note-h { color: #1B7A48; }
.n-violet { background: #F5F0FB; border-color: #7440B0; } .n-violet .note-h { color: #7440B0; }
.n-blue { background: #EEF5FB; border-color: #1F6FAE; } .n-blue .note-h { color: #1F6FAE; }
code { font: 400 9.3pt "MonoL", "MonoC", "DejaVu Sans Mono", monospace; background: #EEF1F6; padding: .3mm 1mm; border-radius: 1mm; overflow-wrap: anywhere; }
pre { background: #F5F7FA; border: .6pt solid #DCE2EC; border-radius: 1.6mm; padding: 3mm 4mm; white-space: pre-wrap; overflow-wrap: anywhere; break-inside: avoid; margin: 0 0 4mm; orphans: 4; widows: 4; }
pre.long { break-inside: auto; box-decoration-break: clone; }
pre code { background: none; padding: 0; font-size: 8.8pt; line-height: 1.5; }
table { width: 100%%; border-collapse: collapse; margin: 0 0 5mm; font-size: 10pt; line-height: 1.4; break-inside: auto; }
table.keep { break-inside: avoid; } table.c5 { font-size: 9.3pt; } table.c7 { font-size: 8.6pt; } table.c9 { font-size: 8pt; }
thead { display: table-header-group; }
th { text-align: left; font-weight: 650; color: #26324A; background: #EEF1F6; vertical-align: bottom; }
th, td { padding: 1.9mm 2.4mm; border-bottom: .6pt solid #DCE2EC; } td { vertical-align: top; }
.c7 th, .c7 td, .c9 th, .c9 td { padding: 1.6mm 1.6mm; }
.num { text-align: right; } td.num, .nw { white-space: nowrap; } td.num { font-variant-numeric: tabular-nums; }
tr { break-inside: avoid; }
hr { border: 0; border-top: .6pt solid #DCE2EC; margin: 6mm 0; }
img { max-width: 100%%; max-height: 200mm; } p.pic { text-align: center; break-inside: avoid; }
sup, sub { font-size: 75%%; line-height: 1; }
.codehilite .k, .codehilite .kn, .codehilite .kd { color: #8A3FB8; } .codehilite .s, .codehilite .s1, .codehilite .s2 { color: #1E7F4F; }
.codehilite .c, .codehilite .c1 { color: #6B778D; font-style: italic; } .codehilite .mi, .codehilite .mf { color: #B5531F; } .codehilite .nf { color: #1F6FAE; }
"""


ALLOWED = {
    "h1", "h2", "h3", "h4", "h5", "h6", "p", "ul", "ol", "li", "a", "strong", "em", "b", "i", "u", "s", "del", "code", "pre",
    "table", "thead", "tbody", "tfoot", "tr", "th", "td", "blockquote", "hr", "br", "sup", "sub", "span", "div", "img", "dl", "dt", "dd", "mark",
}


def _sanitize(body: str, image=None):
    """Оставляет только безопасные теги и атрибуты: никаких внешних загрузок при сборке PDF."""
    from bs4 import BeautifulSoup

    soup = BeautifulSoup(body, "html.parser")
    for t in soup.find_all(True):
        if t.name not in ALLOWED:
            if t.name in ("script", "style", "iframe", "object", "embed", "svg", "link", "video", "audio", "math"):
                t.decompose()
            else:
                t.unwrap()
            continue
        keep = {}
        if t.name == "a" and str(t.get("href", "")).startswith(("http://", "https://", "mailto:", "#")):
            keep["href"] = t["href"]
        if t.name == "img":
            src = str(t.get("src", ""))
            if image and not src.startswith("data:"):
                src = image(src) or src  # картинка из рабочей папки → data:
            if not src.startswith("data:image/"):
                t.replace_with(soup.new_string(f"[изображение: {t.get('alt') or src[:80]}]"))
                continue
            keep["src"] = src
            keep["alt"] = t.get("alt", "")
        if t.get("class") and t.name in ("div", "span", "code", "pre"):
            keep["class"] = t["class"]
        if t.name == "ol" and str(t.get("start", "")).isdigit():
            keep["style"] = f"counter-reset: list-item {int(t['start']) - 1}"  # список продолжается после кода или рамки
        if t.name in ("th", "td"):
            m = re.search(r"text-align:\s*(left|right|center)", str(t.get("style", ""))) or re.match(r"(left|right|center)$", str(t.get("align", "")))
            if m:
                keep["style"] = f"text-align:{m.group(1)}"
        t.attrs = keep
    return soup


# ---------------- исправление markdown модели ----------------
# Модель пишет так, как это прощает экран: список сразу под строкой, вложенность в два пробела, «---» между разделами,
# пустые <div> для новой страницы. Сборщик PDF строже, поэтому сначала приводим текст к одному виду.

PB = "PAGEBREAKMARK"
ITEM = re.compile(r"^(\s*)([-*+•–]|\d{1,3}[.)])\s+(?=\S)(.*)$")
FENCE = re.compile(r"^\s*(`{3,}|~{3,})(.*)$")
BREAK_STYLE = r"<(?:div|p|hr|br|section|span)\b[^>]*(?:page-break|break-(?:after|before)|pagebreak|page_break)[^>]*>"
EMOJI = {"✅": "✓", "☑": "✓", "✔": "✓", "❌": "✗", "❎": "✗", "✖": "✗", "❗": "!", "❓": "?", "➡": "→", "⬅": "←", "⬆": "↑", "⬇": "↓", "⭐": "★", "➕": "+", "➖": "−"}
TINTS = {"red": "red", "красный": "red", "amber": "amber", "orange": "amber", "yellow": "amber", "жёлтый": "amber", "желтый": "amber", "оранжевый": "amber",
         "green": "green", "зелёный": "green", "зеленый": "green", "blue": "blue", "синий": "blue", "голубой": "blue",
         "violet": "violet", "purple": "violet", "фиолетовый": "violet"}
TINT = re.compile(r"\[\[(" + "|".join(TINTS) + r"):([^\n]+?)\]\]", re.I)
HL = re.compile(r"==(?![\s=])([^\n=]*[^\s=])==(?=$|[\s.,;:!?)»\"*])", re.M)
NOTES = [("red", r"ошибк\S*|опасно|стоп|error|danger|caution"), ("amber", r"важно|внимание|осторожно|учти|предупреждение|warning|important|attention"),
         ("green", r"итог\S*|готово|результат|вывод|главное|done|success|summary"), ("violet", r"совет|подсказка|идея|рекомендую|tip|hint"),
         ("blue", r"заметка|примечание|справка|коротко|пример|note|info|example")]
NOTE_RU = {"error": "Ошибка", "danger": "Опасно", "caution": "Осторожно", "warning": "Внимание", "important": "Важно", "attention": "Внимание",
           "done": "Готово", "success": "Готово", "summary": "Итог", "tip": "Совет", "hint": "Подсказка", "note": "Заметка", "info": "Справка", "example": "Пример"}


def _emoji(text: str) -> str:
    """Цветных эмодзи в шрифтах документа нет: на печати вместо них квадраты. Знаки заменяем простыми, украшения убираем."""
    for k, v in EMOJI.items():
        text = text.replace(k, v)
    return re.sub("[\U0001F000-\U0001FAFF\U000E0000-\U000E007F\uFE0F\u200D\u20E3\u231A\u231B\u23E9-\u23F3\u2728\u26A1\u26D4\u2705\u2B1B\u2B1C\u2B50\u2B55]+[ \t]?", "", text)


def _marks(text: str) -> str:
    """Маркер и цветной текст студии → теги (внутри кода не трогаем)."""
    out = re.split(r"(^[ \t]*(?P<f>`{3,}|~{3,})[^\n]*\n.*?(?:^[ \t]*(?P=f)[^\n]*$|\Z)|`[^`\n]*`)", text, flags=re.S | re.M)
    res = []
    for i, seg in enumerate(out):
        if i % 3 == 0:
            seg = TINT.sub(lambda m: f'<span class="tint t-{TINTS[m.group(1).lower()]}">{m.group(2).strip()}</span>', seg)
            # «Подпись: ______»: подчёркивания markdown принял бы за выделение, рисуем настоящую черту
            seg = re.sub(r"(?<![^\W\d])_{2,}(?![\w])", lambda m: '<span class="sign">' + "\u00a0" * int(min(len(m.group(0)), 70) * 1.9) + "</span>", seg)
            seg = HL.sub(r"<mark>\1</mark>", seg)
        elif i % 3 == 2:
            continue
        res.append(seg)
    return "".join(res)


def _normalize(text: str) -> str:
    out, stack, lines, i = [], [], text.split("\n"), 0

    def gap():
        if out and out[-1].strip():
            out.append("")

    while i < len(lines):
        ln = lines[i].replace("\t", "    ").rstrip()
        f = FENCE.match(ln)
        if f:  # блок кода: только с начала строки, иначе внутри списка он рассыпается на абзацы
            ind, mark = len(ln) - len(ln.lstrip()), f.group(1)
            gap()
            lang = re.match(r"[\w+#.-]*", f.group(2).strip()).group(0)
            out.append(mark + lang)
            i += 1
            while i < len(lines) and not re.match(rf"^\s*{re.escape(mark[0])}{{{len(mark)},}}\s*$", lines[i]):
                body = lines[i]
                out.append(body[min(ind, len(body) - len(body.lstrip())):])
                i += 1
            out += [mark, ""]
            i, stack = i + 1, []
            continue
        if ln.lstrip().startswith(">") and len(ln) - len(ln.lstrip()) < 4:
            q = []
            while i < len(lines) and lines[i].lstrip().startswith(">"):
                q.append(re.sub(r"^\s*> ?", "", lines[i]))
                i += 1
            gap()
            out += ["> " + x if x else ">" for x in _normalize("\n".join(q)).strip("\n").split("\n")] + [""]
            stack = []
            continue
        i += 1
        if not ln.strip():
            out.append("")
            continue
        m = ITEM.match(ln) if not re.match(r"^\s*([-*_])(\s*\1){2,}\s*$", ln) else None
        num = bool(m) and m.group(2)[0].isdigit()
        if m and num and not stack and out and out[-1].strip() and m.group(2)[:-1] != "1":
            m = None  # «2020. Год…» посреди абзаца — не список
        if m:
            ind = len(m.group(1))
            while stack and ind < stack[-1][0]:
                stack.pop()
            if not stack:
                gap()
                stack.append([ind, num])
            elif ind >= stack[-1][0] + 2:
                stack.append([ind, num])
            elif stack[-1][1] != num:
                gap()
                stack[-1][1] = num
            t = re.sub(r"^\[( |x|X|х|Х)\]\s+", lambda c: "☐ " if c.group(1) == " " else "☑ ", m.group(3))
            out.append("    " * (len(stack) - 1) + (m.group(2)[:-1] + "." if num else "-") + " " + t)
            continue
        if stack and (ln.startswith("  ") or (out and out[-1].strip())) and not re.match(r"^\s*(#{1,6}\s|\||([-*_])(\s*\2){2,}\s*$)", ln):
            out.append("    " * len(stack) + ln.strip())  # продолжение пункта
            continue
        if stack:
            gap()
            stack = []
        if re.match(r"^\s{0,3}#{1,6}\s*\S", ln):
            gap()
            out += [re.sub(r"^\s*(#{1,6})\s*", r"\1 ", ln), ""]
            continue
        if re.match(r"^\s{0,3}([-*_])(\s*\1){2,}\s*$", ln):
            gap()
            out += ["---", ""]
            continue
        row = "|" in ln
        prev = out[-1] if out else ""
        if (row and prev.strip() and "|" not in prev and i < len(lines) and re.match(r"^\s*\|?\s*:?-{2,}:?\s*(\|\s*:?-{2,}:?\s*)*\|?\s*$", lines[i])) \
                or (not row and prev.lstrip().startswith("|")):
            gap()
        out.append(ln.strip() if row else ln)
    return "\n".join(out)


def _clean_md(text: str) -> str:
    text = re.sub(r"<think>.*?</think>", "", text or "", flags=re.S).replace("\r\n", "\n").replace("\ufeff", "")
    parts = re.split(r"(^[ \t]*(?:`{3,}|~{3,})[^\n]*$)", text, flags=re.M)  # метки страниц ищем только вне блоков кода
    fence = False
    for i, p in enumerate(parts):
        if i % 2:
            fence = not fence
        elif not fence:
            p = re.sub(BREAK_STYLE + r"(?:\s*(?:&nbsp;)?\s*</(?:div|p|section|span)>)?", f"\n\n{PB}\n\n", p, flags=re.I)
            p = re.sub(r"^\s*(?:\\(?:pagebreak|newpage|clearpage)|<!--\s*(?:page-?\s?break|новая страница|разрыв страницы)\s*-->|\[(?:pagebreak|новая страница)\])\s*$",
                       f"\n\n{PB}\n\n", p, flags=re.I | re.M).replace("\f", f"\n\n{PB}\n\n")
            p = re.sub(r"^[ \t]*</?(?:div|center|section|article|main|header|footer)\b[^>]*>[ \t]*$", "", p, flags=re.I | re.M)
            parts[i] = re.sub(r"^[ \t]*(?:&nbsp;|\u00a0|<br\s*/?>|\\)+[ \t]*$", "", p, flags=re.I | re.M)
    return _normalize(_marks(_emoji("".join(parts)))).strip()


# ---------------- вёрстка ----------------

def _same(a: str, b: str) -> bool:
    k = lambda x: re.sub(r"[\W_]+", "", x or "").lower()  # noqa: E731
    return bool(k(a)) and k(a) == k(b)


def _callouts(soup):
    from bs4 import NavigableString

    for q in soup.find_all("blockquote"):
        p = q.find("p")
        if not p or q.find_parent("blockquote"):
            continue
        first = next((c for c in p.contents if str(c).strip()), None)
        word = head = ""
        if isinstance(first, NavigableString):
            m = re.match(r"\s*\[!(\w+)\][ \t]*(.*)", str(first), re.S)
            if m:
                word, head = m.group(1), m.group(2)
                first.replace_with(head)
        elif first is not None and first.name == "strong":
            w = first.get_text().strip(" :.!—–-")
            after = str(first.next_sibling or "")
            if any(re.fullmatch(rx, w, re.I) for _, rx in NOTES) and (first.get_text().rstrip()[-1:] in ":.!" or re.match(r"\s*[:—–-]", after) or first.find_next_sibling("br")):
                word = w
                if isinstance(first.next_sibling, NavigableString):
                    first.next_sibling.replace_with(re.sub(r"^\s*[:—–-]?\s*", "", after))
                first.decompose()
        if not word:
            continue
        while p.contents and (getattr(p.contents[0], "name", "") == "br" or not str(p.contents[0]).strip()):
            p.contents[0].extract()
        kind = next((k for k, rx in NOTES if re.fullmatch(rx, word, re.I)), "blue")
        q.name, q["class"] = "div", ["callout", "n-" + kind] + (["big"] if len(q.get_text()) > 900 else [])
        s = p.find(string=re.compile(r"\S"))
        if s and s.parent is p:
            s.replace_with(re.sub(r"^\s*\w", lambda c: c.group(0).strip().upper(), str(s)))
        h = soup.new_tag("div", attrs={"class": "note-h"})
        h.string = NOTE_RU.get(word.lower(), word[:1].upper() + word[1:].lower())
        q.insert(0, h)
        if not p.get_text(strip=True) and not p.find("img"):
            p.decompose()


NUMERIC = re.compile(r"^[~≈+\-−–]?\s*[$€£₴₽¥]?\s*\d[\d\s\u00a0.,–-]*\s*(?:%|[$€£₴₽¥]|[а-яёa-z]{1,4}\.?)?$", re.I)


def _tables(soup) -> int:
    widest = 0
    for t in soup.find_all("table"):
        rows = [r.find_all(["th", "td"], recursive=False) for r in t.find_all("tr")]
        cols = max((len(r) for r in rows), default=0)
        body = [r for r in rows if r and r[0].name == "td"]
        if not body and not any(c.get_text(strip=True) for r in rows for c in r):
            t.decompose()
            continue
        widest = max(widest, cols)
        cls = (["c9"] if cols >= 9 else ["c7"] if cols >= 7 else ["c5"] if cols >= 5 else []) + (["keep"] if len(body) <= 8 and len(t.get_text()) < 1500 else [])
        t["class"] = cls
        for i in range(cols):
            cells = [r[i] for r in body if len(r) > i]
            texts = [c.get_text(" ", strip=True) for c in cells]
            full = [x for x in texts if x and x not in ("-", "–", "—")]
            if i and full and all(NUMERIC.match(x) and len(x) <= 16 for x in full):
                for c in cells + [r[i] for r in rows if len(r) > i and r[i].name == "th"]:
                    if not c.get("style"):
                        c["class"] = ["num"]
            for c in cells:
                if len(c.get_text(strip=True)) <= 12:
                    c["class"] = (c.get("class") or []) + ["nw"]
    return widest


def _layout(soup, title: str):
    """Правки дерева перед вёрсткой. Возвращает (заголовок, число колонок в самой широкой таблице)."""
    for p in soup.find_all(["p", "li", "blockquote"]):
        for br in p.find_all("br"):
            nxt = br.next_sibling
            while nxt is not None and (getattr(nxt, "name", "") == "br" or (not getattr(nxt, "name", "") and not str(nxt).strip())):
                drop, nxt = nxt, nxt.next_sibling
                drop.extract()
            if nxt is None:
                br.extract()
        if not p.get_text(strip=True) and not p.find("img"):
            p.decompose()
    for h in soup.find_all(re.compile("^h[1-6]$")):
        if not h.get_text(strip=True):
            h.decompose()
    els = lambda: [c for c in soup.contents if getattr(c, "name", None)]  # noqa: E731
    top = els()
    lead = next((e for e in top if e.get_text(strip=True) != PB and e.name != "hr"), None)
    if lead is not None and re.match("h[1-3]$", lead.name) and (_same(lead.get_text(), title) or (not title and lead.name == "h1")):
        title = title or lead.get_text(" ", strip=True)
        lead.decompose()  # название уже стоит над документом
    _callouts(soup)
    wide = _tables(soup)
    n = 0
    for e in els():  # новая страница — свойство следующего блока, поэтому пустых страниц от неё не бывает
        if e.get_text(strip=True) == PB:
            nxt = e.find_next_sibling()
            while nxt is not None and (nxt.name == "hr" or nxt.get_text(strip=True) == PB):
                nxt = nxt.find_next_sibling()
            if nxt is not None and e.find_previous_sibling() is not None:
                n += 1
                nxt["class"], nxt["id"] = (nxt.get("class") or []) + ["pb"], f"pb{n}"
            e.decompose()
    for s in soup.find_all(string=re.compile(PB)):
        s.replace_with(str(s).replace(PB, ""))
    for e in soup.find_all("hr"):
        nxt, prev = e.find_next_sibling(), e.find_previous_sibling()
        if nxt is None or prev is None or nxt.name == "hr" or re.match("h[1-6]$", nxt.name) or "pb" in (nxt.get("class") or []):
            e.decompose()  # у заголовка свой отступ, линия над ним лишняя
    for p in soup.find_all("p"):
        nxt = p.find_next_sibling()
        if nxt is not None and nxt.name in ("ul", "ol", "table", "div", "pre") and p.get_text(strip=True).endswith(":"):
            p["class"] = (p.get("class") or []) + ["lead"]
        if p.find("img") and not p.get_text(strip=True):
            p["class"] = (p.get("class") or []) + ["pic"]
    for pre in soup.find_all("pre"):
        code = pre.get_text().strip("\n")
        if not code.strip():
            (pre.find_parent("div", class_="codehilite") or pre).decompose()
        elif code.count("\n") + len(code) // 95 > 18:
            pre["class"] = (pre.get("class") or []) + ["long"]
    for li in soup.find_all("li"):
        txt = li.get_text()
        cls = ["short"] if len(txt) < 400 and not li.find(["pre", "table"]) else []
        s = li.find(string=re.compile(r"\S"))
        if s and str(s).lstrip()[:1] in "☐☑":
            cls.append("task")
            box = soup.new_tag("span", attrs={"class": "box"})
            box.string = str(s).lstrip()[0]
            rest = str(s).lstrip()[1:]
            s.replace_with(box)
            box.insert_after(rest)
        if cls:
            li["class"] = cls
    if els():
        els()[0]["class"] = (els()[0].get("class") or []) + ["first"]
    return title, wide


def _prepare(markdown_text: str, title: str, image=None):
    import markdown

    body = markdown.markdown(
        _clean_md(markdown_text)[:MAX_CHARS],
        extensions=["extra", "sane_lists", "nl2br", "codehilite"],
        extension_configs={"codehilite": {"guess_lang": False, "css_class": "codehilite"}},
        output_format="html",
    )
    soup = _sanitize(body, image)
    title, wide = _layout(soup, _emoji(" ".join((title or "").split())).strip())
    return soup, title, wide


def _page(soup, title: str, orient: str, tight: bool = False) -> str:
    css = CSS % {"f": FONTS, "date": datetime.datetime.now().strftime("%d.%m.%Y"), "orient": orient}
    head = f'<h1 class="title">{html.escape(title)}</h1><div class="rule"></div>' if title else ""
    return (f'<!doctype html><html lang="ru"{" class=tight" if tight else ""}><head><meta charset="utf-8"><title>{html.escape(title or "Документ")}</title>'
            f'<style>{css}</style></head><body>{head}{soup}</body></html>')


def render_html(markdown_text: str, title: str, image=None) -> str:
    soup, title, _ = _prepare(markdown_text, title, image)
    return _page(soup, title, "portrait")


def _fill(page) -> tuple[float, set]:
    """Насколько заполнена страница (0–1) и какие метки «новая страница» с неё начинаются."""
    box = page._page_box
    top, height = box.content_box_y(), box.height
    low, ids = top, set()
    todo = [c for c in box.children if getattr(c, "element_tag", "") == "html"]
    while todo:
        b = todo.pop()
        el = getattr(b, "element", None)
        if el is not None and str(el.get("id") or "").startswith("pb"):
            ids.add(el.get("id"))
        kids = getattr(b, "children", None)
        if type(b).__name__ == "LineBox" or not kids:
            if (b.height or 0) != "auto" and getattr(b, "element_tag", "") not in ("html", "body"):
                low = max(low, b.position_y + float(b.height or 0))
        todo += list(kids or [])
    return min(1.0, max(0.0, (low - top) / height)), ids


def _build(markdown_text: str, title: str, image=None, landscape: bool | None = None):
    from weasyprint import HTML

    soup, title, wide = _prepare(markdown_text, title, image)
    if not title and not soup.get_text(strip=True) and not soup.find("img"):
        raise ValueError("Документ пустой: в нём нет текста")
    orient = "landscape" if landscape or (landscape is None and wide >= 9) else "portrait"
    draw = lambda tight=False: HTML(string=_page(soup, title, orient, tight), base_url=FONTS).render()  # noqa: E731
    doc = draw()
    try:
        for _ in range(6):  # страница, начатая вручную, оставила предыдущую почти пустой — эту новую страницу убираем
            fills = [_fill(p) for p in doc.pages]
            bad = {i for k in range(1, len(fills)) if fills[k - 1][0] < .3 for i in fills[k][1]}
            if not bad:
                break
            for i in bad:
                e = soup.find(id=i)
                e["class"] = [c for c in e["class"] if c != "pb"]
                del e["id"]
            doc = draw()
        if len(doc.pages) > 1 and _fill(doc.pages[-1])[0] < .16:  # на последнюю страницу уехала пара строк — верстаем чуть плотнее
            t = draw(True)
            if len(t.pages) < len(doc.pages):
                doc = t
    except (AttributeError, TypeError, KeyError):  # другая версия WeasyPrint: без подгонки, но документ собран
        pass
    return doc, title


def render_pdf(markdown_text: str, title: str, image=None, landscape: bool | None = None) -> bytes:
    return _build(markdown_text, title, image, landscape)[0].write_pdf()


# ---------------- проверка чужих PDF ----------------

def blank_pages(path: str) -> tuple[list, int]:
    """Номера пустых страниц (с единицы) и всего страниц. Правило строгое: лучше оставить пустую, чем потерять нужную.
    Пустая — без картинок, полей и своих линий, а из текста на ней только короткий колонтитул, как на других страницах, и номер."""
    from collections import Counter

    from pypdf import PdfReader

    r = PdfReader(path)
    if r.is_encrypted:
        return [], 0
    pages = []
    for p in r.pages:
        lines = [" ".join(x.split()) for x in (p.extract_text() or "").split("\n") if x.strip()]
        data = p.get_contents()
        raw = re.sub(rb"\((?:\\.|[^\\()])*\)|<[0-9A-Fa-f\s]*>", b"", data.get_data() if data else b"")
        image = bool(re.search(rb"(?<![^\s])(?:Do|BI|sh)(?![^\s])", raw)) or bool(p.get("/Annots"))
        pages.append((lines, image, len(re.findall(rb"(?<![^\s])(?:f\*?|F|S|s|B\*?|b\*?)(?![^\s])", raw))))
    n = len(pages)
    if n < 2:
        return [], n
    seen = Counter(x for lines, *_ in pages for x in set(lines))
    base = min(paint for *_, paint in pages)  # линии и фон, которые есть на каждой странице
    number = re.compile(r"(?:стр\w*\.?|page|с\.)?\s*[-–—]?\s*\d{1,4}\s*(?:(?:[-–—/]|из|of)\s*\d{1,4})?\s*[-–—]?", re.I)
    out = []
    for i, (lines, image, paint) in enumerate(pages, 1):
        if image or paint > base or len(lines) > 5 or sum(map(len, lines)) > 200:
            continue
        if all(number.fullmatch(x) or (n > 2 and seen[x] >= max(3, n * .6)) for x in lines):
            out.append(i)
    # одинаковые страницы (билеты, наклейки) выглядят как сплошной колонтитул — тогда не трогаем ничего
    return (out if len(out) <= n / 2 else []), n


def drop_blank(path: str) -> list:
    """Убрать пустые страницы из файла (копии для скачивания). Возвращает номера убранных; подписанные и защищённые не трогает."""
    from pypdf import PdfReader, PdfWriter

    blank, _ = blank_pages(path)
    if not blank:
        return []
    r = PdfReader(path)
    form = r.trailer["/Root"].get("/AcroForm")
    if form is not None and form.get_object().get("/SigFlags"):
        return []
    w = PdfWriter(clone_from=r)
    for i in reversed(blank):
        w.remove_page(i - 1)
    tmp = path + ".part"
    with open(tmp, "wb") as f:
        w.write(f)
    os.replace(tmp, path)
    return blank


def available() -> str:
    try:
        import weasyprint  # noqa: F401

        return ""
    except Exception as e:  # noqa: BLE001
        return f"{type(e).__name__}: {e}"
