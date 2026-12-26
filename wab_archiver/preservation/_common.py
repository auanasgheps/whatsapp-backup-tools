"""Shared schema, database lifecycle, health checks, and account guards for preservation."""

from __future__ import annotations

import contextlib
import json
import logging
import os
import sqlite3
from pathlib import Path
from typing import NamedTuple

from shared.source_detection import WA_DATABASES_DIR_NAME

PRESERVED_DB_NAME = "preserved_messages.db"


class PreservationResult(NamedTuple):
    messages: int
    chats: int


def _has_preserved_content(msg: dict) -> bool:
    """Check if a candidate preserved message record contains actual preserved content."""
    if msg.get("text_body") and msg["text_body"].strip():
        return True
    if msg.get("archive_path") or msg.get("original_path"):
        return True
    if msg.get("poll_data") or msg.get("poll"):
        return True
    if msg.get("latitude") is not None or msg.get("location_name"):
        return True
    if msg.get("vcard_data"):
        return True
    if msg.get("media_type") in ("image", "video", "audio", "document", "sticker", "gif"):
        return True
    return False


PRESERVED_SCHEMA_TABLES = """
    CREATE TABLE IF NOT EXISTS preserved_messages (
        chat_id                      TEXT NOT NULL,
        chat_jid                     TEXT,
        chat_type                    TEXT NOT NULL,
        stanza_id                    TEXT NOT NULL,
        msg_id                       INTEGER NOT NULL,
        timestamp_ms                 INTEGER NOT NULL,
        sender                       TEXT NOT NULL,
        sender_jid                   TEXT,
        sender_phone                 TEXT,
        from_me                      INTEGER NOT NULL,
        text_body                    TEXT NOT NULL DEFAULT '',
        original_text_body           TEXT,
        media_type                   TEXT NOT NULL DEFAULT 'text',
        media_name                   TEXT,
        archive_path                 TEXT,
        original_path                TEXT,
        vcard_data                   TEXT,
        media_width                  INTEGER,
        media_height                 INTEGER,
        media_duration               INTEGER,
        media_size                   INTEGER,
        is_view_once                 INTEGER NOT NULL DEFAULT 0,
        latitude                     REAL,
        longitude                    REAL,
        location_name                TEXT,
        location_address             TEXT,
        location_url                 TEXT,
        live_location_share_duration INTEGER,
        poll_data                    TEXT,
        quoted_text                  TEXT,
        quoted_sender                TEXT,
        quoted_ts                    INTEGER,
        quoted_stanza_id             TEXT,
        quoted_parent_type           TEXT,
        reactions                    TEXT,
        is_edited                    INTEGER NOT NULL DEFAULT 0,
        edited_ts                    INTEGER,
        is_starred                   INTEGER NOT NULL DEFAULT 0,
        is_pinned                    INTEGER NOT NULL DEFAULT 0,
        pin_expiry_ts                INTEGER,
        action_type                  INTEGER,
        participant_name             TEXT,
        service_metadata             TEXT,
        mentions                     TEXT,
        waveform                     BLOB,
        is_forwarded                 INTEGER NOT NULL DEFAULT 0,
        is_frequently_forwarded      INTEGER NOT NULL DEFAULT 0,
        is_broadcast                 INTEGER NOT NULL DEFAULT 0,
        album_id                     TEXT,
        quoted_thumbnail             BLOB,
        view_once_state              INTEGER NOT NULL DEFAULT 0,
        preserved_at                 TEXT NOT NULL,
        preservation_reason          TEXT NOT NULL,
        source_platform              TEXT NOT NULL,
        PRIMARY KEY (chat_id, stanza_id)
    );

    CREATE TABLE IF NOT EXISTS preserved_chats (
        chat_id                      TEXT NOT NULL,
        chat_type                    TEXT NOT NULL,
        chat_jid                     TEXT,
        subject                      TEXT,
        description                  TEXT,
        created_ts                   INTEGER,
        creator_jid                  TEXT,
        oldest_ts                    INTEGER,
        newest_ts                    INTEGER NOT NULL,
        msg_count                    INTEGER NOT NULL,
        members_json                 TEXT,
        ephemeral_duration           INTEGER NOT NULL DEFAULT 0,
        is_archived                  INTEGER NOT NULL DEFAULT 0,
        PRIMARY KEY (chat_id, chat_type)
    );

    CREATE TABLE IF NOT EXISTS preserved_calls (
        call_id                      TEXT PRIMARY KEY,
        chat_id                      TEXT,
        chat_jid                     TEXT,
        caller_jid                   TEXT,
        caller_name                  TEXT,
        from_me                      INTEGER NOT NULL,
        timestamp_ms                 INTEGER NOT NULL,
        duration_seconds             INTEGER NOT NULL DEFAULT 0,
        is_video                     INTEGER NOT NULL DEFAULT 0,
        call_result                  INTEGER NOT NULL DEFAULT 0,
        is_group_call                INTEGER NOT NULL DEFAULT 0,
        participants                 TEXT,
        bytes_transferred            INTEGER,
        preserved_at                 TEXT NOT NULL,
        source_platform              TEXT NOT NULL
    );

    CREATE TABLE IF NOT EXISTS preservation_runs (
        run_id                       INTEGER PRIMARY KEY AUTOINCREMENT,
        run_at                       TEXT NOT NULL,
        source_platform              TEXT NOT NULL,
        messages_preserved           INTEGER NOT NULL,
        chats_affected               INTEGER NOT NULL,
        calls_preserved              INTEGER NOT NULL DEFAULT 0,
        notes                        TEXT
    );
"""

