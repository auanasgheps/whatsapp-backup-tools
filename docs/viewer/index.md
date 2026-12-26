[← Back to Main Readme](../../README.md) • [Archiver Guide](../archiver/index.md) • [Sweeper Guide](../sweeper/index.md)

# WhatsApp Backup Viewer (`wab-viewer`)

Browse and search your archived WhatsApp chats offline through a local web UI replicating WhatsApp Web.

**WhatsApp Backup Viewer screenshots**

<p float="left">
  <img src="../images/viewer_dark.png" width="100%" alt="WhatsApp Backup Viewer Hero" />
</p>
<p float="left">
  <img src="../images/calls-view.png" width="49%" alt="WhatsApp Backup Viewer Dark Mode" />
  <img src="../images/viewer_clean.png" width="49%" alt="WhatsApp Backup Viewer Light Mode" /> 
</p>

## Quick Start

Run `wab-archiver` first to create your archive folder—or point `wab-viewer` at an empty folder and drag-and-drop a WhatsApp "Export chat" `.zip` right in the browser:

```bash
wab-viewer /path/to/archive
```

Your browser opens automatically at `http://127.0.0.1:5000`. Keep the terminal window open while browsing, and press `Ctrl+C` in the terminal when you are done. When you update your archive later with `wab-archiver`, `wab-viewer` automatically detects the new database on its next launch (pass `--rescan` only if you want to force a full cache and search-index rebuild).

```bash
# Example
wab-viewer ./output

# Custom port
wab-viewer ./output --port 8080

# Expose on the local network (accessible from other devices)
wab-viewer ./output --host 0.0.0.0

# Start server without opening a browser (e.g. headless or remote machine)
wab-viewer ./output --no-browser

# Rebuild the cache
wab-viewer ./output --rescan

# Serve under a sub-path behind a reverse proxy (also via WAB_BASE_PATH)
wab-viewer ./output --base-path /whatsapp

# Trust X-Forwarded-* headers from 1 reverse proxy (also via WAB_TRUST_PROXY)
wab-viewer ./output --trust-proxy 1

# Require a reverse-proxy auth header, restrict it to trusted proxy IPs, and redirect unauthenticated browsers
wab-viewer ./output --trust-proxy 1 --auth-header Remote-User --auth-login-url https://whatsapp.example.com/ --auth-trusted-proxies 127.0.0.1,172.18.0.0/16

# Enable verbose HTTP request logging (default is error only)
wab-viewer ./output --verbose

# Check the installed version
wab-viewer --version
```

By default, routine HTTP request logs (`GET /api/... 200`) are silenced to keep the console clean and focused on startup, cache, and error messages. Pass `--verbose` (or `-v`) to enable HTTP request logging for debugging.

## How It Works

On first run (or with `--rescan`), the viewer builds a local cache database (`.wa_viewer.db`) combining:

1. **Source WhatsApp database** (`msgstore.db` for Android, `ChatStorage.sqlite` for iOS) — timestamps, sender names, and text message bodies
2. **Archive database** (`.wa_media_archiver.db`) — maps original media paths to archived file locations
3. **Preserved messages database** (`preserved_messages.db`, optional) — retains messages deleted or revoked from the device when archived with `-P`, and stores chats imported from WhatsApp "Export chat" `.zip` files

> 💡 **No phone backup yet?** `wab-viewer` can also launch in **export-only mode** when only `preserved_messages.db` is present (from imported `.zip` chat exports) — no `msgstore.db` or `ChatStorage.sqlite` required. In that mode, tabs and filters that don't exist in `.zip` exports (**Calls**, **Starred**, **Archived**, **Unread**, and **Communities**) are hidden automatically.

## Features

