#!/usr/bin/env bash
# Starts the engine (scripts/serve.sh) and the playground dev server together. Reads the same variables as serve.sh, plus LG_WEB_PORT.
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
web_port="${LG_WEB_PORT:-5174}"

bash scripts/serve.sh &
backend=$!
trap 'kill "$backend" 2>/dev/null || true' EXIT

cd playground
LGAGENT_URL="http://$host:$port" pnpm exec vite --port "$web_port" --strictPort
