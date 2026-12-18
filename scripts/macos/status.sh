#!/bin/sh
set -eu
. "$(dirname "$0")/../service.sh"
require_os Darwin

# The LaunchAgent can stay loaded after the bot exits. Check YIA's own lock.
run_yia status