### 🖥️ WhatsApp Web Experience & Navigation
- **Authentic WhatsApp Web UI**: Fast, responsive layout with dark and light themes, 5 customizable chat background presets (`Tinted`, `Doodles`, `Geometric`, `Botanical`, `Solid`), contact avatars with cleaned initials, customizable display scale, and regional date formats.
- **Multi-Language Interface**: Available in English, German, French, Italian, and Spanish. Automatically detects your browser language (`Auto`) or can be switched anytime in **Settings**.
- **Dedicated Navigation Tabs & Filters**: Browse **Chats**, **Communities** (expandable tree nesting Announcement groups, joined sub-groups, and unjoined sub-groups), **Call History**, **Starred Bookmarks**, and **Archived Chats**, with **Unread** / **Groups** filter pills and pinned chat indicators.
- **Two-Level Phone Layout**: On narrow screens ($\le 600\text{px}$), the chat list and detail conversation open as two responsive levels like the WhatsApp mobile app, with header back navigation and support for native swipe gestures.
- **Chat Header Overflow Menu**: A clean 3-dot dropdown menu in the conversation header tucks away secondary actions (Media Gallery, Starred Messages drawer, Chat Info, Chat Statistics, Export Chat), keeping the chat bar uncluttered.

### 💬 Rich Timeline & Interactive Messaging
- **In-Chat Call Bubbles**: Voice and video calls rendered chronologically in chat timelines with outcome, duration, and metadata popovers.
- **Dedicated Call History & Call Inspector**: Full-featured call log browser with call type filters (All, Missed, Video), two-line call cards, detailed Call Inspector side pane, and a "Jump to this Moment in Chat" button.
- **Starred Messages & Bookmarks Drawer**: Browse starred messages globally in the sidebar or per-chat in a slide-out drawer, with 1-click context jumping and a golden halo highlight animation.
- **Pinned Messages Banner Strip**: Authentic banner strip beneath the chat header to cycle through pinned messages (`1 of N`) and jump directly to them with an emerald highlight.
- **Interactive WhatsApp Polls**: Native poll cards with proportional vote bars, percentages, checkmarks, and an interactive "View votes" popup detailing voter identities (Android & iOS).
- **Group `@mentions` & `@all` Highlighting**: Mentions in group chats render as interactive badges opening 1-to-1 chats, with localized `@all` mentions highlighted and bolded.
- **Theme-Adaptive Group Sender Colors**: 10-color high-contrast participant palettes for group sender headers and quoted reply borders across dark and light themes.
- **Progressive Edit History**: Modified messages retain their pre-edited draft; click the "Edited" badge or "ⓘ" message details button to inspect original text and edit timestamps.
- **Collapsible Long Messages & Media Captions**: Long text and photo captions are trimmed with an accessible "Read More" / "Show Less" toggle, preserving formatting and complex emojis.
- **Revoked, View-Once, Forwarded & Business Badges**: Native tombstones ("This message was deleted"), view-once pills ("① Photo · Opened" / "Unopened"), broadcast indicators, "Forwarded" / "Forwarded many times" tags, disappearing message clock badges, and **Business** badges.
- **Expanded Chat Info Drawer**: View group role pills (`Creator & Admin`, `Creator`, `Group Admin`), search participants inline, jump to parent Communities or sibling groups, inspect **Groups in Common**, view iOS Contact "About" bios and business details, and copy phone numbers or message text in one click.
- **Shared Location Cards**: Location pins render with venue names, addresses, and direct Google Maps links.
- **Interactive Reply Jumping**: Reply bubbles jump to original quoted messages with highlight pulse and auto-expansion of collapsed quotes.

### 🎙️ Media, Waveforms & Video Notes
- **Voice Message Waveforms & Audio Player**: Interactive 64-bar sound waveforms with tap/drag scrubbing, adjustable playback speeds (`1x`, `1.2x`, `1.5x`, `2x`), and duration counters (Android amplitude extraction and iOS client-side Web Audio API).
- **Voice Note Transcription & AI Summary**: Transcribe voice notes locally via external OpenAI-compatible servers (Speaches, `whisper.cpp`) with word-level playback highlighting, click-to-seek, full-text search indexing, per-chat language/vocabulary hints, and optional Stage 2 AI summaries (Ollama, LM Studio). See the **[Voice Transcription Guide](voice-transcription.md)** for setup and model recommendations.
- **Circular Video Notes (Push-to-Video)**: Round video messages render in authentic circular bubbles with duration rings, play/pause controls, fullscreen viewing, and viewport-aware pausing.
- **In-Browser Gallery & Lightbox**: Full-screen photo/video lightbox with smooth slide transitions, image pre-loading, pan, and zoom. Categorized media browsing across Photos, Videos, Voice notes, Audio, Documents, Links, Stickers, and Contact cards (.vcf).
- **Dynamic Missing Media Placeholders**: When media is absent from disk, styled placeholder cards display blurred thumbnail previews saved inside your WhatsApp database.
- **Audio & Voice Note Differentiation**: Voice notes (PTT) and audio tracks are differentiated with dedicated gallery cards, duration badges, and built-in inline audio playback.
- **Media Streaming**: Videos and audio stream directly with HTTP Range support and video seeking; animated GIFs loop cleanly with click-to-play controls.

