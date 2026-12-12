"""Production settings used by the Docker image."""

from .base import *  # noqa: F403
from .base import REDIS_URL, env

DEBUG = False

# Shared by all web processes; only holds login failure counters. The short timeouts keep
# the login page usable when Redis is down.
CACHES = {
    "default": {
        "BACKEND": "django.core.cache.backends.redis.RedisCache",
        "LOCATION": REDIS_URL,
        "KEY_PREFIX": "pulsewatch",
        "OPTIONS": {"socket_connect_timeout": 1, "socket_timeout": 1},
    }
}

# PulseWatch usually sits behind a reverse proxy (Caddy, Nginx) that terminates TLS.
SECURE_PROXY_SSL_HEADER = ("HTTP_X_FORWARDED_PROTO", "https")
SESSION_COOKIE_SECURE = env.bool("SECURE_COOKIES", default=False)
CSRF_COOKIE_SECURE = env.bool("SECURE_COOKIES", default=False)
SESSION_COOKIE_HTTPONLY = True
SECURE_CONTENT_TYPE_NOSNIFF = True
X_FRAME_OPTIONS = "DENY"
