"""iOS ChatStorage.sqlite two-phase SQL diff engine for message preservation."""

from __future__ import annotations

import contextlib
import json
import logging
import sqlite3
import sys
from datetime import UTC, datetime
from pathlib import Path

from shared.protobuf import extract_ios_sticker_audio

from ..progress import ProgressReporter
from ._common import _has_preserved_content, _load_archive_contacts_map, _merge_service_metadata
from .hydration import (
    hydrate_ios_link_previews,
    hydrate_ios_mentions_for_preservation,
)
from .ios_protobuf import (
    _extract_ios_last_msg_meta,
    _extract_ios_quoted_thumb,
    _parse_ios_receipt_poll,
    _parse_ios_receipt_reactions,
)


def _ensure_ios_diff_indexes(conn: sqlite3.Connection) -> None:
    """Ensure indexes on ZSTANZAID and fallback columns exist for fast diff performance."""
    with contextlib.suppress(sqlite3.OperationalError):
        conn.execute("CREATE INDEX IF NOT EXISTS idx_pres_cur_stanza ON ZWAMESSAGE(ZSTANZAID)")
    with contextlib.suppress(sqlite3.OperationalError):
        conn.execute(
            "CREATE INDEX IF NOT EXISTS old_db.idx_pres_old_stanza ON ZWAMESSAGE(ZSTANZAID)"
        )
    with contextlib.suppress(sqlite3.OperationalError):
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_pres_cur_fallback ON ZWAMESSAGE(ZCHATSESSION, ZMESSAGEDATE, ZISFROMME)"
        )
    with contextlib.suppress(sqlite3.OperationalError):
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_pres_cur_revoked ON ZWAMESSAGE(ZSTANZAID) WHERE ZMESSAGETYPE = 14"
        )