PRESERVED_SCHEMA_INDEXES = """
    CREATE INDEX IF NOT EXISTS idx_pres_chat_ts
        ON preserved_messages(chat_id, timestamp_ms DESC);

    CREATE INDEX IF NOT EXISTS idx_pres_chat_type_ts
        ON preserved_messages(chat_id, chat_type, timestamp_ms DESC);

    CREATE INDEX IF NOT EXISTS idx_pres_stanza
        ON preserved_messages(stanza_id);

    CREATE INDEX IF NOT EXISTS idx_pres_chat_jid
        ON preserved_messages(chat_jid);

    CREATE INDEX IF NOT EXISTS idx_pres_quoted_stanza
        ON preserved_messages(quoted_stanza_id)
        WHERE quoted_stanza_id IS NOT NULL;

    CREATE INDEX IF NOT EXISTS idx_pres_calls_chat_ts
        ON preserved_calls(chat_jid, timestamp_ms DESC);

    CREATE INDEX IF NOT EXISTS idx_pres_calls_ts
        ON preserved_calls(timestamp_ms DESC);
"""

PRESERVED_SCHEMA = PRESERVED_SCHEMA_TABLES + PRESERVED_SCHEMA_INDEXES

NEW_V2_MESSAGE_COLUMNS: list[tuple[str, str]] = [
    ("chat_jid", "TEXT"),
    ("sender_jid", "TEXT"),
    ("sender_phone", "TEXT"),
    ("original_text_body", "TEXT"),
    ("original_path", "TEXT"),
    ("vcard_data", "TEXT"),
    ("media_width", "INTEGER"),
    ("media_height", "INTEGER"),
    ("media_duration", "INTEGER"),
    ("media_size", "INTEGER"),
    ("is_view_once", "INTEGER NOT NULL DEFAULT 0"),
    ("latitude", "REAL"),
    ("longitude", "REAL"),
    ("location_name", "TEXT"),
    ("location_address", "TEXT"),
    ("location_url", "TEXT"),
    ("live_location_share_duration", "INTEGER"),
    ("poll_data", "TEXT"),
    ("quoted_stanza_id", "TEXT"),
    ("quoted_parent_type", "TEXT"),
    ("is_starred", "INTEGER NOT NULL DEFAULT 0"),
    ("is_pinned", "INTEGER NOT NULL DEFAULT 0"),
    ("pin_expiry_ts", "INTEGER"),
    ("service_metadata", "TEXT"),
]

NEW_V3_MESSAGE_COLUMNS: list[tuple[str, str]] = [
    ("mentions", "TEXT"),
    ("waveform", "BLOB"),
]

