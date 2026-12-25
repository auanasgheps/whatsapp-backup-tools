import logging
import os
import shutil
import sqlite3

from shared import hashing
from shared.db import (
    EXPORT_ZIP_PREFIX as _EXPORT_ZIP_PREFIX,
)
from shared.db import (
    build_contact_folder_name as _build_contact_folder_name,
)
from shared.db import (
    escape_like as _escape_like,
)
from shared.db import (
    format_phone as _format_phone,
)
from shared.db import (
    sanitize_filename as _sanitize_filename,
)

# ---------------------------------------------------------------------------
# Open / schema
# ---------------------------------------------------------------------------


def open_archive_db(output_root: str) -> sqlite3.Connection:
    db_path = os.path.join(output_root, ".wa_media_archiver.db")
    conn = sqlite3.connect(db_path)
    conn.execute("PRAGMA auto_vacuum = INCREMENTAL")
    conn.execute("PRAGMA journal_mode = WAL")
    conn.execute("PRAGMA foreign_keys = ON")
    conn.executescript("""
        CREATE TABLE IF NOT EXISTS contacts (
            number          TEXT PRIMARY KEY,
            folder          TEXT NOT NULL,
            display_name    TEXT NOT NULL DEFAULT '',
            is_user_locked  INTEGER NOT NULL DEFAULT 0,
            updated_at      INTEGER
        );
        CREATE TABLE IF NOT EXISTS groups (
            chat_row_id  TEXT PRIMARY KEY,
            folder       TEXT NOT NULL,
            subject      TEXT NOT NULL DEFAULT ''
        );
        CREATE TABLE IF NOT EXISTS files (
            original_path  TEXT PRIMARY KEY,
            md5            BLOB NOT NULL,
            size           INTEGER
        );
        CREATE TABLE IF NOT EXISTS archive_copies (
            original_path  TEXT NOT NULL REFERENCES files(original_path),
            archive_path   TEXT NOT NULL,
            is_hardlink    INTEGER NOT NULL DEFAULT 0,
            timestamp_ms   INTEGER,
            exif_stamped   INTEGER NOT NULL DEFAULT 0,
            PRIMARY KEY (original_path, archive_path)
        );
        CREATE INDEX IF NOT EXISTS idx_archive_copies_path ON archive_copies(archive_path);
        CREATE INDEX IF NOT EXISTS idx_files_md5 ON files(md5);
        CREATE TABLE IF NOT EXISTS recent_messages (
            chat_id        TEXT NOT NULL,
            chat_type      TEXT NOT NULL,
            msg_id         INTEGER NOT NULL,
            timestamp_ms   INTEGER NOT NULL,
            sender         TEXT NOT NULL,
            from_me        INTEGER NOT NULL,
            archive_path   TEXT,
            media_type     TEXT NOT NULL DEFAULT 'text',
            media_name     TEXT,
            text_body      TEXT NOT NULL,
            quoted_text    TEXT,
            quoted_sender  TEXT,
            quoted_ts      INTEGER,
            reactions      TEXT,
            is_edited      INTEGER NOT NULL DEFAULT 0,
            edited_ts      INTEGER,
            is_view_once   INTEGER NOT NULL DEFAULT 0,
            PRIMARY KEY (chat_id, chat_type, msg_id)
        );
        CREATE INDEX IF NOT EXISTS idx_recent_chat_ts
            ON recent_messages(chat_id, chat_type, timestamp_ms DESC);
        CREATE TABLE IF NOT EXISTS adb_pull_state (
            remote_path    TEXT    NOT NULL,
            device_serial  TEXT    NOT NULL,
            status         TEXT    NOT NULL,
            pulled_at      TEXT,
            PRIMARY KEY (remote_path, device_serial)
        );
        CREATE TABLE IF NOT EXISTS reactions_cache (
            chat_id    TEXT NOT NULL,
            msg_id     INTEGER NOT NULL,
            reactions  TEXT NOT NULL,
            PRIMARY KEY (chat_id, msg_id)
        );
        CREATE TABLE IF NOT EXISTS archiver_meta (
            key    TEXT PRIMARY KEY,
            value  TEXT NOT NULL
        );
    """)
    # Migrate existing DBs: add size column if absent (safe no-op on new DBs)
    existing = {r[1] for r in conn.execute("PRAGMA table_info(files)")}
    if "size" not in existing:
        conn.execute("ALTER TABLE files ADD COLUMN size INTEGER")
    existing_copies = {r[1] for r in conn.execute("PRAGMA table_info(archive_copies)")}
    if "is_hardlink" not in existing_copies:
        conn.execute("ALTER TABLE archive_copies ADD COLUMN is_hardlink INTEGER NOT NULL DEFAULT 0")
    if "timestamp_ms" not in existing_copies:
        conn.execute("ALTER TABLE archive_copies ADD COLUMN timestamp_ms INTEGER")
    if "exif_stamped" not in existing_copies:
        conn.execute(
            "ALTER TABLE archive_copies ADD COLUMN exif_stamped INTEGER NOT NULL DEFAULT 0"
        )
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_archive_copies_stamped ON archive_copies(exif_stamped, is_hardlink)"
    )
    existing_recent = {r[1] for r in conn.execute("PRAGMA table_info(recent_messages)")}
    if "is_edited" not in existing_recent:
        conn.execute("ALTER TABLE recent_messages ADD COLUMN is_edited INTEGER NOT NULL DEFAULT 0")
    if "edited_ts" not in existing_recent:
        conn.execute("ALTER TABLE recent_messages ADD COLUMN edited_ts INTEGER")
    if "is_view_once" not in existing_recent:
        conn.execute(
            "ALTER TABLE recent_messages ADD COLUMN is_view_once INTEGER NOT NULL DEFAULT 0"
        )
    existing_contacts = {r[1] for r in conn.execute("PRAGMA table_info(contacts)")}
    if existing_contacts:
        if "is_user_locked" not in existing_contacts:
            conn.execute(
                "ALTER TABLE contacts ADD COLUMN is_user_locked INTEGER NOT NULL DEFAULT 0"
            )
        if "updated_at" not in existing_contacts:
            conn.execute("ALTER TABLE contacts ADD COLUMN updated_at INTEGER")
    if conn.execute("PRAGMA user_version").fetchone()[0] < 5:
        conn.execute("PRAGMA user_version = 5")
    conn.commit()
    return conn


