# WhatsApp Backup Tools v0.100

Version 0.100 is here and is the icing on the cake!

This version brings many new features that enhance your experience: **support for voice note transcription**, **offline WhatsApp Web data enrichment**, and **standalone per-chat exports**!

Connect **your own local** speech-to-text server to transcribe and search voice messages with word-synced highlighting, import cached profile pictures and bios from a local WhatsApp Web browser session without rooting your phone, and export any conversation to LLM-friendly Markdown or a self-contained offline HTML archive.

On the archiving side, `wab-archiver` adds orphaned Android media recovery and expanded non-destructive media timestamp tagging (`.png`, `.m4v`, `.opus`, `.ogg`, and `.mp3`), while `wab-viewer` introduces a redesigned Settings experience, richer search results, and a faster multi-threaded local server.

As usual, your feedback is highly appreciated!

---

#### **Release highlights:**

> 🎙️ **Local Voice Note Transcription & AI Summary**:
> Transcribe WhatsApp voice notes locally using your own OpenAI-compatible speech-to-text server (such as Speaches, LocalAI, `whisper.cpp`, or `parakeet.cpp`) with optional AI Summary (via Ollama or LM Studio). Follow along with word-by-word playback highlighting, optionally stream live transcripts as they generate, click any word to seek, search spoken audio across your archive, and automate new voice notes on a quiet-hours schedule. See the [Voice Transcription Guide](docs/viewer/voice-transcription.md).

<img src="docs/images/release-notes-v0.100/voice-note-transcript.png" alt="Voice Note Transcript" width="30%" />

> 🖼️ **WhatsApp Web Data Import (Avatars, Push Names & Bios)**:
> Your regular WhatsApp backups are missing some data. You can now get it back, by enriching your offline archive with contact and group profile pictures, unsaved contact push names (`~Name`), "About" bios, and verified Business profiles extracted locally from a WhatsApp Web session on a browser. Bundle your browser's cached data with `wab-helper web-export` (or the standalone `wab-helper.pyz` download) and upload it in **Settings → Search & Database**. See the [WhatsApp Web Import Guide](docs/viewer/whatsapp-web-import.md).

<img src="docs/images/release-notes-v0.100/chat-list-avatars.png" alt="Chat List Avatars" height="49%" />
<img src="docs/images/release-notes-v0.100/web-data-import.png" alt="Web Data Import" width="49%" />

> 📤 **Per-Chat Static Export (Markdown & Offline HTML/ZIP)**:
> Export any 1-to-1 or group chat—full history or a custom date range—from the chat menu (`⋮` → **Export Chat**). Save a clean, token-efficient **Markdown (`.md`)** transcript ready for reading or AI analysis, or generate a standalone **Static HTML** archive (`.html` without media, or `.zip` with media and an optional video toggle) that opens directly in any browser without running `wab-viewer`.

<img src="docs/images/release-notes-v0.100/chat-export.png" alt="Chat Export" height="49%" />

> ⚙️ **Redesigned Settings with Cross-Tab Search & Live Previews**:
> Navigate a new two-pane Settings layout organized into clear categories (**Appearance**, **Language & Format**, **Search & Database**, **Voice & AI**, **Schedule & Tasks**, and **About & Shortcuts**). Search across every setting in real time, preview chat backgrounds and chart color palettes live, and browse comfortably on mobile screens.

<img src="docs/images/release-notes-v0.100/settings.png" alt="Settings" width="49%" />

> 🗂️ **Orphaned Android Media Recovery & Expanded Media Timestamps**:
> Recover unreferenced photos, videos, and documents left behind in `WhatsApp/Media/` into `_Orphaned/` using `--archive-orphans`, and preserve original message timestamps directly inside `.png` images, `.m4v` videos, `.opus`/`.ogg` voice notes, and `.mp3` audio files—without re-encoding or overwriting existing dates—for accurate chronological sorting in photo and media libraries.

> 📝 **Platform-Specific & Better-Guided Config Templates**:
> Generate cleaner starter configs with `wab-archiver config generate android` or `wab-archiver config generate ios` to include only the settings relevant to your phone, or omit the platform for the full template. Every config template (for the archiver, sweeper, and Docker) now includes clearer, plain-language explanations, quick-start steps, defaults, and examples so setup is effortless.

