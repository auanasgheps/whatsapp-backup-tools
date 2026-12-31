[← Back to Archiver Overview](index.md) • [Configuration](configuration.md) • [CLI Reference](command-reference.md) • [Recipes](recipes.md) • [Main Readme](../../README.md)

# iOS Setup

WhatsApp Backup Tools supports two ways to archive WhatsApp data from an iPhone or iPad:

> **Only have an exported chat `.zip` file (no iPhone or full backup)?** Skip this guide and go straight to the **[Chat Export `.zip` Import Guide](import-export-zip.md)**.

| Method | In-App E2E Backup | Operating System | Complexity | Contacts Support |
| :--- | :--- | :--- | :--- | :--- |
| **1. Local iPhone Backup *(Recommended)*** | **Disabled** | **Any OS*** | **Simple** (single step) | **Automatic** (built into iPhone backup) |
| **2. E2E Encrypted iCloud Backup** | **Enabled** (64-digit key) | **macOS required** to collect from iCloud; **any OS** to archive | **Longer** (multi-step) | **Requires** a local iPhone backup for saved contact names |

_*Third-party Linux tools for creating iOS backups have not been tested, though archiving an existing backup on Linux is fully supported._

> 💡 **Which should I choose?**  
> **Local iPhone Backup (Method 1) is easier and recommended.** It creates a backup in one step on macOS or Windows (using Apple's Finder, Apple Devices, or iTunes), can be archived on any OS (macOS, Windows, or Linux), and automatically includes your iPhone Contacts. Use **Method 2 (E2E Encrypted iCloud Backup)** only if you already rely on WhatsApp's in-app E2E iCloud backup and have access to a Mac signed into your Apple Account.

---

## Quick Start: Generate Your `config.toml`

Using a `config.toml` file is the recommended way to run and re-run `wab-archiver` without retyping long backup paths or passwords. Generate an iOS-specific starter template in your working folder:

```bash
wab-archiver config generate ios
```

<details>
<summary><b>Running without pip (or if <code>wab-archiver</code> is not recognized)</b></summary>

Whenever this guide shows `wab-archiver ...`, replace it with the matching command for your setup:

- **Running from a cloned repo (without pip):** Run from inside the `whatsapp-backup-tools` folder:
  ```bash
  python -m wab_archiver config generate ios
  ```
  *(Use `py -m wab_archiver ...` on Windows or `python3 -m wab_archiver ...` on macOS/Linux if `python` is not recognized. The same applies to `wab-helper` — e.g. `python3 -m wab_helper icloud-backup`.)*
- **Installed via pip on Windows, but `wab-archiver` is not on `PATH`:**
  ```bash
  py -m wab_archiver config generate ios
  ```
- **Installed inside a virtual environment (`.venv`):** Activate it first, or call its Python binary directly (`.venv/bin/python -m wab_archiver ...` on macOS/Linux, or `.venv\Scripts\python.exe -m wab_archiver ...` on Windows).
- **Docker:** See the [Docker Guide](../docker.md) to run `wab-archiver` via `docker run` or `docker compose`.

Need to install the tool first? See [Step 1: Install the Tool](../../README.md#step-1-install-the-tool).

</details>

Rename `example-config.toml` to `config.toml`, then fill in the settings for your chosen method below.

> 💡 **Windows Users:** You can paste Windows paths directly into `config.toml` (e.g. `C:\Users\Alex\Apple\MobileSync\Backup\<UDID>`). `wab-archiver` automatically normalizes backslashes to forward slashes on run.
>
> 💡 **Recommended Optional Settings:** Inside `config.toml`, you can also enable `preserve_deleted = true` (keep deleted/revoked messages across runs), `link_duplicates = true` (save space via hardlinks), `exif_timestamps = true` (embed original dates for Apple Photos / Google Photos / Immich), and `timezone = "Europe/Rome"`. See the **[Configuration Guide](configuration.md)** for all options.

---

## Method 1 — Local iPhone Backup *(Recommended)*

The archiver reads an iPhone or iPad backup created with Finder, Apple Devices, or iTunes directly via `ios_backup`, resolving all chats, media files, saved contacts, and auxiliary databases automatically.

### Important: Disable WhatsApp In-App E2E Encrypted Backup

Before creating the local iPhone backup, ensure **WhatsApp in-app E2E encrypted backup** is **disabled**:

```text
WhatsApp Settings → Chats → Chat Backup → End-to-end Encrypted Backup → Turn Off
```

> If E2E backup is enabled, WhatsApp stores its backup only in iCloud and its database cannot be read from a local device backup. You can still archive it using [Method 2](#method-2--e2e-encrypted-icloud-backup).
>
> 💡 **Your local backup can still be encrypted:** You can safely encrypt your entire iPhone backup with a password in Finder or the Apple Devices app and unlock it with `ios_password` in `config.toml`. You can also turn WhatsApp's iCloud E2E backup back on after making your local backup if you prefer (just remember to turn it off again before creating future local backups).

### Step 1 — Create a Device Backup

Connect your iPhone or iPad to your computer via USB cable.

#### macOS (Finder)
1. Open **Finder** and select your device in the sidebar.
2. Under the **General** tab, select **"Back up all of the data on your iPhone to this Mac"**.
3. Choose whether to encrypt the backup:
   - **Unencrypted**: Faster, but excludes saved passwords and health data.
   - **Encrypted**: Recommended. Set a memorable password (needed for `ios_password`).
4. Click **Back Up Now** and wait for completion.

#### Windows (Apple Devices App or iTunes)
- **Modern Windows (Recommended)**: Install [Apple Devices](https://apps.microsoft.com/detail/9NP83LWLPZ9K) from the Microsoft Store. Connect your device, select it, choose backup destination (**This computer**), and click **Back Up Now**.
- **Classic Windows (iTunes)**: Open iTunes, click the phone icon in the top toolbar, select **This computer**, and click **Back Up Now**.

### Step 2 — Locate the Backup Directory

The backup directory is the folder with a long random-looking ID name (`<UDID>`) containing a file named `Manifest.db`:

| Operating System | Tool Used | Backup Directory Path |
| :--- | :--- | :--- |
| **macOS** | Finder | `~/Library/Application Support/MobileSync/Backup/<UDID>/` |
| **Windows** | Apple Devices App | `C:\Users\<Username>\Apple\MobileSync\Backup\<UDID>\` |
| **Windows** | iTunes (Desktop) | `%AppData%\Apple Computer\MobileSync\Backup\<UDID>\` |
| **Windows** | iTunes (Store) | `%UserProfile%\Apple\MobileSync\Backup\<UDID>\` |

> 💡 **Easiest way to open the folder:**
> - **macOS:** `~/Library` is hidden by default in Finder. In **Finder**, select your iPhone in the sidebar → click **Manage Backups…** → right-click your latest backup → **Show in Finder** (or press `Cmd + Shift + G` in Finder and paste `~/Library/Application Support/MobileSync/Backup`).
> - **Windows:** Press `Win + R`, paste `%UserProfile%\Apple\MobileSync\Backup` (Apple Devices) or `%AppData%\Apple Computer\MobileSync\Backup` (iTunes), and press Enter. If you see multiple folders, open the most recently modified one.

### Step 3 — Configure & Run the Archiver

Edit your `config.toml` and point `ios_backup` to the `<UDID>` folder containing `Manifest.db`:

```toml
output       = "/path/to/output"
ios_backup   = "~/Library/Application Support/MobileSync/Backup/<UDID>"
# ios_password = "your_backup_password"   # Uncomment if your iPhone backup is encrypted
```

Preview with a dry run, then run the live archive:

```bash
wab-archiver archive --dry-run
wab-archiver archive
```

> 💡 **Archiving a secondary WhatsApp account?** Create a second config file (e.g. `config-secondary.toml`) with its own `output` folder and add `account = "secondary"` (or pass `--account secondary` on the CLI). Both accounts are read from the same iPhone backup; if you omit `account`, your primary account is archived as usual. *(Not applicable to Method 2 E2E iCloud backups, which are already stored separately per account.)*

<details>
<summary>Prefer CLI flags instead of config.toml?</summary>

**Unencrypted backup:**

```bash
wab-archiver archive \
  --ios-backup "~/Library/Application Support/MobileSync/Backup/<UDID>" \
  --output "/path/to/output" \
  --dry-run
```

**Encrypted iPhone backup:**

```bash
wab-archiver archive \
  --ios-backup "~/Library/Application Support/MobileSync/Backup/<UDID>" \
  --ios-password your_backup_password \
  --output "/path/to/output" \
  --dry-run
```

> Remove `--dry-run` for the live run. On Windows, replace `\` with `` ` `` (PowerShell) or `^` (cmd.exe), and always wrap paths containing spaces in double quotes.

</details>

---

## Method 2 — E2E Encrypted iCloud Backup

If you have WhatsApp **End-to-end Encrypted Backup** enabled on your iPhone using a **64-digit encryption key**, `wab-archiver` must read your **iCloud backup** because WhatsApp no longer stores the backup locally in a device backup.

> ⚠️ **Longer, multi-step workflow:**
> - **macOS required for collection**: The iCloud Drive backup folder (`~/Library/Mobile Documents`) is only accessible through Apple's iCloud Drive on a Mac signed into the same Apple Account. Once collected, you can copy the folder to Windows or Linux to run `wab-archiver`.
> - **Contacts require a local iPhone backup**: WhatsApp's E2E iCloud backup does **not** include your iPhone Contacts. Without a local device backup, saved contact names will be missing and chats will fall back to WhatsApp push names and phone numbers. Pairing a local backup is optional but strongly recommended.
> - **Extra disk space needed**: `wab-archiver` temporarily stages decrypted databases and extracted media on your `output` volume during the run, so ensure free disk space roughly equal to the uncompressed backup size is available.

### Prerequisites

1. **64-character encryption key**: The 64-character key (letters `A`–`F` and numbers `0`–`9`, entered continuously without spaces) generated when you enabled End-to-end Encrypted Backup in WhatsApp (`WhatsApp Settings → Chats → Chat Backup → End-to-end Encrypted Backup`).
2. **A Mac signed into iCloud Drive**: With enough free space on the home volume to download any files that are stored only in iCloud (`.icloud` files not yet downloaded to your Mac).
3. **A local iPhone backup *(Recommended)***: Created via Finder, Apple Devices, or iTunes (see [Method 1, Steps 1–2](#step-1--create-a-device-backup)) so `wab-archiver` can extract your iPhone Contacts for saved contact names.

### Step 1 — Collect the iCloud Backup on macOS

On your Mac, run the interactive iCloud collection helper (or download the standalone `wab-helper.pyz` from GitHub Releases and run `python3 wab-helper.pyz icloud-backup` — see the [`wab-helper` guide](../helper/index.md)):

```bash
wab-helper icloud-backup
```

The helper guides you through 4 steps:
1. Scans `~/Library/Mobile Documents` for WhatsApp and WhatsApp Business E2E iCloud backups and lets you select one if multiple exist.
2. Checks free disk space and downloads any iCloud-only (`.icloud`) files to your Mac.
3. Prompts for an output folder (defaulting to a portable folder such as `~/WhatsApp-iOS-E2E-Backup`).
4. Copies all backup files, verifies checksums, and writes `collection_inventory.json`.

*(If you plan to run `wab-archiver` on a Windows or Linux machine, copy the entire collected folder as-is to that machine.)*

### Step 2 — Configure & Run the Archiver

Edit your `config.toml` to point `wa_root` to the collected iCloud backup folder and provide your 64-character hex `e2e_key`. Pair `ios_backup` (and `ios_password` if encrypted) to load saved contact names from your iPhone Contacts:

```toml
output       = "/path/to/output"
wa_root      = "/path/to/WhatsApp-iOS-E2E-Backup"
e2e_key      = "1a2b3c4d5e6f7a8b9c0d1e2f3a4b5c6d7e8f9a0b1c2d3e4f5a6b7c8d9e0f1a2b"
ios_backup   = "/path/to/Backup/<UDID>"   # Optional, recommended for saved contact names
# ios_password = "your_backup_password"   # Uncomment if your local iPhone backup is encrypted
```

Preview with a dry run, then run the live archive:

```bash
wab-archiver archive --dry-run
wab-archiver archive
```

> 💡 **Subsequent runs:** Once your iPhone Contacts have been extracted into your archive, future E2E runs automatically retain them even if you omit `ios_backup` (though pairing a fresh `ios_backup` keeps newly added contacts up to date).

<details>
<summary>Prefer CLI flags instead of config.toml?</summary>

```bash
wab-archiver archive \
  --wa-root "/path/to/WhatsApp-iOS-E2E-Backup" \
  --e2e-key 1a2b3c4d5e6f7a8b9c0d1e2f3a4b5c6d7e8f9a0b1c2d3e4f5a6b7c8d9e0f1a2b \
  --ios-backup "/path/to/Backup/<UDID>" \
  --output "/path/to/output" \
  --dry-run
```

> Add `--ios-password your_backup_password` if your local iPhone backup is encrypted, and remove `--dry-run` for the live run. On Windows, replace `\` with `` ` `` (PowerShell) or `^` (cmd.exe).

</details>

---

## How iOS Backup Extraction Works *(Technical Details)*

<details>
<summary><b>Click to expand technical details (encryption, manifest parsing, and extracted databases)</b></summary>

### Local iPhone Backup (`ios_backup` / `--ios-backup`)
1. **Manifest Parsing (`Manifest.db`)**: The archiver opens the backup's SQLite manifest to locate WhatsApp's AppGroup container:
   - Standard WhatsApp: `AppDomainGroup-group.net.whatsapp.WhatsApp.shared`
   - WhatsApp Business: `AppDomainGroup-group.net.whatsapp.WhatsAppSMB.shared`
2. **Encrypted Backups**: When `ios_password` is provided, the archiver unlocks the backup keybag using PBKDF2 + AES-GCM/CBC, decrypting files transparently on the fly without writing unencrypted intermediate backups to disk.
3. **Differential Storage**: Apple's backup engine is differential — files that have not changed since the last backup are retained, and only modified files are updated. You can re-run the archiver on the same backup folder over time.
4. **Auxiliary Databases Extraction**: During archiving, all essential databases are extracted and preserved into `<output>/Whatsapp Databases/`:
   - `ChatStorage.sqlite` (Primary message store)
   - `ContactsV2.sqlite` (WhatsApp contacts & LIDs)
   - `AddressBook.sqlitedb` (iPhone Contacts)
   - `ExtChatDatabase.sqlite` (HD media associations & parent/child links)
   - `MessagingInfraDatabase.sqlite` (Read/delivery receipts ledger)
   - `LID.sqlite` (LID account phone mappings)
   - `Labels.sqlite` (WhatsApp Business labels)
   - `CallHistory.sqlite` (Call event logs)

### E2E Encrypted iCloud Backup (`wa_root` + `e2e_key`)
1. **Inventory & Manifest Validation**: Verifies `collection_inventory.json` checksums (when present) and parses `Backup.plist` to locate encrypted database files and media archives (`Media.tar`, `GIFs.tar`, `Document.tar`, `Stickers.tar`, `SMB.tar`, `ChatStorage.sqlite.enc`).
2. **Decryption & Decompression**: Derives keys via WhatsApp's HKDF-SHA256 scheme, verifies archive trailer HMACs, decrypts AES-CBC payloads, and decompresses `pbze`/LZFSE streams into a temporary staging folder on the `output` volume.
3. **Database Promotion & Contact Bridging**: Runs integrity checks on decrypted SQLite databases, links extracted iPhone Contacts (from `ios_backup` if provided) with WhatsApp account identifiers, and safely moves databases into `<output>/Whatsapp Databases/`.

</details>

> 💡 **Optional — Enrich Profile Pictures (and Missing Contact Metadata):** iOS backups do not include contact or group profile pictures (and E2E iCloud backups without a local device backup lack saved Contacts). After archiving, you can enrich avatars, push names, and bios offline from a local WhatsApp Web browser session — see the **[WhatsApp Web Import Guide](../viewer/whatsapp-web-import.md)**.

---

## Troubleshooting

### "Manifest.db not found"
- Verify that `ios_backup` in `config.toml` (or `--ios-backup`) points directly to the `<UDID>` directory containing `Manifest.db`, not to the parent `Backup/` folder.
- If you backed up with macOS Finder, ensure Terminal has **Full Disk Access** in `System Settings → Privacy & Security → Full Disk Access` to access `~/Library/Application Support/MobileSync/`.

### "Decryption failed / Incorrect password" *(Local iPhone Backup)*
- `ios_password` is the **iPhone backup encryption password** set in Finder or Apple Devices, **not** your Apple ID password or device lockscreen PIN.
- If you forgot your backup password, Apple allows resetting it on the device: `Settings → General → Transfer or Reset iPhone → Reset → Reset All Settings` (this resets the backup password without deleting device data, allowing you to create a new backup with a new password).

### "No WhatsApp data found in backup"
- Ensure WhatsApp was installed and active on the device during the backup.
- If you use WhatsApp Business, the archiver automatically detects `WhatsAppSMB.shared`. Ensure the app had chats present when the backup ran.

### "Files only in iCloud (`.icloud` placeholders)" *(E2E iCloud Backup)*
- You pointed `wa_root` directly at `~/Library/Mobile Documents/...` while files were still only stored in iCloud. Run `wab-helper icloud-backup` on macOS first to download and collect the complete backup.
- Ensure Terminal has **Full Disk Access** in `System Settings → Privacy & Security → Full Disk Access` so the helper can read `~/Library/Mobile Documents`.

### "HMAC authentication failed" or "Invalid PKCS#7 padding" *(E2E iCloud Backup)*
- Double-check that your 64-character hex `e2e_key` matches the key used when the iCloud backup was created (64 hexadecimal characters `0-9`, `a-f`).
- If the backup was interrupted during collection, delete the incomplete collected folder and re-run `wab-helper icloud-backup`.

---

## Next Steps

Now that your iOS backup is configured:

1. 📖 Explore all `config.toml` options in the **[Configuration Guide](configuration.md)** or CLI flags in the **[Command Reference](command-reference.md)**.
2. 🧪 Run `wab-archiver archive --dry-run` to preview your archive, then run `wab-archiver archive`.
3. 🌐 Launch the **[WhatsApp Backup Viewer](../viewer/index.md)** (`wab-viewer /path/to/output`) to browse and search your chats.
4. 📦 *(Optional)* Have older WhatsApp "Export chat" `.zip` files from before this backup? Import them into your archive—and add older messages before matching chats automatically—see the **[Chat Export `.zip` Import Guide](import-export-zip.md)**.
5. 🖼️ *(Optional)* Want contact and group profile pictures, push names, and bios? Extract them offline from a local WhatsApp Web browser session and import into `wab-viewer` — see the **[WhatsApp Web Import Guide](../viewer/whatsapp-web-import.md)**.
