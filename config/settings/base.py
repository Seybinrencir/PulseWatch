"""Base settings shared by every environment.

Values come from environment variables (see `.env.example`). Environment-specific
modules (`dev`, `prod`, `test`) import everything from here and override as needed.
"""

import os
from pathlib import Path

import environ
from celery.schedules import crontab
from django.core.exceptions import ImproperlyConfigured
from django.utils.translation import gettext_lazy as _

from pulsewatch.engine.netguard import parse_allowlist

BASE_DIR = Path(__file__).resolve().parent.parent.parent

env = environ.Env()
environ.Env.read_env(BASE_DIR / ".env", overwrite=False)

PULSEWATCH_VERSION = "1.1.0"

SECRET_KEY = env("SECRET_KEY")
DEBUG = env.bool("DEBUG", default=False)


def with_local_hosts(hosts: list[str]) -> list[str]:
    """Add the local names, which the container healthcheck (127.0.0.1/healthz) needs."""
    return [*hosts, *(host for host in ("localhost", "127.0.0.1") if host not in hosts)]


# Setting only the public name of a server must not break the healthcheck.
ALLOWED_HOSTS = with_local_hosts(env.list("ALLOWED_HOSTS", default=[]))
CSRF_TRUSTED_ORIGINS = env.list("CSRF_TRUSTED_ORIGINS", default=[])

# Fernet key for encrypting secrets at rest (monitor headers, channel config).
FERNET_KEY = env("FERNET_KEY", default="")

PULSEWATCH_REPO_URL = "https://github.com/Seybinrencir/pulsewatch"
PULSEWATCH_USER_AGENT = f"PulseWatch/{PULSEWATCH_VERSION} (+{PULSEWATCH_REPO_URL})"

# Outbound request policy (netguard, AGENTS.md 5.3). Loopback, link-local and cloud
# metadata addresses are always blocked; private networks only when allowed here.
PULSEWATCH_ALLOW_PRIVATE_TARGETS = env.bool("PULSEWATCH_ALLOW_PRIVATE_TARGETS", default=False)
try:
    PULSEWATCH_TARGET_ALLOWLIST = parse_allowlist(env("PULSEWATCH_TARGET_ALLOWLIST", default=""))
except ValueError as exc:
    raise ImproperlyConfigured(
        f"PULSEWATCH_TARGET_ALLOWLIST must be comma-separated IPs or CIDR ranges: {exc}"
    ) from None

INSTALLED_APPS = [
    "django.contrib.admin",
    "django.contrib.auth",
    "django.contrib.contenttypes",
    "django.contrib.sessions",
    "django.contrib.messages",
    "whitenoise.runserver_nostatic",
    "django.contrib.staticfiles",
    "pulsewatch.core",
    "pulsewatch.accounts",
    "pulsewatch.monitors",
    "pulsewatch.checks",
    "pulsewatch.incidents",
    "pulsewatch.notifications",
    "pulsewatch.statuspages",
    "pulsewatch.api",
]

MIDDLEWARE = [
    "django.middleware.security.SecurityMiddleware",
    "pulsewatch.core.middleware.ContentSecurityPolicyMiddleware",
    "whitenoise.middleware.WhiteNoiseMiddleware",
    "django.contrib.sessions.middleware.SessionMiddleware",
    "django.middleware.locale.LocaleMiddleware",
    "django.middleware.common.CommonMiddleware",
    # Before everything that can turn a request away.
    "pulsewatch.core.middleware.HtmxReloadMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    # Must run after AuthenticationMiddleware: a saved user preference beats the
    # cookie and Accept-Language header that LocaleMiddleware looked at.
    "pulsewatch.accounts.middleware.UserLanguageMiddleware",
    "pulsewatch.accounts.middleware.TemporaryPasswordMiddleware",
    "django.contrib.messages.middleware.MessageMiddleware",
    "django.middleware.clickjacking.XFrameOptionsMiddleware",
]

ROOT_URLCONF = "config.urls"
WSGI_APPLICATION = "config.wsgi.application"

TEMPLATES = [
    {
        "BACKEND": "django.template.backends.django.DjangoTemplates",
        "DIRS": [BASE_DIR / "templates"],
        "APP_DIRS": True,
        "OPTIONS": {
            "context_processors": [
                "django.template.context_processors.request",
                "django.template.context_processors.i18n",
                "django.contrib.auth.context_processors.auth",
                "django.contrib.messages.context_processors.messages",
                "pulsewatch.core.context_processors.pulsewatch",
            ],
        },
    },
]

DATABASES = {"default": env.db("DATABASE_URL")}
DATABASES["default"]["CONN_MAX_AGE"] = env.int("DB_CONN_MAX_AGE", default=60)
DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"

AUTH_USER_MODEL = "accounts.User"
LOGIN_URL = "login"
LOGIN_REDIRECT_URL = "home"
LOGOUT_REDIRECT_URL = "login"

AUTHENTICATION_BACKENDS = ["pulsewatch.accounts.ratelimit.RateLimitedBackend"]
# Failed logins allowed per window: for one username from one address, and for all
# usernames from one address.
LOGIN_FAILURE_LIMIT = 5
LOGIN_FAILURE_LIMIT_PER_ADDRESS = 30
LOGIN_FAILURE_WINDOW_S = 5 * 60
# Reverse proxies in front of PulseWatch that append to X-Forwarded-For. 0: the header is
# ignored, because anyone could forge it.
TRUSTED_PROXY_COUNT = env.int("TRUSTED_PROXY_COUNT", default=0)

