"""Android SQL query template builder."""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

from ._android_clauses import build_android_clauses
from ._common import _MEDIA_TYPE_EXPR, _clean_user_sql
from ._dialects import _ANDROID_JID_MAP, _ANDROID_TS

if TYPE_CHECKING:
    from ...context import SchemaCapabilities


@dataclass(frozen=True, slots=True)
class AndroidQueryBundle:
    """Immutable bundle of Android SQL query templates built from schema capabilities."""

    android_select: str
    android_stat_select: str
    android_stat_aggregate_select: str
    android_filter: str
    android_filter_ts: str
    android_gif_cond: str
    android_media_id_select: str
    android_emd_join: str
    android_archive_copies_join: str


def build_android_queries(caps: SchemaCapabilities) -> AndroidQueryBundle:
    """Build Android SQL query templates from detected schema capabilities."""
    c = build_android_clauses(caps)
    ad_join = c.ad_join
    android_archive_copies_join = c.android_archive_copies_join
    android_chat_id = c.android_chat_id
    android_chat_type = c.android_chat_type
    android_file_path = c.android_file_path
    android_gif_cond = c.android_gif_cond
    android_has_thumb_expr = c.android_has_thumb_expr
    android_is_forwarded_expr = c.android_is_forwarded_expr
    android_is_freq_forwarded_expr = c.android_is_freq_forwarded_expr
    android_latitude_col = c.android_latitude_col
    android_live_location_dur_col = c.android_live_location_dur_col
    android_live_type_cond = c.android_live_type_cond
    android_loc_join = c.android_loc_join
    android_location_address_col = c.android_location_address_col
    android_location_name_col = c.android_location_name_col
    android_location_url_col = c.android_location_url_col
    android_longitude_col = c.android_longitude_col
    android_pinned_expr = c.android_pinned_expr
    android_quoted_has_thumb_expr = c.android_quoted_has_thumb_expr
    android_starred_expr = c.android_starred_expr
    android_text_join = c.android_text_join
    android_thumb_joins = c.android_thumb_joins
    android_voice_cond = c.android_voice_cond
    android_waveform_col = c.android_waveform_col
    edit_is_edited_col = c.edit_is_edited_col
    edit_join = c.edit_join
    edit_ts_col = c.edit_ts_col
    emd_join = c.emd_join
    extra_poll_select = c.extra_poll_select
    is_group_chat_select = c.is_group_chat_select
    j_is_lid = c.j_is_lid
    jq_is_lid = c.jq_is_lid
    ldn_quoted_sender_arm = c.ldn_quoted_sender_arm
    ldn_select_joins = c.ldn_select_joins
    ldn_sender_arm = c.ldn_sender_arm
    ldn_sender_joins = c.ldn_sender_joins
    m_orig_join = c.m_orig_join
    mf_join = c.mf_join
    mm_aspect_col = c.mm_aspect_col
    mm_duration_col = c.mm_duration_col
    mm_height_col = c.mm_height_col
    mm_size_col = c.mm_size_col
    mm_width_col = c.mm_width_col
    mrev_join = c.mrev_join
    mrev_pred = c.mrev_pred
    ms_col = c.ms_col
    ms_join = c.ms_join
    mt_desc_col = c.mt_desc_col
    mt_preview_type_col = c.mt_preview_type_col
    mt_title_col = c.mt_title_col
    mt_url_col = c.mt_url_col
    mvom_join = c.mvom_join
    mvom_or = c.mvom_or
    quoted_msg_id_col = c.quoted_msg_id_col
    quoted_stanza_id_col = c.quoted_stanza_id_col
    quoted_text_expr = c.quoted_text_expr
    quoted_ts_col = c.quoted_ts_col
    stanza_col_android = c.stanza_col_android

    android_select = f"""
    SELECT
        m._id                                                        AS msg_id,
        {stanza_col_android}                                         AS stanza_id,
        {android_chat_id}                                           AS chat_id,
        {android_chat_type}                                         AS chat_type,
        COALESCE(m.timestamp, 0)                                     AS timestamp_ms,
        COALESCE(
            NULLIF(con_s.display_name, ''),
            NULLIF(con_s.folder, ''),
            CASE WHEN COALESCE(j2.user, CASE WHEN NOT ({j_is_lid}) THEN j.user END) = '0' THEN 'WhatsApp' END,
            CASE WHEN j2.user IS NOT NULL THEN '+' || {_clean_user_sql("j2.user")} END,
            {ldn_sender_arm}
            CASE WHEN NOT ({j_is_lid}) AND j.user IS NOT NULL THEN '+' || {_clean_user_sql("j.user")} END,
            ''
        )                                                            AS sender,
        m.from_me,
        ac.archive_path,
        CASE
            WHEN m.message_type IN (15, 64) OR {mrev_pred} THEN 'deleted'
            WHEN m.message_type = 7 AND ({ms_col} = 1 OR {ms_col} IS NULL) AND NOT ({is_group_chat_select}) THEN 'deleted'
            WHEN m.message_type = 7 THEN 'service'
            WHEN m.message_type IN (4, 14) THEN 'vcard'
            WHEN m.message_type = 20 THEN 'sticker'
            WHEN {android_gif_cond} THEN 'gif'
            WHEN m.message_type IN (1, 42) THEN 'image'
            WHEN m.message_type IN (3, 28, 43, 81) THEN 'video'
            WHEN m.message_type IN (2, 82) THEN 'audio'
            WHEN m.message_type = 9 THEN 'document'
            WHEN m.message_type = 66{extra_poll_select} THEN 'poll'
            {android_live_type_cond}
            WHEN m.message_type = 5 THEN 'location'
            WHEN m.message_type IS NULL OR m.message_type = 0 THEN
                CASE WHEN m.text_data IS NOT NULL
                      AND (INSTR(LOWER(m.text_data), 'http://') > 0
                           OR INSTR(LOWER(m.text_data), 'https://') > 0)
                     THEN 'link' ELSE 'text' END
            ELSE {_MEDIA_TYPE_EXPR.format(col=f"COALESCE({android_file_path}, mm.media_name)")}
        END                                                          AS media_type,
        COALESCE(
            CASE WHEN {android_gif_cond} THEN '' END,
            CASE WHEN {android_voice_cond} THEN 'Voice message' END,
            CASE WHEN m.message_type IN (2, 82) THEN COALESCE(NULLIF(mm.media_name, ''), 'Audio') END,
            mm.media_name,
            CASE WHEN m.message_type IN (4, 14) THEN m.text_data END,
            ''
        )                                                            AS media_name,
        COALESCE(
            m.text_data,
            CASE
                WHEN m.message_type = 64 THEN 'This message was deleted by an admin'
                WHEN (m.from_me = 1 AND (m.message_type = 15 OR {mrev_pred})) OR (m.from_me = 1 AND m.message_type = 7 AND ({ms_col} = 1 OR {ms_col} IS NULL) AND NOT ({is_group_chat_select})) THEN 'You deleted this message'
                WHEN m.message_type = 15 OR {mrev_pred} OR (m.message_type = 7 AND ({ms_col} = 1 OR {ms_col} IS NULL) AND NOT ({is_group_chat_select})) THEN 'This message was deleted'
                WHEN m.message_type IN (4, 14) THEN m.text_data
                WHEN m.message_type = 66{extra_poll_select} THEN 'Poll'
                WHEN m.message_type = 5 THEN COALESCE({android_location_name_col}, 'Location')
                WHEN m.message_type = 16 THEN 'Live Location'
            END,
            ''
        )                                                            AS text_body,
        {quoted_text_expr}                                           AS quoted_text,
        CASE WHEN mq.from_me = 1 THEN 'You'
             ELSE COALESCE(
                 NULLIF(con_sq.display_name, ''),
                 NULLIF(con_sq.folder, ''),
                 CASE WHEN jq2.user IS NOT NULL THEN '+' || {_clean_user_sql("jq2.user")} END,
                 {ldn_quoted_sender_arm}
                 CASE WHEN NOT ({jq_is_lid}) AND jq.user IS NOT NULL THEN '+' || {_clean_user_sql("jq.user")} END,
                 '') END                                             AS quoted_sender,
        COALESCE(jq2.user, jq.user)                                  AS _quoted_sender_jid,
        {quoted_ts_col}                                              AS quoted_ts,
        {quoted_msg_id_col}                                          AS quoted_msg_id,
        {quoted_stanza_id_col}                                       AS quoted_stanza_id,
        {android_quoted_has_thumb_expr}                              AS quoted_has_thumb,
        {edit_is_edited_col}                                         AS is_edited,
        {edit_ts_col}                                                AS edited_ts,
        CASE WHEN m.message_type IN (42, 43, 82){mvom_or} THEN 1 ELSE 0 END   AS is_view_once,
        CASE WHEN m.message_type IN (28, 81) THEN 1 ELSE 0 END        AS is_video_note,
        CASE WHEN {android_voice_cond} THEN 1 ELSE 0 END              AS is_voice_note,
        {android_starred_expr}                                       AS is_starred,
        {android_pinned_expr}                                        AS is_pinned,
        {android_is_forwarded_expr}                                  AS is_forwarded,
        {android_is_freq_forwarded_expr}                             AS is_frequently_forwarded,
        m.message_type                                               AS raw_msg_type,
        {ms_col}                                                     AS action_type,
        ''                                                           AS participant_name,
        {mm_width_col}                                               AS media_width,
        {mm_height_col}                                              AS media_height,
        {mm_size_col}                                                AS media_size,
        {mm_duration_col}                                            AS media_duration,
        {mm_aspect_col}                                              AS aspect_ratio,
        {android_has_thumb_expr}                                     AS has_thumbnail,
        {mt_title_col}                                               AS link_title,
        {mt_desc_col}                                                AS link_desc,
        {mt_url_col}                                                 AS link_url,
        {mt_preview_type_col}                                        AS link_preview_type,
        {android_latitude_col}                                       AS latitude,
        {android_longitude_col}                                      AS longitude,
        {android_location_name_col}                                  AS location_name,
        {android_location_address_col}                               AS location_address,
        {android_location_url_col}                                   AS location_url,
        {android_live_location_dur_col}                              AS live_location_share_duration,
        {android_waveform_col}                                       AS audio_waveform
    FROM message m
    LEFT JOIN message_media mm ON mm.message_row_id = m._id
    {ad_join}{mf_join}{emd_join}{android_thumb_joins}{android_text_join}{android_loc_join}{mvom_join}    LEFT JOIN chat c ON c._id = m.chat_row_id
    LEFT JOIN jid j_chat ON j_chat._id = c.jid_row_id
    LEFT JOIN _jid_map_resolved jm_chat ON jm_chat.lid_row_id = c.jid_row_id
    LEFT JOIN jid j_chat_real ON j_chat_real._id = jm_chat.jid_row_id
    LEFT JOIN jid j ON j._id = m.sender_jid_row_id
    {_ANDROID_JID_MAP}
    LEFT JOIN message_quoted mq ON mq.message_row_id = m._id
    {m_orig_join}    LEFT JOIN jid jq ON jq._id = mq.sender_jid_row_id
    LEFT JOIN _jid_map_resolved jmq ON jmq.lid_row_id = mq.sender_jid_row_id
    LEFT JOIN jid jq2 ON jq2._id = jmq.jid_row_id
    {ldn_select_joins}
    {ms_join}
    {mrev_join}
    {edit_join}
    LEFT JOIN _contacts_resolved con_s  ON con_s.clean_number  = {_clean_user_sql("COALESCE(j2.user, j.user)")}
    LEFT JOIN _contacts_resolved con_sq ON con_sq.clean_number = {_clean_user_sql("COALESCE(jq2.user, jq.user)")}
{android_archive_copies_join}
    """

    android_stat_select = f"""
    SELECT
        m._id                                                        AS msg_id,
        COALESCE(m.timestamp, 0)                                     AS timestamp_ms,
        COALESCE(
            NULLIF(con_s.display_name, ''),
            NULLIF(con_s.folder, ''),
            CASE WHEN COALESCE(j2.user, CASE WHEN NOT ({j_is_lid}) THEN j.user END) = '0' THEN 'WhatsApp' END,
            CASE WHEN j2.user IS NOT NULL THEN '+' || {_clean_user_sql("j2.user")} END,
            {ldn_sender_arm}
            CASE WHEN NOT ({j_is_lid}) AND j.user IS NOT NULL THEN '+' || {_clean_user_sql("j.user")} END,
            ''
        )                                                            AS sender,
        m.from_me,
        CASE
            WHEN m.message_type = 7 AND NOT (({ms_col} = 1 OR {ms_col} IS NULL) AND NOT ({is_group_chat_select})) THEN 'service'
            ELSE 'other'
        END                                                          AS media_type
    FROM message m
    LEFT JOIN message_media mm ON mm.message_row_id = m._id
    {mvom_join}
    LEFT JOIN chat c ON c._id = m.chat_row_id
    LEFT JOIN jid j_chat ON j_chat._id = c.jid_row_id
    LEFT JOIN jid j ON j._id = m.sender_jid_row_id
    {_ANDROID_JID_MAP}
    {ldn_sender_joins}
    {ms_join}
    {mrev_join}
    LEFT JOIN _contacts_resolved con_s  ON con_s.clean_number  = {_clean_user_sql("COALESCE(j2.user, j.user)")}
    """

    android_stat_aggregate_select = f"""
    SELECT
        m._id                                                        AS msg_id,
        COALESCE(m.timestamp, 0)                                     AS timestamp_ms,
        ''                                                           AS sender,
        m.from_me,
        CASE
            WHEN m.message_type = 7 AND NOT (({ms_col} = 1 OR {ms_col} IS NULL) AND NOT ({is_group_chat_select})) THEN 'service'
            ELSE 'other'
        END                                                          AS media_type
    FROM message m
    LEFT JOIN message_media mm ON mm.message_row_id = m._id
    {mvom_join}
    LEFT JOIN chat c ON c._id = m.chat_row_id
    LEFT JOIN jid j_chat ON j_chat._id = c.jid_row_id
    {ms_join}
    {mrev_join}
    """

    android_media_id_select = f"""
    SELECT DISTINCT m._id, {_ANDROID_TS} AS timestamp_ms
    FROM message m
    LEFT JOIN message_media mm ON mm.message_row_id = m._id
    {emd_join}
    {mvom_join}
    {ms_join}
{android_archive_copies_join}
    """

    return AndroidQueryBundle(
        android_select=android_select,
        android_stat_select=android_stat_select,
        android_stat_aggregate_select=android_stat_aggregate_select,
        android_filter=c.android_filter,
        android_filter_ts=c.android_filter_ts,
        android_gif_cond=android_gif_cond,
        android_media_id_select=android_media_id_select,
        android_emd_join=emd_join,
        android_archive_copies_join=android_archive_copies_join,
    )
