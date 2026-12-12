#!/bin/sh
# One image, several roles: web (default), worker, beat, manage.
set -eu

role="${1:-web}"

case "$role" in
  web)
    python manage.py wait_for_db
    python manage.py migrate --noinput
    # --timeout: "Check now" runs a check inside the request; a monitor's timeout can be
    # up to 60 s, so the default 30 s would kill the worker mid-check.
    exec gunicorn config.wsgi:application \
      --bind 0.0.0.0:8000 \
      --workers "${WEB_CONCURRENCY:-2}" \
      --timeout 90 \
      --access-logfile - \
      --no-control-socket \
      --forwarded-allow-ips "${FORWARDED_ALLOW_IPS:-127.0.0.1}"
    ;;
  worker)
    python manage.py wait_for_db
    # Pool and concurrency come from settings (CELERY_WORKER_CONCURRENCY in .env).
    exec celery --app config worker --loglevel INFO --without-mingle --without-gossip
    ;;
  beat)
    python manage.py wait_for_db
    # Only one beat may run. Its schedule file is disposable: the dispatcher keeps no
    # state there (Monitor.next_check_at is the source of truth).
    exec celery --app config beat --loglevel INFO --schedule /tmp/celerybeat-schedule
    ;;
  manage)
    shift
    exec python manage.py "$@"
    ;;
  *)
    exec "$@"
    ;;
esac
