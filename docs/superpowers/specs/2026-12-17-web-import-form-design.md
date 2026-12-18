# Web import form (stage 2a+) — design

Builds on `2026-12-17-import-web-viewer-design.md` and `2026-12-17-chat-import-design.md`.

## Intent
Let the user add WhatsApp "Export chat" zips from the viewer's browser UI instead of running
`wab-import add` in a terminal (the viewer is used from another PC on the LAN). Approved by the
user: import only from the machine running `serve` by default; remote import only with an explicit
flag.

## Goals
- An "Import" panel in the web UI: pick/drag one or more zips, edit "my names/numbers", choose a
  date order (auto by default), start, watch per-zip progress, chat list refreshes at the end.
- Reuse the CLI's importer unchanged (`import_zips`, identities, `--date-order` semantics);
  identical results to `wab-import add`.

## Non-goals / anti-goals
- No auth, accounts, or TLS (dev stage). No editing/deleting chats. No Telegram. No resumable
  uploads. No new dependencies. The existing read paths stay read-only and unchanged.
- It must NOT become possible for another website, another LAN device (without the flag) or a
  crafted request to write to the DB or the disk.

## Security model (binding)
- Write endpoints exist only under `/api/import*` and are all non-GET.
- **Loopback-only by default:** a write request is accepted only if the TCP peer (`request.remote_addr`)
  is a loopback address. `wab-import serve --allow-remote-import` lifts that; with the flag and a
  non-loopback `--host`, serve prints a second stderr warning
  (`WARNING: remote import enabled; anyone on this network can add data to your chat database`).
  Without the flag, the UI shows the panel disabled with an explanation when the client is remote
  (`GET /api/import/status` returns `{"enabled": bool, "reason": ...}`).
- **CSRF / cross-site:** every write request needs header `X-Import-Token` equal to a random
  per-process token (`secrets.token_urlsafe`) that `GET /api/import/status` returns only to
  allowed clients, never to cross-origin pages (no CORS headers exist; JSON via fetch with a custom
  header cannot be sent cross-site without a CORS preflight, which is never approved). Requests
  whose `Origin` header is present must match the request host, else 403. Host check stays.
- Upload limits: `--max-upload-mb` (default 512) enforced by Flask `MAX_CONTENT_LENGTH` per request
  and per-file; only `.zip` names; uploaded bytes go to `<db-dir>/.import-tmp/` under a random
  server-generated filename (client filename is only used for display, sanitised); the temp file is
  deleted after the zip is processed (also on failure and on startup cleanup of stale files).
- One import job at a time (HTTP 409 otherwise). Zip safety is the importer's existing logic
  (`safe_member_path`, media under `chats_media/<conv>/`).
- Errors shown to the user contain the importer's message but never server paths (strip temp path).

## Design
- `wab_import/web/imports.py`: `ImportManager(db_path, token, allow_remote)`: owns the job state
  (`idle|running|done`), per-zip result list, a worker thread; the worker opens its OWN read-write
  connection (`shared.chat_store.open_db`), `ensure_account`, calls `import_zip` per file, appends
  `{name, ok, added, skipped, error}`; closes the connection at the end. Identities:
  `add_identities` for the names given in the form; if none stored and none given ⇒ 400.
- Routes (in `app.py`): `GET /api/import/status` → `{enabled, reason, token, identities, running}`;
  `POST /api/import` (multipart: `files[]`, `me` (repeated), `date_order` in `auto|dmy|mdy|ymd`)
  → 202 `{job: id}`; `GET /api/import/job` → `{state, results: [...], current}` for polling;
  409 when a job is running; 400 for bad input, non-zip names, empty uploads; 403 for remote
  without flag / bad token / bad Origin; 413 above the size limit.
- Front end: an Import button (sidebar header) opens a panel: file input (multiple, `.zip`) with
  drag and drop, "My names/numbers" textarea (one per line, prefilled from `identities`), date order
  select, Start button, result list (OK name: N added, M skipped / FAILED name: message), polling
  every 1 s while running, on completion reload the conversation list. Disabled with the reason when
  `enabled` is false. No inline script/style; DOM via textContent (existing CSP rules).
- CLI: `serve` gains `--allow-remote-import` and `--max-upload-mb N`; passes them to `create_app`.
- Docs: `docs/importer/index.md` (web import, security notes), README line, CHANGELOG.

## Approaches considered
1. Synchronous upload+import in the POST: simplest, but a large zip blocks the request/timeouts and
   gives no progress. Rejected.
2. **Upload then background worker thread with polling (chosen):** progress per zip, one job at a time,
   no new dependencies.
3. Task queue/process pool: overkill for a single-user dev tool.

## Left to the builder
Exact CSS, token header name spelling (fixed above), polling interval, how the temp dir is
named/cleaned (spec above), test fixtures (reuse `tests/importer` zip builders).

## Review focus
- Remote client without the flag ⇒ 403 on every `/api/import*` write and no token in status.
- Cross-site POST (Origin differs, token missing/wrong) ⇒ 403; Host header spoof ⇒ 400.
- Zip bombs/huge uploads ⇒ 413, temp files always removed; client filename `../x.zip` can't escape.
- Two concurrent POSTs ⇒ one 409; a failing zip does not stop the next; the viewer keeps serving
  reads during an import (WAL / busy handling) and sees new data after.
- Importing the same zip twice adds 0 messages the second time (idempotent via the web form too).
