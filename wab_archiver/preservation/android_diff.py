"""Android msgstore.db two-phase SQL diff engine for message preservation."""

from __future__ import annotations

import contextlib
import logging
import sqlite3
import sys
from datetime import UTC, datetime

from ..progress import ProgressReporter
from ._common import _has_preserved_content
from .android_enrichment import AndroidEnrichmentContext, enrich_android_extracted_rows


def _ensure_android_diff_indexes(conn: sqlite3.Connection) -> None:
    """Ensure indexes on key_id and fallback columns exist for fast diff performance."""
    with contextlib.suppress(sqlite3.OperationalError):
        conn.execute("DROP INDEX IF EXISTS idx_pres_cur_key_id")
    with contextlib.suppress(sqlite3.OperationalError):
        conn.execute("CREATE INDEX IF NOT EXISTS idx_message_key_id ON message(key_id)")
    with contextlib.suppress(sqlite3.OperationalError):
        conn.execute("CREATE INDEX IF NOT EXISTS idx_pres_old_key_id ON old_db.message(key_id)")
    with contextlib.suppress(sqlite3.OperationalError):
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_pres_cur_fallback ON message(chat_row_id, timestamp, from_me)"
        )
    with contextlib.suppress(sqlite3.OperationalError):
        conn.execute("DROP INDEX IF EXISTS idx_pres_cur_revoked")
    with contextlib.suppress(sqlite3.OperationalError):
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_pres_cur_revoked ON message(key_id) WHERE message_type IN (15, 64)"
        )


