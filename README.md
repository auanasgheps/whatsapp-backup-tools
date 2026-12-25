<p align="center">
  <img src="https://raw.githubusercontent.com/auanasgheps/whatsapp-backup-tools/master/icon.svg" alt="WhatsApp Backup Tools" width="130"/>
</p>

<h1 align="center">WhatsApp Backup Tools</h1>

<p align="center">
  <strong>Your WhatsApp history, truly yours.</strong><br>
  The complete local-first suite to automatically organize your media and explore your chats offline, just like WhatsApp Web.
</p>

<p align="center">
 <a href="https://www.python.org/downloads"><img src="https://img.shields.io/badge/python-3.11+-blue.svg" alt="Python 3.11+"></a>
 <a href="#installation--quick-start"><img src="https://img.shields.io/badge/platform-Windows%20%7C%20macOS%20%7C%20Linux-lightgrey.svg" alt="Platforms"></a>
 <a href="#installation--quick-start"><img src="https://img.shields.io/badge/backups-Android%20%7C%20iOS%20%7C%20Export%20ZIP-25D366.svg" alt="Supported Backups"></a>
<a href="https://github.com/auanasgheps/whatsapp-backup-tools/tree/master/tests"><img src="https://img.shields.io/badge/tests-1000%2B%20passed-brightgreen" alt="Tests Count"></a>
<a href="LICENSE"><img src="https://img.shields.io/badge/License-GPLv3-blue.svg" alt="License: GPL v3"></a>
</p>


<p align="center">
  <a href="#features">Features</a> •
  <a href="#installation--quick-start">Quick Start</a>
</p>

<p align="center">
  <img src="docs/images/viewer_dark_1_shots_so.png" alt="WhatsApp Backup Tools Viewer Hero" width="100%"/>
</p>

> **⚡️ 100% Local & Private** — No cloud accounts, no telemetry, no data leaves your machine. Full native support for **Android backups, iOS backups & WhatsApp chat export `.zip` files** on Windows, macOS, and Linux.

## Overview

WhatsApp Backup Tools is a suite to archive, manage, and access your WhatsApp data locally on Windows, Linux, and macOS (Python 3.11+ required). **No data leaves your machine.**

| Tool | Purpose | Platform | Guide |
| :--- | :--- | :--- | :--- |
| **`wab-archiver`** | Organizes WhatsApp media into a clean, browsable folder hierarchy with original timestamps preserved (including bulk chat export `.zip` imports) | Android, iOS & Export `.zip` | [Archiver Guide →](docs/archiver/index.md) |
| **`wab-viewer`** | Lets you browse, search, export, and drag-and-drop import chat export `.zip` files in a local web UI like WhatsApp Web | Android, iOS & Export `.zip` | [Viewer Guide →](docs/viewer/index.md) |
| **`wab-sweeper`** | Safely reclaims phone storage by removing media already verified in your archive | Android only | [Sweeper Guide →](docs/sweeper/index.md) |
| **`wab-helper`** | Standalone desktop utilities for WhatsApp Web avatars/metadata export and macOS iCloud backup collection (`wab-helper.pyz`) | Desktop (all / macOS) | [Helper Guide →](docs/helper/index.md) |

> ⚠️ **Your original backup stays untouched.** `wab-archiver` only copies from your backup source and `wab-viewer` reads your archive — neither modifies live WhatsApp data on your phone. The only tool that deletes files on a device is **`wab-sweeper`** (Android only, dry-run by default, and only after verifying each file matches your archive).

---

## Table of Contents

