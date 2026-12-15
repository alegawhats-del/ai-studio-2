---
name: frontend-build
title: Вёрстка и фронтенд без компромиссов
description: Писать HTML/CSS/JS или React для сайта — семантика, адаптив, производительность, доступность, чистая структура файлов.
---

# Вёрстка и фронтенд

## Выбор стека

- Лендинг или сайт-визитка: один index.html + styles.css + main.js, без сборщика. Шрифты Google Fonts, иконки Lucide (CDN или SVG-спрайт).
- Сайт с админкой, личным кабинетом, данными: React + Vite (или проект пользователя: FastAPI + React + MongoDB — следуй его структуре).
- Tailwind — только если он уже в проекте или пользователь просит. Иначе CSS-переменные + обычный CSS.

## Структура CSS

```css
:root {
  --bg: #0B0D12; --surface: #13161D; --line: rgba(255,255,255,.08);
  --text: #EDEFF3; --text-2: #A7AEBD; --text-3: #6B7383; --accent: #C6F24E;
  --radius: 14px; --container: 1240px;
  --font-head: "Unbounded", sans-serif; --font-body: "Golos Text", sans-serif;
  --ease: cubic-bezier(.2,.7,.2,1);
}
*,*::before,*::after { box-sizing: border-box; }
html { -webkit-text-size-adjust: 100%; scroll-behavior: smooth; }
body { margin: 0; background: var(--bg); color: var(--text); font: 400 16px/1.6 var(--font-body); -webkit-font-smoothing: antialiased; }
img, video { display: block; max-width: 100%; height: auto; }
.container { width: min(var(--container), 100% - 40px); margin-inline: auto; }
h1 { font: 700 clamp(36px, 6vw, 84px)/1.05 var(--font-head); letter-spacing: -.02em; }
@media (prefers-reduced-motion: reduce) { *, *::before, *::after { animation: none !important; transition: none !important; scroll-behavior: auto !important; } }
```

## Правила

- Семантика: header, nav, main, section с заголовком, footer; одна h1; кнопки — button, ссылки — a.
- Адаптив: mobile-first, контрольные ширины 390 / 768 / 1024 / 1440. Сетки — CSS Grid с auto-fit/minmax, без фиксированных px-ширин.
- Картинки: width/height или aspect-ratio (без прыжков), loading="lazy" ниже первого экрана, srcset для крупных, WebP/AVIF.
- Шрифты: font-display: swap, preconnect к fonts.gstatic.com, не больше 2 гарнитур × 3 весов.
- Доступность: фокус виден (:focus-visible), alt у картинок, label у полей, контраст ≥ 4.5:1, aria-label у иконок-кнопок.
- JS: без jQuery; IntersectionObserver для появления при скролле; обработчики — passive для scroll/touch.
- Формы: fetch на бэкенд, блокировка кнопки на время отправки, понятные ошибки, состояние «отправлено».
- Мета: title, description, viewport, theme-color, favicon (SVG + 180px apple-touch-icon), Open Graph (навык seo).

## Перед сдачей

1. Проверь код: node --check для JS, валидность HTML (закрытые теги), нет 404 на ресурсы.
2. Посмотри результат в браузере на 1440 и 390 (инструмент browser → screenshot) — см. web-design, раздел 9.
3. Lighthouse-логика: нет огромных картинок, нет блокирующих скриптов в head, нет горизонтального скролла на телефоне.
4. Отдай пользователю результат архивом через share_files или запушь в репозиторий проекта, если он просил.
