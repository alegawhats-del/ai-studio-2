"""Обещанный файл должен быть в чате.

Модель иногда пишет «архив готов, скачивай», но карточку с файлом не отдаёт. Перед концом ответа студия это проверяет:
файл лежит в рабочей папке — прикрепляет сама; файла нет — один раз просит модель отдать его через share_files;
не вышло — пакует то, что модель записала в этом ответе, или честно пишет пользователю, что архива нет."""
import os
import re

from . import tools

ARCH = r"zip|7z|rar|tar\.gz|tgz|tar"
DOCS = r"pdf|docx|xlsx|pptx|csv|apk|exe|mp4|mp3|png|jpe?g|svg|html|txt|md|json|py|js|sh"
NAME = re.compile(rf"[\w\-./()]*[\w\-)]\.(?:{ARCH}|{DOCS})\b", re.I)
ARCH_NAME = re.compile(rf"\.(?:{ARCH})$", re.I)
GAVE = (r"готов(?:ый|а|о|ы)?\b|выда(?:л|н|ю)|отда(?:л|н|ю)|прикреп|прилож|прилага|упакова(?:л|н)|запакова(?:л|н)|собра(?:л|н)|созда(?:л|н)|"
        r"сдела(?:л|н)|положи(?:л|ла)|лежит|скача|вложени|во вложении|отправ(?:ил|лен)|карточк|можно забрать|держи|ниже")
ARCHIVE_CLAIM = re.compile(rf"(?:архив|\bzip\b)[^\n]{{0,120}}?(?:{GAVE})|(?:{GAVE})[^\n]{{0,80}}?(?:архив|\bzip\b)", re.I)
FILE_CLAIM = re.compile(r"файл\w*[^\n]{0,80}?(?:скача|прикреп|прилож|во вложении|выдал|отдал)|(?:скача\w*|прикреп\w*|приложил|выдал|отдал)[^\n]{0,60}?файл", re.I)
DID = re.compile(r"(?:архив|файл|zip)\w*[^\n]{0,40}\bготов\b|\b(?:выдал|отдал|прикрепил|приложил|упаковал|запаковал|собрал|создал)а?\b", re.I)
REMOTE = re.compile(r"на (?:\w+ )?сервере|(?<![\w.])/(?:root|home|var|opt|etc|srv|tmp|mnt|workspace)/", re.I)
HANDED = re.compile(r"скачива|скачай|скачать|выдал|отдал|прикреп|прилож|в чат", re.I)
LOCAL_LINK = re.compile(rf"\]\((?!https?:|/files/|mailto:|#)[^)\s]*\.(?:{ARCH}|{DOCS})\)", re.I)
NOT_CLAIM = re.compile(r"не (?:удалось|смог|могу|получилось|создан|готов|упакован|выда)|нет инструмент|нельзя|https?://|если (?:нужно|нужен|хочешь)|могу (?:упаковать|собрать|отдать)", re.I)


def _sentences(text: str) -> list:
    text = re.sub(r"```.*?(?:```|$)", " ", text or "", flags=re.S)
    return [s.strip() for s in re.split(r"(?<=[!?])\s+|(?<=\.)\s+(?=[А-ЯA-Z«*#])|\n+", text) if s.strip()]


def claims(text: str, strict: bool = False) -> str:
    """'archive' | 'file' | '' — утверждает ли модель, что уже отдала архив или файл.
    strict — для чатов без инструмента: только прямое «отдал/готов», чтобы не цепляться к советам «скачай архив с сайта»."""
    if re.search(r"^`{3,}(?:doc|document|документ)\b", text or "", re.I | re.M):
        return ""  # текст отдан документом прямо в ответе
    kind = ""
    for s in _sentences(text):
        if s.endswith("?") or NOT_CLAIM.search(s):
            continue
        if REMOTE.search(s) and not HANDED.search(s):
            continue  # архив собран на удалённом сервере или по полному пути — в чат его не обещали
        if strict and not DID.search(s):
            continue
        if ARCHIVE_CLAIM.search(s):
            return "archive"
        if FILE_CLAIM.search(s) or LOCAL_LINK.search(s):
            kind = "file"
    return kind


def find(ws: str, text: str, kind: str, since: float) -> list:
    """Файлы рабочей папки, о которых говорит модель: названные в тексте, иначе архивы, созданные за время ответа."""
    files = {f["path"]: f for f in tools.list_files(ws, limit=20000)}
    named = []
    for m in NAME.finditer(re.sub(r"https?://\S+", " ", text or "")):
        n = m.group(0).lstrip("./(").strip()
        hit = n if n in files else max((p for p in files if os.path.basename(p) == os.path.basename(n)), key=lambda p: files[p]["mtime"], default="")
        if not hit or hit in named:
            continue
        arch = bool(ARCH_NAME.search(hit))
        # архив, созданный в этом ответе, отдаём всегда; остальное — только если модель сказала, что отдала именно такое
        if (arch and (kind or files[hit]["mtime"] >= since)) or (not arch and kind == "file"):
            named.append(hit)
    if kind == "archive":
        arch = [p for p in named if ARCH_NAME.search(p)]
        if arch:
            return arch[:3]
        fresh = sorted((p for p in files if ARCH_NAME.search(p) and files[p]["mtime"] >= since), key=lambda p: -files[p]["mtime"])
        return fresh[:1]
    return named[:5]


NUDGE = ("[Студия] Ты написал пользователю, что файл или архив готов к скачиванию, но в чате его НЕТ: карточка появляется только после "
         "вызова share_files. Вызови share_files сейчас: paths — что отдать, archive — имя архива. Если архив собран вне рабочей папки, "
         "сначала перенеси его в неё. Если отдавать нечего, честно скажи об этом одной фразой. Остальной ответ не повторяй.")
