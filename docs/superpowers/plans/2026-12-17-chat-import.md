# Chat Import (stage 1) Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Add `wab-import`, which creates a fresh neutral chat SQLite DB and imports WhatsApp "Export chat" zips into it, idempotently.

**Architecture:** A new package `wab_import` (parser, date detection, zip handling, identities, importer, CLI) writes into a neutral schema owned by `shared/chat_store.py`. Pure functions (dates, parser) are separated from I/O (zip, DB) so each is unit-testable. A platform-adapter seam is kept: `importer.py` consumes `ParsedChat`, which any future adapter (Telegram) can also produce.

**Tech Stack:** Python 3.11 stdlib only (`sqlite3`, `zipfile`, `argparse`, `hashlib`, `re`), pytest, ruff (line length 100). No new dependencies.

**Spec:** `docs/superpowers/specs/2026-12-17-chat-import-design.md`

## Global Constraints

- Python `>=3.11`; no new third-party dependencies; no network access.
- Package layout follows siblings: `wab_import/{__init__,__main__,main}.py`; `__main__.py` is the same shim as `wab_sweeper/__main__.py`.
- Register in `pyproject.toml`: script `wab-import = "wab_import.__main__:main"`, add `wab_import*` to `[tool.setuptools.packages.find].include` and to `[tool.ruff].src`.
- Add pytest marker `importer` to `pytest.ini`; tests live in `tests/importer/`, marked `@pytest.mark.importer`.
- Default DB path `<archive-root>/chats.db`, override `--db`; media dir `<db-dir>/chats_media/`. Archive root is resolved the same way the other tools do it (read how `wab_viewer/main.py` takes its archive-root argument and reuse that convention).
- Timestamps stored as ISO-8601 naive local strings (no timezone); raw header text stored per message.
- Dedup key uses timestamp truncated to the minute; attachment messages hash sender + minute + attachment kind, never filename or marker wording.
- One account per platform per DB; "me" is a set of identities; phone numbers compared digits-only.
- No real chat data in the repo; fixtures are synthetic.
- Commit message trailer: `Co-Authored-By: Claude Sonnet 5.5 <noreply@anthropic.com>`.

## Review Focus

- Midnight/noon in 12-hour time: `12:30 AM` is 00:30 and `12:30 PM` is 12:30 (Task 2).
- Chat text with CRLF line endings, a BOM, and LRM/RLM/U+202F characters must parse the same as clean text (Task 3).
- A file with no parseable headers (empty, or a random `.txt`) is refused with a clear error, never an empty "successful" import (Task 3, Task 6).
- Two different chats each containing `IMG-0001.jpg` must not overwrite each other's media; an identical file re-imported is not duplicated (Task 6).
- Identical short messages in the same minute (`ok`, `ok`) both survive, and re-importing an overlapping export neither drops nor duplicates them (Task 6).

## File Structure

- `shared/chat_store.py` — schema, `init_db`, `open_db`, versioning.
- `wab_import/dates.py` — date-order and 12h/24h detection, timestamp parsing.
- `wab_import/attachments.py` — attachment marker recognition, kind from extension.
- `wab_import/parser.py` — chat text to `ParsedChat`.
- `wab_import/zipio.py` — safe zip access, locating the chat file.
- `wab_import/identity.py` — identity normalisation and the "me" set.
- `wab_import/importer.py` — per-zip import transaction, dedup, media copy.
- `wab_import/main.py`, `__main__.py`, `__init__.py` — CLI.
- `tests/importer/` — one test module per source module plus `test_cli.py`, `conftest.py` (synthetic chat/zip builders).

---

### Task 1: Neutral schema and project wiring

**Files:**
- Create: `shared/chat_store.py`, `wab_import/__init__.py`, `tests/importer/__init__.py`, `tests/importer/test_chat_store.py`
- Modify: `pyproject.toml`, `pytest.ini`

**Interfaces:**
- Produces:
  - `SCHEMA_VERSION: int = 1`
  - `init_db(path: Path, *, force: bool = False) -> sqlite3.Connection` — creates all tables; raises `FileExistsError` if `path` exists and not `force`; with `force` replaces the file.
  - `open_db(path: Path) -> sqlite3.Connection` — `row_factory=sqlite3.Row`, `PRAGMA foreign_keys=ON`; raises `FileNotFoundError` if missing, `ValueError` if schema version is not `SCHEMA_VERSION`.
  - Tables (column sets as in spec "Schema"): `schema_version`, `platform`, `account`, `identity` (account_id, normalized, raw), `contact`, `conversation`, `conversation_member`, `message`, `attachment`, `import_run`. `message.dedup_key` is `UNIQUE` per conversation; `attachment.status` CHECK in (`ok`,`omitted`,`missing`); `message.kind` CHECK in (`text`,`system`,`attachment`).

