import logging
import os
import re
import sqlite3
import unicodedata

from shared.adb import join_adb_query_rows
from shared.db import query_android_number_change_map

# ==============================================================================
# android_handler.py — WhatsApp Android schema handling
# Knows nothing about ADB or backup format; handles only WhatsApp DB schema.
# ==============================================================================

_REQUIRED_TABLES = {"message", "message_media", "chat", "jid", "jid_map"}

_REQUIRED_COLUMNS = {
    "message": {"_id", "timestamp", "sender_jid_row_id", "from_me"},
    "message_media": {
        "file_path",
        "mime_type",
        "chat_row_id",
        "message_row_id",
        "message_url",
        "media_name",
    },
    "chat": {"_id", "subject", "jid_row_id"},
    "jid": {"_id", "user"},
    "jid_map": {"lid_row_id", "jid_row_id"},
}

_MEDIA_SUBFOLDERS = {
    "WhatsApp Images",
    "WhatsApp Video",
    "WhatsApp Audio",
    "WhatsApp Voice Notes",
    "WhatsApp Video Notes",
    "WhatsApp Animated Gifs",
    "WhatsApp Documents",
    "WhatsApp Stickers",
}

ASSOCIATION_TYPE_HD_PHOTO = 12
ASSOCIATION_TYPE_HD_VIDEO = 7


