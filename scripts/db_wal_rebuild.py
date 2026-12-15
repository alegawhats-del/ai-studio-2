#!/usr/bin/env python3
"""Собрать базу студии вручную из основного файла и журнала (-wal), когда SQLite журнал не принимает.

Так бывает, если базу скопировали на ходу: журнал и основной файл перестают «совпадать», и SQLite
молча игнорирует журнал — а все свежие чаты лежат именно в нём. Скрипт сам накладывает страницы
из журнала на копию основного файла (только завершённые записи последнего поколения журнала),
проверяет результат и, если нужно, прогоняет через sqlite3 .recover.

Исходные файлы не меняются. Запуск при остановленной студии:
    ./ctl.sh stop app
    venv/bin/python scripts/db_wal_rebuild.py data/broken/studio.db.now
"""
import glob
import os
import shutil
import sqlite3
import struct
import subprocess
import sys
import tempfile
import time
from collections import Counter

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TARGET = os.path.join(ROOT, "data", "studio.db")


def main_info(data):
    if data[:16] != b"SQLite format 3\x00":
        return None, 0
    ps = struct.unpack(">H", data[16:18])[0]
    ps = 65536 if ps == 1 else ps
    return ps, struct.unpack(">I", data[28:32])[0]


def wal_frames(wal):
    """Кадры журнала: (номер страницы, размер после коммита, соль, байты страницы)."""
    if len(wal) < 32:
        return 0, None, []
    magic = struct.unpack(">I", wal[0:4])[0]
    ps = struct.unpack(">I", wal[8:12])[0]
    salt = wal[16:24]
    if magic not in (0x377F0682, 0x377F0683) or ps not in [512 << i for i in range(8)]:
        ps = 0
    frames = []
    if ps:
        off = 32
        while off + 24 + ps <= len(wal):
            pg, commit = struct.unpack(">II", wal[off:off + 8])
            frames.append((pg, commit, wal[off + 8:off + 16], wal[off + 24:off + 24 + ps]))
            off += 24 + ps
    return ps, salt, frames


def build(main, ps, frames, salt, mode):
    """mode=current — только кадры с солью из заголовка журнала до последнего коммита;
    mode=all — все кадры по порядку (на случай, если заголовок журнала испорчен)."""
    use = frames
    if mode == "current":
        use = [f for f in frames if f[2] == salt]
        if not use:  # заголовок испорчен — берём самую частую соль
            common = Counter(f[2] for f in frames).most_common(1)
            use = [f for f in frames if common and f[2] == common[0][0]]
        last = max((i for i, f in enumerate(use) if f[1]), default=-1)
        use = use[: last + 1]
    buf = bytearray(main)
    size = len(buf)
    for pg, commit, _, page in use:
        if pg < 1:
            continue
        pos = (pg - 1) * ps
        if pos + ps > len(buf):
            buf.extend(b"\x00" * (pos + ps - len(buf)))
        buf[pos:pos + ps] = page
        if commit:
            size = commit * ps
    if mode == "current" and size:
        buf = buf[:max(size, ps)]
    return bytes(buf), len(use)


def stats(path):
    try:
        c = sqlite3.connect(f"file:{path}?mode=ro&immutable=1", uri=True)
        ok = c.execute("pragma integrity_check").fetchone()[0]
        n = {}
        for t in ("users", "chats", "messages", "projects"):
            try:
                n[t] = c.execute(f"select count(*) from {t}").fetchone()[0]
            except sqlite3.DatabaseError:
                n[t] = 0
        c.close()
        return ok, n
    except sqlite3.DatabaseError as e:
        return f"не открывается: {e}", {"users": 0, "chats": 0, "messages": 0, "projects": 0}


def find_sqlite3():
    for p in sorted(glob.glob("/tmp/dbrec-*/**/sqlite3", recursive=True)):
        if os.access(p, os.X_OK):
            return p
    return None


def recover(sq, src, out):
    if os.path.exists(out):
        os.remove(out)
    dump = subprocess.run([sq, src, ".recover --ignore-freelist --lost-and-found lost_and_found"], capture_output=True)
    subprocess.run([sq, out], input=dump.stdout, capture_output=True)
    return out


def main():
    src = sys.argv[1] if len(sys.argv) > 1 else "data/broken/studio.db.now"
    main_b = open(src, "rb").read()
    wal_b = open(src + "-wal", "rb").read() if os.path.exists(src + "-wal") else b""
    mps, mpages = main_info(main_b)
    wps, salt, frames = wal_frames(wal_b)
    print(f"Основной файл: {len(main_b)} байт, страница {mps}, страниц по заголовку {mpages}")
    print(f"Журнал: {len(wal_b)} байт, страница {wps}, кадров {len(frames)}, коммитов {sum(1 for f in frames if f[1])}, "
          f"поколений {len(set(f[2] for f in frames))}, страниц затронуто {len(set(f[0] for f in frames))}")
    ps = wps or mps
    if not ps:
        sys.exit("Не понять размер страницы ни из файла, ни из журнала — пришли этот вывод.")
    if mps and wps and mps != wps:
        print(f"Размер страницы в файле ({mps}) и журнале ({wps}) разный — беру из журнала")
    tmp = tempfile.mkdtemp(prefix="walfix-")
    cands = []
    for mode in ("current", "all"):
        if not frames:
            break
        data, used = build(main_b, ps, frames, salt, mode)
        p = os.path.join(tmp, f"{mode}.db")
        open(p, "wb").write(data)
        ok, n = stats(p)
        print(f"Сборка {'(последнее поколение журнала)' if mode == 'current' else '(все кадры)'}: кадров {used}, проверка: {ok[:70]}, {n}")
        cands.append((p, ok, n))
    sq = find_sqlite3()
    if sq:
        for p, ok, n in list(cands):
            if ok != "ok":
                out = recover(sq, p, p.replace(".db", ".rec.db"))
                ok2, n2 = stats(out)
                print(f"  после .recover {os.path.basename(p)}: {ok2[:70]}, {n2}")
                cands.append((out, ok2, n2))
    else:
        print("sqlite3 с .recover не найден (сначала запусти scripts/db_recover_deep.sh) — проверяю только сборки")
    good = [c for c in cands if c[1] == "ok" and c[2]["users"] > 0]
    if not good:
        sys.exit(f"\nЦелой базы с пользователями собрать не вышло. Файлы разбора: {tmp} — пришли этот вывод.")
    best = max(good, key=lambda c: (c[2]["messages"], c[2]["chats"]))
    os.makedirs(os.path.join(ROOT, "data", "broken"), exist_ok=True)
    stamp = time.strftime("%Y%m%d-%H%M%S")
    for e in ("", "-wal", "-shm"):
        if os.path.exists(TARGET + e):
            shutil.move(TARGET + e, os.path.join(ROOT, "data", "broken", f"studio.db.before-wal-{stamp}{e}"))
    shutil.copy2(best[0], TARGET)
    print(f"\nГОТОВО: data/studio.db собрана ({best[2]}). Запусти студию: ./ctl.sh start app")


if __name__ == "__main__":
    main()
