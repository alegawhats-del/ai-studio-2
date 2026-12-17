# AI Studio 2 — веб-приложение (без моделей). Модели — отдельные контейнеры, см. docker-compose.yml
FROM python:3.12-slim

ENV PYTHONUNBUFFERED=1 PIP_DISABLE_PIP_VERSION_CHECK=1 \
    AISTUDIO_DATA=/workspace/ai-studio-2/data \
    AGENT_SPACE=/workspace/agent-space \
    AISTUDIO_TEXT_ONLY=1

# git — для GitHub-инструментов; util-linux (runuser) — песочница команд; pango — сборка PDF
RUN apt-get update && apt-get install -y --no-install-recommends \
      git curl ca-certificates util-linux procps openssh-client \
      libpango-1.0-0 libpangoft2-1.0-0 libharfbuzz-subset0 fonts-dejavu-core \
    && rm -rf /var/lib/apt/lists/* \
    && useradd -m -s /bin/bash aistudio-sbx

WORKDIR /workspace/ai-studio-2
COPY app/requirements.txt app/requirements.txt
RUN pip install --no-cache-dir -r app/requirements.txt
COPY . .

EXPOSE 8000
ENTRYPOINT ["bash", "docker/entrypoint.sh"]
