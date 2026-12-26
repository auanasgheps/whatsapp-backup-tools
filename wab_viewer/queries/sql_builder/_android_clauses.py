"""Android SQL join, filter, and column-expression clause builder."""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

from ._common import (
    _SUPPORTED_ANDROID_SYSTEM_ACTIONS,
    _build_android_archive_copies_join,
    _clean_user_sql,
    android_is_group_pred,
)
from ._dialects import _ANDROID_HD_DEDUP_CLAUSE

if TYPE_CHECKING:
    from ...context import SchemaCapabilities


@dataclass(frozen=True, slots=True)
class AndroidClauses:
    """Typed SQL joins, predicates, and column expressions for Android queries."""

    ad_join: str
    android_archive_copies_join: str
    android_chat_id: str
    android_chat_type: str
    android_file_path: str
    android_filter: str
    android_filter_ts: str
    android_gif_cond: str
    android_has_thumb_expr: str
    android_is_forwarded_expr: str
    android_is_freq_forwarded_expr: str
    android_latitude_col: str
    android_live_location_dur_col: str
    android_live_type_cond: str
    android_loc_join: str
    android_location_address_col: str
    android_location_name_col: str
    android_location_url_col: str
    android_longitude_col: str
    android_pinned_expr: str
    android_quoted_has_thumb_expr: str
    android_starred_expr: str
    android_text_join: str
    android_thumb_joins: str
    android_voice_cond: str
    android_waveform_col: str
    edit_is_edited_col: str
    edit_join: str
    edit_ts_col: str
    emd_join: str
    extra_poll_select: str
    is_group_chat_select: str
    j_is_lid: str
    jq_is_lid: str
    ldn_quoted_sender_arm: str
    ldn_select_joins: str
    ldn_sender_arm: str
    ldn_sender_joins: str
    m_orig_join: str
    mf_join: str
    mm_aspect_col: str
    mm_duration_col: str
    mm_height_col: str
    mm_size_col: str
    mm_width_col: str
    mrev_join: str
    mrev_pred: str
    ms_col: str
    ms_join: str
    mt_desc_col: str
    mt_preview_type_col: str
    mt_title_col: str
    mt_url_col: str
    mvom_join: str
    mvom_or: str
    quoted_msg_id_col: str
    quoted_stanza_id_col: str
    quoted_text_expr: str
    quoted_ts_col: str
    stanza_col_android: str


