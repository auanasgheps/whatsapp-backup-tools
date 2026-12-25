# Running with Docker

A Docker image for running `wab-archiver` and `wab-viewer` is published to the GitHub
Container Registry for every release:

```bash
docker pull ghcr.io/auanasgheps/whatsapp-backup-tools:latest
```

Images are tagged with the release version (e.g. `0.90`) and `latest`, for `linux/amd64`
and `linux/arm64`. Each image is built only after the test suite passes on the image's
own Python.

The image is meant for servers and NAS boxes where the WhatsApp folder reaches the
machine by other means (Syncthing, SFTP, a mounted backup), or pulled directly from an
Android phone over **Wi-Fi ADB** (Wireless Debugging) or USB passthrough. `adb` is
included in the image, so `wab-archiver --from-adb` and `wab-sweeper` are supported.

## Configuration via Environment Variables

The container is configured through environment variables via its entrypoint (`WAB_MODE`
defaults to `viewer`):

| Variable | Default | Description |
| --- | --- | --- |
| `WAB_MODE` | `viewer` | Container mode: `viewer`, `archiver`, or `archive` (alias for `archiver`). |
| `WAB_CONFIG` | `/config/config.toml` | Path to the archiver TOML config file (used when `WAB_MODE=archiver`). |
| `WAB_PORT` | `5000` | Port `wab-viewer` listens on (useful with `network_mode: host`). |
| `WAB_ARCHIVE_DIR` | `/archive` | Archive directory passed to `wab-viewer`. |
| `WAB_BASE_PATH` | `""` | URL prefix when served behind a reverse proxy (e.g. `/whatsapp`). |
| `WAB_EXPORT_TMP_DIR` | *(unset; uses system `/tmp`)* | Optional directory for staging per-chat static HTML/ZIP exports. Set to a disk-backed path (e.g. `/archive/.export_tmp` or a dedicated volume) when exporting multi-GB chats with media on hosts where `/tmp` is small or RAM-backed. |
| `WAB_MAX_IMPORT_ZIP_MB` | *(unset; unlimited)* | Optional max upload size in MiB (positive integer) for importing WhatsApp "Export chat" `.zip` files through `wab-viewer`'s browser UI. Handy on disk-constrained NAS or shared servers. |
| `PUID` | `1000` | User ID the container drops privileges to at startup. |
| `PGID` | `1000` | Group ID the container drops privileges to at startup. |
| `ANDROID_USER_HOME` | *(unset; uses `$HOME/.android`)* | Optional directory where `adb` stores its RSA keypair (`adbkey`/`adbkey.pub`). Set to a mounted writable path (e.g. `/config/.android`) to persist device authorization across container recreates. |

## Archiving

Mount the WhatsApp source, the archive, and the folder holding `config.toml`, then use
container paths in the config (e.g. `wa_root = "/source/WhatsApp"`,
`output = "/archive"`):

```bash
docker run --rm \
  -e WAB_MODE=archiver \
  -v /path/to/WhatsApp:/source/WhatsApp:ro \
  -v /path/to/my-archive:/archive \
  -v /path/to/config:/config \
  ghcr.io/auanasgheps/whatsapp-backup-tools:latest
```

If `/config/config.toml` does not exist yet and `/config` is mounted read-write, the
container generates `/config/example-config.toml` and exits so you can edit and rename it
to `config.toml`. Once configured, you can mount `/config` read-only (`:ro`) if preferred.

You can still pass extra flags (e.g. `--dry-run`) or use a custom config path via
`WAB_CONFIG`:

```bash
docker run --rm \
  -e WAB_MODE=archiver \
  -e WAB_CONFIG=/config/my-backup.toml \
  -v /path/to/WhatsApp:/source/WhatsApp:ro \
  -v /path/to/my-archive:/archive \
  -v /path/to/config:/config:ro \
  ghcr.io/auanasgheps/whatsapp-backup-tools:latest \
  --dry-run
```

## Viewing

`WAB_MODE` defaults to `viewer`, which automatically binds to `0.0.0.0` on `WAB_PORT`
(default `5000`) with `--no-browser` and serves `/archive`:

