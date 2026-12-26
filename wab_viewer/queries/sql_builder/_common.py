"""Shared SQL expression helpers, epoch converters, and chat-filter builders."""

from __future__ import annotations

import sqlite3

from ...db_cache import _ensure_jid_map_resolved

_APPLE_EPOCH_OFFSET = 978307200.0


def android_is_group_pred(
    has_jid_server: bool,
    has_jid_raw_string: bool,
    chat_alias: str,
    jid_alias: str,
) -> str:
    """Return parenthesized non-NULL SQL predicate matching an Android group chat."""
    parts = [f"{chat_alias}.subject IS NOT NULL"]
    if has_jid_server:
        parts.append(f"COALESCE({jid_alias}.server, '') = 'g.us'")
    if has_jid_raw_string:
        parts.append(f"COALESCE({jid_alias}.raw_string, '') LIKE '%@g.us'")
    return f"({' OR '.join(parts)})"


def ios_apple_lower_bound(ms_val: int, inclusive: bool) -> tuple[str, float]:
    """Return ``(SQLite operator, Apple CoreData timestamp)`` for a Unix-ms lower bound."""
    adj_ms = ms_val if inclusive else ms_val + 1
    return ">=", (adj_ms / 1000.0) - _APPLE_EPOCH_OFFSET


def ios_apple_upper_bound(ms_val: int, inclusive: bool) -> tuple[str, float]:
    """Return ``(SQLite operator, Apple CoreData timestamp)`` for a Unix-ms upper bound."""
    adj_ms = ms_val + 1 if inclusive else ms_val
    return "<", (adj_ms / 1000.0) - _APPLE_EPOCH_OFFSET


def _clean_user_sql(col_expr: str) -> str:
    """Return SQL expression stripping multi-device ':device' and '.agent' suffixes from a JID user string."""
    return (
        f"CASE "
        f"WHEN INSTR({col_expr}, ':') > 0 AND INSTR(SUBSTR({col_expr}, 1, INSTR({col_expr}, ':') - 1), '.') > 0 "
        f"THEN SUBSTR({col_expr}, 1, INSTR(SUBSTR({col_expr}, 1, INSTR({col_expr}, ':') - 1), '.') - 1) "
        f"WHEN INSTR({col_expr}, ':') > 0 "
        f"THEN SUBSTR({col_expr}, 1, INSTR({col_expr}, ':') - 1) "
        f"WHEN INSTR({col_expr}, '.') > 0 "
        f"THEN SUBSTR({col_expr}, 1, INSTR({col_expr}, '.') - 1) "
        f"ELSE {col_expr} END"
    )


def _android_original_path_variants(android_file_path: str) -> str:
    """Return SQL IN-list expression of Android path variants for arch.archive_copies."""
    return (
        f"        COALESCE({android_file_path}, 'vcard:' || m._id),\n"
        f"        REPLACE(COALESCE({android_file_path}, ''), '\\', '/'),\n"
        f"        REPLACE(COALESCE({android_file_path}, ''), '/', '\\'),\n"
        f"        CASE WHEN {android_file_path} LIKE 'WhatsApp/%' OR {android_file_path} LIKE 'WhatsApp\\%'\n"
        f"             THEN SUBSTR(REPLACE({android_file_path}, '\\', '/'), 10) END,\n"
        f"        CASE WHEN {android_file_path} LIKE 'WhatsApp/%' OR {android_file_path} LIKE 'WhatsApp\\%'\n"
        f"             THEN REPLACE(SUBSTR(REPLACE({android_file_path}, '\\', '/'), 10), '/', '\\') END,\n"
        f"        CASE WHEN {android_file_path} NOT LIKE 'WhatsApp/%' AND {android_file_path} NOT LIKE 'WhatsApp\\%' AND {android_file_path} IS NOT NULL\n"
        f"             THEN 'WhatsApp/' || REPLACE({android_file_path}, '\\', '/') END,\n"
        f"        CASE WHEN {android_file_path} NOT LIKE 'WhatsApp/%' AND {android_file_path} NOT LIKE 'WhatsApp\\%' AND {android_file_path} IS NOT NULL\n"
        f"             THEN 'WhatsApp\\' || REPLACE({android_file_path}, '/', '\\') END"
    )


def _build_android_archive_copies_join(android_file_path: str) -> str:
    """Return LEFT JOIN arch.archive_copies clause matching Android path variants."""
    variants = _android_original_path_variants(android_file_path)
    return f"    LEFT JOIN arch.archive_copies ac ON ac.original_path IN (\n{variants}\n    )"


def _build_android_archive_path_subquery(android_file_path: str) -> str:
    """Return correlated scalar subquery resolving one non-empty archive_path per Android message."""
    variants = _android_original_path_variants(android_file_path)
    return (
        f"(SELECT ac.archive_path FROM arch.archive_copies ac\n"
        f"     WHERE ac.original_path IN (\n{variants}\n"
        f"     ) AND ac.archive_path != ''\n"
        f"     LIMIT 1)"
    )


def _build_ios_archive_path_subquery() -> str:
    """Return correlated scalar subquery resolving one non-empty archive_path per iOS message."""
    return (
        "(SELECT ac.archive_path FROM arch.archive_copies ac\n"
        "     WHERE ac.original_path = COALESCE('Message/' || mi.ZMEDIALOCALPATH, 'vcard:' || m.Z_PK)\n"
        "       AND ac.archive_path != ''\n"
        "     LIMIT 1)"
    )