def check_db_health(conn: sqlite3.Connection, logger: logging.Logger):
    results = conn.execute("PRAGMA quick_check").fetchall()
    if results != [("ok",)]:
        for row in results:
            logger.error(f"Database integrity issue: {row[0]}")
        raise SystemExit(1)

    issues = conn.execute("PRAGMA foreign_key_check").fetchall()
    if issues:
        for table, rowid, parent, fkid in issues:
            logger.error(
                f"Foreign key violation in '{table}': rowid={rowid}, "
                f"references '{parent}' (fk #{fkid})"
            )
        raise SystemExit(1)

    logger.debug("Database health check passed.")


# ---------------------------------------------------------------------------
# Contacts persistence
# ---------------------------------------------------------------------------


def load_contacts_from_db(conn: sqlite3.Connection) -> dict:
    return {
        row[0]: (row[1], row[2])
        for row in conn.execute("SELECT number, folder, display_name FROM contacts")
    }


def load_locked_contacts(conn: sqlite3.Connection) -> set[str]:
    """Return canonical contact numbers locked by user edits in Contact Management."""
    cols = {r[1] for r in conn.execute("PRAGMA table_info(contacts)")}
    if "is_user_locked" not in cols:
        return set()
    return {
        str(row[0]) for row in conn.execute("SELECT number FROM contacts WHERE is_user_locked = 1")
    }


def save_contacts_to_db(conn: sqlite3.Connection, index: dict):
    conn.executemany(
        """
        INSERT INTO contacts (number, folder, display_name)
        VALUES (?, ?, ?)
        ON CONFLICT(number) DO UPDATE SET
            folder = excluded.folder,
            display_name = excluded.display_name
        WHERE COALESCE(contacts.is_user_locked, 0) = 0
        """,
        ((number, folder, display_name) for number, (folder, display_name) in index.items()),
    )


# ---------------------------------------------------------------------------
# Groups persistence
# ---------------------------------------------------------------------------


def load_groups_from_db(conn: sqlite3.Connection) -> dict:
    return {
        row[0]: {"folder": row[1], "subject": row[2]}
        for row in conn.execute("SELECT chat_row_id, folder, subject FROM groups")
    }


def save_groups_to_db(conn: sqlite3.Connection, index: dict):
    conn.executemany(
        "INSERT OR REPLACE INTO groups (chat_row_id, folder, subject) VALUES (?, ?, ?)",
        ((key, val["folder"], val["subject"]) for key, val in index.items()),
    )


# ---------------------------------------------------------------------------
# File archive tracking
# ---------------------------------------------------------------------------


def record_file_archived(
    cursor: sqlite3.Cursor,
    original_path: str,
    md5: bytes,
    archive_path: str,
    size: int,
    is_hardlink: int,
    timestamp_ms: int | None,
):
    cursor.execute(
        "INSERT INTO files (original_path, md5, size) VALUES (?, ?, ?) "
        "ON CONFLICT(original_path) DO UPDATE SET md5 = excluded.md5, size = excluded.size",
        (original_path, md5, size),
    )
    cursor.execute(
        "INSERT INTO archive_copies (original_path, archive_path, is_hardlink, timestamp_ms) VALUES (?, ?, ?, ?) "
        "ON CONFLICT(original_path, archive_path) DO UPDATE SET "
        "is_hardlink = MAX(archive_copies.is_hardlink, excluded.is_hardlink), "
        "timestamp_ms = COALESCE(excluded.timestamp_ms, archive_copies.timestamp_ms)",
        (original_path, archive_path, is_hardlink, timestamp_ms),
    )