```bash
docker run -d --name wab-viewer \
  -p 5000:5000 \
  -v /path/to/my-archive:/archive \
  ghcr.io/auanasgheps/whatsapp-backup-tools:latest
```

> **Note:** Mount `/archive` read-write (do not add `:ro`). `wab-viewer` creates and updates
> `.wa_viewer.db` (FTS/preferences cache), `.wa_media_archiver.db` (WAL/migrations),
> `preserved_messages.db` (when importing WhatsApp chat export `.zip` files in the browser), and
> source database indexes inside the archive folder.

Then open `http://<server>:5000`. To serve it behind a reverse proxy under a sub-path,
add `-e WAB_BASE_PATH=/whatsapp` (see the [Viewer Guide](viewer/index.md)).

## Docker Compose

A ready-to-use Compose file, environment template, and archiver config template are available in [`docker/docker-compose.yml`](../docker/docker-compose.yml), [`docker/env.example`](../docker/env.example), and [`docker/config.toml.example`](../docker/config.toml.example):

```bash
cd docker
cp env.example .env
# Edit .env with your host paths and optional settings
mkdir -p config && cp config.toml.example config/config.toml
# Edit config/config.toml if needed (e.g. e2e_key, timezone, ping_url)
docker compose up -d
```

The `wab-archiver` service uses `command: ["sleep", "infinity"]` so `docker compose up -d` (and Portainer/Dockge stack deploys) creates both containers without immediately triggering an archive run. Run the archiver on demand or from cron with:

```bash
docker compose exec wab-archiver docker-entrypoint.sh
```

You can also pass extra flags (e.g. `docker compose exec wab-archiver docker-entrypoint.sh --dry-run`), or run `docker exec wab-archiver wab-archiver` once `config.toml` exists (prefer `docker-entrypoint.sh` so `PUID`/`PGID` privilege dropping is applied).

Or, if you prefer to paste a self-contained Compose configuration directly (e.g. into Portainer or Dockge) without an `.env` file:

```yaml
services:
  wab-viewer:
    image: ghcr.io/auanasgheps/whatsapp-backup-tools:latest
    container_name: wab-viewer
    environment:
      WAB_MODE: viewer
      # PUID: 1000
      # PGID: 1000
      # WAB_PORT: 5000
      # WAB_BASE_PATH: /whatsapp
    ports:
      - "5000:5000"
    volumes:
      - /path/to/my-archive:/archive
    restart: unless-stopped

  wab-archiver:
    image: ghcr.io/auanasgheps/whatsapp-backup-tools:latest
    container_name: wab-archiver
    init: true
    command: ["sleep", "infinity"]
    environment:
      WAB_MODE: archiver
      # PUID: 1000
      # PGID: 1000
      # WAB_CONFIG: /config/config.toml
    volumes:
      - /path/to/WhatsApp:/source/WhatsApp:ro
      - /path/to/my-archive:/archive
      - /path/to/config:/config
    restart: unless-stopped
```

### Scheduled Archiving with a Sidecar (Ofelia)

