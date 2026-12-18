#!/bin/sh
set -u
umask 077
CDPATH='' cd "$(dirname "$0")/../.." || exit 0
. ./deploy/load-env.sh
load_yia_env || exit 0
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
