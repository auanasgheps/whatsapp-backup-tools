[← Back to Main Readme](../../README.md) • [Prerequisites](../prerequisites.md) • [Viewer Guide](../viewer/index.md) • [Sweeper Guide](../sweeper/index.md)

# WhatsApp Backup Archiver (`wab-archiver`)

**`wab-archiver`** organizes your unstructured WhatsApp media into a clean, human-readable directory hierarchy while preserving original message timestamps, sender names, and contact identities.

---

## Key Features

- **Structured & Human-Readable**: Organizes media into `Contacts/` and `Groups/` sorted by year and `Sent/` / `Received/`, with original WhatsApp message timestamps preserved.
- **Supported Media**: Images, videos, audio, voice notes, video messages, animated GIFs, documents, stickers, and contact cards (`.vcf`).
- **EXIF & Media Metadata**: Embeds original WhatsApp message timestamps directly into JPEG/PNG EXIF headers, MP4/MOV/3GP/M4A/M4V containers, `.opus`/`.ogg` voice notes, and `.mp3` files (never overriding existing metadata) so photo managers (Google Photos, Immich, Apple Photos) place media accurately on timelines, plus `update-metadata` to backfill existing archives in-place.
- **Android Incremental Backup Merging**: Discovers, decrypts, and sequentially merges Android incremental backups (`msgstore-increment*.db.crypt14/15`).
- **Cross-Platform & Restore Mode**: Works with Android (USB/ADB or local backup folder), iOS (local device backups & E2E iCloud), and WhatsApp chat export `.zip` files (single or bulk folders), with an optional `restore` mode to reconstruct Android `Media/` layouts.
- **WhatsApp Chat Export `.zip` Import**: Import Android or iOS "Export chat" `.zip` files (with or without media) standalone—no full phone backup required—or safely add older messages before an existing chat. Upgrading a text-only export with media later fills in missing files with zero duplicates.
- **Smart Identity Tracking**: Detects contact renames, phone number migrations, and groups with identical names across runs so folders stay consolidated.
- **Deleted Message & Chat Preservation**: Retains messages and chats deleted from your phone or revoked by senders across backup cycles (`-P`/`--preserve-deleted`), including call logs, polls, shared locations, and edit history.
- **Safe & Incremental Runs**: Skips identical files, never overwrites existing media, merges multiple backup roots (`--wa-root`), exports CSV audit reports, and supports webhook monitoring (`--ping-url`).

---

## The 5-Step Archiving Journey

```text
┌────────────────────────┐      ┌────────────────────────┐      ┌────────────────────────┐
│  1. Setup Platform     │ ───> │  2. Configure Run      │ ───> │  3. Dry-Run Preview    │
│  (Android or iOS)      │      │  (config.toml or CLI)  │      │  (--dry-run)           │
└────────────────────────┘      └────────────────────────┘      └────────────────────────┘
                                                                             │
                                                                             ▼
                                ┌────────────────────────┐      ┌────────────────────────┐
                                │  5. Explore in Viewer  │ <─── │  4. Archive & Audit    │
                                │  (wab-viewer)          │      │  (live run + reports)  │
                                └────────────────────────┘      └────────────────────────┘
```

---

### Step 1: Set Up Your Device Platform

Choose one of **three ways to start**:

- 📱 **[Android Setup Guide](setup-android.md)**: Enable in-app E2E encryption (save your 64-digit key) and pull media via **ADB** or **Syncthing** (no root required).
- 🍏 **[iOS Setup Guide](setup-ios.md)**: Recommended: disable in-app WhatsApp E2E encryption and create a local backup via **Finder** (macOS) or **Apple Devices / iTunes** (Windows). Also supports **E2E encrypted iCloud backups**, but the process is longer and backup retrieval is limited to macOS.
- 📦 **[Chat Export `.zip` Import Guide](import-export-zip.md)**: Start right away with WhatsApp's built-in "Export chat" `.zip` files (Android or iOS, with or without media)—no full phone backup needed, or add older history to an existing archive.

---

