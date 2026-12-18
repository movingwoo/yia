#!/bin/sh
# Exercise only the shipped files. Never start Telegram or register a system service.
set -eu
[ "$#" -eq 1 ] || exit 2
tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT
tar -xzf "$1" -C "$tmp"
(
    cd "$tmp/yia"
    ./install.sh
    cmp LICENSE current/LICENSE
    test -f .env
    test -f config/persona.md
    test -f config/projects.toml
    test -f config/providers.toml
    printf '%s\n' 'local persona' > config/persona.md
    printf '%s\n' '# local overrides' >> .env
    ./install.sh
    grep -qx 'local persona' config/persona.md
    grep -qx '# local overrides' .env
    test -x .venv/lib/python3.12/site-packages/codex_cli_bin/bin/codex
    test -x .venv/lib/python3.12/site-packages/claude_agent_sdk/_bundled/claude
    .venv/bin/python -I -c '
import importlib.metadata, importlib.resources, json, pathlib
assert "v" + importlib.metadata.version("yia") == json.loads(pathlib.Path("current/release.json").read_text())["tag"]
assert importlib.metadata.metadata("yia")["License-Expression"] == "MIT"
assert importlib.resources.files("yia.storage").joinpath("001.sql").is_file()
'
    .venv/bin/yia sync-env --check
    if ./status.sh > status; then exit 1; else test "$?" = 1; fi
    grep -qx stopped status
    ./stop.sh
)
