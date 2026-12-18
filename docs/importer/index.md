[← Back to Main Readme](../../README.md) • [Archiver Guide](../archiver/index.md) • [Viewer Guide](../viewer/index.md) • [Sweeper Guide](../sweeper/index.md)

# WhatsApp Chat Importer (`wab-import`)

Import chats from WhatsApp's **Export chat** zips into a neutral SQLite chat database. Use it for chats you no longer have a phone backup of, or that only exist as exported files.

Stage 1 only: the database is created and filled, and `wab-import summary` lets you check the result. The Viewer cannot read it yet (see [Current Limits](#current-limits)).

## Exporting a chat from WhatsApp

In the chat: **menu → More → Export chat** (iOS: contact/group name → **Export Chat**), then choose **Include media** (or **Without media**) and save the zip. Each zip holds one chat: a `_chat.txt` (or a single root-level `.txt`) plus the attached files.

## Quick Start

```bash
# 1. Create the database (<archive-root>/chats.db)
wab-import init --archive-root /path/to/archive

# 2. Import one or more zips; tell it who "you" are
wab-import add "WhatsApp Chat - Alice.zip" "WhatsApp Chat - Family.zip" \
  --archive-root /path/to/archive --me "Dora" --me "+39 333 1234567"

# 3. Check the result
wab-import summary --archive-root /path/to/archive
```

Example `summary` output:

```text
Alice | direct | 1250 messages | attachments: 40 ok, 3 omitted, 1 missing | 2021-03-02 - 2024-11-30
Family | group | 9031 messages | attachments: 410 ok, 0 omitted, 12 missing | 2019-01-05 - 2024-12-01
```

## Database Location

Every subcommand takes `--db PATH` (the database file) or `--archive-root PATH` (uses `<archive-root>/chats.db`). One of them is required. Attachments are copied to `chats_media/` next to the database, in one subfolder per conversation (named by its numeric database id). The `attachment.rel_path` column is relative to that `chats_media/` folder (`<conversation id>/<file name>`).

## Commands

| Command | Purpose |
|---|---|
| `init [--force --yes]` | Create a new, empty database. Refuses to overwrite an existing one. `--force` re-creates it (deleting everything); it asks for confirmation, or pass `--yes` (required when not running interactively). |
| `add ZIP... --me IDENTITY ...` | Import one or more export zips. |
| `me list` / `me add IDENTITY` / `me remove IDENTITY` | Show or edit your stored identities. |
| `summary` | One line per conversation: title, direct/group, message count, attachment counts by status, date range. |
| `serve [--host H] [--port P] [--allow-remote-import] [--max-upload-mb N]` | Browse the imported chats in a web viewer (see [Web Viewer](#web-viewer-serve)). |

`add` options:

| Option | Meaning |
|---|---|
| `--me IDENTITY` | Your name or phone number. Repeatable; stored in the database. Required on the first import. |
| `--date-order {dmy,mdy,ymd}` | Force the date order instead of detecting it. |
| `--extra-marker PHRASE` | Extra "media omitted" phrase for languages not built in. Repeatable. |
| `--extra-attached TEMPLATE` | Extra "file attached" pattern containing `{name}`, e.g. `"{name} (fichier joint)"`. Repeatable. |

Chat titles are taken from the zip filename, so keep one distinct filename per chat. A leading `WhatsApp Chat with `, `WhatsApp Chat - `, `mit ` (German), `con ` (Spanish, Italian), `avec ` (French), `met ` (Dutch) or `com ` (Portuguese) prefix is removed (case-insensitive, `WhatsApp Chat` or `WhatsApp-Chat`), as is any trailing copy suffix such as ` (1)` or ` (12)`.

## Web Viewer (`serve`)

```bash
wab-import serve --archive-root ./archive            # http://127.0.0.1:8080
wab-import serve --db ./chats.db --port 9000
wab-import serve --archive-root ./archive --host 0.0.0.0   # reachable from your LAN
```

Open the printed URL in a browser. The viewer lists your conversations, shows a conversation's messages with its images, video, audio and files (from `chats_media/`), pages through long chats in both directions, and searches message text (all chats or the open one). Browsing opens the database read-only; the only write path is the optional [import panel](#importing-from-the-browser).

By default it listens on `127.0.0.1` (this PC only), port `8080` (`--port` accepts 1-65535). To read your chats from a phone or another PC on the same network, use `--host 0.0.0.0` and open `http://<this-pc-ip>:<port>` from that device. **There is no authentication:** for any host other than `127.0.0.1`, `localhost` or `::1` the command prints `WARNING: serving on <host> without authentication; anyone on this network can read your chats` to stderr. Only do this on a network you trust. Stop it with Ctrl+C.

Security notes: media is served only by database id (never by a path from the URL), pages carry a strict Content-Security-Policy, and all read endpoints are read-only (imports are separate, see below). A missing or invalid database exits with code 2 and a hint to run `init`; a port already in use exits with code 1. The server also checks the `Host` header (protection against DNS rebinding): only IP addresses, `localhost`, the `--host` name and this machine's hostname (`<name>`, `<name>.local`, FQDN) are accepted; any other `Host` gets `400 invalid host`. Verified with a real server: `curl -H 'Host: attacker.example' http://127.0.0.1:PORT/api/conversations` returns 400, a normal request returns 200.

### Importing from the browser

The **Import** button in the sidebar opens a panel where you pick (or drop) one or more WhatsApp export `.zip` files, list your own names/numbers (prefilled from the stored identities), optionally choose a date order (`auto`, `dmy`, `mdy`, `ymd`) and press **Start**. It uses the same importer as `wab-import add`, so the results are the same: per zip `OK name: N added, M skipped` or `FAILED name: reason`, and re-uploading a zip adds nothing. The conversation list refreshes when the job finishes.

- **This machine only by default.** Uploads are accepted only from a loopback peer (`127.0.0.1`, `::1`). Other machines see the panel disabled and never receive the import token. `--allow-remote-import` lifts that; with a non-loopback `--host` it prints `WARNING: remote import enabled; anyone on this network can add data to your chat database`. There is still no authentication, so only use it on a network you trust.
- **CSRF protection.** Every upload needs the per-process `X-Import-Token` header, and a present `Origin` header must match the server's own origin; otherwise `403` and nothing is written.
- **Limits.** `--max-upload-mb N` (default 512) caps each upload (`413` beyond it); only `.zip` names are accepted. One import job runs at a time (a second upload gets `409`).
- **Temp files.** Uploads are stored under `.import-tmp/` next to the database, deleted after each zip is processed (also on failure), and any leftovers are removed at the next start.

Limits:

- **Search is a plain `LIKE`**: case-insensitive for ASCII only, so searching non-ASCII text (for example accented or Cyrillic letters) is case-sensitive.
- **Search is an unindexed `LIKE` scan**, so it can be slow on huge databases, and it is not rate-limited.
- **No editing, deleting or renaming** of chats or messages (the import panel only adds).
- It is a separate viewer for now; stage 2b merges the imported chats into `wab-viewer`.

## Date Order and Clock Format

Exports do not say whether `03/04/21` is 3 April or 4 March, nor whether the clock is 12 or 24 hour. The importer works it out from the whole file:

- **Date order** (day-first, month-first, year-first): every order that makes all dates valid is a candidate (a `25/03/21` rules out month-first). If several remain, the one that keeps the timestamps in chronological order wins.
- **12h/24h**: 12-hour time is used when AM/PM markers are present (`12:30 AM` is 00:30, `12:30 PM` is 12:30).

If the dates are genuinely ambiguous (for example all days are 12 or less and both readings are chronological), that zip is **refused** rather than guessed. Re-run with `--date-order`:

```bash
wab-import add "WhatsApp Chat - Alice.zip" --archive-root ./archive --date-order dmy
```

A refused or unreadable zip does not stop the others in the same command.

## Your Identity ("me")

The messages you sent are recognised by your name or number as it appears in the export. "Me" is a **set** of identities, because the same person may appear as a name in one chat and a phone number in another.

```bash
wab-import me add "Dora" --archive-root ./archive
wab-import me add "+39 333 1234567" --archive-root ./archive
wab-import me list --archive-root ./archive
wab-import me remove "Dora" --archive-root ./archive
```

- Phone numbers are compared **digits only**, so `+39 333 123 4567` and `0039-333-1234567` match. A `+` is treated as `00`.
- Names are compared case-insensitively and Unicode-normalised, ignoring extra whitespace.
- `--me` on `add` is additive; later imports reuse the stored set. If no identity is stored, `add` fails with a usage error.
- `me add` also **re-attributes** chats imported earlier: messages whose sender matches the new identity move to your "Me" contact, and the now-unused contact is removed. Re-importing the same zips still adds nothing.

### When no identity matches a chat

If none of your stored identities speaks in a zip (for example you used a different display name in that chat), the zip is **not imported** until you say who you are:

- **CLI** (interactive terminal): `add` lists the senders and asks which one is you. Pick a number to store that sender as an identity (earlier chats are re-attributed too), `n` if you are not in the chat (imports it with no "Me"), or `s`/Enter to skip the zip.
- **Without a terminal** (scripts, CI): the zip fails with `none of your identities appears in this chat; senders: ...`, nothing is written for it and other zips still import. Re-run with `--me NAME`.
- **Web import panel**: the job pauses and shows the senders as buttons, plus *I'm not in this chat* and *Skip this file*. If nobody answers within 10 minutes the zip is skipped.

## Idempotency and Overlapping Exports

Importing is safe to repeat. Each message gets a deterministic key built from the conversation, the sender, the timestamp **truncated to the minute**, the text, and a counter for identical messages within the same minute (so two identical messages in one minute are both kept). The sender is the resolved contact: all of your identities count as the same sender, so a message labelled `Dora` in one export and `+39 333 1234567` in a later one is not stored twice. Matching also works the other way round: a message first imported before you added a number to your identities (stored under its raw sender string) is still recognised after you add it, so re-importing the same zip adds nothing.

- Messages imported before `me add` are moved to your "Me" contact by `me add` itself (see above); re-importing does not duplicate them.
- Re-adding the same zip adds nothing.
- A later export that overlaps an earlier one adds only the new messages.
- An `HH:mm` export and an `HH:mm:ss` export of the same chat dedupe against each other.
- A zip is matched to an existing conversation by its normalised title, so the zip filename must stay stable between exports.

Each zip is imported in its own transaction. If a zip fails, its messages, conversation and copied media are rolled back; a `failed` row with the error text is still written to `import_run` (successful zips get an `ok` row; both store the zip's absolute path), and identities passed with `--me` stay stored.

## Attachments

Each attachment line becomes an attachment row with a status:

| Status | Meaning |
|---|---|
| `ok` | The file is in the zip and was copied to `chats_media/`. |
| `omitted` | The export was made without media (`<Media omitted>` or a translation). No file. |
| `missing` | The text names a file that is not in the zip. |

Attachment messages dedupe on sender, minute, a constant "attachment" marker and the same-minute occurrence counter, so a `<Media omitted>` message and the later real-file message from a fuller export are **the same message**: the row is upgraded to `ok` and the file is filled in. Re-export with media and re-import to recover the files.

File name collisions are handled safely: two chats that both contain `IMG-0001.jpg` live in separate conversation folders, and inside one conversation a different file with an already-used name is stored as `name-<sha8>.ext`. An identical file (same SHA-256) is never copied twice. Characters that Windows does not allow in file names (`: ? * " < > |`) are replaced with `_` in the stored name, reserved device names (`CON`, `NUL`, `COM1`, ...) get a `_` prefix, and trailing dots and spaces are dropped; `rel_path` holds the stored name.

Text on the lines after an attachment marker (a caption) is kept as the attachment message's text. iOS document lines with a description before the marker (`Report.pdf • 3 pages <attached: 00000010-Report.pdf>`) use the file name from the marker.

Built-in markers cover English (Android and iOS, including iOS `image omitted`-style lines) and German. For other languages pass `--extra-marker` and `--extra-attached`:

```bash
wab-import add "Chat.zip" --archive-root ./archive \
  --extra-marker "<Media non incluso>" \
  --extra-attached "{name} (file allegato)"
```

An `--extra-attached` template without `{name}`, or with nothing but `{name}`, is a usage error.

## Zip Safety

Only files named in the chat are ever read from the zip. An attachment name with an absolute path, `..` traversal or a NUL byte is never read or written; its attachment is recorded as `missing`. A zip with no recognisable chat file (no `_chat.txt` and not exactly one root-level `.txt`), or a chat file without parseable message headers, is refused with a clear error and never produces an empty "successful" import.

## Exit Codes

| Code | Meaning |
|---|---|
| `0` | Success. |
| `1` | At least one zip failed (ambiguous date order, corrupt or unsafe zip, no chat file, file not found), or `me remove` found no such identity, or `init --force` was declined. Other zips in the same run still import. |
| `2` | Usage error (no `--db`/`--archive-root`, database missing or already exists, no identity stored, empty or invalid identity, bad template). |

## Current Limits

- **No `wab-viewer` integration yet.** Imported chats can be browsed with `wab-import serve`, `wab-import summary` or any SQLite tool; merging them into `wab-viewer` is stage 2b. Telegram import comes later.
- **Zips are lossy.** Exports contain no reactions, edits, replies, read receipts or deleted-message information.
- **System lines containing `: `** (for example a changed group subject that includes a colon) may be misread as a message with a sender on Android. iOS writes system lines with a leading invisible U+200E mark and the group name (or the other person) as sender; those are stored as system events and keep their sender, except when the sender equals the chat title (the group name), in which case no contact is created and the sender is left empty. System events never make a chat count as a group. iOS also marks a few ordinary events this way (for example "This message was deleted"), which are therefore stored as system events too.
- **A message line that starts like a header** (`16/03/2023, 18:00 - ...` inside a multi-line message) still starts a new message. Lines like `16/03/2023 18:00 at the station` (no `, ` or no ` - `/`: ` after the time) are kept as part of the previous message.
- **No decompressed-size cap** on zip members: only import zips you trust.
- A very long export truncated mid-minute can only line up approximately with an earlier one; at worst identical repeated messages are merged, never duplicated.
