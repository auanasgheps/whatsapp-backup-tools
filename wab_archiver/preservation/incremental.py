"""Pre-purge incremental deletion preservation for Android msgstore.db deltas."""

from __future__ import annotations

import contextlib
import logging
import sqlite3
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path

from ._common import _load_archive_contacts_map, open_preservation_db
from .android_enrichment import (
    _hydrate_android_polls,
    _hydrate_android_sticker_audio,
    _merge_service_metadata,
)
from .hydration import (
    hydrate_android_link_previews,
    hydrate_android_mentions_for_preservation,
)
from .storage import record_preserved_calls, record_preserved_messages


@dataclass(slots=True)
class IncrementalPreservationBatch:
    """In-memory buffer accumulating pre-purge messages and calls within one increment."""

    message_rows: list[dict] = field(default_factory=list)
    call_rows: list[dict] = field(default_factory=list)


def extract_incremental_messages(
    conn: sqlite3.Connection,
    verified_ids: list[int],
    output_root: str,
    logger: logging.Logger,
    preservation_reason: str,
    deleted_chat_meta: dict[int, dict] | None,
    revoke_meta: dict | None,
    pre_edit_texts: dict[str, str] | None,
) -> list[dict]:
    """Extract and enrich messages being deleted or revoked during incremental merge without writing to disk."""
    if not verified_ids:
        return []

    now_iso = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    extracted_rows: list[dict] = []

    tables = {
        r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
    }
    has_media = "message_media" in tables
    has_quoted = "message_quoted" in tables
    has_system = "message_system" in tables
    has_system_participant = "message_system_chat_participant" in tables
    has_edit_info = "message_edit_info" in tables
    has_add_on = "message_add_on" in tables
    has_pin = "message_add_on_pin_in_chat" in tables
    has_location = "message_location" in tables
    has_vcard = "message_vcard" in tables
    has_poll = "message_poll" in tables
    has_view_once = "message_view_once_media" in tables
    has_forwarded = "message_forwarded" in tables
    has_quoted_media = "message_quoted_media" in tables
    has_association = "message_association" in tables
    has_jid_map = "jid_map" in tables
    has_chat = "chat" in tables
    has_jid = "jid" in tables
    has_message_text = "message_text" in tables
    has_message_thumbnail = "message_thumbnail" in tables
    has_audio_data = "audio_data" in tables
    ad_wave_col = "ad.waveform" if has_audio_data else "NULL"

    msg_cols = (
        {r[1] for r in conn.execute("PRAGMA table_info(message)").fetchall()}
        if "message" in tables
        else set()
    )
    has_starred = "starred" in msg_cols
    starred_expr = "COALESCE(m.starred, 0)" if has_starred else "0"
    has_origination_flags = "origination_flags" in msg_cols
    has_broadcast = "broadcast" in msg_cols
    is_broadcast_expr = "COALESCE(m.broadcast, 0)" if has_broadcast else "0"

    jid_cols = (
        {r[1] for r in conn.execute("PRAGMA table_info(jid)").fetchall()} if has_jid else set()
    )
    has_jid_server = "server" in jid_cols
    has_jid_raw = "raw_string" in jid_cols

    if has_jid_raw and has_jid_server:
        chat_jid_sql = "COALESCE(j_phone.raw_string, j_chat.raw_string, CASE WHEN j_phone.server IS NOT NULL THEN j_phone.user || '@' || j_phone.server WHEN j_chat.server IS NOT NULL THEN j_chat.user || '@' || j_chat.server ELSE j_chat.user END)"
        sender_jid_sql = "COALESCE(j2.raw_string, j.raw_string, CASE WHEN j2.server IS NOT NULL THEN j2.user || '@' || j2.server END, CASE WHEN j.server IS NOT NULL THEN j.user || '@' || j.server END, j2.user, j.user)"
        sender_phone_sql = "COALESCE(j2.user, CASE WHEN j.server = 's.whatsapp.net' OR j.server IS NULL THEN j.user END)"
    elif has_jid_raw:
        chat_jid_sql = "COALESCE(j_phone.raw_string, j_chat.raw_string, j_chat.user)"
        sender_jid_sql = "COALESCE(j2.raw_string, j.raw_string, j2.user, j.user)"
        sender_phone_sql = "COALESCE(j2.user, j.user)"
    elif has_jid_server:
        chat_jid_sql = "COALESCE(CASE WHEN j_phone.server IS NOT NULL THEN j_phone.user || '@' || j_phone.server END, CASE WHEN j_chat.server IS NOT NULL THEN j_chat.user || '@' || j_chat.server ELSE j_chat.user END)"
        sender_jid_sql = "COALESCE(CASE WHEN j2.server IS NOT NULL THEN j2.user || '@' || j2.server END, CASE WHEN j.server IS NOT NULL THEN j.user || '@' || j.server END, j2.user, j.user)"
        sender_phone_sql = "COALESCE(j2.user, CASE WHEN j.server = 's.whatsapp.net' OR j.server IS NULL THEN j.user END)"
    else:
        chat_jid_sql = "COALESCE(j_phone.user, j_chat.user)"
        sender_jid_sql = "COALESCE(j2.user, j.user)"
        sender_phone_sql = "COALESCE(j2.user, j.user)"

    chat_cols = (
        {r[1] for r in conn.execute("PRAGMA table_info(chat)").fetchall()} if has_chat else set()
    )
    chat_subject_expr = "c.subject" if "subject" in chat_cols else "NULL"
    _group_parts = [f"{chat_subject_expr} IS NOT NULL"]
    if has_jid_server:
        _group_parts.append("COALESCE(j_chat.server, '') = 'g.us'")
    if has_jid_raw:
        _group_parts.append("COALESCE(j_chat.raw_string, '') LIKE '%@g.us'")
    is_group_expr = f"({' OR '.join(_group_parts)})"
    chat_desc_expr = "c.description" if "description" in chat_cols else "NULL"
    chat_created_ts_expr = "c.created_timestamp" if "created_timestamp" in chat_cols else "NULL"
    chat_gjid_expr = "c.jid_row_id" if "jid_row_id" in chat_cols else "NULL"
    chat_ephemeral_expr = (
        "COALESCE(c.ephemeral_expiration, 0)" if "ephemeral_expiration" in chat_cols else "0"
    )
    chat_archived_expr = "COALESCE(c.archived, 0)" if "archived" in chat_cols else "0"
    chat_creator_jid_expr = (
        "(SELECT j_cr.raw_string FROM jid j_cr WHERE j_cr._id = c.creator_jid_row_id)"
        if ("creator_jid_row_id" in chat_cols and has_jid)
        else "NULL"
    )

    mf_cols = (
        {r[1] for r in conn.execute("PRAGMA table_info(message_forwarded)").fetchall()}
        if has_forwarded
        else set()
    )
    has_mf_forward_score = "forward_score" in mf_cols
    mf_join = "LEFT JOIN message_forwarded mf ON mf.message_row_id = m._id" if has_forwarded else ""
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
        {r[1] for r in conn.execute("PRAGMA table_info(message_quoted_media)").fetchall()}
        if has_quoted_media
        else set()
    )
    has_mqm_thumbnail = "thumbnail" in mqm_cols
    mqm_join = (
        "LEFT JOIN message_quoted_media mqm ON mqm.message_row_id = m._id"
        if (has_quoted_media and has_mqm_thumbnail)
        else ""
    )
    quoted_thumb_expr = "mqm.thumbnail" if (has_quoted_media and has_mqm_thumbnail) else "NULL"

    mvom_cols = (
        {r[1] for r in conn.execute("PRAGMA table_info(message_view_once_media)").fetchall()}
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
        {r[1] for r in conn.execute("PRAGMA table_info(message_association)").fetchall()}
        if has_association
        else set()
    )
    has_valid_association = {
        "parent_message_row_id",
        "child_message_row_id",
        "association_type",
    }.issubset(ma_cols)
    album_id_expr = (
        "(SELECT p_m.key_id FROM message_association ma "
        "JOIN message p_m ON p_m._id = ma.parent_message_row_id "
        "WHERE ma.child_message_row_id = m._id AND ma.association_type = 13 LIMIT 1)"
        if has_valid_association
        else "NULL"
    )

    mm_cols = (
        {r[1] for r in conn.execute("PRAGMA table_info(message_media)").fetchall()}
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
        {r[1] for r in conn.execute("PRAGMA table_info(message_location)").fetchall()}
        if has_location
        else set()
    )
    ml_lat = "ml.latitude" if "latitude" in ml_cols else "NULL"
    ml_lng = "ml.longitude" if "longitude" in ml_cols else "NULL"
    ml_name = "ml.place_name" if "place_name" in ml_cols else "NULL"
    ml_address = "ml.place_address" if "place_address" in ml_cols else "NULL"
    ml_url = "ml.url" if "url" in ml_cols else "NULL"
    ml_dur = (
        "ml.live_location_share_duration" if "live_location_share_duration" in ml_cols else "NULL"
    )

    mq_cols = (
        {r[1] for r in conn.execute("PRAGMA table_info(message_quoted)").fetchall()}
        if has_quoted
        else set()
    )
    mq_key_id_expr = "mq.key_id" if "key_id" in mq_cols else "NULL"
    mq_text_expr = "COALESCE(mq.text_data, '')" if "text_data" in mq_cols else "''"
    mq_parent_type_expr = "NULL"
    quoted_ts_col = "mq.timestamp" if "timestamp" in mq_cols else "0"
    quoted_from_me_col = "mq.from_me" if "from_me" in mq_cols else "0"

    mm_join = "LEFT JOIN message_media mm ON mm.message_row_id = m._id" if has_media else ""
    mq_join = "LEFT JOIN message_quoted mq ON mq.message_row_id = m._id" if has_quoted else ""
    ms_join = "LEFT JOIN message_system ms ON ms.message_row_id = m._id" if has_system else ""
    mscp_join = (
        "LEFT JOIN message_system_chat_participant mscp ON mscp.message_row_id = m._id\n"
        "LEFT JOIN jid j_mscp ON j_mscp._id = mscp.user_jid_row_id"
        if (has_system and has_system_participant and has_jid)
        else ""
    )
    ml_join = "LEFT JOIN message_location ml ON ml.message_row_id = m._id" if has_location else ""
    mv_join = "LEFT JOIN message_vcard mv ON mv.message_row_id = m._id" if has_vcard else ""
    mvom_join = (
        "LEFT JOIN message_view_once_media mvom ON mvom.message_row_id = m._id"
        if has_view_once
        else ""
    )
    edit_join = (
        "LEFT JOIN message_edit_info mei ON mei.message_row_id = m._id" if has_edit_info else ""
    )
    ad_join = "LEFT JOIN audio_data ad ON ad.message_row_id = m._id" if has_audio_data else ""
    jm_join = (
        "LEFT JOIN jid_map jm ON jm.lid_row_id = m.sender_jid_row_id\n"
        "LEFT JOIN jid j2 ON j2._id = jm.jid_row_id"
        if has_jid_map
        else "LEFT JOIN jid j2 ON 0 = 1"
    )
    jm_chat_join = (
        "LEFT JOIN jid_map jm_chat ON jm_chat.lid_row_id = c.jid_row_id\n"
        "LEFT JOIN jid j_phone ON j_phone._id = jm_chat.jid_row_id"
        if has_jid_map
        else "LEFT JOIN jid j_phone ON 0 = 1"
    )
    jmq_join = (
        "LEFT JOIN jid_map jmq ON jmq.lid_row_id = mq.sender_jid_row_id\n"
        "LEFT JOIN jid jq2 ON jq2._id = jmq.jid_row_id"
        if (has_jid_map and has_quoted)
        else "LEFT JOIN jid jq2 ON 0 = 1"
    )
    jq_join = (
        "LEFT JOIN jid jq ON jq._id = mq.sender_jid_row_id"
        if has_quoted
        else "LEFT JOIN jid jq ON 0 = 1"
    )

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
        "CASE WHEN j_mscp.user IS NOT NULL THEN '+' || j_mscp.user ELSE '' END"
        if (has_system and has_system_participant and has_jid)
        else "''"
    )

    poll_pred = (
        "(m.message_type = 66 OR (EXISTS (SELECT 1 FROM message_poll mp WHERE mp.message_row_id = m._id)))"
        if has_poll
        else "(m.message_type = 66)"
    )

    media_content_clause = (
        "(mm.file_path IS NOT NULL OR mm.message_row_id IS NOT NULL)" if has_media else "0 = 1"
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
        ELSE 'document'
    END"""

    sub_chunk_size = 500
    cur = conn.cursor()
    for sc_idx in range(0, len(verified_ids), sub_chunk_size):
        sub_ids = verified_ids[sc_idx : sc_idx + sub_chunk_size]
        ph = ", ".join("?" for _ in sub_ids)
        sql_extract = f"""
            SELECT
                m._id AS msg_id,
                m.chat_row_id AS _chat_row_id,
                COALESCE(NULLIF(m.key_id, ''), 'msg_' || m._id) AS stanza_id,
                CASE
                    WHEN {is_group_expr} THEN CAST(m.chat_row_id AS TEXT)
                    ELSE COALESCE(j_phone.user, j_chat.user, CAST(m.chat_row_id AS TEXT))
                END AS chat_id,
                CASE WHEN {is_group_expr} THEN 'group' ELSE 'contact' END AS chat_type,
                {chat_jid_sql} AS chat_jid,
                COALESCE(m.timestamp, 0) AS timestamp_ms,
                COALESCE(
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
                NULL AS archive_path,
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
                'deleted_on_phone' AS preservation_reason
            FROM message m
            LEFT JOIN chat c ON c._id = m.chat_row_id
            LEFT JOIN jid j_chat ON j_chat._id = c.jid_row_id
            LEFT JOIN jid j ON j._id = m.sender_jid_row_id
            {jm_join}
            {jm_chat_join}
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
            {ad_join}
            WHERE m._id IN ({ph})
              AND m.message_type NOT IN (15, 64)
              AND NOT (m.message_type = 7 AND (m.text_data IS NULL OR TRIM(m.text_data) = ''))
              AND (
                  (m.text_data IS NOT NULL AND TRIM(m.text_data) != '')
                  OR {media_content_clause}
                  OR m.message_type IN (1, 2, 3, 4, 5, 9, 13, 14, 16, 20, 28, 42, 43, 66, 82)
                  OR {poll_pred}
                  OR (m.message_type = 7 AND m.text_data IS NOT NULL AND TRIM(m.text_data) != '')
              )
        """
        cur.execute(sql_extract, sub_ids)
        cols = [d[0] for d in cur.description]
        for r in cur.fetchall():
            row_dict = dict(zip(cols, r))
            raw_chat_row_id = row_dict.pop("_chat_row_id", None)
            if (
                deleted_chat_meta
                and raw_chat_row_id is not None
                and int(raw_chat_row_id) in deleted_chat_meta
                and row_dict.get("chat_jid") is None
            ):
                row_dict.update(deleted_chat_meta[int(raw_chat_row_id)])
            row_dict["preservation_reason"] = preservation_reason
            row_dict["preserved_at"] = now_iso
            row_dict["source_platform"] = "android"
            row_dict["reactions"] = None
            row_dict["poll_data"] = None
            row_dict["service_metadata"] = None
            extracted_rows.append(row_dict)

    if not extracted_rows:
        return []

    arch_db_path = Path(output_root) / ".wa_media_archiver.db"
    contacts_map = _load_archive_contacts_map(arch_db_path)

    # Resolve contact display names, pre-edit text, admin revoke metadata, and system action metadata
    for row in extracted_rows:
        if contacts_map:
            s_phone = row.get("sender_phone")
            if s_phone and str(s_phone) in contacts_map and row.get("sender") != "WhatsApp":
                row["sender"] = contacts_map[str(s_phone)]
            q_sender = row.get("quoted_sender") or ""
            if q_sender.startswith("+") and q_sender[1:] in contacts_map:
                row["quoted_sender"] = contacts_map[q_sender[1:]]
            p_name = row.get("participant_name") or ""
            if p_name.startswith("+") and p_name[1:] in contacts_map:
                row["participant_name"] = contacts_map[p_name[1:]]

        if pre_edit_texts:
            stanza_id = row.get("stanza_id")
            if stanza_id and stanza_id in pre_edit_texts and not row.get("original_text_body"):
                orig_text = pre_edit_texts[stanza_id]
                if orig_text and orig_text != row.get("text_body"):
                    row["original_text_body"] = orig_text
                    row["is_edited"] = 1

        if preservation_reason == "revoked_by_admin" and revoke_meta:
            admin_phone = revoke_meta.get("admin_phone") or ""
            admin_name = (
                contacts_map.get(str(admin_phone)) if (contacts_map and admin_phone) else None
            )
            if not admin_name and admin_phone:
                admin_name = f"+{admin_phone}"
            _merge_service_metadata(
                row,
                {
                    "revoked_by": "admin",
                    "admin_jid": revoke_meta.get("admin_jid"),
                    "admin_name": admin_name or "",
                    "revoke_timestamp": revoke_meta.get("revoke_timestamp"),
                },
            )

        if row.get("media_type") == "service" or row.get("action_type") is not None:
            if row.get("action_type") is not None:
                _merge_service_metadata(
                    row,
                    {
                        "action_type": row.get("action_type"),
                        "participant_name": row.get("participant_name") or "",
                    },
                )

    # Resolve archive_path from .wa_media_archiver.db archive_copies when available
    orig_paths = sorted({r["original_path"] for r in extracted_rows if r.get("original_path")})
    if orig_paths and arch_db_path.is_file():
        with contextlib.closing(
            sqlite3.connect(f"file:{arch_db_path}?mode=ro", uri=True)
        ) as ac_conn:
            path_to_archive: dict[str, str] = {}
            for i in range(0, len(orig_paths), 900):
                chunk = orig_paths[i : i + 900]
                ph = ",".join("?" * len(chunk))
                with contextlib.suppress(sqlite3.OperationalError):
                    for op, ap in ac_conn.execute(
                        f"SELECT original_path, archive_path FROM archive_copies WHERE original_path IN ({ph})",
                        chunk,
                    ).fetchall():
                        path_to_archive.setdefault(op, ap)
            for row in extracted_rows:
                op = row.get("original_path")
                if op and op in path_to_archive:
                    row["archive_path"] = path_to_archive[op]

    _hydrate_android_polls(conn, extracted_rows, tables, "")

    if has_add_on and extracted_rows:
        all_m_ids = [r["msg_id"] for r in extracted_rows]
        rx_chunk_size = 900
        for i in range(0, len(all_m_ids), rx_chunk_size):
            chunk = all_m_ids[i : i + rx_chunk_size]
            ph = ",".join("?" * len(chunk))
            rx_sql = f"""
                SELECT ao.parent_message_row_id AS msg_id,
                       GROUP_CONCAT(r.reaction) AS reactions
                FROM message_add_on ao
                JOIN message_add_on_reaction r ON r.message_add_on_row_id = ao._id
                WHERE ao.parent_message_row_id IN ({ph})
                GROUP BY ao.parent_message_row_id
            """
            with contextlib.suppress(sqlite3.OperationalError):
                rx_map = dict(conn.execute(rx_sql, chunk).fetchall())
                for row in extracted_rows:
                    if row["msg_id"] in rx_map:
                        row["reactions"] = rx_map[row["msg_id"]]

            if has_pin:
                ao_cols = {
                    r[1] for r in conn.execute("PRAGMA table_info(message_add_on)").fetchall()
                }
                exp_col = "ao.expiry_timestamp" if "expiry_timestamp" in ao_cols else "NULL"
                pin_sql = f"""
                    SELECT ao.parent_message_row_id, pic.pin_in_chat_state, {exp_col}
                    FROM message_add_on ao
                    JOIN message_add_on_pin_in_chat pic ON pic.message_add_on_row_id = ao._id
                    WHERE ao.parent_message_row_id IN ({ph})
                      AND ao.message_add_on_type = 79
                    ORDER BY ao._id DESC
                """
                rows_by_mid: dict[int, list[dict]] = {}
                for row in extracted_rows:
                    rows_by_mid.setdefault(row["msg_id"], []).append(row)
                seen_pin_mids: set[int] = set()
                with contextlib.suppress(sqlite3.OperationalError):
                    for mid, pin_state, exp_ts in conn.execute(pin_sql, chunk).fetchall():
                        if mid in seen_pin_mids:
                            continue
                        seen_pin_mids.add(mid)
                        for row in rows_by_mid.get(mid, ()):
                            row["is_pinned"] = 1 if pin_state == 1 else 0
                            row["pin_expiry_ts"] = exp_ts

    hydrate_android_link_previews(
        conn,
        extracted_rows,
        "",
        has_message_text,
        has_message_thumbnail,
    )
    _hydrate_android_sticker_audio(conn, extracted_rows, tables, "", arch_db_path)
    hydrate_android_mentions_for_preservation(
        conn,
        extracted_rows,
        "",
        contacts_map,
    )

    return extracted_rows


def flush_incremental_preservation(
    output_root: str,
    batch: IncrementalPreservationBatch,
    logger: logging.Logger,
) -> tuple[int, int]:
    """Commit buffered incremental message and call deletions to preserved_messages.db in one session."""
    if not batch.message_rows and not batch.call_rows:
        return 0, 0

    msg_count = 0
    call_count = 0
    with contextlib.closing(open_preservation_db(output_root)) as pres_conn:
        if batch.message_rows:
            res = record_preserved_messages(pres_conn, batch.message_rows, "android", logger)
            msg_count = res.messages
        if batch.call_rows:
            call_count = record_preserved_calls(pres_conn, batch.call_rows, "android", logger)
    return msg_count, call_count


def preserve_incremental_deletions(
    conn: sqlite3.Connection,
    verified_ids: list[int],
    output_root: str,
    logger: logging.Logger,
    preservation_reason: str = "deleted_on_phone",
    deleted_chat_meta: dict[int, dict] | None = None,
) -> int:
    """
    Extract and preserve messages being deleted during incremental merge
    directly into preserved_messages.db before they are deleted from msgstore.db.
    """
    extracted = extract_incremental_messages(
        conn,
        verified_ids,
        output_root,
        logger,
        preservation_reason,
        deleted_chat_meta,
        None,
        None,
    )
    if not extracted:
        return 0
    msg_count, _ = flush_incremental_preservation(
        output_root,
        IncrementalPreservationBatch(message_rows=extracted),
        logger,
    )
    return msg_count