def _check_hd_association(cursor: sqlite3.Cursor, logger: logging.Logger) -> bool:
    """Return True if message_association exists and supports HD dedup (types 12 and 7)."""
    tables = {row[0] for row in cursor.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    if "message_association" not in tables:
        logger.debug("message_association table absent — HD dedup disabled.")
        return False
    logger.debug("message_association table found — HD dedup enabled.")
    return True


def validate_schema(cursor: sqlite3.Cursor, logger: logging.Logger):
    """Abort with a clear error if any required table or column is missing."""
    tables = {row[0] for row in cursor.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    missing_tables = _REQUIRED_TABLES - tables
    if missing_tables:
        logger.error(f"Schema validation failed — missing tables: {sorted(missing_tables)}")
        raise SystemExit(1)

    for table, required_cols in _REQUIRED_COLUMNS.items():
        actual_cols = {row[1] for row in cursor.execute(f"PRAGMA table_info({table})")}
        missing_cols = required_cols - actual_cols
        if missing_cols:
            logger.error(
                f"Schema validation failed — missing columns in '{table}': {sorted(missing_cols)}"
            )
            raise SystemExit(1)

    logger.info("Schema validated.")


def validate_wa_root(wa_roots: list, logger: logging.Logger):
    """
    Verify that each wa_root is the correct WhatsApp folder (the one containing Media/).
    Aborts with a diagnostic hint for the most common mistakes.
    Raises SystemExit(1) only if none of the roots are valid.
    """
    any_valid = False
    for wa_root in wa_roots:
        if not os.path.isdir(wa_root):
            logger.error(f"--wa-root does not exist or is not a directory: {wa_root}")
            continue

        media_dir = os.path.join(wa_root, "Media")
        if not os.path.isdir(media_dir):
            folder_name = os.path.basename(os.path.normpath(wa_root))
            if folder_name == "Media":
                hint = "It looks like you passed the Media/ folder — pass its parent instead."
            elif any(os.path.isdir(os.path.join(wa_root, s)) for s in _MEDIA_SUBFOLDERS):
                hint = (
                    "It looks like you passed a subfolder inside Media/ — "
                    "pass the WhatsApp/ folder that contains Media/ instead."
                )
            else:
                hint = "Expected structure: <wa_root>/Media/WhatsApp Images/ etc."
            logger.error(f"--wa-root has no Media/ subfolder: {wa_root}\n  {hint}")
            continue

        found = [s for s in _MEDIA_SUBFOLDERS if os.path.isdir(os.path.join(media_dir, s))]
        if not found:
            logger.warning(
                f"Media/ found but no WhatsApp media subfolders detected under {media_dir}. "
                f"Expected at least one of: {sorted(_MEDIA_SUBFOLDERS)}"
            )
        any_valid = True

    if not any_valid:
        logger.error("No valid --wa-root found. Aborting.")
        raise SystemExit(1)


def build_number_map(cursor: sqlite3.Cursor, logger: logging.Logger) -> dict:
    """
    Build a map of old_number -> new_number from WhatsApp's own
    number change records. This ensures all media for a contact
    that changed their number ends up in one folder.

    Chains are resolved: if A->B and B->C, A maps to C.
    """
    try:
        consolidated = query_android_number_change_map(cursor)
    except sqlite3.OperationalError as e:
        logger.warning(f"Number-change table unavailable ({e}); skipping consolidation.")
        return {}

    cyclic = sum(1 for old, new in consolidated.items() if old == new)
    if cyclic:
        logger.debug(f"Number change chains: {cyclic} cycle entry/entries kept self-mapped.")
    logger.info(
        f"Number consolidation map built: {len(consolidated)} "
        f"old number(s) mapped to current numbers."
    )
    return consolidated


def get_jid_group_caps(cursor: sqlite3.Cursor) -> tuple[bool, bool]:
    """Return (has_server, has_raw_string) column flags for Android `jid`."""
    cols = {r[1] for r in cursor.execute("PRAGMA table_info(jid)").fetchall()}
    return ("server" in cols, "raw_string" in cols)


def has_chat_account_jid(cursor: sqlite3.Cursor) -> bool:
    """Return True if Android `chat` has an `account_jid_row_id` column."""
    cols = {r[1] for r in cursor.execute("PRAGMA table_info(chat)").fetchall()}
    return "account_jid_row_id" in cols


def _jid_map_join(source_expr: str, has_jid_server: bool, has_jid_raw: bool) -> str:
    """Return LEFT JOIN clauses resolving a JID row ID to a phone JID via jid_map."""
    if has_jid_server:
        target_filter = (
            "            JOIN jid AS jm_target ON jm_target._id = jid_map.jid_row_id\n"
            "            WHERE jm_target.server = 's.whatsapp.net'\n"
        )
    elif has_jid_raw:
        target_filter = (
            "            JOIN jid AS jm_target ON jm_target._id = jid_map.jid_row_id\n"
            "            WHERE COALESCE(jm_target.raw_string, '') LIKE '%@s.whatsapp.net'\n"
        )
    else:
        target_filter = ""
    return (
        "        LEFT JOIN (\n"
        "            SELECT jid_map.lid_row_id, MIN(jid_map.jid_row_id) AS jid_row_id\n"
        "            FROM jid_map\n"
        f"{target_filter}"
        "            GROUP BY jid_map.lid_row_id\n"
        f"        ) jid_map ON jid_map.lid_row_id = {source_expr}\n"
        "        LEFT JOIN jid AS jid2 ON jid2._id = jid_map.jid_row_id"
    )


def _one_to_one_sender_sql(
    has_account_jid: bool, has_jid_server: bool, has_jid_raw: bool
) -> tuple[str, str]:
    """Return (sender_expr, extra_joins) for Android 1-to-1 chat queries.

    Resolves chat.jid_row_id through jid_map first, then falls back to
    chat.account_jid_row_id when the chat JID is a @lid and account_jid_row_id
    references a @s.whatsapp.net phone JID.
    """
    joins = _jid_map_join("chat.jid_row_id", has_jid_server, has_jid_raw)
    if not has_account_jid:
        return "ifnull(NULLIF(jid2.user, ''), jid.user)", joins

    acct_join = f"{joins}\n        LEFT JOIN jid AS j_acct ON j_acct._id = chat.account_jid_row_id"
    if has_jid_server:
        acct_cond = "COALESCE(jid.server, '') = 'lid' AND j_acct.server = 's.whatsapp.net'"
    elif has_jid_raw:
        acct_cond = (
            "COALESCE(jid.raw_string, '') LIKE '%@lid' "
            "AND COALESCE(j_acct.raw_string, '') LIKE '%@s.whatsapp.net'"
        )
    else:
        return "ifnull(NULLIF(jid2.user, ''), jid.user)", joins

    sender_expr = (
        f"COALESCE(NULLIF(jid2.user, ''), "
        f"CASE WHEN {acct_cond} THEN NULLIF(j_acct.user, '') END, jid.user)"
    )
    return sender_expr, acct_join


def _normalize_jid_user(raw_user: object) -> str:
    """Strip device/domain suffixes from a JID user string."""
    if not raw_user:
        return ""
    return str(raw_user).split(":", 1)[0].split(".", 1)[0].strip()


def build_lid_map(cursor: sqlite3.Cursor, logger: logging.Logger) -> dict[str, str]:
    """Build a {lid_user: phone_user} map from Android msgstore.db.

    Sources (in priority order):
      1. jid_map (filtered to @lid source -> @s.whatsapp.net target, lowest jid_row_id wins).
      2. chat.account_jid_row_id fallback when chat.jid_row_id is @lid and account_jid_row_id
         references a @s.whatsapp.net JID.
    """
    has_srv, has_raw = get_jid_group_caps(cursor)
    if has_srv:
        src_lid = "COALESCE(jl.server, '') = 'lid'"
        dst_phone = "jp.server = 's.whatsapp.net'"
    elif has_raw:
        src_lid = "COALESCE(jl.raw_string, '') LIKE '%@lid'"
        dst_phone = "COALESCE(jp.raw_string, '') LIKE '%@s.whatsapp.net'"
    else:
        logger.debug("Skipping LID map build: jid has neither server nor raw_string.")
        return {}

    lid_map: dict[str, str] = {}
    try:
        rows = cursor.execute(
            f"""
            SELECT jl.user, jp.user
            FROM (
                SELECT jm.lid_row_id, MIN(jm.jid_row_id) AS jid_row_id
                FROM jid_map jm
                JOIN jid jl_sub ON jl_sub._id = jm.lid_row_id
                JOIN jid jp_sub ON jp_sub._id = jm.jid_row_id
                WHERE {src_lid.replace("jl.", "jl_sub.")}
                  AND {dst_phone.replace("jp.", "jp_sub.")}
                GROUP BY jm.lid_row_id
            ) mapped
            JOIN jid jl ON jl._id = mapped.lid_row_id
            JOIN jid jp ON jp._id = mapped.jid_row_id
            """
        ).fetchall()
        for raw_lid, raw_phone in rows:
            lid_user = _normalize_jid_user(raw_lid)
            phone_user = _normalize_jid_user(raw_phone)
            if lid_user and phone_user and lid_user != phone_user:
                lid_map[lid_user] = phone_user
    except sqlite3.OperationalError as e:
        logger.warning(f"jid_map unavailable while building LID map ({e}).")

    if has_chat_account_jid(cursor):
        try:
            acct_rows = cursor.execute(
                f"""
                SELECT jl.user, jp.user
                FROM chat c
                JOIN jid jl ON jl._id = c.jid_row_id
                JOIN jid jp ON jp._id = c.account_jid_row_id
                WHERE {src_lid}
                  AND {dst_phone}
                ORDER BY c._id ASC
                """
            ).fetchall()
            for raw_lid, raw_phone in acct_rows:
                lid_user = _normalize_jid_user(raw_lid)
                phone_user = _normalize_jid_user(raw_phone)
                if lid_user and phone_user and lid_user != phone_user:
                    lid_map.setdefault(lid_user, phone_user)
        except sqlite3.OperationalError as e:
            logger.debug(f"Skipping chat.account_jid_row_id LID fallback ({e}).")

    if lid_map:
        logger.info(f"LID map built: {len(lid_map)} @lid identifier(s) mapped to phone numbers.")
    return lid_map


def _group_pred(has_jid_server: bool, has_jid_raw: bool, chat_alias: str, jid_alias: str) -> str:
    parts = [f"{chat_alias}.subject IS NOT NULL"]
    if has_jid_server:
        parts.append(f"COALESCE({jid_alias}.server, '') = 'g.us'")
    if has_jid_raw:
        parts.append(f"COALESCE({jid_alias}.raw_string, '') LIKE '%@g.us'")
    return f"({' OR '.join(parts)})"


def build_group_subjects_query(
    has_jid_server: bool = True,
    has_jid_raw: bool = True,
) -> str:
    """
    Lightweight query returning the current subject for every group chat.
    Used to detect renames before processing begins.
    Intentionally unfiltered — rename detection must cover all known groups,
    not just those active since --since.
    """
    is_grp = _group_pred(has_jid_server, has_jid_raw, "chat", "j_chat")
    return f"""
        SELECT DISTINCT CAST(message_media.chat_row_id AS TEXT), COALESCE(chat.subject, '')
        FROM message_media
        JOIN chat    ON message_media.chat_row_id    = chat._id
        JOIN message ON message_media.message_row_id = message._id
        LEFT JOIN jid AS j_chat ON j_chat._id = chat.jid_row_id
        WHERE {is_grp}
    """


def build_query(
    limit: int | None,
    since_ms: int | None,
    hd_dedup: bool,
    has_jid_server: bool = True,
    has_jid_raw: bool = True,
    has_account_jid: bool = False,
) -> str:
    """
    Build the main media extraction query.
    If limit is provided, it is split evenly between the group chats and
    1-to-1 chats blocks (LIMIT N//2 each), so both types are always
    represented. Total rows returned is at most N.
    If since_ms is provided, only media from messages at or after that timestamp
    (milliseconds) are included.
    If hd_dedup is True, LQ parent rows are excluded when an HD child with a
    valid file_path exists (requires message_association table).
    """
    is_grp_g = _group_pred(has_jid_server, has_jid_raw, "chat", "j_chat")
    is_grp_c = _group_pred(has_jid_server, has_jid_raw, "chat", "jid")
    one_to_one_sender, one_to_one_joins = _one_to_one_sender_sql(
        has_account_jid, has_jid_server, has_jid_raw
    )
    block_limit_clause = f"LIMIT {limit // 2}" if limit else ""
    since_clause = f"AND message.timestamp >= {since_ms}" if since_ms else ""
    hd_dedup_clause = (
        f"""
        AND NOT EXISTS (
            SELECT 1 FROM message_association ma
            JOIN message_media mm_hd ON mm_hd.message_row_id = ma.child_message_row_id
            WHERE ma.parent_message_row_id = message_media.message_row_id
              AND ma.association_type IN ({ASSOCIATION_TYPE_HD_PHOTO}, {ASSOCIATION_TYPE_HD_VIDEO})
              AND mm_hd.file_path IS NOT NULL
        )"""
        if hd_dedup
        else ""
    )

    return f"""
SELECT * FROM (
    SELECT * FROM (
        -- Group chats
        SELECT
            message._id                         AS message_id,
            message.timestamp                   AS timestamp,
            message_media.file_path             AS file_path,
            message_media.mime_type             AS mime_type,
            message_media.chat_row_id           AS chat_row_id,
            COALESCE(chat.subject, '')            AS chat_subject,
            ifnull(jid2.user, jid.user)         AS sender,
            message.from_me                     AS key_from_me,
            message_media.message_url           AS message_url,
            CASE WHEN message_media.file_path LIKE 'Media/WhatsApp Documents/%'
                 THEN message_media.media_name END AS media_name
        FROM message_media
        LEFT JOIN chat    ON message_media.chat_row_id    = chat._id
        LEFT JOIN message ON message_media.message_row_id = message._id
        LEFT JOIN jid AS j_chat ON j_chat._id = chat.jid_row_id
        LEFT JOIN jid     ON jid._id = message.sender_jid_row_id
{_jid_map_join("message.sender_jid_row_id", has_jid_server, has_jid_raw)}
        WHERE (
            message_media.file_path LIKE 'Media/WhatsApp %'
            AND message_media.file_path NOT LIKE 'Media/.Statuses/%'
        )
        AND {is_grp_g}
        {since_clause}
        {hd_dedup_clause}
        {block_limit_clause}
    )

    UNION ALL

    SELECT * FROM (
        -- 1-to-1 chats
        SELECT
            message._id                         AS message_id,
            message.timestamp                   AS timestamp,
            message_media.file_path             AS file_path,
            message_media.mime_type             AS mime_type,
            message_media.chat_row_id           AS chat_row_id,
            NULL                                AS chat_subject,
            {one_to_one_sender}                 AS sender,
            message.from_me                     AS key_from_me,
            message_media.message_url           AS message_url,
            CASE WHEN message_media.file_path LIKE 'Media/WhatsApp Documents/%'
                 THEN message_media.media_name END AS media_name
        FROM message_media
        LEFT JOIN chat    ON message_media.chat_row_id    = chat._id
        LEFT JOIN message ON message_media.message_row_id = message._id
        LEFT JOIN jid     ON jid._id = chat.jid_row_id
{one_to_one_joins}
        WHERE (
            message_media.file_path LIKE 'Media/WhatsApp %'
            AND message_media.file_path NOT LIKE 'Media/.Statuses/%'
        )
        AND NOT {is_grp_c}
        {since_clause}
        {hd_dedup_clause}
        {block_limit_clause}
    )
)
"""


def get_media_file_paths(cursor: sqlite3.Cursor, since_ms: int | None, hd_dedup: bool) -> set[str]:
    """
    Return distinct relative media file paths (e.g. 'Media/WhatsApp Images/...')
    referenced by messages on or after since_ms.
    """
    has_jid_server, has_jid_raw = get_jid_group_caps(cursor)
    query = build_query(None, since_ms, hd_dedup, has_jid_server, has_jid_raw)
    rows = cursor.execute(
        f"SELECT DISTINCT file_path FROM ({query}) WHERE file_path IS NOT NULL"
    ).fetchall()
    paths = {row[0].replace("\\", "/") for row in rows if row[0]}
    if has_extended_media_support(cursor):
        ext_query = build_extended_media_query(None, since_ms, has_jid_server, has_jid_raw)
        ext_rows = cursor.execute(
            f"SELECT DISTINCT file_path FROM ({ext_query}) WHERE file_path IS NOT NULL"
        ).fetchall()
        paths.update(row[0].replace("\\", "/") for row in ext_rows if row[0])
    if has_sticker_audio_support(cursor):
        sa_query = build_sticker_audio_query(None, since_ms, has_jid_server, has_jid_raw, False)
        sa_rows = cursor.execute(
            f"SELECT DISTINCT file_path FROM ({sa_query}) WHERE file_path IS NOT NULL"
        ).fetchall()
        paths.update(row[0].replace("\\", "/") for row in sa_rows if row[0])
    return paths


def has_extended_media_support(cursor: sqlite3.Cursor) -> bool:
    """Return True if message_media_map and extended_media_data exist and contain rows."""
    tables = {row[0] for row in cursor.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    if "message_media_map" not in tables or "extended_media_data" not in tables:
        return False
    row = cursor.execute("SELECT 1 FROM message_media_map LIMIT 1").fetchone()
    return row is not None


def build_extended_media_query(
    limit: int | None,
    since_ms: int | None,
    has_jid_server: bool = True,
    has_jid_raw: bool = True,
    has_account_jid: bool = False,
) -> str:
    """
    Build query to extract extended media items mapped via message_media_map.
    """
    is_grp_g = _group_pred(has_jid_server, has_jid_raw, "chat", "j_chat")
    is_grp_c = _group_pred(has_jid_server, has_jid_raw, "chat", "jid")
    one_to_one_sender, one_to_one_joins = _one_to_one_sender_sql(
        has_account_jid, has_jid_server, has_jid_raw
    )
    block_limit_clause = f"LIMIT {limit // 2}" if limit else ""
    since_clause = f"AND message.timestamp >= {since_ms}" if since_ms else ""

    return f"""
SELECT * FROM (
    SELECT * FROM (
        -- Group chats
        SELECT
            message._id                         AS message_id,
            message.timestamp                   AS timestamp,
            emd.file_path                       AS file_path,
            emd.mime_type                       AS mime_type,
            mmm.chat_row_id                     AS chat_row_id,
            COALESCE(chat.subject, '')            AS chat_subject,
            ifnull(jid2.user, jid.user)         AS sender,
            message.from_me                     AS key_from_me,
            emd.external_url                    AS message_url,
            CASE WHEN emd.file_path LIKE 'Media/WhatsApp Documents/%'
                 THEN NULL END                  AS media_name
        FROM message_media_map mmm
        JOIN extended_media_data emd ON emd.row_id = mmm.media_row_id
        LEFT JOIN chat    ON mmm.chat_row_id    = chat._id
        LEFT JOIN message ON mmm.message_row_id = message._id
        LEFT JOIN jid AS j_chat ON j_chat._id = chat.jid_row_id
        LEFT JOIN jid     ON jid._id = message.sender_jid_row_id
{_jid_map_join("message.sender_jid_row_id", has_jid_server, has_jid_raw)}
        WHERE (
            emd.file_path LIKE 'Media/WhatsApp %'
            AND emd.file_path NOT LIKE 'Media/.Statuses/%'
        )
        AND {is_grp_g}
        {since_clause}
        {block_limit_clause}
    )

    UNION ALL

    SELECT * FROM (
        -- 1-to-1 chats
        SELECT
            message._id                         AS message_id,
            message.timestamp                   AS timestamp,
            emd.file_path                       AS file_path,
            emd.mime_type                       AS mime_type,
            mmm.chat_row_id                     AS chat_row_id,
            NULL                                AS chat_subject,
            {one_to_one_sender}                 AS sender,
            message.from_me                     AS key_from_me,
            emd.external_url                    AS message_url,
            CASE WHEN emd.file_path LIKE 'Media/WhatsApp Documents/%'
                 THEN NULL END                  AS media_name
        FROM message_media_map mmm
        JOIN extended_media_data emd ON emd.row_id = mmm.media_row_id
        LEFT JOIN chat    ON mmm.chat_row_id    = chat._id
        LEFT JOIN message ON mmm.message_row_id = message._id
        LEFT JOIN jid     ON jid._id = chat.jid_row_id
{one_to_one_joins}
        WHERE (
            emd.file_path LIKE 'Media/WhatsApp %'
            AND emd.file_path NOT LIKE 'Media/.Statuses/%'
        )
        AND NOT {is_grp_c}
        {since_clause}
        {block_limit_clause}
    )
)
"""


def has_sticker_audio_support(cursor: sqlite3.Cursor) -> bool:
    """Return True if sticker_audio_media exists and contains at least one row with a file_path."""
    tables = {row[0] for row in cursor.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    if "sticker_audio_media" not in tables:
        return False
    row = cursor.execute(
        "SELECT 1 FROM sticker_audio_media WHERE file_path IS NOT NULL AND file_path != '' LIMIT 1"
    ).fetchone()
    return row is not None


def build_sticker_audio_query(
    limit: int | None,
    since_ms: int | None,
    has_jid_server: bool,
    has_jid_raw: bool,
    has_account_jid: bool,
) -> str:
    """Build query to extract companion audio tracks from sticker_audio_media."""
    is_grp_g = _group_pred(has_jid_server, has_jid_raw, "chat", "j_chat")
    is_grp_c = _group_pred(has_jid_server, has_jid_raw, "chat", "jid")
    one_to_one_sender, one_to_one_joins = _one_to_one_sender_sql(
        has_account_jid, has_jid_server, has_jid_raw
    )
    block_limit_clause = f"LIMIT {max(1, limit // 2)}" if limit else ""
    outer_limit_clause = f"LIMIT {limit}" if limit else ""
    since_clause = f"AND message.timestamp >= {since_ms}" if since_ms else ""

    return f"""
SELECT * FROM (
    SELECT * FROM (
        -- Group chats
        SELECT
            message._id                         AS message_id,
            message.timestamp                   AS timestamp,
            sam.file_path                       AS file_path,
            sam.mimetype                        AS mime_type,
            message.chat_row_id                 AS chat_row_id,
            COALESCE(chat.subject, '')          AS chat_subject,
            ifnull(jid2.user, jid.user)         AS sender,
            message.from_me                     AS key_from_me,
            sam.url                             AS message_url,
            NULL                                AS media_name
        FROM sticker_audio_media sam
        JOIN message ON sam.message_row_id = message._id
        LEFT JOIN chat ON message.chat_row_id = chat._id
        LEFT JOIN jid AS j_chat ON j_chat._id = chat.jid_row_id
        LEFT JOIN jid ON jid._id = message.sender_jid_row_id
{_jid_map_join("message.sender_jid_row_id", has_jid_server, has_jid_raw)}
        WHERE sam.file_path IS NOT NULL
          AND sam.file_path != ''
          AND sam.file_path NOT LIKE 'Media/.Statuses/%'
        AND {is_grp_g}
        {since_clause}
        {block_limit_clause}
    )

    UNION ALL

    SELECT * FROM (
        -- 1-to-1 chats
        SELECT
            message._id                         AS message_id,
            message.timestamp                   AS timestamp,
            sam.file_path                       AS file_path,
            sam.mimetype                        AS mime_type,
            message.chat_row_id                 AS chat_row_id,
            NULL                                AS chat_subject,
            {one_to_one_sender}                 AS sender,
            message.from_me                     AS key_from_me,
            sam.url                             AS message_url,
            NULL                                AS media_name
        FROM sticker_audio_media sam
        JOIN message ON sam.message_row_id = message._id
        LEFT JOIN chat ON message.chat_row_id = chat._id
        LEFT JOIN jid ON jid._id = chat.jid_row_id
{one_to_one_joins}
        WHERE sam.file_path IS NOT NULL
          AND sam.file_path != ''
          AND sam.file_path NOT LIKE 'Media/.Statuses/%'
        AND NOT {is_grp_c}
        {since_clause}
        {block_limit_clause}
    )
)
{outer_limit_clause}
"""


def has_vcard_support(cursor: sqlite3.Cursor) -> bool:
    """Return True if message_vcard table exists."""
    tables = {row[0] for row in cursor.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    return "message_vcard" in tables


def build_vcard_query(
    limit: int | None,
    since_ms: int | None,
    has_jid_server: bool = True,
    has_jid_raw: bool = True,
    has_account_jid: bool = False,
) -> str:
    """
    Build query to extract vCard contacts from Android msgstore.db.
    Returns:
        message_id   — message._id
        timestamp_ms — message.timestamp
        chat_row_id  — CAST(message.chat_row_id AS TEXT)
        chat_subject — chat.subject for groups, NULL for 1-to-1
        sender       — JID user
        key_from_me  — message.from_me
        contact_name — message.text_data
        vcard_text   — concatenated vCard text(s)
    """
    is_grp_g = _group_pred(has_jid_server, has_jid_raw, "chat", "j_chat")
    is_grp_c = _group_pred(has_jid_server, has_jid_raw, "chat", "jid")
    one_to_one_sender, one_to_one_joins = _one_to_one_sender_sql(
        has_account_jid, has_jid_server, has_jid_raw
    )
    block_limit_clause = f"LIMIT {limit // 2}" if limit else ""
    since_clause = f"AND message.timestamp >= {since_ms}" if since_ms else ""

    return f"""
SELECT * FROM (
    SELECT * FROM (
        -- Group chats
        SELECT
            message._id                         AS message_id,
            message.timestamp                   AS timestamp_ms,
            CAST(message.chat_row_id AS TEXT)   AS chat_row_id,
            COALESCE(chat.subject, '')            AS chat_subject,
            ifnull(jid2.user, jid.user)         AS sender,
            message.from_me                     AS key_from_me,
            message.text_data                   AS contact_name,
            GROUP_CONCAT(message_vcard.vcard, char(10)) AS vcard_text
        FROM message_vcard
        JOIN message ON message_vcard.message_row_id = message._id
        JOIN chat    ON message.chat_row_id          = chat._id
        LEFT JOIN jid AS j_chat ON j_chat._id = chat.jid_row_id
        LEFT JOIN jid ON jid._id = message.sender_jid_row_id
{_jid_map_join("message.sender_jid_row_id", has_jid_server, has_jid_raw)}
        WHERE message.message_type IN (4, 14)
          AND {is_grp_g}
          {since_clause}
        GROUP BY message._id
        {block_limit_clause}
    )

    UNION ALL

    SELECT * FROM (
        -- 1-to-1 chats
        SELECT
            message._id                         AS message_id,
            message.timestamp                   AS timestamp_ms,
            CAST(message.chat_row_id AS TEXT)   AS chat_row_id,
            NULL                                AS chat_subject,
            {one_to_one_sender}                 AS sender,
            message.from_me                     AS key_from_me,
            message.text_data                   AS contact_name,
            GROUP_CONCAT(message_vcard.vcard, char(10)) AS vcard_text
        FROM message_vcard
        JOIN message ON message_vcard.message_row_id = message._id
        JOIN chat    ON message.chat_row_id          = chat._id
        LEFT JOIN jid ON jid._id = chat.jid_row_id
{one_to_one_joins}
        WHERE message.message_type IN (4, 14)
          AND NOT {is_grp_c}
          {since_clause}
        GROUP BY message._id
        {block_limit_clause}
    )
)
ORDER BY timestamp_ms ASC
"""


_KNOWN_ADB_ROW_KEY_RE = re.compile(
    r"(?:^Row:\s+(?:\d+\s+)?|,\s+|^)(display_name|data1|data4|mimetype)="
)
_GENERIC_ADB_ROW_KEY_RE = re.compile(r"([a-zA-Z0-9_]+)=")
_PHONE_SEPARATORS_RE = re.compile(r"[\s\-\(\)\.\+/\u2010-\u2015\u2212]")


def _clean_phone_number(raw: str) -> str:
    """Strip formatting/invisible Unicode chars, normalize decimal digits, and return ASCII digits."""
    without_cf = "".join(ch for ch in raw if unicodedata.category(ch) != "Cf")
    cleaned = _PHONE_SEPARATORS_RE.sub("", without_cf)
    if not cleaned:
        return ""
    digits: list[str] = []
    for ch in cleaned:
        if "0" <= ch <= "9":
            digits.append(ch)
        else:
            try:
                digits.append(str(unicodedata.decimal(ch)))
            except ValueError:
                return ""
    normalized = "".join(digits)
    if normalized.startswith("00"):
        normalized = normalized[2:]
    return normalized


def _parse_adb_row(line: str) -> dict[str, str]:
    """Parse key=value columns from an ADB content query row."""
    matches = list(_KNOWN_ADB_ROW_KEY_RE.finditer(line))
    if not matches:
        matches = list(_GENERIC_ADB_ROW_KEY_RE.finditer(line))
    if not matches:
        return {}
    fields = {}
    for i, m in enumerate(matches):
        key = m.group(1)
        val_start = m.end()
        val_end = matches[i + 1].start() if i + 1 < len(matches) else len(line)
        val = line[val_start:val_end].rstrip(", \r\n")
        fields[key] = val
    return fields


def _parse_delimited_contact(line: str) -> tuple[str, str] | None:
    """Parse a manual contact entry formatted as 'number,name' or 'name: number'."""
    trimmed = line.strip()
    if not trimmed or trimmed.startswith("#"):
        return None
    for delimiter in (",", ":", "\t"):
        if delimiter in trimmed:
            parts = trimmed.split(delimiter, 1)
            p1, p2 = parts[0].strip(), parts[1].strip()
            c1 = _clean_phone_number(p1)
            c2 = _clean_phone_number(p2)
            if c1 and not c2:
                return c1, p2
            if c2 and not c1:
                return c2, p1
            if c1 and c2:
                return c1, p2
    return None


def _read_text_auto_encoding(file_path: str) -> str:
    """Read a text file, handling UTF-16 (LE/BE, with or without BOM) and UTF-8."""
    with open(file_path, "rb") as f:
        raw = f.read()
    if raw.startswith((b"\xff\xfe", b"\xfe\xff")):
        return raw.decode("utf-16", errors="replace")
    if raw.startswith(b"\xef\xbb\xbf"):
        return raw.decode("utf-8-sig", errors="replace")
    sample = raw[:200]
    if b"\x00" in sample:
        # BOM-less UTF-16 places null bytes on odd (LE) or even (BE) indices for ASCII characters
        encoding = "utf-16-le" if sample[1::2].count(0) >= sample[0::2].count(0) else "utf-16-be"
        return raw.decode(encoding, errors="replace")
    return raw.decode("utf-8", errors="replace")


def load_contacts(file_path: str, logger: logging.Logger) -> dict[str, str]:
    """
    Load Android contacts from an ADB-exported contacts file or CSV.
    Returns {phone_number: display_name} — same format as ios_handler.load_ios_contacts.
    """
    if not file_path:
        return {}
    try:
        content = _read_text_auto_encoding(file_path)
    except OSError as e:
        logger.warning(f"Could not read contacts file ({e}); proceeding without names.")
        return {}

    wa_contacts = {}
    phone_contacts = {}

    for line in join_adb_query_rows(content):
        fields = _parse_adb_row(line)
        if fields and "display_name" in fields and ("data1" in fields or "data4" in fields):
            name = fields["display_name"].strip()
            if not name or name in ("NULL", "null"):
                continue
            data1 = fields.get("data1", "").strip()
            data4 = fields.get("data4", "").strip()
            mimetype = fields.get("mimetype", "").strip()

            if data1 in ("NULL", "null"):
                data1 = ""
            if data4 in ("NULL", "null"):
                data4 = ""

            is_wa_profile = (
                "vnd.com.whatsapp" in mimetype or "@s.whatsapp.net" in data1 or "@w4b" in data1
            )
            is_phone = mimetype == "vnd.android.cursor.item/phone_v2"

            if is_wa_profile:
                raw_num = data1.split("@")[0] if "@" in data1 else data1
                clean = _clean_phone_number(raw_num)
                if clean:
                    wa_contacts[clean] = name
            elif is_phone:
                if data4:
                    clean4 = _clean_phone_number(data4)
                    if clean4:
                        phone_contacts[clean4] = name
                if data1 and "@" not in data1:
                    clean1 = _clean_phone_number(data1)
                    if clean1:
                        phone_contacts[clean1] = name
            elif not mimetype:
                # Legacy projection (display_name:data1)
                if "@" in data1:
                    if "@s.whatsapp.net" in data1 or "@w4b" in data1:
                        raw_num = data1.split("@")[0]
                        clean = _clean_phone_number(raw_num)
                        if clean:
                            wa_contacts[clean] = name
                    # Other emails are skipped
                else:
                    clean1 = _clean_phone_number(data1)
                    if clean1:
                        phone_contacts[clean1] = name
        else:
            delimited = _parse_delimited_contact(line)
            if delimited:
                clean_num, name = delimited
                if clean_num and name:
                    phone_contacts[clean_num] = name

    # WhatsApp profiles take precedence over phone contacts
    contacts = {**phone_contacts, **wa_contacts}

    if not contacts:
        logger.warning(
            "Contacts file was read but no WhatsApp contacts were found. "
            "Folder names will show raw phone numbers.\n"
            "  If using --from-adb, check that the device contacts permission is granted."
        )
    else:
        unique_contacts = len({name for name in contacts.values() if name})
        logger.info(
            f"Loaded {len(contacts)} phone number(s) across {unique_contacts} Android contact(s)."
        )
    contacts.setdefault("0", "WhatsApp")
    return contacts


def bridge_local_contacts(
    contacts: dict[str, str], cursor: sqlite3.Cursor, logger: logging.Logger
) -> dict[str, str]:
    """Bridge local-format contact numbers (when Android data4 is NULL) to E.164 WhatsApp JIDs.

    Only unambiguous matches (exactly one jid.user ending with the core national digits,
    with 1 to 4 leading country-code digits) are added. Existing exact matches are untouched.
    """
    if not contacts:
        return contacts

    try:
        jid_cols = {r[1] for r in cursor.execute("PRAGMA table_info(jid)").fetchall()}
        phone_filter = (
            "AND (server = 's.whatsapp.net' OR server IS NULL)" if "server" in jid_cols else ""
        )
        rows = cursor.execute(
            f"SELECT DISTINCT user FROM jid WHERE user IS NOT NULL AND user != '' {phone_filter}"
        ).fetchall()
    except sqlite3.OperationalError as e:
        logger.debug(f"Skipping local contact bridging ({e}).")
        return contacts

    jid_users = {
        str(row[0]).split(":", 1)[0].split(".", 1)[0] for row in rows if row[0] is not None
    }
    jid_by_suffix: dict[str, list[str]] = {}
    for ju in jid_users:
        if ju.isdigit() and len(ju) >= 9:
            max_trim = min(4, len(ju) - 8)
            for trim in range(1, max_trim + 1):
                suf = ju[trim:]
                jid_by_suffix.setdefault(suf, []).append(ju)

    result = dict(contacts)
    bridged = 0
    for num, name in contacts.items():
        if not name or num == "0" or num in jid_users or not num.isdigit():
            continue
        candidate_suffixes: list[str] = []
        if len(num) >= 8:
            candidate_suffixes.append(num)
        if num.startswith("0") and len(num) >= 9:
            candidate_suffixes.append(num[1:])
        matched: set[str] = set()
        for suf in candidate_suffixes:
            matched.update(jid_by_suffix.get(suf, ()))
        if len(matched) == 1:
            target = next(iter(matched))
            if target not in result:
                result[target] = name
                bridged += 1

    if bridged:
        logger.info(
            f"Bridged {bridged} local-format contact number(s) to international WhatsApp JID(s)."
        )
    return result