> 🛠️ **Notable Fixes**:
> - **Better Android Contact Resolution**: Historical chats, calls, and contacts from people who changed phone numbers now show their saved name automatically, and contact imports handle special formatting and local numbers cleanly.
> - **No More "Unknown Group" Entries on Android**: Hidden empty group placeholders no longer appear at the bottom of the Groups list, unnamed active groups and Community Announcement channels show proper names, and Community General chats and announcement badges are displayed accurately.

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
- **Platform-Specific Config Templates (`config generate android|ios`)**: Generate a focused starter `example-config.toml` tailored to either Android or iOS instead of sorting through unrelated settings. Omit the platform (`wab-archiver config generate`) to continue generating the full template.
- **Expanded Media Timestamp Tagging (`.png`, `.m4v`, `.opus`, `.ogg`, `.mp3`)**: `wab-archiver --exif-timestamps` and `wab-archiver update-metadata` now write original WhatsApp message timestamps directly into `.png` images, `.m4v` videos, `.opus`/`.ogg` voice notes, and `.mp3` audio files without re-encoding or re-compressing. Existing embedded dates (including camera capture dates, compressed XMP metadata, ID3 tags, and video timestamps) are strictly preserved, hardlinks are never modified, and Android's shared audio folders (`Media/WhatsApp Audio/` and `Media/WhatsApp Business Audio/`) are skipped for both voice notes and `.mp3` files.
- **Android Orphaned Media Archiving (`--archive-orphans`)**: Scans `WhatsApp/Media/` after archiving active chats to copy unreferenced media files (such as media from deleted chats) into `<output>/_Orphaned/` with subfolder structure preserved and a summary written to `orphaned_media_report.csv`, automatically skipping cache folders, stickers, profile photos, temp files, and 0-byte files.
- **Android Wi-Fi & USB ADB Support in Docker**: The official Docker image now includes ADB, so you can pull backups directly with `wab-archiver --from-adb` and run `wab-sweeper` over Wi-Fi (Wireless Debugging) or Linux USB passthrough without needing a separate sync tool. Set `ANDROID_USER_HOME` to a writable mounted folder (such as `/config/.android`) to keep your phone paired across container updates—see the [Docker Guide](docs/docker.md#using-adb-wi-fi--usb).

#### ⚡ Improvements
- **Clearer Config & Docker Template Comments**: Expanded every generated `config.toml` template, the Docker example config, and the Docker `.env` template with plain-language explanations, quick-start checklists, and examples, pre-enabling recommended options (deleted message preservation, duplicate space saving, and media date tagging) out of the box while grouping advanced automation settings neatly at the bottom.
- **Redesigned Android & iOS Setup Guides**: Reworked the setup guides, prerequisites, and README into plain-language walkthroughs using `config.toml` (`wab-archiver config generate android` or `ios`), adding step-by-step Android USB Debugging instructions, macOS Finder shortcuts for finding iPhone backups, Windows/macOS install tips, and a quick guide for updating your archive later.
- **iOS Clearer Non-Encrypted iCloud Backup Errors**: When pointed at a regular (non-End-to-End Encrypted) iCloud backup, `wab-archiver` now fails with a clear message explaining why it cannot be decrypted and guiding you to enable End-to-End Encrypted Backup or use a local iTunes/Finder backup (`--ios-backup`).
- **Android Smarter Contact Import & Local Number Matching**: Hardened contact reading to handle invisible formatting characters, slashes, special dashes, non-Latin digits, multi-line contact names, and `=` signs in names. Local phone numbers saved without a country code are also automatically matched when there is a single unambiguous match in your chat history.

#### 🐛 Bug Fixes
- **Config Loader & Monitoring Webhook Reliability**: Automatic Windows path fixing in `config.toml` now only touches path fields (never passwords or other values) and works cleanly on read-only Docker config mounts. Uptime Kuma failure alerts now update status parameters cleanly without duplicating them or logging secret webhook tokens.
- **Legacy Media Metadata Backfill (`update-metadata`)**: Automatically picks up previously skipped `.png`, `.m4v`, `.opus`/`.ogg`, and non-shared `.mp3` files on your next `wab-archiver update-metadata` run without requiring `--force`, while safely keeping per-file progress if a run is interrupted. Also ensures existing creation or modification dates inside MP4/MOV/M4V/3GP/M4A videos are never overwritten.
- **Android End-to-End Encrypted Backup Transition Crash**: Fixed a crash when running an archive shortly after enabling End-to-End Encrypted Backup on Android while older backup files from before the switch were still on the device. Outdated incremental backup files from the previous backup format or date are now safely ignored with a clear warning advising you to re-run once WhatsApp finishes creating the new backup.
- **Android Unnamed Group Routing & Name Retention**: Media and shared contacts from Android groups without a saved group name are now correctly archived under `Groups/` instead of `Contacts/`, and incremental backup updates no longer clear existing group names.
- **iOS Encrypted Backup Streaming, Journal Extraction & View-Once Audio**: Local iPhone backup extraction now captures uncheckpointed journal files alongside WhatsApp databases so recent messages and contacts are never missed, archives iOS view-once audio messages, and streams large encrypted iCloud backups directly to disk with significantly lower memory usage.

---

### 🛠️ WhatsApp Helper

#### ✨ New Features
- **Rich Browser Profile Identification**: `wab-helper web-export` displays each browser profile's linked WhatsApp phone number, push name, signed-in browser account email, and recent activity to make choosing the right profile effortless.
- **Unified Desktop Helper (`wab-helper` & Standalone `wab-helper.pyz`)**: Consolidates desktop-side data collection into one zero-dependency CLI (`wab-helper web-export` for extracting WhatsApp Web avatars and metadata, and `wab-helper icloud-backup` for collecting encrypted iOS iCloud backups on macOS). Included with `pip install` and attached as a standalone `wab-helper.pyz` file on GitHub Releases. See the [Helper Guide](docs/helper/index.md).

#### 🐛 Bug Fixes
- **Browser Lock Detection & iCloud Download Stability**: `wab-helper icloud-backup` now handles actively finishing macOS iCloud downloads without crashing, while `wab-helper web-export` more reliably detects running browsers on macOS/Linux, supports newer Chromium data formats and non-standard home paths, and avoids bundling duplicate preview avatars.

---

### 🧹 WhatsApp Sweeper

#### ⚡ Improvements
- **Clearer Config Template & Help Guidance**: Generated sweeper templates now explain dry-run safety, time cutoffs, space quotas, valid media types, protection flags, and single-chat targeting in plain language, recommend saving the file as `sweeper-config.toml` so it never overwrites your archiver `config.toml`, and pair with simpler CLI help text and documentation.

#### 🐛 Bug Fixes
- **Android Deletion Safety, Crash Recovery & Undo Reliability**: Hardened retention and protection checks so unknown-age orphan files never bypass age cutoffs, `exclude_sent` and preserved-message protections cover shared and orphan media, interrupted sweeps are reconciled before `undo --last`, failed or partial restores are cleaned up and retried properly, and dry-run previews write skipped-file audit reports without creating a sweeper database.

---

### 🌐 WhatsApp Viewer

#### ✨ New Features
- **Offline Voice Note Transcription & AI Summary**: Transcribe voice notes locally with your own OpenAI-compatible server (**Speaches**, **LocalAI**, **`whisper.cpp`**, or **`parakeet.cpp`**) and optional AI Summary (**Ollama** or **LM Studio**), complete with optional live streaming captions for visible messages, segmented **Summary / Original** switching, word-synced playback highlighting and click-to-seek, full-text search indexing, per-chat batch controls (**Pause / Resume**, **Cancel**, **Retry failed**) with a compact toolbar progress pill, **Keep chat transcribed automatically** with a configurable quiet-hours **Transcription Schedule** and **Task Log**, vocabulary hints and deterministic word/regex **Transcript Replacements**, optional automatic WAV conversion via `ffmpeg` for WAV-only servers, and per-chat or global transcript clearing.
- **Per-Chat Static Export (Markdown & Offline HTML/ZIP)**: Export any conversation from `⋮` → **Export Chat** in a slide-over drawer showing live message, word, and media size estimates across your full history or a custom date range. Choose **Markdown (`.md`)** for clean, token-efficient transcripts with inline voice transcriptions and reply blockquotes, or **Static HTML** (single `.html` without media, or `.zip` with media and an **Include videos** option) featuring 500-message pagination, a month jumper, offline search, light/dark themes, media lightbox, polls, and call cards.
- **Redesigned Settings Modal with Search & Live Previews**: Reorganized **Settings** into a two-pane master-detail dialog with grouped tabs, live cross-tab search (`/` shortcut), instant previews for chat backgrounds, chart palettes, and date formats, and a two-level navigation layout on mobile screens.
- **Richer Chat & Group Search Results**: Chat and group matches in sidebar search now show circular avatars (or announcement icons), formatted phone numbers inline next to contact names, and last message previews.
- **WhatsApp Web Data Import (Avatars, Push Names, Bios & Business Profiles)**: Extract cached contact/group profile pictures, unsaved contact push names (`~Name`), "About" bios, and verified Business profiles locally from a closed Chromium browser profile using `wab-helper web-export` (or the standalone `wab-helper.pyz`), and import the resulting `.zip` bundle in **Settings → Search & Database** (with account-overlap warnings and one-click clearing) without ever overwriting your saved or manually renamed contacts.

#### ⚡ Improvements
- **Clearer, Plain-Language Interface & Documentation**: Rewrote technical labels, tooltips, and descriptions across Settings, Statistics, Contacts, Export, Voice Transcription, and the accompanying user guides into clear, everyday language.
- **Customizable Archive Statistics**: Choose which summary cards and charts appear in **Archive Statistics** from the new **Sections** menu in the statistics header or under **Settings → Appearance**, with hidden sections skipped automatically so the dashboard loads faster.
- **Faster Chat Info & Business Status Loading**: Accelerated Chat Info drawer opening and Business status detection across large archives.
- **Faster Concurrent Local Server**: Switched the built-in web server to Waitress for smoother multi-threaded media streaming and better responsiveness across tabs.
- **Media Share Limit & Scrollable Statistics Cards**: Pick **Top 5**, **Top 10**, **Top 20**, or **All** chats in **Media Share by Chat** (with automatic fallback to **By Count** when size data is unavailable), and scroll smoothly inside long ranked lists and chart legends without stretching the page.
- **Single-Line Global Search Snippets**: Multi-line messages and long voice note transcripts in global search results now collapse onto a single compact line centered around the matched search term.
- **Streamlined Voice Transcription Controls**: Added a unified status bar during transcription and AI summarization, updated the inline transcribe button to a captions icon that disables once transcribed to prevent accidental re-runs, and improved error messages when a configured STT model is missing on the server.

#### 🐛 Bug Fixes
- **Archived Chat Navigation & Pane Restoration**: Fixed opening archived chats from global search (with an **Archived** badge on results), **Communities**, **Groups in Common**, **Contacts**, and **Calls**/**Starred** jumps, and ensured closing Statistics or Contacts restores the active archived conversation cleanly.
- **Contact Button Contrast & Modal Accessibility**: Fixed light-theme text readability on primary buttons in **Contacts Management**, and added proper keyboard focus trapping and shortcut isolation (`/` and `Ctrl+K` / `Cmd+K`) inside open Settings and map dialogs.
- **Contacts Import, Emoji Reactions & Search Reliability**: Contact imports now handle UTF-16/Windows-1252 files, larger CSV fields, and multi-line vCard names cleanly; multi-codepoint emoji reactions (such as skin tones, flags, and combined emojis) display intact; and searching for words like `AND` or `OR` no longer triggers search syntax errors.
- **Gallery, Chat Info, Contacts Refresh & Voice Playback Stability**: Fixed a crash when long voice transcripts auto-expand during word-synced playback, stopped gallery load errors from triggering continuous retries or stuck spinners, ensured **Contacts** refreshes instead of closing after edits, and prevented stale data from overwriting panels when switching chats quickly.
- **Link Preview Bubble Width**: Capped the width of message bubbles containing link previews so wide preview banners stay aligned with media bubbles instead of stretching across the conversation pane.
- **Preserved Search Index Across Transcription Edits**: Deleting or updating voice note transcriptions now updates the search index incrementally without wiping and rebuilding the full archive search index.
- **Reaction Details Localization**: Translated remaining untranslated labels and reaction counts in the message reaction details popup across all supported languages.
- **Static Export Layout & Media Folder Privacy**: Fixed `You` sender badge spacing, date separators, and media size estimates (`KB`/`MB`/`GB`) in static HTML exports, and organized exported `.zip` media folders by year and direction (`Sent`/`Received`) so internal hardlinked paths from other chats are never exposed.
- **Upward Pagination & Scroll Stability**: Fixed edge cases where incomplete recent caches, older call logs, or multiple messages sharing the exact same timestamp could prevent upward scrolling or cause unexpected scroll jumps.
- **Voice Transcription Accuracy, Recovery & UI Polish**: Reconstructed whole-word timestamps when transcription servers emit subword tokens so karaoke highlighting aligns accurately, surfaced repetition-loop errors clearly instead of showing "No speech detected", ensured AI summaries render cleanly instead of falling back to word-timed raw text, prevented batch or streaming transcription jobs from getting stuck after unexpected errors, and fixed duplicate loading spinners and dropdown/checkbox styling in the transcription drawer.
- **WhatsApp Web Import Reliability**: Fixed an issue where WhatsApp Web exports could return zero contacts on newer Chromium profiles or updated business stores, and ensured imported avatars display properly on phone-less 1-to-1 calls.
- **Android Migrated Contact Names**: Fixed historical chats, calls, starred messages, and **Contacts** entries from contacts who changed their phone number showing up as raw numbers or **Unknown**. They now automatically inherit the contact's saved name—working immediately on existing archives without needing to re-run `wab-archiver`.
- **Android Unknown Groups & Community Channels**: Removed hidden empty group placeholders from the bottom of the **Groups** tab, added fallback name resolution for active unnamed groups (via group history and participant names), and fixed Community **Announcements** badges, naming, and **General** chat nesting.
- **iOS Full-Text Search Accuracy**: Fixed iOS message-type handling during search indexing so links, documents, GIFs, and stickers are indexed accurately.
