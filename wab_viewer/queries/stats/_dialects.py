"""Platform-specific SQL expression builders for Android and iOS statistics."""

from __future__ import annotations

import sqlite3

from ..sql_builder import _clean_user_sql, android_is_group_pred
from ._common import table_columns

ANDROID_MEDIA_TYPES = "(1, 2, 3, 9, 13, 20, 28, 42, 43, 81, 82)"
IOS_MEDIA_TYPES = "(1, 2, 3, 8, 11, 15, 38, 39, 53, 54)"

ANDROID_MEDIA_CASE = """
CASE
    WHEN m.message_type = 15 THEN 'deleted'
    WHEN m.message_type IN (42, 43, 82, 83) THEN 'view_once'
    WHEN m.message_type = 1 THEN 'image'
    WHEN m.message_type IN (3, 28, 81) THEN 'video'
    WHEN m.message_type = 2 THEN 'audio'
    WHEN m.message_type = 9 THEN 'document'
    WHEN m.message_type = 20 THEN 'sticker'
    WHEN m.message_type = 13 THEN 'gif'
    WHEN m.message_type IN (5, 16) THEN 'location'
    WHEN m.message_type = 4 THEN 'vcard'
    WHEN m.message_type = 66 THEN 'poll'
    ELSE 'text'
END
"""

IOS_MEDIA_CASE = """
CASE
    WHEN m.ZMESSAGETYPE = 14 THEN 'deleted'
    WHEN m.ZMESSAGETYPE IN (38, 39, 53) THEN 'view_once'
    WHEN m.ZMESSAGETYPE = 1 THEN 'image'
    WHEN m.ZMESSAGETYPE IN (2, 54) THEN 'video'
    WHEN m.ZMESSAGETYPE = 3 THEN 'audio'
    WHEN m.ZMESSAGETYPE = 8 THEN 'document'
    WHEN m.ZMESSAGETYPE = 15 THEN 'sticker'
    WHEN m.ZMESSAGETYPE = 11 THEN 'gif'
    WHEN m.ZMESSAGETYPE IN (5, 16) THEN 'location'
    WHEN m.ZMESSAGETYPE = 4 THEN 'vcard'
    WHEN m.ZMESSAGETYPE = 46 THEN 'poll'
    ELSE 'text'
END
"""


def android_archived_predicate(conn: sqlite3.Connection, include_archived: bool) -> str:
    """Return SQL predicate filtering archived Android chats unless `include_archived` is True."""
    if include_archived:
        return "1=1"
    cols = table_columns(conn, "chat")
    if "archived" in cols:
        return "COALESCE(c.archived, 0) = 0"
    return "1=1"


def ios_archived_col_name(conn: sqlite3.Connection) -> str | None:
    """Return the archived column name on `ZWACHATSESSION` (`ZARCHIVED` or `ZISARCHIVED`)."""
    cols = table_columns(conn, "ZWACHATSESSION")
    if "ZARCHIVED" in cols:
        return "ZARCHIVED"
    if "ZISARCHIVED" in cols:
        return "ZISARCHIVED"
    return None


def ios_archived_predicate(conn: sqlite3.Connection, include_archived: bool) -> str:
    """Return SQL predicate filtering archived iOS chats unless `include_archived` is True."""
    if include_archived:
        return "1=1"
    col = ios_archived_col_name(conn)
    if col:
        return f"COALESCE(cs.{col}, 0) = 0"
    return "1=1"


def android_is_group_expr(jid_cols: set[str], chat_alias: str, jid_alias: str) -> str:
    """Return parenthesized non-NULL SQL predicate classifying an Android chat as a group."""
    return android_is_group_pred(
        "server" in jid_cols, "raw_string" in jid_cols, chat_alias, jid_alias
    )


def android_chat_id_expr(is_grp_expr: str | None = None) -> str:
    """Return SQL expression resolving canonical chat ID for Android `chat` (`c`)."""
    grp_cond = is_grp_expr if is_grp_expr is not None else "c.subject IS NOT NULL"
    return f"""
    CASE
        WHEN {grp_cond} THEN CAST(c._id AS TEXT)
        ELSE COALESCE(
            {_clean_user_sql("j_real.user")},
            {_clean_user_sql("j_chat.user")},
            CAST(c._id AS TEXT)
        )
    END
    """


def android_chat_name_expr() -> str:
    """Return SQL expression resolving display name for Android `chat` (`c`)."""
    return """
    COALESCE(
        NULLIF(grp.subject, ''),
        NULLIF(grp.folder, ''),
        NULLIF(c.subject, ''),
        NULLIF(con.display_name, ''),
        NULLIF(con.folder, ''),
        CASE WHEN COALESCE(j_real.user, j_chat.user) IS NOT NULL
             THEN '+' || COALESCE(j_real.user, j_chat.user) END,
        'Chat #' || c._id
    )
    """


def android_sender_name_expr() -> str:
    """Return SQL expression resolving sender display name from `_contacts_resolved` (`con_s`)."""
    return """
    COALESCE(
        NULLIF(con_s.display_name, ''),
        NULLIF(con_s.folder, ''),
        CASE WHEN COALESCE(j2.user, j.user) IS NOT NULL
             THEN '+' || COALESCE(j2.user, j.user) END,
        'Unknown'
    )
    """


def ios_is_group_expr(cs_cols: set[str]) -> str:
    """Return SQL boolean expression identifying iOS group sessions (`cs`)."""
    if "ZSESSIONTYPE" in cs_cols:
        return "COALESCE(cs.ZSESSIONTYPE, 0) = 1"
    return "cs.ZCONTACTJID LIKE '%@g.us'"


def ios_chat_name_expr() -> str:
    """Return SQL expression resolving display name for iOS `ZWACHATSESSION` (`cs`)."""
    return "COALESCE(NULLIF(cs.ZPARTNERNAME, ''), NULLIF(ic.full_name, ''), cs.ZCONTACTJID)"


def ios_sender_jid_expr() -> str:
    """Return SQL expression resolving sender JID for iOS group messages."""
    return "COALESCE(gm.ZMEMBERJID, CASE WHEN m.ZFROMJID NOT LIKE '%@g.us' THEN m.ZFROMJID END)"
