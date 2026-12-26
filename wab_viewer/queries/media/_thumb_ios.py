"""iOS SQLite and on-disk thumbnail extraction across live, link, and quoted media."""

from __future__ import annotations

import sqlite3
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from ...context import ViewerContext


def resolve_ios_thumbnail(
    ctx: ViewerContext,
    conn: sqlite3.Connection,
    msg_id_val: int,
) -> bytes | None:
    """Extract raw thumbnail bytes for an iOS message PK, or None if unavailable."""
    thumb_bytes: bytes | None = None
    ios_msg_type = None
    try:
        m_type_row = conn.execute(
            "SELECT ZMESSAGETYPE FROM ZWAMESSAGE WHERE Z_PK = ?",
            (msg_id_val,),
        ).fetchone()
        if m_type_row:
            ios_msg_type = m_type_row[0]
    except sqlite3.OperationalError:
        pass

    thumb_cols = []
    if "ZXMPPTHUMBPATH" in ctx.caps.mi_cols:
        thumb_cols.append("mi.ZXMPPTHUMBPATH")
    if "ZTHUMBNAILLOCALPATH" in ctx.caps.mi_cols:
        thumb_cols.append("mi.ZTHUMBNAILLOCALPATH")
    if ctx.caps.has_ios_mdi and ctx.caps.has_ios_mdi_thumb:
        thumb_cols.append("mdi.ZTHUMBNAILPATH")
    if thumb_cols:
        mdi_join_clause = (
            "LEFT JOIN ZWAMESSAGEDATAITEM mdi ON mdi.ZMESSAGE = m.Z_PK AND mdi.ZINDEX = 0"
            if (ctx.caps.has_ios_mdi and ctx.caps.has_ios_mdi_thumb)
            else ""
        )
        row = conn.execute(
            f"""
            SELECT {", ".join(thumb_cols)}
            FROM ZWAMESSAGE m
            LEFT JOIN ZWAMEDIAITEM mi ON mi.Z_PK = m.ZMEDIAITEM
            {mdi_join_clause}
            WHERE m.Z_PK = ?
            """,
            (msg_id_val,),
        ).fetchone()
        if row:
            thumb_path = (
                row["ZXMPPTHUMBPATH"]
                if "ZXMPPTHUMBPATH" in ctx.caps.mi_cols and row["ZXMPPTHUMBPATH"]
                else (
                    row["ZTHUMBNAILLOCALPATH"]
                    if "ZTHUMBNAILLOCALPATH" in ctx.caps.mi_cols and row["ZTHUMBNAILLOCALPATH"]
                    else (
                        row["ZTHUMBNAILPATH"]
                        if (
                            ctx.caps.has_ios_mdi
                            and ctx.caps.has_ios_mdi_thumb
                            and "ZTHUMBNAILPATH" in row.keys()
                            and row["ZTHUMBNAILPATH"]
                        )
                        else None
                    )
                )
            )
            if thumb_path:
                root_resolved = ctx.output_root.resolve()
                raw_cands = [
                    ctx.output_root / "Whatsapp Databases" / ".thumbnails" / Path(thumb_path).name,
                    ctx.output_root / thumb_path,
                    ctx.output_root / "Message" / thumb_path,
                ]
                for app_domain in (
                    "AppDomainGroup-group.net.whatsapp.WhatsAppSMB.shared",
                    "AppDomainGroup-group.net.whatsapp.WhatsApp.shared",
                ):
                    raw_cands.append(ctx.output_root / app_domain / thumb_path)

                for raw_cand in raw_cands:
                    try:
                        cand = raw_cand.resolve()
                        if cand.is_relative_to(root_resolved) and cand.exists():
                            thumb_bytes = cand.read_bytes()
                            if thumb_bytes:
                                break
                    except (OSError, ValueError):
                        pass

                if not thumb_bytes:
                    try:
                        ac_row = conn.execute(
                            "SELECT archive_path FROM arch.archive_copies WHERE original_path IN (?, ?, ?, ?)",
                            (
                                thumb_path,
                                "Message/" + thumb_path,
                                "Media/" + thumb_path,
                                Path(thumb_path).name,
                            ),
                        ).fetchone()
                        if ac_row and ac_row["archive_path"]:
                            cand_ac = (ctx.output_root / ac_row["archive_path"]).resolve()
                            if cand_ac.is_relative_to(root_resolved) and cand_ac.exists():
                                thumb_bytes = cand_ac.read_bytes()
                    except (sqlite3.OperationalError, OSError, ValueError):
                        pass

    if not thumb_bytes and "ZMETADATA" in ctx.caps.mi_cols:
        meta_row = conn.execute(
            """
            SELECT mi.ZMETADATA
            FROM ZWAMESSAGE m
            LEFT JOIN ZWAMEDIAITEM mi ON mi.Z_PK = m.ZMEDIAITEM
            WHERE m.Z_PK = ?
            """,
            (msg_id_val,),
        ).fetchone()
        if meta_row and meta_row["ZMETADATA"]:
            blob = meta_row["ZMETADATA"]
            if isinstance(blob, bytes):
                jpeg_idx = blob.find(b"\xff\xd8\xff")
                if jpeg_idx != -1:
                    eoi_idx = blob.find(b"\xff\xd9", jpeg_idx)
                    if eoi_idx != -1:
                        thumb_bytes = blob[jpeg_idx : eoi_idx + 2]
        if not thumb_bytes and ios_msg_type in (0, 7, None):
            return None

        if not thumb_bytes:
            try:
                # 1. Check if another message replied to this message via ZPARENTMESSAGE
                reply_row = conn.execute(
                    """
                    SELECT reply_mi.ZMETADATA
                    FROM ZWAMESSAGE reply_m
                    JOIN ZWAMEDIAITEM reply_mi ON reply_mi.Z_PK = reply_m.ZMEDIAITEM
                    WHERE reply_m.ZPARENTMESSAGE = ?
                      AND reply_mi.ZMETADATA IS NOT NULL
                      AND INSTR(reply_mi.ZMETADATA, X'ffd8ff') > 0
                    LIMIT 1
                    """,
                    (msg_id_val,),
                ).fetchone()
                if reply_row and reply_row[0]:
                    rblob = reply_row[0]
                    if isinstance(rblob, bytes):
                        j_idx = rblob.find(b"\xff\xd8\xff")
                        if j_idx != -1:
                            e_idx = rblob.find(b"\xff\xd9", j_idx)
                            if e_idx != -1:
                                thumb_bytes = rblob[j_idx : e_idx + 2]

                # 2. Modern iOS: replies store parent stanza in reply_mi.ZMETADATA (scoped to same chat session)
                if not thumb_bytes:
                    reply_row = conn.execute(
                        """
                        SELECT reply_mi.ZMETADATA
                        FROM ZWAMESSAGE m
                        JOIN ZWAMESSAGE reply_m ON reply_m.ZCHATSESSION = m.ZCHATSESSION
                        JOIN ZWAMEDIAITEM reply_mi ON reply_mi.Z_PK = reply_m.ZMEDIAITEM
                        WHERE m.Z_PK = ?
                          AND reply_mi.ZMETADATA IS NOT NULL
                          AND INSTR(reply_mi.ZMETADATA, m.ZSTANZAID) > 0
                          AND INSTR(reply_mi.ZMETADATA, X'ffd8ff') > 0
                        LIMIT 1
                        """,
                        (msg_id_val,),
                    ).fetchone()
                    if reply_row and reply_row[0]:
                        rblob = reply_row[0]
                        if isinstance(rblob, bytes):
                            j_idx = rblob.find(b"\xff\xd8\xff")
                            if j_idx != -1:
                                e_idx = rblob.find(b"\xff\xd9", j_idx)
                                if e_idx != -1:
                                    thumb_bytes = rblob[j_idx : e_idx + 2]

                # 2. Check if this message was a reply quoting a parent with thumbnail
                if not thumb_bytes:
                    parent_row = conn.execute(
                        """
                        SELECT parent_mi.ZMETADATA
                        FROM ZWAMESSAGE m
                        JOIN ZWAMESSAGE parent_m ON parent_m.Z_PK = m.ZPARENTMESSAGE
                        JOIN ZWAMEDIAITEM parent_mi ON parent_mi.Z_PK = parent_m.ZMEDIAITEM
                        WHERE m.Z_PK = ?
                          AND parent_mi.ZMETADATA IS NOT NULL
                          AND INSTR(parent_mi.ZMETADATA, X'ffd8ff') > 0
                        LIMIT 1
                        """,
                        (msg_id_val,),
                    ).fetchone()
                    if parent_row and parent_row[0]:
                        rblob = parent_row[0]
                        if isinstance(rblob, bytes):
                            j_idx = rblob.find(b"\xff\xd8\xff")
                            if j_idx != -1:
                                e_idx = rblob.find(b"\xff\xd9", j_idx)
                                if e_idx != -1:
                                    thumb_bytes = rblob[j_idx : e_idx + 2]
            except sqlite3.OperationalError:
                pass

    return thumb_bytes
