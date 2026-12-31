[← Back to Archiver Overview](index.md) • [CLI Reference](command-reference.md) • [Recipes & Restore](recipes.md) • [Main Readme](../../README.md)

# Configuration File Guide (`config.toml`)

Using a configuration file is the easiest way to run and re-run `wab-archiver`. Instead of repeating long arguments on the command line every time, save your paths and preferred settings in a `config.toml` file.

---

## 1. Generating the Example File

Generate a ready-to-edit configuration template directly from the CLI:

```bash
wab-archiver config generate           # Full config (Android + iOS)
wab-archiver config generate android   # Android-only config
wab-archiver config generate ios       # iOS-only config
wab-archiver config generate zip       # Chat export .zip import config (writes example-import-config.toml)
```

For Android, iOS, or full templates, this writes `example-config.toml` — open it, fill in your settings, and save it as `config.toml`. For `zip`, it writes a separate **`example-import-config.toml`** so any regular Android/iOS `config.toml` stays untouched (see [Export ZIP Import Configuration](#6-export-zip-import-configuration) below).

---

## 2. Configuration Format & Specification

Below is the complete annotated structure of `config.toml`:

```toml
# =============================================================================
# wab-archiver config
#
# Quick start:
#   1. Rename this file to config.toml to activate it.
#   2. Set 'output' (where your archive will be saved).
#   3. Uncomment and set ONE source section below that matches your backup.
#   4. Remove the leading '#' from any optional setting you want to change.
#
# Paths can be absolute or relative to where you run the command.
# Any flag you pass on the command line always overrides this file.
# =============================================================================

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

# Copy media files found in Android's WhatsApp/Media folder that are not linked
# to any message in the database (e.g. old leftovers or deleted messages) into
# an _Orphaned/ folder in the archive.
# Default: false (off to avoid cluttering the archive).
# archive_orphans = false

# Only archive media files from messages on or after this date.
# Messages themselves are still imported into the database.
# Format: quoted "YYYY-MM-DD" (for example, "2024-01-01").
# since = ""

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
```

> 💡 **Windows Users:** You can paste Windows paths directly (e.g. `C:\Users\...`). The archiver automatically converts backslashes to forward slashes and updates the config file in place on run.

---

## 3. How the Config File Is Discovered

When running `wab-archiver`, the configuration file is resolved using the following search order:

1. **Explicit path (`--config`)**:
   Pass `--config /path/to/myconfig.toml`. The specified file is loaded immediately without any interactive confirmation prompts.
2. **Auto-detection**:
   If `--config` is omitted, the archiver checks for `config.toml` in two locations:
   - The package directory
   - The current working directory (where you invoke the command)
   
   **Resolution logic:**
   - **Exactly one `config.toml` found** → The archiver asks for confirmation: `Found config.toml at <path> — use it? [Y/n]`.
   - **Two files found** → Aborts with an error to prevent accidental ambiguity; specify which one to use with `--config`.
   - **None found** → Config file is ignored; the archiver relies entirely on CLI arguments.

---

## 4. Precedence & Overrides

- **Command-line arguments always win**: Any argument passed explicitly on the command line overrides the corresponding setting in `config.toml`. The config file acts as your baseline default.
- **One-off execution flags**: Options such as `--dry-run` and `--limit` are intentionally excluded from `config.toml` because they are meant for previewing and testing. Always pass them directly on the command line when needed:
  ```bash
  wab-archiver archive --config config.toml --dry-run
  ```

---

## 5. Multi-Account Configuration (`account`)

If you use WhatsApp's built-in multi-account feature on iOS or Android, archive each account with its own config file (for example `config-primary.toml` and `config-secondary.toml`) and its own separate `output` folder (plus a separate `staging` folder if using Android `pull_media = true`).

```toml
output     = "/path/to/archive-secondary"
account    = "secondary"
ios_backup = "~/Library/Application Support/MobileSync/Backup/<UDID>"
```

| Value | Behavior |
| :--- | :--- |
| `"primary"` *(default)* | Archives your main WhatsApp account. Existing config files without `account` automatically use `"primary"`. |
| `"secondary"` | Automatically finds your secondary account folder inside the iPhone backup (`data/<UUID>/`) or Android WhatsApp folder (`accounts/<id>/`). Fails clearly if none is found or if multiple secondary folders exist. |
| `"<folder-id>"` | Targets a specific secondary account folder by ID (the UUID on iOS, or folder ID on Android) — useful if multiple secondary accounts exist or to pin a config file to one account. |

> **Notes:**
> - Never point two accounts at the same `output` folder — each account needs its own archive directory.
> - `account` cannot be combined with `business = true`, `import_zip`, or iOS E2E iCloud backups (each iCloud E2E backup is already stored per account).

---

## 6. Export ZIP Import Configuration

To import WhatsApp "Export chat" `.zip` files without mixing settings into your regular Android or iOS `config.toml`, generate the dedicated template:

```bash
wab-archiver config generate zip
```

Rename `example-import-config.toml` to `import-config.toml` (or `config.toml` for a `.zip`-only archive), edit your paths, and run `wab-archiver --config import-config.toml` (add `--dry-run` to preview first).

| Key | Required | Description |
| :--- | :--- | :--- |
| `output` | **Yes** | Archive destination folder (Windows backslashes are normalized automatically). |
| `import_zip` | **Yes** | Single `.zip` file, directory of `.zip` files, or list of paths (Windows backslashes are normalized automatically). |
| `me` | **Yes** | Your sender name(s) and/or phone number(s) inside the export (string or list of strings). |
| `date_order` | No | Override when dates are ambiguous: `"dmy"`, `"mdy"`, or `"ymd"`. |
| `extra_marker` | No | Custom missing-media line(s) matched case-insensitively (string or list). |
| `extra_attached` | No | Custom attached-file template(s) with `%s`/`%@` or single-group regexes (string or list). |
| `timezone` | No | IANA timezone for message dates and year folders (default: system local timezone). |
| `exif_timestamps` | No | Save original message dates inside photo/video/audio files (default: `false`; file dates on disk are always updated). |
| `link_duplicates` | No | Avoid storing duplicate copies of identical media shared across chats (default: `false`). |
| `no_merge` | No | Always keep imported chats separate instead of merging into existing live chats (default: `false`). |
| `log` / `debug` | No | Custom log file path and debug logging toggle. |

> See the **[Chat Export `.zip` Import Guide](import-export-zip.md)** for a full walkthrough.

---

## Next Steps

- 📦 **[Chat Export `.zip` Import Guide](import-export-zip.md)** — Import exported `.zip` chats in the browser or from the command line.
- 📖 **[CLI Command Reference](command-reference.md)** — Detailed syntax and flag tables for all subcommands.
- 💡 **[CLI Recipes & Workflows](recipes.md)** — Practical examples for Android, iOS, hardlinks, and metadata stamping.
- 🌐 **[WhatsApp Backup Viewer Guide](../viewer/index.md)** — Browse and search your archived chats.
