[← Back to Main Readme](../../README.md) • [Viewer Guide](index.md) • [Archiver Guide](../archiver/index.md) • [Sweeper Guide](../sweeper/index.md)

# WhatsApp Web Data Import (Avatars, Bios & Business Profiles)

`wab-viewer` can enrich your offline archive with **contact and group profile pictures**, **unsaved contact push names (`~Name`)**, **"About" bios**, and **verified WhatsApp Business profiles** extracted locally from a Chromium-based desktop browser or **Firefox** where you have used **WhatsApp Web**—without rooting your phone.

> **100% Local & Offline** — `wab-helper web-export` reads only the contact details and cached profile pictures your browser has already saved on your computer when you used WhatsApp Web. No network requests are made, no login tokens are touched, and no message content leaves your machine.
>
> **Looking to import messages and media instead?** This guide is for enriching avatars, bios, and push names from your browser. To import a WhatsApp *"Export chat"* `.zip` file containing chat history and media, see the **[Chat Export `.zip` Import Guide](../archiver/import-export-zip.md)**.

---

## Table of Contents

- [Why Use This?](#why-use-this)
- [How It Works](#how-it-works)
- [Requirements & Supported Browsers](#requirements--supported-browsers)
- [Step 1: Export Data from WhatsApp Web](#step-1-export-data-from-whatsapp-web)
- [Step 2: Import into `wab-viewer`](#step-2-import-into-wab-viewer)
- [What Gets Enriched & Name Precedence](#what-gets-enriched--name-precedence)
- [Updating or Clearing Imported Data](#updating-or-clearing-imported-data)
- [Privacy & Security](#privacy--security)
- [Troubleshooting](#troubleshooting)

---

## Why Use This?

Local mobile WhatsApp backups do not contain everything you see in WhatsApp on your phone:

- **Profile Pictures (Android & iOS)**: Neither Android backups nor iOS backups include contact or group avatar image files.
- **Android Push Names, Bios & Business Profiles**: On non-rooted Android devices, WhatsApp excludes `wa.db` from local backups, so unsaved contacts show only phone numbers and contact "About" bios and Business details are missing.
- **iOS E2E iCloud Backups Without Contacts**: If you archived an iOS E2E iCloud backup without a local device backup for contacts, WhatsApp Web enrichment can restore push names, bios, and avatars for cached contacts.

---

## How It Works

```mermaid
flowchart LR
    A["Local Browser Profile<br/>(IndexedDB + Disk Cache)"] --> B["wab-helper web-export<br/>(Browser Closed)"]
    B --> C["Portable .zip Bundle<br/>(manifest.json + avatars/)"]
    C --> D["wab-viewer Settings<br/>Search & Database"]
    D --> E["Enriched Viewer UI<br/>Avatars, Bios, Push Names, Business"]
```

1. **Extract (`wab-helper web-export`)**: Reads the contact names, group titles, bios, Business profiles, and cached profile pictures that your browser has already saved locally from WhatsApp Web.
2. **Bundle**: Packages that metadata and avatar images into a portable `.zip` file (`wa_web_<browser>_<profile>_<timestamp>.zip`).
3. **Import (`wab-viewer`)**: Validates the `.zip` and stores the metadata in `.wa_viewer.db` and avatar images in `Whatsapp Databases/.avatars/`.

---

## Requirements & Supported Browsers

- **Python 3.11+** to run `wab-helper web-export` (uses only the Python standard library—zero third-party dependencies). Use either the installed `wab-helper` command or the standalone `wab-helper.pyz` download from GitHub Releases.
- **An existing WhatsApp Web session**: You must have signed in to [web.whatsapp.com](https://web.whatsapp.com/) in a supported desktop browser at least once so your local profile contains synced contact metadata and cached avatars.
- **Supported Browsers** (Windows, macOS, and Linux, including Flatpak and Snap packages):
  - **Mozilla Firefox**
  - **Google Chrome** / **Chrome Beta**
  - **Microsoft Edge**
  - **Chromium**
  - **Brave**
  - **Vivaldi**
  - **Opera** / **Opera GX**
  - **Arc**
  - **Yandex**
  - **Cốc Cốc** (`CocCoc`)
  - **DuckDuckGo**

> ⚠️ **Safari is not supported.** Close the target browser completely before running the exporter so no profile lock is held.

---

## Step 1: Export Data from WhatsApp Web

1. Ensure you are signed in to [web.whatsapp.com](https://web.whatsapp.com/) in a supported desktop browser (Chromium-based or Firefox). 
   - If you're doing this only for extraction purposes, use Whatsapp Web for a while, let it sync all info from your phone and scroll your chat / contact list to cache as many avatars as possible. Whatsapp Web does not load everything at once, and the script does only pull data that has been cached.
2. **Close your browser completely** (on Windows and macOS, check the system tray / menu bar to ensure background browser processes are not still running).
3. Run the exporter using the installed `wab-helper` CLI (or download the standalone `wab-helper.pyz` from GitHub Releases and run `python3 wab-helper.pyz web-export` — no `whatsapp-backup-tools` installation or third-party packages required):

```bash
wab-helper web-export
```

If multiple browser profiles contain WhatsApp Web data, the script lists them and prompts you to choose one, then writes `wa_web_<browser>_<profile>_<timestamp>.zip` in your current working directory.

### Useful CLI Options

| Flag | Description |
| :--- | :--- |
| `--list-profiles` | List all discovered WhatsApp Web browser profiles and their lock status, then exit. |
| `--browser <NAME>` | Filter discovered profiles by browser name (e.g., `Chrome`, `Firefox`, `Microsoft Edge`, `Brave`). |
| `--profile <NAME>` | Filter discovered profiles by profile folder or display name (e.g., `Default`). |
| `-o`, `--output <PATH>` | Custom destination `.zip` path (default: `./wa_web_<browser>_<profile>_<timestamp>.zip`). |
| `-y`, `--yes` | Skip interactive confirmation when exactly one matching profile is found. |
| `-v`, `--verbose` | Print additional progress and extraction statistics. |

**Example (non-interactive export from Edge's default profile):**

```bash
wab-helper web-export --browser "Microsoft Edge" --profile "Default" -y -o ./wa_web_bundle.zip
```

> 💡 **Portable across machines:** Download `wab-helper.pyz` from GitHub Releases and run `python3 wab-helper.pyz web-export` on your desktop/laptop, then upload the resulting `.zip` to `wab-viewer` running on another machine, NAS, or Docker container. See the [`wab-helper` guide](../helper/index.md) for details.

---

## Step 2: Import into `wab-viewer`

1. Start `wab-viewer` and open it in your browser.
2. Click the **Settings** (gear) icon and open **Search & Database**.
3. Scroll to **WhatsApp Web Data**.
4. Drag and drop your `.zip` bundle into the dropzone, or click **Choose file…** to select it from disk (maximum upload size: 256 MiB).

Once uploaded, `wab-viewer` displays a summary of imported contacts, groups, and avatars, along with the source browser, profile, and OS.

> ⚠️ **Low Overlap Warning:** If fewer than 10% of the imported entries match contacts or groups in your archive, `wab-viewer` displays a warning so you can verify that you exported the WhatsApp Web profile belonging to the same WhatsApp account.

---

## What Gets Enriched & Name Precedence

| Data Type | Where It Appears in `wab-viewer` | Precedence Rules |
| :--- | :--- | :--- |
| **Profile Pictures (Avatars)** | Chat list, chat header, Chat Info drawer, Contacts tab, Call History, Starred sidebar, and Communities | Displayed for contacts and groups with a cached avatar in the bundle. |
| **Push Names (`~Name`)** | Chat list, chat header, mentions, and Contacts tab | **Never overwrites** saved address book names or manual renames/locks made in `wab-viewer`. Only fills in fallback phone-number / `@lid` / `Unknown` entries. |
| **About / Bio Text** | Chat Info drawer and Contacts tab | Fills in missing bios (and supplements iOS backups when absent). |
| **Verified Business Profiles** | Chat list, chat header, and Chat Info drawer (**Business** badge & details) | Enriches verified business names and metadata where missing or unsaved. |

---

## Updating or Clearing Imported Data

- **Updating**: To refresh avatars or newly added contacts, run `wab-helper web-export` again and upload the new `.zip` bundle in **Settings → Search & Database**.
- **Clearing**: Click **Clear imported data** in **Settings → Search & Database → WhatsApp Web Data** to remove all imported WhatsApp Web metadata and cached avatars from `.wa_viewer.db` and `Whatsapp Databases/.avatars/`. Your archived chats, messages, and saved/renamed contacts are not modified.

---

## Privacy & Security

- **Offline-only & read-only**: `wab-helper web-export` reads your browser's local cache files without modifying your browser profile or connecting to the internet.
- **No chat messages or credentials**: Only contact/group metadata and cached avatar images are extracted.
- **Safe import validation**: `wab-viewer` validates archive paths, size limits, and image formats before saving imported avatars.

<details>
<summary><b>Technical details (storage format & upload validation)</b></summary>

- Reads WhatsApp Web's `model-storage` IndexedDB (`contact`, `verified-business-name`, `profile-pic-thumb`) from **Chromium** LevelDB SSTables/WAL logs (V8 `SerializedScriptValue`) or **Firefox** SQLite databases (raw Snappy + SpiderMonkey `StructuredClone`).
- Matches cached `/v/t61...` avatar images from Chromium's HTTP disk cache (Blockfile and SimpleCache) or Firefox's `cache2/entries/` cache.
- `wab-viewer` enforces Zip Slip path checks, decompressed size caps, and strict JPEG/PNG/WebP magic-byte verification on all avatar files.

</details>

---

## Troubleshooting

**Browser profile is locked**
- Close every window of the target browser before running `wab-helper web-export`.
- On Windows, check the system tray (or Task Manager) for background browser processes (e.g., Chrome/Edge "Continue running background apps when closed").

**No WhatsApp Web profiles found**
- Confirm you have logged into [web.whatsapp.com](https://web.whatsapp.com/) in one of the [supported browsers](#requirements--supported-browsers) and waited for the initial chat/contact sync to finish.
- Run `wab-helper web-export --list-profiles -v` to see which browser directories were scanned.

**Some contacts or groups are still missing avatars**
- WhatsApp Web only stores avatar images in your browser's disk cache for contacts and groups whose profile pictures have been loaded while browsing WhatsApp Web. Scrolling through your chats or opening contact info in WhatsApp Web before closing the browser and re-exporting can populate additional cached avatars.

**Low overlap warning after importing**
- Verify that the browser profile you exported is signed into the **same WhatsApp account** as the backup opened in `wab-viewer`.

---

## Navigation

- **Previous**: [Viewer Guide (`wab-viewer`)](index.md)
- **Related**: [Voice Transcription & AI Summary](voice-transcription.md) • [Archiver Guide](../archiver/index.md)
- **Home**: [Main Project Readme](../../README.md)
