"""Per-chat archived media size calculation."""

from __future__ import annotations

import sqlite3
from typing import Any

from ..sql_builder import _clean_user_sql, android_is_group_pred


def _prefix_from_sample(sample_row: sqlite3.Row | None) -> str | None:
    if sample_row and sample_row["archive_path"]:
        parts = sample_row["archive_path"].replace("\\", "/").split("/")
        if len(parts) >= 2:
            return f"{parts[0]}/{parts[1]}/"
    return None


def _resolve_contact_prefix(
    archive_conn: sqlite3.Connection,
    conn: sqlite3.Connection | None,
    ctx: Any,
    chat_id: str,
) -> str | None:
    folder_row = archive_conn.execute(
        "SELECT folder FROM contacts WHERE number = ? OR number = ?",
        (chat_id, chat_id.lstrip("+")),
    ).fetchone()
    if folder_row and folder_row["folder"]:
        return f"Contacts/{folder_row['folder']}/"
    if conn is None:
        return None
    if ctx.source_type == "ios":
        row = conn.execute(
            """
            SELECT COALESCE(con1.folder, con2.folder) AS folder
            FROM ZWACHATSESSION cs
            LEFT JOIN _ios_contacts ic ON ic.jid = cs.ZCONTACTJID
            LEFT JOIN arch.contacts con1 ON con1.number = NULLIF(
                SUBSTR(COALESCE(cs.ZCONTACTJID,''), 1,
                       INSTR(COALESCE(cs.ZCONTACTJID,'') || '@', '@') - 1), '')
            LEFT JOIN arch.contacts con2 ON con2.number = ic.phone_number
            WHERE cs.Z_PK = CAST(? AS INTEGER)
            """,
            (chat_id,),
        ).fetchone()
        if row and row["folder"]:
            return f"Contacts/{row['folder']}/"
        sample = conn.execute(
            """
            SELECT ac.archive_path
            FROM ZWAMESSAGE m
            JOIN ZWAMEDIAITEM mi ON mi.Z_PK = m.ZMEDIAITEM
            JOIN arch.archive_copies ac ON ac.original_path = 'Message/' || mi.ZMEDIALOCALPATH
            WHERE m.ZCHATSESSION = CAST(? AS INTEGER) AND ac.archive_path IS NOT NULL
            LIMIT 1
            """,
            (chat_id,),
        ).fetchone()
        return _prefix_from_sample(sample)

    non_grp_pred = f"NOT {android_is_group_pred(ctx.caps.has_jid_server, ctx.caps.has_jid_raw_string, 'c', 'j_chat')}"
    row = conn.execute(
        f"""
        SELECT con.folder
        FROM chat c
        LEFT JOIN jid j_chat ON j_chat._id = c.jid_row_id
        LEFT JOIN _jid_map_resolved jm_chat ON jm_chat.lid_row_id = c.jid_row_id
        LEFT JOIN jid j_chat_real ON j_chat_real._id = jm_chat.jid_row_id
        LEFT JOIN arch.contacts con ON (
            con.number = {_clean_user_sql("j_chat_real.user")}
            OR con.number = {_clean_user_sql("j_chat.user")}
            OR con.number = ?
            OR con.number = ?
        )
        WHERE {non_grp_pred}
          AND (
              c._id = CAST(? AS INTEGER)
              OR COALESCE(j_chat_real.user, j_chat.user) = ?
              OR j_chat.user = ?
              OR j_chat_real.user = ?
              OR {_clean_user_sql("COALESCE(j_chat_real.user, j_chat.user)")} = ?
          )
        LIMIT 1
        """,
        (
            chat_id,
            chat_id.lstrip("+"),
            chat_id,
            chat_id,
            chat_id,
            chat_id,
            chat_id.split(":")[0],
        ),
    ).fetchone()
    if row and row["folder"]:
        return f"Contacts/{row['folder']}/"
    clean_cid = chat_id.split(":")[0]
    sample = conn.execute(
        f"""
        SELECT ac.archive_path
        FROM message m
        JOIN message_media mm ON mm.message_row_id = m._id
        JOIN arch.archive_copies ac ON ac.original_path = mm.file_path
        WHERE m.chat_row_id IN (
            SELECT c._id FROM chat c
            LEFT JOIN jid j_chat ON j_chat._id = c.jid_row_id
            LEFT JOIN _jid_map_resolved jm_chat ON jm_chat.lid_row_id = c.jid_row_id
            LEFT JOIN jid j_chat_real ON j_chat_real._id = jm_chat.jid_row_id
            WHERE {non_grp_pred}
              AND (
                  c._id = CAST(? AS INTEGER)
                  OR ? IN (
                      j_chat_real.user, j_chat.user,
                      {_clean_user_sql("j_chat_real.user")},
                      {_clean_user_sql("j_chat.user")}
                  )
                  OR ? IN (
                      j_chat_real.user, j_chat.user,
                      {_clean_user_sql("j_chat_real.user")},
                      {_clean_user_sql("j_chat.user")}
                  )
              )
        )
        AND ac.archive_path IS NOT NULL
        LIMIT 1
        """,
        (chat_id, chat_id, clean_cid),
    ).fetchone()
    return _prefix_from_sample(sample)


