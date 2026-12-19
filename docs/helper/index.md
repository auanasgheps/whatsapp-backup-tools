[← Back to Main Readme](../../README.md) • [Archiver Guide](../archiver/index.md) • [Viewer Guide](../viewer/index.md) • [Sweeper Guide](../sweeper/index.md)

# `wab-helper` — Standalone Desktop Helper Tools

`wab-helper` groups the desktop-side data collection utilities into one zero-dependency (Python standard library only) CLI tool:

| Subcommand | Platform | Purpose |
| --- | --- | --- |
| `web-export` | Windows, macOS, Linux | Extract WhatsApp Web contact names, group titles, `@lid` mappings, and cached avatars from a local Chromium browser into a `.zip` bundle for `wab-viewer`. |
| `icloud-backup` | macOS | Download (materialize) and collect an end-to-end encrypted WhatsApp iOS backup from iCloud Drive with SHA-256 verification. |

## Ways to Run

### 1. Installed with `whatsapp-backup-tools` (desktop all-in-one)

```bash
pip install --upgrade whatsapp-backup-tools
wab-helper --help
wab-helper web-export
wab-helper icloud-backup
```

### 2. Standalone Single-File Archive (`wab-helper.pyz`)

If `whatsapp-backup-tools` runs on a different machine (for example, a NAS, Linux server, or Docker host), download `wab-helper.pyz` from the [GitHub Releases](https://github.com/auanasgheps/whatsapp-backup-tools/releases) page onto your desktop. It requires only Python 3.11+ and no `pip install`:

```bash
python3 wab-helper.pyz --help
python3 wab-helper.pyz web-export
python3 wab-helper.pyz icloud-backup
```

## Subcommands

### `wab-helper web-export`

Scans local Chromium browsers (Chrome, Microsoft Edge, Brave, etc.) for WhatsApp Web IndexedDB data and exports metadata + cached avatars to a `.zip` archive. See [WhatsApp Web Import](../viewer/whatsapp-web-import.md) for the full guide.

```bash
wab-helper web-export --list-profiles
wab-helper web-export --browser Chrome --profile Default -o wa_web_export.zip
```

### `wab-helper icloud-backup`

Runs the interactive 4-step macOS workflow to locate, materialize `.icloud` placeholders via `brctl download`, copy, and verify a WhatsApp iOS E2E backup into a clean local folder with `collection_inventory.json`. See [iOS Setup](../archiver/setup-ios.md) for the full guide.

```bash
wab-helper icloud-backup
```

> **Note:** The legacy `python3 -m wab_archiver.ios_icloud_helper` invocation still works as a deprecated shim for backwards compatibility, and delegates to `wab-helper icloud-backup`.

---

## Navigation

- **Previous**: [Sweeper Guide (`wab-sweeper`)](../sweeper/index.md)
- **Home**: [Main Project Readme](../../README.md)
