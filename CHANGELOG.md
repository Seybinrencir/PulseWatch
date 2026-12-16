# Changelog

All notable changes to this project are documented here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/) and the project uses
[Semantic Versioning](https://semver.org/).

## [Unreleased]

### Fixed

- Setting `ALLOWED_HOSTS` to only the name or address of the server no longer makes the
  web container unhealthy, which kept the worker and beat from starting. `localhost` and
  `127.0.0.1` are now always allowed.

## [1.1.0] - 2026-12-16

### Added

- Dark theme. It follows the system setting until you choose one with the sun/moon button
  in the header; the choice is kept in a cookie.

### Changed

- A calmer look: the header stays at the top, the menu marks the open section, and cards,
  buttons and fields have softer corners.
- The README is shorter: what PulseWatch does, its features and how to install it. The
  development setup moved to CONTRIBUTING.md.

### Security

- The image installs the latest Debian security updates on top of its base image (among
  them the fix for CVE-2026-150246 in shadow-utils).

## [1.0.0] - 2026-12-15

### Added

- DNS monitors: a check looks up an A, AAAA, CNAME, MX, NS or TXT record through the DNS
  servers of the system, or through a server whose IP address you enter. With an expected
  answer, it also fails when none of the records is that value (cause "Unexpected DNS
  answer", `dns_mismatch`). In webhook messages, `host` is the name they look up, and `url`
  and `port` are `null`.
- Maintenance windows under **Maintenance** in the top bar, once or every week. Their
  monitors are not checked meanwhile, so planned work opens no incident, sends no
  notification and does not lower the uptime. The dashboard and the monitor pages show the
  maintenance, and status pages announce it up to 7 days ahead.
- `/api/v1/maintenance-windows/` to manage maintenance windows, and `in_maintenance` in the
  monitors of the API.
- A description of the API in OpenAPI 3.1, `pulsewatch/api/openapi.yaml`, also served at
  `/api/v1/openapi.json`. Version 1 of the API is stable from now on: it only gets new
  addresses, keys and codes. Every answer of the test suite is checked against it.
- The metric `pulsewatch_monitor_maintenance`.

### Changed

- Addresses under `/api/` that do not exist, and errors of the server there, answer with a
  JSON error (`not_found`, `server_error`) instead of an HTML page.

## [0.3.0] - 2026-12-15

### Added

- Users and roles. Viewers see everything but cannot change anything, editors manage the
  monitors, channels and status pages, and administrators also manage the users.
- A page on which administrators add users, change their role, lock them out, replace a
  forgotten password or delete them. New users get a temporary password and choose their own
  at the first login.
- An account page with your role, language and password. Click your name in the top bar.
- A REST API at `/api/v1/` for monitors, check results, incidents and notification channels.
  Programs use API tokens, which you create on your account page. A token acts with your role,
  so a viewer's token can only read.
- Export all monitors as a YAML file and import such a file, on the dashboard or through the API.
  An import shows what it changes before it saves anything, and never deletes a monitor.
- Prometheus metrics at `/metrics`, with an API token.

### Changed

- All users now share the monitors, channels and status pages; before, everyone saw only
  their own. Private status pages open without the link for everyone who is logged in.
- Superusers become administrators and all other users editors, so they keep what they could
  do. If you have more than one user, check the roles after the update.
- Deleting a user keeps the monitors, channels and status pages they have added. Before, these
  were deleted as well.
- Users are no longer part of the Django admin (`/admin/`), which is now open to
  administrators only.

### Fixed

- When a session has ended, a page that is still open now leads to the login. Before, the
  login page appeared inside the dashboard.
- On phones, wide tables no longer stretch the whole page.

## [0.2.0] - 2026-12-14

### Added

- TCP port monitors: a check opens a connection to a host and port.
- SSL certificate monitors: a check fails when the certificate expires in fewer days than you
  set (14 by default), has expired, is not trusted or belongs to another host. The dashboard
  shows the days left.
- Notifications to Discord and Slack, through the webhook of a channel.
- Webhook messages carry `host` and `port` in `monitor`. They are `null` for HTTP monitors;
  for TCP and SSL monitors `url` is `null` instead.
- Charts on the page of a monitor: the uptime on each of the last 90 days, and the response
  time over 24 hours, 7 days or 90 days with the outages marked.
- Status pages: people without an account see the state, the uptime and the recent incidents
  of the monitors you choose, but never their addresses or the cause of an outage. A page is
  public or needs a private link, which you can replace.
- First-run wizard: a new installation asks for the administrator account in the browser,
  then helps to add a monitor and a notification channel. `createsuperuser` still works.

### Changed

- Uptime is rounded down instead of to the nearest number: 100% now means that not one check
  failed.

### Fixed

- The dashboard could appear without its styles and menu when the browser took it from its
  cache, for example after reopening a closed tab.

### Security

- The cloud metadata address `fd00:ec2::254` is also blocked when it is written with a zone
  ID (`fd00:ec2::254%1`). This only affected installations that allow private targets.

## [0.1.0] - 2026-12-12

The first release.

### Added

- HTTP(S) checks with an expected status code, optional keyword, method, body and encrypted
  custom headers, every 30 seconds or more. "Check now" runs one right away.
- SSRF protection for every outgoing request: loopback, link-local and cloud metadata
  addresses are always blocked, private networks unless you allow them.
- Background checks with Celery and Redis, spread over time and safe to run twice.
- Incidents: a monitor goes down after a number of failures in a row and up again after a
  number of successes, both configurable. Pausing closes an open incident.
- Notifications by email, signed webhook and Telegram when a monitor goes down or recovers,
  in English or Turkish per channel. Failed messages are retried up to 5 times; "Send test
  notification" checks a channel.
- Dashboard with a state summary, open and recent incidents, and a page per monitor with its
  results, uptime and response time.
- Data retention: every night each finished day is summed up into daily statistics, and raw
  check results older than `PULSEWATCH_RETENTION_DAYS` (default 30) are deleted.
- English and Turkish interface, saved per user.
- Login rate limiting and a strict Content-Security-Policy.
- Installation with Docker Compose (web, worker, beat, PostgreSQL, Redis) from one non-root
  image for amd64 and arm64. `scripts/init-env.sh` generates the secrets.
