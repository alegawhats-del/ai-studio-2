#!/usr/bin/env python3
"""Пользователи из консоли:
  users.py list
  users.py add ЛОГИН ПАРОЛЬ [admin]
  users.py passwd ЛОГИН НОВЫЙ_ПАРОЛЬ
  users.py del ЛОГИН
  users.py ensure-admin ЛОГИН ПАРОЛЬ
  users.py reset2fa ЛОГИН        (снять двухфакторную защиту, если потерян телефон)
"""
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
os.environ.setdefault("AISTUDIO_DATA", os.path.join(ROOT, "data"))
sys.path.insert(0, ROOT)
from app import db  # noqa: E402


def by_name(name):
    u = db.q1("SELECT id,username,is_admin FROM users WHERE username=?", (name,))
    if not u:
        sys.exit(f"Нет пользователя {name}")
    return u


def main(a):
    if not a or a[0] == "list":
        for u in db.list_users():
            print(f"{u['id']:>3}  {u['username']:<24} {'админ' if u['is_admin'] else 'менеджер'}")
    elif a[0] == "add" and len(a) >= 3:
        db.create_user(a[1], a[2], len(a) > 3 and a[3] == "admin")
        print("Добавлен", a[1])
    elif a[0] == "passwd" and len(a) == 3:
        db.set_password(by_name(a[1])["id"], a[2])
        print("Пароль изменён")
    elif a[0] == "del" and len(a) == 2:
        db.delete_user(by_name(a[1])["id"])
        print("Удалён", a[1])
    elif a[0] == "reset2fa" and len(a) == 2:
        uid = by_name(a[1])["id"]
        db.set_user_flag(uid, "totp_enabled", 0)
        db.set_user_flag(uid, "totp_secret", "")
        print("Двухфакторная защита снята с", a[1])
    elif a[0] == "ensure-admin" and len(a) == 3:
        u = db.q1("SELECT id FROM users WHERE username=?", (a[1],))
        if u:
            db.set_password(u["id"], a[2])
            db.ex("UPDATE users SET is_admin=1 WHERE id=?", (u["id"],))
            print(f"Админ {a[1]}: пароль обновлён")
        else:
            db.create_user(a[1], a[2], True)
            print(f"Админ {a[1]} создан")
    else:
        print(__doc__)
        sys.exit(1)


if __name__ == "__main__":
    try:
        main(sys.argv[1:])
    except ValueError as e:
        sys.exit(str(e))
