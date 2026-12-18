"""Import WhatsApp export zips into the neutral chat DB (one transaction per zip)."""

from __future__ import annotations

import hashlib
import re
import sqlite3
import zipfile
from collections import Counter
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, replace
from pathlib import Path

from wab_import.attachments import kind_for
from wab_import.identity import identity_set, normalize_identity
from wab_import.parser import ParsedMessage, parse_chat
from wab_import.zipio import disk_safe_name, find_chat_member, read_chat_text, safe_member_path

# "WhatsApp Chat with X", "WhatsApp-Chat mit X", "WhatsApp Chat - X", ... (any case).
_TITLE_PREFIX = re.compile(
    r"^whatsapp[ -]chat(?: (?:with|mit|con|avec|met|com)| -) ", re.IGNORECASE
)
_COPY_SUFFIX = re.compile(r"\s*\(\d+\)$")
# raw_sender / dedup identity of the self contact. Contains NUL, which the parser strips
# from chat text, so no real sender can collide with it. The contact itself is found
# through account.self_contact_id.
_SELF_KEY = "\x00me"


@dataclass
class ZipResult:
    zip_path: Path
    ok: bool
    error: str | None = None
    messages_added: int = 0
    messages_skipped: int = 0
    attachments_copied: int = 0
    # Set instead of importing when none of the stored identities speaks in this chat:
    # the senders the caller can ask the user to choose from.
    needs_identity: tuple[str, ...] = ()


class IdentityNeeded(Exception):
    """No stored identity matches any speaker in the zip."""

    def __init__(self, senders: Iterable[str]) -> None:
        self.senders = tuple(sorted(senders))
        super().__init__(
            "none of your identities appears in this chat; senders: " + ", ".join(self.senders)
        )


def conversation_title(zip_path: Path) -> str:
    stem = Path(zip_path).name
    if stem.lower().endswith(".zip"):
        stem = stem[:-4]
    stem = _COPY_SUFFIX.sub("", stem).strip()
    stem = _TITLE_PREFIX.sub("", stem, count=1)
    return stem.strip() or Path(zip_path).stem


def _title_key(title: str) -> str:
    try:
        return normalize_identity(title)
    except ValueError:
        return title


def _minute(m: ParsedMessage) -> str:
    return m.sent_at.replace(second=0, microsecond=0).isoformat(timespec="minutes")


def _sender_key(sender: str | None, me: frozenset[str]) -> str:
    """The sender as used for dedup: one key for all my identities, else the raw string."""
    if sender is None:
        return ""
    return _SELF_KEY if _is_me(sender, me) else sender


def _hash_key(
    platform_id: int, conv_id: int, minute: str, sender: str, content: str, n: int
) -> str:
    raw = "\x1f".join([str(platform_id), str(conv_id), minute, sender, content, str(n)])
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def _dedup_keys(
    platform_id: int, conv_id: int, msgs: Sequence[ParsedMessage], me: frozenset[str]
) -> list[tuple[str, list[str], tuple[str, str, str, int]]]:
    """Deterministic per-message keys: (new_key, candidate_keys, slot) per message.

    new_key hashes the resolved contact key (_sender_key), so my messages labelled with a
    name in one export and a phone number in another still match. candidate_keys are the
    keys an already-stored row for this message may carry: the resolved variant and the
    raw-sender variant (independent of the identity set, so rows stored before a string
    became one of my identities still match), each at every occurrence counter up to this
    message's own, since changing the identity set merges or splits counter slots. The
    caller claims each existing row at most once per import. slot is (sender, minute,
    content, n) for new_key, so the caller can bump n if new_key is already taken.
    Each variant has its own occurrence counter per (sender, minute, content) in file
    order within the parsed zip, so identical short messages in one minute both survive.
    Limit: an export truncated mid-minute can only line up approximately with an earlier
    one (counters restart at 0), which may merge, never duplicate, repeated identical
    messages.
    Attachments hash the constant "attachment" instead of kind_for(): an omitted marker
    has no filename (kind "other"), so a per-extension kind would stop a later export
    with the real file from matching the omitted row it must upgrade.
    """
    seen_resolved: Counter[tuple[str, str, str]] = Counter()
    seen_raw: Counter[tuple[str, str, str]] = Counter()
    out = []
    for m in msgs:
        minute = _minute(m)
        content = "attachment" if m.attachment else f"text:{m.text}"
        res_sender = _sender_key(m.sender, me)
        raw_sender = m.sender or ""
        n_res = seen_resolved[(res_sender, minute, content)]
        seen_resolved[(res_sender, minute, content)] += 1
        n_raw = seen_raw[(raw_sender, minute, content)]
        seen_raw[(raw_sender, minute, content)] += 1
        new_key = _hash_key(platform_id, conv_id, minute, res_sender, content, n_res)
        cands = [
            _hash_key(platform_id, conv_id, minute, res_sender, content, i)
            for i in range(n_res + 1)
        ]
        cands += [
            _hash_key(platform_id, conv_id, minute, raw_sender, content, i)
            for i in range(n_raw + 1)
        ]
        out.append((new_key, cands, (res_sender, minute, content, n_res)))
    return out