### 📦 Import WhatsApp Chat Exports (`.zip`)
Import Android or iOS WhatsApp "Export chat" `.zip` files (with or without media) straight from the browser—no command line needed. See the **[Chat Export `.zip` Import Guide](../archiver/import-export-zip.md)** for full details.
- **Three convenient entry points**: Click **Import a WhatsApp export (.zip)** on an empty Chats screen, open **Settings → Search & Database → Chat Export (.zip)**, or click **`⋮` → Import history (.zip)** inside any existing chat to target that chat directly.
- **Guided 3-step wizard**: Choose your `.zip` file, confirm who **"you"** are (and date order if ambiguous), preview whether older messages can safely join an existing chat (allowed when the export ends more than 24 hours earlier), and track live import progress.
- **Clear visual distinction**: Chats imported standalone from `.zip` exports show an **Imported** badge in the sidebar and chat header, and message details note their export origin rather than showing deleted-message badges.
- **Works in export-only mode**: Even without a full phone backup, you get Chats, media & gallery, search, date jump, Statistics, Contacts (including manual renaming and adding phone numbers for name-only exports—note CSV/vCard import only matches contacts that have phone numbers), Settings, and Markdown/HTML export.

### 📊 Statistics & Contact Management
- **Global & Per-Chat Statistics**: Explore archive-wide and per-chat analytics—message/media/call totals, archived vs. expected media space, hardlink deduplication savings, **Media Share by Chat** donut chart, 7×24 activity heatmaps, interactive time-series charts (`6M`–`All`) with hover tooltips, conversation streaks/starters, top active group members, largest groups, and accessible chart palettes in **Settings**.
- **Contact Management & Address Book Import**: Browse saved and unsaved contacts (with iOS push name hints), open 1-to-1 chats directly, rename contacts or group multi-number identities (automatically renaming media folders across databases), and import `.vcf` (vCard) or `.csv` address books with user-lock persistence across future archive runs.
- **WhatsApp Web Data Import**: Enrich your archive offline with contact & group avatars, unsaved contact push names (`~Name`), About bios, and verified Business profiles exported from a local Chromium or Firefox WhatsApp Web session (`wab-helper web-export` or standalone `wab-helper.pyz`), imported via **Settings → Search & Database**. See the **[WhatsApp Web Import Guide](whatsapp-web-import.md)**.

### 🔍 Search & Keyboard Shortcuts
- **Tab-Aware Universal Search**: Seamlessly adapts to the active tab—server-side full-text search across message bodies on Chats (including localized `@all` mentions), or instant filtering across Communities, Call History, Starred messages, and Archived chats. Matches formatted phone numbers and group descriptions.
- **Global Keyboard Shortcuts**: Instant focus via `/` or `Ctrl+K` / `Cmd+K`, and layered `Escape` dismissal for lightboxes, drawers, and panels.

### 📤 Per-Chat Static Export
Export any individual or group conversation directly from the chat header's 3-dot menu (`⋮` → **Export Chat**) in a slide-over flyout drawer, with a live pre-flight estimate of message count, word count, and media size:
- **Markdown (`.md`)**: A clean, low-token transcript optimized for both reading and LLM analysis. Groups messages under date headings, converts WhatsApp formatting (`*bold*`, `_italic_`, `~strike~`) while preserving code blocks, keeps document filenames while omitting noisy auto-generated media filenames, embeds saved voice note transcripts inline, formats replies as blockquotes, and omits system events and reactions.
- **Web page (`.html` / `.zip`)**: An offline, standalone WhatsApp-style archive that works directly from `file://` without running `wab-viewer`. Includes client-side pagination (500 messages per page) to keep huge chats responsive, a **Jump to month** selector, offline search, light/dark theme toggle, media lightbox, voice note playback (with saved transcripts inline), polls, calls, and location cards:
  - **Without media**: Downloads as a single self-contained `.html` file.
  - **With media**: Downloads as a `.zip` containing `index.html` and `media/`, with an **Include videos** sub-toggle if you want to keep photos, voice notes, stickers, GIFs, and documents while excluding large video files. Chats with more than 5,000 messages automatically split message data into `data/page_NNN.js` chunks for fast browser loading.
