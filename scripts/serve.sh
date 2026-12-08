#!/usr/bin/env bash
# Starts `lgagent serve`. Reads LG_HOST, LG_PORT, LG_PUBLIC_URL and passes them on;
# LG_ROOT, LG_GUARD_MODEL and LG_ALLOW_PRIVATE_URLS are read by the app from the environment.
set -euo pipefail

cd "$(dirname "$0")/.."

env_file="${LG_ENV_FILE:-.env}"
if [[ -f "$env_file" ]]; then
  set -a
  source "$env_file"
  set +a
fi

host="${LG_HOST:-127.0.0.1}"
port="${LG_PORT:-8000}"
args=(--host "$host" --port "$port")
if [[ -n "${LG_PUBLIC_URL:-}" ]]; then
  args+=(--public-url "$LG_PUBLIC_URL")
fi

exec uv run lgagent serve "${args[@]}"