def _place_media(conv_dir: Path, filename: str, data: bytes, sha: str) -> tuple[Path, bool]:
    """Write ``data`` under conv_dir; return (path, newly_created)."""
    target = conv_dir / filename
    if target.exists():
        if hashlib.sha256(target.read_bytes()).hexdigest() == sha:
            return target, False
        target = conv_dir / f"{target.stem}-{sha[:8]}{target.suffix}"
        if target.exists():
            return target, False
    conv_dir.mkdir(parents=True, exist_ok=True)
    target.write_bytes(data)
    return target, True


def _ensure_contact(conn, platform_id, raw_sender, display, phone) -> int:
    conn.execute(
        "INSERT OR IGNORE INTO contact(platform_id, display_name, phone, raw_sender)"
        " VALUES (?, ?, ?, ?)",
        (platform_id, display, phone, raw_sender),
    )
    return conn.execute(
        "SELECT id FROM contact WHERE platform_id = ? AND raw_sender = ?", (platform_id, raw_sender)
    ).fetchone()[0]


def _norm(sender: str) -> str:
    try:
        return normalize_identity(sender)
    except ValueError:
        return sender


def _is_me(sender: str, me: frozenset[str]) -> bool:
    return _norm(sender) in me


def _self_contact(conn, platform_id: int, account_id: int) -> int:
    row = conn.execute("SELECT self_contact_id FROM account WHERE id = ?", (account_id,)).fetchone()
    if row[0] is not None:
        return row[0]
    contact_id = _ensure_contact(conn, platform_id, _SELF_KEY, "Me", None)
    conn.execute("UPDATE account SET self_contact_id = ? WHERE id = ?", (contact_id, account_id))
    return contact_id


def _contact_for(conn, platform_id: int, account_id: int, sender: str, me: frozenset[str]) -> int:
    if _is_me(sender, me):
        return _self_contact(conn, platform_id, account_id)
    norm = _norm(sender)
    phone = norm if norm.isdigit() else None
    return _ensure_contact(conn, platform_id, sender, sender, phone)


def reattribute_me(conn: sqlite3.Connection, account_id: int) -> int:
    """Move messages of contacts that match a stored identity onto the "Me" contact.

    Fixes chats imported before an identity was added. Returns the messages moved. Existing
    dedup keys stay valid: re-importing matches rows by their raw-sender key too.
    """
    me = identity_set(conn, account_id)
    platform_id = conn.execute(
        "SELECT platform_id FROM account WHERE id = ?", (account_id,)
    ).fetchone()[0]
    old = [
        r[0]
        for r in conn.execute(
            "SELECT id, raw_sender FROM contact WHERE platform_id = ? AND raw_sender != ?",
            (platform_id, _SELF_KEY),
        ).fetchall()
        if _is_me(r[1], me)
    ]
    if not old:
        return 0
    marks = ",".join("?" * len(old))
    if conn.in_transaction:
        conn.commit()
    conn.execute("BEGIN")
    try:
        self_id = _self_contact(conn, platform_id, account_id)
        moved = conn.execute(
            f"UPDATE message SET sender_contact_id = ? WHERE sender_contact_id IN ({marks})",
            (self_id, *old),
        ).rowcount
        conn.execute(
            "INSERT OR IGNORE INTO conversation_member(conversation_id, contact_id)"
            f" SELECT conversation_id, ? FROM conversation_member WHERE contact_id IN ({marks})",
            (self_id, *old),
        )
        conn.execute(f"DELETE FROM conversation_member WHERE contact_id IN ({marks})", old)
        conn.execute(f"DELETE FROM contact WHERE id IN ({marks})", old)
        conn.commit()
    except BaseException:
        conn.rollback()
        raise
    return moved