def _resolve_group_prefix(
    archive_conn: sqlite3.Connection,
    conn: sqlite3.Connection | None,
    ctx: Any,
    chat_id: str,
) -> str | None:
    folder_row = archive_conn.execute(
        "SELECT folder FROM groups WHERE chat_row_id = ?", (chat_id,)
    ).fetchone()
    if folder_row and folder_row["folder"]:
        return f"Groups/{folder_row['folder']}/"
    if conn is None:
        return None
    if ctx.source_type == "ios":
        sample = conn.execute(
            """
            SELECT ac.archive_path
            FROM ZWAMESSAGE m
            JOIN ZWAMEDIAITEM mi ON mi.Z_PK = m.ZMEDIAITEM
            JOIN arch.archive_copies ac ON ac.original_path = 'Message/' || mi.ZMEDIALOCALPATH
            WHERE m.ZCHATSESSION = CAST(? AS INTEGER) AND ac.archive_path IS NOT NULL
            LIMIT 1
            """,
            (chat_id,),
        ).fetchone()
    else:
        sample = conn.execute(
            """
            SELECT ac.archive_path
            FROM message m
            JOIN message_media mm ON mm.message_row_id = m._id
            JOIN arch.archive_copies ac ON ac.original_path = mm.file_path
            WHERE m.chat_row_id = CAST(? AS INTEGER) AND ac.archive_path IS NOT NULL
            LIMIT 1
            """,
            (chat_id,),
        ).fetchone()
    return _prefix_from_sample(sample)


def _prefix_from_preserved(ctx: Any, chat_id: str, chat_type: str) -> str | None:
    """Resolve a chat's archive folder prefix from preserved_messages."""
    pres = ctx.get_preserved()
    if pres is None:
        return None
    sample = pres.execute(
        """
        SELECT archive_path
        FROM preserved_messages
        WHERE chat_id = ? AND chat_type = ?
          AND archive_path IS NOT NULL AND archive_path != ''
        LIMIT 1
        """,
        (chat_id, chat_type),
    ).fetchone()
    return _prefix_from_sample(sample)


def get_chat_media_size(ctx: Any, chat_id: str, chat_type: str) -> int:
    """Compute total archived media size in bytes for a given chat."""
    conn = ctx.get_wa()
    if ctx.source_type == "preserved_only":
        pres = ctx.get_preserved()
        if pres is None:
            return 0
        row = pres.execute(
            """
            SELECT COALESCE(SUM(media_size), 0) AS total_bytes
            FROM preserved_messages
            WHERE chat_id = ? AND chat_type = ?
              AND archive_path IS NOT NULL AND archive_path != ''
            """,
            (chat_id, chat_type),
        ).fetchone()
        return int(row[0] or 0) if row else 0
    archive_conn = sqlite3.connect(str(ctx.archive_db_path), timeout=5.0)
    archive_conn.row_factory = sqlite3.Row
    try:
        prefix = (
            _resolve_contact_prefix(archive_conn, conn, ctx, chat_id)
            if chat_type == "contact"
            else _resolve_group_prefix(archive_conn, conn, ctx, chat_id)
        )
        if prefix is None:
            prefix = _prefix_from_preserved(ctx, chat_id, chat_type)
        if prefix is None:
            return 0

        norm_prefix_fwd = prefix.replace("\\", "/")
        upper_fwd = norm_prefix_fwd[:-1] + chr(ord(norm_prefix_fwd[-1]) + 1)
        norm_prefix_back = norm_prefix_fwd.replace("/", "\\")
        upper_back = norm_prefix_back[:-1] + chr(ord(norm_prefix_back[-1]) + 1)
        range_pred = (
            "(ac.archive_path >= ? AND ac.archive_path < ?) "
            "OR (ac.archive_path >= ? AND ac.archive_path < ?)"
        )
        range_params = (norm_prefix_fwd, upper_fwd, norm_prefix_back, upper_back)

        has_files_table = (
            archive_conn.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='files'"
            ).fetchone()
            is not None
        )
        has_size_col = False
        if has_files_table:
            files_cols = {r[1] for r in archive_conn.execute("PRAGMA table_info(files)").fetchall()}
            has_size_col = "size" in files_cols

        paths_missing: list[str] = []
        total_bytes = 0
        if has_size_col:
            stat_row = archive_conn.execute(
                f"""
                SELECT
                    COUNT(*) AS total_count,
                    COUNT(f.size) AS known_count,
                    COALESCE(SUM(f.size), 0) AS known_bytes
                FROM archive_copies ac
                LEFT JOIN files f ON f.original_path = ac.original_path
                WHERE {range_pred}
                """,
                range_params,
            ).fetchone()
            if stat_row:
                total_bytes = int(stat_row["known_bytes"] or 0)
                if stat_row["known_count"] < stat_row["total_count"]:
                    paths_missing = [
                        r["archive_path"]
                        for r in archive_conn.execute(
                            f"""
                            SELECT ac.archive_path
                            FROM archive_copies ac
                            LEFT JOIN files f ON f.original_path = ac.original_path
                            WHERE ({range_pred}) AND f.size IS NULL
                            """,
                            range_params,
                        ).fetchall()
                    ]
        else:
            paths_missing = [
                r["archive_path"]
                for r in archive_conn.execute(
                    f"SELECT archive_path FROM archive_copies ac WHERE {range_pred}",
                    range_params,
                ).fetchall()
            ]
    finally:
        archive_conn.close()

    for p in paths_missing:
        full = ctx.output_root / p
        try:
            total_bytes += full.stat().st_size
        except OSError:
            pass
    return total_bytes
