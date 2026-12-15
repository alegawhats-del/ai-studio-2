#!/usr/bin/env python3
"""Спасти данные из повреждённой базы студии (database disk image is malformed).

Запуск из папки студии, при остановленной студии (./ctl.sh stop app):
    venv/bin/python scripts/db_salvage.py data/broken/studio.db.now

Что делает:
  1. Пробует открыть повреждённую базу двумя способами: с журналом (-wal) и без него
     (без журнала — состояние на последний сброс журнала; часто именно журнал и испорчен при копировании на ходу).
     Если какой-то вариант целый — берёт его как есть.
  2. Иначе переносит построчно: таблицы студии читаются кусками по rowid, битые куски дробятся
     до отдельных строк, нечитаемые строки пропускаются. Схема берётся у свежей базы студии.
Исходный файл не меняется. Текущая data/studio.db перед заменой сохраняется в data/broken/.
"""
import os
import shutil
import sqlite3
import sys
import tempfile
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
TARGET = os.path.join(ROOT, "data", "studio.db")


def counts(path):
    c = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    try:
        ok = c.execute("pragma integrity_check").fetchone()[0]
        n = {}
        for t in ("users", "chats", "messages", "projects"):
            try:
                n[t] = c.execute(f"select count(*) from {t}").fetchone()[0]
            except sqlite3.DatabaseError:
                n[t] = "?"
        return ok, n
    finally:
        c.close()


def variants(src, tmp):
    out = []
    a = os.path.join(tmp, "nowal.db")  # без журнала
    shutil.copy2(src, a)
    out.append(("без журнала", a))
    if os.path.exists(src + "-wal"):
        b = os.path.join(tmp, "wal.db")  # с журналом
        shutil.copy2(src, b)
        shutil.copy2(src + "-wal", b + "-wal")
        out.append(("с журналом", b))
    return out


def fresh_schema(tmp):
    """Пустая база со схемой текущей версии студии."""
    path = os.path.join(tmp, "fresh.db")
    os.environ["AISTUDIO_DATA"] = os.path.join(tmp, "fresh")
    os.makedirs(os.environ["AISTUDIO_DATA"], exist_ok=True)
    from app import db  # создаёт таблицы при импорте
    db._conn.close()
    shutil.copy2(os.path.join(os.environ["AISTUDIO_DATA"], "studio.db"), path)
    return path


def salvage(src, dst):
    s = sqlite3.connect(f"file:{src}?mode=ro", uri=True)
    d = sqlite3.connect(dst)
    d.execute("PRAGMA foreign_keys=OFF")
    # таблицы, которые создают другие модули студии (ключи API, MCP, обновления): берём их схему из старой базы
    try:
        for name, sql in s.execute("select name, sql from sqlite_master where type='table' and name not like 'sqlite_%' and sql is not null"):
            if not d.execute("select 1 from sqlite_master where name=?", (name,)).fetchone() and "VIRTUAL" not in sql.upper():
                d.execute(sql)
    except sqlite3.DatabaseError:
        pass
    tables = [r[0] for r in d.execute("select name from sqlite_master where type='table' and name not like 'sqlite_%'")]
    report = {}
    for t in tables:
        dcols = [r[1] for r in d.execute(f"pragma table_info({t})")]
        try:
            scols = [r[1] for r in s.execute(f"pragma table_info({t})")]
        except sqlite3.DatabaseError:
            scols = []
        cols = [c for c in dcols if c in scols]
        if not cols:
            report[t] = "нет в старой базе"
            continue
        d.execute(f"DELETE FROM {t}")
        sel = ", ".join(cols)
        ins = f"INSERT OR REPLACE INTO {t}(rowid, {sel}) VALUES(?, {', '.join('?' * len(cols))})"
        try:
            lo, hi = s.execute(f"select min(rowid), max(rowid) from {t}").fetchone()
        except sqlite3.DatabaseError:
            lo, hi = 1, 2_000_000
        got = bad = 0
        if lo is None:
            report[t] = "пусто"
            continue

        def grab(a, b):
            nonlocal got, bad
            try:
                rows = s.execute(f"select rowid, {sel} from {t} where rowid between ? and ?", (a, b)).fetchall()
            except sqlite3.DatabaseError:
                if a == b:
                    bad += 1
                    return
                m = (a + b) // 2
                grab(a, m)
                grab(m + 1, b)
                return
            if rows:
                d.executemany(ins, rows)
                got += len(rows)

        a = lo
        while a <= hi:
            grab(a, min(a + 499, hi))
            a += 500
        d.commit()
        report[t] = f"{got} строк" + (f", не прочитано {bad}" if bad else "")
    d.close()
    s.close()
    return report


def main():
    if len(sys.argv) < 2 or not os.path.exists(sys.argv[1]):
        sys.exit("Укажи повреждённый файл: venv/bin/python scripts/db_salvage.py data/broken/studio.db.now")
    src = os.path.abspath(sys.argv[1])
    tmp = tempfile.mkdtemp(prefix="salvage-")
    best = None
    for name, path in variants(src, tmp):
        try:
            ok, n = counts(path)
            print(f"Вариант {name}: {ok[:60]}, {n}")
            if ok == "ok":
                best = path
                break
        except sqlite3.DatabaseError as e:
            print(f"Вариант {name}: не открывается ({e})")
    if best:
        result = best
        print("\nЦелый вариант найден — беру его как есть.")
    else:
        print("\nЦелого варианта нет — переношу построчно.")
        template = fresh_schema(tmp)
        rep = None
        for name, path in variants(src, tmp):
            work = os.path.join(tmp, "work.db")
            shutil.copy2(template, work)
            try:
                r = salvage(path, work)
            except sqlite3.DatabaseError as e:
                print(f"  {name}: не удалось ({e})")
                continue
            total = sum(int(v.split()[0]) for v in r.values() if v[0].isdigit())
            print(f"  {name}: " + "; ".join(f"{k}: {v}" for k, v in r.items()))
            if rep is None or total > rep[0]:
                rep = (total, r, name)
                shutil.copy2(work, os.path.join(tmp, "best.db"))
        if not rep or rep[0] == 0:
            sys.exit("Ничего не удалось прочитать: повреждено оглавление базы. Исходный файл не тронут, data/studio.db не заменена.\n"
                     "Дальше — глубокое восстановление: bash scripts/db_recover_deep.sh " + sys.argv[1])
        result = os.path.join(tmp, "best.db")
        print(f"\nЛучший перенос: {rep[2]}, строк всего {rep[0]}")
    ok, n = counts(result)
    print(f"Итог: {ok}, {n}")
    if ok != "ok":
        sys.exit("Итоговая база не прошла проверку — ничего не заменено.")
    os.makedirs(os.path.join(ROOT, "data", "broken"), exist_ok=True)
    stamp = time.strftime("%Y%m%d-%H%M%S")
    for ext in ("", "-wal", "-shm"):
        if os.path.exists(TARGET + ext):
            shutil.move(TARGET + ext, os.path.join(ROOT, "data", "broken", f"studio.db.replaced-{stamp}{ext}"))
    shutil.copy2(result, TARGET)
    print(f"\nГОТОВО: data/studio.db восстановлена. Прежняя data/studio.db — в data/broken/studio.db.replaced-{stamp}")


if __name__ == "__main__":
    main()
