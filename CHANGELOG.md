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
