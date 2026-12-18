#!/bin/sh
set -eu
. "$(dirname "$0")/../service.sh"
require_os Darwin

if find_launch_agent && agent_loaded; then
    launchctl bootout "$job"
    wait_for_agent stopped
else
    stop_local
fi
