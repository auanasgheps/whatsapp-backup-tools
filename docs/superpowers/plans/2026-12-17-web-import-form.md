# Web Import Form Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** An "Import" panel in the `wab-import serve` web UI that uploads WhatsApp export zips and imports them with the existing importer, loopback-only unless `--allow-remote-import`.

**Architecture:** A background `ImportManager` (own read-write connection, one job at a time, per-zip results) behind three `/api/import*` routes guarded by peer-address, per-process token and Origin checks; uploads land in a temp dir next to the DB and are deleted after use. The front end adds a panel that polls the job. The read paths stay read-only and unchanged.

**Tech Stack:** Python 3.11, Flask, sqlite3 (`shared.chat_store.open_db`), existing `wab_import.importer.import_zip`, vanilla JS/CSS (CSP: no inline script/style, no innerHTML), pytest (`@pytest.mark.importer`).

**Spec:** `docs/superpowers/specs/2026-12-17-web-import-form-design.md` (builds on `2026-12-17-import-web-viewer-design.md`, `2026-12-17-chat-import-design.md`)

## Global Constraints

- Python `>=3.11`; Flask only; no new dependencies; no network beyond serving.
- Write endpoints exist only under `/api/import*`, all non-GET except `GET /api/import/status` and `GET /api/import/job` (reads of job state).
- Writes accepted only if `request.remote_addr` is loopback (`127.0.0.0/8`, `::1`, `::ffff:127.*`) unless `create_app(..., allow_remote_import=True)` / `serve --allow-remote-import`; otherwise 403 JSON `{"error": "import is only allowed from this machine"}`; the token is never returned to a disallowed client.
- Header `X-Import-Token` (random per process, `secrets.token_urlsafe(32)`, compared with `secrets.compare_digest`) required on `POST /api/import`; a present `Origin` header must equal `request.host_url` origin (scheme+host) else 403; the existing Host check stays in force.
- Upload limits: `serve --max-upload-mb N` (default 512) ⇒ Flask `MAX_CONTENT_LENGTH`; names must end in `.zip` (case-insensitive); uploaded bytes saved to `<db-dir>/.import-tmp/<random hex>.zip`, deleted after each zip is processed (also on failure) and stale files removed at manager start; client filenames are display-only (basename, control chars stripped, max 120 chars).
- One job at a time: a second `POST` while running ⇒ 409 JSON. Job results never contain server paths.
- Existing front-end rules hold: no inline `<script>`/`<style>`/`style=`, no `innerHTML`/`outerHTML`/`insertAdjacentHTML`/`document.write`/`eval`/`new Function`, no external URLs; dynamic styling only via classes/`style.setProperty`.
- Tests marked `@pytest.mark.importer`; ruff line length 100; suite stays green (`/tmp/wabvenv/bin/python -m pytest`; venv recreate: `python -m venv /tmp/wabvenv && /tmp/wabvenv/bin/pip install -e '.[test,lint]'`); ruff via `/tmp/wabvenv/bin/ruff check . && /tmp/wabvenv/bin/ruff format shared wab_import tests/importer`.
- Commit trailer: `Co-Authored-By: Claude Sonnet 5.5 <noreply@anthropic.com>`.

## Review Focus

- A remote client (`remote_addr` non-loopback, no flag) gets 403 on `GET /api/import/status` token field absence and on every write; with the flag it works (Task 2).
- Cross-site POST: wrong/missing token or foreign `Origin` ⇒ 403 and nothing written, nothing left in `.import-tmp` (Task 2).
- Client filename `../../x.zip`, a non-zip, an empty file, a corrupt zip, an oversized upload ⇒ clean 400/413 or a per-zip FAILED result; temp files always removed (Tasks 1–2).
- Two concurrent POSTs ⇒ exactly one 202 and one 409; a failing zip does not stop the next one; reads keep working during an import and show new data after (Tasks 1–2).
- Same zip uploaded twice ⇒ second result `added == 0` (Task 1).

## File Structure