- **Configurable Time Span**: Export the full conversation (default) or narrow it to a custom **From** / **To** date range across both formats.

### 🛡️ Privacy, Storage & Deployment
- **100% Local & Offline**: All databases and assets run locally; no external network requests or analytics.
- **Docker & Sub-Path Hosting**: Run with the official [Docker setup](../docker.md) or serve under custom base URLs (e.g. `/whatsapp`) behind Nginx, Traefik, or Caddy via `--base-path` or `WAB_BASE_PATH`.
- **External Storage Support**: Seamlessly serves media folders (`Contacts/` and `Groups/`) placed on external drives via Linux/macOS symlinks or Windows NTFS Directory Junctions.
- **Preserved Messages & Chats**: Retains and badges messages deleted from device ("Delete for Me"), sender-revoked messages ("Delete for Everyone"), and deleted chats when archived with `-P` / `--preserve-deleted`.

## Cache Invalidation

The cache database (`.wa_viewer.db`) is rebuilt automatically when:

- You pass `--rescan` on startup
- The source WhatsApp database (`msgstore.db` or `ChatStorage.sqlite`)—or `preserved_messages.db` (including its active `-wal` file) in export-only mode—has changed (detected via file modification timestamp, file size, or inode)
- An internal viewer database schema upgrade occurs

## Privacy, Network Access & Self-Hosting *(Advanced)*

The server binds to `127.0.0.1` by default — it is not accessible from other machines on your network. No data leaves your machine. To access the viewer from another device on your LAN, pass `--host 0.0.0.0` (make sure your firewall allows the port).

### Storing Media on External Storage (Symlinks & Junctions)

If you have a large archive and prefer to keep heavy media folders (`Contacts/` and `Groups/`) on an external drive or secondary disk while keeping database files on your main drive, you can link them into your archive folder:

- **Linux & macOS (Symbolic Links)**:
  ```bash
  ln -s /path/to/external/Contacts /path/to/archive/Contacts
  ln -s /path/to/external/Groups /path/to/archive/Groups
  ```
- **Windows (NTFS Directory Junctions — no admin rights required)**:
  ```cmd
  mklink /J "C:\path\to\archive\Contacts" "D:\WhatsApp\Contacts"
  mklink /J "C:\path\to\archive\Groups" "D:\WhatsApp\Groups"
  ```

`wab-viewer` automatically recognizes `Contacts/` and `Groups/` links and serves full-size photos, videos, and audio securely from external storage.

### Reverse Proxy & Sub-Path Hosting

When hosting the viewer behind a reverse proxy (such as Nginx, Traefik, or Caddy) under a sub-path (for example, `https://my-server.local/whatsapp/`), specify the URL prefix using `--base-path` or the `WAB_BASE_PATH` environment variable:

```bash
# Via command-line argument
wab-viewer ./output --base-path /whatsapp

# Or via environment variable
export WAB_BASE_PATH=/whatsapp
wab-viewer ./output
```

The viewer's WSGI middleware adapts `SCRIPT_NAME` and `PATH_INFO` automatically, so your reverse proxy can either forward the path prefix as-is or strip it before proxying.

#### Example Nginx Configuration

```nginx
location /whatsapp/ {
    proxy_pass http://127.0.0.1:5000/;
    proxy_set_header Host $host;
    proxy_set_header X-Real-IP $remote_addr;
    proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
    proxy_set_header X-Forwarded-Proto $scheme;
}
```

#### Example Caddy Configuration

```caddy
handle_path /whatsapp/* {
    reverse_proxy 127.0.0.1:5000
}
```