### Step 2: Configure Your Run

- **Config File (Recommended)**: Generate a starter template with `wab-archiver config generate`, rename `example-config.toml` to `config.toml`, and fill in your paths. See the **[Configuration Guide](configuration.md)** for all options.
- **CLI Flags & Recipes**: Pass options directly on the command line. See the **[Command Reference](command-reference.md)** and **[Recipes & Workflows](recipes.md)**.

> 💡 **Cloud Photo Galleries (Google Photos, Immich, Apple Photos):** Enable `--exif-timestamps` (or `exif_timestamps = true` in `config.toml`) to embed original message dates into image/video headers without re-compression. Already have an archive? Backfill it in-place with `wab-archiver update-metadata -o /path/to/archive` (see [Recipes](recipes.md#5-retroactively-backfill-metadata-on-existing-archives-update-metadata)).

---

### Step 3: Run a Dry-Run First

Before copying files, run with `--dry-run` to verify database decryption, schema compatibility, and expected file counts:

```bash
wab-archiver archive --dry-run
```

*(If you are not using `config.toml`, pass `--msgstore`, `--e2e-key`, `--wa-root` / `--ios-backup`, and `--output`; see [Command Reference](command-reference.md) for flag examples.)*

---

### Step 4: Perform the Live Run & Check Audit Reports

Remove `--dry-run` to build or update your archive:

```bash
wab-archiver archive
```

Your output folder will contain:
- **`Contacts/`** & **`Groups/`**: Media organized by contact/group, year, and `Sent/` / `Received/`.
- **`_Orphaned/`**: Unreferenced Android `WhatsApp/Media/` files preserved by subfolder (when using `--archive-orphans`).
- **`Whatsapp Databases/`** & **`.wa_media_archiver.db`**: Decrypted databases and archive state (plus `preserved_messages.db` when using `-P`).
- **CSV Audit Reports**: `missing_media_report.csv`, `duplicate_media_report.csv`, `source_conflicts_report.csv`, and `orphaned_media_report.csv`.

> ⚠️ **Do not delete `Whatsapp Databases/`, `.wa_media_archiver.db`, or `preserved_messages.db`.** These files are required by `wab-viewer` to display your chats and by `wab-archiver` to keep future runs fast and accurate. The `.csv` reports and `.log` file are informational and safe to inspect or archive separately.

#### Archive Structure

After a successful run, the archive is organized into a clean, human-readable hierarchy:

```text
📁 <output>/
├── 👤 Contacts/
│   ├── John Doe (0039123456789)/
│   │   ├── 2023/
│   │   │   ├── 📥 Received/
│   │   │   └── 📤 Sent/
│   │   └── 2024/
│   │       ├── 📥 Received/
│   │       └── 📤 Sent/
│   └── Unknown (0044987654321)/
│       └── 2022/
│           └── 📥 Received/
├── 👥 Groups/
│   ├── Family Chat/
│   │   ├── 2023/
│   │   │   └── 🖼️ IMG-20230115-WA0001_JohnDoe.jpg
│   │   └── 2024/
│   │       └── 🎥 VID-20240115-WA0002_Me.mp4
│   └── Work Team/
│       └── 2024/
├── 🗂️ _Orphaned/                   # Unreferenced Android media (when using --archive-orphans)
│   ├── WhatsApp Images/
│   │   └── Sent/
│   └── WhatsApp Documents/
├── 🗄️ Whatsapp Databases/          # Decrypted ChatStorage.sqlite, msgstore.db, etc.
├── 🛡️ preserved_messages.db        # Deleted messages, polls, edits (-P) & imported .zip chats
├── ⚙️ .wa_media_archiver.db        # Archive cache & state tracking
├── 📝 wab-archiver.log             # Execution audit log
├── 📊 missing_media_report.csv     # Missing media report
├── 📊 duplicate_media_report.csv   # Deduplicated media audit
├── 📊 source_conflicts_report.csv  # Conflicting copies across backup roots (--wa-root)
└── 📊 orphaned_media_report.csv    # Orphaned media audit (when using --archive-orphans)
```
*Please note: the actual output does not contain these emojis, they have been added here only for readability purposes.*

- Files in **Contacts** folders retain their original filename
- Files in **Groups** folders have the sender name appended: `IMG-20230115-WA0001_JohnDoe.jpg`
- Your own sent media in groups is appended with `_Me`
- All copied files have their **modified date set to the original WhatsApp timestamp** (optionally, embedded metadata timestamps can also be written to supported image, video, and audio formats using `--exif-timestamps`)
- Contact folder names use the `00` prefix for phone numbers (e.g. `0039...`), not `+`

---

### Step 5: Explore Your Archive in the Web Viewer

Launch the local chat viewer pointing to your output folder:

```bash
wab-viewer /path/to/archive
```

See the **[WhatsApp Backup Viewer Guide](../viewer/index.md)** for browsing, search, and media playback.

> 💡 **Have older WhatsApp chat export `.zip` files?** After your Android or iOS archive is ready, you can import older exported chats right into the same archive (either from the browser in `wab-viewer` or via `wab-archiver --import-zip`) — see the **[Chat Export `.zip` Import Guide](import-export-zip.md)**.

> 💡 **Optional — Enrich Avatars, Bios & Push Names:** Mobile backups omit profile pictures (and Android backups omit push names, bios, and Business profiles without root). After archiving, you can run `wab-helper web-export` (or standalone `python3 wab-helper.pyz web-export`) on a closed Chromium browser with WhatsApp Web and import the `.zip` in `wab-viewer` (**Settings → Search & Database**) — see the **[WhatsApp Web Import Guide](../viewer/whatsapp-web-import.md)**.

> 🧹 **Optional (Android): Reclaim Phone Storage**  
> Once your archive is verified, you can safely remove older archived media from your Android device via ADB (with `restore` and `undo` support). See the **[Sweeper Guide](../sweeper/index.md)**.

---

## Re-running the Archiver

The archiver is **safe to re-run** on an existing archive:

- Files already copied with identical content are **silently skipped**.
- Files with the same name but different content are **renamed with a numeric suffix** and logged as a warning.
- New media not yet in the archive is **copied normally**.
- If a contact has been **renamed** since the last run, their folder on disk is **automatically renamed** to match, keeping the archive consolidated.
- Using `config.toml` keeps settings consistent for easy re-runs.

### How to Update Your Archive Later

- **Android (USB / ADB):** Plug in your phone and run `wab-archiver archive`.
- **Android (Syncthing):** Wait for Syncthing to finish syncing, then run `wab-archiver archive`.
- **iOS (Local backup):** Plug in your iPhone, click **Back Up Now** in Finder / Apple Devices, then run `wab-archiver archive`.
- **Viewer:** Open (or restart) `wab-viewer` — it automatically detects the updated database without needing `--rescan`.

---

## Known Limitations

- **iOS restore mode cannot exist**: Restore mode reconstructs the Android `Media/` folder layout, which is not possible on iOS because Apple locks down app storage.
- **iOS number change tracking is best-effort**: Unlike Android, iOS backups do not record an explicit number-change table. Saved address book contacts with a single number change consolidate automatically; unsaved contacts or contacts with multiple number changes appear as separate folders.
- **iOS E2E encrypted backup extraction is macOS-only**: Collecting the iCloud backup requires macOS via `wab-helper icloud-backup` (since the iCloud Drive backup folder is only exposed there).

---

## Guided Navigation

- **Previous**: [Prerequisites & Installation](../prerequisites.md)
- **Reference Guides**:
  - 🤖 **[Android Setup Guide](setup-android.md)**
  - 🍎 **[iOS Setup Guide](setup-ios.md)**
  - 📦 **[Chat Export `.zip` Import Guide](import-export-zip.md)**
  - ⚙️ **[Configuration Guide](configuration.md)**
  - 📖 **[CLI Command Reference](command-reference.md)**
  - 💡 **[CLI Recipes & Workflows](recipes.md)**
