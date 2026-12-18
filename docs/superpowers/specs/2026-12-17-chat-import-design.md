# Chat Import (stage 1): fresh neutral DB + manual WhatsApp zip import

Status: draft for approval. Branch: `feature/import-zip-viewer`.

## Intent

The user has WhatsApp "Export chat" zips made earlier and wants one local place to read them. Later the same place should hold Telegram and other messengers, and the existing `wab-viewer` should browse all of it next to archived phone backups. The user chose a **neutral store the existing viewer learns to read** (stage 2). Stage 1 is only: create a fresh neutral database and import WhatsApp zips into it by hand.

## Goals

- New package `wab_import` with command `wab-import`, sibling of archiver/viewer/sweeper (Python 3.11, SQLite, pytest, same conventions).
- A neutral, platform-agnostic SQLite schema, created from scratch (`wab-import init`), owned by `shared/` so stage 2's viewer can read it.
- `wab-import add <zip>... --me "<name or number>"` imports one or more WhatsApp export zips.
- Re-importing the same or an overlapping export adds only new messages (idempotent).
- Attachments in the zip are copied to a media folder next to the DB and linked to their message.
- A platform-adapter interface so a Telegram adapter can be added without schema changes. Only the WhatsApp adapter is built now.
- `wab-import summary` prints per-conversation counts (messages, attachments, missing media, date range) so the result can be checked without the viewer.

## Non-goals

- No viewer changes, no UI (stage 2). No Telegram adapter (stage 3), but the interface and schema must not block it.
- No automatic merging of contacts (name vs phone number).
- No reading of WhatsApp native DBs (`msgstore.db`, `ChatStorage.sqlite`) into the new DB.
- No network access, ever.

## Anti-goals

- Silently dropping or mis-dating messages. A wrong date order is worse than a refused import.
- Silently merging two different people into one contact.
- Corrupting or double-importing when the same zip is added twice.

## Constraints

- Local-first, no telemetry, runs on Windows/macOS/Linux like the rest of the suite.
- DB location: `<archive-root>/chats.db` by default (next to `preserved_messages.db`), overridable with `--db <path>`. Media in `<db-dir>/chats_media/`.
- Zips are untrusted input: extraction must reject path traversal (`..`, absolute paths) and must not run anything from the archive.

## Approaches considered

1. **New `wab_import` package, adapter interface, schema in `shared/` (chosen).** Fits the repo layout; keeps the archiver about phone backups.
2. Extend `wab-archiver` with an `import` subcommand. Fewer entry points but muddies the archiver. Rejected.
3. Port the IMB prototype (Next.js + Postgres + Prisma). Needs a second runtime and a server DB; against the local-first design. Rejected. IMB is kept only as prior art (its Contact/Conversation/Message shape and the idea of a platform enum).

## The import

### Input format (`_chat.txt` inside the zip)

Header forms, all of which must parse:

- `<DATE>, <TIME>: <Sender>: <message>`
- `<DATE>, <TIME> - <Sender>: <message>`
- `[<DATE>, <TIME>] <Sender>: <message>` (iOS style; also the form with no comma)

Any line that does not start with a valid header continues the previous message (multi-line messages). Invisible characters (LRM/RLM, BOM, U+202F narrow no-break space, U+00A0) are normalised before matching.

The sender may be a saved name or a phone number (e.g. `+39 333 1234567`). Lines with a date/time but no sender (encryption notice, "X joined", "X changed the subject", etc.) are stored as **system events**, not dropped. iOS writes system lines with the group name (or the other person) as sender and a body starting with U+200E; such a body that is not an attachment marker is also a system event (no sender), so the LRM is only stripped after the sender has been split off.

### Date and time: must cover every case

Date: day/month/year in any order with separators `/`, `.`, `-`, optional spaces; year 2 or 4 digits (2-digit years read as 20xx); day/month 1 or 2 digits.
Time: `HH:mm` or `HH:mm:ss`, 24-hour or 12-hour with AM/PM (also `a.m.`/`p.m.`, any case, with normal or narrow no-break space before the marker).

Date order (DMY / MDY / YMD) is **detected once per file**, never per line:

1. Read all headers' first date fields. If any first field > 12 it must be the day, so DMY. If any second field > 12, MDY. A first field with 4 digits means YMD.
2. If every pair is ambiguous (all values ≤ 12), choose the order under which the message timestamps are non-decreasing in file order (exports are chronological). If exactly one order does, use it.
3. If still ambiguous (both orders fit, or neither fits), do not guess: import is refused for that zip with a clear message, and `--date-order dmy|mdy|ymd` lets the user state it. The CLI's choice applies to all zips in that run unless given per zip.
4. The same per-file detection decides 12h vs 24h (any AM/PM marker or hour > 12).

Timestamps are stored as naive local time as written (the export carries no timezone) plus an ISO-8601 string; the original raw header text is kept per message for audit.

### Attachments