def mark_metadata_stamped(
    cursor: sqlite3.Cursor,
    archive_path: str,
    status: int,
) -> None:
    """Update metadata stamped status for an archived copy."""
    cursor.execute(
        "UPDATE archive_copies SET exif_stamped = ? WHERE archive_path = ?",
        (status, archive_path),
    )


def get_pending_metadata_copies(
    conn: sqlite3.Connection,
) -> list[tuple[str, int]]:
    """Return (archive_path, timestamp_ms) for files requiring metadata injection."""
    return conn.execute(
        "SELECT archive_path, timestamp_ms FROM archive_copies "
        "WHERE exif_stamped = 0 AND is_hardlink = 0 "
        "AND timestamp_ms IS NOT NULL AND timestamp_ms > 0 "
        "ORDER BY rowid ASC"
    ).fetchall()


def get_all_metadata_copies(
    conn: sqlite3.Connection,
) -> list[tuple[str, int]]:
    """Return (archive_path, timestamp_ms) for all non-hardlinked files with valid timestamps."""
    return conn.execute(
        "SELECT archive_path, timestamp_ms FROM archive_copies "
        "WHERE is_hardlink = 0 AND timestamp_ms IS NOT NULL AND timestamp_ms > 0 "
        "ORDER BY rowid ASC"
    ).fetchall()


def get_pending_metadata_copies_with_origin(
    conn: sqlite3.Connection,
) -> list[tuple[str, int, str]]:
    """Return (archive_path, timestamp_ms, original_path) for files requiring metadata injection."""
    return conn.execute(
        "SELECT archive_path, timestamp_ms, original_path FROM archive_copies "
        "WHERE exif_stamped = 0 AND is_hardlink = 0 "
        "AND timestamp_ms IS NOT NULL AND timestamp_ms > 0 "
        "ORDER BY rowid ASC"
    ).fetchall()


def get_all_metadata_copies_with_origin(
    conn: sqlite3.Connection,
) -> list[tuple[str, int, str]]:
    """Return (archive_path, timestamp_ms, original_path) for all non-hardlinked files with valid timestamps."""
    return conn.execute(
        "SELECT archive_path, timestamp_ms, original_path FROM archive_copies "
        "WHERE is_hardlink = 0 AND timestamp_ms IS NOT NULL AND timestamp_ms > 0 "
        "ORDER BY rowid ASC"
    ).fetchall()


_OPUS_BACKFILL_KEY = "opus_metadata_backfill_done"


def is_opus_backfill_done(conn: sqlite3.Connection) -> bool:
    """Return True when legacy .opus/.ogg voice notes have already been queued for backfill."""
    row = conn.execute(
        "SELECT value FROM archiver_meta WHERE key = ?",
        (_OPUS_BACKFILL_KEY,),
    ).fetchone()
    return row is not None and row[0] == "1"


def mark_opus_backfill_done(cursor: sqlite3.Cursor) -> None:
    """Record that legacy .opus/.ogg voice notes have been evaluated by update-metadata."""
    cursor.execute(
        "INSERT INTO archiver_meta (key, value) VALUES (?, '1') "
        "ON CONFLICT(key) DO UPDATE SET value = '1'",
        (_OPUS_BACKFILL_KEY,),
    )


def get_legacy_opus_metadata_copies_with_origin(
    conn: sqlite3.Connection,
) -> list[tuple[str, int, str]]:
    """
    Return (archive_path, timestamp_ms, original_path) for previously skipped
    (exif_stamped = 2) .opus/.ogg voice notes, excluding Android shared audio.
    """
    return conn.execute(
        "SELECT archive_path, timestamp_ms, original_path FROM archive_copies "
        "WHERE exif_stamped = 2 AND is_hardlink = 0 "
        "AND timestamp_ms IS NOT NULL AND timestamp_ms > 0 "
        "AND (LOWER(archive_path) LIKE '%.opus' OR LOWER(archive_path) LIKE '%.ogg') "
        "AND LOWER(REPLACE(LTRIM(original_path, '/\\'), '\\', '/')) NOT LIKE 'media/whatsapp audio/%' "
        "AND LOWER(REPLACE(LTRIM(original_path, '/\\'), '\\', '/')) NOT LIKE 'media/whatsapp business audio/%' "
        "ORDER BY rowid ASC"
    ).fetchall()


_TIER1_BACKFILL_KEY = "tier1_metadata_backfill_done"


def is_tier1_backfill_done(conn: sqlite3.Connection) -> bool:
    """Return True when legacy .png/.mp3/.m4v files have already been queued for backfill."""
    row = conn.execute(
        "SELECT value FROM archiver_meta WHERE key = ?",
        (_TIER1_BACKFILL_KEY,),
    ).fetchone()
    return row is not None and row[0] == "1"


