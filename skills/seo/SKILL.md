---
name: seo
title: SEO и превью ссылок
description: Подготовить сайт к поиску и красивым превью в Telegram/WhatsApp/соцсетях — мета-теги, Open Graph, разметка, sitemap, скорость.
---

# SEO и превью

## Каждая страница
- `<title>` 50–60 символов: главное слово + выгода + бренд.
- `<meta name="description">` 140–160 символов, с призывом.
- Одна h1 с главным запросом, логичные h2–h3.
- `<link rel="canonical">`, `<html lang="ru">`.
- Человекочитаемые адреса: /uslugi/prigon-avto-iz-evropy.

## Превью ссылок (Telegram, WhatsApp, VK, Facebook)
```html
<meta property="og:type" content="website">
<meta property="og:title" content="…">
<meta property="og:description" content="…">
<meta property="og:image" content="https://site/og.jpg"> <!-- 1200×630, < 300 КБ, текст крупно -->
<meta property="og:url" content="https://site/">
<meta name="twitter:card" content="summary_large_image">
```

## Структурированные данные (JSON-LD)
Для компании — Organization / LocalBusiness (название, телефон, адрес, часы, соцсети). Для услуг — Service, для FAQ — FAQPage, для товаров — Product с ценой.

## Технически
- robots.txt и sitemap.xml в корне, sitemap прописан в robots.
- HTTPS, редирект с www или на www — один вариант.
- Скорость: LCP < 2.5 с, картинки WebP, без блокирующих скриптов.
- Яндекс.Вебмастер и Google Search Console — подтвердить сайт и отправить sitemap; Яндекс.Метрика/GA4 — если пользователь просит аналитику.

## Тексты
Под каждую услугу — своя страница со своим запросом. Тексты для людей, без переспама ключевыми словами.