- `wab_import/web/imports.py` — `ImportManager` (job state, worker thread, temp files).
- `wab_import/web/app.py` — `create_app(db_path, allowed_hosts=(), allow_remote_import=False, max_upload_mb=512)`, import routes and guards.
- `wab_import/main.py` — `serve --allow-remote-import`, `--max-upload-mb`, extra warning.
- `wab_import/web/templates/index.html`, `static/app.js`, `static/ui.js`, `static/app.css` — panel.
- `tests/importer/test_web_imports.py`, extended `test_web_app.py`, `test_cli.py`; docs/README/CHANGELOG.

---

### Task 1: ImportManager

**Files:**
- Create: `wab_import/web/imports.py`
- Test: `tests/importer/test_web_imports.py`

**Interfaces:**
- Consumes: `shared.chat_store.open_db(path) -> sqlite3.Connection`; `wab_import.identity.ensure_account(conn) -> int`, `add_identities(conn, account_id, raws) -> list[str]`, `list_identities(conn, account_id) -> list[str]`; `wab_import.importer.import_zip(conn, account_id, zip_path, media_dir, *, forced_order=None, ...) -> ZipResult` (fields `ok`, `error`, `messages_added`, `messages_skipped`); fixtures `make_zip`, `chat_db` in `tests/importer/conftest.py` (read them first).
- Produces:
  ```python
  class ImportBusy(Exception): ...
  class ImportInputError(ValueError): ...   # message safe to show the user
  class ImportManager:
      def __init__(self, db_path: Path, max_upload_bytes: int) -> None   # creates <db-dir>/.import-tmp, removes stale *.zip there
      def identities(self) -> list[str]            # stored "me" identities (own short connection)
      def start(self, files: list[tuple[str, "BinaryIO"]], me: list[str], date_order: str | None) -> str
          # files = (display_name, stream); saves each stream to the temp dir (raises ImportInputError: no files, name not .zip, empty file, > max_upload_bytes), validates date_order in {None,"dmy","mdy","ymd"} and that identities exist (stored or given) else ImportInputError, raises ImportBusy if a job runs; starts a daemon worker thread; returns job id
      def job(self) -> dict   # {"id": str|None, "state": "idle"|"running"|"done", "current": str|None, "results": [{"name": str, "ok": bool, "added": int, "skipped": int, "error": str|None}]}
      def wait(self, timeout: float | None = None) -> None   # join the worker (tests)
  ```
  Display names: basename only, control chars removed, truncated to 120 chars. Error text for failed zips: `ZipResult.error` with any occurrence of the temp dir path removed.

- [ ] **Step 1: Write failing tests** in `test_web_imports.py` (all `@pytest.mark.importer`): `test_start_imports_zip_and_reports_counts` (one zip via `make_zip`, `me=["Anna"]`; after `wait()`: state `done`, one result `ok` with `added == n`, temp dir empty), `test_second_upload_of_same_zip_adds_zero`, `test_failing_zip_does_not_stop_next` (corrupt bytes named `bad.zip` first, valid second ⇒ results `[not ok, ok]`), `test_busy_raises` (hold the worker with a monkeypatched slow `import_zip`; second `start` raises `ImportBusy`), `test_rejects_non_zip_name_empty_and_oversize` (`ImportInputError` each; nothing left in temp dir), `test_requires_identity` (no stored identity and `me=[]` ⇒ `ImportInputError`), `test_display_name_is_basename_only` (`"../../x.zip"` ⇒ `"x.zip"`), `test_error_text_has_no_temp_path`, `test_stale_temp_files_removed_at_init`, `test_bad_date_order_rejected`.
- [ ] **Step 2: Run** `/tmp/wabvenv/bin/python -m pytest tests/importer/test_web_imports.py -v` → FAIL (module missing).
- [ ] **Step 3: Implement** `wab_import/web/imports.py` per the interface. The worker opens its own `open_db(db_path)` read-write connection, `ensure_account`, `add_identities` for `me`, then `import_zip` per file in upload order with `media_dir = db_path.parent / "chats_media"` and `forced_order=date_order`, appends one result per file, deletes each temp file in a `finally`, closes the connection, sets state `done` under a lock (use `threading.Lock`; `start` checks/sets `running` under the same lock). Saving streams: copy in chunks, enforce `max_upload_bytes` per file, temp name `secrets.token_hex(16) + ".zip"`; on any `ImportInputError` while saving, delete everything already saved for this call.
- [ ] **Step 4: Run** the new tests → PASS; then full suite + ruff.
- [ ] **Step 5: Commit** `feat(import): web import manager`.

