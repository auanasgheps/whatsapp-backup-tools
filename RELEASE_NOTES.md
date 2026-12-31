# WhatsApp Backup Tools v0.110

Version 0.110 is a polish, stability, and maintainability release with a focused set of new capabilities.

This update introduces **native WhatsApp Chat Export (`.zip`) importing** directly from your browser or the command line, **secondary WhatsApp account support** on iOS and Android, **Firefox support** for WhatsApp Web data exports, **reverse-proxy sign-in protection** for self-hosted setups, and **audio sticker recognition** (audio extraction is not possible yet); alongside smoother chat loading/scrolling, a major under-the-hood refactor, and important reliability fixes for Android backups, deleted message preservation, and contact resolution.

As usual, your feedback is highly appreciated!

---

#### **Release highlights:**

> 📦 **WhatsApp Chat Export (`.zip`) Import (Browser & CLI)**:
> Turn standard WhatsApp `.zip` exports into browsable, searchable archives—even if you do not have a full phone backup. Import one or many exports from the command line, or drag and drop them into the new 3-step wizard in **WhatsApp Viewer**. Older exports can also be safely merged ahead of an existing phone backup for the same chat without creating duplicates. Inspired by PR #29 (`@iX315`). See the [Chat Export Import Guide](docs/archiver/import-export-zip.md).

> 👥 **Secondary WhatsApp Account Support (iOS & Android)**:
> Using WhatsApp's built-in multi-account feature on iOS or Android? You can now archive your secondary account into its own separate archive folder by setting `account = "secondary"` in your config file (or passing `--account secondary`, or targeting a specific account folder ID)—covering encrypted and unencrypted iPhone backups, Android USB (ADB), and local or Syncthing folders (from #36). See the [Multi-Account Configuration Guide](docs/archiver/configuration.md#5-multi-account-configuration-account).

> 🦊 **Firefox Support in WhatsApp Helper**:
> `wab-helper web-export` now supports **Firefox** across Windows, macOS, and Linux (including Flatpak and Snap), so you can collect cached profile pictures, push names, and bios even if you do not use a Chromium-based browser.

> 🔐 **Reverse-Proxy Sign-In Protection & Health Check**:
> Self-host **WhatsApp Viewer** behind Authelia, Authentik, Traefik, Caddy, Nginx, or Tailscale Serve with built-in sign-in header checks, trusted proxy protection, login redirects, and a lightweight `/api/health` endpoint for Docker and uptime monitors. See the [Docker Guide](docs/docker.md).

> 🏗️ **Major Under-the-Hood Refactor & Testing Expansion**:
> Large core modules across the archiver, viewer, and UI test suite were broken into smaller, focused components with shared internal building blocks. For you, that means cleaner behavior, fewer regressions, and faster future updates—backed by a broad new suite of end-to-end tests covering multi-run backups, incremental updates, `.zip` imports, restores, and failure recovery.

