[← Back to Main Readme](../README.md)

# Prerequisites & Installation

Everything you need to get started with **WhatsApp Backup Tools (`whatsapp-backup-tools`)**.

---

## 1. System Requirements

- **Python**: Version 3.11 or later is required (Python 3.12 recommended).
- **Supported Operating Systems**: Windows 10/11, macOS (12+), and modern Linux distributions.
- **Local Storage**: Adequate free disk space for your media and extracted databases. All processing is 100% local—no data leaves your machine.

---

## 2. Installation

Install directly via `pip` from PyPI:

```bash
pip install whatsapp-backup-tools
```

Or clone the repository and install locally:

```bash
git clone https://github.com/auanasgheps/whatsapp-backup-tools.git
cd whatsapp-backup-tools
pip install .
```

You can also download pre-built `.whl` packages from [GitHub Releases](https://github.com/auanasgheps/whatsapp-backup-tools/releases) and install them:

```bash
pip install whatsapp_backup_tools-x.xx-py3-none-any.whl
```

> 💡 **Windows users:** If `pip` is not recognized, run `py -m pip install whatsapp-backup-tools` (or `py -m pip install .` if installing from a local clone) instead. If `wab-archiver` or `wab-viewer` is also not recognized after installing, run them via `py -m wab_archiver ...`, `py -m wab_viewer ...`, `py -m wab_sweeper ...`, or `py -m wab_helper ...`.
>
> 💡 **macOS / Linux users:** If `pip` reports `externally-managed-environment`, install with [`pipx`](https://pipx.pypa.io/) (`pipx install whatsapp-backup-tools`) or inside a virtual environment (`python3 -m venv .venv`).

This registers the four unified CLI commands:
- **`wab-archiver`**: Preserves and organizes media into a structured directory tree.
- **`wab-viewer`**: Launches the local WebUI chat viewer.
- **`wab-sweeper`**: Safely reclaims storage on Android devices via ADB after verifying archived copies.
- **`wab-helper`**: Standalone desktop helper for WhatsApp Web metadata/avatar export and macOS iCloud E2E backup collection.

All required core packages (`flask`, `waitress`, `wa-crypt-tools`, `iphone-backup-decrypt`, `cryptography`, `lzfse`) are automatically installed. *(On Windows, install `tzdata` with `pip install tzdata` if you want to set a custom `--timezone` / `timezone`.)*

### Manual Execution (without pip)

Alternatively, clone the repository and run the tools directly using Python without installing the package:

```bash
git clone https://github.com/auanasgheps/whatsapp-backup-tools.git
cd whatsapp-backup-tools
python -m wab_archiver --help
python -m wab_viewer --help
python -m wab_sweeper --help
python -m wab_helper --help
```

When using manual execution, you must manually install required packages (`pip install flask waitress wa-crypt-tools iphone-backup-decrypt cryptography lzfse`).

---

## 3. Platform-Specific Prerequisites

- **Android Users**:
  - Enable **End-to-End Encrypted Backup** in WhatsApp (`Settings → Chats → Chat Backup → End-to-end Encrypted Backup`) and save your 64-digit key.
  - **ADB (Android Debug Bridge)**: Required if using automated USB extraction (`--from-adb` or `--pull-media`).
  - No root is required.
  - Review the [Android Setup Guide](archiver/setup-android.md).

- **iOS Users**:
  - **Local Device Backup (Recommended)**: In-app WhatsApp E2E backup must be **disabled** before making a local computer backup via **Apple Devices / iTunes / Finder** (`--ios-backup`).
  - **E2E iCloud Backup**: Longer, multi-step workflow requiring a Mac signed into iCloud (`wab-helper icloud-backup` or standalone `python3 wab-helper.pyz icloud-backup`), your 64-digit E2E key, and optionally a local device backup (`--ios-backup`) for saved contact names.
  - Review the [iOS Setup Guide](archiver/setup-ios.md).

- **WhatsApp Chat Export (`.zip`) Users**:
  - **No phone backup tools required** — no ADB, no 64-digit key, and no iTunes/Finder backup needed.
  - Just the `.zip` file from WhatsApp's built-in **Export chat** menu (Android or iOS, with or without media) and your display name or phone number.
  - Import right in the browser with `wab-viewer` or in bulk with `wab-archiver` — see the [Chat Export `.zip` Import Guide](archiver/import-export-zip.md).

---

## 4. Third-Party Libraries & Dependencies

WhatsApp Backup Tools uses the following open-source dependencies (installed automatically via `pip` or bundled locally):

| Library | Type | Purpose | Component |
| :--- | :--- | :--- | :--- |
| [`flask`](https://palletsprojects.com/p/flask/) | Python Package | Local WebUI application framework | `wab-viewer` |
| [`waitress`](https://docs.pylonsproject.org/projects/waitress/) | Python Package | Production local HTTP server (`127.0.0.1:5000`) | `wab-viewer` |
| [`wa-crypt-tools`](https://github.com/ElDavoo/wa-crypt-tools) | Python Package | Android `crypt12/14/15` backup decryption | `wab-archiver` |
| [`iphone-backup-decrypt`](https://github.com/jsharkey13/iphone_backup_decrypt) | Python Package | iOS backup parsing and decryption | `wab-archiver` |
| [`cryptography`](https://cryptography.io/) | Python Package | Low-level cryptographic primitives | Archiver decryption pipelines |
| [`lzfse`](https://pypi.org/project/lzfse/) | Python Package | LZFSE stream decompression (`pbze`) | `wab-archiver` (iOS E2E iCloud backups) |
| [`Pico CSS`](https://picocss.com/) | CSS (Bundled) | Semantic, zero-CDN dark/light styling | `wab-viewer` |

*(Optional)* For contributors running tests, linting, or type checking (`pip install -e ".[test,lint]"`): `pytest`, `pytest-cov`, `ruff`, `ty`, and `tzdata`.

---

## Next Step

👉 Proceed to the **[Archiver Guide](archiver/index.md)** to prepare your media archive.