### Task 2: Import routes and guards

**Files:**
- Modify: `wab_import/web/app.py`
- Test: `tests/importer/test_web_app.py` (extend; keep `pytestmark`)

**Interfaces:**
- Consumes: Task 1 `ImportManager`, `ImportBusy`, `ImportInputError`; existing `_error(message, status)`, `ApiError`, `check_host`.
- Produces: `create_app(db_path: Path, allowed_hosts=(), allow_remote_import: bool = False, max_upload_mb: int = 512) -> Flask`, with routes:
  - `GET /api/import/status` → `{"enabled": bool, "reason": str|None, "token": str|None, "identities": [str], "running": bool}`; for a disallowed client `enabled=false`, `token=null`, `identities=[]`, reason `"import is only allowed from this machine"`.
  - `POST /api/import` (multipart: files in `files`, repeated `me`, `date_order` in `auto|dmy|mdy|ymd`, `auto` ⇒ `None`) → 202 `{"job": id}`; 403 (not allowed / bad token / bad Origin), 400 (`ImportInputError` message), 409 (`ImportBusy`: `"an import is already running"`), 413 (`{"error": "upload too large"}` from `RequestEntityTooLarge`).
  - `GET /api/import/job` → `ImportManager.job()` (403 for disallowed clients).
  - Order of checks on `POST`: peer allowed → Origin → token → size/parse. A 403/413/400 leaves `.import-tmp` empty.

- [ ] **Step 1: Write failing tests** (client via `app.test_client()`; set the peer with `environ_base={"REMOTE_ADDR": ...}`; zips from `make_zip`): `test_status_loopback_returns_token_and_identities`, `test_status_remote_has_no_token_and_is_disabled`, `test_post_remote_without_flag_is_403` (valid token obtained as loopback), `test_post_remote_with_flag_works`, `test_post_without_or_with_wrong_token_is_403`, `test_post_foreign_origin_is_403` (token right, `Origin: http://evil.example`), `test_post_same_origin_ok`, `test_post_imports_then_conversations_visible` (POST, poll job until `done`, then `GET /api/conversations` lists the chat and `GET /api/import/job` results have `added > 0`), `test_post_twice_second_is_409_while_running` (monkeypatched slow importer), `test_post_non_zip_400`, `test_post_oversize_413` (`max_upload_mb=1`, 2 MB body), `test_post_no_files_400`, `test_post_requires_identity_400`, `test_job_endpoint_403_for_remote`, `test_invalid_host_still_400_on_import_routes`, `test_import_tmp_empty_after_failures`, `test_get_on_post_route_405`, `test_error_bodies_contain_no_server_paths`.
- [ ] **Step 2: Run** `pytest tests/importer/test_web_app.py -v` → new tests FAIL.
- [ ] **Step 3: Implement** the routes in `create_app`: build one `ImportManager(db_path, max_upload_mb * 1024 * 1024)` and a `token = secrets.token_urlsafe(32)` per app; `app.config["MAX_CONTENT_LENGTH"] = max_upload_mb * 1024 * 1024 + 1 MiB` slack; a helper `_peer_allowed()` (loopback test with `ipaddress`, handling `::ffff:` mapped addresses and `None` ⇒ not allowed) combined with `allow_remote_import`; security headers (existing `after_request`) apply to the new responses; the JSON `Content-Type`/CSP stay as they are.
- [ ] **Step 4: Run** full suite + ruff → PASS.
- [ ] **Step 5: Commit** `feat(import): web import routes`.

### Task 3: `serve` flags and docs

**Files:**
- Modify: `wab_import/main.py`, `docs/importer/index.md`, `README.md` (one line), `CHANGELOG.md` (Unreleased)
- Test: `tests/importer/test_cli.py`

