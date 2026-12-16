# syntax=docker/dockerfile:1

# ---- Tailwind CSS standalone CLI (no Node.js), pinned and checksum-verified ----
# Update: bump the version and both sums from the release's sha256sums.txt.
FROM scratch AS tailwind-bin-amd64
ADD --checksum=sha256:e47695cee3f0d90623a91f3939b08bdee610eb5ad99340adff9d4145b284d6cc \
    https://github.com/tailwindlabs/tailwindcss/releases/download/v4.3.5/tailwindcss-linux-x64 /tailwindcss

FROM scratch AS tailwind-bin-arm64
ADD --checksum=sha256:ffcd0d21dbd7c605dc12743ff0c0b47debc963c86b399674084c1c8f2c96ecad \
    https://github.com/tailwindlabs/tailwindcss/releases/download/v4.3.5/tailwindcss-linux-arm64 /tailwindcss

# CSS is the same on every platform, so it is built natively on the build machine
# (no emulation when building the arm64 image). Also used by compose.dev.yaml.
FROM tailwind-bin-${BUILDARCH} AS tailwind-bin
FROM --platform=$BUILDPLATFORM python:3.14-slim AS tailwind
COPY --from=tailwind-bin --chmod=755 /tailwindcss /usr/local/bin/tailwindcss
WORKDIR /src

# ---- CSS stage: compile static/src/app.css ----
FROM tailwind AS css
COPY static/src static/src
COPY static/js static/js
COPY templates templates
RUN tailwindcss --input static/src/app.css --output /out/app.css --minify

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
COPY --from=css /out/app.css static/css/app.css

RUN SECRET_KEY=build-only DATABASE_URL=sqlite:////tmp/build.sqlite3 \
    DJANGO_SETTINGS_MODULE=config.settings.prod \
    sh -c "/opt/venv/bin/python manage.py compilemessages \
        && /opt/venv/bin/python manage.py collectstatic --noinput --ignore src"

# ---- Runtime stage: no build tools, non-root user ----
FROM python:3.14-slim

# Take Debian security fixes that the base image has not picked up yet.
RUN apt-get update \
    && apt-get upgrade -y --no-install-recommends \
    && rm -rf /var/lib/apt/lists/*

# Nothing is installed at runtime; pip would only add its bundled, outdated libraries.
RUN python -m pip uninstall --yes --quiet --root-user-action=ignore pip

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
