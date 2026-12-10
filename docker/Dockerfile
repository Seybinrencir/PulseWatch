# syntax=docker/dockerfile:1

# ---- Build stage: dependencies, translations, static files ----
FROM python:3.14-slim AS builder

COPY --from=ghcr.io/astral-sh/uv:0.13.14 /uv /usr/local/bin/uv

ENV UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_PYTHON_DOWNLOADS=never \
    UV_PROJECT_ENVIRONMENT=/opt/venv

RUN apt-get update \
    && apt-get install -y --no-install-recommends gettext \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app

COPY pyproject.toml uv.lock .python-version ./
RUN uv sync --locked --no-dev --no-install-project

COPY . .

RUN SECRET_KEY=build-only DATABASE_URL=sqlite:////tmp/build.sqlite3 \
    DJANGO_SETTINGS_MODULE=config.settings.prod \
    sh -c "/opt/venv/bin/python manage.py compilemessages \
        && /opt/venv/bin/python manage.py collectstatic --noinput"

# ---- Runtime stage: no build tools, non-root user ----
FROM python:3.14-slim

ENV PATH="/opt/venv/bin:$PATH" \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    DJANGO_SETTINGS_MODULE=config.settings.prod

RUN groupadd --system --gid 1000 pulsewatch \
    && useradd --system --uid 1000 --gid pulsewatch --home-dir /app --shell /usr/sbin/nologin pulsewatch

WORKDIR /app

COPY --from=builder /opt/venv /opt/venv
COPY --from=builder --chown=pulsewatch:pulsewatch /app /app

USER pulsewatch

EXPOSE 8000

HEALTHCHECK --interval=30s --timeout=5s --start-period=30s --retries=3 \
    CMD ["python", "-c", "import sys, urllib.request; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:8000/healthz', timeout=4).status == 200 else 1)"]

ENTRYPOINT ["sh", "/app/docker/entrypoint.sh"]
CMD ["web"]