def _attachment_file(zf, names: set[str], filename: str | None, conv_dir: Path, created: list):
    """Return (rel name, size, sha) for an ok attachment, or None if unavailable."""
    if not filename:
        return None
    try:
        member = safe_member_path(filename).as_posix()
    except ValueError:
        return None
    if member not in names:
        return None
    data = zf.read(member)
    sha = hashlib.sha256(data).hexdigest()
    # The zip lookup uses the original name; only the on-disk basename is sanitised.
    path, new = _place_media(conv_dir, disk_safe_name(member.rsplit("/", 1)[-1]), data, sha)
    if new:
        created.append(path)
    return path.name, len(data), sha


def _record_run(conn, zip_path, added, skipped, copied, error: str | None = None) -> None:
    conn.execute(
        "INSERT INTO import_run(zips, status, error, messages_added, messages_skipped,"
        " attachments_added) VALUES (?, ?, ?, ?, ?, ?)",
        (
            str(Path(zip_path).resolve()),
            "ok" if error is None else "failed",
            error,
            added,
            skipped,
            copied,
        ),
    )


def import_zip(
    conn: sqlite3.Connection,
    account_id: int,
    zip_path: Path,
    media_dir: Path,
    *,
    forced_order: str | None = None,
    extra_markers: Sequence[str] = (),
    extra_attached: Sequence[str] = (),
    require_identity: bool = False,
) -> ZipResult:
    """Import one zip. With ``require_identity``, a chat in which none of the
    stored identities speaks is not imported: the result has ``needs_identity`` set so the
    caller can ask the user, add the identity and retry (or retry with it disabled)."""
    zip_path = Path(zip_path)
    me = identity_set(conn, account_id)  # reads only; keep it outside the transaction
    if conn.in_transaction:
        conn.commit()
    created: list[Path] = []
    conn.execute("BEGIN")
    try:
        result = _import(
            conn,
            account_id,
            zip_path,
            Path(media_dir),
            me,
            forced_order,
            extra_markers,
            extra_attached,
            created,
            require_identity,
        )
        _record_run(
            conn,
            zip_path,
            result.messages_added,
            result.messages_skipped,
            result.attachments_copied,
        )
        conn.commit()
        return result
    except IdentityNeeded as exc:
        conn.rollback()
        _cleanup(created)
        return ZipResult(zip_path, False, error=str(exc), needs_identity=exc.senders)
    except BaseException as exc:
        if isinstance(exc, Exception) and not isinstance(exc, sqlite3.Error):
            # Per-zip boundary: ValueError, BadZipFile, OSError, but also zlib.error (corrupt
            # deflate), NotImplementedError (unsupported compression), RuntimeError (encrypted).
            failure = exc
        else:
            # sqlite3.Error is not a "bad zip", and non-Exception BaseExceptions must not
            # leave the BEGIN open: roll back, clean up, re-raise.
            conn.rollback()
            _cleanup(created)
            raise
    conn.rollback()
    _cleanup(created)
    error = str(failure) or type(failure).__name__
    _record_run(conn, zip_path, 0, 0, 0, error)
    conn.commit()
    return ZipResult(zip_path, False, error=error)


def _cleanup(created: Iterable[Path]) -> None:
    for p in created:
        p.unlink(missing_ok=True)


