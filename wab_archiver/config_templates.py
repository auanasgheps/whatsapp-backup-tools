"""TOML configuration schema, templates, loader, and generator for wab_archiver."""

from __future__ import annotations

import os
import sys
import tomllib

from shared import toml_config

_VALID_CONFIG_KEYS = {
    "output",
    "msgstore",
    "e2e_key",
    "wa_root",
    "contacts",
    "log",
    "debug",
    "business",
    "account",
    "timezone",
    "since",
    "ios_backup",
    "ios_password",
    "ios_contacts",
    "from_adb",
    "pull_media",
    "staging",
    "link_duplicates",
    "preserve_deleted",
    "exif_timestamps",
    "archive_orphans",
    "import_zip",
    "me",
    "date_order",
    "chat_title",
    "group",
    "extra_marker",
    "extra_attached",
    "merge_into",
    "no_merge",
    "ping_url",
    "ping_format",
}

_CONFIG_HEADER = """\
# =============================================================================
# wab-archiver config{title_suffix}
#
# Quick start:
#   1. Rename this file to config.toml to activate it.
#   2. Set 'output' (where your archive will be saved).
#   3. Uncomment and set ONE source section below that matches your backup.
#   4. Remove the leading '#' from any optional setting you want to change.
#
# Paths can be absolute or relative to where you run the command.
# Any flag you pass on the command line always overrides this file.
#
# Windows tip: You can paste Windows paths as-is (e.g. C:\\Users\\...);
# backslashes are automatically converted to forward slashes on the first run.
# =============================================================================
"""

_CONFIG_GENERAL = """\
# -----------------------------------------------------------------------------
# Archive Destination & General Settings
# -----------------------------------------------------------------------------

# [Required] Folder where your organized archive will be saved.
# Holds Contacts/, Groups/, Whatsapp Databases/, logs, and reports.
output = "/path/to/archive"

# Timezone used to group media into year folders and format report dates.
# Default: your computer's local timezone.
# Examples: "Europe/Rome", "America/New_York", "UTC"
# timezone = ""

# Set to true only if you are archiving WhatsApp Business instead of personal WhatsApp.
# business = false

# Which WhatsApp account to archive when using multi-account on the same phone.
# Options: "primary" (default), "secondary" (auto-detect), or a specific account folder ID
# (UUID on iOS, folder ID on Android). Always use a separate 'output' folder per account.
# account = "primary"
"""

_CONFIG_ADVANCED = """\
# -----------------------------------------------------------------------------
# Advanced & Automation (Optional)
# -----------------------------------------------------------------------------

# Custom path for the log file.
# Default: <output>/wab-archiver.log
# Change this if you want logs stored on a different drive or per-run files.
# log = ""

# Write extra troubleshooting details to the log file (default: false).
# Console output stays concise; enable this when diagnosing errors or reporting bugs.
# debug = false

# Optional webhook URL pinged when an archive run finishes (useful for scheduled runs).
# Supports Uptime Kuma push URLs and Healthchecks.io ping URLs.
# ping_url = ""

# Payload format sent to ping_url: "uptime-kuma" (default) or "healthchecks".
# ping_format = "uptime-kuma"
"""

_CONFIG_FEATURES_BASE = """\
# -----------------------------------------------------------------------------
# Archiving Features & Filtering
# -----------------------------------------------------------------------------

# Keep a copy of messages and chats that are later deleted on your phone or
# revoked ("deleted for everyone") by the sender across archive runs.
# Enabled below by default in this config file (CLI flag default is off). Set to false to disable.
preserve_deleted = true

# Save disk space by hardlinking identical media shared across multiple chats
# (the same photo sent to 3 chats is stored once on disk and linked into all 3 folders).
# Enabled below by default in this config file (CLI flag default is off).
# Automatically falls back to copying on filesystems without hardlink support (FAT32 / exFAT).
link_duplicates = true

# Write WhatsApp message timestamps into image/video EXIF and metadata headers
# so gallery apps (Google Photos, Immich, Apple Photos) sort them by message date
# instead of the date they were copied.
# Enabled below by default in this config file (CLI flag default is off). Set to false to disable.
exif_timestamps = true
"""

_CONFIG_FEATURES_ARCHIVE_ORPHANS = """\

# Copy media files found in Android's WhatsApp/Media folder that are not linked
# to any message in the database (e.g. old leftovers or deleted messages) into
# an _Orphaned/ folder in the archive.
# Default: false (off to avoid cluttering the archive).
# archive_orphans = false
"""

_CONFIG_FEATURES_SINCE = """\

# Only archive media files from messages on or after this date.
# Messages themselves are still imported into the database.
# Format: quoted "YYYY-MM-DD" (for example, "2024-01-01").
# since = ""
"""

