# Установка через Docker — по шагам

Сервер: Ubuntu 22.04 или 24.04 с видеокартой NVIDIA, доступ по SSH под root.

> **Vast.ai и похожие «контейнерные» аренды** (RunPod Pods и т.п.) сами являются Docker-контейнером, и запустить внутри них Docker нельзя. Там ставь без Docker: `bash install.sh` (см. README). Docker-вариант — для обычного выделенного сервера или VPS с GPU, либо инстанса типа «VM».

## 1. Проверить видеокарту

```bash
nvidia-smi
```
Должна появиться таблица с названием карты и версией драйвера. Если `command not found`, сначала поставь драйвер и перезагрузись:
```bash
apt update && apt install -y ubuntu-drivers-common && ubuntu-drivers install && reboot
```

## 2. Поставить Docker

```bash
curl -fsSL https://get.docker.com | sh
systemctl enable --now docker
docker --version
docker compose version
```
Последние две команды должны напечатать версии (`Docker version 2x…`, `Docker Compose version v2…`).

## 3. Дать Docker доступ к видеокарте (NVIDIA Container Toolkit)

```bash
curl -fsSL https://nvidia.github.io/libnvidia-container/gpgkey | gpg --dearmor -o /usr/share/keyrings/nvidia-container-toolkit-keyring.gpg
curl -fsSL https://nvidia.github.io/libnvidia-container/stable/deb/nvidia-container-toolkit.list \
  | sed 's#deb https://#deb [signed-by=/usr/share/keyrings/nvidia-container-toolkit-keyring.gpg] https://#g' \
  > /etc/apt/sources.list.d/nvidia-container-toolkit.list
apt update && apt install -y nvidia-container-toolkit
nvidia-ctk runtime configure --runtime=docker
systemctl restart docker
```
Проверка — внутри контейнера должна появиться та же таблица, что в шаге 1:
```bash
docker run --rm --gpus all ubuntu nvidia-smi
```

## 4. Скачать студию

```bash
mkdir -p /workspace && cd /workspace
git clone https://github.com/alegawhats-del/ai-studio-2.git
cd ai-studio-2
cp docker.env.example .env
mkdir -p models
```

## 5. Положить модели в `models/`

Качать удобнее утилитой Hugging Face:
```bash
apt install -y python3-pip && pip install -U huggingface_hub --break-system-packages
```
Посмотреть, какие файлы есть в репозитории модели (выбрать квант):
```bash
python3 -c "from huggingface_hub import list_repo_files as f; print('\n'.join(x for x in f('ВЛАДЕЛЕЦ/РЕПО') if x.endswith('.gguf')))"
```
(или на сайте: huggingface.co/ВЛАДЕЛЕЦ/РЕПО → вкладка **Files and versions**)
Скачать нужные файлы:
```bash
hf download ВЛАДЕЛЕЦ/РЕПО_АРХИТЕКТОРА ИМЯ_ФАЙЛА.gguf --local-dir models
hf download ВЛАДЕЛЕЦ/РЕПО_АГЕНТА ИМЯ_ФАЙЛА.gguf --local-dir models
ls -lh models
```
Если модель разбита на части (`…-00001-of-00003.gguf`), скачай все части: `hf download РЕПО --include "*Q4_K_M*" --local-dir models`.

Закрытые репозитории: сначала `hf auth login` и вставь токен с huggingface.co → Settings → Access Tokens.

## 6. Заполнить `.env`

```bash
nano .env
```
Поменять обязательно:
- `ADMIN_PASSWORD` — пароль главного администратора;
- `ARCHITECT_GGUF` и `AGENT_GGUF` — точные имена файлов из `ls models` (для модели из частей — имя первой части);
- `ARCHITECT_CTX` и `AGENT_CTX` — контекст на один чат: `131072` (128k), `196608` (192k) или `262144` (256k). Чем больше, тем больше видеопамяти;
- `ARCHITECT_CPU_MOE` — `0`, если модель целиком влезает в видеопамять; `auto` или `all` для больших MoE-моделей (часть уйдёт в оперативку).

Сохранить: `Ctrl+O`, `Enter`, выйти: `Ctrl+X`.

## 7. Запустить

```bash
docker compose --profile llama up -d --build
```
Первый запуск скачивает образ llama.cpp (~3 ГБ) и собирает студию, займёт несколько минут. Проверка:
```bash
docker compose --profile llama ps
```
Все три сервиса (`studio`, `architect`, `agent`) должны быть в состоянии `running`. Модели грузятся в память от минуты до нескольких, смотри:
```bash
docker compose logs -f architect
```
Готово, когда в логе появится `server is listening on http://0.0.0.0:8081`. Выйти из лога: `Ctrl+C`.

## 8. Открыть студию

Сайт слушает только сам сервер (`127.0.0.1:8000`). С компьютера — через SSH-туннель:
```bash
ssh -L 8000:127.0.0.1:8000 root@IP_СЕРВЕРА
```
и открыть в браузере **http://localhost:8000**. Логин — `ADMIN_USER` (по умолчанию `admin`), пароль — `ADMIN_PASSWORD` из `.env`.

Дальше: Админка → **Мониторинг** — обе модели должны быть зелёными; Админка → **Пользователи** — завести сотрудников.

## 9. Домен (по желанию)

1. Cloudflare → Zero Trust → Networks → Tunnels → **Create a tunnel** → Cloudflared → имя `ai-studio` → скопировать токен (длинная строка `eyJ…`).
2. В том же туннеле **Public Hostname**: домен, Service `HTTP`, URL `studio:8000`.
3. В `.env`: `CF_TUNNEL_TOKEN=eyJ…`
4. Запуск с туннелем:
```bash
docker compose --profile llama --profile tunnel up -d
```

## Вариант с Ollama вместо llama.cpp

1. В `.env` закомментируй блок «Вариант 1» и раскомментируй «Вариант 2».
2. Файлы в `models/` назови `architect.gguf` и `agent.gguf` (или поправь `FROM` в `ollama/Modelfile.*`).
3. Запуск и создание моделей:
```bash
docker compose --profile ollama up -d --build
docker compose exec ollama ollama create architect -f /modelfiles/Modelfile.architect
docker compose exec ollama ollama create agent -f /modelfiles/Modelfile.agent
```

## Повседневное

```bash
cd /workspace/ai-studio-2
docker compose --profile llama ps                          # что работает
docker compose logs -f studio                              # лог сайта (architect, agent — модели)
docker compose --profile llama restart architect agent     # перезапустить модели
git pull && docker compose --profile llama up -d --build   # обновить студию
docker compose --profile llama down                        # остановить всё
```
Данные (пользователи, чаты, настройки) лежат в `data/`, рабочие папки агента — в `agent-space/`. Для резервной копии достаточно сохранить эти две папки и `.env`.

## Если не работает

| Что видишь | Что делать |
|---|---|
| `could not select device driver "nvidia"` | Не сделан шаг 3 или не перезапущен Docker: `systemctl restart docker` |
| `Нет файла /models/…` в логе модели | Имя в `.env` не совпадает с файлом: сверь с `ls models` |
| `out of memory` / `failed to allocate` | Уменьши `ARCHITECT_CTX` / `AGENT_CTX`, поставь `ARCHITECT_CPU_MOE=auto` |
| Модель красная в Мониторинге | `docker compose logs --tail 50 architect` (или `agent`) — причина в последних строках |
| Не пускает с паролем из `.env` | После правки `.env`: `docker compose --profile llama up -d studio` — пароль админа обновится |