- [ ] **Step 1: Write failing tests** in `tests/importer/test_chat_store.py`: `test_init_creates_all_tables` (set of table names equals expected), `test_init_refuses_existing_without_force` (`pytest.raises(FileExistsError)`), `test_force_recreates`, `test_open_rejects_wrong_version` (set `user_version`/`schema_version` row to 99 → `ValueError`), `test_dedup_key_unique_per_conversation` (second insert same key + conversation → `sqlite3.IntegrityError`, same key other conversation OK), `test_attachment_status_check`.
- [ ] **Step 2: Run** `pytest tests/importer/test_chat_store.py -v` → FAIL (module missing).
- [ ] **Step 3: Implement** `shared/chat_store.py` per the interface; add `importer` marker to `pytest.ini`, `wab_import*` to packages/ruff src, and the `wab-import` script entry in `pyproject.toml`.
- [ ] **Step 4: Run** the same command → PASS; run `ruff check shared wab_import tests/importer`.
- [ ] **Step 5: Commit** `feat(import): neutral chat store schema`.

---

### Task 2: Date and time detection

**Files:**
- Create: `wab_import/dates.py`, `tests/importer/test_dates.py`

**Interfaces:**
- Produces:
  - `class AmbiguousDateOrder(ValueError)`
  - `@dataclass(frozen=True) class DateFormat: order: Literal["dmy","mdy","ymd"]; hour12: bool`
  - `detect_format(pairs: list[tuple[str, str]], forced_order: str | None = None) -> DateFormat` — `pairs` are raw (date, time) strings in file order.
  - `parse_timestamp(date_str: str, time_str: str, fmt: DateFormat) -> datetime` (naive).
  - Accepts date separators `/ . -`, 1–2 digit day/month, 2- or 4-digit years (2-digit → 20xx), time `H:mm` / `H:mm:ss`, AM/PM variants (`AM`, `a.m.`, any case, preceded by space, NBSP or U+202F).

- [ ] **Step 1: Write failing tests** (parametrised) in `test_dates.py`:
  - `test_detect_dmy_by_day_over_12`: `[("13/05/2023","10:00")]` → `order=="dmy"`.
  - `test_detect_mdy_by_second_field_over_12`: `[("05/13/2023","10:00")]` → `"mdy"`.
  - `test_detect_ymd_four_digit_first`: `[("2023-05-13","10:00")]` → `"ymd"`.
  - `test_all_ambiguous_uses_chronological_order`: pairs `("01/02/23","10:00"), ("01/03/23","10:00"), ("02/03/23","10:00")` → `"dmy"` (MDY would go Jan 2 → Jan 3 → Feb 3 too, so choose a set where only one order is monotonic, e.g. `("02/01/23",…), ("03/01/23",…), ("04/01/23",…)` → `"mdy"`).
  - `test_ambiguous_raises`: single pair `("01/02/23","10:00")` → `AmbiguousDateOrder`.
  - `test_forced_order_wins`: same pair with `forced_order="mdy"` → parses Jan 2.
  - `test_hour12_detected`: times `"10:05 PM"` → `hour12 is True`; times `"22:05"` → `False`.
  - `test_midnight_and_noon`: `parse_timestamp("13/05/2023","12:30 AM",…)` → hour 0; `"12:30 PM"` → hour 12; `"12:30:15 a.m."` with narrow NBSP → `00:30:15`.
  - `test_two_digit_year_and_dot_separator`: `"13.05.23","09:07"` → `datetime(2023,5,13,9,7)`.
  - `test_invalid_calendar_date_rejects_order`: `[("31/04/2023","10:00"),("01/05/2023","10:00")]` still resolves (day>12 rules) and a pair that is impossible in an order (`30/02`) excludes that order.
- [ ] **Step 2: Run** `pytest tests/importer/test_dates.py -v` → FAIL.
- [ ] **Step 3: Implement** `dates.py`. Detection: collect per-order feasibility (an order is feasible if every pair is a valid calendar date under it); if exactly one feasible, use it; if several, keep those whose timestamps are non-decreasing in file order; if exactly one remains use it; otherwise raise `AmbiguousDateOrder` with a message naming `--date-order`. `forced_order` short-circuits. `hour12` = any time has an AM/PM marker.
- [ ] **Step 4: Run** tests → PASS.
- [ ] **Step 5: Commit** `feat(import): date order and 12/24h detection`.

---

### Task 3: Attachment markers and chat parser