If you manage your stack purely through Docker Compose (e.g. Portainer, Dockge, or a NAS UI) and prefer not to edit the host crontab, you can add an [Ofelia](https://github.com/mcuadros/ofelia) sidecar to trigger `docker-entrypoint.sh` inside the idle `wab-archiver` container on a schedule (`job-exec`):

```yaml
services:
  wab-viewer:
    image: ghcr.io/auanasgheps/whatsapp-backup-tools:latest
    container_name: wab-viewer
    environment:
      WAB_MODE: viewer
    ports:
      - "5000:5000"
    volumes:
      - /path/to/my-archive:/archive
    restart: unless-stopped

  wab-archiver:
    image: ghcr.io/auanasgheps/whatsapp-backup-tools:latest
    container_name: wab-archiver
    init: true
    command: ["sleep", "infinity"]
    environment:
      WAB_MODE: archiver
    volumes:
      - /path/to/WhatsApp:/source/WhatsApp:ro
      - /path/to/my-archive:/archive
      - /path/to/config:/config
    labels:
      ofelia.enabled: "true"
      ofelia.job-exec.wab-archiver.schedule: "0 0 4 * * *" # Daily at 04:00 (sec min hour dom month dow)
      ofelia.job-exec.wab-archiver.command: "docker-entrypoint.sh"
      ofelia.job-exec.wab-archiver.no-overlap: "true"
    restart: unless-stopped

  scheduler:
    image: mcuadros/ofelia:latest
    command: daemon --docker
    volumes:
      - /var/run/docker.sock:/var/run/docker.sock:ro
    restart: unless-stopped
```

- **6-field cron:** Ofelia's `schedule` starts with seconds (`sec min hour dom month dow`) or accepts presets like `@daily`. Running overnight (e.g. `04:00`) gives WhatsApp's local backup and your sync tool (Syncthing/`rsync`) time to finish.
- **Overlap protection:** `no-overlap: "true"` skips a scheduled tick if the previous run is still active.
- **Monitoring:** Pair this with `ping_url` in `config.toml` (see [Report Scheduled Runs to a Monitor](archiver/recipes.md#6-report-scheduled-runs-to-a-monitor---ping-url)) to get alerted if a run fails or is missed.

## Using ADB (Wi-Fi / USB)

The image includes `adb`, allowing you to run `wab-archiver --from-adb` and `wab-sweeper`
against an Android phone on the same LAN over Wi-Fi ADB (or over USB on Linux hosts).

1. **Persist ADB keys:** Set `ANDROID_USER_HOME=/config/.android` on the container (with
   `/config` mounted read-write, or mount a dedicated writable volume) so your phone's
   authorization survives container recreates and updates.
2. **Pair & connect via `docker-entrypoint.sh`:** Always invoke `adb` through
   `docker-entrypoint.sh` so the ADB server, keypair, and `wab-archiver` all run as the
   same `PUID`/`PGID`:

   ```bash
   # Android 11+ Wireless Debugging (one-time pairing)
   docker compose exec wab-archiver docker-entrypoint.sh adb pair <phone-ip>:<pair-port>

   # Connect (port shown under Wireless Debugging or 5555 for TCP/IP ADB)
   docker compose exec wab-archiver docker-entrypoint.sh adb connect <phone-ip>:<port>

   # Verify device is authorized
   docker compose exec wab-archiver docker-entrypoint.sh adb devices
   ```

3. **Run archiving or sweeping:** Enable `from_adb = true` (and optionally
   `pull_media = true`) in `config.toml`, then run:

   ```bash
   docker compose exec wab-archiver docker-entrypoint.sh
   # Or run wab-sweeper:
   docker compose exec wab-archiver docker-entrypoint.sh wab-sweeper --help
   ```

- **mDNS discovery:** `adb connect <ip>:<port>` works in default bridge networking.
  Automatic mDNS discovery requires `network_mode: host`.
- **Multiple devices:** Set `ANDROID_SERIAL=<ip>:<port>` (or device serial) to target a
  specific phone.
- **USB passthrough (Linux):** Pass `--device /dev/bus/usb` (or add
  `devices: ["/dev/bus/usb:/dev/bus/usb"]` in Compose) and ensure the host grants access
  to the USB device for your `PUID`/`PGID`.

## Explicit Commands

Passing an explicit command (such as `wab-viewer ...`, `wab-archiver ...`, or `sh`)
bypasses `WAB_MODE` and executes your command directly:

```bash
docker run --rm ghcr.io/auanasgheps/whatsapp-backup-tools:latest wab-archiver --help
```

## File ownership

By default, the entrypoint drops privileges to UID/GID `1000:1000`. If your mounted
`/archive` or `/config` directory belongs to a different user (common on NAS systems
such as Unraid `99:100`, Synology, or TrueNAS), set `PUID` and `PGID` to match your
host directory owner so SQLite databases and media stay readable and writable:

```bash
docker run -d --name wab-viewer \
  -e PUID="$(id -u)" \
  -e PGID="$(id -g)" \
  -p 5000:5000 \
  -v /path/to/my-archive:/archive \
  ghcr.io/auanasgheps/whatsapp-backup-tools:latest
```

In Docker Compose, set `PUID` and `PGID` in `.env` (see `docker/env.example`). Passing
`--user "$(id -u):$(id -g)"` (or `user:` in Compose) also works and runs the container
non-root directly without invoking the entrypoint's privilege drop.
