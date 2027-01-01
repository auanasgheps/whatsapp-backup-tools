[← Back to Archiver Overview](index.md) • [Configuration](configuration.md) • [CLI Reference](command-reference.md) • [Recipes](recipes.md) • [Main Readme](../../README.md)

# Android Setup

WhatsApp Backup Tools supports three ways to archive WhatsApp data from an Android device — **no root required**:

> **Only have an exported chat `.zip` file (no phone or full backup)?** Skip this guide and go straight to the **[Chat Export `.zip` Import Guide](import-export-zip.md)**.

| Method | Media | Database | Contacts | Complexity |
| :--- | :--- | :--- | :--- | :--- |
| **1. Automatic USB via ADB *(Easiest)*** | Automatic over USB (`staging`) | Automatic over USB (`from_adb = true`) | **Automatic** over USB | **Simple** (single config) |
| **2. Syncthing *(Wi-Fi Sync)*** | Synced over Wi-Fi (`wa_root`) | Synced (`Databases/`) or USB (`from_adb = true`) | **Manual** export *(unless using `from_adb = true`)* | **Moderate** (one-time Syncthing setup) |
| **3. Local Folder / Manual Pull** | Existing local copy / manual USB copy (`wa_root`) | Auto-detected from `wa_root`, custom `msgstore`, or rooted pull | **Manual** export (`contacts`) | **Manual** |

> 💡 **Which should I choose?**
> - Choose **Method 1 (Automatic USB via ADB)** if you want the fastest setup with zero extra apps — just plug in your phone and run.
> - Choose **Method 2 (Syncthing)** if you want your phone's media synced automatically in the background over Wi-Fi.
> - Choose **Method 3 (Local Folder / Manual Pull)** if you already copied your `WhatsApp/` folder manually or use a rooted device.

---

## Prerequisites

### 1. Enable WhatsApp E2E Encrypted Backup *(Non-Rooted Devices)*

Before pulling the database from a non-rooted device, **End-to-end encrypted backup must be enabled** in WhatsApp. This generates the 64-digit cryptographic key required to decrypt your database.

On your phone, navigate to:

```text
Settings → Chats → Chat Backup → End-to-end Encrypted Backup → Turn On → Use 64-digit encryption key instead
```

Enable it, note the **64-character encryption key** (letters `A`–`F` and numbers `0`–`9`), and create the backup when prompted.

> ⚠️ **Important key tips:**
> - **Store your 64-character key somewhere safe.** You will need it whenever you decrypt a fresh backup — if you lose it, you will lose access to your encrypted backups.
> - **Use the 64-digit key, not a password.** If you already turned on E2E encrypted backup using a password, switch to the 64-digit key in WhatsApp's E2E backup settings and trigger a fresh backup — a password cannot be used with `wab-archiver`.
> - **Formatting:** WhatsApp displays the key in groups of 4 characters. Paste all 64 characters continuously into `e2e_key` **without spaces** (uppercase or lowercase both work).

> 💡 **Automatic Daily Updates:** With E2E encrypted backups enabled, WhatsApp saves small daily backup updates (`msgstore-increment-*.db.crypt15`) between full backups (`msgstore.db.crypt15`). Whether you pull via ADB or read from a local `Databases/` folder, `wab-archiver` automatically finds, decrypts, and merges all recent messages, reactions, polls, pins, locations, and edits into a single up-to-date database.

---

### 2. Install ADB *(Required for Method 1; Optional for Methods 2 & 3)*

ADB (Android Debug Bridge) lets `wab-archiver` pull encrypted databases, contacts, and media directly from your phone over USB. Make sure **USB Debugging** is enabled on your phone.

<details>
<summary><b>How to enable USB Debugging on Android (one-time setup)</b></summary>

