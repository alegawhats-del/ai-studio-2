---
name: fullstack-app
title: Сайт с бэкендом: FastAPI + React + MongoDB
description: Сайт или сервис с админкой, заявками, личным кабинетом, API и базой — стек FastAPI + React + MongoDB в Docker, как в проектах пользователя.
---

# FastAPI + React + MongoDB

Если в проекте уже есть своя структура — следуй ей. Для нового:

```
backend/  app/main.py (FastAPI, роутеры /api/*), app/models.py (Pydantic), app/db.py (motor), app/auth.py
          requirements.txt, Dockerfile
frontend/ Vite + React, src/pages, src/components, src/api.js, src/styles (дизайн-система: см. design-system)
docker-compose.yml  (backend, frontend/nginx, mongo с volume), .env.example
```

## Бэкенд
- Все маршруты под /api, валидация Pydantic, понятные ошибки (HTTPException с текстом для человека).
- Авторизация админки: JWT или сессия в httpOnly-cookie, пароли — bcrypt/argon2, rate-limit на вход.
- CORS — только свой домен. Секреты из .env.
- Заявки с сайта: сохраняй в базу и отправляй в Telegram (бот + chat_id из .env).
- Файлы — в volume, имя генерируй сам, проверяй тип и размер.

## Фронтенд
- Дизайн — навыки web-design и frontend-build.
- api.js — один слой запросов с обработкой ошибок и токена.
- Админка: таблица заявок со статусами, фильтры, редактирование контента (тексты, цены, фото) без правки кода.

## Перед сдачей
- check_code по изменённым файлам, сборка фронта (npm run build) без ошибок, docker compose config.
- Отдай архивом (share_files) или запушь в репозиторий проекта по просьбе; опиши, как запустить и какие переменные заполнить.