**Files:**
- Create: `wab_import/attachments.py`, `wab_import/parser.py`, `tests/importer/test_attachments.py`, `tests/importer/test_parser.py`

**Interfaces:**
- Consumes: `detect_format`, `parse_timestamp`, `DateFormat` from `wab_import.dates`.
- Produces (`attachments.py`):
  - `@dataclass(frozen=True) class AttachmentRef: filename: str | None; status: Literal["ok","omitted"]`
  - `classify_body(body: str, extra_markers: Sequence[str] = ()) -> AttachmentRef | None` — recognises `NAME (file attached)`, `<attached: NAME>`, `NAME <angehängt>`/`<Anhang: NAME>`, and omitted forms (`<Media omitted>`, `<Medien ausgeschlossen>`, `<Medien weggelassen>`); `extra_markers` are literal extra "omitted" phrases.
  - `kind_for(filename: str | None) -> Literal["image","video","audio","document","sticker","other"]` by extension (`.webp` → sticker, `.opus/.m4a/.aac/.mp3/.wav/.ogg` → audio, etc.).
- Produces (`parser.py`):
  - `@dataclass class ParsedMessage: sent_at: datetime; raw_header: str; sender: str | None; text: str; attachment: AttachmentRef | None` (`sender is None` ⇒ system event)
  - `@dataclass class ParsedChat: messages: list[ParsedMessage]; date_format: DateFormat`
  - `class NoMessagesFound(ValueError)`
  - `parse_chat(text: str, *, forced_order: str | None = None, extra_markers: Sequence[str] = ()) -> ParsedChat`

- [ ] **Step 1: Write failing tests.** `test_attachments.py`: one parametrised test per marker form above (`"IMG-1.jpg (file attached)"` → `("IMG-1.jpg","ok")`, `"<Media omitted>"` → `(None,"omitted")`, `"IMG-2.jpg <angehängt>"` → ok, plain text → `None`); `test_kind_for` parametrised. `test_parser.py`:
  - `test_colon_form`, `test_dash_form`, `test_bracket_form` (`[13/05/2023, 10:00:01] Anna: hi`), each yields one message with sender `Anna`, text `hi`, correct `sent_at`.
  - `test_phone_number_sender`: `13.05.23, 09:07 - +39 333 1234567: ciao` → sender `+39 333 1234567`.
  - `test_multiline_message`: continuation lines (including a blank line) are joined with `\n` into the previous message.
  - `test_system_line_has_no_sender`: `13/05/2023, 10:00 - Messages and calls are end-to-end encrypted.` → `sender is None`.
  - `test_text_containing_colons`: body `see: this: that` preserved.
  - `test_crlf_bom_and_invisible_chars`: same chat with `\r\n`, leading `\ufeff`, `\u200e` before lines and `\u202f` before `PM` parses to identical messages as the clean version.
  - `test_us_format_with_pm`: `5/13/23, 10:05 PM - Bob: x` → `2023-05-13 22:05`.
  - `test_attachment_message`: body `IMG-1.jpg (file attached)` → `attachment.filename == "IMG-1.jpg"`, `text == ""`.
  - `test_no_headers_raises`: `"hello\nworld"` and `""` → `NoMessagesFound`.
- [ ] **Step 2: Run** `pytest tests/importer/test_attachments.py tests/importer/test_parser.py -v` → FAIL.
- [ ] **Step 3: Implement** both modules. Parser: normalise (strip BOM, remove `\u200e\u200f\u202a-\u202e`, replace `\u202f`/`\u00a0` with space, unify line endings); header regex accepts optional leading `[`, date, `,` or space, time with optional AM/PM, then `]` or ` - ` or `: ` / ` ` separator; sender is text up to the first `: ` of the remainder, absent ⇒ system. Two passes: collect raw (date,time) pairs to call `detect_format` once, then build messages.
- [ ] **Step 4: Run** tests → PASS.
- [ ] **Step 5: Commit** `feat(import): WhatsApp chat parser and attachment markers`.

---

### Task 4: Safe zip access

**Files:**
- Create: `wab_import/zipio.py`, `tests/importer/test_zipio.py`, `tests/importer/conftest.py`

**Interfaces:**
- Produces:
  - `class UnsafeZipError(ValueError)`, `class ChatFileNotFound(ValueError)`
  - `find_chat_member(zf: zipfile.ZipFile) -> str` — `_chat.txt` at root, else the single `.txt` at root; zero or several ⇒ `ChatFileNotFound`.
  - `read_chat_text(zf: zipfile.ZipFile, member: str) -> str` — UTF-8 (BOM tolerant).
  - `extract_member(zf: zipfile.ZipFile, member: str, dest_dir: Path) -> Path` — rejects absolute paths, `..`, and backslash tricks with `UnsafeZipError`; writes only inside `dest_dir`.
  - `conftest.py` fixtures: `make_zip(tmp_path) -> Callable[[dict[str, bytes|str], str], Path]` builder used by later tasks.

