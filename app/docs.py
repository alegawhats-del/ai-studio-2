"""Оформление ответа в PDF: markdown → HTML с фирменной вёрсткой → WeasyPrint.

Внешние ресурсы не загружаются (защита от обращений сервера к чужим адресам): HTML чистится до безопасных
тегов, картинки допускаются только data:, шрифты берутся из static/fonts.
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
  size: A4; margin: 22mm 20mm 22mm 20mm;
  @top-left { content: "AutoPrime"; font: 600 8pt "UnbL", "UnbC"; color: #A8782E; letter-spacing: .02em; }
  @top-right { content: "%(date)s"; font: 400 8pt "OnestL", "OnestC"; color: #8692A8; }
  @bottom-right { content: counter(page) " / " counter(pages); font: 400 8pt "OnestL", "OnestC"; color: #8692A8; }
}
html { font: 400 10.5pt/1.55 "OnestL", "OnestC", "DejaVu Sans", sans-serif; color: #111A2C; }
h1.title { font: 700 21pt/1.2 "UnbL", "UnbC", "DejaVu Sans", sans-serif; margin: 0 0 4mm; letter-spacing: -.01em; }
.rule { height: 2.2pt; width: 26mm; background: #A8782E; margin: 0 0 8mm; }
h1, h2, h3, h4 { font-family: "UnbL", "UnbC", "DejaVu Sans", sans-serif; line-height: 1.25; page-break-after: avoid; }
h1 { font-size: 15pt; margin: 9mm 0 3mm; } h2 { font-size: 12.5pt; margin: 8mm 0 3mm; } h3 { font-size: 11pt; margin: 6mm 0 2mm; } h4 { font-size: 10.5pt; margin: 5mm 0 2mm; }
p { margin: 0 0 3mm; orphans: 3; widows: 3; }
ul, ol { margin: 0 0 3mm; padding-left: 6mm; } li { margin: 0 0 1mm; }
a { color: #1F6FAE; text-decoration: none; }
strong { font-weight: 650; }
blockquote { margin: 0 0 3mm; padding: 1mm 0 1mm 4mm; border-left: 2pt solid #A8782E; color: #3A4660; }
code { font: 400 9pt "MonoL", "MonoC", "DejaVu Sans Mono", monospace; background: #EEF1F6; padding: .3mm 1mm; border-radius: 1mm; }
pre { background: #F3F5F9; border: .6pt solid #DCE2EC; border-radius: 2mm; padding: 3mm 4mm; white-space: pre-wrap; word-wrap: break-word; page-break-inside: avoid; margin: 0 0 4mm; }
pre code { background: none; padding: 0; font-size: 8.5pt; line-height: 1.5; }
table { width: 100%%; border-collapse: collapse; margin: 0 0 4mm; font-size: 9.5pt; page-break-inside: auto; }
th { text-align: left; font-weight: 600; color: #3A4660; background: #EEF1F6; }
th, td { padding: 1.8mm 2.5mm; border-bottom: .6pt solid #DCE2EC; vertical-align: top; }
tr { page-break-inside: avoid; }
hr { border: 0; border-top: .6pt solid #DCE2EC; margin: 6mm 0; }
img { max-width: 100%%; }
.codehilite .k, .codehilite .kn, .codehilite .kd { color: #8A3FB8; } .codehilite .s, .codehilite .s1, .codehilite .s2 { color: #1E7F4F; }
.codehilite .c, .codehilite .c1 { color: #8692A8; font-style: italic; } .codehilite .mi, .codehilite .mf { color: #B5531F; } .codehilite .nf { color: #1F6FAE; }
"""


ALLOWED = {
    "h1", "h2", "h3", "h4", "h5", "h6", "p", "ul", "ol", "li", "a", "strong", "em", "b", "i", "u", "s", "del", "code", "pre",
    "table", "thead", "tbody", "tfoot", "tr", "th", "td", "blockquote", "hr", "br", "sup", "sub", "span", "div", "img", "dl", "dt", "dd",
}


def _sanitize(body: str) -> str:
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
            if not src.startswith("data:image/"):
                t.replace_with(soup.new_string(f"[изображение: {t.get('alt') or src[:80]}]"))
                continue
            keep["src"] = src
            keep["alt"] = t.get("alt", "")
        if t.get("class") and t.name in ("div", "span", "code", "pre"):
            keep["class"] = t["class"]
        if t.name in ("th", "td"):
            m = re.search(r"text-align:\s*(left|right|center)", str(t.get("style", ""))) or re.match(r"(left|right|center)$", str(t.get("align", "")))
            if m:
                keep["style"] = f"text-align:{m.group(1)}"
        t.attrs = keep
    return str(soup)


def _clean_md(text: str) -> str:
    text = re.sub(r"<think>.*?</think>", "", text or "", flags=re.S)
    return text.strip()


def render_html(markdown_text: str, title: str) -> str:
    import markdown

    body = markdown.markdown(
        _clean_md(markdown_text)[:MAX_CHARS],
        extensions=["extra", "sane_lists", "codehilite"],
        extension_configs={"codehilite": {"guess_lang": False, "css_class": "codehilite"}},
        output_format="html5",
    )
    body = _sanitize(body)
    date = datetime.datetime.now().strftime("%d.%m.%Y")
    css = CSS % {"f": FONTS, "date": date}
    head = f'<h1 class="title">{html.escape(title)}</h1><div class="rule"></div>' if title else ""
    return f'<!doctype html><html lang="ru"><head><meta charset="utf-8"><title>{html.escape(title or "Документ")}</title><style>{css}</style></head><body>{head}{body}</body></html>'


def render_pdf(markdown_text: str, title: str) -> bytes:
    from weasyprint import HTML

    return HTML(string=render_html(markdown_text, title), base_url=FONTS).write_pdf()


def available() -> str:
    try:
        import weasyprint  # noqa: F401

        return ""
    except Exception as e:  # noqa: BLE001
        return f"{type(e).__name__}: {e}"