AUTH_PASSWORD_VALIDATORS = [
    {"NAME": "django.contrib.auth.password_validation.UserAttributeSimilarityValidator"},
    {"NAME": "django.contrib.auth.password_validation.MinimumLengthValidator"},
    {"NAME": "django.contrib.auth.password_validation.CommonPasswordValidator"},
    {"NAME": "django.contrib.auth.password_validation.NumericPasswordValidator"},
]

# Internationalization: English by default, Turkish selectable in the UI.
LANGUAGE_CODE = "en"
LANGUAGES = [
    ("en", _("English")),
    ("tr", _("Turkish")),
]
LOCALE_PATHS = [BASE_DIR / "locale"]
USE_I18N = True
TIME_ZONE = env("TIME_ZONE", default="UTC")
USE_TZ = True

STATIC_URL = "static/"
STATIC_ROOT = BASE_DIR / "staticfiles"
STATICFILES_DIRS = [BASE_DIR / "static"]
STORAGES = {
    "default": {"BACKEND": "django.core.files.storage.FileSystemStorage"},
    "staticfiles": {"BACKEND": "whitenoise.storage.CompressedManifestStaticFilesStorage"},
}

# Celery (AGENTS.md 5.2). Redis is only the queue: tasks keep no results, and a lost
# queue just means the dispatcher re-enqueues due monitors on its next run.
DISPATCH_INTERVAL_S = 5
DISPATCH_BATCH_SIZE = 200
REDIS_URL = env("REDIS_URL", default="redis://localhost:6379/0")
CELERY_BROKER_URL = REDIS_URL
CELERY_BROKER_CONNECTION_RETRY_ON_STARTUP = True
CELERY_TIMEZONE = TIME_ZONE
CELERY_TASK_IGNORE_RESULT = True
CELERY_TASK_ACKS_LATE = True
CELERY_TASK_REJECT_ON_WORKER_LOST = True
CELERY_WORKER_PREFETCH_MULTIPLIER = 1
CELERY_WORKER_POOL = "prefork"
CELERY_WORKER_CONCURRENCY = env.int("CELERY_WORKER_CONCURRENCY", default=8)
CELERY_WORKER_HIJACK_ROOT_LOGGER = False
CELERY_BEAT_SCHEDULE = {
    "dispatch-due-checks": {
        "task": "pulsewatch.checks.tasks.dispatch_due_checks",
        "schedule": float(DISPATCH_INTERVAL_S),
        # A dispatch that waited longer than one period is stale: the next one covers it.
        "options": {"expires": float(DISPATCH_INTERVAL_S)},
    },
    "dispatch-due-deliveries": {
        "task": "pulsewatch.notifications.tasks.dispatch_due_deliveries",
        "schedule": float(DISPATCH_INTERVAL_S),
        "options": {"expires": float(DISPATCH_INTERVAL_S)},
    },
    "nightly-retention": {
        "task": "pulsewatch.checks.tasks.nightly_retention",
        # In TIME_ZONE. Checks that started just before midnight are stored by then.
        "schedule": crontab(hour="0", minute="15"),
    },
}

# Raw check results are kept this many days; daily statistics stay (AGENTS.md 5.7).
PULSEWATCH_RETENTION_DAYS = env.int("PULSEWATCH_RETENTION_DAYS", default=30)
if PULSEWATCH_RETENTION_DAYS < 1:
    raise ImproperlyConfigured("PULSEWATCH_RETENTION_DAYS must be at least 1.")

# SMTP server for email channels. Without EMAIL_HOST, email channels report an error.
EMAIL_HOST = env("EMAIL_HOST", default="")
EMAIL_HOST_USER = env("EMAIL_HOST_USER", default="")
# Read directly: django-environ treats a value starting with "$" as a variable name.
EMAIL_HOST_PASSWORD = os.environ.get("EMAIL_HOST_PASSWORD", "")
EMAIL_SECURITY = env("EMAIL_SECURITY", default="starttls").strip().lower()
if EMAIL_SECURITY not in ("starttls", "ssl", "none"):
    raise ImproperlyConfigured("EMAIL_SECURITY must be starttls, ssl or none.")
EMAIL_USE_TLS = EMAIL_SECURITY == "starttls"
EMAIL_USE_SSL = EMAIL_SECURITY == "ssl"
EMAIL_PORT = env.int("EMAIL_PORT", default=465 if EMAIL_USE_SSL else 587)
EMAIL_TIMEOUT = 10
DEFAULT_FROM_EMAIL = env("EMAIL_FROM", default="") or EMAIL_HOST_USER or "pulsewatch@localhost"

LOGGING = {
    "version": 1,
    "disable_existing_loggers": False,
    "formatters": {"plain": {"format": "%(asctime)s %(levelname)s %(name)s %(message)s"}},
    "handlers": {"console": {"class": "logging.StreamHandler", "formatter": "plain"}},
    "root": {"handlers": ["console"], "level": env("LOG_LEVEL", default="INFO")},
    "loggers": {
        # httpx logs every request URL at INFO, query string included; webhook and
        # Telegram URLs carry secrets (AGENTS.md 5.6). Keep these at WARNING even when
        # LOG_LEVEL is DEBUG.
        "httpx": {"level": "WARNING"},
        "httpcore": {"level": "WARNING"},
        # Celery logs "received" and "succeeded" for every task: two lines every 5 s for
        # the dispatcher alone. Failures are still logged at ERROR.
        "celery.app.trace": {"level": "WARNING"},
        "celery.worker.strategy": {"level": "WARNING"},
    },
}