- [ ] **Step 1: Write failing tests:** `test_finds_underscore_chat`, `test_finds_android_named_txt`, `test_zero_or_many_txt_raises`, `test_rejects_traversal_member` (`../evil.txt`, `/abs.txt`, `a/../../b`), `test_extract_stays_inside_dest`, `test_reads_bom_utf8`.
- [ ] **Step 2: Run** `pytest tests/importer/test_zipio.py -v` → FAIL.
- [ ] **Step 3: Implement** `zipio.py` and the `make_zip` fixture.
- [ ] **Step 4: Run** → PASS.
- [ ] **Step 5: Commit** `feat(import): safe zip access`.

---

### Task 5: Identities ("me" set)

**Files:**
- Create: `wab_import/identity.py`, `tests/importer/test_identity.py`

**Interfaces:**
- Consumes: `open_db` connection from Task 1 (`account`, `identity` tables).
- Produces:
  - `normalize_identity(raw: str) -> str` — if the string has ≥7 digits and contains only digits, spaces, `+`, `-`, `(`, `)`, `.`, return digits only with a leading `00` for `+` (`+39 333 1234567` and `00393331234567` both → `00393331234567`); otherwise casefolded, whitespace-collapsed text.
  - `ensure_account(conn, platform: str = "whatsapp_export") -> int` — creates the single account if absent.
  - `add_identities(conn, account_id: int, raws: Iterable[str]) -> list[str]` (returns newly added normalised values), `remove_identity(conn, account_id: int, raw: str) -> bool`, `list_identities(conn, account_id: int) -> list[str]` (raw values), `identity_set(conn, account_id: int) -> frozenset[str]` (normalised).

- [ ] **Step 1: Write failing tests:** `test_phone_forms_equal`, `test_name_casefold_and_spaces`, `test_short_digit_strings_are_names` (e.g. `"12345"` stays text), `test_add_is_additive_and_idempotent`, `test_remove`, `test_ensure_account_is_single`.
- [ ] **Step 2: Run** `pytest tests/importer/test_identity.py -v` → FAIL.
- [ ] **Step 3: Implement** `identity.py`.
- [ ] **Step 4: Run** → PASS.
- [ ] **Step 5: Commit** `feat(import): me identity set`.

---

### Task 6: Importer

**Files:**
- Create: `wab_import/importer.py`, `tests/importer/test_importer.py`

**Interfaces:**
- Consumes: `parse_chat`, `ParsedChat`, `classify_body`/`kind_for`, `find_chat_member`/`read_chat_text`/`extract_member`, `identity_set`/`normalize_identity`, `open_db`.
- Produces:
  - `@dataclass class ZipResult: zip_path: Path; ok: bool; error: str | None; messages_added: int; messages_skipped: int; attachments_copied: int`
  - `conversation_title(zip_path: Path) -> str` — strips `WhatsApp Chat with `, `WhatsApp Chat - `, `WhatsApp Chat con `, `WhatsApp-Chat mit ` prefixes, `.zip`, trailing ` (n)`.
  - `import_zip(conn, account_id: int, zip_path: Path, media_dir: Path, *, forced_order: str | None = None, extra_markers: Sequence[str] = ()) -> ZipResult` — single transaction; any `ValueError` subclass from parse/zip steps ⇒ rollback and `ok=False` with `error` text.
  - `import_zips(conn, account_id, zip_paths, media_dir, **kw) -> list[ZipResult]` — each zip independent.
  - Behaviour: conversation matched by (account, normalised title) else created; `is_group` = more than 2 distinct senders (system lines excluded); contacts keyed by (platform, exact sender string) with the "me" identities (normalised) mapping to one self contact; dedup key = sha256 of (platform, conversation id, minute-truncated ISO time, sender, text) with per-minute occurrence counter; attachment messages hash sender + minute + `kind_for` + counter; a later export with `ok` file upgrades an existing `omitted`/`missing` attachment row (sets path, size, sha256, status); media written to `media_dir/<conversation_id>/<filename>`, if that name exists with a different sha256 use `<stem>-<sha256[:8]><ext>`, identical sha256 reuses the existing file; attachment named in chat but absent from zip ⇒ status `missing`; every run records an `import_run` row.

