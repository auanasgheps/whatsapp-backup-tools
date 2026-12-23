#!/bin/sh
set -eu

# Drop privileges from root to PUID:PGID (default 1000:1000) before running any command.
# Skipped when already non-root (e.g. --user) or after re-exec.
if [ "$(id -u)" -eq 0 ] && [ "${_WAB_PRIV_DROPPED:-0}" != "1" ]; then
    puid="${PUID:-1000}"
    pgid="${PGID:-1000}"
    case "$puid" in
        ''|*[!0-9]*)
            echo "ERROR: Invalid PUID '$puid' (expected a non-negative integer)." >&2
            exit 1
            ;;
    esac
    case "$pgid" in
        ''|*[!0-9]*)
            echo "ERROR: Invalid PGID '$pgid' (expected a non-negative integer)." >&2
            exit 1
            ;;
    esac
    if [ "$puid" -ne 0 ]; then
        if [ -z "${HOME:-}" ] || [ "${HOME:-}" = "/root" ]; then
            export HOME="/home/wab"
        fi
        if [ "$HOME" = "/home/wab" ] && [ -d "/home/wab" ]; then
            chown "$puid:$pgid" /home/wab
        fi
    fi
    export _WAB_PRIV_DROPPED=1
    exec setpriv --reuid="$puid" --regid="$pgid" --clear-groups "$0" "$@"
fi

# Backwards compatibility: if the first argument is an explicit command
# (does not start with '-'), execute it directly.
if [ "$#" -gt 0 ] && [ "${1#-}" = "$1" ]; then
    exec "$@"
fi

mode="${WAB_MODE:-viewer}"

case "$mode" in
    viewer)
        archive_dir="${WAB_ARCHIVE_DIR:-/archive}"
        port="${WAB_PORT:-5000}"
        exec wab-viewer "$archive_dir" --host 0.0.0.0 --port "$port" --no-browser "$@"
        ;;
    archiver|archive)
        config_path="${WAB_CONFIG:-/config/config.toml}"
        if [ "$#" -eq 0 ] && [ ! -f "$config_path" ]; then
            config_dir="$(dirname "$config_path")"
            example_path="$config_dir/example-config.toml"
            if [ -d "$config_dir" ] && [ -w "$config_dir" ]; then
                python3 -c '
import sys
from wab_archiver.main import _EXAMPLE_CONFIG
with open(sys.argv[1], "w", encoding="utf-8") as f:
    f.write(_EXAMPLE_CONFIG)
' "$example_path"
                echo "No config found at $config_path."
                echo "Generated $example_path — edit it, rename it to $(basename "$config_path"), and re-run."
                exit 1
            fi
            echo "ERROR: Config file not found at $config_path (and $config_dir is not writable)." >&2
            echo "Mount a config file at $config_path or pass CLI flags directly." >&2
            exit 1
        fi
        if [ -f "$config_path" ]; then
            export WAB_CONFIG="$config_path"
        fi
        exec wab-archiver "$@"
        ;;
    *)
        echo "ERROR: Unknown WAB_MODE '$mode'. Expected 'viewer' or 'archiver' (or 'archive')." >&2
        exit 1
        ;;
esac
