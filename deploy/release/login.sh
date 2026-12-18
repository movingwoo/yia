#!/bin/sh
set -eu
lib=.venv/lib/python3.12/site-packages
case "$*" in
    codex|"codex --device-auth")
        shift
        exec "$lib/codex_cli_bin/bin/codex" login "$@" ;;
    claude) exec "$lib/claude_agent_sdk/_bundled/claude" auth login ;;
    *) echo "사용법 · ./login.sh codex [--device-auth] 또는 ./login.sh claude" >&2; exit 2 ;;
esac
