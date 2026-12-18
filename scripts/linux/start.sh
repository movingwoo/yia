#!/bin/sh
set -eu
. "$(dirname "$0")/../service.sh"
require_os Linux

if find_systemd_unit; then
    change_unit start
    unit_status
else
    start_local
fi
