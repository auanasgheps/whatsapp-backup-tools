#!/bin/sh
set -eu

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