> ⚠️ **Security Notice**: `wab-viewer` intentionally does not include built-in user authentication. When exposing the viewer over your local network or via a reverse proxy, delegate access control to an external proxy/IdP (Authelia, Authentik, `oauth2-proxy`, Cloudflare Access, or Tailscale), pass `--trust-proxy 1` (`WAB_TRUST_PROXY=1`), and keep port `5000` private behind the proxy. If port `5000` remains published locally, enable `--auth-header`, `--auth-login-url`, and `--auth-trusted-proxies` (`WAB_AUTH_HEADER`, `WAB_AUTH_LOGIN_URL`, `WAB_AUTH_TRUSTED_PROXIES`) so unauthenticated visits redirect to your IdP/proxy and forged headers from non-proxy IPs are rejected. See [Reverse Proxy & External Authentication](../docker.md#reverse-proxy--external-authentication) for copy-paste Traefik, Caddy, Nginx, and Tailscale examples, and use `GET /api/health` for liveness probes.

## Troubleshooting

**No chats appear in the sidebar**

- Verify `msgstore.db` (Android), `ChatStorage.sqlite` (iOS), or `preserved_messages.db` (imported `.zip` chat exports) is in the `Whatsapp Databases` subfolder (or directly in the output directory)
- If you haven't imported anything yet, click **Import a WhatsApp export (.zip)** directly in the empty Chats pane or run `wab-archiver` first
- Run with `--rescan` to force a cache rebuild and check the console output for warnings

**Media files return 404**

- Ensure the source database (`msgstore.db`, `ChatStorage.sqlite`, or `preserved_messages.db`) is present in the archive directory (`Whatsapp Databases/` or root)
- Verify that the archived media files have not been moved or renamed after archiving

**Text messages are missing**

- Ensure you have not excluded message tables or run with a corrupted WhatsApp database. The viewer requires a valid `msgstore.db`, `ChatStorage.sqlite`, or `preserved_messages.db` to load messages.

## Known Limitations

- **Profile pictures are not included in local backups** — neither Android nor iOS backups store contact or group avatar image files. **Addressed by the WhatsApp Web importer:** exporting from a local Chromium or Firefox WhatsApp Web session (`wab-helper web-export` or standalone `wab-helper.pyz`) restores them offline (see the **[WhatsApp Web Import Guide](whatsapp-web-import.md)**).
- **Android push names, About/Bio text, and Business profiles are not included in local backups** — they live inside WhatsApp's private `wa.db`, which requires root to extract. **Addressed by the WhatsApp Web importer:** exporting from a local Chromium or Firefox WhatsApp Web session restores them offline without root (see the **[WhatsApp Web Import Guide](whatsapp-web-import.md)**). On iOS, this metadata is included in `ChatStorage.sqlite` and `ContactsV2.sqlite` when present.
- **iOS read and played receipts require `MessagingInfraDatabase.sqlite`.** On modern iOS backups (v2.24+), delivery, read, and voice message played timestamps are read directly from `MessagingInfraDatabase.sqlite`. For older backups or messages not recorded in it (such as those sent via web or companion devices), the viewer falls back to `ChatStorage.sqlite`'s `ZRECEIPTINFO`, which shows "Read (time not stored)" when a read state is confirmed without a timestamp.
- **Recent Android link and media previews**: If messages were imported from WhatsApp's daily incremental backups, link previews and quoted media thumbnails will not show an image preview yet. WhatsApp omits image previews from these small updates to save mobile data. They will appear automatically once WhatsApp runs its next full base backup on your phone (typically created every 5 to 7 days, or via a manual backup in WhatsApp settings) and you update your archive, as the viewer operates completely offline and never connects to the internet to download missing files.

---

## Navigation

- **Guides**: [Chat Export `.zip` Import](../archiver/import-export-zip.md) • [Voice Transcription & AI Summary](voice-transcription.md) • [WhatsApp Web Data Import](whatsapp-web-import.md)
- **Previous**: [Archiver Guide & Workflow](../archiver/index.md)
- **Next**: [Sweeper Guide (`wab-sweeper`)](../sweeper/index.md)
- **Home**: [Main Project Readme](../../README.md)