def diff_and_extract_ios(
    old_db_path: str, new_db_path: str, archive_db_path: str, logger: logging.Logger
) -> list[dict]:
    """
    Diff an iOS ChatStorage.sqlite against incoming new_db and extract deleted/revoked messages.
    Returns a list of normalized message dicts ready for insertion into preserved_messages.
    """
    now_iso = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    extracted_rows: list[dict] = []

    with contextlib.closing(sqlite3.connect(new_db_path)) as conn:
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA cache_size = -64000")
        conn.execute("PRAGMA temp_store = MEMORY")
        conn.execute("PRAGMA mmap_size = 268435456")
        conn.execute("ATTACH DATABASE ? AS old_db", (old_db_path,))
        conn.execute("ATTACH DATABASE ? AS arch", (archive_db_path,))
        _ensure_ios_diff_indexes(conn)

        arch_p = Path(archive_db_path).resolve()
        archive_root = (
            arch_p.parent.parent if arch_p.parent.name == "Whatsapp Databases" else arch_p.parent
        )
        old_db_dir = Path(old_db_path).resolve().parent
        old_ext_rotated = old_db_dir / "ExtChatDatabase.sqlite.old"
        old_ext_path = (
            old_ext_rotated
            if (old_db_path.endswith(".old") and old_ext_rotated.is_file())
            else (old_db_dir / "ExtChatDatabase.sqlite")
        )
        has_old_ext_album = False
        if old_ext_path.exists():
            try:
                conn.execute("ATTACH DATABASE ? AS old_ext", (str(old_ext_path),))
                ext_tables = {
                    r[0]
                    for r in conn.execute(
                        "SELECT name FROM old_ext.sqlite_master WHERE type='table'"
                    ).fetchall()
                }
                if "message_parent_association" in ext_tables:
                    mpa_cols = {
                        r[1]
                        for r in conn.execute(
                            "PRAGMA old_ext.table_info(message_parent_association)"
                        ).fetchall()
                    }
                    has_old_ext_album = {
                        "stanza_id",
                        "parent_stanza_id",
                        "type",
                    }.issubset(mpa_cols)
            except sqlite3.Error:
                has_old_ext_album = False

        old_tables = {
            r[0]
            for r in conn.execute(
                "SELECT name FROM old_db.sqlite_master WHERE type='table'"
            ).fetchall()
        }
        arch_tables = {
            r[0]
            for r in conn.execute(
                "SELECT name FROM arch.sqlite_master WHERE type='table'"
            ).fetchall()
        }
        old_cols = {r[1] for r in conn.execute("PRAGMA old_db.table_info(ZWAMESSAGE)").fetchall()}
        has_parent = "ZPARENTMESSAGE" in old_cols
        has_media = "ZWAMEDIAITEM" in old_tables
        has_profile = "ZWAPROFILEPUSHNAME" in old_tables
        has_chat_session = "ZWACHATSESSION" in old_tables
        has_group_info = "ZWAGROUPINFO" in old_tables
        has_group_member = "ZWAGROUPMEMBER" in old_tables
        has_message_info = "ZWAMESSAGEINFO" in old_tables
        has_arch_contacts = "contacts" in arch_tables
        has_arch_copies = "archive_copies" in arch_tables

        mi_cols = (
            {r[1] for r in conn.execute("PRAGMA old_db.table_info(ZWAMEDIAITEM)").fetchall()}
            if has_media
            else set()
        )
        duration_col = "mi.ZMOVIEDURATION" if "ZMOVIEDURATION" in mi_cols else "NULL"
        filesize_col = "mi.ZFILESIZE" if "ZFILESIZE" in mi_cols else "NULL"
        lat_col = "mi.ZLATITUDE" if "ZLATITUDE" in mi_cols else "NULL"
        lng_col = "mi.ZLONGITUDE" if "ZLONGITUDE" in mi_cols else "NULL"
        title_col = "mi.ZTITLE" if "ZTITLE" in mi_cols else "NULL"
        url_col = "mi.ZMEDIAURL" if "ZMEDIAURL" in mi_cols else "NULL"
        has_vcard_name = "ZVCARDNAME" in mi_cols
        has_vcard_string = "ZVCARDSTRING" in mi_cols
        vcard_data_col = "mi.ZVCARDSTRING" if has_vcard_string else "NULL"

        if has_vcard_name and "ZTITLE" in mi_cols:
            loc_name_col = """COALESCE(
                CASE WHEN m.ZMESSAGETYPE IN (5, 16) AND mi.ZVCARDNAME IS NOT NULL THEN
                    CASE WHEN INSTR(mi.ZVCARDNAME, CHAR(10)) > 0
                         THEN SUBSTR(mi.ZVCARDNAME, 1, INSTR(mi.ZVCARDNAME, CHAR(10)) - 1)
                         ELSE mi.ZVCARDNAME END
                END,
                CASE WHEN m.ZMESSAGETYPE IN (5, 16) THEN NULLIF(mi.ZTITLE, '') END
            )"""
            loc_addr_col = """COALESCE(
                CASE WHEN m.ZMESSAGETYPE IN (5, 16) AND mi.ZVCARDNAME IS NOT NULL AND INSTR(mi.ZVCARDNAME, CHAR(10)) > 0
                     THEN NULLIF(SUBSTR(mi.ZVCARDNAME, INSTR(mi.ZVCARDNAME, CHAR(10)) + 1), '')
                END,
                CASE WHEN m.ZMESSAGETYPE IN (5, 16) AND mi.ZTITLE IS NOT NULL AND m.ZTEXT != mi.ZTITLE THEN NULLIF(m.ZTEXT, '') END
            )"""
        elif has_vcard_name:
            loc_name_col = """CASE WHEN m.ZMESSAGETYPE IN (5, 16) AND mi.ZVCARDNAME IS NOT NULL THEN
                CASE WHEN INSTR(mi.ZVCARDNAME, CHAR(10)) > 0
                     THEN SUBSTR(mi.ZVCARDNAME, 1, INSTR(mi.ZVCARDNAME, CHAR(10)) - 1)
                     ELSE mi.ZVCARDNAME END
            END"""
            loc_addr_col = """CASE WHEN m.ZMESSAGETYPE IN (5, 16) AND mi.ZVCARDNAME IS NOT NULL AND INSTR(mi.ZVCARDNAME, CHAR(10)) > 0
                THEN NULLIF(SUBSTR(mi.ZVCARDNAME, INSTR(mi.ZVCARDNAME, CHAR(10)) + 1), '')
            END"""
        elif "ZTITLE" in mi_cols:
            loc_name_col = "CASE WHEN m.ZMESSAGETYPE IN (5, 16) THEN NULLIF(mi.ZTITLE, '') END"
            loc_addr_col = "CASE WHEN m.ZMESSAGETYPE IN (5, 16) AND mi.ZTITLE IS NOT NULL AND m.ZTEXT != mi.ZTITLE THEN NULLIF(m.ZTEXT, '') END"
        else:
            loc_name_col = "NULL"
            loc_addr_col = "NULL"

        ios_vcs_dur = "CAST(ROUND(CAST(SUBSTR(SUBSTR(mi.ZVCARDSTRING, INSTR(mi.ZVCARDSTRING, ';') + 1), INSTR(SUBSTR(mi.ZVCARDSTRING, INSTR(mi.ZVCARDSTRING, ';') + 1), ';') + 1) AS REAL)) AS INTEGER)"
        if "ZMOVIEDURATION" in mi_cols and has_vcard_string:
            loc_dur_col = f"""CASE
                WHEN m.ZMESSAGETYPE IN (5, 16) AND mi.ZMOVIEDURATION IS NOT NULL AND mi.ZMOVIEDURATION > 0 THEN mi.ZMOVIEDURATION
                WHEN m.ZMESSAGETYPE IN (5, 16) AND mi.ZVCARDSTRING IS NOT NULL AND INSTR(mi.ZVCARDSTRING, ';') > 0 THEN {ios_vcs_dur}
            END"""
            loc_type_expr = "WHEN m.ZMESSAGETYPE = 16 OR (m.ZMESSAGETYPE = 5 AND ((mi.ZMOVIEDURATION IS NOT NULL AND mi.ZMOVIEDURATION > 0) OR (mi.ZVCARDSTRING IS NOT NULL AND INSTR(mi.ZVCARDSTRING, ';') > 0))) THEN 'live_location'"
        elif "ZMOVIEDURATION" in mi_cols:
            loc_dur_col = "CASE WHEN m.ZMESSAGETYPE IN (5, 16) THEN mi.ZMOVIEDURATION END"
            loc_type_expr = "WHEN m.ZMESSAGETYPE = 16 OR (m.ZMESSAGETYPE = 5 AND mi.ZMOVIEDURATION IS NOT NULL AND mi.ZMOVIEDURATION > 0) THEN 'live_location'"
        elif has_vcard_string:
            loc_dur_col = f"CASE WHEN m.ZMESSAGETYPE IN (5, 16) AND mi.ZVCARDSTRING IS NOT NULL AND INSTR(mi.ZVCARDSTRING, ';') > 0 THEN {ios_vcs_dur} END"
            loc_type_expr = "WHEN m.ZMESSAGETYPE = 16 OR (m.ZMESSAGETYPE = 5 AND mi.ZVCARDSTRING IS NOT NULL AND INSTR(mi.ZVCARDSTRING, ';') > 0) THEN 'live_location'"
        else:
            loc_dur_col = "NULL"
            loc_type_expr = "WHEN m.ZMESSAGETYPE = 16 THEN 'live_location'"
        media_path_col = (
            "COALESCE('Message/' || mi.ZMEDIALOCALPATH, 'vcard:' || m.Z_PK)"
            if "ZMEDIALOCALPATH" in mi_cols
            else "('vcard:' || m.Z_PK)"
        )
        media_name_col = (
            """COALESCE(
                CASE WHEN m.ZMESSAGETYPE = 8 THEN NULLIF(m.ZTEXT, '') END,
                mi.ZMEDIALOCALPATH,
                ''
            )"""
            if (has_media and "ZMEDIALOCALPATH" in mi_cols)
            else "CASE WHEN m.ZMESSAGETYPE = 8 THEN COALESCE(m.ZTEXT, '') ELSE '' END"
        )
        if "ZMEDIALOCALPATH" in mi_cols and "ZTITLE" in mi_cols:
            media_local_expr = "COALESCE(mi.ZMEDIALOCALPATH, mi.ZTITLE, '')"
        elif "ZMEDIALOCALPATH" in mi_cols:
            media_local_expr = "COALESCE(mi.ZMEDIALOCALPATH, '')"
        elif "ZTITLE" in mi_cols:
            media_local_expr = "COALESCE(mi.ZTITLE, '')"
        else:
            media_local_expr = "''"

        cs_cols = (
            {r[1] for r in conn.execute("PRAGMA old_db.table_info(ZWACHATSESSION)").fetchall()}
            if has_chat_session
            else set()
        )
        chat_partner_expr = "NULLIF(cs.ZPARTNERNAME, '')" if "ZPARTNERNAME" in cs_cols else "NULL"
        chat_contact_jid_expr = "cs.ZCONTACTJID" if "ZCONTACTJID" in cs_cols else "NULL"
        chat_group_info_expr = "cs.ZGROUPINFO" if "ZGROUPINFO" in cs_cols else "NULL"

        gi_cols = (
            {r[1] for r in conn.execute("PRAGMA old_db.table_info(ZWAGROUPINFO)").fetchall()}
            if has_group_info
            else set()
        )
        if has_group_info:
            if "ZCHATSESSION" in gi_cols:
                gi_join = "LEFT JOIN old_db.ZWAGROUPINFO gi ON gi.ZCHATSESSION = m.ZCHATSESSION"
            elif "ZGROUPINFO" in cs_cols:
                gi_join = "LEFT JOIN old_db.ZWAGROUPINFO gi ON gi.Z_PK = cs.ZGROUPINFO"
            else:
                gi_join = ""
            created_ts_col = (
                "CAST((gi.ZCREATIONDATE + 978307200) * 1000 AS INTEGER)"
                if "ZCREATIONDATE" in gi_cols
                else "NULL"
            )
            creator_jid_col = "gi.ZCREATORJID" if "ZCREATORJID" in gi_cols else "NULL"
        else:
            gi_join = ""
            created_ts_col = "NULL"
            creator_jid_col = "NULL"

        starred_col = "COALESCE(m.ZSTARRED, 0)" if "ZSTARRED" in old_cols else "0"
        action_type_col = "m.ZGROUPEVENTTYPE" if "ZGROUPEVENTTYPE" in old_cols else "NULL"
        msg_info_col = "m.ZMESSAGEINFO" if "ZMESSAGEINFO" in old_cols else "NULL"
        is_forwarded_expr = (
            "CASE WHEN (COALESCE(m.ZFLAGS, 0) & 2) != 0 THEN 1 ELSE 0 END"
            if "ZFLAGS" in old_cols
            else "0"
        )
        is_broadcast_expr = (
            "CASE WHEN m.ZTOJID LIKE '%@broadcast' THEN 1 ELSE 0 END"
            if "ZTOJID" in old_cols
            else "0"
        )
        view_once_state_expr = (
            "CASE WHEN m.ZMESSAGETYPE IN (38, 39, 53) THEN "
            "(CASE WHEN mi.ZMEDIALOCALPATH IS NULL THEN 2 ELSE 1 END) ELSE 0 END"
            if (has_media and "ZMEDIALOCALPATH" in mi_cols)
            else "CASE WHEN m.ZMESSAGETYPE IN (38, 39, 53) THEN 2 ELSE 0 END"
        )
        album_id_expr = (
            "(SELECT mpa.parent_stanza_id FROM old_ext.message_parent_association mpa "
            "WHERE mpa.stanza_id = m.ZSTANZAID AND mpa.type = 1 LIMIT 1)"
            if has_old_ext_album
            else "NULL"
        )
        chat_archived_expr = "COALESCE(cs.ZARCHIVED, 0)" if "ZARCHIVED" in cs_cols else "0"
        chat_last_msg_col = "cs.ZLASTMESSAGETEXT" if "ZLASTMESSAGETEXT" in cs_cols else "NULL"
        ios_zmeta_col = "mi.ZMETADATA" if (has_media and "ZMETADATA" in mi_cols) else "NULL"

        mi_join = "LEFT JOIN old_db.ZWAMEDIAITEM mi ON mi.Z_PK = m.ZMEDIAITEM" if has_media else ""
        pp_join = (
            "LEFT JOIN old_db.ZWAPROFILEPUSHNAME pp_phone ON pp_phone.ZJID = m.ZFROMJID"
            if has_profile
            else ""
        )
        qm_join = (
            "LEFT JOIN old_db.ZWAMESSAGE qm ON qm.Z_PK = m.ZPARENTMESSAGE" if has_parent else ""
        )
        con_sq_join = (
            "LEFT JOIN arch.contacts con_sq ON con_sq.number = SUBSTR(COALESCE(qm.ZFROMJID,''), 1, "
            "INSTR(COALESCE(qm.ZFROMJID,'') || '@', '@') - 1)"
            if (has_parent and has_arch_contacts)
            else ""
        )
        con_s_join = (
            "LEFT JOIN arch.contacts con_s ON con_s.number = SUBSTR(COALESCE(m.ZFROMJID,''), 1, "
            "INSTR(COALESCE(m.ZFROMJID,'') || '@', '@') - 1)"
            if has_arch_contacts
            else ""
        )
        con_s_arm = "NULLIF(con_s.display_name, '')," if has_arch_contacts else ""
        con_sq_arm = (
            "NULLIF(con_sq.display_name, '')," if (has_parent and has_arch_contacts) else ""
        )

        if has_parent:
            quoted_stanza_col = "qm.ZSTANZAID" if "ZSTANZAID" in old_cols else "NULL"
            if "ZMESSAGETYPE" in old_cols:
                quoted_parent_type_col = """CASE
                    WHEN qm.ZMESSAGETYPE IN (1, 38) THEN 'image'
                    WHEN qm.ZMESSAGETYPE IN (2, 39, 54) THEN 'video'
                    WHEN qm.ZMESSAGETYPE IN (3, 53) THEN 'audio'
                    WHEN qm.ZMESSAGETYPE IN (4, 14) THEN 'vcard'
                    WHEN qm.ZMESSAGETYPE IN (5, 16) THEN 'location'
                    WHEN qm.ZMESSAGETYPE = 8 THEN 'document'
                    WHEN qm.ZMESSAGETYPE = 11 THEN 'gif'
                    WHEN qm.ZMESSAGETYPE = 15 THEN 'sticker'
                    WHEN qm.ZMESSAGETYPE = 46 THEN 'poll'
                    WHEN qm.ZMESSAGETYPE = 0 THEN 'text'
                    ELSE NULL
                END"""
                quoted_text_col = """CASE
                    WHEN qm.ZTEXT IS NOT NULL AND qm.ZTEXT != '' THEN qm.ZTEXT
                    WHEN qm.ZMESSAGETYPE IN (1, 38) THEN '📷 Photo'
                    WHEN qm.ZMESSAGETYPE IN (2, 39, 54) THEN '🎥 Video'
                    WHEN qm.ZMESSAGETYPE IN (3, 53) THEN '🎵 Audio'
                    WHEN qm.ZMESSAGETYPE IN (4, 14) THEN '👤 Contact card'
                    WHEN qm.ZMESSAGETYPE IN (5, 16) THEN '📍 Location'
                    WHEN qm.ZMESSAGETYPE = 15 THEN 'Sticker'
                    WHEN qm.ZMESSAGETYPE = 46 THEN '📊 Poll'
                    ELSE ''
                END"""
            elif "ZTEXT" in old_cols:
                quoted_parent_type_col = "NULL"
                quoted_text_col = "COALESCE(qm.ZTEXT, '')"
            else:
                quoted_parent_type_col = "NULL"
                quoted_text_col = "''"
            quoted_sender_col = (
                "CASE WHEN qm.ZISFROMME = 1 THEN 'You' "
                f"ELSE COALESCE({con_sq_arm} NULLIF(qm.ZPUSHNAME, ''), '') END"
            )
            quoted_ts_col = "COALESCE(CAST((qm.ZMESSAGEDATE + 978307200) * 1000 AS INTEGER), 0)"
        else:
            quoted_stanza_col = "NULL"
            quoted_parent_type_col = "NULL"
            quoted_text_col = "''"
            quoted_sender_col = "''"
            quoted_ts_col = "0"

        pp_arm = "NULLIF(pp_phone.ZPUSHNAME, '')," if has_profile else ""
        ac_join = (
            f"""LEFT JOIN arch.archive_copies ac ON ac.original_path IN (
                {media_path_col},
                CASE WHEN {media_local_expr} != '' THEN {media_local_expr} END,
                'vcard:' || m.Z_PK
            )"""
            if has_arch_copies
            else ""
        )
        ac_path_col = "ac.archive_path" if has_arch_copies else "NULL"

        media_type_expr = f"""CASE
            WHEN m.ZMESSAGETYPE IN (6, 10) THEN 'service'
            WHEN m.ZMESSAGETYPE IN (4, 14) THEN 'vcard'
            {loc_type_expr}
            WHEN m.ZMESSAGETYPE = 5 THEN 'location'
            WHEN m.ZMESSAGETYPE = 7 THEN 'link'
            WHEN m.ZMESSAGETYPE = 46 THEN 'poll'
            WHEN m.ZMESSAGETYPE = 15 THEN 'sticker'
            WHEN m.ZMESSAGETYPE IN (1, 38) THEN 'image'
            WHEN m.ZMESSAGETYPE IN (2, 39, 54) THEN 'video'
            WHEN m.ZMESSAGETYPE IN (3, 53) THEN 'audio'
            WHEN m.ZMESSAGETYPE = 8 THEN 'document'
            WHEN m.ZMESSAGETYPE = 11 THEN 'gif'
            WHEN m.ZMESSAGETYPE IS NULL OR m.ZMESSAGETYPE = 0 THEN
                CASE WHEN m.ZTEXT IS NOT NULL
                      AND (INSTR(LOWER(m.ZTEXT), 'http://') > 0
                           OR INSTR(LOWER(m.ZTEXT), 'https://') > 0)
                     THEN 'link' ELSE 'text' END
            ELSE
                CASE
                    WHEN LOWER({media_local_expr}) LIKE '%.vcf' THEN 'vcard'
                    WHEN LOWER({media_local_expr}) LIKE '%sticker%'
                      OR LOWER({media_local_expr}) LIKE '%.webp'
                      OR LOWER({media_local_expr}) LIKE '%.was' THEN 'sticker'
                    WHEN LOWER({media_local_expr}) LIKE '%.jpg'
                      OR LOWER({media_local_expr}) LIKE '%.jpeg'
                      OR LOWER({media_local_expr}) LIKE '%.png' THEN 'image'
                    WHEN LOWER({media_local_expr}) LIKE '%.mp4'
                      OR LOWER({media_local_expr}) LIKE '%.mov' THEN 'video'
                    WHEN LOWER({media_local_expr}) LIKE '%.opus'
                      OR LOWER({media_local_expr}) LIKE '%.m4a'
                      OR LOWER({media_local_expr}) LIKE '%.mp3' THEN 'audio'
                    ELSE 'document'
                END
        END"""

        is_view_once_expr = """CASE
            WHEN m.ZMESSAGETYPE IN (38, 39, 53) THEN 1
            ELSE 0
        END"""

        row_span = conn.execute(
            "SELECT MIN(Z_PK), MAX(Z_PK), COUNT(*) FROM old_db.ZWAMESSAGE"
        ).fetchone()
        min_id, max_id, old_count = row_span[0], row_span[1], row_span[2]
        new_count = conn.execute("SELECT COUNT(*) FROM ZWAMESSAGE").fetchone()[0]
        is_device_reset = (old_count >= 100) and (new_count < old_count * 0.1)

        if old_count == 0 or min_id is None or max_id is None:
            return []

        ios_media_content_clause = (
            "(mi.ZMEDIALOCALPATH IS NOT NULL OR mi.Z_PK IS NOT NULL)" if has_media else "0 = 1"
        )
        ios_content_pred = f"""(
            (m.ZTEXT IS NOT NULL AND TRIM(m.ZTEXT) != '')
            OR {ios_media_content_clause}
            OR m.ZMESSAGETYPE IN (1, 2, 3, 4, 5, 8, 11, 15, 16, 38, 39, 46, 54)
            OR (m.ZMESSAGETYPE IN (6, 10) AND ((m.ZTEXT IS NOT NULL AND TRIM(m.ZTEXT) != '') OR {action_type_col} IS NOT NULL))
        )"""

        sql_deleted = f"""
            SELECT
                m.Z_PK AS msg_id,
                COALESCE(NULLIF(m.ZSTANZAID, ''), 'msg_' || m.Z_PK) AS stanza_id,
                COALESCE(
                    (SELECT CAST(cur_cs.Z_PK AS TEXT) FROM ZWACHATSESSION cur_cs WHERE cur_cs.ZCONTACTJID = cs.ZCONTACTJID),
                    CAST(m.ZCHATSESSION AS TEXT)
                ) AS chat_id,
                CASE WHEN {chat_group_info_expr} IS NOT NULL THEN 'group' ELSE 'contact' END AS chat_type,
                {chat_contact_jid_expr} AS chat_jid,
                CAST((m.ZMESSAGEDATE + 978307200) * 1000 AS INTEGER) AS timestamp_ms,
                COALESCE(
                    {con_s_arm}
                    {pp_arm}
                    {chat_partner_expr},
                    CASE WHEN m.ZFROMJID NOT LIKE '%@g.us' THEN NULLIF(m.ZPUSHNAME, '') END,
                    CASE WHEN m.ZFROMJID IS NOT NULL THEN '+' || SUBSTR(m.ZFROMJID, 1, INSTR(m.ZFROMJID || '@', '@') - 1) END,
                    ''
                ) AS sender,
                COALESCE(m.ZFROMJID, {chat_contact_jid_expr}) AS sender_jid,
                SUBSTR(COALESCE(m.ZFROMJID, {chat_contact_jid_expr}, ''), 1, INSTR(COALESCE(m.ZFROMJID, {chat_contact_jid_expr}, '') || '@', '@') - 1) AS sender_phone,
                m.ZISFROMME AS from_me,
                COALESCE(
                    CASE
                        WHEN m.ZMESSAGETYPE = 8 THEN NULLIF({title_col}, '')
                        WHEN m.ZMESSAGETYPE IN (1, 2, 3, 11, 38, 39, 54) THEN COALESCE(NULLIF(m.ZTEXT, ''), NULLIF({title_col}, ''))
                        ELSE m.ZTEXT
                    END,
                    ''
                ) AS text_body,
                {media_type_expr} AS media_type,
                {media_name_col} AS media_name,
                {ac_path_col} AS archive_path,
                {media_path_col} AS original_path,
                {vcard_data_col} AS vcard_data,
                NULL AS media_width,
                NULL AS media_height,
                {duration_col} AS media_duration,
                {filesize_col} AS media_size,
                {is_view_once_expr} AS is_view_once,
                {lat_col} AS latitude,
                {lng_col} AS longitude,
                {loc_name_col} AS location_name,
                {loc_addr_col} AS location_address,
                {url_col} AS location_url,
                {loc_dur_col} AS live_location_share_duration,
                {quoted_text_col} AS quoted_text,
                {quoted_sender_col} AS quoted_sender,
                {quoted_ts_col} AS quoted_ts,
                {quoted_stanza_col} AS quoted_stanza_id,
                {quoted_parent_type_col} AS quoted_parent_type,
                0 AS is_edited,
                NULL AS edited_ts,
                {starred_col} AS is_starred,
                {action_type_col} AS action_type,
                '' AS participant_name,
                {chat_partner_expr} AS _chat_subject,
                NULL AS _chat_description,
                {created_ts_col} AS _chat_created_ts,
                {creator_jid_col} AS _chat_creator_jid,
                {chat_archived_expr} AS _chat_is_archived,
                {chat_last_msg_col} AS _ios_last_msg_text,
                {ios_zmeta_col} AS _ios_zmetadata,
                m.ZCHATSESSION AS _chat_session_pk,
                {msg_info_col} AS _msg_info_pk,
                NULL AS waveform,
                {is_forwarded_expr} AS is_forwarded,
                0 AS is_frequently_forwarded,
                {is_broadcast_expr} AS is_broadcast,
                {album_id_expr} AS album_id,
                NULL AS quoted_thumbnail,
                {view_once_state_expr} AS view_once_state,
                CASE
                    WHEN {is_device_reset} THEN 'device_reset'
                    WHEN NOT EXISTS (
                        SELECT 1 FROM ZWACHATSESSION cur_cs WHERE cur_cs.ZCONTACTJID = cs.ZCONTACTJID
                    ) AND NOT EXISTS (
                        SELECT 1 FROM ZWACHATSESSION cur_cs WHERE cur_cs.Z_PK = m.ZCHATSESSION
                    ) THEN 'chat_deleted'
                    ELSE 'deleted_on_phone'
                END AS preservation_reason
            FROM old_db.ZWAMESSAGE m
            {mi_join}
            LEFT JOIN old_db.ZWACHATSESSION cs ON cs.Z_PK = m.ZCHATSESSION
            {gi_join}
            {pp_join}
            {qm_join}
            {con_s_join}
            {con_sq_join}
            {ac_join}
            WHERE m.Z_PK >= ? AND m.Z_PK < ? AND (
                (
                    m.ZSTANZAID IS NOT NULL AND m.ZSTANZAID != ''
                    AND NOT EXISTS (SELECT 1 FROM ZWAMESSAGE cur WHERE cur.ZSTANZAID = m.ZSTANZAID)
                ) OR (
                    (m.ZSTANZAID IS NULL OR m.ZSTANZAID = '')
                    AND NOT EXISTS (
                        SELECT 1 FROM ZWAMESSAGE cur
                        WHERE cur.ZCHATSESSION = m.ZCHATSESSION
                          AND cur.ZMESSAGEDATE = m.ZMESSAGEDATE
                          AND cur.ZISFROMME = m.ZISFROMME
                    )
                )
            )
            AND m.ZMESSAGETYPE != 14
            AND NOT (m.ZMESSAGETYPE IN (6, 10) AND (m.ZTEXT IS NULL OR TRIM(m.ZTEXT) = '') AND {action_type_col} IS NULL)
            AND {ios_content_pred}
        """

        sql_revoked = f"""
            SELECT
                m.Z_PK AS msg_id,
                COALESCE(NULLIF(m.ZSTANZAID, ''), 'msg_' || m.Z_PK) AS stanza_id,
                COALESCE(
                    (SELECT CAST(cur_cs.Z_PK AS TEXT) FROM ZWACHATSESSION cur_cs WHERE cur_cs.ZCONTACTJID = cs.ZCONTACTJID),
                    CAST(m.ZCHATSESSION AS TEXT)
                ) AS chat_id,
                CASE WHEN {chat_group_info_expr} IS NOT NULL THEN 'group' ELSE 'contact' END AS chat_type,
                {chat_contact_jid_expr} AS chat_jid,
                CAST((m.ZMESSAGEDATE + 978307200) * 1000 AS INTEGER) AS timestamp_ms,
                COALESCE(
                    {con_s_arm}
                    {pp_arm}
                    {chat_partner_expr},
                    CASE WHEN m.ZFROMJID NOT LIKE '%@g.us' THEN NULLIF(m.ZPUSHNAME, '') END,
                    CASE WHEN m.ZFROMJID IS NOT NULL THEN '+' || SUBSTR(m.ZFROMJID, 1, INSTR(m.ZFROMJID || '@', '@') - 1) END,
                    ''
                ) AS sender,
                COALESCE(m.ZFROMJID, {chat_contact_jid_expr}) AS sender_jid,
                SUBSTR(COALESCE(m.ZFROMJID, {chat_contact_jid_expr}, ''), 1, INSTR(COALESCE(m.ZFROMJID, {chat_contact_jid_expr}, '') || '@', '@') - 1) AS sender_phone,
                m.ZISFROMME AS from_me,
                COALESCE(
                    CASE
                        WHEN m.ZMESSAGETYPE = 8 THEN NULLIF({title_col}, '')
                        WHEN m.ZMESSAGETYPE IN (1, 2, 3, 11, 38, 39, 54) THEN COALESCE(NULLIF(m.ZTEXT, ''), NULLIF({title_col}, ''))
                        ELSE m.ZTEXT
                    END,
                    ''
                ) AS text_body,
                {media_type_expr} AS media_type,
                {media_name_col} AS media_name,
                {ac_path_col} AS archive_path,
                {media_path_col} AS original_path,
                {vcard_data_col} AS vcard_data,
                NULL AS media_width,
                NULL AS media_height,
                {duration_col} AS media_duration,
                {filesize_col} AS media_size,
                {is_view_once_expr} AS is_view_once,
                {lat_col} AS latitude,
                {lng_col} AS longitude,
                {loc_name_col} AS location_name,
                {loc_addr_col} AS location_address,
                {url_col} AS location_url,
                {loc_dur_col} AS live_location_share_duration,
                {quoted_text_col} AS quoted_text,
                {quoted_sender_col} AS quoted_sender,
                {quoted_ts_col} AS quoted_ts,
                {quoted_stanza_col} AS quoted_stanza_id,
                {quoted_parent_type_col} AS quoted_parent_type,
                0 AS is_edited,
                NULL AS edited_ts,
                {starred_col} AS is_starred,
                {action_type_col} AS action_type,
                '' AS participant_name,
                {chat_partner_expr} AS _chat_subject,
                NULL AS _chat_description,
                {created_ts_col} AS _chat_created_ts,
                {creator_jid_col} AS _chat_creator_jid,
                {chat_archived_expr} AS _chat_is_archived,
                {chat_last_msg_col} AS _ios_last_msg_text,
                {ios_zmeta_col} AS _ios_zmetadata,
                m.ZCHATSESSION AS _chat_session_pk,
                {msg_info_col} AS _msg_info_pk,
                NULL AS waveform,
                {is_forwarded_expr} AS is_forwarded,
                0 AS is_frequently_forwarded,
                {is_broadcast_expr} AS is_broadcast,
                {album_id_expr} AS album_id,
                NULL AS quoted_thumbnail,
                {view_once_state_expr} AS view_once_state,
                'revoked_by_sender' AS preservation_reason
            FROM old_db.ZWAMESSAGE m
            JOIN ZWAMESSAGE cur ON cur.ZSTANZAID = m.ZSTANZAID
            {mi_join}
            LEFT JOIN old_db.ZWACHATSESSION cs ON cs.Z_PK = m.ZCHATSESSION
            {gi_join}
            {pp_join}
            {qm_join}
            {con_s_join}
            {con_sq_join}
            {ac_join}
            WHERE m.ZMESSAGETYPE NOT IN (6, 10, 14)
              AND {ios_content_pred}
              AND cur.ZMESSAGETYPE = 14
        """

        span = max_id - min_id + 1
        chunk_size = max(5000, span // 50)
        progress = ProgressReporter("Preservation", old_count, logger, sys.stderr, 0.2)

        try:
            for start_id in range(min_id, max_id + 1, chunk_size):
                end_id = start_id + chunk_size
                for r in conn.execute(sql_deleted, (start_id, end_id)):
                    row_dict = dict(r)
                    row_dict["preserved_at"] = now_iso
                    row_dict["source_platform"] = "ios"
                    row_dict["reactions"] = None
                    row_dict["poll_data"] = None
                    row_dict["service_metadata"] = None
                    extracted_rows.append(row_dict)

                curr_progress = min(
                    old_count, int((min(end_id, max_id + 1) - min_id) / span * old_count)
                )
                progress.update(curr_progress, {"deleted": len(extracted_rows)})

            progress.update(old_count, {"deleted": len(extracted_rows)})
            deleted_count = len(extracted_rows)

            for r in conn.execute(sql_revoked):
                row_dict = dict(r)
                if not _has_preserved_content(row_dict):
                    continue
                row_dict["preserved_at"] = now_iso
                row_dict["source_platform"] = "ios"
                row_dict["reactions"] = None
                row_dict["poll_data"] = None
                row_dict["service_metadata"] = None
                extracted_rows.append(row_dict)

            revoked_count = len(extracted_rows) - deleted_count

            # Hydrate iOS chat ephemeral duration, active pins, and quoted thumbnails
            last_msg_cache: dict[str, tuple[int, dict[str, int | None]]] = {}
            for row_dict in extracted_rows:
                raw_lmt = row_dict.pop("_ios_last_msg_text", None)
                if raw_lmt:
                    if raw_lmt not in last_msg_cache:
                        last_msg_cache[raw_lmt] = _extract_ios_last_msg_meta(raw_lmt)
                    ephem_dur, pins_map = last_msg_cache[raw_lmt]
                    row_dict["_chat_ephemeral_duration"] = ephem_dur
                    stanza = row_dict.get("stanza_id")
                    if stanza and stanza in pins_map:
                        row_dict["is_pinned"] = 1
                        dur_sec = pins_map[stanza]
                        if dur_sec and row_dict.get("timestamp_ms"):
                            row_dict["pin_expiry_ts"] = (
                                int(row_dict["timestamp_ms"]) + dur_sec * 1000
                            )
                raw_zmeta = row_dict.pop("_ios_zmetadata", None)
                if raw_zmeta and row_dict.get("quoted_stanza_id"):
                    q_thumb = _extract_ios_quoted_thumb(raw_zmeta)
                    if q_thumb:
                        row_dict["quoted_thumbnail"] = q_thumb
                if raw_zmeta and row_dict.get("media_type") == "sticker":
                    sa_info = extract_ios_sticker_audio(raw_zmeta)
                    if sa_info is not None:
                        sa_payload: dict[str, object] = {
                            "mime": str(sa_info.get("mime") or "audio/ogg; codecs=opus"),
                        }
                        sa_dur = sa_info.get("duration")
                        if isinstance(sa_dur, int) and sa_dur > 0:
                            sa_payload["duration"] = sa_dur
                        _merge_service_metadata(row_dict, {"sticker_audio": sa_payload})

            # 3. Hydrate reactions and polls from ZWAMESSAGEINFO.ZRECEIPTINFO if available
            if has_message_info and extracted_rows:
                minfo_cols = {
                    r[1]
                    for r in conn.execute("PRAGMA old_db.table_info(ZWAMESSAGEINFO)").fetchall()
                }
                if "ZRECEIPTINFO" in minfo_cols:
                    info_pks = [r["_msg_info_pk"] for r in extracted_rows if r.get("_msg_info_pk")]
                    info_map: dict[int, bytes] = {}
                    if info_pks:
                        for i in range(0, len(info_pks), 900):
                            chunk = info_pks[i : i + 900]
                            ph = ",".join("?" * len(chunk))
                            sql = f"SELECT Z_PK, ZRECEIPTINFO FROM old_db.ZWAMESSAGEINFO WHERE Z_PK IN ({ph}) AND ZRECEIPTINFO IS NOT NULL"
                            with contextlib.suppress(sqlite3.OperationalError):
                                info_map.update(dict(conn.execute(sql, chunk).fetchall()))

                    if "ZMESSAGE" in minfo_cols:
                        m_pks = [r["msg_id"] for r in extracted_rows if not r.get("reactions")]
                        if m_pks:
                            for i in range(0, len(m_pks), 900):
                                chunk = m_pks[i : i + 900]
                                ph = ",".join("?" * len(chunk))
                                sql = f"SELECT ZMESSAGE, ZRECEIPTINFO FROM old_db.ZWAMESSAGEINFO WHERE ZMESSAGE IN ({ph}) AND ZRECEIPTINFO IS NOT NULL"
                                with contextlib.suppress(sqlite3.OperationalError):
                                    for row in conn.execute(sql, chunk).fetchall():
                                        info_map[row[0]] = row[1]

                    for r in extracted_rows:
                        blob = info_map.get(r.get("_msg_info_pk")) or info_map.get(r.get("msg_id"))
                        if blob:
                            if not r.get("reactions"):
                                r["reactions"] = _parse_ios_receipt_reactions(blob)
                            if r.get("media_type") == "poll" and not r.get("poll_data"):
                                r["poll_data"] = _parse_ios_receipt_poll(blob)

            # 4. Hydrate deleted group member roster
            if has_group_member and extracted_rows:
                del_group_sessions = {
                    r["chat_id"]: r["_chat_session_pk"]
                    for r in extracted_rows
                    if r.get("chat_type") == "group"
                    and r.get("preservation_reason") == "chat_deleted"
                    and r.get("_chat_session_pk")
                }
                for cid, cs_pk in del_group_sessions.items():
                    with contextlib.suppress(sqlite3.OperationalError):
                        members_sql = """
                            SELECT gm.ZMEMBERJID,
                                   COALESCE(con.display_name, gm.ZCONTACTNAME, gm.ZFIRSTNAME, '') AS name,
                                   COALESCE(gm.ZISADMIN, 0) AS rank
                            FROM old_db.ZWAGROUPMEMBER gm
                            LEFT JOIN arch.contacts con ON con.number = SUBSTR(gm.ZMEMBERJID, 1, INSTR(gm.ZMEMBERJID || '@', '@') - 1)
                            WHERE gm.ZCHATSESSION = ? AND gm.ZISACTIVE = 1
                        """
                        members = []
                        for m_row in conn.execute(members_sql, (cs_pk,)).fetchall():
                            m_jid = m_row[0] or ""
                            m_phone = m_jid.split("@")[0] if "@" in m_jid else ""
                            members.append(
                                {
                                    "jid": m_jid,
                                    "phone": f"+{m_phone}" if m_phone else "",
                                    "name": m_row[1] or "",
                                    "rank": int(m_row[2] or 0),
                                }
                            )
                        if members:
                            members_json = json.dumps(
                                members, ensure_ascii=False, separators=(",", ":")
                            )
                            for r in extracted_rows:
                                if r.get("chat_id") == cid:
                                    r["_chat_members_json"] = members_json

            # 5. Hydrate system action service metadata
            for r in extracted_rows:
                if r.get("action_type") is not None:
                    _merge_service_metadata(r, {"action_type": r["action_type"]})

            # Hydrate iOS link preview metadata and thumbnail bytes
            hydrate_ios_link_previews(
                conn,
                extracted_rows,
                old_tables,
                mi_cols,
                has_arch_copies,
                archive_root,
                old_db_dir,
            )
            hydrate_ios_mentions_for_preservation(
                conn,
                extracted_rows,
                old_tables,
                mi_cols,
                _load_archive_contacts_map(archive_db_path),
            )

            progress.finish({"deleted": deleted_count, "revoked": revoked_count})
        except Exception:
            progress.finish({"deleted": len(extracted_rows), "revoked": 0})
            raise

    logger.debug(f"iOS diff completed: {len(extracted_rows)} candidates for preservation.")
    return extracted_rows
