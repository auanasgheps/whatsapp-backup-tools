# WhatsApp Backup Tools v0.90

Version 0.90 is another packed release for _WhatsApp Backup Tools_!

The suite welcomes a new tool: **WhatsApp Sweeper** (`wab-sweeper`) which assist you to safely reclaim storage on your Android phone.

E2E encrypted backups on iOS are now supported, albeit the extraction procedure requires more steps than regular backups and is limited to MacOS.

The Viewer now features Global & Per-Chat Statistics, Contact Management with vCard/CSV import, Communities & Group Hierarchies, and Multi-Language Support. 
The Viewer has reached complete feature parity with WhatsApp Web (where possible)!

Finally, _WhatsApp Backup Tools_ can be easily hosted on your server using the official Docker Images and Compose template.

---

#### **Release highlights:**

> 🧹 **WhatsApp Sweeper (`wab-sweeper`) — Reclaim Android Storage**:
> Free up gigabytes on your Android phone by removing media files that are already safely verified in your archive, with checksum verification, dry-run mode by default, cross-chat and starred-message protection, one-command undo, and precision restoration back to your phone whenever you need them.

> 🔐 **iOS End-to-End Encrypted iCloud Backups**:
> Extract and archive WhatsApp data directly from End-to-End Encrypted iCloud backups using your 64-character encryption key, assisted by an interactive macOS helper that downloads and verifies your backup files.

> 📊 **Global & Per-Chat Statistics Dashboards**:
> Dive into your messaging history with rich analytics across your entire archive or individual conversations. Featuring 7×24 activity heatmaps, conversation streaks, top active group members, largest groups, preserved chats breakdowns, call summaries, and storage savings from duplicate media linking.

<p align="left">
<img src="docs/images/release-notes/image1.png" alt="Archive Statistics" width="49%" />
<img src="docs/images/release-notes/image2.png" alt="Chat Statistics" width="49%" />
</p>

> 📇 **Contact Management & Address Book Import**:
> Manage saved and unsaved contacts directly in the Viewer, jump straight into 1-to-1 conversations, rename contacts or group multiple numbers together (with automatic media folder renaming), and import `.vcf` (vCard) or `.csv` address books while keeping your edits locked across future backups.

<img src="docs/images/release-notes/image3.png" alt="Contacts Management" width="49%" />


> 🏘️ **Communities & Group Hierarchies**:
> Browse WhatsApp Communities in a dedicated filter tab with an expandable tree view showing Announcement groups, joined sub-groups, and unjoined sub-groups, plus quick links between sibling groups in Chat Info.

<img src="docs/images/release-notes/image4.png" alt="Communities" width="49%" />

> 🌍 **_Guten Morgen, Bonjour, Buonasera, Buenas Noches!_**: 
> In addition to English, you can enjoy the WhatsApp Viewer in German, French, Italian, or Spanish with automatic browser language detection.

<img src="docs/images/release-notes/image5.png" alt="Viewer Languages" width="25%" />

> ⚙️ **Redesigned Viewer Settings & Customization**:
> Personalize your reading experience in the new 2-column Settings modal—choose from 5 chat background presets (`Teal / Sand`, `Doodles`, `Geometric`, `Botanical`, and `Solid`), adjust display scale, pick an accessible Statistics color palette with live preview, switch languages or date formats, and manage search indexing and database optimization.

<img src="docs/images/release-notes/image6.png" alt="Viewer Settings" width="40%" />

> 📌 **Offline Chat Parity & Richer Chat Info**:
> See pinned chats, unread counts and an **Unread** filter, disappearing message timers, Business badges, forwarded tags, group role pills (`Creator`, `Group Admin`), contact "About" bios (iOS), and **Groups in Common** right inside your offline archive.

<img src="docs/images/release-notes/image7.png" alt="Pinned and unread messages" width="40%" />

_Pinned and unread messages_

> 🐳 **Official Docker Images & Backup Monitoring**:
> Run the Viewer or Archiver in Docker with zero-config environment variables, a ready-to-use `docker-compose.yml`, schedule automated runs with Ofelia, and get instant success/failure alerts via Uptime Kuma or Healthchecks.io (`--ping-url`).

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

---

### 📁 WhatsApp Archiver

