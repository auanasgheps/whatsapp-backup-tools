[← Back to Archiver Overview](index.md) • [Configuration](configuration.md) • [Recipes & Restore](recipes.md) • [Main Readme](../../README.md)

# Command Reference

Comprehensive reference for all `wab-archiver` CLI subcommands, arguments, flags, and output artifacts.

> 💡 **Quick Links:**
> - To set up repeatable runs using a config file, see the **[Configuration Guide](configuration.md)**.
> - For real-world command examples and recipes, see **[CLI Recipes, Workflows & Restore](recipes.md)**.

---

## CLI Synopsis

```bash
wab-archiver [SUBCOMMAND] [OPTIONS]
```

If no subcommand is specified, `archive` is invoked by default.

### Available Subcommands

| Subcommand | Description |
|---|---|
| `archive` *(default)* | Ingest, decrypt, organize, and archive WhatsApp media and databases |
| `restore` | Reconstruct the flat `Media/` tree and `Databases/msgstore.db` from an archive |
| `update-metadata` | Retroactively inject EXIF and container timestamps into existing archived media |
| `config generate [android\|ios\|zip]` | Write an `example-config.toml` template (full, Android-only, or iOS-only), or `example-import-config.toml` for `zip`, to the current working folder |

---

## Subcommand: `archive` (Default)

The `archive` command processes source databases and media folders, maps contacts and group chats, copies or hardlinks media chronologically, and saves decrypted databases for the viewer.

### Syntax

```bash
wab-archiver archive [--wa-root PATH | --ios-backup PATH | --import-zip PATH]
                     [--from-adb] [--msgstore PATH] [--e2e-key KEY]
                     [-c PATH] [--ios-password PASSWORD] [--ios-contacts PATH]
                     [--me NAME_OR_PHONE] [--date-order ORDER] [--chat-title NAME]
                     [--group] [--extra-marker TEXT] [--extra-attached PATTERN]
                     [--merge-into CHAT_ID | --no-merge]
                     [--business] [--account ACCOUNT] [--pull-media] [--staging PATH]
                     -o PATH [-l PATH] [--timezone TZ] [--config PATH]
                     [--dry-run] [--limit N] [--since DATE]
                     [--link-duplicates] [-P] [--exif-timestamps]
                     [--ping-url URL] [--ping-format FORMAT] [-v]
```

### Options & Arguments

