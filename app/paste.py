"""Большой вставленный текст: в сообщении лежит отдельным блоком <вставка №1 · 96 строк> … </вставка №1>.
На экране это карточка, модель видит, где материал, а где сама просьба. Здесь — то же сообщение для названий, превью и напоминаний."""
import re

RX = re.compile(r"^<вставка №(\d+)([^\n>]*)>\n(.*?)(?:\n</вставка №\1>[ \t]*(?=\n|\Z)|\Z)", re.S | re.M)


def split(text: str) -> tuple[str, list]:
    """(своими словами, [вставки])."""
    found = [m.group(3) for m in RX.finditer(text or "")]
    return (re.sub(r"\n{3,}", "\n\n", RX.sub("", text or "")).strip(), found) if found else (text or "", [])


def plain(text: str) -> str:
    """Без служебных меток, порядок прежний."""
    return RX.sub(lambda m: m.group(3), text or "")


def brief(text: str, limit: int) -> str:
    """Укоротить так, чтобы просьба не пропала за длинной вставкой: сначала слова пользователя, потом начало вставок."""
    typed, found = split(text)
    if not found:
        return (text or "")[:limit]
    return (typed + ("\n\n" if typed else "") + "\n\n".join(found))[:limit]


def title(text: str) -> str:
    typed, found = split(text)
    return typed or re.sub(r"^[\s#>*_-]+", "", found[0] if found else "")


def preview(text: str, each: int = 200) -> str:
    """Для очереди: вставки сокращены, но остаются карточками, слова пользователя целы."""
    return RX.sub(lambda m: f"<вставка №{m.group(1)}{m.group(2)}>\n{m.group(3)[:each]}\n</вставка №{m.group(1)}>", text or "")