1. Open **Settings → About phone** (on Samsung: **Settings → About phone → Software information**).
2. Tap **Build number** **7 times** until you see *"You are now a developer!"* (enter your phone PIN if prompted).
3. Go back to **Settings → System → Developer options** (on Samsung, **Developer options** appears at the bottom of the main Settings menu).
4. Toggle **USB debugging** **ON**, then connect your phone to your computer with a USB cable and tap **Allow** (check *"Always allow from this computer"*) when prompted on your phone.
5. **Xiaomi / Redmi / POCO (MIUI / HyperOS):** Also toggle **USB debugging (Security settings)** **ON** in Developer options so ADB is allowed to read your contacts. *(On **OPPO / OnePlus / Realme**, enable **Disable permission monitoring** if ADB contact access is blocked.)*

</details>

- **Linux**: `sudo apt install adb` (Debian/Ubuntu) or `sudo dnf install android-tools` (Fedora)
- **macOS**: `brew install android-platform-tools` (requires [Homebrew](https://brew.sh))
- **Windows**:
  - Winget: `winget install Google.PlatformTools`
  - Scoop: `scoop install main/adb`
  - Manual: Download [Android Platform Tools](https://developer.android.com/tools/releases/platform-tools) and add the extracted folder to your `PATH`

---

### 3. Generate Your `config.toml`

Using a `config.toml` file is the recommended way to run and re-run `wab-archiver` without retyping paths or your 64-digit key. Generate an Android-specific starter template in your working folder:

```bash
wab-archiver config generate android
```

<details>
<summary><b>Running without pip (or if <code>wab-archiver</code> is not recognized)</b></summary>

Whenever this guide shows `wab-archiver ...`, replace it with the matching command for your setup:

- **Running from a cloned repo (without pip):** Run from inside the `whatsapp-backup-tools` folder:
  ```bash
  python -m wab_archiver config generate android
  ```
  *(Use `py -m wab_archiver ...` on Windows or `python3 -m wab_archiver ...` on macOS/Linux if `python` is not recognized.)*
- **Installed via pip on Windows, but `wab-archiver` is not on `PATH`:**
  ```bash
  py -m wab_archiver config generate android
  ```
- **Installed inside a virtual environment (`.venv`):** Activate it first, or call its Python binary directly (`.venv/bin/python -m wab_archiver ...` on macOS/Linux, or `.venv\Scripts\python.exe -m wab_archiver ...` on Windows).
- **Docker:** See the [Docker Guide](../docker.md) to run `wab-archiver` via `docker run` or `docker compose`.

Need to install the tool first? See [Step 1: Install the Tool](../../README.md#step-1-install-the-tool).

</details>

Rename `example-config.toml` to `config.toml`, then fill in the settings for your chosen method below.

> 💡 **Windows Users:** You can paste Windows paths directly into `config.toml` (e.g. `C:\Users\Alex\WhatsApp`). `wab-archiver` automatically normalizes backslashes to forward slashes on run.
>
> 💡 **Recommended Optional Settings:** Inside `config.toml`, you can also enable `preserve_deleted = true` (keep deleted/revoked messages across runs), `link_duplicates = true` (save space via hardlinks), `exif_timestamps = true` (embed original dates for Google Photos / Immich / Apple Photos), and `timezone = "Europe/Rome"`. See the **[Configuration Guide](configuration.md)** for all options.

---

<a id="adb-pull-media"></a>
<a id="adb-pull-media-optional"></a>
## Method 1 — Automatic USB Pull via ADB *(Easiest)*

Connect your phone over USB and let `wab-archiver` automatically pull your encrypted database, daily increments, contacts, and media files.

### How Incremental ADB Pulling Works

The archiver tracks every file it pulls in `.wa_media_archiver.db` inside your archive:

- **Skips already-archived files** without re-transferring — matched via filename and file size, with remote MD5 verification for matching sizes.
- **Fast catch-up with `since`**: Setting `since = "YYYY-MM-DD"` transfers only media referenced by messages on or after that date.
- **Resumes interrupted transfers automatically**: Partial files are cleaned up at the start of the next run and re-pulled.
- **Conflict protection**: Files with the same name but different content on device vs archive are logged to `adb_conflicts_report.csv` and skipped for manual review.

### Understanding `staging` vs `output`

When `pull_media = true`, `wab-archiver` uses two separate folders — `staging` is **required**:

```text
📱 Phone  ──(1. pull new files only)──▶  staging/  ──(2. copy & organize)──▶  output/
```

| Folder | What it contains | What it's for |
| :--- | :--- | :--- |
| **`staging`** | A raw mirror of your phone's WhatsApp media (`Media/WhatsApp Images`, `Media/WhatsApp Video`, etc.) | **Permanent cache.** Keeps pulled files so future USB runs only download *new* media from your phone. |
| **`output`** | Your organized archive (`Contacts/`, `Groups/`, `Whatsapp Databases/`) | **Your finished archive.** This is the folder you browse and open in `wab-viewer`. |

**Why is `staging` required instead of pulling straight into `output`?**

`wab-archiver` deliberately separates *downloading from your phone* and *organizing your archive* into two steps:

1. **Matches your phone 1:1 for fast incremental runs:** `staging` keeps files with their exact original names, paths (`Media/...`), and untouched contents. On future runs, `wab-archiver` checks `staging` to skip files it already downloaded instead of re-transferring everything over USB. Once files are organized into `output` (renamed, grouped by chat, or modified with EXIF timestamps), they no longer match the phone's raw layout.
2. **Protects your finished archive:** Interrupted USB transfers leave partial files in `staging`, where they are automatically cleaned up and re-pulled on the next run without touching `output`.
3. **Reuses the same archiving engine:** After pulling, `wab-archiver` treats `staging` just like a local `wa_root` folder — matching each file to its chat and copying it into `output`.

**Good to know before choosing a location:**

- **Despite the name, `staging` is permanent — not temporary.** `wab-archiver` copies files from `staging` into `output` and never deletes or moves them from `staging`. Do **not** point `staging` at a temporary folder (like `/tmp`) and do not delete it between runs.
- **Plan for ~2× disk space.** Because media lives raw in `staging` and organized in `output`, ensure you have roughly double your phone's WhatsApp media size free — or place `staging` on a separate drive. *(Enabling `link_duplicates = true` only deduplicates shared files across chats inside `output`, not between `staging` and `output`.)*

### Configure & Run

Edit your `config.toml`:

```toml
output     = "/path/to/output"
e2e_key    = "1a2b3c4d5e6f7a8b9c0d1e2f3a4b5c6d7e8f9a0b1c2d3e4f5a6b7c8d9e0f1a2b"
from_adb   = true
pull_media = true
staging    = "/path/to/wa-staging"
# business = false                      # Set to true for WhatsApp Business
# account  = "primary"                  # Set to "secondary" (or an account folder ID) for a second account
```

> 💡 **Archiving a secondary WhatsApp account?** Create a separate config file (e.g. `config-secondary.toml`) with `account = "secondary"` (or pass `--account secondary`), using a separate `output` folder (and a separate `staging` folder if `pull_media = true`). This works with ADB, Syncthing, and local `wa_root` folders.

Preview with a dry run, then run the live archive:

```bash
wab-archiver archive --dry-run
wab-archiver archive
```

> ⚠️ **First-run duration:** On the very first run, every file is pulled over USB. If you have many gigabytes of media (especially thousands of small voice notes), expect this to take a while because ADB spawns a transfer per file. Subsequent runs only transfer new files.

<details>
<summary>Prefer CLI flags instead of config.toml?</summary>

```bash
wab-archiver archive \
  --from-adb \
  --e2e-key 1a2b3c4d5e6f7a8b9c0d1e2f3a4b5c6d7e8f9a0b1c2d3e4f5a6b7c8d9e0f1a2b \
  --pull-media \
  --staging "/path/to/wa-staging" \
  --output "/path/to/output" \
  --dry-run
```

> Remove `--dry-run` for the live run. On Windows, replace `\` with `` ` `` (PowerShell) or `^` (cmd.exe).

</details>

### Hybrid Workflow *(Starting from an Existing Manual USB Copy)*

If you already copied your `WhatsApp/` folder over USB cable (MTP), archive that copy **first** using `wa_root` (with `from_adb = false` and `pull_media = false`) to populate `.wa_media_archiver.db`:

```toml
output  = "/path/to/output"
wa_root = "/path/to/existing-WhatsApp"
e2e_key = "1a2b3c4d5e6f7a8b9c0d1e2f3a4b5c6d7e8f9a0b1c2d3e4f5a6b7c8d9e0f1a2b"
```

From the next run onward, remove `wa_root` and switch to `from_adb = true`, `pull_media = true`, and `staging` — `wab-archiver` will skip everything already archived and only pull new files.

> Note: `pull_media` and `wa_root` are mutually exclusive and cannot be enabled together.

<details>
<summary>Prefer CLI flags for the initial hybrid run?</summary>

```bash
wab-archiver archive \
  --wa-root "/path/to/existing-WhatsApp" \
  --e2e-key 1a2b3c4d5e6f7a8b9c0d1e2f3a4b5c6d7e8f9a0b1c2d3e4f5a6b7c8d9e0f1a2b \
  --output "/path/to/output"
```

</details>

---

## Method 2 — Syncthing *(Automatic Wi-Fi Sync)*

[Syncthing](https://syncthing.net/) is a free, open-source tool that continuously syncs your WhatsApp folder from your phone to your computer over local Wi-Fi.

### Step 1 — Set Up Syncthing

1. **Install Syncthing on your computer** from [syncthing.net](https://syncthing.net/).
2. **Install Syncthing on your Android phone**: [Syncthing for Android (Google Play)](https://play.google.com/store/apps/details?id=com.github.catfriend1.syncthingandroid).
3. **Pair both devices** (for example, by scanning the computer's pairing QR code from the phone app).
4. **Share your WhatsApp folder** from the phone app:
   ```text
   Android/media/com.whatsapp/WhatsApp
   ```
   *(For WhatsApp Business: `Android/media/com.whatsapp.w4b/WhatsApp Business`)*
5. **Accept the shared folder** on your computer.

Your synced folder on disk will look like:

```text
/path/to/WhatsApp/
├── Databases/
└── Media/
    ├── WhatsApp Images/
    ├── WhatsApp Video/
    └── WhatsApp Audio/
```

### Step 2 — Configure & Run

Choose whether to pull fresh databases & contacts over USB (recommended so contact names stay up to date) or run 100% cable-free using the synced `Databases/` folder.

#### Option A — Syncthing Media + Automatic USB Database & Contacts *(Recommended)*

```toml
output   = "/path/to/output"
wa_root  = "/path/to/WhatsApp"
e2e_key  = "1a2b3c4d5e6f7a8b9c0d1e2f3a4b5c6d7e8f9a0b1c2d3e4f5a6b7c8d9e0f1a2b"
from_adb = true
```

```bash
wab-archiver archive --dry-run
wab-archiver archive
```

<details>
<summary>Prefer CLI flags instead of config.toml?</summary>

```bash
wab-archiver archive \
  --from-adb \
  --wa-root "/path/to/WhatsApp" \
  --e2e-key 1a2b3c4d5e6f7a8b9c0d1e2f3a4b5c6d7e8f9a0b1c2d3e4f5a6b7c8d9e0f1a2b \
  --output "/path/to/output" \
  --dry-run
```

> Remove `--dry-run` for the live run. On Windows, replace `\` with `` ` `` (PowerShell) or `^` (cmd.exe).

</details>

#### Option B — Syncthing Only *(No USB Cable — Manual Contacts)*

If `Databases/` is inside your synced `wa_root` folder, omit `from_adb` and `msgstore` — `wab-archiver` automatically detects `msgstore.db.crypt15`, `msgstore.db.crypt14`, `msgstore.db`, or the latest rotated backup plus any co-located `msgstore-increment-*` files.

> ⚠️ **Contacts must be exported manually:** Syncthing only syncs your `WhatsApp/` folder — Android's Contacts database is not stored inside it. Without `from_adb = true`, export your contacts using [Exporting Contacts Manually](#exporting-contacts-manually-methods-2--3) and set `contacts` in `config.toml`; otherwise, archive folders will show raw phone numbers instead of saved names.

```toml
output   = "/path/to/output"
wa_root  = "/path/to/WhatsApp"
e2e_key  = "1a2b3c4d5e6f7a8b9c0d1e2f3a4b5c6d7e8f9a0b1c2d3e4f5a6b7c8d9e0f1a2b"
contacts = "/path/to/wa_contacts"       # Optional, recommended — see Exporting Contacts Manually
```

```bash
wab-archiver archive --dry-run
wab-archiver archive
```

<details>
<summary>Prefer CLI flags instead of config.toml?</summary>

```bash
wab-archiver archive \
  --wa-root "/path/to/WhatsApp" \
  --e2e-key 1a2b3c4d5e6f7a8b9c0d1e2f3a4b5c6d7e8f9a0b1c2d3e4f5a6b7c8d9e0f1a2b \
  --contacts "/path/to/wa_contacts" \
  --output "/path/to/output" \
  --dry-run
```

</details>

### Multiple Source Folders

If your media is split across multiple folders (e.g. an older backup plus your current synced `WhatsApp/` folder), list them inside brackets `[...]` in `wa_root`. The archiver searches all folders and automatically picks the best copy of each file:

```toml
wa_root = [
  "/path/to/old-archive/WhatsApp",
  "/path/to/current-phone/WhatsApp",
]
```

> ⚠️ **Run the archiver on the same machine where the media files are physically stored.** Processing files over a network share (NFS, SMB, etc.) is significantly slower because the archiver hashes and copies every file.

<details>
<summary>Prefer CLI flags for multiple source folders?</summary>

Repeat `--wa-root` for each source folder:

```bash
wab-archiver archive \
  --wa-root "/path/to/old-archive/WhatsApp" \
  --wa-root "/path/to/current-phone/WhatsApp" \
  --e2e-key 1a2b3c4d5e6f7a8b9c0d1e2f3a4b5c6d7e8f9a0b1c2d3e4f5a6b7c8d9e0f1a2b \
  --output "/path/to/output"
```

</details>

---

## Method 3 — Manual Pull / Local Backup Folder

Use this method if you already have a local backup folder, use a rooted device, or store your database outside `wa_root`.

### Step 1 — Obtain the Database

**Rooted device** — pull the unencrypted database directly (no decryption or `e2e_key` needed):

```bash
# Regular WhatsApp
adb pull /data/data/com.whatsapp/databases/msgstore.db

# WhatsApp Business
adb pull /data/data/com.whatsapp.w4b/databases/msgstore.db
```

**Non-rooted device** — pull the encrypted backup (or copy it from your phone's storage manually):

```bash
# Regular WhatsApp
adb pull /storage/emulated/0/Android/media/com.whatsapp/WhatsApp/Databases/msgstore.db.crypt15

# WhatsApp Business
adb pull /storage/emulated/0/Android/media/com.whatsapp.w4b/WhatsApp\ Business/Databases/msgstore.db.crypt15
```

You can let `wab-archiver` decrypt `.crypt15`/`.crypt14` automatically by setting `e2e_key` in `config.toml`, or decrypt manually beforehand with `wadecrypt your_key msgstore.db.crypt15 msgstore.db`.

> ⚠️ If you pull manually, repeat the pull whenever you want to update your archive with newer messages.

### Step 2 — Export Contacts *(Manual, Recommended)*

Without a contacts file, archive folders display raw phone numbers instead of saved contact names. Follow [Exporting Contacts Manually](#exporting-contacts-manually-methods-2--3) below to generate `wa_contacts` (or a CSV file) and set `contacts` in `config.toml`.

### Step 3 — Configure & Run

**If `Databases/` is inside your `wa_root` folder**, omit `msgstore` — `wab-archiver` auto-detects the database inside `<wa_root>/Databases/` (or `<wa_root>/`, falling back to `./msgstore.db` in the current folder):

```toml
output   = "/path/to/output"
wa_root  = "/path/to/WhatsApp"
e2e_key  = "1a2b3c4d5e6f7a8b9c0d1e2f3a4b5c6d7e8f9a0b1c2d3e4f5a6b7c8d9e0f1a2b"  # Omit if already decrypted
contacts = "/path/to/wa_contacts"                                             # Optional
```

**If your database is stored in a separate location**, set `msgstore` to either the database file **or** the folder containing it (`msgstore` always takes precedence over `wa_root` auto-detection):

```toml
output   = "/path/to/output"
wa_root  = "/path/to/WhatsApp/storage"
e2e_key  = "1a2b3c4d5e6f7a8b9c0d1e2f3a4b5c6d7e8f9a0b1c2d3e4f5a6b7c8d9e0f1a2b"  # Omit if already decrypted
msgstore = "/path/to/Databases"                                               # File or folder
contacts = "/path/to/wa_contacts"                                             # Optional
```

Preview and run:

```bash
wab-archiver archive --dry-run
wab-archiver archive
```

> ⚠️ If the resolved database is `.crypt15`/`.crypt14` and `e2e_key` is not provided, `wab-archiver` will exit with an error.

<details>
<summary>Prefer CLI flags instead of config.toml?</summary>

Auto-detected database inside `--wa-root`:

```bash
wab-archiver archive \
  --wa-root "/path/to/WhatsApp" \
  --e2e-key 1a2b3c4d5e6f7a8b9c0d1e2f3a4b5c6d7e8f9a0b1c2d3e4f5a6b7c8d9e0f1a2b \
  --contacts "/path/to/wa_contacts" \
  --output "/path/to/output" \
  --dry-run
```

Custom database location with `--msgstore`:

```bash
wab-archiver archive \
  --msgstore "/path/to/Databases" \
  --e2e-key 1a2b3c4d5e6f7a8b9c0d1e2f3a4b5c6d7e8f9a0b1c2d3e4f5a6b7c8d9e0f1a2b \
  --wa-root "/path/to/WhatsApp/storage" \
  --contacts "/path/to/wa_contacts" \
  --output "/path/to/output" \
  --dry-run
```

> Remove `--dry-run` for the live run. On Windows, replace `\` with `` ` `` (PowerShell) or `^` (cmd.exe).

</details>

---

## Exporting Contacts Manually *(Methods 2 & 3)*

> Only needed when `from_adb` is **not** enabled (Method 2 Option B and Method 3). When `from_adb = true`, contacts are pulled automatically over USB.

Android does not store your address book inside the `WhatsApp/` folder, so without a contacts file, archive folders will show raw phone numbers instead of saved contact names.

### Option 1 — Export via ADB

Connect your phone via USB and run:

```bash
adb shell content query \
  --uri content://com.android.contacts/data \
  --projection display_name:data1:data4:mimetype \
  > wa_contacts
```

Then set `contacts = "/path/to/wa_contacts"` in `config.toml` (or pass `--contacts /path/to/wa_contacts` on the CLI).

> 💡 This command runs directly on Linux, macOS, and Windows **Command Prompt (`cmd.exe`)** without external tools like `grep`. It exports both WhatsApp profile links and device phone contacts.
>
> ⚠️ **Windows users:** Use **Command Prompt (`cmd.exe`)** rather than **Windows PowerShell**. Windows PowerShell 5.1 intercepts `adb` output using the legacy console codepage and writes the redirected file as UTF-16 LE, which corrupts emojis and non-ASCII contact names. (If you must use PowerShell, run `[Console]::OutputEncoding = [System.Text.Encoding]::UTF8` first, or run `cmd /c "adb shell content query ... > wa_contacts"`.)
>
> ⚠️ **Permission error reading contacts (`Permission Denial` / `READ_CONTACTS`)?** Some phones restrict ADB from reading contacts by default:
> - **Xiaomi / Redmi / POCO (MIUI / HyperOS):** Enable **USB debugging (Security settings)** in Developer Options.
> - **OPPO / OnePlus / Realme:** Enable **Disable permission monitoring** in Developer Options.
> - If your device still blocks ADB contact access, use **Option 2 — Plain Text / CSV File** below (you can also pass `--contacts` or set `contacts` in `config.toml` alongside `from_adb = true`).

### Option 2 — Plain Text / CSV File

Alternatively, point `contacts` to a plain text or CSV file with one contact per line formatted as `phone_number,contact_name`:

```csv
+15551234567, Alice
15557654321, Bob
```

> 💡 You only need to re-export contacts when your address book changes significantly.

---

## Troubleshooting

### ADB Device Unauthorized, Offline, or Multiple Devices Connected
- `wab-archiver` automatically diagnoses the exact ADB connection state. For unauthorized devices, it offers to restart the ADB server on the spot to re-prompt the **"Allow USB debugging"** dialog on your phone.
- Unlock your phone screen, accept the prompt (check *"Always allow from this computer"*), and confirm `adb devices` shows `device`.

### "E2E key required" or Decryption Failed
- Verify that `e2e_key` in `config.toml` (or `--e2e-key`) is the exact 64-character hexadecimal key (`0-9`, `a-f`) generated when enabling End-to-end Encrypted Backup in WhatsApp.
- If you created the backup with a password instead of the 64-digit key, switch to the 64-digit key in WhatsApp's E2E backup settings and trigger a fresh backup.

### Contact Names Missing or Out of Sync
If exported contacts do not match your chats or WhatsApp contacts appear missing:

1. **Refresh WhatsApp contacts**: Open WhatsApp on your phone → tap **New Chat** (chat bubble/pencil icon) → tap **⋮ (three dots)** in the top right → select **Refresh**.
2. **Ensure WhatsApp Contact Sync is enabled**: Go to Android **Settings** → **Passwords & accounts** (or **Accounts and backup → Manage accounts** on Samsung) → select **WhatsApp** → tap **Account sync** → toggle **Contacts** ON and tap **Sync now**.
3. Re-run `wab-archiver` (or re-run the manual contact export command).

> 💡 You only need to repeat manual contact exports when your contacts have changed significantly since the last run.

---

## Next Steps

Now that your Android backup is configured:

1. 📖 Explore all `config.toml` options in the **[Configuration Guide](configuration.md)** or CLI flags in the **[Command Reference](command-reference.md)**.
2. 🧪 Run `wab-archiver archive --dry-run` to preview your archive, then run `wab-archiver archive`.
3. 🌐 Launch the **[WhatsApp Backup Viewer](../viewer/index.md)** (`wab-viewer /path/to/output`) to browse and search your chats.
4. 🖼️ *(Optional)* Want profile pictures, unsaved push names (`~Name`), About bios, and Business profiles without root? Extract them offline from a local WhatsApp Web browser session and import into `wab-viewer` — see the **[WhatsApp Web Import Guide](../viewer/whatsapp-web-import.md)**.
5. 📦 *(Optional)* Have older WhatsApp "Export chat" `.zip` files from before this backup? Import them into your archive—and add older messages before matching chats automatically—see the **[Chat Export `.zip` Import Guide](import-export-zip.md)**.
6. 🧹 *(Optional)* Once verified, reclaim phone storage safely with the **[WhatsApp Sweeper](../sweeper/index.md)**.