NEW_V4_MESSAGE_COLUMNS: list[tuple[str, str]] = [
    ("is_forwarded", "INTEGER NOT NULL DEFAULT 0"),
    ("is_frequently_forwarded", "INTEGER NOT NULL DEFAULT 0"),
    ("is_broadcast", "INTEGER NOT NULL DEFAULT 0"),
    ("album_id", "TEXT"),
    ("quoted_thumbnail", "BLOB"),
    ("view_once_state", "INTEGER NOT NULL DEFAULT 0"),
]

NEW_V2_CHAT_COLUMNS: list[tuple[str, str]] = [
    ("chat_jid", "TEXT"),
    ("subject", "TEXT"),
    ("description", "TEXT"),
    ("created_ts", "INTEGER"),
    ("creator_jid", "TEXT"),
    ("oldest_ts", "INTEGER"),
    ("members_json", "TEXT"),
]

NEW_V4_CHAT_COLUMNS: list[tuple[str, str]] = [
    ("ephemeral_duration", "INTEGER NOT NULL DEFAULT 0"),
    ("is_archived", "INTEGER NOT NULL DEFAULT 0"),
]

NEW_V2_RUN_COLUMNS: list[tuple[str, str]] = [
    ("calls_preserved", "INTEGER NOT NULL DEFAULT 0"),
]


def get_preserved_db_path(output_root: str) -> str:
    """Return the canonical path to preserved_messages.db under output_root."""
    db_dir = os.path.join(output_root, WA_DATABASES_DIR_NAME)
    return os.path.join(db_dir, PRESERVED_DB_NAME)


def check_preserved_db_health(conn: sqlite3.Connection, logger: logging.Logger) -> None:
    """Validate structural integrity and foreign key consistency of preserved_messages.db."""
    results = conn.execute("PRAGMA quick_check").fetchall()
    check_vals = [r[0] for r in results]
    if check_vals != ["ok"]:
        for val in check_vals:
            logger.error(f"Preservation database integrity issue: {val}")
        raise sqlite3.DatabaseError(f"Preservation database quick_check failed: {check_vals}")

    issues = conn.execute("PRAGMA foreign_key_check").fetchall()
    if issues:
        for table, rowid, parent, fkid in issues:
            logger.error(
                f"Foreign key violation in '{table}': rowid={rowid}, "
                f"references '{parent}' (fk #{fkid})"
            )
        raise sqlite3.IntegrityError(f"Preservation database foreign_key_check failed: {issues}")


