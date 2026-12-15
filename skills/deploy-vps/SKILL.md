---
name: deploy-vps
title: Деплой на VPS: Docker, nginx, SSL, безопасность
description: Выкатить сайт, бота или API на свой сервер — Docker Compose, nginx, домен и HTTPS, firewall, обновления без простоя.
---

# Деплой на VPS

Делай только то, о чём попросил пользователь, и на его сервере ничего не меняй молча: сначала напиши план команд и что каждая меняет, выполняй после согласия (кроме чтения: логи, статусы).

## Схема
- Приложение в Docker Compose: сервисы app (бэкенд), web (фронт или статика), db (если нужна), все в своей сети. Порты приложений слушают только 127.0.0.1.
- Наружу — nginx (на хосте или в контейнере) на 80/443, проксирует на 127.0.0.1:PORT.
- HTTPS — certbot (`certbot --nginx -d домен -d www.домен`) с автообновлением, или Cloudflare (proxy) + origin-сертификат.

## nginx (минимум)
```nginx
server {
  listen 80; server_name example.com www.example.com;
  location / { proxy_pass http://127.0.0.1:8000; proxy_set_header Host $host;
    proxy_set_header X-Real-IP $remote_addr; proxy_set_header X-Forwarded-Proto $scheme;
    proxy_http_version 1.1; proxy_set_header Upgrade $http_upgrade; proxy_set_header Connection "upgrade"; }
  client_max_body_size 50m;
}
```

## Безопасность
- SSH: ключи, вход по паролю выключен, нестандартный порт по желанию пользователя, fail2ban.
- UFW: allow 22 (или свой SSH-порт), 80, 443; остальное закрыто. Базы данных наружу не открывать.
- Секреты — в .env на сервере, не в git.
- Обновления: `docker compose pull && docker compose up -d` или сборка из git; перед изменениями базы — бэкап.

## Проверка
- `docker compose ps`, `docker compose logs --tail=50 app`, `curl -I https://домен`, `nginx -t` перед reload.
- Пользователю в конце: адрес, как обновлять, где логи, что делать при падении.