def mark_tier1_backfill_done(cursor: sqlite3.Cursor) -> None:
    """Record that legacy .png/.mp3/.m4v files have been evaluated by update-metadata."""
    cursor.execute(
        "INSERT INTO archiver_meta (key, value) VALUES (?, '1') "
        "ON CONFLICT(key) DO UPDATE SET value = '1'",
        (_TIER1_BACKFILL_KEY,),
    )


def get_legacy_tier1_metadata_copies_with_origin(
    conn: sqlite3.Connection,
) -> list[tuple[str, int, str]]:
    """
    Return (archive_path, timestamp_ms, original_path) for previously skipped
    (exif_stamped = 2) .png, .m4v, and non-shared .mp3 files.
    """
    return conn.execute(
        "SELECT archive_path, timestamp_ms, original_path FROM archive_copies "
        "WHERE exif_stamped = 2 AND is_hardlink = 0 "
        "AND timestamp_ms IS NOT NULL AND timestamp_ms > 0 "
        "AND ("
        "LOWER(archive_path) LIKE '%.png' "
        "OR LOWER(archive_path) LIKE '%.m4v' "
        "OR ("
        "LOWER(archive_path) LIKE '%.mp3' "
        "AND LOWER(REPLACE(LTRIM(original_path, '/\\'), '\\', '/')) NOT LIKE 'media/whatsapp audio/%' "
        "AND LOWER(REPLACE(LTRIM(original_path, '/\\'), '\\', '/')) NOT LIKE 'media/whatsapp business audio/%'"
        ")"
        ") "
        "ORDER BY rowid ASC"
    ).fetchall()


def load_canonical_copies(conn: sqlite3.Connection, output_root: str) -> dict[bytes, str]:
    """
    Load a mapping of {md5_bytes: canonical_abs_path} from the archive database
    for files that exist on disk.
    """
    canonical_map = {}
    rows = conn.execute(
        "SELECT f.md5, ac.archive_path FROM files f "
        "JOIN archive_copies ac ON ac.original_path = f.original_path "
        "WHERE f.md5 IS NOT NULL AND length(f.md5) > 0 "
        "AND ac.archive_path NOT LIKE '%.thumbnails/%' "
        "ORDER BY ac.rowid ASC"
    ).fetchall()
    for md5_bytes, rel_path in rows:
        if md5_bytes not in canonical_map:
            abs_path = os.path.join(output_root, *rel_path.split("/"))
            if os.path.isfile(abs_path):
                canonical_map[md5_bytes] = abs_path
    return canonical_map


def load_archived_file_set(conn: sqlite3.Connection) -> set[tuple[str, str, bytes]]:
    """
    Load an in-memory set of (original_path, archive_path, md5) for fast O(1)
    collision avoidance during incremental runs.
    """
    rows = conn.execute(
        "SELECT ac.original_path, ac.archive_path, f.md5 "
        "FROM archive_copies ac "
        "JOIN files f ON f.original_path = ac.original_path "
        "WHERE f.md5 IS NOT NULL AND length(f.md5) > 0"
    ).fetchall()
    return set(rows)


# ---------------------------------------------------------------------------
# Folder name sync and resolution
# ---------------------------------------------------------------------------


def _unique_group_name(desired: str, existing: set) -> str:
    if desired not in existing:
        return desired
    counter = 2
    while True:
        candidate = f"{desired} ({counter})"
        if candidate not in existing:
            return candidate
        counter += 1


def sync_group_names(
    group_subjects: dict,
    output_root: str,
    group_index: dict,
    logger: logging.Logger,
    conn: sqlite3.Connection | None = None,
    dry_run: bool = False,
) -> dict:
    groups_root = os.path.join(output_root, "Groups")
    updated = dict(group_index)

    for key, current_subject in group_subjects.items():
        if key not in updated:
            continue

        entry = updated[key]
        old_folder = entry["folder"]
        old_subject = entry.get("subject", "")

        if current_subject == old_subject:
            continue
        if not current_subject and old_subject:
            continue

        desired = (
            _sanitize_filename(current_subject) if current_subject else f"Unknown Group ({key})"
        )
        existing = {v["folder"] for k2, v in updated.items() if k2 != key}
        new_folder = _unique_group_name(desired, existing)

        old_path = os.path.join(groups_root, old_folder)
        new_path = os.path.join(groups_root, new_folder)

        if os.path.exists(old_path):
            if os.path.exists(new_path):
                logger.warning(
                    f"RENAME skipped — target already exists: {old_folder} -> {new_folder}"
                )
            else:
                if dry_run:
                    logger.info(
                        f"[DRY RUN] Would rename group folder: {old_folder} -> {new_folder}"
                    )
                    continue
                else:
                    os.rename(old_path, new_path)
                    logger.info(f"RENAMED group folder: {old_folder} -> {new_folder}")
                    if conn is not None:
                        _rename_archive_copy_prefix(
                            conn, f"Groups/{old_folder}/", f"Groups/{new_folder}/"
                        )
        else:
            logger.debug(
                f"Group folder name changed but no folder on disk yet: {old_folder} -> {new_folder}"
            )
            if not dry_run and conn is not None and os.path.exists(new_path):
                _rename_archive_copy_prefix(conn, f"Groups/{old_folder}/", f"Groups/{new_folder}/")

        updated[key] = {"folder": new_folder, "subject": current_subject}

    return updated