def diff_and_extract_android(
    old_db_path: str, new_db_path: str, archive_db_path: str, logger: logging.Logger
) -> list[dict]:
    """
    Diff an Android msgstore.db against incoming new_db and extract deleted/revoked messages.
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
        _ensure_android_diff_indexes(conn)

        # Inspect table schema in old_db, new_db, and arch to adapt queries gracefully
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
        cur_tables = {
            r[0]
            for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
        }

        has_media = "message_media" in old_tables
        has_quoted = "message_quoted" in old_tables
        has_system = "message_system" in old_tables
        has_system_participant = "message_system_chat_participant" in old_tables
        has_edit_info = "message_edit_info" in old_tables
        has_add_on = "message_add_on" in old_tables
        has_pin = "message_add_on_pin_in_chat" in old_tables
        has_location = "message_location" in old_tables
        has_vcard = "message_vcard" in old_tables
        has_poll = "message_poll" in old_tables
        has_poll_option = "message_poll_option" in old_tables
        has_view_once = "message_view_once_media" in old_tables
        has_forwarded = "message_forwarded" in old_tables
        has_quoted_media = "message_quoted_media" in old_tables
        has_association = "message_association" in old_tables
        has_group_participants = (
            "group_participant_user" in old_tables or "group_participants" in old_tables
        )
        has_jid_map = "jid_map" in old_tables
        has_chat = "chat" in old_tables
        has_jid = "jid" in old_tables
        has_cur_revoked = "message_revoked" in cur_tables
        has_arch_contacts = "contacts" in arch_tables
        has_arch_copies = "archive_copies" in arch_tables
        has_message_text = "message_text" in old_tables
        has_message_thumbnail = "message_thumbnail" in old_tables
        has_audio_data = "audio_data" in old_tables
        ad_wave_col = "ad.waveform" if has_audio_data else "NULL"

        msg_cols = (
            {r[1] for r in conn.execute("PRAGMA old_db.table_info(message)").fetchall()}
            if "message" in old_tables
            else set()
        )
        has_starred = "starred" in msg_cols
        starred_expr = "COALESCE(m.starred, 0)" if has_starred else "0"
        has_origination_flags = "origination_flags" in msg_cols
        has_broadcast = "broadcast" in msg_cols
        is_broadcast_expr = "COALESCE(m.broadcast, 0)" if has_broadcast else "0"

        jid_cols = (
            {r[1] for r in conn.execute("PRAGMA old_db.table_info(jid)").fetchall()}
            if has_jid
            else set()
        )
        has_jid_server = "server" in jid_cols
        has_jid_raw = "raw_string" in jid_cols

        if has_jid_raw and has_jid_server:
            chat_jid_sql = "COALESCE(j_chat.raw_string, CASE WHEN j_chat.server IS NOT NULL THEN j_chat.user || '@' || j_chat.server ELSE j_chat.user END)"
            sender_jid_sql = "COALESCE(j2.raw_string, j.raw_string, CASE WHEN j2.server IS NOT NULL THEN j2.user || '@' || j2.server END, CASE WHEN j.server IS NOT NULL THEN j.user || '@' || j.server END, j2.user, j.user)"
            sender_phone_sql = "COALESCE(j2.user, CASE WHEN j.server = 's.whatsapp.net' OR j.server IS NULL THEN j.user END)"
        elif has_jid_raw:
            chat_jid_sql = "COALESCE(j_chat.raw_string, j_chat.user)"
            sender_jid_sql = "COALESCE(j2.raw_string, j.raw_string, j2.user, j.user)"
            sender_phone_sql = "COALESCE(j2.user, j.user)"
        elif has_jid_server:
            chat_jid_sql = "CASE WHEN j_chat.server IS NOT NULL THEN j_chat.user || '@' || j_chat.server ELSE j_chat.user END"
            sender_jid_sql = "COALESCE(CASE WHEN j2.server IS NOT NULL THEN j2.user || '@' || j2.server END, CASE WHEN j.server IS NOT NULL THEN j.user || '@' || j.server END, j2.user, j.user)"
            sender_phone_sql = "COALESCE(j2.user, CASE WHEN j.server = 's.whatsapp.net' OR j.server IS NULL THEN j.user END)"
        else:
            chat_jid_sql = "j_chat.user"
            sender_jid_sql = "COALESCE(j2.user, j.user)"
            sender_phone_sql = "COALESCE(j2.user, j.user)"

        mm_cols = (
            {r[1] for r in conn.execute("PRAGMA old_db.table_info(message_media)").fetchall()}
            if has_media
            else set()
        )
        mm_width = "mm.width" if "width" in mm_cols else "NULL"
        mm_height = "mm.height" if "height" in mm_cols else "NULL"
        mm_duration = "mm.media_duration" if "media_duration" in mm_cols else "NULL"
        if "file_length" in mm_cols and "file_size" in mm_cols:
            mm_size = "COALESCE(mm.file_length, mm.file_size)"
        elif "file_length" in mm_cols:
            mm_size = "mm.file_length"
        elif "file_size" in mm_cols:
            mm_size = "mm.file_size"
        else:
            mm_size = "NULL"
        file_path_col = "mm.file_path" if "file_path" in mm_cols else "NULL"
        media_name_col = "mm.media_name" if "media_name" in mm_cols else "NULL"

        ml_cols = (
            {r[1] for r in conn.execute("PRAGMA old_db.table_info(message_location)").fetchall()}
            if has_location
            else set()
        )
        ml_lat = "ml.latitude" if "latitude" in ml_cols else "NULL"
        ml_lng = "ml.longitude" if "longitude" in ml_cols else "NULL"
        ml_name = "ml.place_name" if "place_name" in ml_cols else "NULL"
        ml_address = "ml.place_address" if "place_address" in ml_cols else "NULL"
        ml_url = "ml.url" if "url" in ml_cols else "NULL"
        ml_dur = (
            "ml.live_location_share_duration"
            if "live_location_share_duration" in ml_cols
            else "NULL"
        )

        mq_cols = (
            {r[1] for r in conn.execute("PRAGMA old_db.table_info(message_quoted)").fetchall()}
            if has_quoted
            else set()
        )
        mq_key_id_expr = "mq.key_id" if "key_id" in mq_cols else "NULL"
        if "message_type" in mq_cols:
            mq_parent_type_expr = """CASE
                WHEN mq.message_type = 1 THEN 'image'
                WHEN mq.message_type = 2 THEN 'audio'
                WHEN mq.message_type = 3 THEN 'video'
                WHEN mq.message_type IN (4, 14) THEN 'vcard'
                WHEN mq.message_type IN (5, 16, 18) THEN 'location'
                WHEN mq.message_type = 9 THEN 'document'
                WHEN mq.message_type = 13 THEN 'gif'
                WHEN mq.message_type = 20 THEN 'sticker'
                WHEN mq.message_type = 66 THEN 'poll'
                WHEN mq.message_type = 0 THEN 'text'
                ELSE NULL
            END"""
            mq_text_expr = """CASE
                WHEN mq.text_data IS NOT NULL AND mq.text_data != '' THEN mq.text_data
                WHEN mq.message_type = 1 THEN '📷 Photo'
                WHEN mq.message_type = 2 THEN '🎵 Audio'
                WHEN mq.message_type = 3 THEN '🎥 Video'
                WHEN mq.message_type IN (4, 14) THEN '👤 Contact card'
                WHEN mq.message_type IN (5, 16, 18) THEN '📍 Location'
                WHEN mq.message_type = 20 THEN 'Sticker'
                WHEN mq.message_type = 66 THEN '📊 Poll'
                ELSE ''
            END"""
        elif "text_data" in mq_cols:
            mq_parent_type_expr = "NULL"
            mq_text_expr = "COALESCE(mq.text_data, '')"
        else:
            mq_parent_type_expr = "NULL"
            mq_text_expr = "''"
        quoted_ts_col = "mq.timestamp" if "timestamp" in mq_cols else "0"
        quoted_from_me_col = "mq.from_me" if "from_me" in mq_cols else "0"

        chat_cols = (
            {r[1] for r in conn.execute("PRAGMA old_db.table_info(chat)").fetchall()}
            if has_chat
            else set()
        )
        chat_created_ts_expr = "c.created_timestamp" if "created_timestamp" in chat_cols else "NULL"
        chat_desc_expr = "c.description" if "description" in chat_cols else "NULL"
        chat_subject_expr = "c.subject" if "subject" in chat_cols else "NULL"
        _group_parts = [f"{chat_subject_expr} IS NOT NULL"]
        if has_jid_server:
            _group_parts.append("COALESCE(j_chat.server, '') = 'g.us'")
        if has_jid_raw:
            _group_parts.append("COALESCE(j_chat.raw_string, '') LIKE '%@g.us'")
        is_group_expr = f"({' OR '.join(_group_parts)})"
        chat_gjid_expr = "c.jid_row_id" if "jid_row_id" in chat_cols else "NULL"
        chat_ephemeral_expr = (
            "COALESCE(c.ephemeral_expiration, 0)" if "ephemeral_expiration" in chat_cols else "0"
        )
        chat_archived_expr = "COALESCE(c.archived, 0)" if "archived" in chat_cols else "0"
        chat_creator_jid_expr = (
            "(SELECT j_cr.raw_string FROM old_db.jid j_cr WHERE j_cr._id = c.creator_jid_row_id)"
            if ("creator_jid_row_id" in chat_cols and has_jid)
            else "NULL"
        )

        mf_cols = (
            {r[1] for r in conn.execute("PRAGMA old_db.table_info(message_forwarded)").fetchall()}
            if has_forwarded
            else set()
        )
        has_mf_forward_score = "forward_score" in mf_cols
        mf_join = (
            "LEFT JOIN old_db.message_forwarded mf ON mf.message_row_id = m._id"
            if has_forwarded
            else ""
        )
        if has_origination_flags and has_forwarded:
            is_forwarded_expr = (
                "CASE WHEN ((COALESCE(m.origination_flags, 0) & 1) != 0"
                " OR mf.message_row_id IS NOT NULL) THEN 1 ELSE 0 END"
            )
        elif has_origination_flags:
            is_forwarded_expr = (
                "CASE WHEN (COALESCE(m.origination_flags, 0) & 1) != 0 THEN 1 ELSE 0 END"
            )
        elif has_forwarded:
            is_forwarded_expr = "CASE WHEN mf.message_row_id IS NOT NULL THEN 1 ELSE 0 END"
        else:
            is_forwarded_expr = "0"
        is_freq_forwarded_expr = (
            "CASE WHEN COALESCE(mf.forward_score, 0) >= 5 THEN 1 ELSE 0 END"
            if (has_forwarded and has_mf_forward_score)
            else "0"
        )

        mqm_cols = (
            {
                r[1]
                for r in conn.execute("PRAGMA old_db.table_info(message_quoted_media)").fetchall()
            }
            if has_quoted_media
            else set()
        )
        has_mqm_thumbnail = "thumbnail" in mqm_cols
        mqm_join = (
            "LEFT JOIN old_db.message_quoted_media mqm ON mqm.message_row_id = m._id"
            if (has_quoted_media and has_mqm_thumbnail)
            else ""
        )
        quoted_thumb_expr = "mqm.thumbnail" if (has_quoted_media and has_mqm_thumbnail) else "NULL"

        mvom_cols = (
            {
                r[1]
                for r in conn.execute(
                    "PRAGMA old_db.table_info(message_view_once_media)"
                ).fetchall()
            }
            if has_view_once
            else set()
        )
        has_mvom_state = "state" in mvom_cols
        view_once_state_expr = (
            "COALESCE(mvom.state, CASE WHEN m.message_type IN (42, 43, 82) THEN 1 ELSE 0 END)"
            if (has_view_once and has_mvom_state)
            else "CASE WHEN m.message_type IN (42, 43, 82) THEN 1 ELSE 0 END"
        )
        ma_cols = (
            {r[1] for r in conn.execute("PRAGMA old_db.table_info(message_association)").fetchall()}
            if has_association
            else set()
        )
        has_valid_association = {
            "parent_message_row_id",
            "child_message_row_id",
            "association_type",
        }.issubset(ma_cols)
        album_id_expr = (
            "(SELECT p_m.key_id FROM old_db.message_association ma "
            "JOIN old_db.message p_m ON p_m._id = ma.parent_message_row_id "
            "WHERE ma.child_message_row_id = m._id AND ma.association_type = 13 LIMIT 1)"
            if has_valid_association
            else "NULL"
        )

        mm_join = (
            "LEFT JOIN old_db.message_media mm ON mm.message_row_id = m._id" if has_media else ""
        )
        mq_join = (
            "LEFT JOIN old_db.message_quoted mq ON mq.message_row_id = m._id" if has_quoted else ""
        )
        ms_join = (
            "LEFT JOIN old_db.message_system ms ON ms.message_row_id = m._id" if has_system else ""
        )
        mscp_join = (
            "LEFT JOIN old_db.message_system_chat_participant mscp ON mscp.message_row_id = m._id\n"
            "LEFT JOIN old_db.jid j_mscp ON j_mscp._id = mscp.user_jid_row_id"
            if (has_system and has_system_participant and has_jid)
            else ""
        )
        ml_join = (
            "LEFT JOIN old_db.message_location ml ON ml.message_row_id = m._id"
            if has_location
            else ""
        )
        mv_join = (
            "LEFT JOIN old_db.message_vcard mv ON mv.message_row_id = m._id" if has_vcard else ""
        )
        ad_join = (
            "LEFT JOIN old_db.audio_data ad ON ad.message_row_id = m._id" if has_audio_data else ""
        )
        mvom_join = (
            "LEFT JOIN old_db.message_view_once_media mvom ON mvom.message_row_id = m._id"
            if has_view_once
            else ""
        )
        edit_join = (
            "LEFT JOIN old_db.message_edit_info mei ON mei.message_row_id = m._id"
            if has_edit_info
            else ""
        )
        jm_join = (
            "LEFT JOIN old_db.jid_map jm ON jm.lid_row_id = m.sender_jid_row_id\n"
            "LEFT JOIN old_db.jid j2 ON j2._id = jm.jid_row_id"
            if has_jid_map
            else "LEFT JOIN old_db.jid j2 ON 0 = 1"
        )
        jmq_join = (
            "LEFT JOIN old_db.jid_map jmq ON jmq.lid_row_id = mq.sender_jid_row_id\n"
            "LEFT JOIN old_db.jid jq2 ON jq2._id = jmq.jid_row_id"
            if (has_jid_map and has_quoted)
            else "LEFT JOIN old_db.jid jq2 ON 0 = 1"
        )
        jq_join = (
            "LEFT JOIN old_db.jid jq ON jq._id = mq.sender_jid_row_id"
            if has_quoted
            else "LEFT JOIN old_db.jid jq ON 0 = 1"
        )
        con_s_join = (
            "LEFT JOIN arch.contacts con_s ON con_s.number = COALESCE(j2.user, j.user)"
            if has_arch_contacts
            else ""
        )
        con_sq_join = (
            "LEFT JOIN arch.contacts con_sq ON con_sq.number = COALESCE(jq2.user, jq.user)"
            if has_arch_contacts
            else ""
        )
        con_mscp_join = (
            "LEFT JOIN arch.contacts con_mscp ON con_mscp.number = j_mscp.user"
            if (has_system and has_system_participant and has_jid and has_arch_contacts)
            else ""
        )
        con_s_arm = "NULLIF(con_s.display_name, '')," if has_arch_contacts else ""
        con_sq_arm = "NULLIF(con_sq.display_name, '')," if has_arch_contacts else ""
        con_mscp_arm = (
            "NULLIF(con_mscp.display_name, ''),"
            if (has_system and has_system_participant and has_jid and has_arch_contacts)
            else ""
        )

        ac_join = (
            f"""LEFT JOIN arch.archive_copies ac ON ac.original_path IN (
                COALESCE({file_path_col}, 'vcard:' || m._id),
                REPLACE(COALESCE({file_path_col}, ''), '\\\\', '/'),
                REPLACE(COALESCE({file_path_col}, ''), '/', '\\\\'),
                CASE WHEN {file_path_col} LIKE 'WhatsApp/%' OR {file_path_col} LIKE 'WhatsApp\\\\%'
                     THEN SUBSTR(REPLACE({file_path_col}, '\\\\', '/'), 10) END,
                CASE WHEN {file_path_col} LIKE 'WhatsApp/%' OR {file_path_col} LIKE 'WhatsApp\\\\%'
                     THEN REPLACE(SUBSTR(REPLACE({file_path_col}, '\\\\', '/'), 10), '/', '\\\\') END,
                CASE WHEN {file_path_col} NOT LIKE 'WhatsApp/%' AND {file_path_col} NOT LIKE 'WhatsApp\\\\%' AND {file_path_col} IS NOT NULL
                     THEN 'WhatsApp/' || REPLACE({file_path_col}, '\\\\', '/') END,
                CASE WHEN {file_path_col} NOT LIKE 'WhatsApp/%' AND {file_path_col} NOT LIKE 'WhatsApp\\\\%' AND {file_path_col} IS NOT NULL
                     THEN 'WhatsApp\\\\' || REPLACE({file_path_col}, '/', '\\\\') END
            )"""
            if has_arch_copies
            else ""
        )
        archive_path_expr = "ac.archive_path" if has_arch_copies else "NULL"
        vcard_data_col = "mv.vcard" if has_vcard else "NULL"
        mvom_or = "OR mvom.message_row_id IS NOT NULL" if has_view_once else ""
        is_view_once_expr = f"""CASE
            WHEN m.message_type IN (42, 43, 82) {mvom_or} THEN 1
            ELSE 0
        END"""
        edit_is_edited_col = (
            "CASE WHEN mei.message_row_id IS NOT NULL THEN 1 ELSE 0 END" if has_edit_info else "0"
        )
        edit_ts_col = "mei.edited_timestamp" if has_edit_info else "NULL"
        ms_action_col = "ms.action_type" if has_system else "NULL"
        part_name_expr = (
            f"""COALESCE(
                {con_mscp_arm}
                CASE WHEN j_mscp.user IS NOT NULL THEN '+' || j_mscp.user END,
                ''
            )"""
            if (has_system and has_system_participant and has_jid)
            else "''"
        )

        poll_pred = (
            "(m.message_type = 66 OR (EXISTS (SELECT 1 FROM old_db.message_poll mp WHERE mp.message_row_id = m._id)))"
            if has_poll
            else "(m.message_type = 66)"
        )

        media_type_expr = f"""CASE
            WHEN m.message_type = 7 THEN 'service'
            WHEN m.message_type IN (4, 14) THEN 'vcard'
            WHEN m.message_type IN (5, 16, 18) THEN 'location'
            WHEN {poll_pred} THEN 'poll'
            WHEN m.message_type = 20 THEN 'sticker'
            WHEN m.message_type = 1 THEN 'image'
            WHEN m.message_type = 2 THEN 'audio'
            WHEN m.message_type = 3 THEN 'video'
            WHEN m.message_type = 9 THEN 'document'
            WHEN m.message_type = 13 THEN 'gif'
            WHEN m.message_type = 42 THEN 'image'
            WHEN m.message_type = 43 THEN 'video'
            WHEN m.message_type = 82 THEN 'audio'
            WHEN m.message_type IS NULL OR m.message_type = 0 THEN
                CASE WHEN m.text_data IS NOT NULL
                      AND (INSTR(LOWER(m.text_data), 'http://') > 0
                           OR INSTR(LOWER(m.text_data), 'https://') > 0)
                     THEN 'link' ELSE 'text' END
            ELSE
                CASE
                    WHEN LOWER(COALESCE({file_path_col}, {media_name_col}, '')) LIKE '%.vcf' THEN 'vcard'
                    WHEN LOWER(COALESCE({file_path_col}, {media_name_col}, '')) LIKE '%sticker%'
                      OR LOWER(COALESCE({file_path_col}, {media_name_col}, '')) LIKE '%.webp'
                      OR LOWER(COALESCE({file_path_col}, {media_name_col}, '')) LIKE '%.was' THEN 'sticker'
                    WHEN LOWER(COALESCE({file_path_col}, {media_name_col}, '')) LIKE '%.jpg'
                      OR LOWER(COALESCE({file_path_col}, {media_name_col}, '')) LIKE '%.jpeg'
                      OR LOWER(COALESCE({file_path_col}, {media_name_col}, '')) LIKE '%.png' THEN 'image'
                    WHEN LOWER(COALESCE({file_path_col}, {media_name_col}, '')) LIKE '%.mp4'
                      OR LOWER(COALESCE({file_path_col}, {media_name_col}, '')) LIKE '%.mov'
                      OR LOWER(COALESCE({file_path_col}, {media_name_col}, '')) LIKE '%.3gp' THEN 'video'
                    WHEN LOWER(COALESCE({file_path_col}, {media_name_col}, '')) LIKE '%.opus'
                      OR LOWER(COALESCE({file_path_col}, {media_name_col}, '')) LIKE '%.m4a'
                      OR LOWER(COALESCE({file_path_col}, {media_name_col}, '')) LIKE '%.ogg'
                      OR LOWER(COALESCE({file_path_col}, {media_name_col}, '')) LIKE '%.mp3' THEN 'audio'
                    ELSE 'document'
                END
        END"""

        # Check total messages in old vs new to detect device reset scenario
        row_span = conn.execute(
            "SELECT MIN(_id), MAX(_id), COUNT(*) FROM old_db.message"
        ).fetchone()
        min_id, max_id, old_count = row_span[0], row_span[1], row_span[2]
        new_count = conn.execute("SELECT COUNT(*) FROM message").fetchone()[0]
        is_device_reset = (old_count >= 100) and (new_count < old_count * 0.1)

        if old_count == 0 or min_id is None or max_id is None:
            return []

        # 1. Identify missing messages (deleted on device)
        sql_check_deleted = f"""
            SELECT m._id
            FROM old_db.message m
            WHERE m._id >= ? AND m._id < ? AND (
                (
                    m.key_id IS NOT NULL AND m.key_id != ''
                    AND NOT EXISTS (SELECT 1 FROM message cur WHERE cur.key_id = m.key_id)
                ) OR (
                    (m.key_id IS NULL OR m.key_id = '')
                    AND NOT EXISTS (
                        SELECT 1 FROM message cur
                        WHERE cur.chat_row_id = m.chat_row_id
                          AND cur.timestamp = m.timestamp
                          AND cur.from_me = m.from_me
                    )
                )
            )
            AND m.message_type NOT IN (15, 64)
            AND NOT (m.message_type = 7 AND (m.text_data IS NULL OR TRIM(m.text_data) = ''))
            AND (
                (m.text_data IS NOT NULL AND TRIM(m.text_data) != '')
                OR m.message_type IN (1, 2, 3, 4, 5, 9, 13, 14, 16, 20, 28, 42, 43, 66, 82)
                OR {poll_pred}
                OR (m.message_type = 7 AND m.text_data IS NOT NULL AND TRIM(m.text_data) != '')
            )
        """

        sql_deleted_template = f"""
            SELECT
                m._id AS msg_id,
                COALESCE(NULLIF(m.key_id, ''), 'msg_' || m._id) AS stanza_id,
                CASE
                    WHEN {is_group_expr} THEN
                        COALESCE(
                            (SELECT CAST(cur_c._id AS TEXT) FROM chat cur_c JOIN jid cur_j ON cur_j._id = cur_c.jid_row_id WHERE cur_j.user = j_chat.user),
                            CAST(m.chat_row_id AS TEXT)
                        )
                    ELSE COALESCE(j_chat.user, CAST(m.chat_row_id AS TEXT))
                END AS chat_id,
                CASE WHEN {is_group_expr} THEN 'group' ELSE 'contact' END AS chat_type,
                {chat_jid_sql} AS chat_jid,
                COALESCE(m.timestamp, 0) AS timestamp_ms,
                COALESCE(
                    {con_s_arm}
                    CASE WHEN COALESCE(j2.user, j.user) = '0' THEN 'WhatsApp' END,
                    CASE WHEN j2.user IS NOT NULL THEN '+' || j2.user END,
                    CASE WHEN j.user IS NOT NULL THEN '+' || j.user END,
                    ''
                ) AS sender,
                {sender_jid_sql} AS sender_jid,
                {sender_phone_sql} AS sender_phone,
                m.from_me AS from_me,
                COALESCE(NULLIF(m.text_data, ''), CASE WHEN {poll_pred} THEN 'Poll' END, '') AS text_body,
                {media_type_expr} AS media_type,
                COALESCE({media_name_col}, CASE WHEN m.message_type IN (4, 14) THEN m.text_data END, '') AS media_name,
                {archive_path_expr} AS archive_path,
                {file_path_col} AS original_path,
                {vcard_data_col} AS vcard_data,
                {mm_width} AS media_width,
                {mm_height} AS media_height,
                {mm_duration} AS media_duration,
                {mm_size} AS media_size,
                {is_view_once_expr} AS is_view_once,
                {ml_lat} AS latitude,
                {ml_lng} AS longitude,
                {ml_name} AS location_name,
                {ml_address} AS location_address,
                {ml_url} AS location_url,
                {ml_dur} AS live_location_share_duration,
                {mq_text_expr} AS quoted_text,
                CASE WHEN {quoted_from_me_col} = 1 THEN 'You'
                     ELSE COALESCE(
                         {con_sq_arm}
                         CASE WHEN jq2.user IS NOT NULL THEN '+' || jq2.user END,
                         CASE WHEN jq.user IS NOT NULL THEN '+' || jq.user END,
                         '')
                END AS quoted_sender,
                COALESCE({quoted_ts_col}, 0) AS quoted_ts,
                {mq_key_id_expr} AS quoted_stanza_id,
                {mq_parent_type_expr} AS quoted_parent_type,
                {edit_is_edited_col} AS is_edited,
                {edit_ts_col} AS edited_ts,
                {starred_expr} AS is_starred,
                {ms_action_col} AS action_type,
                {part_name_expr} AS participant_name,
                {chat_subject_expr} AS _chat_subject,
                {chat_desc_expr} AS _chat_description,
                {chat_created_ts_expr} AS _chat_created_ts,
                {chat_creator_jid_expr} AS _chat_creator_jid,
                {chat_gjid_expr} AS _chat_group_jid_id,
                {chat_ephemeral_expr} AS _chat_ephemeral_duration,
                {chat_archived_expr} AS _chat_is_archived,
                {ad_wave_col} AS waveform,
                {is_forwarded_expr} AS is_forwarded,
                {is_freq_forwarded_expr} AS is_frequently_forwarded,
                {is_broadcast_expr} AS is_broadcast,
                {album_id_expr} AS album_id,
                {quoted_thumb_expr} AS quoted_thumbnail,
                {view_once_state_expr} AS view_once_state,
                CASE
                    WHEN {is_device_reset} THEN 'device_reset'
                    WHEN NOT EXISTS (
                        SELECT 1 FROM chat cur_c
                        JOIN jid cur_j ON cur_j._id = cur_c.jid_row_id
                        WHERE cur_j.user = j_chat.user
                    ) AND NOT EXISTS (
                        SELECT 1 FROM chat cur_c WHERE cur_c._id = m.chat_row_id
                    ) THEN 'chat_deleted'
                    ELSE 'deleted_on_phone'
                END AS preservation_reason
            FROM old_db.message m
            LEFT JOIN old_db.chat c ON c._id = m.chat_row_id
            LEFT JOIN old_db.jid j_chat ON j_chat._id = c.jid_row_id
            LEFT JOIN old_db.jid j ON j._id = m.sender_jid_row_id
            {jm_join}
            {mm_join}
            {mq_join}
            {mqm_join}
            {mf_join}
            {jq_join}
            {jmq_join}
            {ms_join}
            {mscp_join}
            {ml_join}
            {mv_join}
            {mvom_join}
            {edit_join}
            {con_s_join}
            {con_sq_join}
            {con_mscp_join}
            {ac_join}
            {ad_join}
            WHERE m._id IN ({{placeholders}})
        """

        # 2. Identify revoked messages ("Delete for everyone", by sender or admin)
        media_content_clause = (
            "(mm.file_path IS NOT NULL OR mm.message_row_id IS NOT NULL)" if has_media else "0 = 1"
        )
        android_content_pred = f"""(
            (m.text_data IS NOT NULL AND m.text_data != '')
            OR {media_content_clause}
            OR m.message_type IN (1, 2, 3, 4, 5, 9, 13, 14, 16, 20, 28, 42, 43, 66, 82)
            OR {poll_pred}
        )"""

        sql_revoked = f"""
            SELECT
                m._id AS msg_id,
                COALESCE(NULLIF(m.key_id, ''), 'msg_' || m._id) AS stanza_id,
                CASE
                    WHEN {is_group_expr} THEN
                        COALESCE(
                            (SELECT CAST(cur_c._id AS TEXT) FROM chat cur_c JOIN jid cur_j ON cur_j._id = cur_c.jid_row_id WHERE cur_j.user = j_chat.user),
                            CAST(m.chat_row_id AS TEXT)
                        )
                    ELSE COALESCE(j_chat.user, CAST(m.chat_row_id AS TEXT))
                END AS chat_id,
                CASE WHEN {is_group_expr} THEN 'group' ELSE 'contact' END AS chat_type,
                {chat_jid_sql} AS chat_jid,
                COALESCE(m.timestamp, 0) AS timestamp_ms,
                COALESCE(
                    {con_s_arm}
                    CASE WHEN COALESCE(j2.user, j.user) = '0' THEN 'WhatsApp' END,
                    CASE WHEN j2.user IS NOT NULL THEN '+' || j2.user END,
                    CASE WHEN j.user IS NOT NULL THEN '+' || j.user END,
                    ''
                ) AS sender,
                {sender_jid_sql} AS sender_jid,
                {sender_phone_sql} AS sender_phone,
                m.from_me AS from_me,
                COALESCE(NULLIF(m.text_data, ''), CASE WHEN {poll_pred} THEN 'Poll' END, '') AS text_body,
                {media_type_expr} AS media_type,
                COALESCE({media_name_col}, CASE WHEN m.message_type IN (4, 14) THEN m.text_data END, '') AS media_name,
                {archive_path_expr} AS archive_path,
                {file_path_col} AS original_path,
                {vcard_data_col} AS vcard_data,
                {mm_width} AS media_width,
                {mm_height} AS media_height,
                {mm_duration} AS media_duration,
                {mm_size} AS media_size,
                {is_view_once_expr} AS is_view_once,
                {ml_lat} AS latitude,
                {ml_lng} AS longitude,
                {ml_name} AS location_name,
                {ml_address} AS location_address,
                {ml_url} AS location_url,
                {ml_dur} AS live_location_share_duration,
                {mq_text_expr} AS quoted_text,
                CASE WHEN {quoted_from_me_col} = 1 THEN 'You'
                     ELSE COALESCE(
                         {con_sq_arm}
                         CASE WHEN jq2.user IS NOT NULL THEN '+' || jq2.user END,
                         CASE WHEN jq.user IS NOT NULL THEN '+' || jq.user END,
                         '')
                END AS quoted_sender,
                COALESCE({quoted_ts_col}, 0) AS quoted_ts,
                {mq_key_id_expr} AS quoted_stanza_id,
                {mq_parent_type_expr} AS quoted_parent_type,
                {edit_is_edited_col} AS is_edited,
                {edit_ts_col} AS edited_ts,
                {starred_expr} AS is_starred,
                {ms_action_col} AS action_type,
                {part_name_expr} AS participant_name,
                {chat_subject_expr} AS _chat_subject,
                {chat_desc_expr} AS _chat_description,
                {chat_created_ts_expr} AS _chat_created_ts,
                {chat_creator_jid_expr} AS _chat_creator_jid,
                {chat_gjid_expr} AS _chat_group_jid_id,
                {chat_ephemeral_expr} AS _chat_ephemeral_duration,
                {chat_archived_expr} AS _chat_is_archived,
                {ad_wave_col} AS waveform,
                {is_forwarded_expr} AS is_forwarded,
                {is_freq_forwarded_expr} AS is_frequently_forwarded,
                {is_broadcast_expr} AS is_broadcast,
                {album_id_expr} AS album_id,
                {quoted_thumb_expr} AS quoted_thumbnail,
                {view_once_state_expr} AS view_once_state,
                CASE
                    WHEN cur.message_type = 64 THEN 'revoked_by_admin'
                    ELSE 'revoked_by_sender'
                END AS preservation_reason
            FROM old_db.message m
            JOIN message cur ON cur.key_id = m.key_id
            LEFT JOIN old_db.chat c ON c._id = m.chat_row_id
            LEFT JOIN old_db.jid j_chat ON j_chat._id = c.jid_row_id
            LEFT JOIN old_db.jid j ON j._id = m.sender_jid_row_id
            {jm_join}
            {mm_join}
            {mq_join}
            {mqm_join}
            {mf_join}
            {jq_join}
            {jmq_join}
            {ms_join}
            {mscp_join}
            {ml_join}
            {mv_join}
            {mvom_join}
            {edit_join}
            {con_s_join}
            {con_sq_join}
            {con_mscp_join}
            {ac_join}
            {ad_join}
            WHERE m.message_type NOT IN (7, 15, 64)
              AND {android_content_pred}
              AND cur.message_type IN (15, 64)
        """

        span = max_id - min_id + 1
        chunk_size = max(5000, span // 50)
        progress = ProgressReporter("Preservation", old_count, logger, sys.stderr, 0.2)

        try:
            for start_id in range(min_id, max_id + 1, chunk_size):
                end_id = start_id + chunk_size
                chunk_deleted_ids = [
                    r[0] for r in conn.execute(sql_check_deleted, (start_id, end_id)).fetchall()
                ]
                if chunk_deleted_ids:
                    sub_chunk_size = 500
                    for sc_idx in range(0, len(chunk_deleted_ids), sub_chunk_size):
                        sub_ids = chunk_deleted_ids[sc_idx : sc_idx + sub_chunk_size]
                        ph = ", ".join("?" for _ in sub_ids)
                        hydrate_query = sql_deleted_template.format(placeholders=ph)
                        for r in conn.execute(hydrate_query, sub_ids):
                            row_dict = dict(r)
                            row_dict["preserved_at"] = now_iso
                            row_dict["source_platform"] = "android"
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
                row_dict["source_platform"] = "android"
                row_dict["reactions"] = None
                row_dict["poll_data"] = None
                row_dict["service_metadata"] = None
                extracted_rows.append(row_dict)

            revoked_count = len(extracted_rows) - deleted_count

            enrich_android_extracted_rows(
                conn,
                extracted_rows,
                AndroidEnrichmentContext(
                    old_tables=old_tables,
                    archive_db_path=archive_db_path,
                    sender_jid_sql=sender_jid_sql,
                    has_add_on=has_add_on,
                    has_poll_option=has_poll_option,
                    has_pin=has_pin,
                    has_cur_revoked=has_cur_revoked,
                    has_arch_contacts=has_arch_contacts,
                    has_message_text=has_message_text,
                    has_message_thumbnail=has_message_thumbnail,
                    has_group_participants=has_group_participants,
                ),
            )

            progress.finish({"deleted": deleted_count, "revoked": revoked_count})
        except Exception:
            progress.finish({"deleted": len(extracted_rows), "revoked": 0})
            raise

    logger.debug(f"Android diff completed: {len(extracted_rows)} candidates for preservation.")
    return extracted_rows
