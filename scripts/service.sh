# Shared by the Linux and macOS entry points. Resolve paths from the calling script.
umask 077
CDPATH='' cd -P "$(dirname "$0")/../.." || exit 2
# Releases keep mutable files two levels above app/vX.Y.Z.
if [ -f release.json ] && [ . -ef ../../current ]; then
    cd ../.. || exit 2
fi

fail() {
    echo "$*" >&2
    exit 2
}

[ "$#" -eq 0 ] || fail "사용법 · $0"

require_os() {
    [ "$(uname -s)" = "$1" ] || fail "$1 전용 스크립트입니다."
}

run_yia() {
    [ -x .venv/bin/yia ] || fail "저장소에서 uv sync --locked --python 3.12를 먼저 실행하세요."
    .venv/bin/yia "$1"
}

check_stopped() {
    if state=$(run_yia status); then
        echo "$state"
        exit 0
    else
        code=$?
        [ "$code" -eq 1 ] && [ "$state" = stopped ] || exit "$code"
    fi
}

start_local() {
    check_stopped
    . ./deploy/load-env.sh
    load_yia_env || exit 2
    run_yia start || {
        code=$?
        echo "YIA 기동 실패. runtime/yia.log를 확인하세요." >&2
        exit "$code"
    }
    run_yia status
}

stop_local() {
    run_yia stop
    echo stopped
}

find_systemd_unit() {
    command -v systemctl >/dev/null 2>&1 || return 1
    for scope in --system --user; do
        dir=$(systemctl "$scope" show -p WorkingDirectory --value yia.service 2>/dev/null) || continue
        [ -n "$dir" ] && [ "$dir" -ef . ] && return 0
    done
    return 1
}

change_unit() {
    if [ "$scope" = --system ] && [ "$(id -u)" != 0 ]; then
        sudo systemctl "$scope" "$1" yia.service
    else
        systemctl "$scope" "$1" yia.service
    fi
}

unit_status() {
    systemctl "$scope" --no-pager --lines=0 status yia.service
}

find_launch_agent() {
    domain="gui/$(id -u)"
    job="$domain/com.movingwoo.yia"
    plist="$HOME/Library/LaunchAgents/com.movingwoo.yia.plist"
    [ -f "$plist" ] || return 1
    dir=$(plutil -extract WorkingDirectory raw -o - "$plist") || fail "LaunchAgent 설정을 확인하세요."
    [ "$dir" -ef . ]
}

agent_loaded() {
    launchctl print "$job" >/dev/null 2>&1
}

wait_for_agent() {
    # bootstrap and bootout can return before the child acquires or releases the lock.
    attempts=0
    while [ "$attempts" -lt 20 ]; do
        state=$(run_yia status) || [ "$?" -eq 1 ] || exit 2
        case "$state" in
            "$1"|"$1 "*) echo "$state"; return 0 ;;
        esac
        attempts=$((attempts + 1))
        sleep 0.5
    done
    fail "YIA 상태 전환 지연. runtime/yia.log를 확인하세요."
}