#### ✨ New Features
- **Backup Monitoring Notifications (`--ping-url` & `--ping-format`)**: Automatically send success or failure status pings to Uptime Kuma or Healthchecks.io when an archive run completes, making it easy to monitor scheduled backups.
- **Contact Lock Persistence**: Preserves contact names and folder mappings you edit or import in the Viewer across future archive runs until you explicitly unlock them.
- **Docker Image & Environment Configuration**: Official Docker images are now published on every release, supporting `WAB_MODE`, `WAB_CONFIG`, `WAB_ARCHIVE_DIR`, and `WAB_PORT` environment variables along with `docker-compose.yml`, `env.example`, and Ofelia sidecar scheduling examples.
- **Enhanced Deleted Message Preservation**: Preserves even more context when messages are deleted or revoked—including forwarded and frequently forwarded labels, broadcast indicators, grouped photo albums, quoted reply thumbnails, view-once status (opened/unopened), pinned status, and disappearing chat timers.
- **Android Pinned Chat Settings Sync**: Automatically pulls and decrypts your Android chat settings backup when available so pinned chats appear accurately in the viewer.
- **iOS End-to-End Encrypted iCloud Backup Support**: Decrypt and archive WhatsApp chats and media directly from End-to-End Encrypted iCloud backups, complete with an interactive macOS collection helper to download, verify, and export your iCloud backup files.
- **iOS System Address Book Contact Matching**: Automatically extracts your iPhone's system Address Book from iTunes/Finder backups so saved contact names appear accurately even when WhatsApp's own contact list is incomplete.

#### ⚡ Improvements
- **Automatic Database Discovery (`--msgstore` & `--wa-root`)**: `--msgstore` now accepts a folder path and is automatically detected inside your `--wa-root` backup folder when omitted, making CLI commands and config files shorter.
- **Clearer Restore Command Descriptions**: Updated CLI help and guides to clearly distinguish offline archive reconstruction (`wab-archiver restore`) from restoring media back to a connected Android phone (`wab-sweeper restore`).
- **iOS Saved Contacts & Push Name Separation**: Keeps iOS display/push names separate from your saved address book so group media filenames stay readable without adding unsaved contacts to your 1-to-1 folders or saved contact list.

#### 🐛 Bug Fixes
- **Configuration Template Location (`config generate`)**: Fixed `wab-archiver config generate` to write `example-config.toml` in your current working folder instead of the package installation directory.
- **Folder Rename Database Sync**: Fixed duplicate and stale archive path entries that could occur when renaming contact or group folders across runs.
- **Android ADB Staging & Pull Sync**: Fixed an issue where files removed from ADB staging could be skipped during pulls or reported as missing even when already safely archived on disk.
- **Android Incremental Update False Preservation**: Fixed an issue where live messages updated with link previews or reactions during an incremental backup could be mistakenly treated as deleted and marked as preserved.
- **Android Pinned Message Preservation**: Fixed an issue where pinned-in-chat status and expiry timestamps could be missed when preserving deleted Android messages.
- **Android UTF-16 Contacts Support**: Added automatic encoding detection so contacts files exported from Windows PowerShell (`UTF-16` / `BOM`) load cleanly.
- **iOS Encrypted Backup Unlock Compatibility**: Fixed an issue where unlocking encrypted iPhone backups could fail with an unexpected error when using newer versions of the iPhone backup decryption library.

---

### 🧹 WhatsApp Sweeper

#### ✨ New Tool
- **Android Media Sweeper & Precision Restitution (`wab-sweeper`)**: Safely reclaim storage on your Android device by removing media files that are verified in your archive—and restore them back to your phone anytime. Includes a 4-gate verification pipeline with checksum checks, dry-run mode by default, interactive safety confirmations, cross-chat forwarding protection, starred and preserved message protection, filters by chat/age/size/media type, target free-space quotas, and one-command undo (`wab-sweeper undo --last`).

---

### 🌐 WhatsApp Viewer

