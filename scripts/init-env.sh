#!/bin/sh
# Create .env from .env.example with freshly generated secrets.
# Usage: sh scripts/init-env.sh [env-file] [example-file]
set -eu

env_file="${1:-.env}"
example_file="${2:-.env.example}"

if [ -e "$env_file" ]; then
  echo "$env_file already exists; refusing to overwrite it." >&2
  exit 1
fi
if [ ! -f "$example_file" ]; then
  echo "$example_file not found." >&2
  exit 1
fi
if ! command -v openssl >/dev/null 2>&1; then
  echo "openssl is required to generate secrets." >&2
  exit 1
fi

secret_key="$(openssl rand -base64 48 | tr -d '\n/+=')"
# A Fernet key is 32 random bytes, URL-safe base64 encoded.
fernet_key="$(openssl rand -base64 32 | tr '+/' '-_' | tr -d '\n')"
postgres_password="$(openssl rand -hex 24)"

umask 077
sed \
  -e "s|^SECRET_KEY=.*|SECRET_KEY=${secret_key}|" \
  -e "s|^FERNET_KEY=.*|FERNET_KEY=${fernet_key}|" \
  -e "s|^POSTGRES_PASSWORD=.*|POSTGRES_PASSWORD=${postgres_password}|" \
  "$example_file" > "$env_file"

echo "Wrote $env_file with new secrets."
