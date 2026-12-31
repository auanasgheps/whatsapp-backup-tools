"""Command-line argument parsing and validation for wab_archiver."""

from __future__ import annotations

import argparse
import logging
import os
import sys
from datetime import date

from . import export_importer, ios_e2e_reader, ping
from .config_templates import (
    _VALID_CONFIG_KEYS,
    _generate_config,
    _load_toml,
)


def _get_version() -> str:
    try:
        from importlib.metadata import version as _pkg_version

        return _pkg_version("whatsapp-backup-tools")
    except Exception:
        import tomllib
        from pathlib import Path

        root = Path(__file__).resolve().parents[1]
        return tomllib.loads((root / "pyproject.toml").read_text())["project"]["version"]


_KNOWN_COMMANDS = frozenset({"archive", "restore", "config", "update-metadata"})


def _inject_default_archive_command():
    """
    Inject 'archive' as the default subcommand when the user passes flags
    directly without specifying a subcommand (e.g. wab-archiver --wa-root … -o …).
    """
    if len(sys.argv) > 1 and sys.argv[1] in ("-h", "--help", "--version"):
        return
    if len(sys.argv) == 1 or sys.argv[1] not in _KNOWN_COMMANDS:
        sys.argv.insert(1, "archive")


def parse_args() -> argparse.Namespace:
    """Parse and validate command-line arguments."""
    _script_dir = os.path.dirname(os.path.abspath(__file__))
    _cwd = os.getcwd()

    # Pre-scan for --config before argparse runs (it may appear anywhere).
    _config_path = None
    for _i, _arg in enumerate(sys.argv[1:], 1):
        if _arg.startswith("--config="):
            _config_path = _arg[len("--config=") :]
            break
        if _arg == "--config" and _i < len(sys.argv) - 1:
            _config_path = sys.argv[_i + 1]
            break

    # Fall back to WAB_CONFIG if --config was not passed on the CLI.
    if _config_path is None:
        _env_config = os.environ.get("WAB_CONFIG", "").strip()
        if _env_config:
            _config_path = _env_config

    # Auto-detect config.toml (skip for the 'config' subcommand).
    _is_config_cmd = len(sys.argv) > 1 and sys.argv[1] == "config"
    if _config_path is None and not _is_config_cmd:
        _candidates = []
        for d in dict.fromkeys([_script_dir, _cwd]):
            p = os.path.join(d, "config.toml")
            if os.path.isfile(p):
                _candidates.append(p)

        if len(_candidates) == 1:
            answer = (
                input(f"Found config.toml at {_candidates[0]} — use it? [Y/n] ").strip().lower()
            )
            if answer in ("", "y", "yes"):
                _config_path = _candidates[0]
        elif len(_candidates) > 1:
            print(
                "ERROR: Multiple config files found — specify one with --config:", file=sys.stderr
            )
            for p in _candidates:
                print(f"  {p}", file=sys.stderr)
            sys.exit(1)

    # Load and validate config.
    _config = {}
    if _config_path:
        if not _config_path.endswith(".toml"):
            print(
                f"ERROR: Config file must be a .toml file, got: {_config_path}",
                file=sys.stderr,
            )
            sys.exit(1)
        _config = _load_toml(_config_path)
        _unknown = set(_config) - _VALID_CONFIG_KEYS
        if _unknown:
            print(
                f"ERROR: Unknown key(s) in config file {_config_path}:\n"
                + "\n".join(f"  {k}" for k in sorted(_unknown))
                + "\n  Check for typos. Valid keys: "
                + ", ".join(sorted(_VALID_CONFIG_KEYS)),
                file=sys.stderr,
            )
            sys.exit(1)
        if "since" in _config:
            _since_val = _config["since"]
            if isinstance(_since_val, date):
                _config["since"] = _since_val.isoformat()
            elif not isinstance(_since_val, str):
                print(
                    f"ERROR: 'since' in config must be a quoted date string "
                    f'(e.g. since = "2024-01-01"), got {type(_since_val).__name__}',
                    file=sys.stderr,
                )
                sys.exit(1)
        if "wa_root" in _config:
            _wa_val = _config.pop("wa_root")
            if isinstance(_wa_val, str):
                _config["wa_roots"] = [_wa_val]
            elif isinstance(_wa_val, list):
                _config["wa_roots"] = _wa_val
            else:
                print(
                    f"ERROR: 'wa_root' in config must be a string or list of strings, "
                    f"got {type(_wa_val).__name__}",
                    file=sys.stderr,
                )
                sys.exit(1)
        for _list_key in ("import_zip", "me", "extra_marker", "extra_attached"):
            if _list_key in _config:
                _val = _config[_list_key]
                if isinstance(_val, str):
                    _config[_list_key] = [_val]
                elif isinstance(_val, list) and all(isinstance(x, str) for x in _val):
                    _config[_list_key] = _val
                else:
                    print(
                        f"ERROR: '{_list_key}' in config must be a string or list of strings, "
                        f"got {type(_val).__name__}",
                        file=sys.stderr,
                    )
                    sys.exit(1)

    # Inject default subcommand so flags can be passed without typing 'archive'.
    _inject_default_archive_command()

    # -------------------------------------------------------------------------
    # Build parser
    # -------------------------------------------------------------------------
    parser = argparse.ArgumentParser(
        prog="wab-archiver",
        description="Archive WhatsApp media into a structured folder hierarchy.",
    )
    parser.add_argument(
        "--version", action="version", version=f"WhatsApp Backup Tools - Archiver v{_get_version()}"
    )

    subs = parser.add_subparsers(dest="command", metavar="command")
    subs.required = True

    # --- archive (default command) ---
    archive_p = subs.add_parser(
        "archive",
        help="Build or update an archive from a source (default command).",
        description=("Archive WhatsApp media from an Android device, iOS backup, or via ADB."),
    )
    archive_p.add_argument(
        "--wa-root",
        dest="wa_roots",
        action="append",
        default=None,
        metavar="PATH",
        help="Root path of WhatsApp folder on disk "
        "(Android: folder containing Media/; "
        "iOS pre-extracted: AppDomainGroup folder; "
        "iOS E2E: collected iCloud backup folder). "
        "Repeat to search multiple source folders (Android only).",
    )
    archive_p.add_argument(
        "--ios-backup",
        dest="ios_backup",
        default=None,
        metavar="PATH",
        help="Path to iPhone backup directory (contains Manifest.db). "
        "Also supplies system AddressBook.sqlitedb when paired with an iOS E2E --wa-root.",
    )
    archive_p.add_argument(
        "--from-adb",
        dest="from_adb",
        action="store_true",
        help="Pull msgstore and contacts from a connected Android device via ADB.",
    )
    archive_p.add_argument(
        "--msgstore",
        default=None,
        metavar="PATH",
        help="Path to msgstore.db[.crypt15], ChatStorage.sqlite, or a folder containing it "
        "(auto-detected from --wa-root if omitted).",
    )
    archive_p.add_argument(
        "--e2e-key",
        dest="e2e_key",
        default=None,
        metavar="KEY",
        help="64-character hexadecimal E2E decryption key for encrypted msgstore.db.crypt15 or iOS E2E iCloud backup.",
    )
    archive_p.add_argument(
        "-c",
        "--contacts",
        default=None,
        metavar="PATH",
        help="Path to an existing contacts file (e.g. wa_contacts exported via ADB, or a phone,name CSV). "
        "Auto-extracted when using --from-adb.",
    )
    archive_p.add_argument(
        "--ios-password",
        dest="ios_password",
        default=None,
        metavar="PASSWORD",
        help="Password for an encrypted iPhone backup.",
    )
    archive_p.add_argument(
        "--ios-contacts",
        dest="ios_contacts",
        default=None,
        metavar="PATH",
        help="Path to ContactsV2.sqlite from an iOS backup "
        "(optional; auto-extracted from --ios-backup if omitted).",
    )
    archive_p.add_argument(
        "--business",
        action="store_true",
        help="Target WhatsApp Business instead of the regular app. "
        "Affects the ADB pull path (Android) and backup domain (iOS).",
    )
    archive_p.add_argument(
        "--account",
        dest="account",
        default="primary",
        metavar="ACCOUNT",
        help="WhatsApp account to archive: 'primary' (default), 'secondary' (auto-detect), "
        "or an explicit account folder ID (UUID on iOS, directory ID on Android).",
    )
    archive_p.add_argument(
        "--pull-media",
        dest="pull_media",
        action="store_true",
        help="Pull WhatsApp media files from the device via ADB. "
        "Only valid with --from-adb. Requires --staging.",
    )
    archive_p.add_argument(
        "--staging",
        dest="staging",
        default=None,
        metavar="PATH",
        help="Persistent local folder where ADB-pulled media is stored. "
        "Acts as a permanent copy of phone storage and wa_root; "
        "files are copied to output and never deleted. Required with --pull-media.",
    )
    archive_p.add_argument(
        "-o",
        "--output",
        default=None,
        metavar="PATH",
        help="Output root folder for the archive.",
    )
    archive_p.add_argument(
        "-l",
        "--log",
        default=None,
        metavar="PATH",
        help="Log file path (default: <output>/wab-archiver.log).",
    )
    archive_p.add_argument(
        "--timezone",
        default=None,
        metavar="TZ",
        help="IANA timezone for year folders and report timestamps "
        "(e.g. Europe/Rome, America/New_York, UTC). "
        "Default: machine local time. "
        "Windows users: requires pip install tzdata.",
    )
    archive_p.add_argument(
        "--config",
        default=None,
        metavar="PATH",
        help="Path to a TOML config file. "
        "Auto-detected as config.toml in the script folder or cwd if present.",
    )
    archive_p.add_argument(
        "--dry-run",
        action="store_true",
        help="Simulate the run without copying any files.",
    )
    archive_p.add_argument(
        "--limit",
        type=int,
        default=None,
        metavar="N",
        help="Limit how many media items to process (useful for quick test runs, e.g. --limit 250).",
    )
    archive_p.add_argument(
        "--since",
        default=None,
        metavar="DATE",
        help="Only archive media from messages sent or received on or after this date (YYYY-MM-DD). Combines with --limit.",
    )
    archive_p.add_argument(
        "--link-duplicates",
        action="store_true",
        dest="link_duplicates",
        default=False,
        help="Hardlink duplicate media files across chats instead of copying bytes.",
    )
    archive_p.add_argument(
        "-P",
        "--preserve-deleted",
        action="store_true",
        dest="preserve_deleted",
        default=False,
        help="Preserve messages deleted or revoked on device into preserved_messages.db.",
    )
    archive_p.add_argument(
        "--exif-timestamps",
        action="store_true",
        dest="exif_timestamps",
        default=False,
        help="Write WhatsApp message timestamps to media EXIF/metadata headers (disabled by default).",
    )
    archive_p.add_argument(
        "--archive-orphans",
        action="store_true",
        dest="archive_orphans",
        default=False,
        help="Android only: copy unreferenced media files from WhatsApp/Media into <output>/_Orphaned/ "
        "(excluding cache/system/sticker folders) and write orphaned_media_report.csv.",
    )
    archive_p.add_argument(
        "--import-zip",
        dest="import_zip",
        action="append",
        default=None,
        metavar="PATH",
        help="Import one or more WhatsApp 'Export chat' .zip files (or directories containing .zip files) "
        "into preserved_messages.db and standard archive media folders. Repeat to specify multiple paths.",
    )
    archive_p.add_argument(
        "--me",
        dest="me",
        action="append",
        default=None,
        metavar="NAME_OR_PHONE",
        help="Required with --import-zip: your sender name or phone number as shown in the export. "
        "Repeat if it varies across exports.",
    )
    archive_p.add_argument(
        "--date-order",
        dest="date_order",
        choices=export_importer.VALID_DATE_ORDERS,
        default=None,
        help="Override date order inference for --import-zip when dates are ambiguous (dmy, mdy, ymd).",
    )
    archive_p.add_argument(
        "--chat-title",
        dest="chat_title",
        default=None,
        metavar="NAME",
        help="Override the derived chat title when importing a single export ZIP.",
    )
    archive_p.add_argument(
        "--group",
        dest="group",
        action="store_true",
        default=False,
        help="Force group chat classification when importing an export ZIP.",
    )
    archive_p.add_argument(
        "--extra-marker",
        dest="extra_marker",
        action="append",
        default=None,
        metavar="TEXT",
        help="Additional exact omitted-media marker line for --import-zip (repeatable).",
    )
    archive_p.add_argument(
        "--extra-attached",
        dest="extra_attached",
        action="append",
        default=None,
        metavar="PATTERN",
        help="Additional attached-file template (with %%s/%%@) or regex with 1 capture group for --import-zip (repeatable).",
    )
    archive_p.add_argument(
        "--merge-into",
        dest="merge_into",
        default=None,
        metavar="CHAT_ID",
        help="Explicitly merge a single older export ZIP into an existing live chat_id "
        "(enforces the Strict Prepend Gate: export must end >24h before live chat starts).",
    )
    archive_p.add_argument(
        "--no-merge",
        dest="no_merge",
        action="store_true",
        default=False,
        help="Always import export ZIP(s) as standalone chats without merging into live chats.",
    )
    archive_p.add_argument(
        "--ping-url",
        dest="ping_url",
        default=None,
        metavar="URL",
        help="When the run ends, GET this push URL to report success or failure "
        "(Uptime Kuma or Healthchecks.io). Only the status is sent. Skipped on --dry-run.",
    )
    archive_p.add_argument(
        "--ping-format",
        dest="ping_format",
        choices=tuple(ping.PING_FORMATS),
        default="uptime-kuma",
        metavar="FORMAT",
        help="Push endpoint format for --ping-url: 'uptime-kuma' (default) or 'healthchecks' (Healthchecks.io).",
    )
    archive_p.add_argument(
        "-v",
        "--debug",
        "--verbose",
        action="store_true",
        dest="debug",
        default=False,
        help="Enable debug logging in the log file (default: false, INFO level).",
    )
    # Apply config defaults to the archive subparser.
    archive_p.set_defaults(**_config)

    # --- restore ---
    restore_p = subs.add_parser(
        "restore",
        help="Offline local reconstruction of Media/ and Databases/msgstore.db (Android only).",
        description=(
            "Reconstruct the original Android WhatsApp Media/ folder tree and "
            "Databases/msgstore.db locally inside the archive directory without requiring ADB "
            "or a connected device. To push specific or filtered media directly back onto a "
            "connected Android phone via ADB, use 'wab-sweeper restore' instead."
        ),
    )
    restore_p.add_argument(
        "-o",
        "--output",
        default=None,
        metavar="PATH",
        help="Path to the archive to restore.",
    )
    restore_p.add_argument(
        "-l",
        "--log",
        default=None,
        metavar="PATH",
        help="Log file path.",
    )
    restore_p.add_argument(
        "-v",
        "--debug",
        "--verbose",
        action="store_true",
        dest="debug",
        default=False,
        help="Enable debug logging in the log file (default: false, INFO level).",
    )
    restore_p.add_argument(
        "--dry-run",
        action="store_true",
        help="Simulate the restore without copying any files.",
    )
    restore_p.add_argument(
        "--config",
        default=None,
        metavar="PATH",
        help="Path to a TOML config file.",
    )
    _restore_config = {k: v for k, v in _config.items() if k in ("output", "log", "debug")}
    restore_p.set_defaults(**_restore_config)

    # --- update-metadata ---
    update_meta_p = subs.add_parser(
        "update-metadata",
        help="Retroactively inject EXIF and container metadata into previously archived media.",
        description=(
            "Scan .wa_media_archiver.db and inject EXIF tags (JPEGs), container creation "
            "timestamps (MP4/MOV/3GP/M4A), and OpusTags DATE comments (voice notes .opus/.ogg) "
            "into previously archived media in the output folder."
        ),
    )
    update_meta_p.add_argument(
        "-o",
        "--output",
        default=None,
        metavar="PATH",
        help="Path to the output archive folder containing .wa_media_archiver.db.",
    )
    update_meta_p.add_argument(
        "--timezone",
        default=None,
        metavar="TZ",
        help="Timezone for local EXIF timestamps (e.g. Europe/Berlin).",
    )
    update_meta_p.add_argument(
        "--config",
        default=None,
        metavar="PATH",
        help="Path to a TOML config file.",
    )
    update_meta_p.add_argument(
        "--dry-run",
        action="store_true",
        help="Simulate the update without modifying any files.",
    )
    update_meta_p.add_argument(
        "--force",
        action="store_true",
        help="Re-evaluate all media files even if already marked as stamped.",
    )
    update_meta_p.add_argument(
        "-l",
        "--log",
        default=None,
        metavar="PATH",
        help="Path to custom log file.",
    )
    update_meta_p.add_argument(
        "-v",
        "--verbose",
        dest="debug",
        action="store_true",
        help="Enable debug logging.",
    )
    _update_meta_config = {
        k: v for k, v in _config.items() if k in ("output", "log", "debug", "timezone")
    }
    update_meta_p.set_defaults(**_update_meta_config)

    # --- config ---
    config_p = subs.add_parser("config", help="Manage configuration.")
    config_p.add_argument(
        "action",
        choices=["generate"],
        help="generate: write example-config.toml to the current working folder.",
    )
    config_p.add_argument(
        "platform",
        nargs="?",
        choices=["android", "ios", "zip"],
        default=None,
        help="Optional template: 'android', 'ios', or 'zip' (omit for the full config).",
    )

    # -------------------------------------------------------------------------
    # Parse
    # -------------------------------------------------------------------------
    args = parser.parse_args()

    if args.command == "config":
        _generate_config(_cwd, args.platform)
        return args  # _generate_config calls sys.exit(0); unreachable

    if args.command == "restore":
        if not args.output:
            restore_p.error("the following arguments are required: -o/--output")
        return args

    if args.command == "update-metadata":
        if not args.output:
            update_meta_p.error("the following arguments are required: -o/--output")
        return args

    # --- archive validation ---
    if args.ping_url:
        try:
            ping.validate_url(args.ping_url)
        except ValueError as e:
            archive_p.error(f"invalid --ping-url: {e}")
    if args.ping_format not in ping.PING_FORMATS:
        archive_p.error(
            f"invalid ping_format {args.ping_format!r}: choose from {', '.join(ping.PING_FORMATS)}"
        )
    if not args.output:
        archive_p.error("the following arguments are required: -o/--output")

    raw_account = getattr(args, "account", None)
    if raw_account is None:
        args.account = "primary"
    elif not isinstance(raw_account, str):
        archive_p.error(
            f"invalid --account value: expected string, got {type(raw_account).__name__}"
        )
    else:
        args.account = raw_account.strip() or "primary"
        if args.account.lower() in ("primary", "secondary"):
            args.account = args.account.lower()

    if args.account not in ("primary", "secondary"):
        if (
            "/" in args.account
            or "\\" in args.account
            or ".." in args.account
            or "\x00" in args.account
        ):
            archive_p.error(
                f"invalid --account value {args.account!r}: must be 'primary', 'secondary', "
                "or a single folder name without path separators."
            )

    if args.account != "primary" and getattr(args, "business", False):
        archive_p.error(
            "--account cannot be combined with --business "
            "(WhatsApp Business does not support secondary accounts)."
        )

    if args.import_zip:
        if args.account != "primary":
            archive_p.error("--account cannot be used with --import-zip.")
        if args.wa_roots:
            archive_p.error("--import-zip and --wa-root are mutually exclusive.")
        if args.from_adb:
            archive_p.error("--import-zip and --from-adb are mutually exclusive.")
        if args.pull_media:
            archive_p.error("--import-zip and --pull-media are mutually exclusive.")
        if args.ios_backup:
            archive_p.error("--import-zip and --ios-backup are mutually exclusive.")
        if args.merge_into and args.no_merge:
            archive_p.error("--merge-into and --no-merge are mutually exclusive.")
        if not args.me:
            archive_p.error("--me <name_or_phone> is required when using --import-zip.")
        return args

    e2e_state = "none"
    if args.wa_roots:
        e2e_state = ios_e2e_reader.detect_e2e_source(args.wa_roots[0])
        if e2e_state == "placeholder":
            archive_p.error(
                f"'{args.wa_roots[0]}' contains unmaterialized iCloud (.icloud) placeholders.\n"
                "  Run `wab-helper icloud-backup` (or standalone `python3 wab-helper.pyz icloud-backup`) on your Mac first to download and collect the backup."
            )
    args._is_e2e_mode = e2e_state == "e2e"

    if args._is_e2e_mode:
        if args.account != "primary":
            archive_p.error(
                "--account is not needed for iOS E2E iCloud backups; "
                "point --wa-root directly to that account's collected backup folder."
            )
        if len(args.wa_roots or []) > 1:
            archive_p.error("multiple --wa-root paths are only supported for Android backups.")
        if not args.e2e_key:
            archive_p.error("--e2e-key is required for an iOS E2E backup.")
        if args.from_adb:
            archive_p.error("--from-adb cannot be used with an iOS E2E backup.")
        if args.pull_media:
            archive_p.error("--pull-media cannot be used with an iOS E2E backup.")
        if args.contacts:
            archive_p.error(
                "--contacts is for Android ADB exports and cannot be used with an iOS E2E backup. "
                "Use --ios-backup to supply system AddressBook.sqlitedb instead."
            )
    elif args.ios_backup:
        if args.wa_roots:
            archive_p.error(
                "--wa-root and --ios-backup are mutually exclusive "
                "(except when --wa-root points to an iOS E2E backup)."
            )
        if args.from_adb:
            archive_p.error("--from-adb and --ios-backup are mutually exclusive")
        if args.pull_media:
            archive_p.error("--pull-media and --ios-backup are mutually exclusive")
        if args.contacts:
            archive_p.error(
                "--contacts is for Android ADB exports and cannot be used with --ios-backup. "
                "iOS contacts are loaded automatically from the backup (ContactsV2.sqlite). "
                "Use --ios-contacts to supply a pre-extracted ContactsV2.sqlite instead."
            )
    else:
        if args.pull_media and not args.from_adb:
            archive_p.error("--pull-media requires --from-adb.")
        if args.pull_media and not args.staging:
            archive_p.error("--pull-media requires --staging.")
        if args.pull_media and args.wa_roots:
            archive_p.error("--wa-root and --pull-media are mutually exclusive.")
        if not args.wa_roots and not args.pull_media:
            archive_p.error("either --wa-root or --pull-media (with --staging) is required")

    return args


def _warn_network_paths(args: argparse.Namespace, logger: logging.Logger):
    """Warn if output or any wa_root appear to be UNC network share paths."""
    roots = getattr(args, "wa_roots", None) or []
    output = getattr(args, "output", None)
    for label, path in [("--output", output)] + [("--wa-root", r) for r in roots]:
        if path and (path.startswith("\\\\") or path.startswith("//")):
            logger.warning(
                f"{label} appears to be a network share ({path}). "
                "Performance may be degraded and file timestamps may not be preserved."
            )
