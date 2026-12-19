[← Back to Archiver Overview](index.md) • [CLI Reference](command-reference.md) • [Configuration](configuration.md) • [Recipes](recipes.md) • [Main Readme](../../README.md)

# iOS Setup

WhatsApp Backup Tools supports two ways to archive WhatsApp data from an iPhone or iPad:

| Method | In-App E2E Backup | Operating System | Complexity | Contacts Support |
| :--- | :--- | :--- | :--- | :--- |
| **1. Local iPhone Backup *(Recommended)*** | **Disabled** | **any OS*** | **Simple** (single step) | **Automatic** (built into WhatsApp backup) |
| **2. E2E Encrypted iCloud Backup** | **Enabled** (64-digit key) | **macOS required** to collect from iCloud; **any OS** to archive | **Longer** (multi-step) | **Requires** a local iPhone backup for saved contact names |

_*Third party Linux tools for iOS backups have not been tested, but could work._

> 💡 **Which should I choose?**  
> **Local iPhone Backup (Method 1) is easier and recommended.** It creates a backup in one step on macOS or Windows (using Apple's Finder, Apple Devices, or iTunes), can be archived on any OS (macOS, Windows, or Linux), and automatically includes your iPhone Contacts. Use **Method 2 (E2E Encrypted iCloud Backup)** only if you already rely on WhatsApp's in-app E2E iCloud backup and have access to a Mac signed into your Apple Account.

---

## Method 1 — Local iPhone Backup *(Recommended)*

The archiver reads an iPhone or iPad backup created with Finder, Apple Devices, or iTunes directly via `--ios-backup`, resolving all chats, media files, saved contacts, and auxiliary databases automatically.

### Important: Disable WhatsApp In-App E2E Encrypted Backup

Before creating the local iPhone backup, ensure **WhatsApp in-app E2E encrypted backup** is **disabled**:

```
WhatsApp Settings → Chats → Chat Backup → End-to-end Encrypted Backup → Turn Off
```

> If E2EE is enabled, the database inside the local iPhone backup cannot be read directly, since the backup will only be stored in iCloud. It is still possible to retrieve it with a longer procedure; see _Method 2_.
>
> Note: **iPhone backup encryption is fully supported** — you can safely encrypt your entire iPhone backup in Finder or the Apple Devices app and unlock it with `--ios-password`.

### Step 1 — Create a Device Backup

Connect your iPhone or iPad to your computer via USB cable.

#### macOS (Finder)
1. Open **Finder** and select your device in the sidebar.
2. Under the **General** tab, select **"Back up all of the data on your iPhone to this Mac"**.
3. Choose whether to encrypt the backup:
   - **Unencrypted**: Faster, but excludes saved passwords and health data.
   - **Encrypted**: Recommended. Set a memorable password (needed for `--ios-password`).
4. Click **Back Up Now** and wait for completion.

#### Windows (Apple Devices App or iTunes)
- **Modern Windows (Recommended)**: Install [Apple Devices](https://apps.microsoft.com/detail/9NP83LWLPZ9K) from the Microsoft Store. Connect your device, select it, choose backup destination (**This computer**), and click **Back Up Now**.
- **Classic Windows (iTunes)**: Open iTunes, click the phone icon in the top toolbar, select **This computer**, and click **Back Up Now**.

### Step 2 — Locate the Backup Directory

The backup directory is the folder containing `Manifest.db`. Look for your device's Unique Device Identifier (UDID):

| Operating System | Tool Used | Backup Directory Path |
| :--- | :--- | :--- |
| **macOS** | Finder | `~/Library/Application Support/MobileSync/Backup/<UDID>/` |
| **Windows** | Apple Devices App | `C:\Users\<Username>\Apple\MobileSync\Backup\<UDID>\` |
| **Windows** | iTunes (Desktop) | `%AppData%\Apple Computer\MobileSync\Backup\<UDID>\` |
| **Windows** | iTunes (Store) | `%UserProfile%\Apple\MobileSync\Backup\<UDID>\` |

> 💡 **Tip for finding the folder quickly on Windows:** Press `Win + R`, paste `%AppData%\Apple Computer\MobileSync\Backup` or `%UserProfile%\Apple\MobileSync\Backup`, and press Enter.

### Step 3 — Run the Archiver

#### Unencrypted Backup

```bash
wab-archiver archive \
  --ios-backup "~/Library/Application Support/MobileSync/Backup/<UDID>" \
  --output "/path/to/output" \
  --dry-run
```

#### Encrypted iPhone Backup

If your iPhone backup is password-protected, provide `--ios-password`:

```bash
wab-archiver archive \
  --ios-backup "~/Library/Application Support/MobileSync/Backup/<UDID>" \
  --ios-password your_backup_password \
  --output "/path/to/output" \
  --dry-run
```

> 💡 On Windows, replace `\` with `` ` `` (PowerShell) or `^` (cmd.exe).  
> 💡 **Paths with spaces:** Windows backup paths often contain spaces (e.g. `C:\Users\John Doe\Apple\...`) — always wrap paths in double quotes.

---

## Method 2 — E2E Encrypted iCloud Backup

If you have WhatsApp **End-to-end Encrypted Backup** enabled on your iPhone using a **64-digit encryption key**, we have to rely on your **iCloud backup** because in this case the WhatsApp backup is no longer stored locally and can't be extraced from a device backup.

> ⚠️ **Longer, multi-step workflow:**
> - **macOS required for collection**: iCloud Drive backup folder (`~/Library/Mobile Documents`) is only accessible through Apple's iCloud Drive on a Mac signed into the same Apple Account. Once collected, you can copy the folder to Windows or Linux to run `wab-archiver`.
> - **Contacts require a local iPhone backup**: WhatsApp's E2E iCloud backup does **not** include your iPhone Contacts. Without a local device backup, contact names will be missing and chats will fall back to WhatsApp push names and phone numbers. This is optional but strongly recommended.
> - **Extra disk space needed**: `wab-archiver` temporarily stages decrypted databases and extracted media on your `--output` volume during the run, so ensure free disk space roughly equal to the uncompressed backup size is available.

### Prerequisites

1. **64-character hex E2E key**: The 64-digit key generated when you enabled End-to-end Encrypted Backup in WhatsApp (`WhatsApp Settings → Chats → Chat Backup → End-to-end Encrypted Backup`).
2. **A Mac signed into iCloud Drive**: With enough free space on the home volume to download any unmaterialized `.icloud` backup files.
3. **A local iPhone backup (Recommended)**: Created via Finder, Apple Devices, or iTunes (see [Method 1, Steps 1–2](#step-1--create-a-device-backup)) so `wab-archiver` can extract your iPhone Contacts for saved contact names.

### Step 1 — Collect the iCloud Backup on macOS

On your Mac, run the interactive iCloud collection helper (or download the standalone `wab-helper.pyz` from GitHub Releases and run `python3 wab-helper.pyz icloud-backup` — see the [`wab-helper` guide](../helper/index.md)):

```bash
wab-helper icloud-backup
```

The helper guides you through 4 steps:
1. Scans `~/Library/Mobile Documents` for WhatsApp and WhatsApp Business E2E iCloud backups and lets you select one if multiple exist.
2. Checks free disk space and downloads any `.icloud` placeholder files from iCloud Drive via `brctl`.
3. Prompts for an output folder (defaulting to a portable folder such as `~/WhatsApp-iOS-E2E-Backup`).
4. Copies all backup files, verifies SHA-256 checksums, and writes `collection_inventory.json`.

*(If you plan to run `wab-archiver` on a Windows or Linux machine, copy the entire collected folder as-is to that machine.)*

### Step 2 — Run the Archiver

Point `--wa-root` to the collected iCloud backup folder and pass your 64-character hex key via `--e2e-key`. Pair `--ios-backup` (and `--ios-password` if your local backup is encrypted) to load saved contact names:

```bash
wab-archiver archive \
  --wa-root "/path/to/WhatsApp-iOS-E2E-Backup" \
  --e2e-key 1a2b3c4d5e6f7a8b9c0d1e2f3a4b5c6d7e8f9a0b1c2d3e4f5a6b7c8d9e0f1a2b \
  --ios-backup "/path/to/Backup/<UDID>" \
  --output "/path/to/output" \
  --dry-run
```

> 💡 **Subsequent runs:** Once your iPhone Contacts have been extracted into your archive, future E2E runs will automatically retain them if you omit `--ios-backup` (though pairing a fresh `--ios-backup` keeps newly added contacts up to date).

Or save the settings in `config.toml`:

```toml
output     = "/path/to/output"
wa_root    = "/path/to/WhatsApp-iOS-E2E-Backup"
e2e_key    = "1a2b3c4d5e6f7a8b9c0d1e2f3a4b5c6d7e8f9a0b1c2d3e4f5a6b7c8d9e0f1a2b"
ios_backup = "/path/to/Backup/<UDID>"
```

---

## How iOS Backup Extraction Works

### Local iPhone Backup (`--ios-backup`)
1. **Manifest Parsing (`Manifest.db`)**: The archiver opens the backup's SQLite manifest to locate WhatsApp's AppGroup container:
   - Standard WhatsApp: `AppDomainGroup-group.net.whatsapp.WhatsApp.shared`
   - WhatsApp Business: `AppDomainGroup-group.net.whatsapp.WhatsAppSMB.shared`
2. **Encrypted Backups**: When `--ios-password` is provided, the archiver unlocks the backup keybag using PBKDF2 + AES-GCM/CBC, decrypting files transparently on the fly without writing unencrypted intermediate backups to disk.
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

### E2E Encrypted iCloud Backup (`--wa-root` + `--e2e-key`)
1. **Inventory & Manifest Validation**: Verifies `collection_inventory.json` checksums (when present) and parses `Backup.plist` to locate encrypted database files and media archives (`Media.tar`, `GIFs.tar`, `Document.tar`, `Stickers.tar`, `SMB.tar`, `ChatStorage.sqlite.enc`).
2. **Decryption & Decompression**: Derives keys via WhatsApp's HKDF-SHA256 scheme, verifies archive trailer HMACs, decrypts AES-CBC payloads, and decompresses `pbze`/LZFSE streams into a temporary staging folder on the `--output` volume.
3. **Database Promotion & Contact Bridging**: Runs integrity checks on decrypted SQLite databases, links extracted iPhone Contacts (from `--ios-backup` if provided) with WhatsApp account identifiers, and safely moves databases into `<output>/Whatsapp Databases/`.

> 💡 **Optional — Enrich Profile Pictures (and Missing Contact Metadata):** iOS backups do not include contact or group profile pictures (and E2E iCloud backups without a local device backup lack saved Contacts). After archiving, you can enrich avatars, push names, and bios offline from a local WhatsApp Web browser session — see the **[WhatsApp Web Import Guide](../viewer/whatsapp-web-import.md)**.

---

## Troubleshooting

### "Manifest.db not found"
- Verify the path passed to `--ios-backup` points directly to the `<UDID>` directory containing `Manifest.db`, not to the parent `Backup/` folder.
- If you backed up with macOS Finder, ensure Terminal has **Full Disk Access** in `System Settings → Privacy & Security → Full Disk Access` to access `~/Library/Application Support/MobileSync/`.

### "Decryption failed / Incorrect password" (Local iPhone Backup)
- The password is the **iPhone backup encryption password** set in Finder or Apple Devices, NOT your Apple ID password or device lockscreen PIN.
- If you forgot your backup password, Apple allows resetting it on the device: `Settings → General → Transfer or Reset iPhone → Reset → Reset All Settings` (this resets backup password without deleting device data, allowing you to create a new backup with a new password).

### "No WhatsApp data found in backup"
- Ensure WhatsApp was installed and active on the device during the backup.
- If you use WhatsApp Business, the archiver automatically detects `WhatsAppSMB.shared`. Ensure the app had chats present when the backup ran.

### "Unmaterialized iCloud (.icloud) placeholders" (E2E iCloud Backup)
- You pointed `--wa-root` directly at `~/Library/Mobile Documents/...` while files were still only stored in iCloud. Run `wab-helper icloud-backup` on macOS first to download and collect the complete backup.
- Ensure Terminal has **Full Disk Access** in `System Settings → Privacy & Security → Full Disk Access` so the helper can read `~/Library/Mobile Documents`.

### "HMAC authentication failed" or "Invalid PKCS#7 padding" (E2E iCloud Backup)
- Double-check that your 64-character hex `--e2e-key` matches the key used when the iCloud backup was created (64 hexadecimal characters `0-9`, `a-f`).
- If the backup was interrupted during collection, delete the incomplete collected folder and re-run `wab-helper icloud-backup`.
