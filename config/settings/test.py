"""Test settings. Uses DATABASE_URL when set (CI runs PostgreSQL), else in-memory SQLite."""

import os

os.environ.setdefault("SECRET_KEY", "test-secret-key")
os.environ.setdefault("DATABASE_URL", "sqlite://:memory:")
# Test-only key, never used outside the test suite.
os.environ.setdefault("FERNET_KEY", "lT8ZfPx7-pSRF5viPMuuUhSXka7uv2QoMhAPsnnXp7A=")
os.environ["DEBUG"] = "false"

from .base import *  # noqa: F403
from .base import STORAGES

STORAGES["staticfiles"] = {"BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage"}
WHITENOISE_AUTOREFRESH = True
# Tests never need Redis: tasks are called directly or captured before they are sent.
CELERY_BROKER_URL = "memory://"
PASSWORD_HASHERS = ["django.contrib.auth.hashers.MD5PasswordHasher"]
