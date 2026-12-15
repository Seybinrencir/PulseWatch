# AGENTS.md — PulseWatch

This file is for coding agents (Claude Code, Codex, etc.) and contributors working on PulseWatch. Source: the "PulseWatch Development Plan" (2026-12-09), plus later decisions noted below. These rules hold until the plan changes; if you need to break one, ask the user first.

## 1. Project summary

PulseWatch is a **self-hosted** uptime monitor. It checks websites, APIs and TCP services at regular intervals and sends a notification when a service goes down.

- Stack: Python 3.12+, Django (current LTS), Celery, Redis, PostgreSQL.
- Install: the published `compose.yaml` + `docker compose up -d`. The image is pulled from GHCR; users never build it.
- No dependency on our domain, our VPS or any hosted service.

## 2. Core principles

1. Installation takes no more than 5 minutes.
2. Data stays on the user's server.
3. A solid core first, features second.
4. Every feature ships with tests. Untested features are not merged.
5. Release scope is frozen. New ideas go into an issue labelled `later`, not into code.

## 3. Settled decisions

| Topic | Decision |
| --- | --- |
| Primary language | **English.** Code, identifiers, comments, commit messages, docs, log messages and the default UI are all in English |
| UI languages | English (default) + Turkish, selectable by the user, from v0.1 (see 5.8) |
| User model | One installation is one shared workspace with the roles viewer, editor and admin (see 5.11). No teams, no rights per monitor |
| Frontend | Django Templates + HTMX + Tailwind (standalone CLI). No Node.js, no React |
| API | JSON from plain Django views (no DRF) under `/api/v1/`, API tokens instead of sessions (see 5.12) |
| Monitoring scope | v0.1: HTTP(S) + keyword. v0.2: TCP + SSL expiry. v1.0: DNS records. No ICMP ping |
| Notification channels | v0.1: email, generic webhook, **Telegram**. v0.2: Discord, Slack |
| Installation | Docker Compose + GHCR image (amd64 + arm64) |
| Scheduler | Dispatcher pattern (see 5.2) |
| License | MIT |
| Priority | A usable, installable v0.1 first |

## 4. Repository layout

```text
pulsewatch/
├── config/              settings/{base,dev,prod}.py, celery.py, urls.py
├── pulsewatch/
│   ├── accounts/        users, roles (permissions.py), login, own account (incl. language)
│   ├── monitors/        Monitor and MaintenanceWindow models, forms, HTMX views, maintenance.py
│   ├── checks/          dispatcher, run_check task, CheckResult, retention
│   ├── engine/          pure Python: http.py, tcp.py, ssl.py, dns.py, netguard.py
│   ├── incidents/       state machine, Incident
│   ├── notifications/   channels (email.py, webhook.py, telegram.py ...), outbox
│   ├── statuspages/     public / token-protected status pages
│   ├── api/             REST API (/api/v1/), openapi.yaml and /metrics, all with API tokens
│   └── core/            /healthz, encryption helpers, shared code
├── locale/              tr/LC_MESSAGES/django.po
├── templates/  static/
├── tests/               engine/, integration/
├── docker/              Dockerfile, entrypoint.sh
├── scripts/             init-env.sh, backup.sh
├── compose.yaml  compose.dev.yaml  .env.example
├── pyproject.toml       ruff, pytest, mypy config
├── .github/             workflows/{ci,security,release}.yml, dependabot.yml, ISSUE_TEMPLATE/
└── README.md  LICENSE  CONTRIBUTING.md  SECURITY.md  CHANGELOG.md
```

Ask the user before adding a new app or top-level folder.

## 5. Architecture rules

### 5.1 Engine isolation
- `pulsewatch/engine` **never imports Django** (no `django`, no `pulsewatch.<app>.models`, no settings).
- Input is a `CheckSpec` dataclass; output is a `CheckOutcome` dataclass.
- The engine is unit-testable without network access and passes mypy `--strict`.
- Engine output is language-neutral: it returns `error_type` codes, never translated text.

### 5.2 Scheduling (dispatcher)
- **No** per-monitor Celery Beat task. One periodic task, `dispatch_due_checks`, every 5 seconds.
- Selection in one transaction: `is_active AND next_check_at <= now()`, `ORDER BY next_check_at LIMIT 200`, `FOR UPDATE SKIP LOCKED`. Monitors in a maintenance window are left out (5.13).
- For each selected monitor, write `next_check_at = now() + interval` and enqueue `run_check` via `transaction.on_commit`.
- `Monitor.next_check_at` is the single source of truth.
- A new monitor's first `next_check_at` is randomized within its interval.
- Worker pool starts as `prefork`, concurrency 8 (configurable via `.env`).
- Tasks are idempotent and use `acks_late`.

