# Security policy

## Reporting a vulnerability

Please do not open a public issue for a security problem.

Use **Report a vulnerability** on the repository's [Security tab](https://github.com/Seybinrencir/pulsewatch/security). Only the maintainer can read the report. Describe what an attacker can do, how to reproduce it and which version you use. Do not include real bot tokens, passwords or your `.env`.

PulseWatch is maintained by one person in their spare time. You can expect a first answer within a week. Once a fix is released, the problem is described in a public advisory, and you are credited if you want to be.

## Supported versions

Only the latest release gets security fixes.

## What PulseWatch protects against

- **Requests to internal addresses (SSRF).** Checks and notifications never reach loopback, link-local or cloud metadata addresses. Private networks are blocked unless you allow them in `.env`. Each redirect of a check is verified again; notifications do not follow redirects. A DNS server that you enter for a DNS monitor must be an IP address and is checked the same way.
- **Leaked database.** Custom monitor headers and channel settings (bot tokens, webhook URLs and secrets) are encrypted with `FERNET_KEY`. Passwords are stored as hashes.
- **Password guessing.** After 5 failed logins for a username from one address, further attempts are refused for 5 minutes.
- **Too many rights.** Viewers cannot change anything, and only administrators manage users. A locked user or one with a new password is logged out everywhere. Temporary passwords are shown once and have to be replaced at the first login.
- **Lost API tokens.** A token is shown once and stored as a hash. It acts with the current role of its user, so a viewer's token can only read, and locking or deleting the user deletes it. The API takes only tokens, never the login cookie, so other websites cannot use your session through it.
- **Secrets in exports.** The API, YAML exports and `/metrics` never contain the values of custom headers or the settings of notification channels. Metrics do not contain URLs or hosts either.
- **Script injection.** A strict Content-Security-Policy allows no inline scripts and no other hosts.
- **Talkative status pages.** Visitors see the names, states and times of the monitors you choose, and the titles and times of their maintenance windows, never URLs, hosts or error details. A private page opens only with its link or for logged-in users. The link's token is stored as a hash, and it is sent so that it does not appear in access logs.

## What you need to take care of

- Create the administrator account right after the first start. Until then, whoever opens PulseWatch first can do it.
- Keep `.env` private and back it up separately from the database. Without `FERNET_KEY`, the encrypted settings cannot be recovered.
- Use HTTPS if PulseWatch is reachable from the internet: put a reverse proxy in front of it and set `SECURE_COOKIES=true`, `CSRF_TRUSTED_ORIGINS` and `TRUSTED_PROXY_COUNT` in `.env`.
- Give the roles editor and administrator only to people you trust, especially with `PULSEWATCH_ALLOW_PRIVATE_TARGETS=true`. They can make the server send requests, and by changing the address of a monitor they can send its saved custom headers to a server of their own. Viewers cannot do that, but they see the whole address of every monitor, so put passwords and tokens into custom headers instead.
- Treat API tokens like passwords: send them only over HTTPS and delete those that you no longer use.
- Install updates: `docker compose pull && docker compose up -d`.