| Option | Type | Required | Description |
|---|---|---|---|
| `-o`, `--output PATH` | Path | **Yes** | Destination folder for the archive (stores `Contacts/`, `Groups/`, databases, and reports). |
| `--wa-root PATH` | Path | Android / iOS Pre-extracted / iOS E2E | Root path of your WhatsApp folder (Android: folder containing `Media/`; iOS pre-extracted: `AppDomainGroup` folder; iOS E2E: collected iCloud backup folder). **Repeat the flag** for multiple Android source folders. Mutually exclusive with `--pull-media` and (except for iOS E2E) `--ios-backup`. |
| `--ios-backup PATH` | Path | iOS | Path to the iPhone backup directory (containing `Manifest.db`). Also used optionally with an iOS E2E `--wa-root` to extract iPhone Contacts for saved contact names. Mutually exclusive with `--from-adb` and (except for iOS E2E) `--wa-root`. |
| `--from-adb` | Flag | ADB Mode | Pull `msgstore.db.crypt15`, daily increments, and contacts automatically from a connected Android device. Mutually exclusive with `--ios-backup`. |
| `--msgstore PATH` | Path | No | Path to `msgstore.db[.crypt15]`, `ChatStorage.sqlite`, or a folder containing it. When omitted (and not using `--from-adb`), auto-detects inside `--wa-root` (`<wa_root>/Databases/` then `<wa_root>/`) with a fallback to `./msgstore.db` in the current folder. Explicit `--msgstore` always takes precedence. |
| `--e2e-key KEY` | String | If Encrypted | 64-character hexadecimal key for Android `.crypt15` decryption or iOS E2E iCloud backup decryption. |
| `-c`, `--contacts PATH` | Path | No | Path to an existing Android contacts file (CSV formatted as `phone,name` or exported `wa_contacts`). Not supported for iOS backups (use `--ios-backup` instead) and not used with `--import-zip`. |
| `--ios-password PASSWORD` | String | No | Password for decrypting an encrypted iPhone backup. |
| `--ios-contacts PATH` | Path | No | Path to `ContactsV2.sqlite`. Auto-extracted from `--ios-backup` if omitted. |
| `--business` | Flag | No | Target **WhatsApp Business** (`com.whatsapp.w4b`) instead of regular WhatsApp. |
| `--account ACCOUNT` | String | No | Choose which WhatsApp account to archive when using multi-account on the same phone: `primary` (default), `secondary` (auto-detects the secondary account), or a specific account folder ID (UUID on iOS, folder ID on Android). Use a separate `--output` folder for each account. Not supported with `--business`, `--import-zip`, or iOS E2E iCloud backups. |
| `--pull-media` | Flag | No | Pull WhatsApp media files over USB via ADB. Only valid with `--from-adb`. Mutually exclusive with `--wa-root`. |
| `--staging PATH` | Path | If `--pull-media` | Permanent local folder where ADB-pulled media is stored (treated as `--wa-root`). |
| `-l`, `--log PATH` | Path | No | Custom log file path. Defaults to `<output>/wab-archiver.log`. |
| `-v`, `--debug`, `--verbose` | Flag | No | Enable debug-level logging in the log file (defaults to `INFO`). |
| `--timezone TZ` | String | No | [IANA timezone name](https://en.wikipedia.org/wiki/List_of_tz_database_time_zones) (e.g. `Europe/Rome`, `UTC`) for folder timestamps and reports. Windows requires `pip install tzdata`. |
| `--config PATH` | Path | No | Path to a TOML config file. Auto-detects `config.toml` in package or current folder if omitted. |
| `--dry-run` | Flag | No | Simulate the run without copying files, writing reports, or modifying archive state. Decrypts database in memory/temp to allow schema queries. |
| `--limit N` | Integer | No | Limit how many media items to process (useful for quick test runs, e.g. `--limit 250`). |
| `--since DATE` | Date | No | Only archive media from messages sent or received on or after this date (`YYYY-MM-DD`). |
| `--link-duplicates` | Flag | No | Hardlink duplicate media across chats instead of copying bytes to save disk space. Automatically falls back to standard copy on unsupported filesystems (e.g. exFAT, FAT32). *(Off by default on the CLI; pre-enabled in generated `example-config.toml`.)* |
| `-P`, `--preserve-deleted` | Flag | No | Retain messages deleted on the phone ("Delete for Me"), sender-revoked messages ("Delete for Everyone"), and deleted chats into `preserved_messages.db`. *(Off by default on the CLI; pre-enabled in generated `example-config.toml`.)* |
| `--exif-timestamps` | Flag | No | Embed original WhatsApp message dates into photos, videos, and audio so gallery apps sort them chronologically *(off by default on the CLI; pre-enabled in generated `example-config.toml`)*. Writes EXIF `DateTimeOriginal` for JPEG and PNG `eXIf`, QuickTime `creation_time` for MP4/MOV/3GP/M4A/M4V when absent, `OpusTags` `DATE` for `.opus`/`.ogg`, and ID3v2 `TDRC` / `TYER`+`TDAT`+`TIME` for `.mp3`; existing metadata and Android shared audio folders are preserved/skipped. |
| `--archive-orphans` | Flag | No | **Android only.** After archiving active chats, copy unreferenced media files from `WhatsApp/Media/` into `<output>/_Orphaned/` (preserving subfolder structure) and write `orphaned_media_report.csv`. Excludes cache/system folders (`.*` such as `.Links`, `.Statuses`, `.Shared`, `.thumbs`), `WhatsApp [Business] Profile Photos`, `WhatsApp [Business] Stickers`, `WhatsApp [Business] Backup Excluded Stickers`, junk/temp/encrypted files (`.nomedia`, `.DS_Store`, `Thumbs.db`, `desktop.ini`, `._*`, `*.mcrypt1`, `*.crypt14`, `*.crypt15`, `*.tmp`, `*.part`), and 0-byte files. |
| `--import-zip PATH` | Path | Export ZIP | Import one or more WhatsApp "Export chat" `.zip` files (or directories containing `.zip` files, scanned non-recursively in sorted order). **Repeat the flag** for multiple paths. Mutually exclusive with `--wa-root`, `--from-adb`, `--pull-media`, and `--ios-backup`. See the [Chat Export `.zip` Import Guide](import-export-zip.md). |
| `--me NAME_OR_PHONE` | String | With `--import-zip` | Required with `--import-zip`: your sender display name or phone number as shown inside the export. **Repeat** if it varies across exports. |
| `--date-order ORDER` | Choice | No | Override date-order detection for `--import-zip` when dates are ambiguous: `dmy`, `mdy`, or `ymd`. |
| `--chat-title NAME` | String | No | Override the derived chat title when importing a single export `.zip`. |
| `--group` | Flag | No | Force group chat classification when importing an export `.zip`. |
| `--extra-marker TEXT` | String | No | Additional exact missing-media line (case-insensitive) for `--import-zip` (**repeatable**). |
| `--extra-attached PATTERN` | String | No | Additional attached-file template (with `%s` / `%@`) or regex with one capture group for `--import-zip` (**repeatable**). |
| `--merge-into CHAT_ID` | String | No | Explicitly add a single older export `.zip` before an existing live `chat_id` (only allowed when the export ends more than 24 hours before the live chat starts). Mutually exclusive with `--no-merge`. |
| `--no-merge` | Flag | No | Always import export `.zip` files as standalone chats without merging into existing live chats. Mutually exclusive with `--merge-into`. |
| `--ping-url URL` | URL | No | When the run ends, send an HTTP GET to this push URL to report success or failure (supports [Uptime Kuma](https://github.com/louislam/uptime-kuma) and [Healthchecks.io](https://healthchecks.io/)). Only the status is sent, never archive data. Skipped on `--dry-run`; a failed ping is logged and does not change the exit code. |
| `--ping-format FORMAT` | String | No | Set payload format for `--ping-url`: `uptime-kuma` (for [Uptime Kuma](https://uptimekuma.co/)) or `healthchecks` (for [Healthchecks.io](https://healthchecks.io/)); both support success and failure reporting. |

---

## Subcommand: `restore`

Reconstructs the original flat `WhatsApp/Media/` directory tree and restores the latest `Databases/msgstore.db` locally inside the archive folder (offline, no ADB required).

> 💡 **Pushing media back to a live phone?** Use [`wab-sweeper restore`](../sweeper/index.md#wab-sweeper-restore) to push missing or filtered media directly to a connected Android device over ADB.

### Syntax

```bash
wab-archiver restore -o PATH [-l PATH] [-v] [--dry-run] [--config PATH]
```

### Options & Arguments

| Option | Type | Required | Description |
|---|---|---|---|
| `-o`, `--output PATH` | Path | **Yes** | Destination folder of the archive (must contain `.wa_media_archiver.db`). |
| `-l`, `--log PATH` | Path | No | Custom log file path (defaults to `<output>/wab-archiver.log`). |
| `-v`, `--debug`, `--verbose` | Flag | No | Enable debug-level logging. |
| `--dry-run` | Flag | No | Preview files that would be restored without copying bytes. |
| `--config PATH` | Path | No | Path to a TOML config file (auto-detected if omitted). |

> 📖 For full details and operational behavior, see **[Restore Mode in Recipes](recipes.md#restore-mode)**.

---

## Subcommand: `update-metadata`

Retroactively writes EXIF tags and container creation timestamps into previously archived media files without re-archiving or connecting devices.

### Syntax

```bash
wab-archiver update-metadata -o PATH [--timezone TZ] [--config PATH] [--dry-run] [--force] [-l PATH] [-v]
```

### Options & Arguments

| Option | Type | Required | Description |
|---|---|---|---|
| `-o`, `--output PATH` | Path | **Yes** | Destination folder of the archive (must contain `.wa_media_archiver.db`). |
| `--timezone TZ` | String | No | Target timezone for local EXIF timestamps and `OffsetTimeOriginal` (falls back to `config.toml` or system time). |
| `--config PATH` | Path | No | Path to a TOML config file (auto-detected if omitted). |
| `--dry-run` | Flag | No | Preview files that would be stamped without writing to disk or database. |
| `--force` | Flag | No | Re-evaluate all media files even if previously marked as stamped. |
| `-l`, `--log PATH` | Path | No | Custom log file path (defaults to `<output>/wab-archiver.log`). |
| `-v`, `--debug`, `--verbose` | Flag | No | Enable debug-level logging. |

> 📖 For engine details and cloud gallery compatibility, see **[Retroactive Metadata Backfill in Recipes](recipes.md#5-retroactively-backfill-metadata-on-existing-archives-update-metadata)**.

---

## Subcommand: `config`

Generates an annotated example configuration file template.

### Syntax

```bash
wab-archiver config generate [android|ios|zip]
```

Writes `example-config.toml` (for full, `android`, or `ios`) or `example-import-config.toml` (for `zip`) to the current working folder and exits. Pass `android`, `ios`, or `zip` to generate a focused template containing only relevant settings; omit the argument for the full Android + iOS template. See the **[Configuration Guide](configuration.md)** for file format and discovery rules.

---

## Output Files & Artifacts

After execution, the following files and reports are created or updated inside your archive output folder:

| File / Artifact | Type | Description |
|---|---|---|
| `wab-archiver.log` | Log File | Detailed execution log (`INFO` level by default, or `DEBUG` when `-v` is passed). |
| `missing_media_report.csv` | Audit CSV | Media files referenced in the database but not found on disk. Useful for manual recovery from older backups. |
| `duplicate_media_report.csv` | Audit CSV | Media files with identical MD5 hashes shared across chats, organized into visual sections by media type. Includes columns `media_type`, `group_id`, `file_count`, `archived_path`, `md5_hex`, `link_status`, and `original_timestamp`. Written only when duplicates exist. |
| `source_conflicts_report.csv` | Audit CSV | Discrepancies encountered when multiple `--wa-root` roots contain conflicting versions of the same file. Written only when conflicts exist. |
| `orphaned_media_report.csv` | Audit CSV | Unreferenced Android media files archived into `_Orphaned/` when `--archive-orphans` is enabled (`original_path`, `archive_path`, `category`, `size_bytes`, `mtime_human`, `md5`, `status`). Written only when orphans are found. |
| `adb_conflicts_report.csv` | Audit CSV | Discrepancies when `--pull-media` finds a file with the same name but different content on device vs archive. Written only when conflicts exist. |
| `restore_report.csv` | Audit CSV | Issues encountered during `restore` mode (e.g. missing files). Written only when issues occur. |
| `.wa_media_archiver.db` | SQLite DB | Persistent archiver state database: contact folder map, group folder map, file archive index, and metadata stamping flags. Self-heals and verifies integrity on every open. |
| `preserved_messages.db` | SQLite DB | Retained messages deleted from phone ("Delete for Me"), sender-revoked messages ("Delete for Everyone"), voice/video calls (`preserved_calls`), interactive polls, shared locations, and deleted chats (when `-P` / `--preserve-deleted` is enabled), plus chats imported from WhatsApp "Export chat" `.zip` files (via `--import-zip` or `wab-viewer`'s browser importer). |

---

## Next Steps

- ⚙️ **[Configuration Guide](configuration.md)** — Set up a reusable `config.toml` file.
- 💡 **[CLI Recipes, Workflows & Restore](recipes.md)** — View practical recipes for Android, iOS, hardlinks, and data recovery.
- 🌐 **[WhatsApp Backup Viewer Guide](../viewer/index.md)** — Browse and search your archived chats in the web viewer.
