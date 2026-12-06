import contextlib
import logging
import os
import sqlite3

from shared.schema_validator import (
    check_wa_schema,
    get_app_version,
)

# ==============================================================================
# ios_handler.py — WhatsApp iOS schema handling
# Knows nothing about the iPhone backup format; handles only WhatsApp DB schema.
# ==============================================================================

# Seconds between 1970-01-01 (Unix epoch) and 2001-01-01 (Apple Core Data epoch)
APPLE_EPOCH_OFFSET = 978307200

ASSOCIATION_TYPE_IOS_HD_PHOTO = 10
ASSOCIATION_TYPE_IOS_HD_VIDEO = 5


def validate_ios_schema(cursor: sqlite3.Cursor, logger: logging.Logger):
    """Abort with a clear error if any required iOS table or column is missing."""
    tool_version = get_app_version()
    result = check_wa_schema(cursor, "ios", tool_version)
    if not result.is_valid:
        logger.error(result.banner)
        raise SystemExit(1)
    logger.info("iOS schema validated.")


def validate_ios_wa_root(wa_root: str, logger: logging.Logger):
    """
    Validate that wa_root is a pre-extracted iOS WhatsApp shared container.
    Checks for the Message/ subdirectory that holds iOS media.
    Used only in pre-extracted mode (--wa_root without --ios_backup).
    """
    if not os.path.isdir(wa_root):
        logger.error(f"--wa-root does not exist or is not a directory: {wa_root}")
        raise SystemExit(1)

    message_dir = os.path.join(wa_root, "Message")
    if not os.path.isdir(message_dir):
        logger.error(
            f"--wa-root has no Message/ subfolder: {wa_root}\n"
            f"  For iOS pre-extracted mode, pass the "
            f"AppDomainGroup-group.net.whatsapp.WhatsApp.shared folder."
        )
        raise SystemExit(1)


def build_ios_group_subjects_query() -> str:
    """
    Lightweight query returning the current subject for every group chat.
    Used to detect renames before processing begins.
    Intentionally unfiltered — rename detection must cover all known groups,
    not just those active since --since.
    """
    return """
        SELECT CAST(cs.Z_PK AS TEXT), cs.ZPARTNERNAME
        FROM ZWACHATSESSION cs
        WHERE cs.ZGROUPINFO IS NOT NULL
          AND cs.ZPARTNERNAME IS NOT NULL
          AND EXISTS (
              SELECT 1
              FROM ZWAMESSAGE m
              JOIN ZWAMEDIAITEM mi ON mi.Z_PK = m.ZMEDIAITEM
              WHERE m.ZCHATSESSION = cs.Z_PK
                AND mi.ZMEDIALOCALPATH IS NOT NULL
                AND mi.ZMEDIALOCALPATH NOT LIKE '%@status%'
          )
    """


def find_ios_ext_db(candidate_dirs: list[str]) -> str | None:
    """Find ExtChatDatabase.sqlite in candidate directories."""
    for d in candidate_dirs:
        if not d:
            continue
        p1 = os.path.join(d, "ExtChatDatabase.sqlite")
        if os.path.isfile(p1):
            return p1
        p2 = os.path.join(d, "Whatsapp Databases", "ExtChatDatabase.sqlite")
        if os.path.isfile(p2):
            return p2
        p3 = os.path.join(d, "ExtChatDB", "ExtChatDatabase.sqlite")
        if os.path.isfile(p3):
            return p3
    return None


def find_ios_call_history_db(candidate_dirs: list[str]) -> str | None:
    """Find CallHistory.sqlite or CallHistory.storedata in candidate directories."""
    subpaths = (
        "CallHistory.sqlite",
        os.path.join("Whatsapp Databases", "CallHistory.sqlite"),
        os.path.join("Library", "CallHistory", "CallHistory.storedata"),
        os.path.join("Library", "CallHistory", "CallHistory.sqlite"),
        os.path.join("CallHistory", "CallHistory.sqlite"),
        "CallHistory.storedata",
    )
    for d in candidate_dirs:
        if not d:
            continue
        for sub in subpaths:
            candidate = os.path.join(d, sub)
            if os.path.isfile(candidate):
                return candidate
    return None


def verify_ios_call_history_db(call_history_path: str, logger: logging.Logger) -> bool:
    """
    Verify that an iOS CallHistory SQLite database exists, is readable,
    passes structural integrity check, and contains the required ZWACDCALLEVENT table.
    """
    if not call_history_path or not os.path.isfile(call_history_path):
        logger.debug(f"CallHistory file does not exist at: {call_history_path}")
        return False

    try:
        with contextlib.closing(sqlite3.connect(call_history_path)) as conn:
            check_row = conn.execute("PRAGMA quick_check").fetchone()
            if not check_row or check_row[0] != "ok":
                logger.warning(
                    f"CallHistory database at '{call_history_path}' failed quick_check: {check_row}"
                )
                return False

            table_row = conn.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='ZWACDCALLEVENT'"
            ).fetchone()
            if not table_row:
                logger.debug(
                    f"CallHistory database at '{call_history_path}' lacks ZWACDCALLEVENT table."
                )
                return False

            logger.info(f"Verified iOS CallHistory database at '{call_history_path}'.")
            return True
    except sqlite3.OperationalError as e:
        logger.warning(f"Could not verify iOS CallHistory database ({e}).")
        return False