**Interfaces:**
- Consumes: Task 2 `create_app(..., allow_remote_import, max_upload_mb)`.
- Produces: `wab-import serve [--allow-remote-import] [--max-upload-mb N]` (`N` int ≥ 1, default 512, argparse error ⇒ exit 2); passes both to `create_app`; with `--allow-remote-import` AND a non-loopback `--host`, prints to stderr, before binding, exactly `WARNING: remote import enabled; anyone on this network can add data to your chat database`; with the flag and a loopback host prints nothing extra.

- [ ] **Step 1: Write failing tests:** `test_serve_passes_import_options_to_create_app` (monkeypatch `create_app`/`bind_server` seams as the existing serve tests do), `test_serve_remote_import_warning_only_when_remote_and_flagged`, `test_serve_max_upload_mb_rejects_zero_and_text`.
- [ ] **Step 2: Run** `pytest tests/importer/test_cli.py -v` → FAIL.
- [ ] **Step 3: Implement** the flags and warning; document in `docs/importer/index.md` (a "Importing from the browser" section: panel usage, loopback-only default, `--allow-remote-import` trade-off, token/Origin/size limits, `.import-tmp`, one job at a time, same results as `wab-import add`), README one-liner, CHANGELOG bullet.
- [ ] **Step 4: Run** full suite + ruff + `python -m wab_import serve --help` → PASS.
- [ ] **Step 5: Commit** `feat(import): serve import flags and docs`.

### Task 4: Import panel (front end)

**Files:**
- Modify: `wab_import/web/templates/index.html`, `wab_import/web/static/app.js`, `ui.js`, `app.css`
- Test: `tests/importer/test_web_app.py` (static/CSP guards; keep the existing ones passing)

**Interfaces:**
- Consumes: `GET /api/import/status`, `POST /api/import` (multipart `files`, repeated `me`, `date_order`; header `X-Import-Token`), `GET /api/import/job`; existing `api()` helper, `loadConversations()`, banner helpers in `app.js`/`ui.js` (read them first).
- Produces: sidebar "Import" button (`<button>`, `aria-label`) opening a panel (`<section id="import-panel" hidden>`): file input (`multiple`, `accept=".zip"`) plus a drop zone (keyboard-usable, drag-over class), "My names/numbers" textarea (one per line, prefilled from `identities` when empty), date-order `<select>` (`auto|dmy|mdy|ymd`), Start button (disabled while no file selected or a job runs), result list (`OK name: N added, M skipped` / `FAILED name: message`, all via `textContent`), a Close button. Polls `/api/import/job` every 1000 ms while `state === "running"`, then calls `loadConversations()`. When `status.enabled` is false the panel shows the `reason` and Start/file inputs are disabled. Network/HTTP errors show an inline message in the panel (never a blank panel). No inline script/style; all existing CSP static tests keep passing.

- [ ] **Step 1: Write failing tests:** `test_index_has_import_panel_markup` (index contains `id="import-panel"`, a file input with `accept=".zip"`, a date-order select with the four options), `test_js_import_uses_token_header_and_no_innerhtml` (shipped JS contains `X-Import-Token`, `/api/import`, and still none of the forbidden patterns), `test_css_has_import_panel_rules`.
- [ ] **Step 2: Run** → FAIL.
- [ ] **Step 3: Implement** panel markup, behaviour and CSS (light/dark, ≤700px layout, `:focus-visible`). Keep `app.js` under ~600 lines (put panel code in `ui.js` or a new `static/import.js` referenced with `<script defer src=...>`; update the static tests' file list accordingly). Use a request token (`S.importReq`) so a late poll response never overwrites a newer state; stop polling on panel close without cancelling the server job. Do not claim visual correctness you did not observe: in the report, state exactly which interactions were verified in a real browser (a headless Chromium environment exists: venv `/tmp/uivenv`, libs `/tmp/chromelibs`, scripts in `/tmp/uitest*/`; reuse them if still present, otherwise say "not performed").
- [ ] **Step 4: Run** full suite + ruff → PASS. If Chromium is available: serve a temp DB, open the panel, upload a zip (Playwright `set_input_files`), confirm result list + conversation appears; try a non-zip and a remote-looking disabled state if feasible.
- [ ] **Step 5: Commit** `feat(import): web import panel`.
