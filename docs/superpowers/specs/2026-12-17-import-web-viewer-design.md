# Stage 2a: `wab-import serve` (web viewer for the neutral chat DB) + two pre-fixes

Status: draft for approval. Branch: `feature/import-zip-viewer`. Builds on `2026-12-17-chat-import-design.md`.

## Intent

The user needs to look at what was imported into `chats.db`, from another PC on the home LAN, without waiting for the big WhatsApp viewer to learn the neutral schema. This is a small, self-contained web UI over the neutral schema only, so it keeps working when Telegram and other platforms are added.

## Goals

- `wab-import serve [--db PATH | --archive-root PATH] [--host H] [--port P]`; defaults `127.0.0.1:8080`; `--host 0.0.0.0` for LAN. Open (no auth) by explicit user decision for the dev stage; print a one-line warning when the host is not loopback.
- Left pane: conversation list (title, platform badge, last message time and snippet, message count), filter box, sorted by last message.
- Right pane: messages of the selected conversation, WhatsApp-Web-like: bubbles (own messages right, aligned by the self contact), per-sender colour in groups, date dividers, centred system events, caption text, timestamps (stored local time as written).
- Attachments inline: images (thumbnail, click to enlarge), audio and video players, other files as download links; `omitted`/`missing` shown as a muted placeholder ("media not included in export").
- Pagination: newest page first, "load older" on scroll-up (keyset on (sent_at, id)); jump to a date.
- Search: across all conversations or the selected one, results list that jumps to the message in context.
- Media served from `<db-dir>/chats_media/` through one route that resolves `attachment.rel_path` and refuses anything outside that folder.
- Platform-neutral: no WhatsApp-specific fields; the UI keys off `platform` only for a badge.
- Same toolchain as the repo: Flask (already a dependency), no JS build step, static assets shipped as package data, pytest tests using Flask's test client.

## Non-goals

- No editing/deleting/merging contacts or conversations, no importing from the browser (CLI only), no auth/TLS, no integration into the existing `wab-viewer` (stage 2b), no Telegram (stage 3), no reactions/edits/stats/gallery.

## Anti-goals

- Serving any file outside `chats_media/`, or any path from user input without validation.
- Leaking message text into server logs.
- A viewer that hangs or loads a whole large conversation at once.

## Approaches considered

1. **New small viewer inside `wab_import` (chosen).** Fast, testable, neutral-schema only.
2. Make the existing `wab_viewer` read `chats.db` by faking its WhatsApp API shapes: full feature set but large and fragile.
3. Refactor `wab_viewer` onto a neutral data layer first: cleanest but too long before anything is visible.

## Design

- Package layout: `wab_import/web/{__init__,app,queries,static/app.js,static/app.css,templates/index.html}`; `wab_import/main.py` gets the `serve` subcommand; `pyproject` package-data includes the static/template files.
- `queries.py` holds pure SQL helpers over an open connection (`list_conversations`, `messages_page(conv_id, before=(sent_at,id)|None, limit)`, `messages_around(conv_id, message_id)`, `search(query, conv_id|None, limit)`, `first_message_on(conv_id, date)`); the Flask layer is thin JSON. A connection per request (read-only: `mode=ro` URI).
- JSON API: `GET /api/conversations`, `GET /api/conversations/<id>/messages?before=&limit=`, `GET /api/conversations/<id>/around/<message_id>`, `GET /api/conversations/<id>/date/<YYYY-MM-DD>`, `GET /api/search?q=&conversation=`, `GET /media/<attachment_id>` (looks up `rel_path` by id, never takes a path from the client).
- Search uses `LIKE` with escaped wildcards in this stage (my call; FTS can be added when the data is big enough to need it). Query length capped.
- Own messages are those whose sender is `account.self_contact_id`.
- UI is one page of vanilla JS with a responsive layout (single column on narrow screens).

## Pre-fixes (before the UI, from the final review)

1. **iOS U+200E lines keep their sender.** Store LRM-prefixed non-attachment lines as `kind=system` but keep `sender_contact_id` when the sender is not the conversation title; when the sender equals the group/conversation name, no contact is created. Add German iOS omitted markers (`Bild/Video/Audio/Sticker/GIF/Dokument weggelassen`), `Contact card omitted`, and the prefixed `… document omitted` form to the built-in markers.
2. **Dedup keys must not depend on the current identity set.** Before inserting, a message is considered a duplicate if its key under either the resolved-contact key or the raw-sender key already exists; new rows store the resolved key. Re-adding a zip after `me add` adds nothing.

Both are tested first (failing test, then fix) and documented in `docs/importer/index.md`.

## Constraints

- Python >=3.11, Flask only; no new dependencies. Read-only access to the DB from the server.
- Works on Windows/macOS/Linux like the rest of the suite.

## Left to the builder

CSS details, exact JSON field names beyond those needed above, page size (default 50), snippet length, icons.

## Testing

Flask test client over a DB built through the real importer from synthetic zips: conversation list ordering and snippets; paging (no duplicates/gaps across pages, stable with identical timestamps); around/date jump; search escaping (`%`, `_`) and scoping; media route serves a stored file, rejects ids that don't exist, and cannot be coaxed outside `chats_media/` (even with a tampered `rel_path`); non-loopback `--host` prints the warning; `serve` without a DB exits 2.