def resolve_group_folder(chat_row_id: int, chat_subject: str | None, group_index: dict) -> str:
    key = str(chat_row_id)
    if key in group_index:
        return group_index[key]["folder"]

    desired = _sanitize_filename(chat_subject) if chat_subject else f"Unknown Group ({chat_row_id})"
    existing = {v["folder"] for v in group_index.values()}
    folder = _unique_group_name(desired, existing)
    group_index[key] = {"folder": folder, "subject": chat_subject or ""}
    return folder


def _rename_archive_copy_prefix(conn: sqlite3.Connection, old_prefix: str, new_prefix: str) -> None:
    """Rewrite archive_path prefix in archive_copies, dropping rows already present at target."""
    like_pattern = f"{_escape_like(old_prefix)}%"
    prefix_offset = len(old_prefix) + 1
    conn.execute(
        "DELETE FROM archive_copies "
        "WHERE archive_path LIKE ? ESCAPE '\\' "
        "AND EXISTS ("
        "  SELECT 1 FROM archive_copies AS existing "
        "  WHERE existing.original_path = archive_copies.original_path "
        "    AND existing.archive_path = ? || SUBSTR(archive_copies.archive_path, ?)"
        ")",
        (like_pattern, new_prefix, prefix_offset),
    )
    conn.execute(
        "UPDATE archive_copies "
        "SET archive_path = ? || SUBSTR(archive_path, ?) "
        "WHERE archive_path LIKE ? ESCAPE '\\'",
        (new_prefix, prefix_offset, like_pattern),
    )


def _reconcile_stale_contact_archive_copies(
    conn: sqlite3.Connection,
    contacts_root: str,
    updated_index: dict,
    logger: logging.Logger,
) -> None:
    """Rewrite stale Contacts/<old_folder>/ prefixes in archive_copies when missing on disk."""
    suffix_to_folder: dict[str, str] = {}
    for canonical, (folder, _display_name) in updated_index.items():
        formatted = _format_phone(canonical)
        if formatted:
            suffix_to_folder[f" ({formatted})"] = folder

    if not suffix_to_folder:
        return

    rows = conn.execute(
        "SELECT DISTINCT SUBSTR(archive_path, 10, INSTR(SUBSTR(archive_path, 10), '/') - 1) "
        "FROM archive_copies "
        "WHERE archive_path LIKE 'Contacts/%/%' "
        "  AND INSTR(SUBSTR(archive_path, 10), '/') > 1"
    ).fetchall()

    for (ac_folder,) in rows:
        if not ac_folder or os.path.exists(os.path.join(contacts_root, ac_folder)):
            continue
        idx = ac_folder.rfind(" (")
        if idx == -1:
            continue
        new_folder = suffix_to_folder.get(ac_folder[idx:])
        if not new_folder or new_folder == ac_folder:
            continue
        if os.path.isdir(os.path.join(contacts_root, new_folder)):
            _rename_archive_copy_prefix(conn, f"Contacts/{ac_folder}/", f"Contacts/{new_folder}/")
            logger.info(f"RECONCILED stale archive_copies prefix: {ac_folder} -> {new_folder}")


def _repoint_archive_copy_path(conn: sqlite3.Connection, old_path: str, new_path: str) -> None:
    """Rewrite a single archive_path in archive_copies, dropping PK-colliding rows."""
    conn.execute(
        "DELETE FROM archive_copies "
        "WHERE archive_path = ? "
        "AND EXISTS ("
        "  SELECT 1 FROM archive_copies AS existing "
        "  WHERE existing.original_path = archive_copies.original_path "
        "    AND existing.archive_path = ?"
        ")",
        (old_path, new_path),
    )
    conn.execute(
        "UPDATE archive_copies SET archive_path = ? WHERE archive_path = ?",
        (new_path, old_path),
    )


def _next_collision_path(dst_file: str) -> str:
    """Return the first non-existing sibling path using a numeric suffix."""
    base, ext = os.path.splitext(dst_file)
    idx = 1
    while True:
        candidate = f"{base}_{idx}{ext}"
        if not os.path.exists(candidate):
            return candidate
        idx += 1