#### ✨ New Features
- **Broadcast & View-Once Preserved Badges**: Preserved messages now display broadcast indicators and view-once status badges (`Opened` / `Unopened`) in the chat timeline.
- **Chat Info Drawer, Contact Bio & Groups in Common**: Expanded the Chat Info panel with group role pills (`Creator & Admin`, `Creator`, `Group Admin`), inline participant search, one-click copying for phone numbers and message text, and a **Groups in Common** list with instant navigation. For iPhone backups, Contact Info also shows the contact's "About" bio and business details.
- **Communities & Group Hierarchies**: Browse WhatsApp Communities in a dedicated **Communities** filter tab with an expandable tree nesting Announcement groups, joined sub-groups, and unjoined sub-groups, plus a clickable Community header and sibling group list in Chat Info.
- **Contact Management & vCard/CSV Import**: Browse all saved and unsaved contacts (with push name hints for iOS), click any contact with an active 1-to-1 chat to open it immediately, rename contacts or group multi-number contacts with automatic media folder renaming, and import `.vcf` (vCard) or `.csv` address books with conflict preview.
- **Customizable Chat Backgrounds**: Personalize your conversation view in Settings with 5 dual-theme WhatsApp-style background presets (`Tinted`, `Doodles`, `Geometric`, `Botanical`, and `Solid`).
- **Docker Container Hosting**: Run the viewer in Docker with out-of-the-box defaults (`WAB_MODE=viewer`, `WAB_PORT`, `WAB_ARCHIVE_DIR`) and the included `docker-compose.yml` and `env.example` templates.
- **Forwarded & Frequently Forwarded Tags**: Messages forwarded from other conversations now show an authentic "Forwarded" or "Forwarded many times" indicator above the message content.
- **Global & Per-Chat Statistics Dashboards**: View detailed analytics across your entire archive or individual conversations—including message, media, and call totals, archived vs. expected media space, an interactive **Media Share by Conversation** donut chart (by size or file count), 7×24 activity heatmaps, interactive time-series charts with instant hover tooltips, range presets (`6M`, `1Y`, `2Y`, `5Y`, `All`), and grouping (`Auto`, `Months`, `Quarters`, `Years`), conversation streaks, conversation starters, voice note and call duration breakdowns (with averages and medians), top active group members with time-window filters (`All`, `12M`, `3M`, `1M`), largest groups (with an option to include or exclude Communities), a **Preserved Chats** breakdown with click-to-open navigation, storage saved by duplicate linking, and an accessible color palette selector in Settings—with click-through links to jump straight to chats or messages.
- **Group `@all` Mention Highlighting & Search**: `@all` mentions in group chats are highlighted, bolded, and localized in your selected language (`@all`, `@alle`, `@tous`, `@tutti`, `@todos`), and can be searched directly in the search bar.
- **Multi-Language Interface (`en`, `de`, `fr`, `it`, `es`)**: Full viewer localization in English, German, French, Italian, and Spanish using official WhatsApp terminology, with automatic browser language detection and a manual language selector in Settings.
- **Pinned Chats, Unread Badges, Disappearing Clocks & Business Pills**: Chat lists now display pinned chat icons, an **Unread** filter pill with unread message counts, disappearing message clock badges on avatars, and a **Business** badge in the chat header and Chat Info panel.

#### ⚡ Improvements
- **Faster Chat Scrolling & Background Search Indexing**: Improved message rendering and scroll handling so loaded photos and videos stay smooth without flickering while scrolling. Background full-text search indexing now runs in a prioritized queue so switching chats stays responsive.
- **Faster Global Statistics & Responsive Layout**: Accelerated Global Statistics loading on large archives and improved header wrapping and tooltip placement on narrower windows and mobile screens.
- **Instant Contact Chat Opening**: Removed redundant background lookups when opening 1-to-1 chats by loading business details directly with the chat list.
- **Interactive Chart Tooltips & Settings Layout**: Added instant, theme-aware hover and keyboard tooltips to activity charts (with 1:1 vs. group breakdowns), helpful info tooltips across Statistics cards, and a cleaner 2-column Settings modal with a dropdown statistics palette preview.

#### 🐛 Bug Fixes
- **Avatar Initials Cleanup**: Stripped punctuation and decorative symbols when generating chat avatar initials, falling back cleanly for emoji-only or punctuation-only names.
- **Chat Info Alignment & Localization**: Fixed vertical alignment of long labels (such as "Disappearing messages") in Contact Info and localized all remaining labels in Chat Info, in-chat search status, and call event descriptions.
- **Chat List Preview Mentions**: Mentioned contacts and `@all` tags now display their resolved names in sidebar conversation previews instead of raw internal IDs.
- **First-Frame Video Previews in Chat View**: Videos and circular video notes in the chat timeline now reliably show their first-frame preview before playback.
- **Group Active Member Accuracy**: Excluded former group members from active participation totals so group participation percentages remain accurate.
- **Group Read Receipt Deduplication**: Fixed duplicate participant entries in group message read and delivery receipts across both Android and iOS backups.
- **Media Gallery & Archive View**: Fixed archived media counts and category pills (including per-tab Received/Sent counts), light-theme archive year header contrast, lightbox navigation across collapsed years, and localized gallery status notices.
- **Android Business Badge Detection**: Fixed an issue where standard personal Android chats could be mistakenly marked as Business accounts.
- **iOS Pinned Chat Detection**: Fixed detection of pinned chats in iPhone backups that use WhatsApp's far-future timestamp sentinel.
