#!/bin/sh
# One image, several roles: web (default), worker and beat (v0.1-beta), manage.
set -eu

role="${1:-web}"

case "$role" in
  web)
    python manage.py wait_for_db
    python manage.py migrate --noinput
    exec gunicorn config.wsgi:application \
      --bind 0.0.0.0:8000 \
      --workers "${WEB_CONCURRENCY:-2}" \
      --access-logfile - \
      --no-control-socket \
      --forwarded-allow-ips "${FORWARDED_ALLOW_IPS:-127.0.0.1}"
    ;;
  worker|beat)
    echo "The '$role' role is not available yet; it arrives in v0.1-beta." >&2
    exit 1
    ;;
  manage)
    shift
    exec python manage.py "$@"
    ;;
  *)
    exec "$@"
    ;;
esac
