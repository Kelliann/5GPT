FROM node:24.11.1-bookworm-slim

ENV PYTHONUNBUFFERED=1 \
    APP_HOST=0.0.0.0 \
    APP_PORT=8000

WORKDIR /app

RUN apt-get update \
    && apt-get install -y --no-install-recommends python3 python3-venv ca-certificates \
    && rm -rf /var/lib/apt/lists/*

COPY package.json package-lock.json ./
COPY scripts ./scripts
COPY app/ui ./app/ui
RUN mkdir -p app/static \
    && npm ci \
    && npm prune --omit=dev --ignore-scripts

COPY requirements.txt ./
RUN python3 -m venv /opt/venv \
    && /opt/venv/bin/pip install --no-cache-dir -r requirements.txt
ENV PATH="/opt/venv/bin:${PATH}"

COPY app ./app
COPY agents ./agents
COPY .pi ./.pi
RUN mkdir -p /data

ENV DATABASE_URL=sqlite:////data/app.db
EXPOSE 8000
ENTRYPOINT ["python3", "/app/scripts/docker-entrypoint.py"]
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]
