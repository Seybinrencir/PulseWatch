"""Celery application: one worker pool runs checks, beat only triggers the dispatcher.

There is no per-monitor beat entry (AGENTS.md 5.2): `dispatch_due_checks` runs every few
seconds and enqueues `run_check` for every monitor whose `next_check_at` has passed.
"""

import os

from celery import Celery

os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.settings.dev")

app = Celery("pulsewatch")
app.config_from_object("django.conf:settings", namespace="CELERY")
app.autodiscover_tasks()
