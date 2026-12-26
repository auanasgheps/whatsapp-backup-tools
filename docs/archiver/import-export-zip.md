[← Back to Main Readme](../../README.md) • [Archiver Guide](index.md) • [Viewer Guide](../viewer/index.md) • [Sweeper Guide](../sweeper/index.md)

# Import WhatsApp Chat Exports (`.zip`)

Have you saved chats using WhatsApp's built-in **Export chat** feature? You can import those `.zip` files directly into WhatsApp Backup Tools—with or without media—and browse them in the same clean folders and offline web viewer as a full phone backup.

> **100% Local & Private** — Your `.zip` files are processed entirely on your computer. No data leaves your machine, and your original `.zip` files are never modified.

---

## Table of Contents

- [When to Use This](#when-to-use-this)
- [What's Covered & Known Limitations](#whats-covered--known-limitations)
- [How to Export a Chat from WhatsApp](#how-to-export-a-chat-from-whatsapp)
- [Option A — Import in the Browser (Easiest, Single Chat)](#option-a-import-in-the-browser-easiest-single-chat)
- [Option B — Import from the Command Line (Single or Bulk Folders)](#option-b-import-from-the-command-line-single-or-bulk-folders)
- [Contacts & Names](#contacts-names)
- [Smart Safety & Re-Import Behavior](#smart-safety-re-import-behavior)
- [Using `wab-viewer` Without a Phone Backup](#using-wab-viewer-without-a-phone-backup)
- [Troubleshooting](#troubleshooting)

---

## When to Use This

Importing `.zip` chat exports works well in three situations:

- **Start right away with no phone backup**: Browse and search exported chats in `wab-viewer` without ADB, a 64-digit encryption key, or an iTunes/Finder backup.
- **Rescue old chats**: Bring back conversations exported from an older phone or deleted account.
- **Fill in older history**: Add messages from an older `.zip` export before the start of an existing chat already in your archive.

### Full Phone Backup vs. Chat Export (`.zip`)

| Feature | Full Phone Backup (Android / iOS) | WhatsApp Chat Export (`.zip`) |
| :--- | :--- | :--- |
| **Message limit** | Complete history on your phone | Capped by WhatsApp (up to 40,000 text / 10,000 media messages) |
| **Setup required** | ADB / 64-digit key (Android) or iPhone backup (iOS) | Just the `.zip` file and your name or phone number |
| **Photos, videos, voice notes & docs** | Yes | Yes (when exported **With media**) |
| **Polls, locations & deleted/edited notes** | Yes (including full vote details & edit drafts) | Basic text labels (vote counts on iOS; edited badge only) |
| **Reactions, replies, calls & read receipts** | Yes | Not included by WhatsApp in `.zip` exports |
| **Best for** | Complete, ongoing backups | Quick starts, rescued chats, or older history |

> 💡 **Tip:** You can start with `.zip` exports today and switch to (or add) a full Android/iOS backup in the same archive folder later.

---

## What's Covered & Known Limitations

Even though a lot of effort has gone into recognizing WhatsApp's export wording across dozens of languages, plain `.txt` chat exports are a **very imperfect way of exporting your data**: **WhatsApp itself strips out a lot of information** when creating a `.zip` export (such as replies, reactions, read receipts, and full message details). **That limitation is a big reason this project exists**—full Android and iOS backups store the complete, structured history of your chats, whereas `.zip` exports only provide a simplified, incomplete text snapshot.

Because WhatsApp changes its export format over time and words things differently across Android, iOS, and phone languages, **older or future `.zip` exports may contain events or message types that do not map cleanly** (for example, appearing as regular text instead of a system notice or missing-media label).

### What Chat Exports (`.zip`) Cover

| Message / Event Type | Status | Notes |
| :--- | :--- | :--- |
| **Text messages & emojis** | Covered | Including multiline messages and links |
| **Photos, videos, GIFs, stickers & voice notes** | Covered | Included when exported **With media**; otherwise shown as a media placeholder |
| **Documents & contact cards** | Covered | Preserved with original filenames when attached; extensionless files are auto-detected |
| **Missing / omitted media notes** | Covered | Recognized across 64 Android and 41 iOS languages; custom wording can be added manually |
| **View-once placeholders** | Covered | Shown as view-once notices when labeled in the export |
| **Edited messages** | Partial | Shows an edited badge; original wording before the edit is not in the export |
| **Deleted messages** | Partial | Shows that a message was deleted (by you, someone else, or an admin); original content is gone |
| **Polls** | Partial | Question and options are imported (with vote counts on iOS), without who voted for what |
| **Shared locations** | Partial | Coordinates and map link are imported; live location updates are not included |
| **Call notices** | Partial | Recognized inside the chat timeline (missed, declined, no answer, etc.); not added to the **Calls** tab |
| **System & group events** | Partial | Common notices (encryption banner, group created/icon/member/description changes, disappearing messages, business account, security code changes) are recognized; uncommon or older wording may appear as regular text |
| **Replies / quoted messages** | Not available | WhatsApp leaves reply links out of `.zip` exports |
| **Reactions** | Not available | Emoji reactions are not included in `.zip` exports |
| **Read receipts & delivery times** | Not available | Not included in `.zip` exports |
| **Forwarded flags & pinned messages** | Not available | Not included in `.zip` exports |
| **Starred, archived & unread status** | Not available | Not included in `.zip` exports |
| **Communities, broadcasts & channels** | Not available | Not included in `.zip` exports |
| **Full group member lists, descriptions & avatars** | Not available | Not included in `.zip` exports |
| **Disappearing message expiry** | Not available | Messages are imported as written, without expiry timers |

---

## How to Export a Chat from WhatsApp

1. **Android**: Open the chat → tap **⋮ (three dots)** → **More** → **Export chat** → choose **Include media** or **Without media** → save or share the `.zip` file to your computer.
2. **iOS / iPhone**: Open the chat → tap the contact or group name at the top → scroll down to **Export Chat** → choose **Attach Media** or **Without Media** → save or AirDrop the `.zip` file to your computer.

> 💡 Keep the `.zip` file intact—you do not need to unzip it before importing.

---

## Option A — Import in the Browser (Easiest, Single Chat)

If you want to import one chat export at a time with a guided preview, use the built-in importer inside **`wab-viewer`**:

1. Start `wab-viewer` pointing at your archive folder (an empty folder works too!):
   ```bash
   wab-viewer /path/to/my-archive
   ```
2. Open the importer from whichever place fits best:
   - **Empty Chats screen**: Click **Import a WhatsApp export (.zip)** on a fresh archive.
   - **Settings**: Open **Settings → Search & Database → Chat Export (.zip)** and click **Import chat export…**.
   - **Inside an existing chat**: Open the chat you want to add older history to, then click **`⋮` → Import history (.zip)** so the importer matches directly to that chat.
3. Follow the 3-step wizard:
   - **Step 1 — Select ZIP**: Drag and drop your `.zip` file (or click **Choose .zip file…**). Nothing is saved yet—the file is inspected first.
   - **Step 2 — Configure**:
     - Select **which sender is you** (pick one or more if your name or number changed inside the chat).
     - Confirm the **date order** (detected automatically whenever possible; if dates are ambiguous such as `03/04/2025`, pick the right format from the prompt).
     - Review whether the export can safely **add older messages before an existing chat** or should stay as a **separate imported chat**.
     - Optionally turn on **Save original photo & video dates inside the files** (file dates are always updated automatically) or **Share space for duplicate files** (avoids storing identical copies twice).
   - **Step 3 — Import**: Watch live progress, then click **Open chat** when it finishes. Your chat is immediately searchable in `wab-viewer`.

> 💡 If you import into a completely new empty folder, you can also browse your imported chats right away—no phone database needed.

---

## Option B — Import from the Command Line (Single or Bulk Folders)

Use **`wab-archiver`** when you want to import many `.zip` files at once, run previews, or reuse a saved configuration file.

### Quick Start with a Config File (Recommended)

Generate a dedicated `.zip` import template (this creates **`example-import-config.toml`**, keeping any regular Android/iOS `config.toml` untouched):

```bash
wab-archiver config generate zip
```

Rename `example-import-config.toml` to `import-config.toml` (or `config.toml` for a `.zip`-only archive), fill in `output`, `import_zip`, and `me`, and run:

```bash
# Preview first without saving anything
wab-archiver --config import-config.toml --dry-run

# Run the real import
wab-archiver --config import-config.toml
```

> 💡 **Windows users:** You can paste Windows paths directly (e.g. `C:\Users\Alex\Exports`). Backslashes are converted automatically when you run `wab-archiver`.

### Direct Command-Line Examples

Import a single `.zip` file:

```bash
wab-archiver --import-zip "/path/to/WhatsApp Chat.zip" \
  --me "Your Name" \
  --output "/path/to/my-archive"
```

Import an entire folder of `.zip` files (processed in sorted order; one bad `.zip` won't stop the rest, and a summary prints at the end):

```bash
wab-archiver --import-zip "/path/to/exports-folder" \
  --me "Your Name" \
  --me "+1 555 0100" \
  --output "/path/to/my-archive"
```

*(You can repeat `--import-zip` for multiple files or folders, and repeat `--me` if your display name or phone number varies across exports. Add `--dry-run` to preview first.)*

### Useful Options

| Flag | Config Key | Purpose |
| :--- | :--- | :--- |
| `--me <NAME_OR_PHONE>` | `me` | **Required.** Your sender name or phone number as shown inside the export (repeatable). |
| `--date-order <ORDER>` | `date_order` | Choose `dmy`, `mdy`, or `ymd` when dates in a chat are ambiguous (e.g. `03/04/2025`). |
| `--chat-title <NAME>` | — | Override the chat title when importing a single `.zip`. |
| `--group` | — | Force the chat to be treated as a group chat (single `.zip`). |
| `--merge-into <CHAT_ID>` | — | Explicitly add a single older `.zip` before an existing chat (only allowed if the export ends more than 24 hours earlier). |
| `--no-merge` | `no_merge` | Always save as separate imported chats instead of asking to join existing chats. |
| `--timezone <TZ>` | `timezone` | [IANA timezone](https://en.wikipedia.org/wiki/List_of_tz_database_time_zones) (e.g. `Europe/Rome`, `UTC`) for message dates and year folders. Default: your computer's local timezone. *(Windows requires `pip install tzdata`.)* |
| `--exif-timestamps` | `exif_timestamps` | Save original message dates inside photo, video, and audio files (file dates on disk are always updated from chat dates). |
| `--link-duplicates` | `link_duplicates` | Avoid storing duplicate copies of identical media files shared across chats (falls back to copying on filesystems that don't support sharing, such as exFAT/FAT32). |
| `--extra-marker <TEXT>` | `extra_marker` | Add a custom exact missing-media line if your export uses non-standard text (repeatable). |
| `--extra-attached <PATTERN>` | `extra_attached` | Add a custom attached-file pattern (with `%s` / `%@` or a single-group regex) (repeatable). |

> See the [Command Reference](command-reference.md) and [Configuration Guide](configuration.md) for the full list of options and rules.

### Language Support

`wab-archiver` and `wab-viewer` automatically recognize official WhatsApp export wording across **64 Android languages** and **41 iOS languages**—including attached-file markers, omitted-media labels, edited/deleted notes, polls, and shared locations—plus exact filename matching for attached media inside the `.zip`.

---

## Contacts & Names

- **Where names come from**: WhatsApp exports already include the contact name saved on your phone at the time of export (or the raw phone number if the contact was unsaved).
- **Renaming & adding phone numbers**: Open the **Contacts** tab in `wab-viewer` to rename any imported contact or assign a phone number. Your archive folder on disk updates automatically to match.
- **CSV / vCard contact import**: Address book import (`.csv` / `.vcf`) in `wab-viewer` matches strictly by **phone number**. It works for unsaved exports that already have a phone number (or contacts you added a number to), while name-only exports should be renamed manually in **Contacts**. *(The CLI `-c` / `--contacts` flag is not used with `--import-zip`.)*

---

## Smart Safety & Re-Import Behavior

- **Upgrade text-only exports with media later**: Imported messages are matched safely so if you import a **without-media** `.zip` first and the **with-media** `.zip` later, missing photos, videos, voice notes, and documents are filled in **without creating duplicate messages**.
- **Never wipes existing media**: Re-importing a **without-media** `.zip` over a chat that already has archived media safely leaves your existing files intact.
- **Safe merging with existing chats**: When a matching chat already exists from a full Android or iOS backup, older export messages are only added to it when the export finishes **more than 24 hours before** the existing chat starts:
  - In the **browser importer**, you see a timeline preview and can confirm adding it to that chat or keeping it separate.
  - On the **command line**, interactive runs ask once before combining (defaulting to **No**). Non-interactive/batch runs keep exports separate unless you pass `--merge-into <chat_id>`.
  - If dates overlap or the export is newer than your backup, it is **always saved safely as a separate chat** with an **Imported** badge.
- **Same clean folder structure**: Imported media lands in your standard `Contacts/<Name>/<Year>/Sent|Received/` and `Groups/<Group>/<Year>/Sent|Received/` folders with file dates set to the original chat message time.
- **No accidental phone cleanup**: `wab-sweeper` completely ignores `.zip`-imported files during both cleanup and restore, so they are never deleted from or pushed to your Android phone.
- **All-or-nothing safety**: If something fails mid-import, no half-written changes are saved to your archive and any temporary files are cleaned up automatically.

---

## Using `wab-viewer` Without a Phone Backup

If your archive only contains imported `.zip` chats (no Android `msgstore.db` or iOS `ChatStorage.sqlite`), `wab-viewer` still opens and runs in **export-only mode**:

- **Available**: **Chats** list (`All` / `Chats` / `Groups`), full conversation view, media & gallery lightbox, full-text search & date jump, **Statistics**, **Contacts** (renaming & phone numbers), **Settings**, and **Export Chat** (Markdown & offline HTML/ZIP).
- **Hidden automatically** (not present in `.zip` exports): **Calls**, **Starred**, **Archived**, **Unread**, and **Communities**.
- **Imported badge**: Chats created from `.zip` exports show a subtle **Imported** badge in the chat list and chat header, and message details note that the message came from a chat export rather than appearing as a deleted message.

---

## Troubleshooting

**Date order is ambiguous**
- If every date in the chat looks valid both ways (for example, `03/04/2025`), the importer pauses and asks you to choose **DD/MM**, **MM/DD**, or **YYYY/MM**. Pick the right one in the browser wizard, or pass `--date-order dmy`, `mdy`, or `ymd` on the command line.

**Your sender name (`--me`) didn't match anyone**
- Check how your name appears inside the chat's `.txt` file. On iOS, unsaved push names can include a leading `~`. Repeat `--me` if your name or phone number changed over time.

**Custom missing-media text isn't recognized**
- Most official WhatsApp languages are built in, but older or modified export wording can differ. Use **Advanced options → Custom missing-media text** in the browser wizard, or pass `--extra-marker "<exact text>"` / `--extra-attached "%s (label)"` on the CLI.

**Overlapping or newer export stayed as a separate chat**
- To prevent duplicate messages, an export is only combined into an existing chat when it ends more than **24 hours before** that chat's first message. Overlapping or newer exports stay cleanly separate with an **Imported** badge.

**Upload rejected as too large in Docker / self-hosted viewer**
- By default, `wab-viewer` has no upload size cap. If your host sets `WAB_MAX_IMPORT_ZIP_MB`, increase or unset that limit—or import the `.zip` from the command line with `wab-archiver --import-zip`.

**No `.zip` files found in folder**
- When pointing `--import-zip` at a directory, place your `.zip` exports directly inside that folder (subfolders are not scanned recursively).

---

## Technical Details

<details>
<summary><b>How imported exports are stored under the hood</b></summary>

- **Message storage**: Stored in `Whatsapp Databases/preserved_messages.db` with `preservation_reason = 'imported_export'` and `source_platform = 'export_zip'`. Deterministic message IDs allow re-imports and text-only → with-media upgrades without duplicates.
- **Media tracking**: Registered in `.wa_media_archiver.db` using the `export_zip/<zip_hash>/<member>` namespace so duplicate space sharing, storage statistics, and contact renames stay unified across sources while `wab-archiver restore`, ADB pull tracking, and `wab-sweeper` ignore them completely.
- **Extensionless files**: Documents exported without a file extension are identified by file header bytes (PDF, images, audio, video, ZIP, vCard) so they open cleanly in `wab-viewer`.
- **Browser upload staging**: Uploads stream directly to `Whatsapp Databases/.export_zip_staging/` (no extra RAM buffering) and are deleted automatically when the import finishes, fails, or is cancelled.
- **Full-text search**: Imported chats are indexed automatically after browser import finishes. On CLI imports, `wab-viewer` detects changes to `preserved_messages.db` (and its `-wal` file) on next launch.

</details>

---

## Navigation

- **Guides**: [Android Setup](setup-android.md) • [iOS Setup](setup-ios.md) • [Configuration](configuration.md) • [Command Reference](command-reference.md) • [Recipes](recipes.md)
- **Viewer**: [Viewer Guide (`wab-viewer`)](../viewer/index.md) • [WhatsApp Web Import](../viewer/whatsapp-web-import.md)
- **Home**: [Main Project Readme](../../README.md)