### 5.3 netguard (SSRF protection)
Every check **and** every outbound notification request (webhook, Telegram, Discord, Slack) goes through `engine/netguard.py`: HTTP requests through `guarded_request`, TCP and SSL checks through `guarded_connect` (steps 2–4 below, then the bare socket). A DNS check asks a server that the user entered only after `guarded_nameserver` has accepted it: an IP address (no host name, no DoH URL) that passes step 3. The system's own DNS servers are used without that check. Direct calls such as `httpx.get(...)` or `socket.create_connection(...)` are forbidden.

1. Only `http` and `https` schemes.
2. Resolve the host and collect all A and AAAA records.
3. Check each IP against the policy with `ipaddress` (normalize IPv4-mapped IPv6).
4. Connect to the validated IP; send the Host header and TLS SNI with the original hostname (DNS rebinding protection, custom httpx transport).
5. Follow redirects manually, at most 5; every hop repeats steps 1–4.
6. Stream the response body, read at most 1 MB; total time is bounded by the timeout.
7. Classify the result with `error_type`: `timeout`, `dns`, `tls`, `refused`, `status`, `keyword`, `blocked`, `cert_expiring`, `dns_mismatch` (records found, but not the expected one).

| Target | Default | Setting |
| --- | --- | --- |
| Loopback, link-local, cloud metadata (169.254.169.254), unspecified, multicast | Always blocked | None |
| Private networks (10/8, 172.16/12, 192.168/16, fc00::/7) | Blocked | `PULSEWATCH_ALLOW_PRIVATE_TARGETS=true` or a CIDR allowlist |
| Public internet | Allowed | — |

### 5.4 Incident state machine
- Defaults `fail_threshold=3`, `recover_threshold=1`; both configurable per monitor.
- UNKNOWN/UP → DOWN: open an incident, queue a "down" notification.
- DOWN → UP: close the incident, queue an "up" notification with the outage duration.
- UNKNOWN → UP (first success): no notification.
- Any → PAUSED: no checks, any open incident is closed.
- A result that was checked during a maintenance window changes nothing (5.13).
- Evaluation locks the monitor row with `select_for_update`. A partial unique index (`resolved_at IS NULL`) enforces one open incident per monitor.

### 5.5 Notifications (outbox)
- In the **same transaction** as the state change, write one `NotificationDelivery` row per linked channel.
- A separate `send_delivery` task sends them; on failure retry with increasing delay (1, 5, 15 min ...), at most 5 attempts, then `failed`.
- Notification errors **never** stop the check loop.
- One "down" and one "up" notification per incident (optional reminder every N hours while down).
- Every channel has a "Send test notification" action in the UI.

Channels:

| Channel | Config (Fernet-encrypted) | Notes |
| --- | --- | --- |
| Email | recipient list; SMTP settings come from `.env` | Plain text + HTML body |
| Webhook | URL, optional secret | JSON body, HMAC-SHA256 signature in `X-PulseWatch-Signature` |
| Telegram | bot token, chat ID | See below |
| Discord, Slack (v0.2) | webhook URL | See below |

Telegram rules:
- Use the Bot API `sendMessage` endpoint (`https://api.telegram.org/bot<token>/sendMessage`) with `chat_id`, `text`, `parse_mode=HTML`. Escape monitor names and URLs before inserting them into HTML.
- The bot token is a secret: store it encrypted, never log it, and never put the full request URL into `last_error` or logs (it contains the token).
- Handle `429 Too Many Requests` by honoring `retry_after` from the response; treat `400`/`401`/`403` (bad token, bot blocked, wrong chat) as permanent failures with a clear `last_error`.
- Message content: status (DOWN/UP), monitor name, URL, cause (`error_type` + short detail), time, and outage duration on recovery. Use the channel's language setting (see 5.8).
- No polling, no webhooks *from* Telegram, no third-party Telegram library in v0.1: one HTTP call through netguard is enough.
- README explains setup: create a bot with BotFather, get the chat ID, paste both into the channel form, press "Send test notification".

Discord and Slack rules:
- One POST to the webhook URL of a channel. Only the official hosts are accepted (pattern in each channel module).
- The webhook URL is a secret like the bot token: never send it back to the browser, log it or put it into `last_error`.
- Escape names and details for the markup of the service, and allow no mentions.
- Honor the `Retry-After` header of a `429`; treat `400`/`401`/`403`/`404`/`410` as permanent failures. Discord restricts clients that keep calling a deleted webhook.