_CONFIG_SOURCE_ANDROID_LOCAL = """\
# -----------------------------------------------------------------------------
# Source: Android (Local Files & Folders)
# Use this if you already copied your WhatsApp folder and database to this PC.
# -----------------------------------------------------------------------------

# Folder containing your WhatsApp Media/ (and usually Databases/) folders.
# wa_root = "/path/to/WhatsApp"

# You can also provide multiple source folders as a list.
# Folders are searched in order and the best copy of each file wins — useful
# when combining an older backup folder with a newer copy from your phone.
# wa_root = ["/path/to/old-archive", "/path/to/current-phone/WhatsApp"]

# [Required unless using an unlocked/decrypted .db — advanced]
# 64-character hex encryption key for encrypted .crypt15 Android backups
# (or iOS end-to-end encrypted iCloud backups). Leave blank for plain .db files.
# See docs/archiver/setup-android.md for how to retrieve your key.
# e2e_key = ""

# Path to msgstore.db, msgstore.db.crypt15, or the folder containing it.
# Optional: if omitted, the archiver automatically looks inside wa_root.
# Set this only when your database is stored in a separate location.
# msgstore = "msgstore.db"

# Optional contacts CSV or exported wa_contacts file so chats are named using
# your saved contact names instead of raw phone numbers.
# contacts = ""
"""

_CONFIG_SOURCE_ANDROID_ADB = """\
# -----------------------------------------------------------------------------
# Source: Android (ADB Mode — Automatic USB Pull)
# Pulls directly from an Android phone with USB Debugging enabled.
# See docs/archiver/setup-android.md for one-time setup steps.
# -----------------------------------------------------------------------------

# Pull msgstore and contacts automatically from the connected Android phone via ADB.
# from_adb = false

# Also pull media files (photos, videos, voice notes, documents) via ADB.
# The first run can take a while; later runs only fetch new files.
# pull_media = false

# Required when pull_media = true: permanent local folder that mirrors your phone's
# WhatsApp media so future USB runs only download new files (separate from 'output').
# staging = ""
"""

_CONFIG_SOURCE_IOS = """\
# -----------------------------------------------------------------------------
# Source: iOS (iPhone Backup or E2E iCloud Backup)
# See docs/archiver/setup-ios.md for step-by-step instructions.
# -----------------------------------------------------------------------------

# Path to your local Finder / iTunes / Apple Devices iPhone backup folder
# (the folder containing Manifest.db).
# Also works alongside an E2E iCloud wa_root just to pull iPhone contact names.
# ios_backup = ""

# Password used to encrypt your iPhone backup in Finder / iTunes / Apple Devices.
# Leave blank if your iPhone backup is unencrypted.
# ios_password = ""

# Optional path to ContactsV2.sqlite for resolving contact names.
# Auto-extracted from ios_backup when omitted.
# ios_contacts = ""

# Using an iOS end-to-end encrypted iCloud backup instead?
# Set wa_root above to your collected WhatsApp-iOS-E2E-Backup folder and
# paste your 64-character hex key into e2e_key above.
"""

_CONFIG_SOURCE_IOS_DEDICATED = """\
# -----------------------------------------------------------------------------
# Source: iOS (iPhone Backup — Manifest.db)
# See docs/archiver/setup-ios.md for step-by-step instructions.
# -----------------------------------------------------------------------------

# Path to your local Finder / iTunes / Apple Devices iPhone backup folder
# (the folder containing Manifest.db).
# Also works alongside an E2E iCloud wa_root just to pull iPhone contact names.
# ios_backup = ""

# Password used to encrypt your iPhone backup in Finder / iTunes / Apple Devices.
# Leave blank if your iPhone backup is unencrypted.
# ios_password = ""

# Optional path to ContactsV2.sqlite for resolving contact names.
# Auto-extracted from ios_backup when omitted.
# ios_contacts = ""

# -----------------------------------------------------------------------------
# Source: iOS (E2E iCloud Backup)
# See docs/archiver/setup-ios.md for how to collect and decrypt iCloud backups.
# -----------------------------------------------------------------------------

# Folder containing your collected iOS E2E iCloud backup files.
# wa_root = "/path/to/WhatsApp-iOS-E2E-Backup"

# 64-character hex encryption key for decrypting the iOS E2E iCloud backup.
# e2e_key = ""
"""


