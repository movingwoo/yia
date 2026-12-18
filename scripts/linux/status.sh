#!/bin/sh
set -eu
. "$(dirname "$0")/../service.sh"
require_os Linux

if find_systemd_unit; then
    unit_status
else
    run_yia status
fi