> 🛠️ **Notable Enhancements and Fixes**:
> - **Android ADB Contacts Permission Detection**: Detects when an Android phone blocks ADB from reading contacts instead of silently continuing with unnamed chats, showing clear guidance and allowing a manual contacts CSV file alongside ADB backups (from #37).
> - **Android Incremental Backups & Deleted Data Preservation**: Incremental updates now handle recreated entities and deleted chats cleanly without losing messages, preserve pre-edit text across updates, keep deleted call logs and group member lists intact, and protect messages revoked between backups.
> - **Newer Android Contacts & Legacy Folder Cleanup**: Newer Android contacts now resolve properly to their real phone number and saved name, and legacy placeholder contact folders are automatically merged or cleaned up on your next run.
> - **Broader WhatsApp Web Name Enrichment**: Cached push names from WhatsApp Web now also appear in quoted replies, polls, reactions, read receipts, group creator info, last-message previews, and system notices.
> - **Smoother Chat Loading & Scrolling**: Background read-ahead prefetching and speed-adaptive lookahead load nearby message pages before you hit the edge, with a compact loading pill shown only when waiting at the top or bottom boundary.
> - **Safer Filenames for Shared Documents & Links**: Automatically cleans up unsupported characters, trailing dots, reserved Windows names, and overly long titles when saving archived documents and link shortcuts, (fixes #35).
> - **Upgraded Preservation Database Repair**: Fixed a crash affecting older iOS preservation databases that were missing voice-note waveform data.

---

### 🚀 How to Upgrade

#### Python (pip)

```bash
pip install --upgrade whatsapp-backup-tools
```

> 💡 **Windows users:** If `pip` is not recognized, run `py -m pip install --upgrade whatsapp-backup-tools` instead.

#### Docker

Pull the latest image:

```bash
docker pull ghcr.io/auanasgheps/whatsapp-backup-tools:latest
```

If you are using Docker Compose, update and recreate your containers:

```bash
docker compose pull && docker compose up -d
```

See the [Docker Guide](docs/docker.md) for full setup instructions.

#### Standalone Desktop Helper (Optional)

If you want to collect WhatsApp Web data or macOS iCloud backups from your desktop without installing the full package, download **`wab-helper.pyz`** from the release assets below and run it with Python 3.11+:

```bash
python3 wab-helper.pyz web-export
python3 wab-helper.pyz icloud-backup
```

See the [Helper Guide](docs/helper/index.md) for details.

---

### 📁 WhatsApp Archiver

#### ✨ New Features
- **Chat Export (`.zip`) Import**: Import native WhatsApp `.zip` chat exports (single files or folders of exports) via the command line, with a dedicated `config generate zip` starter template, automatic date-order detection across 64 Android and 41 iOS languages, duplicate-safe upgrades from "without media" to "with media", optional merging into older chat history ahead of a live backup, and full `--dry-run` previews. See the [Chat Export Import Guide](docs/archiver/import-export-zip.md).
- **Android Audio Stickers Support**: Archives audio files attached to Android audio stickers alongside the sticker images, includes them in orphaned media detection, and keeps them properly linked when messages are updated or deleted.
- **Chat Export (`.zip`) Import**: Import native WhatsApp `.zip` chat exports (single files or folders of exports) via the command line, with a dedicated `config generate zip` starter template, automatic date-order detection across 64 Android and 41 iOS languages, call and system event classification, duplicate-safe upgrades from "without media" to "with media", optional merging into older chat history ahead of a live backup, and full `--dry-run` previews. See the [Chat Export Import Guide](docs/archiver/import-export-zip.md).
- **Secondary WhatsApp Account Support**: Archive secondary accounts created with WhatsApp's built-in multi-account feature on both iOS and Android using `account = "secondary"` (or a specific account folder ID) in your config file or `--account` on the command line. Works with encrypted and unencrypted iPhone backups, Android USB (ADB), and local or Syncthing folders—failing clearly if the account is missing or ambiguous rather than falling back to your main account (from #36). See the [Multi-Account Configuration Guide](docs/archiver/configuration.md#5-multi-account-configuration-account).
- **Android Audio Stickers Recognition**: Recognizes Android audio stickers, keeps their metadata properly linked when messages are updated or deleted, and tracks them in orphaned media detection. Audio extraction is not possible yet.

#### ⚡ Improvements
- **Clearer Config Templates & Setup Guides**: Moved the encrypted backup key setting next to the WhatsApp folder setting with clearer instructions for encrypted backups, clarified the difference between the Android staging folder and final archive folder, and added expandable non-`pip` usage tips to both Android and iOS setup guides.
- **Major Codebase Reorganization & Reliability Testing**: Split the archiver, deletion preservation, and incremental merge engines into smaller, focused modules with shared internal helpers, making future fixes and maintenance much safer. Added extensive multi-run end-to-end tests covering full backup lifecycles, `.zip` imports, iOS encrypted iCloud backups, hybrid sources, identity changes, restores, and failure recovery.

#### 🐛 Bug Fixes
- **Chat Export Import Reliability**: Hardened `.zip` import handling for very large archives and attachments (low memory usage), root `.txt` document attachments, 1-to-1 chat renames, spaced AM/PM timestamps, special international characters, poll and location parsing, edited/deleted markers, and extensionless documents. Also protected already-saved media if a final post-save health check fails.
- **Chat Export Import Reliability**: Hardened `.zip` import handling for very large archives and attachments (low memory usage), root `.txt` document attachments, 1-to-1 chat renames, spaced AM/PM timestamps, special international characters, filenames with trailing dots or spaces, poll and location parsing, edited/deleted markers, and extensionless documents. Also protected already-saved media if a final post-save health check fails.
- **Missing Waveform Data Repair on Upgraded Archives**: Automatically repairs older upgraded preservation databases that were missing voice-note waveform data instead of crashing during backup runs.
- **Windows Filename Safety for Documents & Links**: Automatically cleans up unsupported characters (such as quotes, colons, or question marks), trailing dots, reserved Windows names, and overly long document titles when archiving media and contact cards, preventing copy failures on Windows while keeping restores and **WhatsApp Sweeper** working smoothly (fixes #35). 
- **Android ADB Contacts Permission Detection**: Detects when an Android phone blocks ADB from reading contacts instead of silently producing an archive with unnamed chats, failing clearly with device setting tips and letting you supply a manual CSV contacts file alongside an ADB backup (from #37).
- **Android Newer Contacts & Legacy Folder Cleanup**: Newer Android contacts whose 1-to-1 chats are stored behind internal hidden IDs instead of phone numbers now resolve to their real phone number and saved name when archiving media and contacts. Legacy placeholder contact folders are automatically renamed, merged, or cleaned up on your next run (preserving custom locked names and deduplicating identical files).
- **Android Incremental Backup & Deleted Data Preservation**: Improved incremental replay to delete removed records before applying updates (preventing collisions with recreated chats or contacts), preserve messages belonging to chats deleted in the same update, keep deleted call logs and group member lists, save pre-revocation and pre-edit text across updates, fix admin-revoked message handling, validate backup header counts, and safely skip corrupted trailing ZIP entries when all declared files extract cleanly.

---

### 🛠️ WhatsApp Helper

#### ✨ New Features
- **Firefox Support for WhatsApp Web Data Export**: `wab-helper web-export` now discovers and reads **Firefox** profiles across Windows, macOS, and Linux (including Flatpak and Snap), sharing the same deduplicated `.zip` export flow as Chromium browsers.

#### ⚡ Improvements
- **Faster Firefox Cache Scanning & Clearer Prompts**: Optimized Firefox cache scanning with live progress updates, and improved browser-lock notices with a built-in re-check prompt so you can close the browser and retry without restarting.

---

### 🧹 WhatsApp Sweeper

#### ⚡ Improvements
- **Protected Chat Export Media**: Media imported from WhatsApp `.zip` chat exports is now explicitly excluded from device restore and sweep matching, so it never interferes with phone cleanup or restoration.

---

### 🌐 WhatsApp Viewer

#### ✨ New Features
- **Browser Chat Export (`.zip`) Import Wizard**: Import WhatsApp `.zip` exports right inside **WhatsApp Viewer** from **Settings → Search & Database**, the empty chat pane, or any open chat's `⋮` menu (**Import history (`.zip`)**). Review detected speakers, confirm ambiguous date formats, choose whether to merge into an existing chat, and watch live import progress without leaving your browser.
- **Reverse-Proxy Sign-In & Health Check**: Added opt-in reverse-proxy awareness, trusted proxy IP allowlists (blocking spoofed sign-in headers), forwarded user-header verification, login redirects, and a lightweight `/api/health` endpoint for Docker and reverse-proxy setups. See the [Viewer Guide](docs/viewer/index.md) and [Docker Guide](docs/docker.md).
- **Android Audio Sticker Playback & Export**: Play audio attached to Android audio stickers directly from an accessible sound button on the sticker (stopping automatically when switching chats), and include sticker audio in offline HTML/ZIP exports.
- **iOS Sound Sticker Badges**: Detects iOS sound stickers and shows a clear badge when the sticker sound file is not stored locally in the backup.
- **Android Audio Sticker Recognition**: Recognizes Android audio stickers and displays a subtle corner badge on the sticker when audio is not available (audio extraction is not possible yet). Supports inline playback and offline export when sticker audio is present.
- **iOS Sound Sticker Recognition**: Recognizes iOS sound stickers and shows a clear badge on the sticker indicating that the sticker sound is unavailable (audio extraction is not possible yet).

#### ⚡ Improvements
- **Export-Only Archive Mode**: Open **WhatsApp Viewer** on an archive containing only imported `.zip` chats—with no phone database required—complete with search, stats, media browsing, contact management, and subtle import attribution badges.
- **Major Viewer Refactor & Cleaner Architecture**: Split oversized backend query, hydration, route, frontend statistics, and UI test modules into smaller, focused files for faster navigation, cleaner maintenance, and easier testing.
- **Smoother Chat Loading & Scrolling**: Added background read-ahead prefetching and speed-adaptive lookahead so older and newer pages load before you reach the edge, paired with a compact loading pill that appears at the top or bottom edge only while waiting for more messages.

#### 🐛 Bug Fixes
- **Broader WhatsApp Web Name Enrichment**: Cached push names from WhatsApp Web now also fill in missing names for quoted replies, polls, reactions, read receipts, group creators, last-message previews, and system notices—while never overriding your saved contacts.
- **Export-Only Media, Search & Storage Fixes**: Fixed document/link/media counts, storage size calculations for merged chats, extensionless file detection, contact rename syncing, and search indexing locks in export-only and merged archives.
