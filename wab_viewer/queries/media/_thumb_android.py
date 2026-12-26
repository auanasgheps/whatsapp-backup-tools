"""Android SQLite thumbnail extraction across live, link-preview, and quoted tables."""

from __future__ import annotations

import sqlite3
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from ...context import ViewerContext


def resolve_android_thumbnail(
    ctx: ViewerContext,
    conn: sqlite3.Connection,
    msg_id_val: int,
) -> bytes | None:
    """Extract raw thumbnail bytes for an Android message ID, or None if unavailable."""
    thumb_bytes: bytes | None = None
    android_msg_type = None
    try:
        m_type_row = conn.execute(
            "SELECT message_type FROM message WHERE _id = ?",
            (msg_id_val,),
        ).fetchone()
        if m_type_row:
            android_msg_type = m_type_row[0]
    except sqlite3.OperationalError:
        pass

    if ctx.caps.has_message_thumbnail:
        row = conn.execute(
            "SELECT thumbnail FROM message_thumbnail WHERE message_row_id = ?",
            (msg_id_val,),
        ).fetchone()
        if row and row["thumbnail"]:
            thumb_bytes = row["thumbnail"]

    if not thumb_bytes and android_msg_type in (0, None) and ctx.caps.has_message_quoted_text:
        try:
            row = conn.execute(
                "SELECT thumbnail FROM message_quoted_text WHERE message_row_id = ?",
                (msg_id_val,),
            ).fetchone()
            if row and row["thumbnail"]:
                thumb_bytes = row["thumbnail"]
        except sqlite3.OperationalError:
            pass

    has_mq = False
    if not thumb_bytes:
        try:
            has_mq = bool(
                conn.execute(
                    "SELECT 1 FROM message_quoted WHERE message_row_id = ? LIMIT 1",
                    (msg_id_val,),
                ).fetchone()
            )
        except sqlite3.OperationalError:
            pass

    if not thumb_bytes and android_msg_type in (0, None) and not has_mq:
        return None

    if not thumb_bytes:
        has_mm = False
        if android_msg_type not in (0, None):
            try:
                has_mm = bool(
                    conn.execute(
                        "SELECT 1 FROM message_media WHERE message_row_id = ? LIMIT 1",
                        (msg_id_val,),
                    ).fetchone()
                )
            except sqlite3.OperationalError:
                pass

        if has_mm and ctx.caps.has_media_hash_thumbnail and ctx.caps.has_mm_file_hash:
            row = conn.execute(
                """
                SELECT mht.thumbnail
                FROM media_hash_thumbnail mht
                JOIN message_media mm ON mm.file_hash = mht.media_hash
                WHERE mm.message_row_id = ?
                """,
                (msg_id_val,),
            ).fetchone()
            if row and row["thumbnail"]:
                thumb_bytes = row["thumbnail"]

        if not thumb_bytes and has_mq:
            if ctx.caps.has_message_quoted_media:
                row = conn.execute(
                    "SELECT thumbnail FROM message_quoted_media WHERE message_row_id = ?",
                    (msg_id_val,),
                ).fetchone()
                if row and row["thumbnail"]:
                    thumb_bytes = row["thumbnail"]

            if not thumb_bytes and ctx.caps.has_message_quoted_text:
                row = conn.execute(
                    "SELECT thumbnail FROM message_quoted_text WHERE message_row_id = ?",
                    (msg_id_val,),
                ).fetchone()
                if row and row["thumbnail"]:
                    thumb_bytes = row["thumbnail"]

            if not thumb_bytes and ctx.caps.has_message_quoted_location:
                row = conn.execute(
                    "SELECT thumbnail FROM message_quoted_location WHERE message_row_id = ?",
                    (msg_id_val,),
                ).fetchone()
                if row and row["thumbnail"]:
                    thumb_bytes = row["thumbnail"]

        if not thumb_bytes and ctx.caps.has_android_key_id:
            if ctx.caps.has_message_quoted_media and ctx.caps.has_mq_key_id:
                row = conn.execute(
                    """
                    SELECT mqm.thumbnail
                    FROM message m
                    JOIN message_quoted mq ON mq.key_id = m.key_id
                    JOIN message_quoted_media mqm ON mqm.message_row_id = mq.message_row_id
                    WHERE m._id = ? AND mqm.thumbnail IS NOT NULL
                    LIMIT 1
                    """,
                    (msg_id_val,),
                ).fetchone()
                if row and row["thumbnail"]:
                    thumb_bytes = row["thumbnail"]

            if not thumb_bytes and ctx.caps.has_message_quoted_text and ctx.caps.has_mq_key_id:
                row = conn.execute(
                    """
                    SELECT mqt.thumbnail
                    FROM message m
                    JOIN message_quoted mq ON mq.key_id = m.key_id
                    JOIN message_quoted_text mqt ON mqt.message_row_id = mq.message_row_id
                    WHERE m._id = ? AND mqt.thumbnail IS NOT NULL
                    LIMIT 1
                    """,
                    (msg_id_val,),
                ).fetchone()
                if row and row["thumbnail"]:
                    thumb_bytes = row["thumbnail"]

            if not thumb_bytes and has_mq and ctx.caps.has_mq_key_id:
                if ctx.caps.has_message_thumbnail:
                    row = conn.execute(
                        """
                        SELECT mt.thumbnail
                        FROM message_quoted mq
                        JOIN message m_orig ON m_orig.key_id = mq.key_id
                        JOIN message_thumbnail mt ON mt.message_row_id = m_orig._id
                        WHERE mq.message_row_id = ? AND mt.thumbnail IS NOT NULL
                        LIMIT 1
                        """,
                        (msg_id_val,),
                    ).fetchone()
                    if row and row["thumbnail"]:
                        thumb_bytes = row["thumbnail"]

                if not thumb_bytes and ctx.caps.has_message_quoted_media:
                    row = conn.execute(
                        """
                        SELECT mqm.thumbnail
                        FROM message_quoted mq
                        JOIN message m_orig ON m_orig.key_id = mq.key_id
                        JOIN message_quoted_media mqm ON mqm.message_row_id = m_orig._id
                        WHERE mq.message_row_id = ? AND mqm.thumbnail IS NOT NULL
                        LIMIT 1
                        """,
                        (msg_id_val,),
                    ).fetchone()
                    if row and row["thumbnail"]:
                        thumb_bytes = row["thumbnail"]

                if not thumb_bytes and ctx.caps.has_message_quoted_text:
                    row = conn.execute(
                        """
                        SELECT mqt.thumbnail
                        FROM message_quoted mq
                        JOIN message m_orig ON m_orig.key_id = mq.key_id
                        JOIN message_quoted_text mqt ON mqt.message_row_id = m_orig._id
                        WHERE mq.message_row_id = ? AND mqt.thumbnail IS NOT NULL
                        LIMIT 1
                        """,
                        (msg_id_val,),
                    ).fetchone()
                    if row and row["thumbnail"]:
                        thumb_bytes = row["thumbnail"]

                if (
                    not thumb_bytes
                    and ctx.caps.has_media_hash_thumbnail
                    and ctx.caps.has_mm_file_hash
                ):
                    row = conn.execute(
                        """
                        SELECT mht.thumbnail
                        FROM message_quoted mq
                        JOIN message m_orig ON m_orig.key_id = mq.key_id
                        JOIN message_media mm ON mm.message_row_id = m_orig._id
                        JOIN media_hash_thumbnail mht ON mht.media_hash = mm.file_hash
                        WHERE mq.message_row_id = ? AND mht.thumbnail IS NOT NULL
                        LIMIT 1
                        """,
                        (msg_id_val,),
                    ).fetchone()
                    if row and row["thumbnail"]:
                        thumb_bytes = row["thumbnail"]
    return thumb_bytes
