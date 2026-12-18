#!/bin/sh
# Run from the installation root. Each version has its own non-movable Python environment.
set -eu
umask 077
payload=$(CDPATH='' cd -P "$(dirname "$0")" && pwd)
case "$*" in
    ""|--service|--prepare) ;;
    *) echo "사용법 · ./install.sh [--service]" >&2; exit 2 ;;
esac

# Use an existing uv when available. Otherwise install a verified copy only for YIA.
get_uv() {
    case "$(uname -s)-$(uname -m)" in
        Darwin-arm64)
            target=aarch64-apple-darwin
            expected=fd5de59c5e2bb987ee79ecfc4176973a0ad0befa8a8833e2dbf09a17678a6c21 ;;
        Darwin-x86_64)
            target=x86_64-apple-darwin
            expected=75e3ab5a3697d6dcc63c1a164d22e1737b7f3d14f81ee0a139eae6727f95def5 ;;
        Linux-aarch64)
            target=aarch64-unknown-linux-gnu
            expected=9c7ffc5ef480251577f6388ef1c09b5d717a61df5b23bdbd03ebf63ee9102767 ;;
        Linux-x86_64)
            target=x86_64-unknown-linux-gnu
            expected=0bfe1e1319fcf977189b2cae1e39de6525f9412714a580b5c6d209d03e7dceab ;;
        *) echo "지원하지 않는 CPU 또는 운영체제입니다." >&2; exit 2 ;;
    esac
    mkdir -p .tools
    temp=$(mktemp -d .tools/uv.XXXXXXXX)
    trap 'rm -rf "$temp"' EXIT
    curl -fsSL --proto '=https' --retry 3 --connect-timeout 15 --max-time 240 \
        "https://github.com/astral-sh/uv/releases/download/0.13.15/uv-$target.tar.gz" -o "$temp/uv.tar.gz"
    if command -v sha256sum >/dev/null; then
        actual=$(sha256sum "$temp/uv.tar.gz")
    else
        actual=$(shasum -a 256 "$temp/uv.tar.gz")
    fi
    [ "${actual%% *}" = "$expected" ] || { echo "uv SHA-256 검증 실패" >&2; exit 1; }
    tar -xzf "$temp/uv.tar.gz" -C "$temp" "uv-$target/uv"
    mv "$temp/uv-$target/uv" .tools/uv
    rm -rf "$temp"
    trap - EXIT
}

unset VIRTUAL_ENV PYTHONHOME PYTHONPATH
if [ ! -L current ] || [ ! -x "$payload/.venv/bin/yia" ] || [ "$*" = --prepare ]; then
    if [ -x .tools/uv ]; then uv="$PWD/.tools/uv"
    elif command -v uv >/dev/null; then uv=$(command -v uv)
    else get_uv; uv="$PWD/.tools/uv"
    fi
    UV_PROJECT_ENVIRONMENT="$payload/.venv" "$uv" sync --project "$payload" \
        --locked --no-dev --no-editable --python 3.12
fi
"$payload/.venv/bin/yia" --help >/dev/null
[ "$*" != --prepare ] || exit 0
exec "$payload/.venv/bin/python" -I "$payload/manage.py" install "$@"