- A line whose body is a filename followed by a localized "attached" marker (e.g. `IMG-001.jpg (file attached)`, `<attached: IMG-001.jpg>`, `<angehängt>`) links to that file in the zip. The marker phrases are a configurable list (English and German built in; others added by config), so unknown languages degrade to a plain text message rather than a crash.
- `<Media omitted>` (and localized equivalents) is stored as an attachment row with status `omitted` so the gap is visible.
- A marker naming a file missing from the zip is stored with status `missing`.
- Attachment kind (image/video/audio/document/sticker/other) is derived from the file extension.

### Identity

- One account per platform per DB. The account's "me" is a **set of identities** (names and/or phone numbers), like an address-book card with several numbers, because the user's number may change over time (migration). `--me` is repeatable and may be passed on any run; new values are added to the set, never replacing it. Any sender string equal to one of the identities is the single "self" contact for every conversation, so a chat that spans an old and a new number shows one "me". `wab-import me list|add|remove` manages the set. Matching is exact on the normalised string (phone numbers compared digits-only, so `+39 333 1234567` equals `00393331234567`). Removing an identity does not rewrite already-imported messages in stage 1. Conversation matching uses the normalised title with known filename prefixes (Android/iOS, localized, trailing `(1)` suffix) stripped.
- Each `add` needs `--me "<name or number>"` the first time for an account; it is stored as the "self" contact of that import account. Later imports for the same account reuse it.
- Contacts are keyed by exact sender string within a platform. No auto-merge between a name and a number. A later manual-merge command is out of scope for stage 1, but the schema keeps contacts in their own table so merging can be added.
- 1:1 vs group is inferred from distinct non-system senders in the zip (2 = direct, more = group); the conversation title comes from the zip filename (`WhatsApp Chat with X.zip` pattern stripped) and is editable later.

### Zip handling (builder-check calls)

- The chat file is `_chat.txt`; otherwise the single `.txt` at the zip root (Android names it `WhatsApp Chat with X.txt`). Zero or several candidates: that zip is refused.
- `add` processes zips one transaction each. A refused or corrupt zip (ambiguous date order, traversal, bad archive) is reported and skipped; the others still import; exit code is non-zero if any zip failed. `import_run` records per-zip outcome.

### Idempotency

Each message gets a deterministic key: hash of (platform, conversation id, timestamp **truncated to the minute**, sender, text, and an occurrence counter for identical keys within one minute). Seconds are stored but not hashed, so an `HH:mm` export and an `HH:mm:ss` export of the same message dedupe. Attachment messages hash sender + minute + a constant "attachment" marker plus an occurrence counter (not the kind of marker, the filename or the marker wording), so `<Media omitted>` in one export and `IMG-001.jpg (file attached)` in a later one are the same message; the later export upgrades an `omitted`/`missing` attachment row to `ok` and fills in the file. (Builder-check call.) Re-adding a zip, or a later export that overlaps an earlier one, inserts only unseen keys. A conversation is matched to an existing one by (platform, import account, normalised title). Attachments already copied (same content hash) are not copied twice.

## Schema (neutral, versioned)

`schema_version` table. Core tables: `platform` (e.g. whatsapp_export, telegram_export later), `account` (one per platform; `self_contact_id` points at the single self contact once an import has seen one of the identities), `contact` (platform, display name, optional phone, raw sender string), `conversation` (platform, account, title, is_group, source zip, first/last timestamp), `conversation_member`, `message` (conversation, sender contact or null, kind text|system|attachment, text, sent_at, raw header, dedup key, source zip), `attachment` (message, path relative to `chats_media/`, kind, status ok|omitted|missing, size, sha256), `import_run` (absolute zip path, status ok|failed, error, counts, time). Stage 2 needs only to read these. Reactions/edits/replies are not in WhatsApp zips; stage 3 (Telegram) will add nullable columns or tables via the versioned migration mechanism.

## Interfaces (CLI)

- `wab-import init [--db PATH]` creates the DB; refuses if it exists unless `--force` (which asks for confirmation).
- `wab-import add ZIP... --me IDENTITY [--me IDENTITY ...] [--db PATH] [--date-order dmy|mdy|ymd]`
- `wab-import me list|add IDENTITY|remove IDENTITY [--db PATH]`
- `wab-import summary [--db PATH]`

## Testing

Pytest with synthetic `_chat.txt` fixtures (no real chats committed), covering: both header forms and the bracket form; DMY/MDY/YMD detection incl. the all-ambiguous and refusal paths; 12h/24h with AM/PM variants and narrow no-break spaces; multi-line messages; system lines; phone-number senders; each attachment marker case; zip path traversal; idempotent re-import and overlapping exports; same-second duplicate messages.

## Left to the builder

Module layout inside `wab_import`, exact column types and indexes, hash function, CLI framework details (match the other tools), migration mechanism implementation, summary output layout.

## Stage roadmap (context only)

1. This doc: fresh DB + WhatsApp zip import. 2. Viewer reads the neutral DB next to native backups. 3. Telegram adapter (JSON export). 4. Other platforms.
