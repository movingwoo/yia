#!/bin/sh
# Read literal KEY=value lines. Never evaluate the env file as a shell script.
set -u
umask 077
cd "$(dirname "$0")/../.." || exit 0
env_file=.env
if [ ! -r "$env_file" ]; then
  if [ ! -r data/tls/worker.json ]; then
    echo "Missing .env. Run .venv/bin/yia sync-env and fill in the required settings." >&2
    exit 0
  fi
  env_file=/dev/null
fi
while IFS= read -r line || [ -n "$line" ]; do
  case "$line" in
    ''|'#'*) continue ;;
    TELEGRAM_*=*|YIA_*=*|DISABLE_AUTOUPDATER=*|CLAUDE_CODE_OAUTH_TOKEN=*) export "$line" || exit 0 ;;
    *API_KEY=*|ANTHROPIC_AUTH_TOKEN=*|CLAUDE_CODE_USE_*=*) echo "Unexpected API configuration" >&2; exit 0 ;;
    *) echo "Unexpected .env setting" >&2; exit 0 ;;
  esac
done < "$env_file"
export PATH="$HOME/.local/bin:/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin"
.venv/bin/yia run &
pid=$!
trap 'kill -TERM "$pid" 2>/dev/null; wait "$pid"; exit 0' TERM INT
wait "$pid"
code=$?
case "$code" in
  2|3) exit 0 ;;
  *) exit "$code" ;;
esac
