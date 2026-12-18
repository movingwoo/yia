#!/bin/sh
set -eu
. "$(dirname "$0")/../service.sh"
require_os Darwin

if find_launch_agent; then
    check_stopped
    if agent_loaded; then
        launchctl kickstart "$job"
    else
        launchctl bootstrap "$domain" "$plist"
    fi
    wait_for_agent running
else
    start_local
fi