def _import(
    conn,
    account_id,
    zip_path,
    media_dir,
    me,
    forced_order,
    extra_markers,
    extra_attached,
    created,
    require_identity=True,
):
    platform_id = conn.execute(
        "SELECT platform_id FROM account WHERE id = ?", (account_id,)
    ).fetchone()[0]
    with zipfile.ZipFile(zip_path) as zf:
        text = read_chat_text(zf, find_chat_member(zf))
        parsed = parse_chat(
            text,
            forced_order=forced_order,
            extra_markers=extra_markers,
            extra_attached=extra_attached,
        )
        names = {i.filename for i in zf.infolist() if not i.is_dir()}

        title = conversation_title(zip_path)
        key = _title_key(title)
        speakers_raw = {m.sender for m in parsed.messages if m.sender and not m.is_system}
        if require_identity and speakers_raw and not any(_is_me(s, me) for s in speakers_raw):
            raise IdentityNeeded(speakers_raw)
        row = conn.execute(
            "SELECT id FROM conversation WHERE account_id = ? AND title_key = ?", (account_id, key)
        ).fetchone()
        if row:
            conv_id = row[0]
        else:
            conv_id = conn.execute(
                "INSERT INTO conversation(platform_id, account_id, title, title_key, source_zip)"
                " VALUES (?, ?, ?, ?, ?)",
                (platform_id, account_id, title, key, zip_path.name),
            ).lastrowid
        # iOS prints the chat name as the "sender" of group events: not a person.
        msgs = [
            replace(m, sender=None)
            if m.is_system and m.sender and _title_key(m.sender) == key
            else m
            for m in parsed.messages
        ]
        senders = {m.sender for m in msgs if m.sender}
        contacts: dict[str, int] = {}
        for s in senders:
            contacts[s] = _contact_for(conn, platform_id, account_id, s, me)
            conn.execute(
                "INSERT OR IGNORE INTO conversation_member VALUES (?, ?)", (conv_id, contacts[s])
            )

        times = [m.sent_at.isoformat() for m in msgs]
        speakers = {contacts[m.sender] for m in msgs if m.sender and not m.is_system}
        conn.execute(
            "UPDATE conversation SET is_group = MAX(is_group, ?),"
            " first_sent_at = MIN(COALESCE(first_sent_at, ?), ?),"
            " last_sent_at = MAX(COALESCE(last_sent_at, ?), ?) WHERE id = ?",
            (
                int(len(speakers) > 2),
                min(times),
                min(times),
                max(times),
                max(times),
                conv_id,
            ),
        )

        added = skipped = copied = 0
        conv_dir = media_dir / str(conv_id)
        keys = _dedup_keys(platform_id, conv_id, msgs, me)
        claimed: set[int] = set()
        for m, (dkey, cands, (res_sender, minute, content, n)) in zip(msgs, keys, strict=True):
            kind = "attachment" if m.attachment else ("system" if m.is_system else "text")
            marks = ",".join("?" * len(cands))
            found = next(
                (
                    r[0]
                    for r in conn.execute(
                        "SELECT id FROM message WHERE conversation_id = ?"
                        f" AND dedup_key IN ({marks}) ORDER BY id",
                        (conv_id, *cands),
                    )
                    if r[0] not in claimed
                ),
                None,
            )
            if found is not None:
                msg_id = found
                skipped += 1
            else:
                # The key may be held by an existing row claimed by another message
                # (identity set changed): bump the occurrence counter until it is free.
                while conn.execute(
                    "SELECT 1 FROM message WHERE conversation_id = ? AND dedup_key = ?",
                    (conv_id, dkey),
                ).fetchone():
                    n += 1
                    dkey = _hash_key(platform_id, conv_id, minute, res_sender, content, n)
                cur = conn.execute(
                    "INSERT INTO message(conversation_id, sender_contact_id, kind, text,"
                    " sent_at, raw_header, dedup_key, source_zip) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                    (
                        conv_id,
                        contacts.get(m.sender) if m.sender else None,
                        kind,
                        m.text,
                        m.sent_at.isoformat(),
                        m.raw_header,
                        dkey,
                        zip_path.name,
                    ),
                )
                msg_id = cur.lastrowid
                added += 1
            claimed.add(msg_id)
            if not m.attachment:
                continue
            existing = conn.execute(
                "SELECT id, status FROM attachment WHERE message_id = ?", (msg_id,)
            ).fetchone()
            if existing and existing["status"] == "ok":
                continue
            file = _attachment_file(zf, names, m.attachment.filename, conv_dir, created)
            if file is None:
                if existing:
                    continue
                status = "omitted" if m.attachment.status == "omitted" else "missing"
                conn.execute(
                    "INSERT INTO attachment(message_id, kind, status) VALUES (?, ?, ?)",
                    (msg_id, kind_for(m.attachment.filename), status),
                )
                continue
            name, size, sha = file
            rel = f"{conv_id}/{name}"
            akind = kind_for(m.attachment.filename)
            if existing:
                conn.execute(
                    "UPDATE attachment SET rel_path=?, kind=?, status='ok', size=?, sha256=?"
                    " WHERE id = ?",
                    (rel, akind, size, sha, existing["id"]),
                )
            else:
                conn.execute(
                    "INSERT INTO attachment(message_id, rel_path, kind, status, size, sha256)"
                    " VALUES (?, ?, ?, 'ok', ?, ?)",
                    (msg_id, rel, akind, size, sha),
                )
            copied += 1
    return ZipResult(zip_path, True, None, added, skipped, copied)


def import_zips(conn, account_id, zip_paths, media_dir, **kw) -> list[ZipResult]:
    return [import_zip(conn, account_id, Path(z), media_dir, **kw) for z in zip_paths]
