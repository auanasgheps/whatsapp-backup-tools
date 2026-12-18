# Import Web Viewer (stage 2a) Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Add `wab-import serve`, a small LAN-capable web UI over the neutral chat DB, after fixing two parked importer problems.

**Architecture:** Two importer pre-fixes first (they change stored dedup keys, so they must land before real imports). Then a read-only query layer (`wab_import/web/queries.py`, plain SQL over the neutral schema), a thin Flask JSON app (`wab_import/web/app.py`), a vanilla-JS single page, and a `serve` subcommand.

**Tech Stack:** Python 3.11, Flask (already a dependency), sqlite3, vanilla JS/CSS (no build step), pytest with Flask's test client.

**Spec:** `docs/superpowers/specs/2026-12-17-import-web-viewer-design.md` (builds on `docs/superpowers/specs/2026-12-17-chat-import-design.md`)

## Global Constraints

- Python `>=3.11`; Flask only, no new dependencies; no network access beyond serving.
- Server opens the DB read-only (`file:<path>?mode=ro`, `uri=True`), one connection per request.
- Default bind `127.0.0.1:8080`; any non-loopback `--host` prints a one-line warning to stderr. No auth, no TLS (explicit user decision for the dev stage).
- Media is served only by attachment id from `<db-dir>/chats_media/`; the resolved path must stay inside that folder; no path ever comes from the client.
- Message text is never written to server logs (disable Werkzeug request-line query logging for `/api/search` by not logging query strings, or silence the access log).
- Pagination keyset on `(sent_at, id)`; default page size 50, max 200.
- Search is `LIKE` with `%`, `_`, `\` escaped, query capped at 200 chars, limit max 100.
- Static assets and templates ship as package data (`wab_import.web`: `static/*`, `templates/*`).
- Tests marked `@pytest.mark.importer`; ruff line length 100; suite stays green (`/tmp/wabvenv/bin/python -m pytest`; the venv may need recreating: `python -m venv /tmp/wabvenv && /tmp/wabvenv/bin/pip install -e '.[test,lint]'`).
- Commit trailer: `Co-Authored-By: Claude Sonnet 5.5 <noreply@anthropic.com>`.

## Review Focus

- Two messages with identical `sent_at` across a page boundary: no duplicate, no gap when paging back (Task 3).
- Search text containing `%`, `_`, quotes, or emoji returns only literal matches and never errors (Task 3).
- `/media/<attachment_id>` with a nonexistent id, an attachment with `rel_path` NULL (`omitted`/`missing`), and a tampered `rel_path` such as `../../etc/passwd` all return 404, never a file outside `chats_media/` (Task 4).
- A conversation with only system events, or with 0 messages, renders without error and without an empty-bubble crash (Task 3, Task 5).
- Message text and sender names containing `<script>`/HTML render as text, never markup (Task 5).

## File Structure

- `wab_import/parser.py`, `wab_import/attachments.py`, `wab_import/importer.py` — pre-fixes (Tasks 1–2).
- `wab_import/web/__init__.py`, `queries.py`, `app.py`, `static/app.js`, `static/app.css`, `templates/index.html` — viewer.
- `wab_import/main.py` — `serve` subcommand.
- `tests/importer/test_web_queries.py`, `test_web_app.py`, extended `test_parser.py`, `test_importer.py`, `test_cli.py`; shared synthetic-DB builder in `tests/importer/conftest.py`.

---

### Task 1: iOS system lines keep their sender

**Files:**
- Modify: `wab_import/parser.py`, `wab_import/attachments.py`, `wab_import/importer.py`
- Test: `tests/importer/test_parser.py`, `tests/importer/test_attachments.py`, `tests/importer/test_importer.py`

**Interfaces:**
- Produces: `ParsedMessage` gains `is_system: bool = False`. For iOS lines whose body starts with U+200E and is not an attachment/omitted marker, the parser sets `is_system=True` and KEEPS `sender` (previously `sender=None`). Header lines with no sender still yield `sender=None, is_system=True`.
- Produces: importer stores `kind='system'` for any `is_system` message; if its sender's normalised title equals the conversation `title_key` (iOS group/1:1 name), no contact is created and `sender_contact_id` is NULL; otherwise the sender contact is kept. System messages do not count toward `is_group`.
- Produces: built-in omitted markers extended: German iOS `Bild/Video/Audio/Sticker/GIF/Dokument weggelassen`, `Contact card omitted`, and the prefixed iOS form `<anything> document omitted`.

- [ ] **Step 1: Write failing tests.**
  - `test_parser.py::test_ios_system_line_keeps_sender`: `[13/05/2023, 10:00:01] Anna: \u200eAnna changed the subject` → `sender == "Anna"`, `is_system is True`.
  - `test_ios_location_share_is_system_with_sender` (`\u200eLocation: https://maps.google.com/?q=1,2` from Anna keeps `sender == "Anna"`).
  - `test_ios_attachment_with_lrm_still_attachment` (existing behaviour; assert `is_system is False` and attachment set).
  - `test_attachments.py`: German iOS `\u200eBild weggelassen`, `Contact card omitted`, `Report.pdf • 3 pages document omitted` classify as omitted.
  - `test_importer.py::test_ios_group_name_system_line_creates_no_contact` (zip named `WhatsApp Chat - Family.zip`; line `[..] Family: \u200eAnna created group "Family"` → message kind `system`, `sender_contact_id IS NULL`, no contact named `Family`); `test_ios_system_line_with_real_author_keeps_contact`; `test_system_lines_do_not_make_a_chat_a_group`.
- [ ] **Step 2: Run** `pytest tests/importer/test_parser.py tests/importer/test_attachments.py tests/importer/test_importer.py -v` → the new tests FAIL.
- [ ] **Step 3: Implement** the parser flag, marker additions, and the importer branch described in Interfaces (compare via the existing `_title_key`).
- [ ] **Step 4: Run** the same command plus the full suite → PASS.
- [ ] **Step 5: Commit** `fix(import): keep sender on iOS system lines`.

---

### Task 2: Dedup independent of the identity set

**Files:**
- Modify: `wab_import/importer.py`
- Test: `tests/importer/test_importer.py`

**Interfaces:**
- Produces: when inserting a message, a duplicate is detected if EITHER the key computed with the resolved-contact sender key OR the key computed with the raw sender string already exists in the conversation; new rows store the resolved-key hash. Occurrence counters are computed per variant so identical same-minute messages still both survive and overlapping exports still line up.

- [ ] **Step 1: Write failing tests.**
  - `test_readd_zip_after_me_add_adds_nothing`: import B with only `--me Dora`, then add identity `+39 333 123 4567` (via `identity.add_identities`), re-import B → `messages_added == 0` and total rows unchanged.
  - `test_me_name_change_between_overlapping_exports_no_duplicates` (existing resolved-key behaviour still holds).
  - `test_identical_same_minute_messages_survive_both_variants`.
- [ ] **Step 2: Run** `pytest tests/importer/test_importer.py -v` → new test FAILS.
- [ ] **Step 3: Implement** the dual-key lookup in `importer._import` / `_dedup_keys` (return both hashes per message; insert uses the resolved one).
- [ ] **Step 4: Run** the file and the full suite → PASS.
- [ ] **Step 5: Commit** `fix(import): idempotent re-import when identities change`.

---

### Task 3: Query layer

**Files:**
- Create: `wab_import/web/__init__.py` (empty), `wab_import/web/queries.py`
- Modify: `tests/importer/conftest.py` (add `make_chat_db(tmp_path) -> tuple[Path, sqlite3.Connection]`: builds a DB through the real importer from synthetic zips with 2 conversations, a group, system events, an attachment `ok` and an `omitted`, and 120+ messages in one chat including identical timestamps)
- Test: `tests/importer/test_web_queries.py`

**Interfaces:**
- Produces (all take an open `sqlite3.Connection` with `row_factory=sqlite3.Row`, return plain dicts/lists JSON-serialisable):
  - `list_conversations(conn, q: str | None = None) -> list[dict]` — keys `id, title, platform, is_group, message_count, last_sent_at, snippet` (snippet = last non-system message text, ≤ 80 chars, attachment ⇒ `📎 <kind>`); ordered by `last_sent_at DESC`; `q` filters by title (escaped LIKE).
  - `messages_page(conn, conversation_id: int, before: tuple[str, int] | None = None, limit: int = 50) -> dict` — `{"messages": [...oldest→newest...], "has_more": bool}`; each message: `id, kind, sent_at, text, sender: {id, name, is_self} | None, attachments: [{id, kind, status, name, size}]`; keyset on `(sent_at, id)` descending then reversed.
  - `messages_around(conn, conversation_id: int, message_id: int, before: int = 25, after: int = 25) -> dict` — same shape plus `anchor_id`.
  - `first_message_on(conn, conversation_id: int, date: str) -> int | None` — id of the first message with `sent_at >= date`.
  - `search(conn, q: str, conversation_id: int | None = None, limit: int = 50) -> list[dict]` — `{message_id, conversation_id, conversation_title, sent_at, sender_name, snippet}`, newest first, literal-match only.
  - `attachment_path(conn, attachment_id: int, media_root: Path) -> Path | None` — resolves `rel_path` under `media_root`, returns `None` if missing, status ≠ `ok`, not a file, or the resolved path is not inside `media_root.resolve()`.
  - `open_readonly(db_path: Path) -> sqlite3.Connection` — `mode=ro` URI, `row_factory=sqlite3.Row`; raises `FileNotFoundError`/`ValueError` like `open_db`.

- [ ] **Step 1: Write failing tests** in `test_web_queries.py`:
  - `test_list_conversations_order_and_snippet`, `test_list_conversations_filter_escapes_wildcards`.
  - `test_paging_no_gaps_or_duplicates_with_identical_timestamps`: page through the 120-message chat in pages of 50 via `before` and assert the concatenated ids equal the full ordered id list exactly once each (Review Focus).
  - `test_messages_page_marks_self_and_attachments`; `test_system_only_conversation_pages` (Review Focus); `test_empty_conversation_pages`.
  - `test_messages_around_contains_anchor_and_neighbours`; `test_first_message_on_date`.
  - `test_search_literal_percent_underscore_quote_emoji` (Review Focus: messages containing `100%`, `a_b`, `"x"`, `🙂` are found by those exact strings and a query `%` matches only messages containing a literal `%`); `test_search_scoped_to_conversation`; `test_search_query_capped`.
  - `test_attachment_path_ok`, `test_attachment_path_tampered_rel_path_rejected` (set `rel_path = '../../x'`, also an absolute path → `None`), `test_attachment_path_omitted_is_none`.
  - `test_open_readonly_rejects_writes` (an INSERT raises `sqlite3.OperationalError`).
- [ ] **Step 2: Run** `pytest tests/importer/test_web_queries.py -v` → FAIL.
- [ ] **Step 3: Implement** `queries.py` with the signatures above; SQL fully parameterised; a single private helper `_like(q)` escapes `\ % _` and uses `ESCAPE '\'`.
- [ ] **Step 4: Run** → PASS; `ruff check wab_import tests/importer`.
- [ ] **Step 5: Commit** `feat(import): web viewer query layer`.

---

### Task 4: Flask app and media route

**Files:**
- Create: `wab_import/web/app.py`, `wab_import/web/templates/index.html` (minimal placeholder shell, finished in Task 5)
- Test: `tests/importer/test_web_app.py`

**Interfaces:**
- Consumes: everything in `wab_import.web.queries`.
- Produces: `create_app(db_path: Path) -> flask.Flask`; routes: `GET /` (index), `GET /api/conversations?q=`, `GET /api/conversations/<int:cid>/messages?before=<sent_at>|<id>&limit=`, `GET /api/conversations/<int:cid>/around/<int:mid>`, `GET /api/conversations/<int:cid>/date/<date>` (returns `{"message_id": int|null}`; invalid date ⇒ 400), `GET /api/search?q=&conversation=`, `GET /media/<int:attachment_id>` (file with `Content-Type` guessed from the file name, `Content-Disposition: inline` for image/audio/video/pdf else `attachment`, `X-Content-Type-Options: nosniff`, `Cache-Control: private, max-age=3600`). Media root = `db_path.parent / "chats_media"`. Opens a fresh read-only connection per request (`flask.g` teardown closes it). Bad parameters ⇒ 400 JSON `{"error": ...}`; unknown ids ⇒ 404 JSON. Werkzeug access log disabled for the app's server by default.

- [ ] **Step 1: Write failing tests** with `app.test_client()` over `make_chat_db`:
  - `test_conversations_json_shape`, `test_messages_before_cursor_roundtrip`, `test_messages_limit_clamped_to_200`, `test_around_and_date_endpoints`, `test_date_invalid_400`, `test_search_endpoint_and_empty_query_400`.
  - `test_media_serves_ok_attachment_with_nosniff`; `test_media_unknown_id_404`; `test_media_omitted_404`; `test_media_tampered_rel_path_404` (Review Focus); `test_html_in_message_text_is_json_not_markup` (the API returns raw text; escaping is the client's job, checked in Task 5's static test).
  - `test_index_served`.
- [ ] **Step 2: Run** `pytest tests/importer/test_web_app.py -v` → FAIL.
- [ ] **Step 3: Implement** `app.py`; cursor format for `before` is `"<sent_at>|<id>"` parsed strictly (anything else ⇒ 400).
- [ ] **Step 4: Run** → PASS.
- [ ] **Step 5: Commit** `feat(import): web viewer Flask app`.

---

### Task 5: Front end

**Files:**
- Create: `wab_import/web/static/app.js`, `wab_import/web/static/app.css`
- Modify: `wab_import/web/templates/index.html` (final markup), `tests/importer/test_web_app.py` (static checks)

**Interfaces:**
- Consumes: the JSON API from Task 4. Produces: single-page UI per the spec: left conversation list + filter box; right message pane with bubbles (self right), per-sender colour in groups, date dividers, centred system events, inline image/audio/video, file links, muted placeholder for `omitted`/`missing` ("media not included in export"), "load older" on scroll-up via `before`, date jump input, search box (all chats / this chat) with results that call `around` and highlight the anchor; narrow-screen single-column layout; all text inserted with `textContent`/DOM APIs, never `innerHTML` with data.
- Static assets served from `/static/app.js` and `/static/app.css` (Flask static folder inside the package).

- [ ] **Step 1: Write failing tests:** `test_static_assets_served` (200, correct content types); `test_js_never_assigns_data_to_innerhtml` (the shipped `app.js` contains no `innerHTML` assignment — a grep-style assertion on the file text; Review Focus); `test_index_references_assets`.
- [ ] **Step 2: Run** the new tests → FAIL.
- [ ] **Step 3: Implement** the three front-end files. Use the repo's existing look as inspiration (it ships `pico.min.css` under `wab_viewer/chat_viewer`, but do not depend on it). Keep `app.js` under ~500 lines, no frameworks.
- [ ] **Step 4: Manual check:** start `python -m wab_import serve` once Task 6 exists, or in this task via `create_app(db).run()` in a throwaway script, load the page against a DB built with `make_chat_db`-style data, and confirm in the report which UI paths you exercised (list, scroll up, search jump, date jump, image, audio, system event, HTML-looking text). If a browser is unavailable, say so explicitly in the report instead of claiming it works.
- [ ] **Step 5: Run** full suite → PASS; **Commit** `feat(import): web viewer front end`.

---

### Task 6: `serve` command, packaging, docs

**Files:**
- Modify: `wab_import/main.py`, `pyproject.toml` (package-data `"wab_import.web" = ["static/*", "templates/*"]`, packages include already covers `wab_import*`), `docs/importer/index.md`, `README.md` (one line), `CHANGELOG.md` (Unreleased)
- Test: `tests/importer/test_cli.py`

**Interfaces:**
- Produces: `wab-import serve [--db PATH | --archive-root PATH] [--host H] [--port P]`; defaults `127.0.0.1`, `8080`; missing DB ⇒ exit 2 with the `init` hint (same helpers as other subcommands); non-loopback host (anything other than `127.0.0.1`, `localhost`, `::1`) ⇒ stderr warning `WARNING: serving on <host> without authentication; anyone on this network can read your chats`; prints the URL to open (`http://<host>:<port>`; for `0.0.0.0` it prints the literal hint `http://<this-pc-ip>:<port>`). Runs `create_app(db).run(host, port, threaded=True)`; tests call a `run_server` indirection that they monkeypatch.

- [ ] **Step 1: Write failing tests:** `test_serve_missing_db_exits_2`, `test_serve_nonloopback_warns` (monkeypatch the server runner, assert stderr warning and that `create_app` got the DB path), `test_serve_loopback_no_warning`, `test_package_data_declares_web_assets` (reads `pyproject.toml`).
- [ ] **Step 2: Run** `pytest tests/importer/test_cli.py -v` → FAIL.
- [ ] **Step 3: Implement** the subcommand and package-data entry; document `serve` (LAN usage, the no-auth warning, what it shows, limits: LIKE search, no editing, stage 2b merges with `wab-viewer`), README one-liner, CHANGELOG bullet.
- [ ] **Step 4: Run** full suite and `ruff check . && ruff format --check shared wab_import tests/importer` → PASS. Also run `python -m wab_import serve --help`.
- [ ] **Step 5: Commit** `feat(import): wab-import serve`.
