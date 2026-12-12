# Changelog

All notable changes to this project are documented here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/) and the project uses
[Semantic Versioning](https://semver.org/).

## [Unreleased]

### Added

- Django project skeleton with `accounts`, `monitors` and `core` apps.
- Custom user model with a saved interface language.
- `Monitor` model with scheduling fields, a 30-second minimum interval and spread first checks.
- English interface with a Turkish translation and an EN/TR language switch.
- `/healthz` endpoint that also checks the database.
- Multi-stage Docker image (non-root) and Docker Compose setup with PostgreSQL.
- `scripts/init-env.sh` to generate secrets into `.env`.
- CI: ruff, mypy, translation check, pytest on PostgreSQL (Python 3.12 and 3.14), Docker build.
- Background checks: a Celery worker and beat with Redis. A dispatcher enqueues every due
  monitor every 5 seconds (`FOR UPDATE SKIP LOCKED`); checks are idempotent and use `acks_late`.
- Incident tracking: a monitor goes down after its failure threshold and up again after its
  recovery threshold, with one open incident per monitor. Pausing closes an open incident.
  "Check now" counts towards the thresholds.
- Dashboard with a state summary, open and recent incidents, refreshing every 30 seconds.
  Monitor pages show their state and incident history.
- Docker Compose: `redis`, `worker` and `beat` services (5 containers in total).
- Notifications by email, signed webhook and Telegram when a monitor goes down or recovers,
  in English or Turkish per channel. Messages are queued in the database together with the
  state change and retried up to 5 times; "Send test notification" checks a channel.
- Data retention: every night each finished day is summed up into daily statistics, and raw
  check results older than `PULSEWATCH_RETENTION_DAYS` (default 30) are deleted.

### Fixed

- Startup crash on Python 3.12 and 3.13 (the Docker image uses 3.14 and was not affected).