### 5.6 Security
- Minimum check interval is 30 seconds (validated in the model and the form).
- User-Agent: `PulseWatch/<version> (+repo URL)`.
- Secrets (monitor `headers`, channel `config` incl. Telegram bot tokens) are Fernet-encrypted; the key comes from `.env`.
- Tokens (API, status page) are stored only as hashes.
- Login rate limiting, Django CSRF, an HTMX-compatible CSP.
- While there is no user, the login page leads to the first-run wizard (`/setup/`). It creates the administrator and is closed for good as soon as there is a user.
- Never write secrets to logs, error messages or `error_detail`.

### 5.7 Data retention
- Raw `CheckResult` rows are kept 30 days by default (configurable).
- A nightly task rolls the previous day up into `DailyStat` and deletes old rows in batches.
- Table partitioning waits until after v1.0.

### 5.8 Internationalization (English + Turkish)
- `LANGUAGE_CODE = "en"`, `LANGUAGES = [("en", "English"), ("tr", "Türkçe")]`, `USE_I18N = True`, `LocaleMiddleware` enabled, `LOCALE_PATHS = [BASE_DIR / "locale"]`.
- Language resolution order: the user's saved preference (field on the user/profile) → language cookie → browser `Accept-Language` → English.
- A language switcher in the UI (navbar and login page) using Django's `set_language` view.
- **All** user-facing strings are written in English and wrapped: `{% translate %}` / `{% blocktranslate %}` in templates, `gettext_lazy` in models, forms and choices, `gettext` in views. No hard-coded user-facing text.
- Model `verbose_name`s and choice labels are translatable; stored values (e.g. `state = "down"`) stay English codes.
- Notifications (email, Telegram, webhook text fields) are rendered in the language set on the channel (default: the owner's language) using `translation.override`. Webhook JSON keys and codes stay English.
- Dates and numbers use Django's locale formatting.
- Workflow: `uv run python manage.py makemessages -l tr` → edit `locale/tr/LC_MESSAGES/django.po` → `compilemessages`. Compiled `.mo` files are built in the Docker image, not committed.
- A new feature is not done until its strings have Turkish translations. CI fails on missing or fuzzy entries in `tr`.
- Logs, exceptions, admin-only debug output and code comments stay English only.

### 5.9 Status pages (v0.2)
- Visitors see names, states, uptime and incident times of the chosen monitors, and the maintenance windows of these monitors that run now or start within 7 days: title, times and the names of the affected monitors that are on the same page, never others. Never a URL, host, `error_type`, `error_detail` or the owner.
- A private page is open to every logged-in user and to sessions that hold the current token hash. Everyone else gets a 403 that does not even contain the title.
- The private link is `/status/<slug>/#<token>`. Browsers do not send the part after `#`, so the token stays out of access logs; `static/js/status-access.js` posts it. The link is shown once; a new one ends the old one and its sessions.
- SSL monitors are not shown: they go down before the certificate expires, while the service still works.

### 5.10 Charts (v0.2)
- Inline SVG from the server (`checks/charts.py` and the templates): no chart library, and no inline styles because of the CSP.
- Positions reach the templates as strings with a decimal point. A template would localize a number ("12,5"), which SVG does not understand.
- `checks/history.py` is the only source of past uptime: `DailyStat` for finished days, raw results for the days after it.
- Color never carries a meaning alone: every chart has a legend and tooltips that also work with the keyboard. On the monitor page a table holds the same data.

### 5.11 Users and roles (v0.3)
- All users see the same monitors, channels and status pages: never filter by `owner`. The owner is the user who added the record. It is set once, an edit keeps it, and it gives no rights.
- `viewer` sees everything and changes nothing, `editor` manages monitors, channels and status pages, `admin` also manages users. Only `User.can_edit` and `User.can_manage_users` know this; nothing else looks at `role`.
- A view that changes something has `editor_required` or `admin_required` (`accounts/permissions.py`) as its outermost decorator, every other one `login_required`. API views derive from `api.views.ApiView` instead (see 5.12). Templates hide what the role may not do, which never replaces the check. `tests/test_roles.py` has a table of all addresses, the API included, and fails when a new one is missing.
- A refused request gets a 403. HTMX requests that are refused or redirected also get `HX-Refresh`, because the open page is out of date (`HtmxReloadMiddleware`).
- Administrators add users; there is no sign-up and no invitation by email. A temporary password is shown once, is never logged, and opens only the account page until the user has replaced it.
- There is always an administrator: nobody can delete, lock or demote themselves, and `accounts/users.py` checks the acting administrator again under a row lock.
- `owner` is `PROTECT`. Delete a user with `services.delete_user`, which hands over what they have added. A new model with an `owner` belongs into `OWNED_MODELS`.
- `is_staff` and `is_superuser` follow the role in `User.save()`, so never set a role with `update()`. `User` is not in the Django admin, because these rules would not hold there.

### 5.12 API, YAML and metrics (v0.3)
- Every API view derives from `api.views.ApiView`, also `/metrics`. It takes only an API token (`Authorization: Bearer pw_...`), never a session, and is therefore exempt from CSRF. GET is open to every role, every other method needs `User.can_edit`. Errors are JSON: `{"error": "<code>", "detail": "<text>"}`.
- `ApiToken` (accounts) is 256 random bits after `pw_`. Only its SHA-256 is stored, it is shown once, and neither the token nor a request URL with it is logged. It acts with the current role of its user. Users create and delete their own tokens on the account page; locking a user (`services.end_sessions`) and deleting one delete their tokens.
- Monitors come in through `monitors/data.py`, which checks them with `MonitorDataForm`: the API and YAML follow the rules of the monitor form. Settings that are left out keep their current value; a new monitor gets the defaults of the form, all active channels included.
- No answer contains the values of custom headers or the `config` of a channel. JSON keys, error codes and YAML keys are English; `detail` and field messages are in the user's language.
- `monitors/transfer.py` writes YAML with `safe_dump` and reads it with `safe_load` only, at most 1 MB and 500 monitors. An import matches monitors by name, shows what it changes, saves all entries or none and never deletes a monitor. Channels are named in the file, never exported.
- Metric labels carry the ID, name and type of a monitor, never its URL or host. Metric names and help texts are English.
- `api/openapi.yaml` (OpenAPI 3.1, served as `/api/v1/openapi.json`) describes every address, answer and error. The API tests check every answer against it with closed objects (`tests/openapi.py`), and `tests/test_openapi.py` fails when an address of `api/urls.py` is missing there. Change the document in the same commit as the code.
- Version 1 is stable since v1.0 and only grows: new addresses, keys in answers, optional settings and codes. Never remove or rename a key, or change its type or meaning, under `/api/v1/`; that needs a new path, `/api/v2/`, next to it. Clients are told to ignore unknown keys.
- Times in answers are ISO 8601 in UTC (`serializers.iso`). Unknown addresses under `/api/` and server errors answer with the JSON error too (`handler404` and `handler500` in `config/urls.py`).

### 5.13 Maintenance windows (v1.0)
- A `MaintenanceWindow` (monitors app) happens `once`, from `starts_at` to `ends_at`, or `weekly` on `weekdays` from `start_time` to `end_time` in `TIME_ZONE`; an end time before the start time is on the next day. The fields of the other kind are kept but not used. The end is not part of a window.
- `monitors/maintenance.py` is the only place that decides whether a monitor is in maintenance. Its functions take the time as an argument, so tests need no time_machine.
- During a window the dispatcher leaves its monitors out (they stay due and are checked right after it), and `evaluate` changes nothing for a result that was checked during it: no state, no counters, no incident, no notification. "Check now" still stores its result. An open incident stays open. Uptime needs no special case, because no checks run.
- The dashboard, the monitor page, status pages (5.9), the API (`in_maintenance`, `/api/v1/maintenance-windows/`) and `/metrics` (`pulsewatch_monitor_maintenance`) show it. Windows are not part of the YAML files.
- `owner` is `PROTECT` and the model is in `OWNED_MODELS`.

## 6. Data model

| Table | Key points | Version |
| --- | --- | --- |
| `Monitor` | owner, type (http/keyword/tcp/ssl/dns), interval_s ≥ 30, thresholds, counters, state (unknown/up/down/paused), next_check_at. Index `(is_active, next_check_at)`. Encrypted headers. SSL (v0.2): cert_expiry_days, cert_expires_at (null when the last check saw no trusted certificate). DNS (v1.0): the name in `host`, record_type (A/AAAA/CNAME/MX/NS/TXT), dns_server (an IP address; empty for the system's servers), expected_answer (empty for any) | v0.1 |
| `CheckResult` | BigAutoField; ok, status_code, response_ms, error_type, error_detail (truncated). Index `(monitor, checked_at DESC)` | v0.1 |
| `DailyStat` | total, ok_count, avg_ms, p95_ms. Unique `(monitor, day)` | v0.1 |
| `Incident` | started_at, resolved_at, cause, first/last_failure. Partial unique index | v0.1 |
| `NotificationChannel` | owner, kind (email/webhook/telegram/discord/slack), name, language (en/tr), config (Fernet JSON), is_active | v0.1 |
| `MonitorChannel` | monitor ↔ channel | v0.1 |
| `NotificationDelivery` | outbox: event, status, attempts, next_attempt_at, last_error | v0.1 |
| `StatusPage` + `StatusPageMonitor` | slug, is_public, access_token_hash | v0.2 |
| `ApiToken` | user (CASCADE), name, token_hash (SHA-256, unique), created_at, last_used_at (written at most once a minute) | v0.3 |
| `MaintenanceWindow` | owner (PROTECT), title, monitors (M2M), repeat (once/weekly), starts_at, ends_at, weekdays (`"mon,thu"`), start_time, end_time | v1.0 |

`AUTH_USER_MODEL = "accounts.User"` (custom user, defined from the first migration). The UI language preference is `User.language` (`en` | `tr`). Since v0.3 there are also `User.role` (`admin` | `editor` | `viewer`) and `User.must_change_password`.

## 7. Tools and commands

- Dependency management: `uv`. Settings: `django-environ`. HTTP: `httpx`.

```bash
uv sync                                          # install dependencies
uv run ruff check .                              # lint
uv run ruff format .                             # format
uv run mypy pulsewatch config                    # type check
uv run mypy --strict pulsewatch/engine           # the engine must pass --strict
uv run pytest                                    # tests (compile .po with polib automatically)
uv run python manage.py makemessages -l tr --no-obsolete --no-location --ignore ".venv/*" --ignore "tests/*"
uv run python scripts/check_translations.py      # fail on untranslated / fuzzy entries
sh scripts/init-env.sh                           # create .env with SECRET_KEY, FERNET_KEY, POSTGRES_PASSWORD
docker compose -f compose.dev.yaml run --rm css  # build static/css/app.css (Tailwind standalone CLI)
docker compose -f compose.dev.yaml up css-watch  # rebuild it whenever templates/static change
docker compose -f compose.yaml -f compose.dev.yaml up --build   # full stack from source
docker compose up -d                             # end-user run (pulls ghcr.io/seybinrencir/pulsewatch)
```

Notes:
- Settings modules: `config.settings.dev` (default for `manage.py`, SQLite fallback), `test` (pytest), `prod` (Docker image). `DATABASE_URL` overrides the database everywhere.
- `makemessages` needs GNU gettext. If it is not installed locally, run it in the builder image: `docker build --target builder -t pulsewatch:builder -f docker/Dockerfile .` then `docker run --rm -v "$PWD:/src" -w /src -e SECRET_KEY=x -e DATABASE_URL=sqlite:////tmp/x.db pulsewatch:builder /opt/venv/bin/python manage.py makemessages ...`.
- The Dockerfile lives at `docker/Dockerfile`; the entrypoint is invoked via `sh` so it needs no executable bit.
- Tailwind CSS: the source is `static/src/app.css` (utilities in templates; only widget styles, shared components and dynamically built classes live there). `static/css/app.css` is a build output: never committed, built in the image (`css` stage, pinned CLI with checksum) and locally via the compose `css`/`css-watch` services. Classes must appear literally in templates or `static/js` to be generated; build them from parts (`badge-{{ x }}`) only for classes defined in `static/src/app.css`.
- Dark theme: the `dark:` variant applies under `data-theme="dark"` on `<html>` (the `theme` cookie, written by `static/js/theme.js` and read by `core/context_processors.py`) and, without a cookie, under the system's `prefers-color-scheme`. Every color utility in a template, and every component in `static/src/app.css`, has its `dark:` counterpart next to it.
- On the maintainer's Windows machine, Smart App Control blocks uv-managed Python builds. Use the system Python (`UV_PYTHON_PREFERENCE=only-system`) and call tools as `.venv\Scripts\python.exe -m <tool>`.

Run ruff, mypy and pytest before calling a task finished; if any is red, it is not finished.

## 8. Testing rules

| Layer | Tools | Covers |
| --- | --- | --- |
| Engine unit | pytest + respx | status, keyword, timeout classification; DNS answers and failures with a fake resolver; netguard IP rules (table-driven) |
| Models and services | pytest-django + factory_boy + time-machine | incident transitions, thresholds, retention task |
| Notifications | pytest + respx | email/webhook/Telegram payloads, HMAC signature, Telegram 429/4xx handling, token never in `last_error`, message rendered in `en` and `tr` |
| i18n | pytest-django | language switcher, user preference wins over `Accept-Language`, no missing `tr` entries |
| API | pytest-django + jsonschema | every address and role in `tests/test_roles.py`; every answer fits `openapi.yaml`; no secret in any answer; YAML export imports without changes |
| Integration | real PostgreSQL + Redis in CI | dispatcher and `SKIP LOCKED`; end to end: monitor → check → incident → notification |
| Security | bandit, pip-audit, Trivy, CodeQL | code, dependencies, image |

- Engine coverage at least 80%.
- Tests never hit the real network (no real Telegram calls).

## 9. Git, CI and releases

- Commit messages follow Conventional Commits (`feat:`, `fix:`, `chore:` ...), in English. Versioning follows SemVer.
- `ci.yml` (every PR): ruff → mypy → translation check → pytest → docker build. Nothing merges unless all are green.
- `security.yml` (every PR, weekly): pip-audit, Trivy, CodeQL. Bandit runs in `ci.yml`.
- `release.yml` (`v*` tag): `scripts/release_notes.py` checks tag, version and changelog → CI → multi-arch image → `ghcr.io/<user>/pulsewatch` (`<version>` + `latest`) → GitHub Release from CHANGELOG.
- Dependabot weekly, pre-commit (ruff).
- Do not commit, push or tag unless the user explicitly asks.

## 10. Docker rules

- One image, three roles: `web`, `worker`, `beat`. Plus PostgreSQL and Redis: 5 containers total.
- Multi-stage Dockerfile, Python slim, non-root user, no build tools in the final image, WhiteNoise, `HEALTHCHECK`, `compilemessages` at build time.
- Entrypoint: `web` runs `migrate` then gunicorn; `worker` and `beat` wait for the database.
- `depends_on` + `condition: service_healthy`. PostgreSQL and Redis expose no ports; only `web` publishes 8000.

## 11. Out of scope for v0.1

ICMP ping, React/Node.js, per-monitor Beat tasks, table partitioning, multi-user UI and roles, REST API, status pages, TCP/SSL/DNS monitoring, Discord/Slack, languages other than English and Turkish.

## 12. Roadmap and current phase

| Phase | Weeks | Scope | Done when |
| --- | --- | --- | --- |
| 1 — v0.0 Foundation | 1–2 | Repo, Django skeleton, compose (web + PostgreSQL), `/healthz`, first CI, `Monitor` model, i18n settings + `locale/` | Login page loads after `docker compose up`, CI green |
| 2 — v0.1-alpha | 3–4 | Engine HTTP + netguard, Monitor CRUD (HTMX), "Check now", result history, language switcher + user preference, Turkish translations for these screens | A real site is checked and its result listed, in English and Turkish |
| 3 — v0.1-beta | 5–6 | Redis, Celery worker + beat, dispatcher, incident state machine, dashboard | Checks keep running with the panel closed; incidents open and close |
| 4 — v0.1.0 | 7–8 | Email + webhook + **Telegram** notifications, retention, GHCR image, docs (incl. Telegram setup), SECURITY.md, full Turkish translation | A site going down sends a Telegram message; a newcomer installs it from the README in 5 minutes |
| v0.2 | 9–12 | TCP, SSL expiry, Discord/Slack, status pages, first-run wizard, charts | — |
| v0.3 | 13–16 | Multi-user + roles, REST API + tokens, YAML import/export, `/metrics` | — |
| v1.0 | later | Maintenance windows, DNS monitoring, stable API | Planned work opens no incident and sends no notification; DNS records are checked; `openapi.yaml` describes the API and every answer of the tests fits it |
| Frontend refresh | — | Dark theme (light/dark, system by default), a simpler, calmer look of the existing templates without new pages | Every page reads well in both themes; the theme survives a reload without flashing |

**Current phase: Frontend refresh** (started 2026-12-15). (Phase 1 done 2026-12-11, phase 2 done 2026-12-11, phase 3 done 2026-12-11, phase 4 done 2026-12-12 with the v0.1.0 release, v0.2 done 2026-12-14 with the v0.2.0 release, v0.3 done 2026-12-15 with the v0.3.0 release, v1.0 done 2026-12-15 with the v1.0.0 release.) Update this line when a phase meets its "done when" criterion.