_CONFIG_IMPORT_ZIP = """\
# =============================================================================
# wab-archiver config (Export ZIP Import)
#
# Quick start:
#   1. Rename this file to import-config.toml (or config.toml) to activate it.
#   2. Set 'output' (where your archive will be saved).
#   3. Set 'import_zip' (one .zip file, a list of .zip files, or a folder).
#   4. Set 'me' (your WhatsApp display name and/or phone number).
#   5. Run: wab-archiver --config import-config.toml
#
# Windows tip: You can paste Windows paths as-is (e.g. C:\\Users\\...);
# backslashes are automatically converted to forward slashes on the first run.
# =============================================================================

# [Required] Folder where your organized archive will be saved.
output = "/path/to/archive"

# [Required] WhatsApp "Export chat" .zip file, folder of .zip files, or list of paths.
import_zip = "/path/to/WhatsApp Chat.zip"
# import_zip = ["/path/to/chat1.zip", "/path/to/exports_folder"]

# [Required] Your own sender name(s) and/or phone number(s) as shown in the export.
me = ["Your Name"]
# me = ["Your Name", "+1 555 0100"]

# Optional date order override when day/month are ambiguous: "dmy", "mdy", or "ymd".
# date_order = "dmy"

# Optional custom omitted-media markers (case-insensitive exact line match).
# extra_marker = ["<Custom omitted>"]

# Optional custom attached-file templates (with %s/%@) or regexes with 1 capture group.
# extra_attached = ["%s (allegato)"]

# Timezone for converting export wall-clock timestamps and year folders.
# Default: your computer's local timezone.
# timezone = "Europe/Rome"

# Write chat message timestamps into EXIF/QuickTime/Ogg/MP3 headers (disabled by default).
# Filesystem created/modified dates are always applied from chat timestamps.
# exif_timestamps = false

# Hardlink identical media files instead of copying (reduces disk usage; shares with live archive).
# link_duplicates = false

# Always import exports as standalone chats (never merge into existing live chats).
# no_merge = false

# Custom log file path (default: <output>/wab-archiver.log).
# log = "/path/to/archive/wab-archiver.log"

# Enable debug logging in the log file.
# debug = false
"""


def _build_example_config(platform: str | None) -> str:
    """Build an annotated example-config.toml template for all, android, ios, or zip."""
    if platform == "zip":
        return _CONFIG_IMPORT_ZIP
    if platform == "android":
        sections = [
            _CONFIG_HEADER.format(title_suffix=" (Android)"),
            _CONFIG_GENERAL,
            _CONFIG_FEATURES_BASE + _CONFIG_FEATURES_ARCHIVE_ORPHANS + _CONFIG_FEATURES_SINCE,
            _CONFIG_SOURCE_ANDROID_LOCAL,
            _CONFIG_SOURCE_ANDROID_ADB,
            _CONFIG_ADVANCED,
        ]
    elif platform == "ios":
        sections = [
            _CONFIG_HEADER.format(title_suffix=" (iOS)"),
            _CONFIG_GENERAL,
            _CONFIG_FEATURES_BASE + _CONFIG_FEATURES_SINCE,
            _CONFIG_SOURCE_IOS_DEDICATED,
            _CONFIG_ADVANCED,
        ]
    elif platform is None:
        sections = [
            _CONFIG_HEADER.format(title_suffix=""),
            _CONFIG_GENERAL,
            _CONFIG_FEATURES_BASE + _CONFIG_FEATURES_ARCHIVE_ORPHANS + _CONFIG_FEATURES_SINCE,
            _CONFIG_SOURCE_ANDROID_LOCAL,
            _CONFIG_SOURCE_ANDROID_ADB,
            _CONFIG_SOURCE_IOS,
            _CONFIG_ADVANCED,
        ]
    else:
        raise ValueError(f"Unsupported config platform: {platform!r}")
    return "\n".join(sections)


_EXAMPLE_CONFIG = _build_example_config(None)


def _flatten_config(data: dict) -> dict:
    """Recursively flatten TOML sections into a flat configuration dict."""
    flat = {}
    for k, v in data.items():
        if isinstance(v, dict):
            flat.update(_flatten_config(v))
        else:
            flat[k] = v
    return flat


_ARCHIVER_PATH_KEYS = frozenset(
    {
        "output",
        "msgstore",
        "wa_root",
        "contacts",
        "log",
        "ios_backup",
        "ios_contacts",
        "staging",
        "import_zip",
    }
)


def _load_toml(path: str) -> dict:
    try:
        return _flatten_config(
            toml_config.load_toml_with_path_fix(path, path_keys=_ARCHIVER_PATH_KEYS)
        )
    except tomllib.TOMLDecodeError as e:
        print(f"ERROR: Could not parse config file {path}:\n  {e}", file=sys.stderr)
        sys.exit(1)
    except OSError as e:
        print(f"ERROR: Could not read config file {path}:\n  {e}", file=sys.stderr)
        sys.exit(1)


def _generate_config(output_dir: str, platform: str | None):
    filename = "example-import-config.toml" if platform == "zip" else "example-config.toml"
    dest = os.path.join(output_dir, filename)
    with open(dest, "w", encoding="utf-8") as f:
        f.write(_build_example_config(platform))
    print(f"Written: {dest}")
    if platform == "zip":
        print(
            "Rename it to import-config.toml (or config.toml) and edit the values to activate it."
        )
    else:
        print("Rename it to config.toml and edit the values to activate it.")
    sys.exit(0)