- [ ] **Step 1: Write failing tests** (using `make_zip`, synthetic chats):
  - `test_import_basic`: 3 messages + 1 system + 1 attachment → counts, contacts, conversation title from zip name.
  - `test_me_identities_map_to_one_self_contact`: sender `+39 333 1111111` and `Dora` both in identities ⇒ one self contact.
  - `test_reimport_same_zip_adds_nothing`: second run `messages_added == 0`.
  - `test_overlapping_export_adds_only_new`: second zip has first export's messages plus two more ⇒ added 2.
  - `test_minute_vs_second_precision_dedupes`: export A with `HH:mm`, export B same messages with `HH:mm:ss` ⇒ no duplicates.
  - `test_same_minute_identical_messages_both_kept` and re-import of an overlapping export keeps exactly 2 (Review Focus).
  - `test_omitted_upgraded_by_later_export`: first zip `<Media omitted>`, second zip has `IMG-1.jpg (file attached)` + file ⇒ one attachment row, status `ok`, file on disk.
  - `test_missing_media_recorded`.
  - `test_media_name_collision_across_chats` (Review Focus): two chats each with different `IMG-0001.jpg` content ⇒ both files exist; identical content re-import ⇒ one file.
  - `test_group_detection`.
  - `test_ambiguous_zip_fails_others_import`: `import_zips` with one ambiguous-date zip and one good ⇒ results `[False, True]`, good one persisted, bad one left no rows.
  - `test_empty_chat_refused` (Review Focus): zip with `_chat.txt` of garbage ⇒ `ok False`, error mentions no messages.
  - `test_title_prefix_variants` for `conversation_title`.
- [ ] **Step 2: Run** `pytest tests/importer/test_importer.py -v` → FAIL.
- [ ] **Step 3: Implement** `importer.py` as specified; keep dedup-key and media-placement helpers as small private functions so Telegram can reuse them.
- [ ] **Step 4: Run** → PASS.
- [ ] **Step 5: Commit** `feat(import): zip importer with idempotent dedup`.

---

### Task 7: CLI and summary

**Files:**
- Create: `wab_import/__main__.py`, `wab_import/main.py`, `tests/importer/test_cli.py`
- Modify: none beyond Task 1 wiring.

**Interfaces:**
- Consumes: everything above.
- Produces: `main(argv: Sequence[str] | None = None) -> int` and subcommands:
  - `init [--db PATH] [--force]` (with `--force`, prompts for confirmation unless `--yes`).
  - `add ZIP... [--me IDENTITY ...] [--db PATH] [--date-order dmy|mdy|ymd]` — requires at least one `--me` the first time (no stored identities) else exit 2 with a message; prints one line per zip (`OK n added, m skipped` / `FAILED reason`); exit 1 if any zip failed.
  - `me list|add IDENTITY|remove IDENTITY [--db PATH]`
  - `summary [--db PATH]` — one line per conversation: title, kind (direct/group), messages, attachments ok/omitted/missing, first–last date.
  - Default db: `<archive-root>/chats.db` using the archive-root convention found in `wab_viewer/main.py`; `--db` overrides.

- [ ] **Step 1: Write failing tests:** `test_init_then_add_then_summary` (end to end through `main([...])` with `capsys`), `test_add_requires_me_first_time`, `test_add_exit_code_on_failed_zip`, `test_me_add_list_remove`, `test_init_refuses_existing`, `test_date_order_flag_resolves_ambiguous_zip`.
- [ ] **Step 2: Run** `pytest tests/importer/test_cli.py -v` → FAIL.
- [ ] **Step 3: Implement** `main.py` (argparse, same style as `wab_sweeper/main.py`) and `__main__.py` (copy of the sweeper shim with `wab_import.main`).
- [ ] **Step 4: Run** `pytest tests/importer -v && ruff check . && ruff format --check shared wab_import tests/importer` → all pass; run the full suite `pytest` to confirm nothing else broke.
- [ ] **Step 5: Commit** `feat(import): wab-import CLI`.

---

### Task 8: Docs

**Files:**
- Create: `docs/importer/index.md`
- Modify: `README.md` (Overview list: add `wab-import`, one short section linking to docs), `CHANGELOG.md` (Unreleased entry)

- [ ] **Step 1: Write** `docs/importer/index.md`: how to export a chat from WhatsApp, `init`/`add`/`me`/`summary` examples, the date-order behaviour and `--date-order`, the identity set, idempotency, current limits (no viewer yet, zips are lossy).
- [ ] **Step 2: Update** README overview and CHANGELOG following the existing entry style in `CHANGELOG.md`.
- [ ] **Step 3: Run** `pytest` → pass; **Commit** `docs(import): wab-import usage`.
