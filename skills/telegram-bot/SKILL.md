---
name: telegram-bot
title: Telegram-боты на aiogram 3
description: Сделать или доработать Telegram-бота (aiogram 3, Python) — заявки, меню, админ-команды, рассылки, Mini App, деплой.
---

# Telegram-боты (aiogram 3)

## Структура
```
bot/
  main.py          # запуск, Dispatcher, роутеры, polling или webhook
  config.py        # настройки из .env (pydantic-settings), никаких токенов в коде
  handlers/        # по роутеру на тему: start.py, lead.py, admin.py
  keyboards.py     # Reply/Inline клавиатуры
  states.py        # FSM-состояния для анкет
  db.py            # SQLite/aiosqlite или MongoDB (motor), как в проекте
  services/        # отправка в CRM, таблицы, внешние API
requirements.txt, .env.example, Dockerfile, docker-compose.yml
```

## Правила
- Токен и ID админов — только в .env. .env в .gitignore, в репо — .env.example.
- Анкеты (заявки) — через FSM: шаг → проверка ввода → следующий шаг; кнопка «Отмена» на каждом шаге.
- Телефон — кнопкой request_contact, а не ручным вводом.
- Заявку дублируй админам/в рабочий чат с кнопками «Взять», «Связался» (callback-кнопки меняют статус).
- Тексты бота — живые, короткие, с понятными кнопками; эмодзи умеренно.
- Обработка ошибок: глобальный error-handler, логирование; бот не должен падать от неожиданного сообщения.
- Ограничения Telegram: ~30 сообщений/с всего, 1/с в один чат — рассылки с паузами и обработкой TelegramRetryAfter.
- Mini App: фронт на отдельном домене с HTTPS, проверка initData на бэкенде (HMAC с токеном бота).

## Запуск
- Разработка — polling. Прод — Docker (restart: unless-stopped), polling достаточно для небольших ботов; webhook — если уже есть nginx и домен.
- Проверка перед сдачей: python -m py_compile по всем файлам, запуск с тестовым токеном, если он есть; иначе — пройтись по сценариям в коде и описать пользователю, как проверить.