def _android_chat_filter(chat_id: str, chat_type: str) -> tuple[str, list]:
    if chat_type == "group":
        return "m.chat_row_id = CAST(? AS INTEGER)", [chat_id]
    clean_id = chat_id.split(":")[0] if ":" in chat_id else chat_id
    pred = (
        "m.chat_row_id IN ("
        "SELECT c._id FROM chat c "
        "LEFT JOIN _jid_map_resolved jm_c ON jm_c.lid_row_id = c.jid_row_id "
        "LEFT JOIN jid j_real ON j_real._id = jm_c.jid_row_id "
        "LEFT JOIN jid j_chat ON j_chat._id = c.jid_row_id "
        "WHERE ? IN ("
        f"j_real.user, j_chat.user, {_clean_user_sql('j_real.user')}, {_clean_user_sql('j_chat.user')}, CAST(c._id AS TEXT)"
        "))"
    )
    return pred, [clean_id]


def _resolve_android_chat_row_ids(
    conn: sqlite3.Connection,
    chat_id: str,
    chat_type: str,
    cache: dict[tuple[str, str], list[int]],
) -> list[int]:
    """Resolve a chat ID and chat type to physical chat row IDs using a per-context cache."""
    cache_key = (chat_id, chat_type)
    cached = cache.get(cache_key)
    if cached is not None:
        return cached

    if chat_type == "group":
        try:
            row_ids = [int(chat_id)]
            cache[cache_key] = row_ids
            return row_ids
        except ValueError:
            return []

    clean_id = chat_id.split(":")[0] if ":" in chat_id else chat_id
    try:
        has_jmr = bool(
            conn.execute(
                "SELECT 1 FROM sqlite_temp_master WHERE type='table' AND name='_jid_map_resolved'"
            ).fetchone()
        )
        if not has_jmr:
            _ensure_jid_map_resolved(conn, None)
        rows = conn.execute(
            """
            SELECT c._id FROM chat c
            LEFT JOIN _jid_map_resolved jm_c ON jm_c.lid_row_id = c.jid_row_id
            LEFT JOIN jid j_real ON j_real._id = jm_c.jid_row_id
            LEFT JOIN jid j_chat ON j_chat._id = c.jid_row_id
            WHERE ? IN (
                j_real.user, j_chat.user,
                """
            + _clean_user_sql("j_real.user")
            + ", "
            + _clean_user_sql("j_chat.user")
            + """,
                CAST(c._id AS TEXT)
            )
        """,
            (clean_id,),
        ).fetchall()
        row_ids = [r[0] for r in rows if r[0] is not None]
    except sqlite3.OperationalError:
        row_ids = []

    if row_ids:
        cache.setdefault(cache_key, row_ids)
    return row_ids


def _resolve_android_chat_filter(
    conn: sqlite3.Connection,
    chat_id: str,
    chat_type: str,
    cache: dict[tuple[str, str], list[int]],
) -> tuple[str, list]:
    """Return physical column predicate and parameters for an Android chat."""
    row_ids = _resolve_android_chat_row_ids(conn, chat_id, chat_type, cache)
    if len(row_ids) == 1:
        return "m.chat_row_id = ?", [row_ids[0]]
    if row_ids:
        placeholders = ",".join("?" * len(row_ids))
        return f"m.chat_row_id IN ({placeholders})", list(row_ids)
    return _android_chat_filter(chat_id, chat_type)


def _ios_chat_filter(chat_id: str) -> tuple[str, list]:
    return "m.ZCHATSESSION = CAST(? AS INTEGER)", [chat_id]


_MEDIA_TYPE_EXPR = """
    CASE
        WHEN {col} IS NULL THEN 'text'
        WHEN LOWER({col}) LIKE '%.vcf' THEN 'vcard'
        WHEN LOWER({col}) LIKE '%sticker%'
          OR LOWER({col}) LIKE '%.webp'
          OR LOWER({col}) LIKE '%.was' THEN 'sticker'
        WHEN LOWER({col}) LIKE '%.gif'
          OR LOWER({col}) LIKE '%/animated gifs/%'
          OR LOWER({col}) LIKE '%whatsapp animated gifs%'
          OR LOWER({col}) LIKE '%/gif-%'
          OR LOWER({col}) LIKE 'gif-%' THEN 'gif'
        WHEN LOWER({col}) LIKE '%.jpg'  OR LOWER({col}) LIKE '%.jpeg'
          OR LOWER({col}) LIKE '%.png'
          OR LOWER({col}) LIKE '%.heic' OR LOWER({col}) LIKE '%.heif' THEN 'image'
        WHEN LOWER({col}) LIKE '%.mp4' OR LOWER({col}) LIKE '%.mov'
          OR LOWER({col}) LIKE '%.avi' OR LOWER({col}) LIKE '%.mkv'
          OR LOWER({col}) LIKE '%.3gp' THEN 'video'
        WHEN LOWER({col}) LIKE '%.mp3'  OR LOWER({col}) LIKE '%.ogg'
          OR LOWER({col}) LIKE '%.aac'  OR LOWER({col}) LIKE '%.opus'
          OR LOWER({col}) LIKE '%.m4a' THEN 'audio'
        ELSE 'document'
    END
"""


_SUPPORTED_ANDROID_SYSTEM_ACTIONS = (
    1,
    4,
    5,
    6,
    7,
    11,
    12,
    13,
    14,
    15,
    18,
    19,
    20,
    27,
    28,
    56,
    58,
    61,
    67,
    68,
    69,
    70,
    79,
    123,
    124,
    127,
    129,
    136,
    144,
    146,
)
