# PulseWatch

PulseWatch is a self-hosted uptime monitor. It checks your websites, APIs and servers at regular intervals and lets you know when one of them goes down, and again when it is back up.

It runs on your own server with Docker. Your data stays there, and PulseWatch needs no outside service.

## Features

- **Checks:** websites and APIs (status code, or a word that must be on the page), TCP ports, SSL certificate expiry and DNS records, as often as every 30 seconds.
- **Notifications:** email, webhook, Telegram, Discord and Slack. You get one message when a service goes down and one when it recovers.
- **Incidents and history:** every outage is recorded. Charts show uptime and response times for the last 90 days.
- **Status pages:** show others which of your services are up, either publicly or through a private link.
- **Maintenance windows:** planned work raises no alarm and does not count as downtime.
- **Team accounts:** administrators, editors and read-only viewers.
- **API:** manage monitors with a REST API or as a YAML file. Prometheus metrics are at `/metrics`.
- **Safe by default:** secrets are stored encrypted, and checks cannot reach your internal network unless you allow it.
- **Interface:** English or Turkish, light or dark theme.
- **Hardware:** runs on amd64 and arm64 machines, such as a Raspberry Pi.

## Installation

You need a server with [Docker](https://docs.docker.com/engine/install/) and Docker Compose.

```bash
mkdir pulsewatch && cd pulsewatch
curl -O https://raw.githubusercontent.com/Seybinrencir/pulsewatch/main/compose.yaml
curl -O https://raw.githubusercontent.com/Seybinrencir/pulsewatch/main/.env.example
curl -O https://raw.githubusercontent.com/Seybinrencir/pulsewatch/main/scripts/init-env.sh
sh init-env.sh            # creates .env with generated secrets
docker compose up -d
```

Then open <http://localhost:8000>:

1. Create the administrator account right away: the first person to open a new installation gets it.
2. A short wizard helps you add your first monitor and a notification channel.

### Settings

All settings are in `.env`. [`.env.example`](.env.example) explains each one. Run `docker compose up -d` again after a change.

- **On a server:** put its name or address into `ALLOWED_HOSTS`. `localhost` and `127.0.0.1` stay allowed.
- **With HTTPS:** put a reverse proxy such as Caddy or Nginx in front of PulseWatch, and set:

  ```bash
  ALLOWED_HOSTS=status.example.com
  CSRF_TRUSTED_ORIGINS=https://status.example.com
  SECURE_COOKIES=true
  TRUSTED_PROXY_COUNT=1
  ```

- **Email notifications:** set your mail server with the `EMAIL_*` settings.
- **Services in your own network:** set `PULSEWATCH_ALLOW_PRIVATE_TARGETS=true`, or list the allowed addresses in `PULSEWATCH_TARGET_ALLOWLIST`.

### Telegram notifications

1. In Telegram, open [@BotFather](https://t.me/BotFather), send `/newbot` and copy the bot token.
2. Send any message to your new bot, or add it to your group.
3. Open `https://api.telegram.org/bot<TOKEN>/getUpdates`, with your token in place of `<TOKEN>`. Your chat ID is the `id` number inside `"chat"`.
4. In PulseWatch, add a **Telegram** channel with the token and the chat ID, then press **Send test notification**.

The forms for the other channels explain their own setup.

### Updating and backups

Update with:

```bash
docker compose pull && docker compose up -d
```

Back up the database, and keep a copy of `.env` somewhere safe. Without the `FERNET_KEY` in `.env`, stored secrets such as bot tokens cannot be read.

```bash
docker compose exec -T db pg_dump -U pulsewatch -Fc pulsewatch > pulsewatch.dump
```