def open_preservation_db(output_root: str) -> sqlite3.Connection:
    """Open or initialize preserved_messages.db with WAL mode and incremental vacuum."""
    db_path = get_preserved_db_path(output_root)
    os.makedirs(os.path.dirname(db_path), exist_ok=True)
    conn = sqlite3.connect(db_path)
    conn.execute("PRAGMA auto_vacuum = INCREMENTAL")
    conn.execute("PRAGMA journal_mode = WAL")
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("PRAGMA busy_timeout = 5000")
    conn.execute("PRAGMA synchronous = NORMAL")
    conn.execute("PRAGMA cache_size = -32000")
    conn.execute("PRAGMA temp_store = MEMORY")
    conn.execute("PRAGMA mmap_size = 268435456")
    conn.executescript(PRESERVED_SCHEMA_TABLES)

    # Align idx_pres_chat_type_ts to (chat_id, chat_type, timestamp_ms DESC) if previously created with (chat_type, chat_id, ...)
    idx_info = conn.execute("PRAGMA index_info(idx_pres_chat_type_ts)").fetchall()
    if idx_info and [col[2] for col in idx_info[:2]] == ["chat_type", "chat_id"]:
        conn.execute("DROP INDEX idx_pres_chat_type_ts")

    # Automated schema migration check
    user_ver = conn.execute("PRAGMA user_version").fetchone()[0]
    if user_ver < 2:
        existing_msg_cols = {r[1] for r in conn.execute("PRAGMA table_info(preserved_messages)")}
        if "participant_name" not in existing_msg_cols:
            conn.execute("ALTER TABLE preserved_messages ADD COLUMN participant_name TEXT")
            existing_msg_cols.add("participant_name")
        for col_name, col_def in NEW_V2_MESSAGE_COLUMNS:
            if col_name not in existing_msg_cols:
                conn.execute(f"ALTER TABLE preserved_messages ADD COLUMN {col_name} {col_def}")
                existing_msg_cols.add(col_name)

        existing_chat_cols = {r[1] for r in conn.execute("PRAGMA table_info(preserved_chats)")}
        for col_name, col_def in NEW_V2_CHAT_COLUMNS:
            if col_name not in existing_chat_cols:
                conn.execute(f"ALTER TABLE preserved_chats ADD COLUMN {col_name} {col_def}")
                existing_chat_cols.add(col_name)

        existing_run_cols = {r[1] for r in conn.execute("PRAGMA table_info(preservation_runs)")}
        for col_name, col_def in NEW_V2_RUN_COLUMNS:
            if col_name not in existing_run_cols:
                conn.execute(f"ALTER TABLE preservation_runs ADD COLUMN {col_name} {col_def}")
                existing_run_cols.add(col_name)

        # Backfill oldest_ts for any existing chats missing it
        with contextlib.suppress(sqlite3.OperationalError):
            conn.execute("""
                UPDATE preserved_chats
                SET oldest_ts = (
                    SELECT MIN(timestamp_ms)
                    FROM preserved_messages
                    WHERE preserved_messages.chat_id = preserved_chats.chat_id
                      AND preserved_messages.chat_type = preserved_chats.chat_type
                )
                WHERE oldest_ts IS NULL
            """)

        conn.execute("PRAGMA user_version = 2")
        conn.commit()

    if user_ver < 3:
        existing_msg_cols = {r[1] for r in conn.execute("PRAGMA table_info(preserved_messages)")}
        for col_name, col_def in NEW_V3_MESSAGE_COLUMNS:
            if col_name not in existing_msg_cols:
                conn.execute(f"ALTER TABLE preserved_messages ADD COLUMN {col_name} {col_def}")
                existing_msg_cols.add(col_name)
        conn.execute("PRAGMA user_version = 3")
        conn.commit()

    if user_ver < 4:
        existing_msg_cols = {r[1] for r in conn.execute("PRAGMA table_info(preserved_messages)")}
        for col_name, col_def in NEW_V4_MESSAGE_COLUMNS:
            if col_name not in existing_msg_cols:
                conn.execute(f"ALTER TABLE preserved_messages ADD COLUMN {col_name} {col_def}")
                existing_msg_cols.add(col_name)

        existing_chat_cols = {r[1] for r in conn.execute("PRAGMA table_info(preserved_chats)")}
        for col_name, col_def in NEW_V4_CHAT_COLUMNS:
            if col_name not in existing_chat_cols:
                conn.execute(f"ALTER TABLE preserved_chats ADD COLUMN {col_name} {col_def}")
                existing_chat_cols.add(col_name)

        conn.execute("PRAGMA user_version = 4")
        conn.commit()

    # Repair archives that reached v3/v4 before waveform was folded into NEW_V3_MESSAGE_COLUMNS
    existing_msg_cols = {r[1] for r in conn.execute("PRAGMA table_info(preserved_messages)")}
    repaired_v3 = False
    for col_name, col_def in NEW_V3_MESSAGE_COLUMNS:
        if col_name not in existing_msg_cols:
            conn.execute(f"ALTER TABLE preserved_messages ADD COLUMN {col_name} {col_def}")
            existing_msg_cols.add(col_name)
            repaired_v3 = True
    if repaired_v3:
        conn.commit()

    conn.executescript(PRESERVED_SCHEMA_INDEXES)
    conn.commit()
    check_preserved_db_health(conn, logging.getLogger("wab_archiver.preservation"))
    conn.row_factory = sqlite3.Row
    return conn


