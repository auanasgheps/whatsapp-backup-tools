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
| `WAB_TRUST_PROXY` | `0` | Number of trusted reverse proxies in front of `wab-viewer` for `X-Forwarded-*` headers (e.g. `1` behind Traefik/Caddy/Nginx, `2` behind Cloudflare + local proxy). Keep `0` when accessed directly. |
| `WAB_AUTH_HEADER` | `""` | Reverse-proxy identity header required on requests (e.g. `Remote-User`, `X-Forwarded-User`, `Cf-Access-Authenticated-User-Email`). Automatically defaults to `Remote-User` if `WAB_AUTH_LOGIN_URL` is set. Leave both unset to disable. |
| `WAB_AUTH_LOGIN_URL` | `""` | URL to redirect unauthenticated browser requests to (your IdP login URL or public reverse-proxy URL). Supports an optional `{url}` placeholder for the URL-encoded target address. |
| `WAB_AUTH_TRUSTED_PROXIES` | `""` | Comma-separated proxy IP addresses or CIDRs (e.g. `127.0.0.1,172.18.0.0/16`) allowed to supply `WAB_AUTH_HEADER`. Checked against the raw TCP peer address before `ProxyFix`, preventing header spoofing on an exposed port. |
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

## Reverse Proxy & External Authentication

`wab-viewer` intentionally does not include built-in user authentication. Instead, delegate
login to a reverse proxy or identity provider (Authelia, Authentik, `oauth2-proxy`,
Cloudflare Access, or Tailscale) so unauthenticated requests never reach the viewer.

> **Important:** When placing `wab-viewer` behind a reverse proxy, do **not** publish port
> `5000` publicly on the host (`ports: ["5000:5000"]`). Attach it only to an internal Docker
> network (or bind to `127.0.0.1:5000:5000`) so clients cannot bypass the proxy.

- Set `WAB_TRUST_PROXY=1` (or `2` if there are two proxies, such as Cloudflare + Traefik) so
  the viewer honors `X-Forwarded-Proto`, `X-Forwarded-Host`, `X-Forwarded-Port`, and
  `X-Forwarded-For`. Leave it at `0` when connecting directly.
- Keep `WAB_BASE_PATH` explicit if serving under a sub-path (`X-Forwarded-Prefix` is ignored).
- Configure your identity provider / proxy to issue session cookies with `SameSite=Lax` or
  `SameSite=Strict` (avoid `SameSite=None`). Because `wab-viewer` delegates authentication
  entirely, it does not maintain its own CSRF tokens on state-changing routes.
- **`GET /api/health`** returns `{"status": "ok"}` with no database queries or archive data,
  so Docker healthchecks and proxy probes can bypass authentication cleanly.

### Enforcing Auth & Redirecting to Your IdP (When Port `5000` Is Exposed Locally)

If you keep port `5000` published on your host (for example on a LAN NAS or home server)
while also serving `wab-viewer` through a reverse proxy with an Identity Provider, enable
the viewer's forward-auth guard so unauthenticated browser visits redirect to your IdP
instead of opening the archive:

- **`WAB_AUTH_LOGIN_URL`** (CLI: `--auth-login-url`): Where unauthenticated browser visits
  are redirected (`302`).
  - Point it at your public reverse-proxy URL (e.g. `https://whatsapp.example.com/`) so
    opening `http://<nas-ip>:5000` sends the browser straight through your proxy and IdP.
  - Or point it directly at your IdP login endpoint, with either a fixed return URL
    (`https://auth.example.com/?rd=https://whatsapp.example.com/`) or the `{url}`
    placeholder (`https://auth.example.com/?rd={url}`, which expands to the URL-encoded
    request URL — pair with `WAB_TRUST_PROXY=1`).
- **`WAB_AUTH_HEADER`** (CLI: `--auth-header`): The identity header injected by your proxy
  (defaults to `Remote-User` whenever `WAB_AUTH_LOGIN_URL` is set; customize for
  `X-Forwarded-User`, `Cf-Access-Authenticated-User-Email`, `Tailscale-User-Login`, etc.).
  If you set `WAB_AUTH_HEADER` without `WAB_AUTH_LOGIN_URL`, unauthenticated requests
  receive `401 Unauthorized`.
- **`WAB_AUTH_TRUSTED_PROXIES`** (CLI: `--auth-trusted-proxies`): Comma-separated IP
  addresses or CIDRs of your reverse proxy (e.g. `127.0.0.1,172.18.0.0/16`). When set,
  `wab-viewer` only honors `WAB_AUTH_HEADER` from connections whose raw TCP peer address
  matches this list—rejecting forged identity headers sent directly to port `5000`, even if
  `X-Forwarded-For` is also spoofed.
- **API & expired sessions**: Unauthenticated `/api/*` and `/media/*` requests receive
  `401 Unauthorized` JSON with `login_url`, and the web UI automatically redirects the tab
  to sign in again when a session expires. `GET /api/health` remains exempt.

> **Security Note:** Whenever port `5000` remains published on the host, always pair
> `WAB_AUTH_LOGIN_URL` with `WAB_AUTH_TRUSTED_PROXIES` set to your reverse proxy's IP or
> Docker network subnet so direct callers cannot spoof the identity header. Keeping port
> `5000` unexposed (internal Docker network or `127.0.0.1:5000:5000`) remains recommended.

### Traefik + Authelia (Docker Labels)

```yaml
services:
  wab-viewer:
    image: ghcr.io/auanasgheps/whatsapp-backup-tools:latest
    container_name: wab-viewer
    environment:
      WAB_MODE: viewer
      WAB_TRUST_PROXY: "1"
    # No public ports: reachable only from Traefik on the shared network
    networks:
      - proxy
    volumes:
      - /path/to/my-archive:/archive
    labels:
      traefik.enable: "true"
      traefik.http.routers.wab.rule: "Host(`whatsapp.example.com`)"
      traefik.http.routers.wab.entrypoints: "websecure"
      traefik.http.routers.wab.tls.certresolver: "letsencrypt"
      # Replace with the name of your Authelia/Authentik forward-auth middleware
      traefik.http.routers.wab.middlewares: "authelia@docker"
      traefik.http.services.wab.loadbalancer.server.port: "5000"
    restart: unless-stopped

networks:
  proxy:
    external: true
```

### Caddy + Authelia / Authentik (`forward_auth`)

```caddy
whatsapp.example.com {
    forward_auth authelia:9091 {
        uri /api/authz/forward-auth
        copy_headers Remote-User Remote-Groups Remote-Email Remote-Name
    }
    reverse_proxy wab-viewer:5000
}
```

### Nginx + Authelia / `oauth2-proxy` (`auth_request`)

```nginx
location / {
    auth_request /oauth2/auth;
    error_page 401 =302 /oauth2/sign_in;
    proxy_pass http://127.0.0.1:5000;
    proxy_set_header Host $host;
    proxy_set_header X-Forwarded-Host $host;
    proxy_set_header X-Forwarded-Port $server_port;
    proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
    proxy_set_header X-Forwarded-Proto $scheme;
}

# If using WAB_BASE_PATH=/whatsapp, match /whatsapp/api/health instead
location = /api/health {
    auth_request off;
    proxy_pass http://127.0.0.1:5000/api/health;
}
```

### Tailscale Serve (Zero-Config Private Access)

If you run `wab-viewer` on a host with Tailscale, leave it bound to `127.0.0.1:5000` and
expose it strictly to your tailnet over HTTPS:

```bash
tailscale serve https / http://127.0.0.1:5000
```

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
