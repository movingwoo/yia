# Read literal KEY=value lines. Never evaluate the env file as a shell script.
load_yia_env() {
    if [ ! -e .env ] && [ -r data/tls/worker.json ]; then
        return 0
    fi
    if [ ! -f .env ] || [ ! -r .env ] || [ -L .env ]; then
        echo "Missing or invalid .env. Run .venv/bin/yia sync-env and check the file." >&2
        return 1
    fi
    cr=$(printf '\r')
    while IFS= read -r line || [ -n "$line" ]; do
        line=${line%"$cr"}
        # Ignore indentation only when identifying blank lines and comments.
        indent=${line%%[![:space:]]*}
        case "${line#"$indent"}" in
            ''|'#'*) continue ;;
        esac
        case "$line" in
            TELEGRAM_*=*|YIA_*=*|DISABLE_AUTOUPDATER=*|CLAUDE_CODE_OAUTH_TOKEN=*)
                case "${line%%=*}" in
                    *[!a-zA-Z0-9_]*) echo "Invalid .env key" >&2; return 1 ;;
                esac
                export "${line?}" || return 1 ;;
            *API_KEY=*|ANTHROPIC_AUTH_TOKEN=*|CLAUDE_CODE_USE_*=*) echo "Unexpected API configuration" >&2; return 1 ;;
            *) echo "Unexpected .env setting" >&2; return 1 ;;
        esac
    done < .env
}