def _merge_contact_dirs(
    old_path: str,
    new_path: str,
    old_folder: str,
    new_folder: str,
    conn: sqlite3.Connection | None,
    logger: logging.Logger,
) -> None:
    """Merge files from old_path into new_path without overwriting differing content."""
    for dirpath, dirnames, filenames in os.walk(old_path, topdown=False):
        for fname in filenames:
            src_file = os.path.join(dirpath, fname)
            rel_os = os.path.relpath(src_file, old_path)
            rel_posix = rel_os.replace(os.sep, "/")
            old_arc = f"Contacts/{old_folder}/{rel_posix}"
            dst_file = os.path.join(new_path, rel_os)
            os.makedirs(os.path.dirname(dst_file), exist_ok=True)

            if not os.path.exists(dst_file):
                shutil.move(src_file, dst_file)
                new_arc = f"Contacts/{new_folder}/{rel_posix}"
            elif hashing.file_md5(src_file) == hashing.file_md5(dst_file):
                os.unlink(src_file)
                new_arc = f"Contacts/{new_folder}/{rel_posix}"
            else:
                collision_file = _next_collision_path(dst_file)
                shutil.move(src_file, collision_file)
                coll_rel = os.path.relpath(collision_file, new_path).replace(os.sep, "/")
                new_arc = f"Contacts/{new_folder}/{coll_rel}"
                logger.warning(f"LID MERGE collision preserved both files: {old_arc} -> {new_arc}")

            if conn is not None:
                _repoint_archive_copy_path(conn, old_arc, new_arc)

        for dname in dirnames:
            subdir = os.path.join(dirpath, dname)
            try:
                os.rmdir(subdir)
            except OSError:
                pass

    try:
        os.rmdir(old_path)
    except OSError:
        pass


def _resolve_lid_migration_target(
    conn: sqlite3.Connection | None,
    lid_num: str,
    canonical: str,
    contacts: dict,
    updated_index: dict,
) -> tuple[str, int]:
    """Return (target_display_name, target_is_user_locked) for migrating lid_num -> canonical."""
    lid_display = ""
    lid_locked = 0
    canon_display = ""
    canon_locked = 0

    if conn is not None:
        lid_row = conn.execute(
            "SELECT display_name, is_user_locked FROM contacts WHERE number = ?",
            (lid_num,),
        ).fetchone()
        if lid_row is not None:
            lid_display = lid_row[0] or ""
            lid_locked = int(lid_row[1] or 0)
        canon_row = conn.execute(
            "SELECT display_name, is_user_locked FROM contacts WHERE number = ?",
            (canonical,),
        ).fetchone()
        if canon_row is not None:
            canon_display = canon_row[0] or ""
            canon_locked = int(canon_row[1] or 0)
    else:
        entry = updated_index.get(canonical)
        if entry is not None:
            canon_display = entry[1] or ""

    addr_name = contacts.get(canonical) or ""
    if lid_locked == 1 and canon_locked == 0 and not addr_name:
        if lid_display:
            contacts[canonical] = lid_display
        return lid_display or canon_display, 1

    return addr_name or canon_display, canon_locked


def _upsert_migrated_contact(
    conn: sqlite3.Connection,
    canonical: str,
    new_folder: str,
    display_name: str,
    is_user_locked: int,
) -> None:
    """Insert or update the canonical contact row without using blind INSERT OR REPLACE."""
    existing = conn.execute(
        "SELECT 1 FROM contacts WHERE number = ?",
        (canonical,),
    ).fetchone()
    if existing is None:
        conn.execute(
            "INSERT INTO contacts (number, folder, display_name, is_user_locked) "
            "VALUES (?, ?, ?, ?)",
            (canonical, new_folder, display_name, is_user_locked),
        )
    else:
        conn.execute(
            "UPDATE contacts SET folder = ?, display_name = ?, is_user_locked = ? WHERE number = ?",
            (new_folder, display_name, is_user_locked, canonical),
        )