> **Ready to begin?** Skip directly to [Installation & Quick Start](#installation--quick-start).

- [Features](#features)
  - [WhatsApp Backup Archiver](#whatsapp-backup-archiver)
  - [WhatsApp Backup Viewer](#whatsapp-backup-viewer)
  - [WhatsApp Backup Sweeper](#whatsapp-backup-sweeper)
  - [WhatsApp Backup Helper](#whatsapp-backup-helper)
- [Installation & Quick Start](#installation--quick-start)
  - [Step 1: Install the Tool](#step-1-install-the-tool)
  - [Step 2: Get the Files from Your Phone](#step-2-get-the-files-from-your-phone)
  - [Step 3: Archive & View](#step-3-archive--view)
  - [Step 4: Reclaim Phone Storage (Optional, Android)](#step-4-reclaim-phone-storage-optional-android)
- [Keeping Your Archive Up to Date](#keeping-your-archive-up-to-date)
- [Prerequisites](#prerequisites)
- [Known Limitations](#known-limitations)
- [Star History](#star-history)
- [Credits](#credits)
- [Development Philosophy](#development-philosophy)
- [Disclaimer](#disclaimer)

---

## Features

### WhatsApp Backup Archiver
Organise and preserve your WhatsApp media in a clean, human-readable structure.

<p align="center">
  <img src="docs/images/archive-structure.png" alt="WhatsApp Backup Archiver Output Structure" width="100%" />
</p>

<details>
<summary><b>View as plain-text tree</b></summary>

```text
<output>/
├── Contacts/
│   ├── Alice (0015550142)/         # Uses 00 prefix instead of +
│   │   ├── 2023/
│   │   │   ├── Received/
│   │   │   └── Sent/
│   │   └── 2024/
│   │       ├── Received/
│   │       └── Sent/
│   └── Unknown (0015550199)/       # Unsaved contact
│       └── 2022/Received/
├── Groups/                         # Sender name appended to filenames
│   ├── Family Chat/
│   │   ├── 2023/
│   │   │   └── IMG-20230115-WA0001_Alice.jpg
│   │   └── 2024/
│   │       └── VID-20240115-WA0002_Me.mp4
│   └── Work Team/2024/
├── _Orphaned/                      # Unreferenced Android media (--archive-orphans)
├── Whatsapp Databases/             # Decrypted msgstore.db, ChatStorage.sqlite, etc.
├── preserved_messages.db           # Deleted messages, polls, edits (-P) & imported .zip chats
├── .wa_media_archiver.db           # Archive cache & state tracking
├── wab-archiver.log                # Execution audit log
├── missing_media_report.csv        # Missing media report
├── duplicate_media_report.csv      # Deduplicated media audit
├── source_conflicts_report.csv     # Conflicting copies across backup roots (--wa-root)
└── orphaned_media_report.csv       # Orphaned media audit (--archive-orphans)
```

</details>

- **Clean, chronological archives**: Sorts media into `Contacts/` and `Groups/` by year and direction (`Sent/` & `Received/`), preserving original message timestamps and optionally embedding EXIF/video dates for Google Photos, Immich, and Apple Photos.
- **Cross-platform & incremental backups**: Supports Android (including automatic incremental backup merging) and iOS (local device backups & E2E iCloud), with smart tracking for contact renames and phone number changes.
- **WhatsApp chat export `.zip` import**: Import single or bulk folders of Android/iOS "Export chat" `.zip` files (with or without media)—either standalone with no phone backup required or safely added before an existing chat. Re-importing a text-only export with media later fills in missing files with zero duplicates.
- **Deleted message & chat preservation**: Retains deleted or revoked messages, chats, calls, polls, shared locations, and edit history across backup cycles.
- **Safe, repeatable runs**: Never overwrites existing media, skips identical files, merges multiple backup sources, and generates CSV audit reports.

→ **[Full Archiver Feature List & Guide](docs/archiver/index.md)**

### WhatsApp Backup Viewer
Explore and search your archived chats through a local web UI replicating WhatsApp Web.

<p align="center">
  <img src="docs/images/group-demo-1.webp" alt="WhatsApp Backup Viewer Demo" width="100%" />
</p>

- **Authentic WhatsApp Web experience**: Responsive desktop and mobile layout with light/dark themes, 5 languages, Communities, Call History, Starred bookmarks, Archived chats, and keyboard shortcuts.
- **Rich conversations & search**: Full-text and date search, interactive polls, in-chat call bubbles, pinned messages, edit history, group `@mentions`, and detailed chat info.
- **Media & offline voice transcription**: Voice note waveforms, circular video notes, full-screen gallery lightbox, and optional local AI transcription & summaries ([Voice Transcription Guide](docs/viewer/voice-transcription.md)).
- **Insights, contacts & static exports**: Global and per-chat statistics, contact renaming and address book import, offline WhatsApp Web avatar/bio enrichment ([Import Guide](docs/viewer/whatsapp-web-import.md)), and per-chat Markdown or offline HTML/ZIP export.
- **Built-in chat export `.zip` importer**: Drag and drop Android or iOS "Export chat" `.zip` files directly in the browser—works standalone with no full phone backup (marked with an **Imported** badge) or adds older history before an existing chat ([Chat Export Guide](docs/archiver/import-export-zip.md)).
- **Local-first deployment**: Runs offline with official Docker multi-arch images, reverse-proxy sub-path support, and external drive media links.

→ **[Full Viewer Feature List & Guide](docs/viewer/index.md)**

### WhatsApp Backup Sweeper
Safely reclaim storage on your Android phone by removing media already verified in your archive.

- **Zero-loss verification**: Deletes a file on your phone only after confirming it is cataloged, physically present locally, and matches its MD5 content hash (EXIF-stamp aware).
- **Flexible policies**: Target by age, reclaimed space quota, minimum file size, media type, or a single chat.
- **Protected & reversible**: Defaults to dry-run preview, protects starred/revoked/shared media and active backups, and supports precision restore and undo of the latest sweep.

→ **[Full Sweeper Guide](docs/sweeper/index.md)**

### WhatsApp Backup Helper
Lightweight, zero-dependency desktop utilities (also available as a standalone `wab-helper.pyz` download on GitHub Releases).

- **WhatsApp Web export**: Extracts contact/group avatars, unsaved push names, About bios, and Business profiles from a local Chromium or Firefox session for offline import into the viewer.
- **macOS iCloud backup collector**: Downloads and verifies end-to-end encrypted WhatsApp iOS backups from iCloud Drive with SHA-256 checks.

→ **[Full Helper Guide](docs/helper/index.md)**

---

## Installation & Quick Start

To organize and view your WhatsApp data on your computer, the tool needs two things from your phone: your **WhatsApp Database** and your **WhatsApp Media**.

Everything is processed **100% locally on your computer** — no data leaves your machine. See [docs/prerequisites.md](docs/prerequisites.md) for full system requirements.

---

### Step 1: Install the Tool

Ensure **Python 3.11+** is installed, then install from PyPI:

```bash
pip install whatsapp-backup-tools
```

> 💡 **Windows users:** If `pip` is not recognized, run `py -m pip install whatsapp-backup-tools` instead. If `wab-archiver` or `wab-viewer` is also not recognized after installing, run them as `py -m wab_archiver ...`, `py -m wab_viewer ...`, `py -m wab_sweeper ...`, or `py -m wab_helper ...`.
>
> 💡 **macOS / Linux users:** If `pip` reports `externally-managed-environment`, install with [`pipx`](https://pipx.pypa.io/) (`pipx install whatsapp-backup-tools`) or inside a virtual environment (`python3 -m venv .venv`).

<details>
<summary><b>Alternative installation methods (offline wheel, clone, or running without pip)</b></summary>

- **Pre-built wheel (.whl):** Download from [GitHub Releases](https://github.com/auanasgheps/whatsapp-backup-tools/releases) and run:
  ```bash
  pip install whatsapp_backup_tools-x.xx-py3-none-any.whl
  ```
- **Local clone:**
  ```bash
  git clone https://github.com/auanasgheps/whatsapp-backup-tools.git
  cd whatsapp-backup-tools
  pip install .
  ```
- **Docker (servers and NAS):** a multi-arch image is published on every release, see the [Docker Guide](docs/docker.md):
  ```bash
  docker pull ghcr.io/auanasgheps/whatsapp-backup-tools:latest
  ```
- **Manual execution without pip:**
  ```bash
  python -m wab_archiver --help
  python -m wab_viewer --help
  python -m wab_sweeper --help
  python -m wab_helper --help
  ```
</details>

---

### Step 2: Get the Files from Your Phone

Choose one of **three ways to start** for a complete end-to-end walkthrough:

| 🤖 Android Backup | 🍏 iOS / iPhone Backup | 📦 Chat Export (`.zip`) |
| :--- | :--- | :--- |
| **[Open Android Setup Guide →](docs/archiver/setup-android.md)** | **[Open iOS Setup Guide →](docs/archiver/setup-ios.md)** | **[Open Chat Export Guide →](docs/archiver/import-export-zip.md)** |
| • **E2E Encrypted Backup**: **Enabled** (64-character key)<br>• **Media Sync**: Pull automatically over USB or via Syncthing<br>• **Root**: *Not required* | • **E2E Encrypted Backup**: **Disabled**; recommended, back up via Finder (macOS) or Apple Devices / iTunes (Windows)<br>• **E2E Encrypted Backup**: **Enabled** (64-character key); longer setup and backup only on macOS | • **No full phone backup needed** (great quick start or for rescued/older chats)<br>• Drag-and-drop in `wab-viewer` or bulk import via `wab-archiver`<br>• Android & iOS exports, with or without media |

---

### Step 3: Archive & View *(Quick Summary)*

Already followed the platform guide above or have your backup files ready? Using a configuration file (`config.toml`) avoids entering long terminal paths on every run.

#### 1. Generate & Fill Your Configuration
Generate a platform-specific starter template in your current folder:

```bash
wab-archiver config generate android   # For Android
wab-archiver config generate ios       # For iOS / iPhone
wab-archiver config generate zip       # For Chat Export .zip files (writes example-import-config.toml)
```

Open `example-config.toml` (or `example-import-config.toml` for `.zip` imports), enter your settings (destination path, backup source, and encryption key, iOS backup path, or `.zip` folder), and save it as `config.toml` (or `import-config.toml`). See the [Configuration Guide](docs/archiver/configuration.md) for full descriptions of all options.

#### 2. Run the Archiver
Run a preview (`--dry-run`) first to verify your configuration and paths:

```bash
wab-archiver archive --dry-run
```

Once the dry run completes without errors, remove `--dry-run` to create your archive:

```bash
wab-archiver archive
```

Prefer running directly from the command line without a config file, or want to backfill EXIF timestamps on an existing archive? See the **[CLI Command Reference](docs/archiver/command-reference.md)** and **[Recipes & Workflows](docs/archiver/recipes.md)**.

#### 3. Open the Local Chat Viewer
Point `wab-viewer` to your archive output folder:

```bash
wab-viewer "/path/to/my-archive"
```

Your browser will open automatically at `http://127.0.0.1:5000` (keep the terminal window open while browsing, and press `Ctrl+C` in the terminal when you're done). You can also open an empty folder and drag-and-drop a WhatsApp "Export chat" `.zip` directly in the browser. See the [Viewer Guide](docs/viewer/index.md) for all features.

> 💡 **Optional — Restore Profile Pictures, Bios & Push Names:** Local mobile backups omit contact avatars (and Android backups omit push names, bios, and Business profiles without root). You can enrich them offline from a local WhatsApp Web browser session—see the [WhatsApp Web Import Guide](docs/viewer/whatsapp-web-import.md).

---

### Step 4: Reclaim Phone Storage (Optional, Android only)

Once your archive is verified, you can free up space on your Android device via ADB without losing your media. `wab-sweeper` always previews in dry-run mode first:

```bash
wab-sweeper config generate                              # Writes sweeper-example.config.toml
# Rename sweeper-example.config.toml to sweeper-config.toml and edit 'archive'
wab-sweeper sweep --config sweeper-config.toml           # Preview (dry-run)
wab-sweeper sweep --config sweeper-config.toml --execute # Delete verified files
```

See the **[Sweeper Guide](docs/sweeper/index.md)** for single-chat targeting, `restore`, and `undo`.

---

## Keeping Your Archive Up to Date

The whole suite is built for **safe, repeatable runs** on an existing archive:

1. **Archive new chats & media (`wab-archiver`):** Update your phone backup (plug in over USB, let Syncthing finish, click **Back Up Now** in Finder / Apple Devices, or download from iCloud with `wab-helper`), then run `wab-archiver archive`. New files are added, existing ones are skipped, and renamed contacts update automatically.
2. **View your latest history (`wab-viewer`):** Open `wab-viewer` again (or restart it if it's already running) to see your latest chats and media automatically.
3. **Free up phone space (`wab-sweeper`, Android, optional):** Run `wab-sweeper sweep` after archiving to safely clear backed-up media from your phone.
4. **Refresh profile pictures & bios (`wab-helper`, optional):** Re-run the WhatsApp Web export whenever you want updated avatars or contact details in the viewer.

See **[Re-running the Archiver](docs/archiver/index.md#re-running-the-archiver)** for more details on how updates work.

---

## Prerequisites

- **Python 3.11+** (core dependencies are installed automatically by `pip`).
- **Android**: In-app end-to-end encrypted backup enabled (no root required) and ADB installed.
- **iOS/iPadOS**: Local device backup with WhatsApp E2E backup disabled (recommended), or macOS + 64-digit key for E2E iCloud backups.

See **[docs/prerequisites.md](docs/prerequisites.md)** for full requirements, E2E setup, and extraction details.

---

## Known Limitations

### Archiver
- **iOS restore mode cannot exist**: Apple locks down app storage, so the Android `Media/` layout cannot be reconstructed on iOS.
- **iOS number change tracking is best-effort**: Saved contacts with a single number change consolidate automatically; others may appear as separate folders.
- **iOS E2E iCloud backup extraction** requires macOS via `wab-helper`.
- See **[Archiver Known Limitations](docs/archiver/index.md#known-limitations)** for full details.

### Viewer
- **Profile pictures, bios & push names**: Mobile backups omit avatars (and Android backups omit bios, push names, and Business profiles without root). You can restore them offline with the **[WhatsApp Web Import Guide](docs/viewer/whatsapp-web-import.md)**.
- **Recent Android previews**: Daily incremental backups omit link previews and media thumbnails; they appear after WhatsApp creates its next full backup (every 5–7 days or manually).
- See **[Viewer Known Limitations](docs/viewer/index.md#known-limitations)** for full technical details (including iOS read receipts).

### Sweeper
- **Android only**: iOS backups are read-only snapshots and Apple restricts direct app storage access, so `wab-sweeper` cannot delete or restore media on iPhones/iPads.

---

## Star History

<a href="https://www.star-history.com/?repos=auanasgheps%2Fwhatsapp-backup-tools&type=date&legend=top-left">
 <picture>
   <source media="(prefers-color-scheme: dark)" srcset="https://api.star-history.com/chart?repos=auanasgheps/whatsapp-backup-tools&type=date&theme=dark&legend=top-left" />
   <source media="(prefers-color-scheme: light)" srcset="https://api.star-history.com/chart?repos=auanasgheps/whatsapp-backup-tools&type=date&legend=top-left" />
   <img alt="Star History Chart" src="https://api.star-history.com/chart?repos=auanasgheps/whatsapp-backup-tools&type=date&legend=top-left" />
 </picture>
</a>

---

## Credits and Thanks

- Inspired by [Wa_Immich_Tagger](https://github.com/mac12m99/Wa_Immich_Tagger) by mac12m99 — provided the initial Android DB query pattern
- iOS backup reading approach inspired by [whatsapp-chat-exporter](https://github.com/KnugiHK/whatsapp-chat-exporter) by KnugiHK
- Decryption powered by [wa-crypt-tools](https://github.com/ElDavoo/wa-crypt-tools) (Android) and [iphone-backup-decrypt](https://github.com/jsharkey13/iphone_backup_decrypt) (iOS Device Backup)
- Initial iOS E2E Encrypted Backup research by @nnathan
- WebUI styled with [Pico CSS](https://picocss.com/)
- Protobuf schema and wire tag definitions cross-referenced with [wa-proto](https://github.com/wppconnect-team/wa-proto) by WPPConnect and [Baileys](https://github.com/WhiskeySockets/Baileys) by WhiskeySockets
---

## Development Philosophy

Handling personal communication archives requires high standards for data integrity and privacy. This project is built on three core engineering pillars:

- **Strict Verification**: Over **1,000 unit, integration, and UI tests** validate everything from multi-root media deduplication to SQLite transaction safety.
- **Domain Rigor**: Deep reverse-engineering of proprietary WhatsApp artifacts across both mobile operating systems (cryptographic pipelines, protobuf varints, and auxiliary databases), cross-checked against established open-source implementations to ensure structural accuracy.
- **Developed with AI**: Modern AI coding tools were leveraged as pair programmers to accelerate implementation and broaden test coverage, strictly guided by human architectural design and verified against automated CI suites.

---

## Disclaimer

WhatsApp Backup Tools are not affiliated, associated, authorised, endorsed by, or in any way officially connected with WhatsApp LLC, or any of its subsidiaries or its affiliates.

The project is provided 'as is' without any express or implied warranties.
