# Changelog

All notable changes to this project are documented here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/) and the project uses
[Semantic Versioning](https://semver.org/).

## [Unreleased]

### Fixed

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