def migrate_lid_contact_folders(
    lid_map: dict[str, str],
    contacts: dict,
    number_map: dict,
    output_root: str,
    folder_index: dict,
    logger: logging.Logger,
    conn: sqlite3.Connection | None,
    dry_run: bool,
) -> dict:
    """Migrate previously archived Contacts/<lid>/ folders and DB rows to canonical phone JIDs."""
    if not lid_map:
        return folder_index

    contacts_root = os.path.join(output_root, "Contacts")
    updated_index = dict(folder_index)
    migrated = 0

    for lid_num, phone_num in lid_map.items():
        if lid_num not in updated_index:
            continue
        canonical = number_map.get(phone_num, phone_num)
        if not canonical or canonical == lid_num:
            continue

        old_folder, _old_display = updated_index[lid_num]
        target_display, target_locked = _resolve_lid_migration_target(
            conn, lid_num, canonical, contacts, updated_index
        )
        existing_canon = updated_index.get(canonical)
        new_folder = (
            existing_canon[0]
            if existing_canon is not None
            else _build_contact_folder_name(target_display or canonical, canonical)
        )

        if old_folder == new_folder:
            if not dry_run and conn is not None:
                try:
                    _upsert_migrated_contact(
                        conn, canonical, new_folder, target_display, target_locked
                    )
                    conn.execute("DELETE FROM contacts WHERE number = ?", (lid_num,))
                    conn.commit()
                except Exception:
                    conn.rollback()
                    raise
            updated_index.pop(lid_num, None)
            updated_index[canonical] = (new_folder, target_display)
            migrated += 1
            continue

        old_path = os.path.join(contacts_root, old_folder)
        new_path = os.path.join(contacts_root, new_folder)
        old_exists = os.path.exists(old_path)
        new_exists = os.path.exists(new_path)

        if dry_run:
            if old_exists and new_exists:
                logger.info(f"[DRY RUN] Would merge LID folder: {old_folder} -> {new_folder}")
            elif old_exists:
                logger.info(f"[DRY RUN] Would migrate LID folder: {old_folder} -> {new_folder}")
            else:
                logger.info(
                    f"[DRY RUN] Would clean stale LID contact row: {lid_num} -> {canonical}"
                )
            continue

        try:
            if old_exists and not new_exists:
                os.rename(old_path, new_path)
                logger.info(f"MIGRATED LID folder: {old_folder} -> {new_folder}")
                if conn is not None:
                    _rename_archive_copy_prefix(
                        conn, f"Contacts/{old_folder}/", f"Contacts/{new_folder}/"
                    )
                    _upsert_migrated_contact(
                        conn, canonical, new_folder, target_display, target_locked
                    )
                    conn.execute("DELETE FROM contacts WHERE number = ?", (lid_num,))
                    conn.commit()
                updated_index.pop(lid_num, None)
                updated_index[canonical] = (new_folder, target_display)
                migrated += 1
            elif old_exists and new_exists:
                _merge_contact_dirs(old_path, new_path, old_folder, new_folder, conn, logger)
                logger.info(f"MERGED LID folder: {old_folder} -> {new_folder}")
                if conn is not None:
                    _rename_archive_copy_prefix(
                        conn, f"Contacts/{old_folder}/", f"Contacts/{new_folder}/"
                    )
                    _upsert_migrated_contact(
                        conn, canonical, new_folder, target_display, target_locked
                    )
                    conn.execute("DELETE FROM contacts WHERE number = ?", (lid_num,))
                    conn.commit()
                updated_index.pop(lid_num, None)
                updated_index[canonical] = (new_folder, target_display)
                migrated += 1
            else:
                if conn is not None:
                    if new_exists:
                        _rename_archive_copy_prefix(
                            conn, f"Contacts/{old_folder}/", f"Contacts/{new_folder}/"
                        )
                    old_prefix = f"Contacts/{old_folder}/"
                    remaining = conn.execute(
                        "SELECT 1 FROM archive_copies WHERE archive_path LIKE ? ESCAPE '\\' LIMIT 1",
                        (f"{_escape_like(old_prefix)}%",),
                    ).fetchone()
                    if remaining is None:
                        _upsert_migrated_contact(
                            conn, canonical, new_folder, target_display, target_locked
                        )
                        conn.execute("DELETE FROM contacts WHERE number = ?", (lid_num,))
                        conn.commit()
                        updated_index.pop(lid_num, None)
                        updated_index[canonical] = (new_folder, target_display)
                        logger.info(f"CLEANED stale LID contact row: {lid_num} -> {canonical}")
                        migrated += 1
        except Exception:
            if conn is not None:
                conn.rollback()
            raise

    if migrated:
        logger.info(f"Migrated {migrated} legacy @lid contact folder(s) to phone numbers.")
    return updated_index


def sync_folder_names(
    contacts: dict,
    number_map: dict,
    output_root: str,
    folder_index: dict,
    logger: logging.Logger,
    conn: sqlite3.Connection | None = None,
    dry_run: bool = False,
) -> dict:
    contacts_root = os.path.join(output_root, "Contacts")
    updated_index = dict(folder_index)

    for number, display_name in contacts.items():
        canonical = number_map.get(number, number)
        new_folder = _build_contact_folder_name(display_name, canonical)
        entry = folder_index.get(canonical)
        old_folder = entry[0] if entry is not None else None

        if old_folder is None:
            updated_index[canonical] = (new_folder, display_name)
            continue

        if old_folder == new_folder:
            updated_index[canonical] = (new_folder, display_name)
            continue

        old_path = os.path.join(contacts_root, old_folder)
        new_path = os.path.join(contacts_root, new_folder)

        if os.path.exists(old_path):
            if os.path.exists(new_path):
                logger.warning(
                    f"RENAME skipped — target already exists: {old_folder} -> {new_folder}"
                )
            else:
                if dry_run:
                    logger.info(
                        f"[DRY RUN] Would rename contact folder: {old_folder} -> {new_folder}"
                    )
                    continue
                else:
                    os.rename(old_path, new_path)
                    logger.info(f"RENAMED contact folder: {old_folder} -> {new_folder}")
                    if conn is not None:
                        _rename_archive_copy_prefix(
                            conn, f"Contacts/{old_folder}/", f"Contacts/{new_folder}/"
                        )
        else:
            logger.debug(
                f"Folder name changed but no folder on disk yet: {old_folder} -> {new_folder}"
            )
            if not dry_run and conn is not None and os.path.exists(new_path):
                _rename_archive_copy_prefix(
                    conn, f"Contacts/{old_folder}/", f"Contacts/{new_folder}/"
                )

        updated_index[canonical] = (new_folder, display_name)

    if not dry_run and conn is not None:
        _reconcile_stale_contact_archive_copies(conn, contacts_root, updated_index, logger)

    return updated_index