def build_android_clauses(caps: SchemaCapabilities) -> AndroidClauses:
    """Assemble Android SQL joins, filters, and column expressions from capabilities."""
    ms_join = (
        "LEFT JOIN message_system ms ON ms.message_row_id = m._id"
        if caps.has_message_system
        else ""
    )
    ms_col = "ms.action_type" if caps.has_message_system else "NULL"
    mrev_join = (
        "    LEFT JOIN message_revoked mrev ON mrev.message_row_id = m._id\n"
        if caps.has_message_revoked
        else ""
    )
    mrev_pred = "mrev.message_row_id IS NOT NULL" if caps.has_message_revoked else "0"

    ms_action_clause = (
        f"ms.action_type IN {tuple(_SUPPORTED_ANDROID_SYSTEM_ACTIONS)}"
        if caps.has_message_system
        else "(m.text_data IS NOT NULL AND m.text_data != '')"
    )
    android_hd_clause = _ANDROID_HD_DEDUP_CLAUSE if caps.has_android_hd else ""

    poll_subquery_parts = []
    if caps.has_message_poll:
        poll_subquery_parts.append(
            "EXISTS (SELECT 1 FROM message_poll mp WHERE mp.message_row_id = m._id)"
        )
    if caps.has_message_add_on:
        poll_subquery_parts.append(
            "EXISTS (SELECT 1 FROM message_add_on mao WHERE mao.parent_message_row_id = m._id AND mao.message_add_on_type = 67)"
        )
    extra_poll_filter = (
        f"\n        OR ({' OR '.join(poll_subquery_parts)})" if poll_subquery_parts else ""
    )
    extra_poll_select = f" OR ({' OR '.join(poll_subquery_parts)})" if poll_subquery_parts else ""
    mvom_filter_or = (
        " OR (mvom.message_row_id IS NOT NULL)" if caps.has_message_view_once_media else ""
    )
    extra_mrev_filter = (
        "\n        OR (EXISTS (SELECT 1 FROM message_revoked mrev_f WHERE mrev_f.message_row_id = m._id))"
        if caps.has_message_revoked
        else ""
    )

    android_filter = f"""
    AND (
        (m.text_data IS NOT NULL AND m.text_data != '' AND (m.message_type IS NULL OR m.message_type = 0 OR m.message_type IN (5, 16)))
        OR (m.message_type IS NOT NULL AND m.message_type != 0 AND m.message_type != 7 AND (mm.file_path IS NOT NULL OR mm.message_row_id IS NOT NULL OR m.message_type IN (1, 2, 3, 5, 9, 13, 16, 20, 28)))
        OR (m.message_type IN (4, 14))
        OR (m.message_type IN (15, 64){extra_mrev_filter})
        OR (m.message_type IN (42, 43, 82){mvom_filter_or})
        OR (m.message_type = 7 AND {ms_action_clause})
        OR (m.message_type = 66){extra_poll_filter}
    )
    {android_hd_clause}
    """
    android_filter_ts = android_filter

    ldn_sender_joins = (
        """
    LEFT JOIN _lid_map_resolved jm_lid_s ON jm_lid_s.jid_row_id = m.sender_jid_row_id
    LEFT JOIN lid_display_name ldn_s_direct ON ldn_s_direct.lid_row_id = m.sender_jid_row_id
    LEFT JOIN lid_display_name ldn_s_mapped ON ldn_s_mapped.lid_row_id = jm_lid_s.lid_row_id
    """
        if caps.has_lid_dn
        else ""
    )

    ldn_quoted_joins = (
        """
    LEFT JOIN _lid_map_resolved jm_lid_sq ON jm_lid_sq.jid_row_id = mq.sender_jid_row_id
    LEFT JOIN lid_display_name ldn_sq_direct ON ldn_sq_direct.lid_row_id = mq.sender_jid_row_id
    LEFT JOIN lid_display_name ldn_sq_mapped ON ldn_sq_mapped.lid_row_id = jm_lid_sq.lid_row_id
    """
        if caps.has_lid_dn
        else ""
    )
    ldn_select_joins = ldn_sender_joins + ldn_quoted_joins

    ldn_sender_arm = (
        """
            NULLIF(ldn_s_direct.display_name, ''),
            NULLIF(ldn_s_mapped.display_name, ''),
    """
        if caps.has_lid_dn
        else ""
    )

    ldn_quoted_sender_arm = (
        """
                 NULLIF(ldn_sq_direct.display_name, ''),
                 NULLIF(ldn_sq_mapped.display_name, ''),
    """
        if caps.has_lid_dn
        else ""
    )

    j_is_lid = "j.server = 'lid'" if caps.has_jid_server else "0"
    jq_is_lid = "jq.server = 'lid'" if caps.has_jid_server else "0"

    if caps.has_android_edit_info:
        edit_join = "LEFT JOIN message_edit_info mei ON mei.message_row_id = m._id"
        edit_is_edited_col = "CASE WHEN mei.message_row_id IS NOT NULL THEN 1 ELSE 0 END"
        edit_ts_col = "mei.edited_timestamp" if caps.has_mei_ts else "NULL"
    elif caps.has_android_add_on:
        edit_join = (
            "LEFT JOIN message_add_on mao_edit "
            "ON mao_edit.parent_message_row_id = m._id AND mao_edit.message_add_on_type = 74"
        )
        edit_is_edited_col = "CASE WHEN mao_edit._id IS NOT NULL THEN 1 ELSE 0 END"
        edit_ts_col = "mao_edit.timestamp" if caps.has_mao_ts else "NULL"
    else:
        edit_join = ""
        edit_is_edited_col = "0"
        edit_ts_col = "NULL"

    stanza_col_android = (
        "COALESCE(NULLIF(m.key_id, ''), 'msg_' || m._id)"
        if caps.has_android_key_id
        else "'msg_' || m._id"
    )

    if caps.has_message_media_map:
        emd_join = (
            "    LEFT JOIN (\n"
            "        SELECT mmm.message_row_id, emd.file_path, emd.mime_type, emd.width, emd.height, emd.file_size, emd.external_url\n"
            "        FROM message_media_map mmm\n"
            "        JOIN extended_media_data emd ON emd.row_id = mmm.media_row_id\n"
            "    ) emd_map ON emd_map.message_row_id = m._id\n"
        )
        android_file_path = "COALESCE(mm.file_path, emd_map.file_path)"
        mm_width_col = (
            "COALESCE(mm.width, emd_map.width, 0)"
            if caps.has_mm_width
            else "COALESCE(emd_map.width, 0)"
        )
        mm_height_col = (
            "COALESCE(mm.height, emd_map.height, 0)"
            if caps.has_mm_height
            else "COALESCE(emd_map.height, 0)"
        )
        mm_size_col = (
            "COALESCE(mm.file_size, emd_map.file_size, 0)"
            if caps.has_mm_size
            else "COALESCE(emd_map.file_size, 0)"
        )
    else:
        emd_join = ""
        android_file_path = "mm.file_path"
        mm_width_col = "COALESCE(mm.width, 0)" if caps.has_mm_width else "0"
        mm_height_col = "COALESCE(mm.height, 0)" if caps.has_mm_height else "0"
        mm_size_col = "COALESCE(mm.file_size, 0)" if caps.has_mm_size else "0"

    mm_duration_col = "COALESCE(mm.media_duration, 0)" if caps.has_mm_duration else "0"
    android_archive_copies_join = _build_android_archive_copies_join(android_file_path)
    android_origin_check = "m.origin = 1" if caps.has_msg_origin else "0"
    android_voice_cond = f"(m.message_type IN (2, 82) AND ({android_origin_check} OR COALESCE(ac.archive_path, {android_file_path}, '') LIKE '%Voice Notes%' OR LOWER(COALESCE(ac.archive_path, {android_file_path}, '')) LIKE '%.opus'))"
    mm_aspect_col = (
        f"CASE WHEN {mm_height_col} > 0 AND {mm_width_col} > 0 "
        f"THEN ROUND(CAST({mm_width_col} AS REAL) / CAST({mm_height_col} AS REAL), 3) "
        "ELSE 0.0 END"
    )

    android_thumb_joins = ""
    android_has_thumb_arms = []
    if caps.has_message_thumbnail:
        android_thumb_joins += "    LEFT JOIN message_thumbnail mt ON mt.message_row_id = m._id\n"
        android_has_thumb_arms.append("mt.message_row_id IS NOT NULL")
    if caps.has_media_hash_thumbnail and caps.has_mm_file_hash:
        android_thumb_joins += (
            "    LEFT JOIN media_hash_thumbnail mht ON mht.media_hash = mm.file_hash\n"
        )
        android_has_thumb_arms.append("mht.media_hash IS NOT NULL")
    if caps.has_message_quoted_media:
        android_thumb_joins += (
            "    LEFT JOIN message_quoted_media mqm ON mqm.message_row_id = m._id\n"
        )
        android_has_thumb_arms.append(
            "(mqm.message_row_id IS NOT NULL AND mqm.thumbnail IS NOT NULL)"
        )
    if caps.has_message_quoted_text:
        android_thumb_joins += (
            "    LEFT JOIN message_quoted_text mqt ON mqt.message_row_id = m._id\n"
        )
        android_has_thumb_arms.append(
            "(mqt.message_row_id IS NOT NULL AND mqt.thumbnail IS NOT NULL)"
        )
    if caps.has_message_quoted_media and caps.has_mq_key_id and caps.has_android_key_id:
        android_has_thumb_arms.append(
            "(m.message_type IN (1, 3, 9, 20, 26, 42, 43, 82) AND EXISTS ("
            "    SELECT 1 FROM message_quoted mq_orig "
            "    JOIN message_quoted_media mqm_orig ON mqm_orig.message_row_id = mq_orig.message_row_id "
            "    WHERE mq_orig.key_id = m.key_id AND mqm_orig.thumbnail IS NOT NULL"
            "))"
        )
    if caps.has_message_quoted_text and caps.has_mq_key_id and caps.has_android_key_id:
        android_has_thumb_arms.append(
            "(m.message_type = 0 AND EXISTS ("
            "    SELECT 1 FROM message_quoted mq_orig "
            "    JOIN message_quoted_text mqt_orig ON mqt_orig.message_row_id = mq_orig.message_row_id "
            "    WHERE mq_orig.key_id = m.key_id AND mqt_orig.thumbnail IS NOT NULL"
            "))"
        )

    android_has_thumb_expr = (
        "CASE WHEN " + " OR ".join(android_has_thumb_arms) + " THEN 1 ELSE 0 END"
        if android_has_thumb_arms
        else "0"
    )

    quoted_msg_id_col = "NULL"
    quoted_stanza_id_col = "NULL"
    quoted_ts_col = "COALESCE(mq.timestamp, 0)"
    m_orig_join = ""
    if caps.has_android_key_id and caps.has_mq_key_id:
        pm_clause = (
            "AND (m_orig.chat_row_id = mq.parent_message_chat_row_id OR mq.parent_message_chat_row_id IS NULL) "
            if caps.has_mq_pm_chat
            else ""
        )
        m_orig_join = f"    LEFT JOIN message m_orig ON m_orig.key_id = mq.key_id {pm_clause}\n"
        if caps.has_message_thumbnail:
            m_orig_join += (
                "    LEFT JOIN message_thumbnail mt_orig ON mt_orig.message_row_id = m_orig._id\n"
            )
        if caps.has_media_hash_thumbnail and caps.has_mm_file_hash:
            m_orig_join += (
                "    LEFT JOIN message_media mm_orig ON mm_orig.message_row_id = m_orig._id\n"
                "    LEFT JOIN media_hash_thumbnail mht_orig ON mht_orig.media_hash = mm_orig.file_hash\n"
            )
        if caps.has_message_quoted_media:
            m_orig_join += "    LEFT JOIN message_quoted_media mqm_orig ON mqm_orig.message_row_id = m_orig._id\n"
        if caps.has_message_quoted_text:
            m_orig_join += "    LEFT JOIN message_quoted_text mqt_orig ON mqt_orig.message_row_id = m_orig._id\n"
        quoted_msg_id_col = "m_orig._id"
        quoted_stanza_id_col = "mq.key_id"
        quoted_ts_col = "COALESCE(NULLIF(mq.timestamp, 0), m_orig.timestamp, 0)"

    quoted_thumb_conds = []
    if caps.has_message_quoted_media:
        quoted_thumb_conds.append("(mqm.message_row_id IS NOT NULL AND mqm.thumbnail IS NOT NULL)")
    if caps.has_message_quoted_text:
        quoted_thumb_conds.append("(mqt.message_row_id IS NOT NULL AND mqt.thumbnail IS NOT NULL)")
    if caps.has_android_key_id and caps.has_mq_key_id:
        if caps.has_message_thumbnail:
            quoted_thumb_conds.append(
                "(mt_orig.message_row_id IS NOT NULL AND mt_orig.thumbnail IS NOT NULL)"
            )
        if caps.has_media_hash_thumbnail and caps.has_mm_file_hash:
            quoted_thumb_conds.append(
                "(mht_orig.media_hash IS NOT NULL AND mht_orig.thumbnail IS NOT NULL)"
            )
        if caps.has_message_quoted_media:
            quoted_thumb_conds.append(
                "(mqm_orig.message_row_id IS NOT NULL AND mqm_orig.thumbnail IS NOT NULL)"
            )
        if caps.has_message_quoted_text:
            quoted_thumb_conds.append(
                "(mqt_orig.message_row_id IS NOT NULL AND mqt_orig.thumbnail IS NOT NULL)"
            )
        quoted_thumb_conds.append("(m_orig.message_type IN (1, 3, 9, 13, 20, 26, 28, 42, 43, 81))")
    if caps.has_mq_msg_type:
        quoted_thumb_conds.append("(mq.message_type IN (1, 3, 9, 13, 20, 26, 28, 42, 43, 81))")

    android_quoted_has_thumb_expr = (
        f"CASE WHEN {' OR '.join(quoted_thumb_conds)} THEN 1 ELSE 0 END"
        if quoted_thumb_conds
        else "0"
    )

    orig_text_arm = (
        "NULLIF(m_orig.text_data, ''),\n            "
        if (caps.has_android_key_id and caps.has_mq_key_id)
        else ""
    )
    orig_gif_arm = (
        " OR (m_orig.message_type = 13)" if (caps.has_android_key_id and caps.has_mq_key_id) else ""
    )
    if caps.has_mq_msg_type:
        quoted_text_expr = f"""COALESCE(
            NULLIF(mq.text_data, ''),
            {orig_text_arm}CASE
                WHEN mq.message_type = 13{orig_gif_arm} THEN '🎞️ GIF'
                WHEN mq.message_type IN (1, 42) THEN '📷 Photo'
                WHEN mq.message_type IN (2, 82) THEN '🎵 Audio'
                WHEN mq.message_type IN (3, 43) THEN '🎥 Video'
                WHEN mq.message_type = 5 THEN '📍 Location'
                WHEN mq.message_type = 16 THEN '📍 Live location'
                WHEN mq.message_type = 20 THEN 'Sticker'
                WHEN mq.message_type = 66 THEN 'Poll'
            END,
            ''
        )"""
    else:
        quoted_text_expr = f"COALESCE(NULLIF(mq.text_data, ''), {orig_text_arm}'')"

    is_group_chat_select = android_is_group_pred(
        caps.has_jid_server, caps.has_jid_raw_string, "c", "j_chat"
    )

    android_chat_id = f"""
        CASE
            WHEN ({is_group_chat_select}) THEN CAST(m.chat_row_id AS TEXT)
            ELSE COALESCE(
                {_clean_user_sql("j_chat_real.user")},
                {_clean_user_sql("j_chat.user")},
                CAST(m.chat_row_id AS TEXT)
            )
        END
    """
    android_chat_type = f"CASE WHEN ({is_group_chat_select}) THEN 'group' ELSE 'contact' END"

    android_text_join = (
        "    LEFT JOIN message_text mtxt ON mtxt.message_row_id = m._id\n"
        if caps.has_message_text
        else ""
    )
    android_loc_join = (
        "    LEFT JOIN message_location ml ON ml.message_row_id = m._id\n"
        if caps.has_message_location
        else ""
    )
    android_latitude_col = "ml.latitude" if caps.has_ml_lat else "NULL"
    android_longitude_col = "ml.longitude" if caps.has_ml_lng else "NULL"
    android_location_name_col = "ml.place_name" if caps.has_ml_name else "NULL"
    android_location_address_col = "ml.place_address" if caps.has_ml_address else "NULL"
    android_location_url_col = "ml.url" if caps.has_ml_url else "NULL"
    android_live_location_dur_col = (
        "ml.live_location_share_duration" if caps.has_ml_duration else "NULL"
    )
    android_live_type_cond = (
        "WHEN m.message_type = 16 OR (m.message_type = 5 AND ml.live_location_share_duration IS NOT NULL AND ml.live_location_share_duration > 0) THEN 'live_location'"
        if caps.has_ml_duration
        else "WHEN m.message_type = 16 THEN 'live_location'"
    )
    mt_title_col = "NULLIF(mtxt.page_title, '')" if caps.has_mt_title else "NULL"
    mt_desc_col = "NULLIF(mtxt.description, '')" if caps.has_mt_desc else "NULL"
    mt_url_col = "NULLIF(mtxt.url, '')" if caps.has_mt_url else "NULL"
    mt_preview_type_col = "COALESCE(mtxt.preview_type, 0)" if caps.has_mt_preview_type else "0"
    mvom_join = (
        "    LEFT JOIN message_view_once_media mvom ON mvom.message_row_id = m._id\n"
        if caps.has_message_view_once_media
        else ""
    )
    mvom_or = " OR mvom.message_row_id IS NOT NULL" if caps.has_message_view_once_media else ""

    android_gif_attr_cond = (
        "(mm.gif_attribution IS NOT NULL AND mm.gif_attribution > 0)"
        if caps.has_mm_gif_attribution
        else "0=1"
    )
    android_gif_cond = f"""(
        m.message_type = 13
        OR {android_gif_attr_cond}
        OR COALESCE(mm.file_path, '') LIKE '%WhatsApp Animated Gifs/%'
        OR COALESCE(mm.file_path, '') LIKE '%/Animated Gifs/%'
        OR COALESCE(mm.file_path, '') LIKE '%/GIF-%'
        OR COALESCE(mm.file_path, '') LIKE 'GIF-%'
        OR COALESCE(ac.archive_path, '') LIKE '%WhatsApp Animated Gifs/%'
        OR COALESCE(ac.archive_path, '') LIKE '%/Animated Gifs/%'
        OR COALESCE(ac.archive_path, '') LIKE '%/GIF-%'
        OR COALESCE(ac.archive_path, '') LIKE '%.gif'
    )"""

    has_starred_col = caps.has_msg_starred
    android_starred_expr = "COALESCE(m.starred, 0)" if has_starred_col else "0"
    pin_table_join = (
        "LEFT JOIN message_add_on_pin_in_chat mao_pic ON mao_pic.message_add_on_row_id = mao_pin._id\n        "
        if caps.has_pin_in_chat_table
        else ""
    )
    pin_table_cond = (
        "AND (mao_pic.pin_in_chat_state IS NULL OR mao_pic.pin_in_chat_state = 1) "
        if caps.has_pin_in_chat_table
        else ""
    )
    pin_latest_cond = (
        "AND mao_pin._id = ("
        "SELECT MAX(mao_sub._id) FROM message_add_on mao_sub "
        "WHERE mao_sub.parent_message_row_id = m._id AND mao_sub.message_add_on_type = 79) "
        if caps.has_pin_in_chat_table
        else ""
    )
    android_pinned_expr = (
        "CASE WHEN EXISTS ("
        "SELECT 1 FROM message_add_on mao_pin "
        f"{pin_table_join}"
        "WHERE mao_pin.parent_message_row_id = m._id "
        "AND mao_pin.message_add_on_type = 79 "
        f"{pin_table_cond}"
        f"{pin_latest_cond}"
        ") THEN 1 ELSE 0 END"
        if caps.has_android_add_on
        else "0"
    )

    android_waveform_col = "ad.waveform" if caps.has_audio_data else "NULL"
    ad_join = (
        "    LEFT JOIN audio_data ad ON ad.message_row_id = m._id\n" if caps.has_audio_data else ""
    )
    mf_join = (
        "    LEFT JOIN message_forwarded mf ON mf.message_row_id = m._id\n"
        if caps.has_message_forwarded
        else ""
    )
    if caps.has_msg_origination_flags and caps.has_message_forwarded:
        android_is_forwarded_expr = (
            "CASE WHEN ((COALESCE(m.origination_flags, 0) & 1) != 0"
            " OR mf.message_row_id IS NOT NULL) THEN 1 ELSE 0 END"
        )
    elif caps.has_msg_origination_flags:
        android_is_forwarded_expr = (
            "CASE WHEN (COALESCE(m.origination_flags, 0) & 1) != 0 THEN 1 ELSE 0 END"
        )
    elif caps.has_message_forwarded:
        android_is_forwarded_expr = "CASE WHEN mf.message_row_id IS NOT NULL THEN 1 ELSE 0 END"
    else:
        android_is_forwarded_expr = "0"

    android_is_freq_forwarded_expr = (
        "CASE WHEN COALESCE(mf.forward_score, 0) >= 5 THEN 1 ELSE 0 END"
        if (caps.has_message_forwarded and caps.has_mf_forward_score)
        else "0"
    )

    return AndroidClauses(
        ad_join=ad_join,
        android_archive_copies_join=android_archive_copies_join,
        android_chat_id=android_chat_id,
        android_chat_type=android_chat_type,
        android_file_path=android_file_path,
        android_filter=android_filter,
        android_filter_ts=android_filter_ts,
        android_gif_cond=android_gif_cond,
        android_has_thumb_expr=android_has_thumb_expr,
        android_is_forwarded_expr=android_is_forwarded_expr,
        android_is_freq_forwarded_expr=android_is_freq_forwarded_expr,
        android_latitude_col=android_latitude_col,
        android_live_location_dur_col=android_live_location_dur_col,
        android_live_type_cond=android_live_type_cond,
        android_loc_join=android_loc_join,
        android_location_address_col=android_location_address_col,
        android_location_name_col=android_location_name_col,
        android_location_url_col=android_location_url_col,
        android_longitude_col=android_longitude_col,
        android_pinned_expr=android_pinned_expr,
        android_quoted_has_thumb_expr=android_quoted_has_thumb_expr,
        android_starred_expr=android_starred_expr,
        android_text_join=android_text_join,
        android_thumb_joins=android_thumb_joins,
        android_voice_cond=android_voice_cond,
        android_waveform_col=android_waveform_col,
        edit_is_edited_col=edit_is_edited_col,
        edit_join=edit_join,
        edit_ts_col=edit_ts_col,
        emd_join=emd_join,
        extra_poll_select=extra_poll_select,
        is_group_chat_select=is_group_chat_select,
        j_is_lid=j_is_lid,
        jq_is_lid=jq_is_lid,
        ldn_quoted_sender_arm=ldn_quoted_sender_arm,
        ldn_select_joins=ldn_select_joins,
        ldn_sender_arm=ldn_sender_arm,
        ldn_sender_joins=ldn_sender_joins,
        m_orig_join=m_orig_join,
        mf_join=mf_join,
        mm_aspect_col=mm_aspect_col,
        mm_duration_col=mm_duration_col,
        mm_height_col=mm_height_col,
        mm_size_col=mm_size_col,
        mm_width_col=mm_width_col,
        mrev_join=mrev_join,
        mrev_pred=mrev_pred,
        ms_col=ms_col,
        ms_join=ms_join,
        mt_desc_col=mt_desc_col,
        mt_preview_type_col=mt_preview_type_col,
        mt_title_col=mt_title_col,
        mt_url_col=mt_url_col,
        mvom_join=mvom_join,
        mvom_or=mvom_or,
        quoted_msg_id_col=quoted_msg_id_col,
        quoted_stanza_id_col=quoted_stanza_id_col,
        quoted_text_expr=quoted_text_expr,
        quoted_ts_col=quoted_ts_col,
        stanza_col_android=stanza_col_android,
    )