def check_ios_hd_association(
    cursor: sqlite3.Cursor, ext_db_path: str | None, logger: logging.Logger
) -> bool:
    """
    Check if ExtChatDatabase is available and has HD media associations (types 10 or 5).
    Attaches the database as 'ext' to the cursor connection if valid.
    """
    if not ext_db_path or not os.path.isfile(ext_db_path):
        return False

    try:
        cursor.execute("ATTACH DATABASE ? AS ext", (ext_db_path,))
        table_row = cursor.execute(
            "SELECT 1 FROM ext.sqlite_master WHERE type='table' AND name='message_parent_association'"
        ).fetchone()
        if not table_row:
            return False

        has_hd = cursor.execute(
            f"SELECT 1 FROM ext.message_parent_association WHERE type IN ({ASSOCIATION_TYPE_IOS_HD_PHOTO}, {ASSOCIATION_TYPE_IOS_HD_VIDEO}) LIMIT 1"
        ).fetchone()
        if has_hd:
            logger.info(
                "Found ExtChatDatabase with HD media associations. HD deduplication enabled."
            )
            return True
        return False
    except sqlite3.OperationalError as e:
        logger.debug(
            f"Could not inspect ExtChatDatabase ({e}); proceeding without HD deduplication."
        )
        return False


def has_ios_column(cursor: sqlite3.Cursor, table_name: str, column_name: str) -> bool:
    """Return True if table_name exists and contains column_name."""
    tables = {row[0] for row in cursor.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    if table_name not in tables:
        return False
    cols = {row[1] for row in cursor.execute(f"PRAGMA table_info({table_name})")}
    return column_name in cols


def get_ios_schema_features(cursor: sqlite3.Cursor) -> tuple[bool, bool, bool, bool]:
    """Return (has_thumb, has_msg_type, has_vcard, has_text) from cursor schema."""
    has_thumb = has_ios_column(cursor, "ZWAMEDIAITEM", "ZXMPPTHUMBPATH")
    has_msg_type = has_ios_column(cursor, "ZWAMESSAGE", "ZMESSAGETYPE")
    has_vcard = has_ios_column(cursor, "ZWAMEDIAITEM", "ZVCARDSTRING")
    has_text = has_ios_column(cursor, "ZWAMESSAGE", "ZTEXT")
    return has_thumb, has_msg_type, has_vcard, has_text


def has_ios_thumb_support(cursor: sqlite3.Cursor) -> bool:
    """Return True if ZWAMEDIAITEM table exists and has ZXMPPTHUMBPATH column."""
    return has_ios_column(cursor, "ZWAMEDIAITEM", "ZXMPPTHUMBPATH")


def has_ios_link_thumbnails_support(cursor: sqlite3.Cursor) -> bool:
    """Return True if ChatStorage.sqlite contains ZWAMESSAGEDATAITEM or ZWAMEDIAITEM with thumbnail paths."""
    has_mdi = has_ios_column(cursor, "ZWAMESSAGEDATAITEM", "ZTHUMBNAILPATH")
    has_xmpp = has_ios_column(cursor, "ZWAMEDIAITEM", "ZXMPPTHUMBPATH")
    return has_mdi or has_xmpp


def build_ios_link_thumbnails_query(cursor: sqlite3.Cursor, since_ms: int | None) -> str:
    """
    Build query to extract distinct link thumbnail candidate paths from ChatStorage.sqlite.
    Returns:
        message_id   — ZWAMESSAGE.Z_PK
        timestamp_ms — Unix epoch milliseconds
        thumb_path   — relative file path formatted as 'Message/Media/...'
    """
    has_mdi = has_ios_column(cursor, "ZWAMESSAGEDATAITEM", "ZTHUMBNAILPATH")
    has_xmpp = has_ios_column(cursor, "ZWAMEDIAITEM", "ZXMPPTHUMBPATH")

    if since_ms is not None:
        ios_since = (since_ms / 1000.0) - APPLE_EPOCH_OFFSET
        since_clause = f"AND m.ZMESSAGEDATE >= {ios_since}"
    else:
        since_clause = ""

    unions: list[str] = []
    if has_mdi:
        unions.append(f"""
        SELECT
            m.Z_PK AS message_id,
            CAST((m.ZMESSAGEDATE + {APPLE_EPOCH_OFFSET}) * 1000 AS INTEGER) AS timestamp_ms,
            CASE
                WHEN mdi.ZTHUMBNAILPATH LIKE 'Message/%' THEN mdi.ZTHUMBNAILPATH
                ELSE 'Message/' || mdi.ZTHUMBNAILPATH
            END AS thumb_path
        FROM ZWAMESSAGEDATAITEM mdi
        JOIN ZWAMESSAGE m ON m.Z_PK = mdi.ZMESSAGE
        WHERE mdi.ZTHUMBNAILPATH IS NOT NULL
          AND mdi.ZTHUMBNAILPATH != ''
          {since_clause}
        """)

    if has_xmpp:
        unions.append(f"""
        SELECT
            m.Z_PK AS message_id,
            CAST((m.ZMESSAGEDATE + {APPLE_EPOCH_OFFSET}) * 1000 AS INTEGER) AS timestamp_ms,
            CASE
                WHEN mi.ZXMPPTHUMBPATH LIKE 'Message/%' THEN mi.ZXMPPTHUMBPATH
                ELSE 'Message/' || mi.ZXMPPTHUMBPATH
            END AS thumb_path
        FROM ZWAMESSAGE m
        JOIN ZWAMEDIAITEM mi ON mi.Z_PK = m.ZMEDIAITEM
        WHERE m.ZMESSAGETYPE = 7
          AND mi.ZXMPPTHUMBPATH IS NOT NULL
          AND mi.ZXMPPTHUMBPATH != ''
          {since_clause}
        """)

    if not unions:
        return "SELECT NULL AS message_id, NULL AS timestamp_ms, NULL AS thumb_path WHERE 0"

    return f"SELECT MIN(message_id) AS message_id, MAX(timestamp_ms) AS timestamp_ms, thumb_path FROM ({' UNION ALL '.join(unions)}) WHERE thumb_path IS NOT NULL GROUP BY thumb_path"


def build_ios_query(
    limit: int | None,
    since_ms: int | None,
    hd_dedup: bool,
    has_thumb: bool,
    has_msg_type: bool,
    has_vcard: bool,
    has_text: bool,
) -> str:
    """
    Main iOS media extraction query. Returns the same 10 columns as the Android
    query so process_rows() is unchanged, with an optional 11th column for thumb_path.

    Columns:
        message_id   — ZWAMESSAGE.Z_PK
        timestamp_ms — (ZMESSAGEDATE + 978307200) * 1000 as Unix epoch ms
        file_path    — 'Message/' || ZMEDIALOCALPATH  (matches Manifest.db relativePath)
        mime_type    — ZWAMEDIAITEM.ZVCARDSTRING or derived from ZMESSAGETYPE
        chat_row_id  — ZWACHATSESSION.Z_PK cast to text
        chat_subject — ZPARTNERNAME for groups, NULL for 1-to-1
        sender       — phone number stripped from JID
        key_from_me  — ZWAMESSAGE.ZISFROMME
        message_url  — ZWAMEDIAITEM.ZMEDIAURL
        media_name   — ZWAMESSAGE.ZTEXT / ZWAMEDIAITEM.ZTITLE (original filename for documents)
        thumb_path   — 'Message/' || ZXMPPTHUMBPATH (optional 11th column)
    """
    block_limit_clause = f"LIMIT {limit // 2}" if limit else ""
    if since_ms is not None:
        ios_since = (since_ms / 1000.0) - APPLE_EPOCH_OFFSET
        since_clause = f"AND m.ZMESSAGEDATE >= {ios_since}"
    else:
        since_clause = ""

    hd_cte = (
        f"""WITH hd_parents AS (
    SELECT mpa.parent_stanza_id AS stanza_id
    FROM ext.message_parent_association mpa
    JOIN ZWAMESSAGE m_hd ON m_hd.ZSTANZAID = mpa.stanza_id
    JOIN ZWAMEDIAITEM mi_hd ON mi_hd.Z_PK = m_hd.ZMEDIAITEM
    WHERE mpa.parent_stanza_id IS NOT NULL
      AND mpa.type IN ({ASSOCIATION_TYPE_IOS_HD_PHOTO}, {ASSOCIATION_TYPE_IOS_HD_VIDEO})
      AND mi_hd.ZMEDIALOCALPATH IS NOT NULL
)
"""
        if hd_dedup
        else ""
    )
    hd_dedup_clause = (
        "AND (m.ZSTANZAID IS NULL OR m.ZSTANZAID NOT IN (SELECT stanza_id FROM hd_parents))"
        if hd_dedup
        else ""
    )

    thumb_col = (
        ",\n            CASE WHEN mi.ZXMPPTHUMBPATH IS NOT NULL THEN 'Message/' || mi.ZXMPPTHUMBPATH ELSE NULL END AS thumb_path"
        if has_thumb
        else ""
    )
    thumb_filter = "OR mi.ZXMPPTHUMBPATH IS NOT NULL" if has_thumb else ""
    file_path_expr = "CASE WHEN mi.ZMEDIALOCALPATH IS NOT NULL THEN 'Message/' || mi.ZMEDIALOCALPATH ELSE NULL END AS file_path"

    if has_msg_type and has_vcard:
        mime_type_expr = """CASE
                 WHEN mi.ZVCARDSTRING IS NOT NULL AND mi.ZVCARDSTRING != '' THEN mi.ZVCARDSTRING
                 WHEN m.ZMESSAGETYPE IN (1, 38) THEN 'image/jpeg'
                 WHEN m.ZMESSAGETYPE IN (3, 53) THEN 'audio/ogg'
                 WHEN m.ZMESSAGETYPE IN (2, 39, 54) THEN 'video/mp4'
                 WHEN m.ZMESSAGETYPE = 11 THEN 'image/gif'
                 WHEN m.ZMESSAGETYPE = 15 THEN 'image/webp'
                 ELSE 'application/octet-stream' END AS mime_type"""
    elif has_msg_type:
        mime_type_expr = """CASE
                 WHEN m.ZMESSAGETYPE IN (1, 38) THEN 'image/jpeg'
                 WHEN m.ZMESSAGETYPE IN (3, 53) THEN 'audio/ogg'
                 WHEN m.ZMESSAGETYPE IN (2, 39, 54) THEN 'video/mp4'
                 WHEN m.ZMESSAGETYPE = 11 THEN 'image/gif'
                 WHEN m.ZMESSAGETYPE = 15 THEN 'image/webp'
                 ELSE 'application/octet-stream' END AS mime_type"""
    elif has_vcard:
        mime_type_expr = """CASE
                 WHEN mi.ZVCARDSTRING IS NOT NULL AND mi.ZVCARDSTRING != '' THEN mi.ZVCARDSTRING
                 ELSE NULL END AS mime_type"""
    else:
        mime_type_expr = (
            "NULL                                                           AS mime_type"
        )

    if has_msg_type and has_text:
        media_name_expr = """CASE
                 WHEN m.ZMESSAGETYPE = 8 OR mi.ZMEDIALOCALPATH LIKE '%Documents%'
                 THEN COALESCE(NULLIF(m.ZTEXT, ''), NULLIF(mi.ZTITLE, ''))
                 ELSE NULL END AS media_name"""
    elif has_msg_type:
        media_name_expr = """CASE
                 WHEN m.ZMESSAGETYPE = 8 OR mi.ZMEDIALOCALPATH LIKE '%Documents%'
                 THEN mi.ZTITLE
                 ELSE NULL END AS media_name"""
    elif has_text:
        media_name_expr = (
            "COALESCE(NULLIF(m.ZTEXT, ''), NULLIF(mi.ZTITLE, ''))          AS media_name"
        )
    else:
        media_name_expr = (
            "mi.ZTITLE                                                      AS media_name"
        )

    if has_msg_type:
        msg_type_filter = "AND m.ZMESSAGETYPE IN (1, 2, 3, 8, 11, 15, 38, 39, 54)"
        media_filter = "AND (mi.ZMEDIALOCALPATH NOT LIKE '%@status%' OR mi.ZMEDIALOCALPATH IS NULL)"
    else:
        msg_type_filter = ""
        media_filter = f"""AND (
              (mi.ZMEDIALOCALPATH IS NOT NULL AND mi.ZMEDIALOCALPATH NOT LIKE '%@status%')
              {thumb_filter}
          )"""

    if limit:
        return f"""{hd_cte}
SELECT * FROM (
    SELECT * FROM (
        -- Group chats
        SELECT
            m.Z_PK                                                         AS message_id,
            CAST((m.ZMESSAGEDATE + {APPLE_EPOCH_OFFSET}) * 1000 AS INTEGER) AS timestamp_ms,
            {file_path_expr},
            {mime_type_expr},
            CAST(cs.Z_PK AS TEXT)                                          AS chat_row_id,
            cs.ZPARTNERNAME                                                AS chat_subject,
            CASE
                 WHEN gm.ZMEMBERJID IS NOT NULL AND INSTR(gm.ZMEMBERJID, '@') > 0
                 THEN SUBSTR(gm.ZMEMBERJID, 1, INSTR(gm.ZMEMBERJID, '@') - 1)
                 WHEN gm.ZMEMBERJID IS NOT NULL
                 THEN gm.ZMEMBERJID
                 ELSE m.ZPUSHNAME END                                      AS sender,
            m.ZISFROMME                                                    AS key_from_me,
            mi.ZMEDIAURL                                                   AS message_url,
            {media_name_expr}{thumb_col}
        FROM ZWAMESSAGE m
        JOIN ZWACHATSESSION cs ON cs.Z_PK = m.ZCHATSESSION
        JOIN ZWAMEDIAITEM   mi ON mi.Z_PK = m.ZMEDIAITEM
        LEFT JOIN ZWAGROUPMEMBER gm ON gm.Z_PK = m.ZGROUPMEMBER
        WHERE cs.ZGROUPINFO IS NOT NULL
          AND cs.ZPARTNERNAME IS NOT NULL
          {msg_type_filter}
          {media_filter}
          {since_clause}
          {hd_dedup_clause}
        {block_limit_clause}
    )

    UNION ALL

    SELECT * FROM (
        -- 1-to-1 chats
        SELECT
            m.Z_PK                                                         AS message_id,
            CAST((m.ZMESSAGEDATE + {APPLE_EPOCH_OFFSET}) * 1000 AS INTEGER) AS timestamp_ms,
            {file_path_expr},
            {mime_type_expr},
            CAST(cs.Z_PK AS TEXT)                                          AS chat_row_id,
            NULL                                                           AS chat_subject,
            CASE WHEN INSTR(cs.ZCONTACTJID, '@') > 0
                 THEN SUBSTR(cs.ZCONTACTJID, 1, INSTR(cs.ZCONTACTJID, '@') - 1)
                 ELSE cs.ZCONTACTJID END                                    AS sender,
            m.ZISFROMME                                                    AS key_from_me,
            mi.ZMEDIAURL                                                   AS message_url,
            {media_name_expr}{thumb_col}
        FROM ZWAMESSAGE m
        JOIN ZWACHATSESSION cs ON cs.Z_PK = m.ZCHATSESSION
        JOIN ZWAMEDIAITEM   mi ON mi.Z_PK = m.ZMEDIAITEM
        WHERE cs.ZGROUPINFO IS NULL
          {msg_type_filter}
          {media_filter}
          {since_clause}
          {hd_dedup_clause}
        {block_limit_clause}
    )
)
"""

    return f"""{hd_cte}
SELECT
    m.Z_PK                                                         AS message_id,
    CAST((m.ZMESSAGEDATE + {APPLE_EPOCH_OFFSET}) * 1000 AS INTEGER) AS timestamp_ms,
    {file_path_expr},
    {mime_type_expr},
    CAST(cs.Z_PK AS TEXT)                                          AS chat_row_id,
    CASE WHEN cs.ZGROUPINFO IS NOT NULL THEN cs.ZPARTNERNAME ELSE NULL END AS chat_subject,
    CASE
         WHEN cs.ZGROUPINFO IS NOT NULL THEN
             CASE
                 WHEN gm.ZMEMBERJID IS NOT NULL AND INSTR(gm.ZMEMBERJID, '@') > 0
                 THEN SUBSTR(gm.ZMEMBERJID, 1, INSTR(gm.ZMEMBERJID, '@') - 1)
                 WHEN gm.ZMEMBERJID IS NOT NULL
                 THEN gm.ZMEMBERJID
                 ELSE m.ZPUSHNAME END
         ELSE
             CASE WHEN INSTR(cs.ZCONTACTJID, '@') > 0
                  THEN SUBSTR(cs.ZCONTACTJID, 1, INSTR(cs.ZCONTACTJID, '@') - 1)
                  ELSE cs.ZCONTACTJID END
    END                                                            AS sender,
    m.ZISFROMME                                                    AS key_from_me,
    mi.ZMEDIAURL                                                   AS message_url,
    {media_name_expr}{thumb_col}
FROM ZWAMESSAGE m
JOIN ZWACHATSESSION cs ON cs.Z_PK = m.ZCHATSESSION
JOIN ZWAMEDIAITEM   mi ON mi.Z_PK = m.ZMEDIAITEM
LEFT JOIN ZWAGROUPMEMBER gm ON gm.Z_PK = m.ZGROUPMEMBER
WHERE (cs.ZGROUPINFO IS NULL OR cs.ZPARTNERNAME IS NOT NULL)
  {msg_type_filter}
  {media_filter}
  {since_clause}
  {hd_dedup_clause}
"""


def has_ios_vcard_support(cursor: sqlite3.Cursor) -> bool:
    """Return True if ZWAMEDIAITEM table exists and has ZVCARDSTRING column."""
    tables = {row[0] for row in cursor.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    if "ZWAMEDIAITEM" not in tables:
        return False
    cols = {row[1] for row in cursor.execute("PRAGMA table_info(ZWAMEDIAITEM)")}
    return "ZVCARDSTRING" in cols


def build_ios_vcard_query(limit: int | None, since_ms: int | None) -> str:
    """
    Build query to extract vCard contacts from iOS ChatStorage.sqlite.
    Returns:
        message_id   — ZWAMESSAGE.Z_PK
        timestamp_ms — Unix epoch ms
        chat_row_id  — CAST(cs.Z_PK AS TEXT)
        chat_subject — cs.ZPARTNERNAME for groups, NULL for 1-to-1
        sender       — phone number stripped from JID
        key_from_me  — m.ZISFROMME
        contact_name — mi.ZVCARDNAME
        vcard_text   — mi.ZVCARDSTRING
    """
    block_limit_clause = f"LIMIT {limit // 2}" if limit else ""
    if since_ms is not None:
        ios_since = (since_ms / 1000.0) - APPLE_EPOCH_OFFSET
        since_clause = f"AND m.ZMESSAGEDATE >= {ios_since}"
    else:
        since_clause = ""

    return f"""
SELECT * FROM (
    SELECT * FROM (
        -- Group chats
        SELECT
            m.Z_PK                                                         AS message_id,
            CAST((m.ZMESSAGEDATE + {APPLE_EPOCH_OFFSET}) * 1000 AS INTEGER) AS timestamp_ms,
            CAST(cs.Z_PK AS TEXT)                                          AS chat_row_id,
            cs.ZPARTNERNAME                                                AS chat_subject,
            CASE
                 WHEN gm.ZMEMBERJID IS NOT NULL AND INSTR(gm.ZMEMBERJID, '@') > 0
                 THEN SUBSTR(gm.ZMEMBERJID, 1, INSTR(gm.ZMEMBERJID, '@') - 1)
                 WHEN gm.ZMEMBERJID IS NOT NULL
                 THEN gm.ZMEMBERJID
                 ELSE m.ZPUSHNAME END                                      AS sender,
            m.ZISFROMME                                                    AS key_from_me,
            mi.ZVCARDNAME                                                  AS contact_name,
            mi.ZVCARDSTRING                                                AS vcard_text
        FROM ZWAMESSAGE m
        JOIN ZWACHATSESSION cs ON cs.Z_PK = m.ZCHATSESSION
        JOIN ZWAMEDIAITEM   mi ON mi.Z_PK = m.ZMEDIAITEM
        LEFT JOIN ZWAGROUPMEMBER gm ON gm.Z_PK = m.ZGROUPMEMBER
        WHERE m.ZMESSAGETYPE = 4
          AND cs.ZGROUPINFO IS NOT NULL
          AND mi.ZVCARDSTRING IS NOT NULL AND mi.ZVCARDSTRING != ''
          {since_clause}
        {block_limit_clause}
    )

    UNION ALL

    SELECT * FROM (
        -- 1-to-1 chats
        SELECT
            m.Z_PK                                                         AS message_id,
            CAST((m.ZMESSAGEDATE + {APPLE_EPOCH_OFFSET}) * 1000 AS INTEGER) AS timestamp_ms,
            CAST(cs.Z_PK AS TEXT)                                          AS chat_row_id,
            NULL                                                           AS chat_subject,
            CASE
                 WHEN cs.ZCONTACTJID IS NOT NULL AND INSTR(cs.ZCONTACTJID, '@') > 0
                 THEN SUBSTR(cs.ZCONTACTJID, 1, INSTR(cs.ZCONTACTJID, '@') - 1)
                 WHEN cs.ZCONTACTJID IS NOT NULL
                 THEN cs.ZCONTACTJID
                 ELSE m.ZPUSHNAME END                                      AS sender,
            m.ZISFROMME                                                    AS key_from_me,
            mi.ZVCARDNAME                                                  AS contact_name,
            mi.ZVCARDSTRING                                                AS vcard_text
        FROM ZWAMESSAGE m
        JOIN ZWACHATSESSION cs ON cs.Z_PK = m.ZCHATSESSION
        JOIN ZWAMEDIAITEM   mi ON mi.Z_PK = m.ZMEDIAITEM
        WHERE m.ZMESSAGETYPE = 4
          AND cs.ZGROUPINFO IS NULL
          AND mi.ZVCARDSTRING IS NOT NULL AND mi.ZVCARDSTRING != ''
          {since_clause}
        {block_limit_clause}
    )
)
ORDER BY timestamp_ms ASC
"""


def build_ios_number_map(cursor: sqlite3.Cursor, logger: logging.Logger) -> dict[str, str]:
    """
    Build a map of old_number -> new_number for contacts that changed their
    WhatsApp number. Uses ZCONTACTABID session grouping: when a contact changes
    their number, WhatsApp creates a new session sharing the same ZCONTACTABID.
    Ordering by ZLASTMESSAGEDATE gives the old -> new direction.

    Only ZCONTACTABID values shared by exactly 2 sessions are considered — the
    clean "one person changed their number once" case. Groups of 3+ sessions
    sharing the same ZCONTACTABID are skipped to avoid misrouting media from
    unrelated contacts whose address book entries were merged.

    Best-effort: only covers contacts present in the device address book.
    Contacts without an address book entry (ZCONTACTABID = NULL) are not
    consolidated — they appear as separate folders.

    Chains are resolved: A->B->C becomes A->C.
    """
    try:
        cursor.execute("""
            SELECT
                CASE WHEN INSTR(cs_old.ZCONTACTJID, '@') > 0
                     THEN SUBSTR(cs_old.ZCONTACTJID, 1, INSTR(cs_old.ZCONTACTJID, '@') - 1)
                     ELSE cs_old.ZCONTACTJID END,
                CASE WHEN INSTR(cs_new.ZCONTACTJID, '@') > 0
                     THEN SUBSTR(cs_new.ZCONTACTJID, 1, INSTR(cs_new.ZCONTACTJID, '@') - 1)
                     ELSE cs_new.ZCONTACTJID END
            FROM ZWACHATSESSION cs_old
            JOIN ZWACHATSESSION cs_new
              ON  cs_old.ZCONTACTABID = cs_new.ZCONTACTABID
              AND cs_old.ZCONTACTJID  != cs_new.ZCONTACTJID
              AND cs_old.ZLASTMESSAGEDATE < cs_new.ZLASTMESSAGEDATE
            WHERE cs_old.ZCONTACTABID IS NOT NULL
              AND cs_old.ZGROUPINFO IS NULL
              AND cs_new.ZGROUPINFO IS NULL
              AND cs_old.ZCONTACTABID IN (
                  SELECT ZCONTACTABID
                  FROM ZWACHATSESSION
                  WHERE ZCONTACTABID IS NOT NULL
                    AND ZGROUPINFO IS NULL
                  GROUP BY ZCONTACTABID
                  HAVING COUNT(*) = 2
              )
        """)
        raw_pairs = cursor.fetchall()
    except sqlite3.OperationalError as e:
        logger.warning(f"iOS number-change query unavailable ({e}); skipping consolidation.")
        raw_pairs = []

    direct = {old: new for old, new in raw_pairs if old and new}
    try:
        cs_cols = {r[1] for r in cursor.execute("PRAGMA table_info(ZWACHATSESSION)").fetchall()}
        if "ZCONTACTIDENTIFIER" in cs_cols:
            lid_pairs = cursor.execute("""
                SELECT
                    CASE WHEN INSTR(ZCONTACTJID, '@') > 0
                         THEN SUBSTR(ZCONTACTJID, 1, INSTR(ZCONTACTJID, '@') - 1)
                         ELSE ZCONTACTJID END,
                    CASE WHEN INSTR(ZCONTACTIDENTIFIER, '@') > 0
                         THEN SUBSTR(ZCONTACTIDENTIFIER, 1, INSTR(ZCONTACTIDENTIFIER, '@') - 1)
                         ELSE ZCONTACTIDENTIFIER END
                FROM ZWACHATSESSION
                WHERE ZCONTACTJID LIKE '%@lid'
                  AND ZCONTACTIDENTIFIER LIKE '%@s.whatsapp.net'
            """).fetchall()
            for lid, phone in lid_pairs:
                if lid and phone:
                    direct[lid] = phone

            lid_pairs_inv = cursor.execute("""
                SELECT
                    CASE WHEN INSTR(ZCONTACTIDENTIFIER, '@') > 0
                         THEN SUBSTR(ZCONTACTIDENTIFIER, 1, INSTR(ZCONTACTIDENTIFIER, '@') - 1)
                         ELSE ZCONTACTIDENTIFIER END,
                    CASE WHEN INSTR(ZCONTACTJID, '@') > 0
                         THEN SUBSTR(ZCONTACTJID, 1, INSTR(ZCONTACTJID, '@') - 1)
                         ELSE ZCONTACTJID END
                FROM ZWACHATSESSION
                WHERE ZCONTACTJID LIKE '%@s.whatsapp.net'
                  AND ZCONTACTIDENTIFIER LIKE '%@lid'
            """).fetchall()
            for lid, phone in lid_pairs_inv:
                if lid and phone:
                    direct[lid] = phone
    except sqlite3.OperationalError as e:
        logger.debug(f"ZCONTACTIDENTIFIER LID mapping query unavailable ({e}); skipping.")

    if not direct:
        return {}

    cyclic: set[str] = set()

    def resolve(number, visited=None):
        if visited is None:
            visited = set()
        if number in visited:
            cyclic.add(number)
            return number
        visited.add(number)
        if number in direct:
            return resolve(direct[number], visited)
        return number

    consolidated = {old: resolve(old) for old in direct}
    if cyclic:
        logger.debug(f"iOS number change chains: {len(cyclic)} cycle(s) ignored.")
    logger.info(
        f"iOS number consolidation map built: {len(consolidated)} "
        f"old number(s) mapped to current numbers."
    )
    return consolidated


def build_ios_pushname_map(cursor: sqlite3.Cursor, logger: logging.Logger) -> dict[str, str]:
    """
    Build a {jid_prefix: pushname} map from ZWAPROFILEPUSHNAME.
    Used as a fallback for contacts not in ContactsV2.sqlite — e.g. group
    members who are not saved in the device address book.
    """
    try:
        rows = cursor.execute(
            "SELECT ZJID, ZPUSHNAME FROM ZWAPROFILEPUSHNAME "
            "WHERE ZJID IS NOT NULL AND ZPUSHNAME IS NOT NULL"
        ).fetchall()
    except sqlite3.OperationalError as e:
        logger.debug(f"ZWAPROFILEPUSHNAME unavailable ({e}); skipping push names.")
        return {}

    result = {}
    for jid, name in rows:
        prefix = jid.split("@")[0] if "@" in jid else jid
        if prefix:
            result[prefix] = name
    logger.debug(f"iOS push name map: {len(result)} entries.")
    return result


def load_ios_contacts(sqlite_path: str, logger: logging.Logger) -> dict[str, str]:
    """
    Load WhatsApp contacts from ContactsV2.sqlite.
    Returns {phone_number: display_name} — same format as Android contacts dict.
    Phone numbers are stripped from JIDs (e.g. '393357214425@s.whatsapp.net' -> '393357214425').
    """
    if not sqlite_path:
        return {}

    if not os.path.isfile(sqlite_path):
        logger.warning(f"iOS contacts file not found: {sqlite_path}")
        return {}

    try:
        with contextlib.closing(sqlite3.connect(sqlite_path)) as conn:
            cols = {
                r[1] for r in conn.execute("PRAGMA table_info(ZWAADDRESSBOOKCONTACT)").fetchall()
            }
            rows = conn.execute("""
                SELECT SUBSTR(ZWHATSAPPID, 1, INSTR(ZWHATSAPPID, '@') - 1),
                       ZFULLNAME
                FROM ZWAADDRESSBOOKCONTACT
                WHERE ZWHATSAPPID LIKE '%@s.whatsapp.net'
                  AND ZFULLNAME IS NOT NULL
            """).fetchall()
            contacts = {number: name for number, name in rows if number}

            if "ZLID" in cols:
                lid_rows = conn.execute("""
                    SELECT SUBSTR(ZLID, 1, INSTR(ZLID, '@') - 1),
                           ZFULLNAME
                    FROM ZWAADDRESSBOOKCONTACT
                    WHERE ZLID LIKE '%@lid'
                      AND ZFULLNAME IS NOT NULL
                """).fetchall()
                for lid, name in lid_rows:
                    if lid and name:
                        contacts.setdefault(lid, name)
    except sqlite3.OperationalError as e:
        logger.warning(f"Could not read iOS contacts ({e}); proceeding without names.")
        return {}
    unique_contacts = len({name for name in contacts.values() if name})
    logger.info(f"Loaded {len(contacts)} phone number(s) across {unique_contacts} iOS contact(s).")
    contacts.setdefault("0", "WhatsApp")
    return contacts


def load_ios_lid_map(sqlite_path: str, logger: logging.Logger) -> dict[str, str]:
    """
    Load LID -> phone_number mapping from ContactsV2.sqlite (ZWAADDRESSBOOKCONTACT).
    Returns {lid_prefix: phone_number}.
    """
    if not sqlite_path or not os.path.isfile(sqlite_path):
        return {}

    try:
        with contextlib.closing(sqlite3.connect(sqlite_path)) as conn:
            cols = {
                r[1] for r in conn.execute("PRAGMA table_info(ZWAADDRESSBOOKCONTACT)").fetchall()
            }
            if "ZLID" not in cols or "ZWHATSAPPID" not in cols:
                return {}
            rows = conn.execute("""
                SELECT SUBSTR(ZLID, 1, INSTR(ZLID, '@') - 1),
                       SUBSTR(ZWHATSAPPID, 1, INSTR(ZWHATSAPPID, '@') - 1)
                FROM ZWAADDRESSBOOKCONTACT
                WHERE ZLID LIKE '%@lid'
                  AND ZWHATSAPPID LIKE '%@s.whatsapp.net'
            """).fetchall()
            return {lid: phone for lid, phone in rows if lid and phone}
    except sqlite3.OperationalError as e:
        logger.debug(f"Could not read iOS ContactsV2 LID mapping ({e}).")
        return {}


def _format_abperson_name(row: tuple) -> str | None:
    """Build a display name from an ABPerson row, matching iOS Contacts precedence."""
    first, middle, last, prefix, suffix, org, display_name, composite_fallback = row
    if display_name and str(display_name).strip():
        return str(display_name).strip()
    if composite_fallback and str(composite_fallback).strip():
        return str(composite_fallback).strip()
    parts = [
        str(p).strip()
        for p in (prefix, first, middle, last, suffix)
        if p is not None and str(p).strip()
    ]
    if parts:
        return " ".join(parts)
    if org and str(org).strip():
        return str(org).strip()
    return None


def load_ios_address_book_contacts(sqlite_path: str, logger: logging.Logger) -> dict[str, str]:
    """Load saved contact names keyed by normalized phone digits from ``AddressBook.sqlitedb``."""
    if not sqlite_path or not os.path.isfile(sqlite_path):
        return {}

    contacts: dict[str, str] = {}
    try:
        with contextlib.closing(sqlite3.connect(f"file:{sqlite_path}?mode=ro", uri=True)) as conn:
            tables = {
                r[0]
                for r in conn.execute(
                    "SELECT name FROM sqlite_master WHERE type = 'table'"
                ).fetchall()
            }
            if "ABPerson" not in tables or "ABMultiValue" not in tables:
                return {}

            link_preferred: dict[int, int] = {}
            if "ABPersonLink" in tables:
                for link_id, pref_id in conn.execute(
                    "SELECT ROWID, PreferredNamePersonID FROM ABPersonLink WHERE PreferredNamePersonID > 0"
                ).fetchall():
                    link_preferred[link_id] = pref_id

            person_names: dict[int, str] = {}
            person_links: dict[int, int] = {}
            for row in conn.execute(
                """
                SELECT ROWID, First, Middle, Last, Prefix, Suffix, Organization,
                       DisplayName, CompositeNameFallback, PersonLink
                FROM ABPerson
                """
            ).fetchall():
                rowid = row[0]
                person_link = row[9]
                name = _format_abperson_name(row[1:9])
                if name:
                    person_names[rowid] = name
                if person_link is not None and person_link > 0:
                    person_links[rowid] = person_link

            for record_id, raw_phone in conn.execute(
                "SELECT record_id, value FROM ABMultiValue WHERE property = 3 AND value IS NOT NULL"
            ).fetchall():
                if record_id is None:
                    continue
                target_id = link_preferred.get(person_links.get(record_id, -1), record_id)
                name = person_names.get(target_id) or person_names.get(record_id)
                if not name:
                    continue
                digits = "".join(ch for ch in str(raw_phone) if ch.isdigit())
                if len(digits) < 5:
                    continue
                contacts.setdefault(digits, name)
    except sqlite3.Error as e:
        logger.warning(
            f"Could not read AddressBook.sqlitedb ({e}); proceeding without system names."
        )
        return {}

    unique_contacts = len({name for name in contacts.values() if name})
    logger.info(
        f"Loaded {len(contacts)} phone number(s) across {unique_contacts} system AddressBook contact(s)."
    )
    return contacts


def load_ios_lid_db_map(sqlite_path: str, logger: logging.Logger) -> dict[str, str]:
    """Load LID -> phone_number mapping from ``LID.sqlite`` (``ZWAZACCOUNT``)."""
    if not sqlite_path or not os.path.isfile(sqlite_path):
        return {}
    try:
        with contextlib.closing(sqlite3.connect(f"file:{sqlite_path}?mode=ro", uri=True)) as conn:
            cols = {r[1] for r in conn.execute("PRAGMA table_info(ZWAZACCOUNT)").fetchall()}
            if "ZIDENTIFIER" not in cols or "ZPHONENUMBER" not in cols:
                return {}
            rows = conn.execute(
                """
                SELECT ZIDENTIFIER, ZPHONENUMBER
                FROM ZWAZACCOUNT
                WHERE ZIDENTIFIER IS NOT NULL AND ZPHONENUMBER IS NOT NULL
                """
            ).fetchall()
            mapping: dict[str, str] = {}
            for ident, phone in rows:
                lid = str(ident).split("@", 1)[0].strip()
                digits = "".join(ch for ch in str(phone) if ch.isdigit())
                if lid and digits:
                    mapping[lid] = digits
            return mapping
    except sqlite3.Error as e:
        logger.debug(f"Could not read LID.sqlite mapping ({e}).")
        return {}