def verify_account_match(
    old_db_path: str, new_db_path: str, platform: str, logger: logging.Logger
) -> bool:
    """
    Verify that old_db and new_db share common chats / account identifiers.
    Returns True if compatible or if either database has too few chats to evaluate.
    Returns False if both have multiple chats and zero overlap.
    """
    try:
        with (
            contextlib.closing(sqlite3.connect(old_db_path)) as old_c,
            contextlib.closing(sqlite3.connect(new_db_path)) as new_c,
        ):
            if platform == "android":
                old_tables = {
                    r[0]
                    for r in old_c.execute(
                        "SELECT name FROM sqlite_master WHERE type='table'"
                    ).fetchall()
                }
                new_tables = {
                    r[0]
                    for r in new_c.execute(
                        "SELECT name FROM sqlite_master WHERE type='table'"
                    ).fetchall()
                }
                if "jid" not in old_tables or "jid" not in new_tables:
                    return True
                old_users = {
                    r[0]
                    for r in old_c.execute(
                        "SELECT user FROM jid WHERE user IS NOT NULL AND user != '0'"
                    ).fetchall()
                }
                new_users = {
                    r[0]
                    for r in new_c.execute(
                        "SELECT user FROM jid WHERE user IS NOT NULL AND user != '0'"
                    ).fetchall()
                }
                if len(old_users) >= 5 and len(new_users) >= 5:
                    overlap = len(old_users.intersection(new_users))
                    if overlap == 0:
                        logger.warning(
                            "Account verification warning: Zero common contacts detected between "
                            "previous database and incoming database. Preserving skipped to prevent cross-account merge."
                        )
                        return False
            elif platform == "ios":
                old_tables = {
                    r[0]
                    for r in old_c.execute(
                        "SELECT name FROM sqlite_master WHERE type='table'"
                    ).fetchall()
                }
                new_tables = {
                    r[0]
                    for r in new_c.execute(
                        "SELECT name FROM sqlite_master WHERE type='table'"
                    ).fetchall()
                }
                if "ZWACHATSESSION" not in old_tables or "ZWACHATSESSION" not in new_tables:
                    return True
                old_jids = {
                    r[0]
                    for r in old_c.execute(
                        "SELECT ZCONTACTJID FROM ZWACHATSESSION WHERE ZCONTACTJID IS NOT NULL"
                    ).fetchall()
                }
                new_jids = {
                    r[0]
                    for r in new_c.execute(
                        "SELECT ZCONTACTJID FROM ZWACHATSESSION WHERE ZCONTACTJID IS NOT NULL"
                    ).fetchall()
                }
                if len(old_jids) >= 5 and len(new_jids) >= 5:
                    overlap = len(old_jids.intersection(new_jids))
                    if overlap == 0:
                        logger.warning(
                            "Account verification warning: Zero common chat sessions detected between "
                            "previous database and incoming database. Preserving skipped to prevent cross-account merge."
                        )
                        return False
    except (sqlite3.Error, OSError) as e:
        raise RuntimeError(f"Account verification check failed: {e}") from e
    return True


def _load_archive_contacts_map(archive_db_path: Path | str | None) -> dict[str, str]:
    """Load clean_number -> display_name/folder lookup from .wa_media_archiver.db."""
    contacts: dict[str, str] = {}
    if not archive_db_path:
        return contacts
    p = Path(archive_db_path)
    if not p.is_file():
        return contacts
    try:
        with contextlib.closing(sqlite3.connect(str(p))) as aconn:
            for num, dname, folder in aconn.execute(
                "SELECT number, display_name, folder FROM contacts"
            ).fetchall():
                clean = "".join(ch for ch in str(num or "") if ch.isdigit())
                name = (dname or "").strip() or (folder or "").strip()
                if clean and name:
                    contacts[clean] = name
    except sqlite3.Error:
        pass
    return contacts


def _is_masked_lid_display(name: str | None) -> bool:
    """Return True if lid_display_name is privacy-masked with bullet characters."""
    if not name:
        return True
    s = name.strip()
    return not s or "\u2219" in s or "∙" in s or "•" in s


def _merge_service_metadata(row: dict, patch: dict) -> None:
    """Merge key/value entries into a row's JSON-serialized service_metadata dict."""
    existing: dict = {}
    raw = row.get("service_metadata")
    if raw:
        try:
            parsed = json.loads(raw) if isinstance(raw, str) else raw
            if isinstance(parsed, dict):
                existing = parsed
        except (ValueError, TypeError):
            existing = {}
    existing.update(patch)
    row["service_metadata"] = json.dumps(existing, ensure_ascii=False, separators=(",", ":"))
