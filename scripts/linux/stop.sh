#!/bin/sh
set -eu
. "$(dirname "$0")/../service.sh"
require_os Linux

if find_systemd_unit; then
    change_unit stop
    echo stopped
else
    stop_local
fi
