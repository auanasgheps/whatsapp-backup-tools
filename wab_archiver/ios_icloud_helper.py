"""Deprecated compatibility shim for ``wab_archiver.ios_icloud_helper``.

Use ``wab-helper icloud-backup`` (or standalone ``python3 wab-helper.pyz icloud-backup``)
instead. This shim re-exports the public API from ``wab_helper.icloud`` and will be
removed in a future release.
"""

from __future__ import annotations

import sys

from wab_helper.icloud import (
    BackupCandidate,
    CollectedFile,
    FileSnapshot,
    HelperError,
    PlaceholderInfo,
    check_free_space,
    copy_and_verify_backup,
    default_output_dir,
    discover_backups,
    ensure_macos,
    format_bytes,
    format_header,
    is_icloud_placeholder,
    is_ignored_entry,
    materialize_backup,
    parse_icloud_placeholder,
    print_next_steps,
    prompt_output_dir,
    run_interactive,
    select_candidate,
    snapshot_backup_dir,
    trigger_brctl_download,
)
from wab_helper.icloud import main as _icloud_main

_DEPRECATION_MESSAGE = (
    "WARNING: 'python3 -m wab_archiver.ios_icloud_helper' is deprecated and will be "
    "removed in a future release.\n"
    "Use 'wab-helper icloud-backup' (or standalone 'python3 wab-helper.pyz icloud-backup') instead."
)


def main() -> int:
    """Emit a deprecation notice and delegate to ``wab_helper.icloud.main``."""
    print(_DEPRECATION_MESSAGE, file=sys.stderr)
    return _icloud_main()


__all__ = [
    "BackupCandidate",
    "CollectedFile",
    "FileSnapshot",
    "HelperError",
    "PlaceholderInfo",
    "check_free_space",
    "copy_and_verify_backup",
    "default_output_dir",
    "discover_backups",
    "ensure_macos",
    "format_bytes",
    "format_header",
    "is_icloud_placeholder",
    "is_ignored_entry",
    "main",
    "materialize_backup",
    "parse_icloud_placeholder",
    "print_next_steps",
    "prompt_output_dir",
    "run_interactive",
    "select_candidate",
    "snapshot_backup_dir",
    "trigger_brctl_download",
]

if __name__ == "__main__":
    raise SystemExit(main())