# ---------------------------------------------------------------------------
# ADB pull state
# ---------------------------------------------------------------------------


def build_archive_filename_index(conn: sqlite3.Connection) -> dict:
    """Return {basename: (size_or_none, md5)} for all archived files.

    Used as the delta pre-filter for ADB pull: O(1) lookup by filename.
    If the same basename appears at multiple paths, the last row wins — any
    match is sufficient to identify a file as already archived.
    """
    index = {}
    for original_path, md5, size in conn.execute(
        "SELECT original_path, md5, size FROM files WHERE original_path NOT LIKE ?",
        (f"{_EXPORT_ZIP_PREFIX}%",),
    ):
        basename = os.path.basename(original_path.replace("\\", "/"))
        index[basename] = (size, md5)
    return index


def build_verified_archive_filename_index(conn: sqlite3.Connection, output_root: str) -> dict:
    """Return {basename: (size_or_none, md5)} for files present in archive_copies on disk."""
    index = {}
    rows = conn.execute(
        "SELECT f.original_path, f.md5, f.size, ac.archive_path "
        "FROM files f "
        "JOIN archive_copies ac ON ac.original_path = f.original_path "
        "WHERE f.original_path NOT LIKE ?",
        (f"{_EXPORT_ZIP_PREFIX}%",),
    ).fetchall()
    for original_path, md5, size, archive_path in rows:
        if output_root and not os.path.isfile(os.path.join(output_root, archive_path)):
            continue
        basename = os.path.basename(original_path.replace("\\", "/"))
        index[basename] = (size, md5)
    return index


def build_verified_exif_stamped_paths(
    conn: sqlite3.Connection, output_root: str
) -> dict[str, list[str]]:
    """Return {basename: [abs_archive_path, ...]} for on-disk EXIF-stamped archive copies."""
    index: dict[str, list[str]] = {}
    rows = conn.execute(
        "SELECT f.original_path, ac.archive_path "
        "FROM files f "
        "JOIN archive_copies ac ON ac.original_path = f.original_path "
        "WHERE ac.exif_stamped = 1 AND f.original_path NOT LIKE ?",
        (f"{_EXPORT_ZIP_PREFIX}%",),
    ).fetchall()
    for original_path, archive_path in rows:
        abs_path = os.path.join(output_root, archive_path) if output_root else archive_path
        if not os.path.isfile(abs_path):
            continue
        basename = os.path.basename(original_path.replace("\\", "/"))
        index.setdefault(basename, []).append(abs_path)
    return index


def get_adb_done_paths(conn: sqlite3.Connection, device_serial: str) -> set:
    """Return remote paths already successfully pulled for this device."""
    return {
        row[0]
        for row in conn.execute(
            "SELECT remote_path FROM adb_pull_state WHERE device_serial = ? AND status = 'done'",
            (device_serial,),
        )
    }


def get_adb_partial_paths(conn: sqlite3.Connection, device_serial: str) -> list:
    """Return remote paths that were partially pulled (interrupted) for this device."""
    return [
        row[0]
        for row in conn.execute(
            "SELECT remote_path FROM adb_pull_state WHERE device_serial = ? AND status = 'partial'",
            (device_serial,),
        )
    ]


def upsert_adb_pull_state(
    conn: sqlite3.Connection, remote_path: str, device_serial: str, status: str
):
    import datetime

    conn.execute(
        "INSERT INTO adb_pull_state (remote_path, device_serial, status, pulled_at) "
        "VALUES (?, ?, ?, ?) "
        "ON CONFLICT(remote_path, device_serial) DO UPDATE SET "
        "status = excluded.status, pulled_at = excluded.pulled_at",
        (remote_path, device_serial, status, datetime.datetime.now(datetime.UTC).isoformat()),
    )
    conn.commit()


def remove_adb_pull_state(conn: sqlite3.Connection, remote_path: str, device_serial: str):
    conn.execute(
        "DELETE FROM adb_pull_state WHERE remote_path = ? AND device_serial = ?",
        (remote_path, device_serial),
    )
    conn.commit()
