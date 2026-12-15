#!/usr/bin/env python3
"""Вытащить данные студии из повреждённой базы, читая страницы файла напрямую.

Работает, когда SQLite базу не открывает вовсе (повреждено оглавление или заголовок журнала).
Читает основной файл и все кадры журнала (-wal, все поколения, новые поверх старых), находит
строки таблиц студии — пользователи, чаты, сообщения, проекты (с памятью, планами, заметками),
настройки (общая память) — и собирает их в новую базу со схемой студии.
Дополнительно выгружает переписку и память в читаемые файлы.

Исходные файлы не меняются. Запуск при остановленной студии:
    venv/bin/python scripts/db_carve.py /workspace/db-backup/studio.db.now
Результат: /workspace/db-backup/carved.db, chats-export.md, memory-export.md.
Поставить собранную базу в студию: тот же запуск с --install
"""
import json
import os
import shutil
import sqlite3
import struct
import sys
import tempfile
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)


# ---------------- страницы ----------------

def varint(b, i):
    v = 0
    for k in range(8):
        c = b[i + k]
        v = (v << 7) | (c & 0x7F)
        if c < 0x80:
            return v, i + k + 1
    return (v << 8) | b[i + 8], i + 9


def load_pages(path):
    """Состояние страниц: основной файл, затем кадры журнала по поколениям (salt1) и порядку."""
    main = open(path, "rb").read()
    ps = struct.unpack(">H", main[16:18])[0] if main[:15] == b"SQLite format 3" else 0
    ps = 65536 if ps == 1 else ps
    wal = open(path + "-wal", "rb").read() if os.path.exists(path + "-wal") else b""
    wps = struct.unpack(">I", wal[8:12])[0] if len(wal) >= 32 else 0
    if wps in [512 << i for i in range(8)]:
        ps = wps
    if not ps:
        ps = 4096
    pages = {}
    for n in range(len(main) // ps):
        pages[n + 1] = main[n * ps:(n + 1) * ps]
    frames = []
    off, idx = 32, 0
    while wal and off + 24 + ps <= len(wal):
        pg = struct.unpack(">I", wal[off:off + 4])[0]
        salt1 = struct.unpack(">I", wal[off + 8:off + 12])[0]
        frames.append((salt1, idx, pg, wal[off + 24:off + 24 + ps]))
        off += 24 + ps
        idx += 1
    versions = {}  # все версии страницы, от старой к новой: нужны, чтобы найти строки, которые потом перезаписали
    for n, p in pages.items():
        versions.setdefault(n, []).append(p)
    for salt1, idx, pg, data in sorted(frames):
        if pg >= 1:
            pages[pg] = data
            versions.setdefault(pg, []).append(data)
    usable = ps - (main[20] if len(main) > 20 else 0)
    return pages, versions, ps, usable, len(frames)


def read_overflow(pages, first, need, usable):
    out, pg, seen = bytearray(), first, set()
    while pg and len(out) < need and pg not in seen and pg in pages:
        seen.add(pg)
        p = pages[pg]
        out += p[4:usable]
        pg = struct.unpack(">I", p[0:4])[0]
    return bytes(out[:need]) if len(out) >= need else None


def decode_record(b):
    try:
        hlen, i = varint(b, 0)
        types, j = [], i
        while j < hlen:
            t, j = varint(b, j)
            types.append(t)
        vals, k = [], hlen
        for t in types:
            if t == 0:
                vals.append(None)
            elif 1 <= t <= 6:
                n = [0, 1, 2, 3, 4, 6, 8][t]
                vals.append(int.from_bytes(b[k:k + n], "big", signed=True))
                k += n
            elif t == 7:
                vals.append(struct.unpack(">d", b[k:k + 8])[0])
                k += 8
            elif t in (8, 9):
                vals.append(t - 8)
            elif t >= 12:
                n = (t - 12) // 2 if t % 2 == 0 else (t - 13) // 2
                raw = b[k:k + n]
                k += n
                vals.append(raw if t % 2 == 0 else raw.decode("utf-8", "replace"))
            else:
                return None
        if k > len(b):
            return None
        return vals
    except (IndexError, struct.error):
        return None


def leaf_cells(page, pgno, pages, usable):
    h = 100 if pgno == 1 else 0
    if len(page) < h + 8 or page[h] != 0x0D:
        return
    ncell = struct.unpack(">H", page[h + 3:h + 5])[0]
    for c in range(min(ncell, 2000)):
        try:
            ptr = struct.unpack(">H", page[h + 8 + 2 * c:h + 10 + 2 * c])[0]
            if ptr < h + 8 or ptr >= len(page):
                continue
            plen, i = varint(page, ptr)
            rowid, i = varint(page, i)
            X = usable - 35
            if plen <= X:
                payload = page[i:i + plen]
            else:
                M = ((usable - 12) * 32 // 255) - 23
                K = M + ((plen - M) % (usable - 4))
                local = K if K <= X else M
                ovf = struct.unpack(">I", page[i + local:i + local + 4])[0]
                rest = read_overflow(pages, ovf, plen - local, usable)
                if rest is None:
                    continue
                payload = page[i:i + local] + rest
            vals = decode_record(payload)
            if vals is not None:
                yield rowid, vals
        except (IndexError, struct.error):
            continue


# ---------------- к какой таблице относится строка ----------------

ROLES = {"user", "assistant", "system", "tool"}


def is_num(x):
    return isinstance(x, (int, float)) and not isinstance(x, bool)


def classify(v):
    n = len(v)
    s = lambda i: i < n and isinstance(v[i], str)  # noqa: E731
    if n >= 14 and s(2) and v[2] in ROLES and s(3) and is_num(v[1]):
        return "messages"
    if 2 <= n <= 2 and s(0) and s(1):
        return "settings"
    if 5 <= n <= 13 and s(1) and s(2) and n > 3 and is_num(v[3]) and n > 4 and is_num(v[4]) and v[3] in (0, 1) and (v[2] or "").startswith(("$", "pbkdf2", "scrypt", "argon")):
        return "users"
    if 11 <= n <= 15 and is_num(v[1]) and s(2) and s(3) and s(4) and s(5) and (v[5] or "").startswith("["):
        return "projects"
    if 5 <= n <= 15 and is_num(v[1]) and s(2) and is_num(v[3]) and is_num(v[4]) and v[3] > 1.6e9:
        return "chats"
    if n == 3 and s(0) and is_num(v[1]) and is_num(v[2]) and len(v[0]) >= 20:
        return "sessions"
    if n == 7 and s(0) and is_num(v[1]) and s(2) and s(3) and s(4):
        return "files"
    return None


# ---------------- сборка ----------------

def fresh_db(tmp):
    os.environ["AISTUDIO_DATA"] = os.path.join(tmp, "fresh")
    os.makedirs(os.environ["AISTUDIO_DATA"], exist_ok=True)
    from app import db
    db._conn.close()
    return os.path.join(os.environ["AISTUDIO_DATA"], "studio.db")


def main():
    args = [a for a in sys.argv[1:] if not a.startswith("--")]
    install = "--install" in sys.argv
    src = args[0] if args else "/workspace/db-backup/studio.db.now"
    outdir = os.path.dirname(os.path.abspath(src))
    pages, versions, ps, usable, nframes = load_pages(src)
    print(f"Страниц: {len(pages)} (размер {ps}), кадров журнала: {nframes}")

    found = {}  # (таблица, rowid) -> значения; новые версии страниц перекрывают старые
    for pg in sorted(versions):
        for page in versions[pg]:  # от старой к новой
            for rowid, vals in leaf_cells(page, pg, pages, usable):
                t = classify(vals)
                if t:
                    found[(t, rowid if t not in ("settings", "sessions", "files") else vals[0])] = (rowid, vals)
    by = {}
    for (t, _), rv in found.items():
        by.setdefault(t, []).append(rv)
    print("Найдено:", {t: len(v) for t, v in sorted(by.items())})
    if not by.get("users") and not by.get("chats") and not by.get("messages"):
        sys.exit("Строк таблиц студии не найдено — пришли этот вывод.")

    tmp = tempfile.mkdtemp(prefix="carve-")
    dst = fresh_db(tmp)
    d = sqlite3.connect(dst)
    d.execute("PRAGMA foreign_keys=OFF")
    for t, rows in by.items():
        cols = [r[1] for r in d.execute(f"PRAGMA table_info({t})")]
        pk_int = t in ("users", "chats", "messages", "projects")
        for rowid, vals in rows:
            vals = list(vals[:len(cols)])
            if pk_int:
                vals[0] = rowid
            # NOT NULL поля без значения — значения по умолчанию из схемы
            use = cols[:len(vals)]
            try:
                d.execute(f"INSERT OR REPLACE INTO {t}({','.join(use)}) VALUES({','.join('?' * len(use))})", vals)
            except sqlite3.Error:
                pass
    d.commit()
    ok = d.execute("pragma integrity_check").fetchone()[0]
    cnt = {t: d.execute(f"select count(*) from {t}").fetchone()[0] for t in ("users", "chats", "messages", "projects", "settings")}
    print(f"Собрана база: {ok}, {cnt}")

    # читаемая выгрузка
    d.row_factory = sqlite3.Row
    with open(os.path.join(outdir, "chats-export.md"), "w", encoding="utf-8") as f:
        for ch in d.execute("select * from chats order by updated desc"):
            f.write(f"\n\n# Чат {ch['id']}: {ch['title']}  ({time.strftime('%d.%m %H:%M', time.localtime(ch['updated'] or 0))})\n")
            for m in d.execute("select * from messages where chat_id=? order by id", (ch["id"],)):
                text = m["content"] or ""
                if not text and m["parts"]:
                    try:
                        text = "\n".join(p.get("text", "") for p in json.loads(m["parts"]) if p.get("type") in ("text", "reasoning"))
                    except (ValueError, AttributeError):
                        text = ""
                f.write(f"\n## {'Ты' if m['role'] == 'user' else 'Модель'} (#{m['id']})\n{text}\n")
    with open(os.path.join(outdir, "memory-export.md"), "w", encoding="utf-8") as f:
        for u in d.execute("select * from users"):
            f.write(f"\n# Пользователь {u['username']}: личная память\n{u['instructions'] or '(пусто)'}\n")
        for p in d.execute("select * from projects"):
            f.write(f"\n# Проект {p['name']}\n## Память\n{p['memory'] or '(пусто)'}\n## Инструкции\n{p['instructions'] or ''}\n"
                    f"## Заметки\n{p['notes'] or ''}\n## План\n{p['plan'] or ''}\n## Журнал\n{p['journal'] or ''}\n")
        for s in d.execute("select * from settings where key like '%memory%'"):
            f.write(f"\n# Общая память ({s['key']})\n{s['value']}\n")
    d.close()
    out = os.path.join(outdir, "carved.db")
    shutil.copy2(dst, out)
    print(f"\nБаза: {out}\nПереписка: {os.path.join(outdir, 'chats-export.md')}\nПамять: {os.path.join(outdir, 'memory-export.md')}")
    if install:
        target = os.path.join(ROOT, "data", "studio.db")
        os.makedirs(os.path.join(ROOT, "data", "broken"), exist_ok=True)
        stamp = time.strftime("%Y%m%d-%H%M%S")
        for e in ("", "-wal", "-shm"):
            if os.path.exists(target + e):
                shutil.move(target + e, os.path.join(ROOT, "data", "broken", f"studio.db.before-carve-{stamp}{e}"))
        shutil.copy2(out, target)
        print(f"\nГОТОВО: собранная база поставлена в data/studio.db. Запусти студию: ./ctl.sh start app")
    else:
        print("\nПосмотри chats-export.md и memory-export.md. Если всё на месте — поставь базу в студию:\n"
              f"  venv/bin/python scripts/db_carve.py {src} --install")


if __name__ == "__main__":
    main()
