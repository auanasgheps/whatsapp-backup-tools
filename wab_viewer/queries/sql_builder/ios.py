"""iOS SQL query template builder."""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

from ._common import _MEDIA_TYPE_EXPR
from ._dialects import (
    _BASE_IOS_FILTER,
    _DEFAULT_IOS_IS_LINK,
    _DEFAULT_IOS_SELECT,
    _IOS_CHAT_ID,
    _IOS_CHAT_TYPE,
    _IOS_HD_DEDUP_CLAUSE,
    _IOS_SENDER_JID,
    _IOS_SENDER_RAW,
    _IOS_TS,
)

if TYPE_CHECKING:
    from ...context import SchemaCapabilities


@dataclass(frozen=True, slots=True)
class IosQueryBundle:
    """Immutable bundle of iOS SQL query templates built from schema capabilities."""

    ios_select: str
    ios_stat_aggregate_select: str | None
    ios_filter: str
    ios_filter_ts: str
    ios_is_link: str
    ios_media_id_select: str


def build_ios_queries(caps: SchemaCapabilities, source_type: str | None) -> IosQueryBundle:
    """Build iOS SQL query templates from detected schema capabilities."""
    ios_select = _DEFAULT_IOS_SELECT
    ios_stat_aggregate_select: str | None = None
    ios_filter = _BASE_IOS_FILTER
    ios_filter_ts = _BASE_IOS_FILTER
    ios_is_link = _DEFAULT_IOS_IS_LINK
    mdi_join = ""
    if source_type == "ios":
        vcard_name_ios = "mi.ZVCARDNAME" if caps.has_ios_vcard_name else "NULL"
        group_ev_col = "m.ZGROUPEVENTTYPE" if caps.has_ios_group_event else "0"
        sort_col_ios = "COALESCE(m.ZSORT, m.Z_PK)" if caps.has_ios_sort else "m.Z_PK"
        stanza_col_ios = (
            "COALESCE(NULLIF(m.ZSTANZAID, ''), 'msg_' || m.Z_PK)"
            if caps.has_ios_stanza_id
            else "'msg_' || m.Z_PK"
        )
        quoted_stanza_id_ios = "qm.ZSTANZAID" if caps.has_ios_stanza_id else "NULL"
        ios_filesize_col = "COALESCE(mi.ZFILESIZE, 0)" if caps.has_ios_filesize else "0"
        ios_duration_col = "COALESCE(mi.ZMOVIEDURATION, 0)" if caps.has_ios_duration else "0"
        ios_origin_check = "mi.ZMEDIAORIGIN = 1" if caps.has_ios_media_origin else "0"
        ios_voice_cond = f"(m.ZMESSAGETYPE IN (3, 53) AND ({ios_origin_check} OR LOWER(COALESCE(ac.archive_path, mi.ZMEDIALOCALPATH, '')) LIKE '%.opus'))"
        ios_title_col = "NULLIF(mi.ZTITLE, '')" if caps.has_ios_title else "NULL"
        ios_aspect_ratio_col = (
            "COALESCE(mi.ZASPECTRATIO, 0.0)" if caps.has_ios_aspect_ratio else "0.0"
        )
        if caps.has_ios_title and caps.has_ios_mdi_title:
            ios_link_title = "COALESCE(CASE WHEN m.ZMESSAGETYPE = 7 THEN NULLIF(mi.ZTITLE, '') END, NULLIF(mdi.ZTITLE, ''))"
        elif caps.has_ios_title:
            ios_link_title = "CASE WHEN m.ZMESSAGETYPE = 7 THEN NULLIF(mi.ZTITLE, '') END"
        elif caps.has_ios_mdi_title:
            ios_link_title = "NULLIF(mdi.ZTITLE, '')"
        else:
            ios_link_title = "NULL"

        if caps.has_ios_mediaurl and caps.has_ios_mdi_matched:
            ios_link_url = "COALESCE(CASE WHEN m.ZMESSAGETYPE = 7 THEN NULLIF(mi.ZMEDIAURL, '') END, NULLIF(mdi.ZMATCHEDTEXT, ''))"
        elif caps.has_ios_mediaurl:
            ios_link_url = "CASE WHEN m.ZMESSAGETYPE = 7 THEN NULLIF(mi.ZMEDIAURL, '') END"
        elif caps.has_ios_mdi_matched:
            ios_link_url = "NULLIF(mdi.ZMATCHEDTEXT, '')"
        else:
            ios_link_url = "NULL"

        ios_link_desc = "NULLIF(mdi.ZSUMMARY, '')" if caps.has_ios_mdi_summary else "NULL"
        ios_raw_metadata = "mi.ZMETADATA" if caps.has_ios_metadata else "NULL"
        ios_latitude_col = "mi.ZLATITUDE" if caps.has_ios_lat else "NULL"
        ios_longitude_col = "mi.ZLONGITUDE" if caps.has_ios_lng else "NULL"
        if caps.has_ios_vcard_name and caps.has_ios_title:
            ios_location_name_col = """COALESCE(
                CASE WHEN m.ZMESSAGETYPE IN (5, 16) AND mi.ZVCARDNAME IS NOT NULL THEN
                    CASE WHEN INSTR(mi.ZVCARDNAME, CHAR(10)) > 0
                         THEN SUBSTR(mi.ZVCARDNAME, 1, INSTR(mi.ZVCARDNAME, CHAR(10)) - 1)
                         ELSE mi.ZVCARDNAME END
                END,
                CASE WHEN m.ZMESSAGETYPE IN (5, 16) THEN NULLIF(mi.ZTITLE, '') END
            )"""
            ios_location_address_col = """COALESCE(
                CASE WHEN m.ZMESSAGETYPE IN (5, 16) AND mi.ZVCARDNAME IS NOT NULL AND INSTR(mi.ZVCARDNAME, CHAR(10)) > 0
                     THEN NULLIF(SUBSTR(mi.ZVCARDNAME, INSTR(mi.ZVCARDNAME, CHAR(10)) + 1), '')
                END,
                CASE WHEN m.ZMESSAGETYPE IN (5, 16) AND mi.ZTITLE IS NOT NULL AND m.ZTEXT != mi.ZTITLE THEN NULLIF(m.ZTEXT, '') END
            )"""
        elif caps.has_ios_vcard_name:
            ios_location_name_col = """CASE WHEN m.ZMESSAGETYPE IN (5, 16) AND mi.ZVCARDNAME IS NOT NULL THEN
                CASE WHEN INSTR(mi.ZVCARDNAME, CHAR(10)) > 0
                     THEN SUBSTR(mi.ZVCARDNAME, 1, INSTR(mi.ZVCARDNAME, CHAR(10)) - 1)
                     ELSE mi.ZVCARDNAME END
            END"""
            ios_location_address_col = """CASE WHEN m.ZMESSAGETYPE IN (5, 16) AND mi.ZVCARDNAME IS NOT NULL AND INSTR(mi.ZVCARDNAME, CHAR(10)) > 0
                THEN NULLIF(SUBSTR(mi.ZVCARDNAME, INSTR(mi.ZVCARDNAME, CHAR(10)) + 1), '')
            END"""
        elif caps.has_ios_title:
            ios_location_name_col = (
                "CASE WHEN m.ZMESSAGETYPE IN (5, 16) THEN NULLIF(mi.ZTITLE, '') END"
            )
            ios_location_address_col = "CASE WHEN m.ZMESSAGETYPE IN (5, 16) AND mi.ZTITLE IS NOT NULL AND m.ZTEXT != mi.ZTITLE THEN NULLIF(m.ZTEXT, '') END"
        else:
            ios_location_name_col = "NULL"
            ios_location_address_col = "NULL"

        ios_location_url_col = (
            "CASE WHEN m.ZMESSAGETYPE IN (5, 16) THEN NULLIF(mi.ZMEDIAURL, '') END"
            if caps.has_ios_mediaurl
            else "NULL"
        )
        ios_vcs_dur_expr = (
            "CAST(ROUND(CAST(SUBSTR(SUBSTR(mi.ZVCARDSTRING, INSTR(mi.ZVCARDSTRING, ';') + 1), INSTR(SUBSTR(mi.ZVCARDSTRING, INSTR(mi.ZVCARDSTRING, ';') + 1), ';') + 1) AS REAL)) AS INTEGER)"
            if caps.has_ios_vcard_string
            else "NULL"
        )
        if caps.has_ios_duration and caps.has_ios_vcard_string:
            ios_live_location_dur_col = f"""CASE
                WHEN m.ZMESSAGETYPE IN (5, 16) AND mi.ZMOVIEDURATION IS NOT NULL AND mi.ZMOVIEDURATION > 0
                    THEN mi.ZMOVIEDURATION
                WHEN m.ZMESSAGETYPE IN (5, 16) AND mi.ZVCARDSTRING IS NOT NULL AND INSTR(mi.ZVCARDSTRING, ';') > 0
                    THEN {ios_vcs_dur_expr}
            END"""
            ios_live_type_cond = "WHEN m.ZMESSAGETYPE = 16 OR (m.ZMESSAGETYPE = 5 AND ((mi.ZMOVIEDURATION IS NOT NULL AND mi.ZMOVIEDURATION > 0) OR (mi.ZVCARDSTRING IS NOT NULL AND INSTR(mi.ZVCARDSTRING, ';') > 0))) THEN 'live_location'"
        elif caps.has_ios_duration:
            ios_live_location_dur_col = (
                "CASE WHEN m.ZMESSAGETYPE IN (5, 16) THEN mi.ZMOVIEDURATION END"
            )
            ios_live_type_cond = "WHEN m.ZMESSAGETYPE = 16 OR (m.ZMESSAGETYPE = 5 AND mi.ZMOVIEDURATION IS NOT NULL AND mi.ZMOVIEDURATION > 0) THEN 'live_location'"
        elif caps.has_ios_vcard_string:
            ios_live_location_dur_col = f"CASE WHEN m.ZMESSAGETYPE IN (5, 16) AND mi.ZVCARDSTRING IS NOT NULL AND INSTR(mi.ZVCARDSTRING, ';') > 0 THEN {ios_vcs_dur_expr} END"
            ios_live_type_cond = "WHEN m.ZMESSAGETYPE = 16 OR (m.ZMESSAGETYPE = 5 AND mi.ZVCARDSTRING IS NOT NULL AND INSTR(mi.ZVCARDSTRING, ';') > 0) THEN 'live_location'"
        else:
            ios_live_location_dur_col = "NULL"
            ios_live_type_cond = "WHEN m.ZMESSAGETYPE = 16 THEN 'live_location'"
        ios_thumb_arms = []
        if "ZXMPPTHUMBPATH" in caps.mi_cols:
            ios_thumb_arms.append("mi.ZXMPPTHUMBPATH IS NOT NULL")
        if "ZTHUMBNAILLOCALPATH" in caps.mi_cols:
            ios_thumb_arms.append("mi.ZTHUMBNAILLOCALPATH IS NOT NULL")
        if caps.has_ios_mdi and caps.has_ios_mdi_thumb:
            ios_thumb_arms.append("mdi.ZTHUMBNAILPATH IS NOT NULL")
        if "ZMETADATA" in caps.mi_cols:
            ios_thumb_arms.append(
                "(m.ZMESSAGETYPE != 0 AND mi.ZMETADATA IS NOT NULL AND INSTR(mi.ZMETADATA, X'ffd8ff') > 0)"
            )
        ios_has_thumb_expr = (
            "CASE WHEN " + " OR ".join(ios_thumb_arms) + " THEN 1 ELSE 0 END"
            if ios_thumb_arms
            else "0"
        )
        ios_service_filter = (
            "OR (m.ZMESSAGETYPE IN (6, 10) AND m.ZGROUPEVENTTYPE IN (1, 2, 3, 4, 5, 6, 7, 9, 10, 12, 15, 21, 26, 36, 37, 38, 44, 50, 56, 58))"
            if caps.has_ios_group_event
            else "OR (m.ZMESSAGETYPE IN (6, 10))"
        )
        ios_service_case = (
            "WHEN m.ZMESSAGETYPE = 6 OR (m.ZMESSAGETYPE = 10 AND m.ZGROUPEVENTTYPE IS NOT NULL AND m.ZGROUPEVENTTYPE > 0) THEN 'service'"
            if caps.has_ios_group_event
            else "WHEN m.ZMESSAGETYPE IN (6, 10) THEN 'service'"
        )
        base_ios_filter = f"""
    AND (
        (m.ZTEXT IS NOT NULL AND m.ZTEXT != '' AND (m.ZMESSAGETYPE IS NULL OR m.ZMESSAGETYPE = 0))
        OR (m.ZMESSAGETYPE IS NOT NULL AND m.ZMESSAGETYPE != 0 AND m.ZMESSAGETYPE NOT IN (6, 10) AND (mi.ZMEDIALOCALPATH IS NOT NULL OR m.ZMESSAGETYPE IN (1, 2, 3, 5, 8, 11, 15, 16, 23, 38, 39, 54) OR mi.ZTITLE IS NOT NULL))
        OR (m.ZMESSAGETYPE = 4)
        OR (m.ZMESSAGETYPE = 14)
        OR (m.ZMESSAGETYPE IN (38, 39, 53))
        OR (m.ZMESSAGETYPE = 46)
        OR (m.ZMESSAGETYPE = 7)
        {ios_service_filter}
    )
    """
        base_ios_filter_ts = base_ios_filter
        if caps.has_ios_mdi and caps.has_ios_mdi_matched:
            ios_is_link = (
                "(m.ZMESSAGETYPE = 7 OR (mdi.ZMATCHEDTEXT IS NOT NULL AND mdi.ZMATCHEDTEXT != '')"
                " OR ((m.ZMESSAGETYPE IS NULL OR m.ZMESSAGETYPE = 0)"
                " AND m.ZTEXT IS NOT NULL"
                " AND (INSTR(LOWER(m.ZTEXT), 'http://') > 0"
                "      OR INSTR(LOWER(m.ZTEXT), 'https://') > 0)))"
            )
            ios_link_type_cond = "(m.ZTEXT IS NOT NULL AND (INSTR(LOWER(m.ZTEXT), 'http://') > 0 OR INSTR(LOWER(m.ZTEXT), 'https://') > 0)) OR (mdi.ZMATCHEDTEXT IS NOT NULL AND mdi.ZMATCHEDTEXT != '')"
        else:
            ios_is_link = (
                "(m.ZMESSAGETYPE = 7 OR ((m.ZMESSAGETYPE IS NULL OR m.ZMESSAGETYPE = 0)"
                " AND m.ZTEXT IS NOT NULL"
                " AND (INSTR(LOWER(m.ZTEXT), 'http://') > 0"
                "      OR INSTR(LOWER(m.ZTEXT), 'https://') > 0)))"
            )
            ios_link_type_cond = "m.ZTEXT IS NOT NULL AND (INSTR(LOWER(m.ZTEXT), 'http://') > 0 OR INSTR(LOWER(m.ZTEXT), 'https://') > 0)"

        if caps.has_ios_hd:
            ios_filter = base_ios_filter + _IOS_HD_DEDUP_CLAUSE
            ios_filter_ts = base_ios_filter_ts + _IOS_HD_DEDUP_CLAUSE
        else:
            ios_filter = base_ios_filter
            ios_filter_ts = base_ios_filter_ts

        ios_starred_expr = "COALESCE(m.ZSTARRED, 0)" if caps.has_ios_starred else "0"
        ios_forwarded_expr = (
            "CASE WHEN (COALESCE(m.ZFLAGS, 0) & 2) != 0 THEN 1 ELSE 0 END"
            if caps.has_ios_zflags
            else "0"
        )
        ios_type66_cond = (
            "EXISTS ("
            "SELECT 1 FROM ZWAMESSAGE pin_m "
            "WHERE pin_m.ZCHATSESSION = m.ZCHATSESSION "
            "AND pin_m.ZMESSAGETYPE = 66 "
            "AND pin_m.ZPARENTMESSAGE = m.Z_PK "
            "AND pin_m.ZMEDIAITEM IS NULL"
            ")"
            if caps.has_wa_zwamessage_parent
            else "0=1"
        )
        if caps.has_ios_ext_pinned:
            if caps.has_ext_thread_id_deleted:
                ext_pin_arm = (
                    f" OR (m.ZSTANZAID IS NOT NULL AND EXISTS ("
                    f"SELECT 1 FROM ext.thread_messages tm "
                    f"LEFT JOIN ext.thread_id ti ON ti.key_id = tm.thread_key_id "
                    f"WHERE tm.{caps.ext_pin_key_col} = m.ZSTANZAID AND COALESCE(ti.deleted, 0) = 0))"
                )
            else:
                ext_pin_arm = (
                    f" OR (m.ZSTANZAID IS NOT NULL AND EXISTS ("
                    f"SELECT 1 FROM ext.thread_messages tm "
                    f"WHERE tm.{caps.ext_pin_key_col} = m.ZSTANZAID))"
                )
        else:
            ext_pin_arm = ""
        ios_pinned_expr = f"CASE WHEN ({ios_type66_cond}{ext_pin_arm}) THEN 1 ELSE 0 END"

        mdi_join = (
            "    LEFT JOIN ZWAMESSAGEDATAITEM mdi ON mdi.ZMESSAGE = m.Z_PK AND mdi.ZINDEX = 0\n"
            if caps.has_ios_mdi
            else ""
        )

        ios_select = f"""
    SELECT
        m.Z_PK                                                       AS msg_id,
        {stanza_col_ios}                                             AS stanza_id,
        {sort_col_ios}                                               AS sort_id,
        {_IOS_CHAT_ID}                                               AS chat_id,
        {_IOS_CHAT_TYPE}                                             AS chat_type,
        CAST((m.ZMESSAGEDATE + 978307200) * 1000 AS INTEGER)        AS timestamp_ms,
        COALESCE(
            CASE WHEN ({_IOS_SENDER_JID}) = '0' THEN 'WhatsApp' END,
            CASE WHEN ic_s.full_name NOT LIKE '+%' THEN NULLIF(ic_s.full_name, '') END,
            NULLIF(con_s.display_name, ''),
            NULLIF(con_lid_s.display_name, ''),
            NULLIF(pp_lid.ZPUSHNAME, ''),
            NULLIF(pp_phone.ZPUSHNAME, ''),
            NULLIF(cs_lid.ZPARTNERNAME, ''),
            NULLIF(cs_phone.ZPARTNERNAME, ''),
            CASE WHEN ({_IOS_SENDER_RAW}) NOT LIKE '%@lid' THEN NULLIF(m.ZPUSHNAME, '') END,
            CASE WHEN COALESCE(
                CASE WHEN ({_IOS_SENDER_RAW}) NOT LIKE '%@lid' THEN ({_IOS_SENDER_JID}) END,
                ic_s.phone_number
            ) IS NOT NULL
            THEN '+' || COALESCE(
                CASE WHEN ({_IOS_SENDER_RAW}) NOT LIKE '%@lid' THEN ({_IOS_SENDER_JID}) END,
                ic_s.phone_number
            )
            END,
            ''
        )                                                            AS sender,
        m.ZISFROMME                                                  AS from_me,
        ac.archive_path,
        CASE
            WHEN m.ZMESSAGETYPE = 14 THEN 'deleted'
            {ios_service_case}
            WHEN m.ZMESSAGETYPE = 4 THEN 'vcard'
            {ios_live_type_cond}
            WHEN m.ZMESSAGETYPE = 5 THEN 'location'
            WHEN m.ZMESSAGETYPE = 15 THEN 'sticker'
            WHEN m.ZMESSAGETYPE IN (1, 38) THEN 'image'
            WHEN m.ZMESSAGETYPE IN (2, 39, 54) THEN 'video'
            WHEN m.ZMESSAGETYPE IN (3, 53) THEN 'audio'
            WHEN m.ZMESSAGETYPE = 8 THEN 'document'
            WHEN m.ZMESSAGETYPE = 11 THEN 'gif'
            WHEN m.ZMESSAGETYPE = 46 THEN 'poll'
            WHEN m.ZMESSAGETYPE = 7 THEN 'link'
            WHEN m.ZMESSAGETYPE IS NULL OR m.ZMESSAGETYPE = 0 THEN
                CASE WHEN {ios_link_type_cond}
                     THEN 'link' ELSE 'text' END
            ELSE {_MEDIA_TYPE_EXPR.format(col="COALESCE('Message/' || mi.ZMEDIALOCALPATH, mi.ZTITLE)")}
        END                                                           AS media_type,
        COALESCE(
            CASE WHEN m.ZMESSAGETYPE = 4 THEN {vcard_name_ios} END,
            CASE WHEN m.ZMESSAGETYPE = 8 THEN NULLIF(m.ZTEXT, '') END,
            CASE WHEN m.ZMESSAGETYPE = 11 THEN '' END,
            CASE WHEN {ios_voice_cond} THEN 'Voice message' END,
            CASE WHEN m.ZMESSAGETYPE IN (3, 53) THEN COALESCE({ios_title_col}, 'Audio') END,
            mi.ZMEDIALOCALPATH,
            ''
        )                                                             AS media_name,
        COALESCE(
            CASE
                WHEN m.ZISFROMME = 1 AND m.ZMESSAGETYPE = 14 THEN 'You deleted this message'
                WHEN m.ZMESSAGETYPE = 14 THEN 'This message was deleted'
                WHEN m.ZMESSAGETYPE = 4 THEN {vcard_name_ios}
                WHEN m.ZMESSAGETYPE = 8 THEN NULLIF(mi.ZTITLE, '')
                WHEN m.ZMESSAGETYPE IN (1, 2, 3, 11, 38, 39, 54) THEN COALESCE(NULLIF(m.ZTEXT, ''), NULLIF(mi.ZTITLE, ''))
                ELSE m.ZTEXT
            END,
            ''
        )                                                             AS text_body,
        COALESCE(
            qm.ZTEXT,
            CASE
                WHEN qm.ZMESSAGETYPE = 46 THEN 'Poll'
                WHEN qm.ZMESSAGETYPE IN (1, 38) THEN '📷 Photo'
                WHEN qm.ZMESSAGETYPE IN (2, 39, 54) THEN '🎥 Video'
                WHEN qm.ZMESSAGETYPE IN (3, 53) THEN '🎵 Audio'
                WHEN qm.ZMESSAGETYPE = 11 THEN '🎞️ GIF'
                WHEN qm.ZMESSAGETYPE = 5 THEN '📍 Location'
                WHEN qm.ZMESSAGETYPE = 16 THEN '📍 Live location'
                WHEN qm.ZMESSAGETYPE = 15 THEN 'Sticker'
            END,
            ''
        )                                                             AS quoted_text,
        CASE WHEN qm.ZISFROMME = 1 THEN 'You'
             ELSE COALESCE(
                 NULLIF(con_sq.display_name, ''),
                 NULLIF(qm.ZPUSHNAME, ''),
                 CASE WHEN SUBSTR(COALESCE(qm.ZFROMJID,''), 1,
                                   INSTR(COALESCE(qm.ZFROMJID,'') || '@', '@') - 1) != ''
                      THEN '+' || SUBSTR(COALESCE(qm.ZFROMJID,''), 1,
                                         INSTR(COALESCE(qm.ZFROMJID,'') || '@', '@') - 1)
                 END,
                 '')
        END                                                          AS quoted_sender,
        COALESCE(CAST((qm.ZMESSAGEDATE + 978307200) * 1000 AS INTEGER), 0) AS quoted_ts,
        qm.Z_PK                                                      AS quoted_msg_id,
        {quoted_stanza_id_ios}                                       AS quoted_stanza_id,
        NULL                                                          AS reactions,
        0                                                            AS is_edited,
        NULL                                                          AS edited_ts,
        CASE WHEN m.ZMESSAGETYPE IN (38, 39, 53) THEN 1 ELSE 0 END   AS is_view_once,
        CASE WHEN m.ZMESSAGETYPE = 54 THEN 1 ELSE 0 END               AS is_video_note,
        CASE WHEN {ios_voice_cond} THEN 1 ELSE 0 END                  AS is_voice_note,
        {ios_starred_expr}                                           AS is_starred,
        {ios_pinned_expr}                                            AS is_pinned,
        {ios_forwarded_expr}                                         AS is_forwarded,
        0                                                            AS is_frequently_forwarded,
        m.ZMESSAGETYPE                                               AS raw_msg_type,
        {group_ev_col}                                               AS group_event_type,
        gm.ZMEMBERJID                                                AS member_jid,
        0                                                            AS media_width,
        0                                                            AS media_height,
        {ios_filesize_col}                                           AS media_size,
        {ios_duration_col}                                           AS media_duration,
        {ios_aspect_ratio_col}                                       AS aspect_ratio,
        {ios_has_thumb_expr}                                         AS has_thumbnail,
        {ios_link_title}                                             AS link_title,
        {ios_link_desc}                                              AS link_desc,
        {ios_link_url}                                               AS link_url,
        0                                                            AS link_preview_type,
        {ios_latitude_col}                                           AS latitude,
        {ios_longitude_col}                                          AS longitude,
        {ios_location_name_col}                                      AS location_name,
        {ios_location_address_col}                                   AS location_address,
        {ios_location_url_col}                                       AS location_url,
        {ios_live_location_dur_col}                                  AS live_location_share_duration,
        {ios_raw_metadata}                                           AS _raw_metadata,
        NULL                                                         AS audio_waveform
    FROM ZWAMESSAGE m
    LEFT JOIN ZWAMEDIAITEM mi ON mi.Z_PK = m.ZMEDIAITEM
    {mdi_join}    LEFT JOIN ZWACHATSESSION cs ON cs.Z_PK = m.ZCHATSESSION
    LEFT JOIN ZWAGROUPMEMBER gm ON gm.Z_PK = m.ZGROUPMEMBER
    LEFT JOIN ZWACHATSESSION cs_lid ON cs_lid.ZCONTACTJID = ({_IOS_SENDER_RAW})
    LEFT JOIN ZWAPROFILEPUSHNAME pp_lid ON pp_lid.ZJID = ({_IOS_SENDER_RAW})
    LEFT JOIN _ios_contacts ic_s ON ic_s.jid = ({_IOS_SENDER_RAW})
    LEFT JOIN ZWAPROFILEPUSHNAME pp_phone ON pp_phone.ZJID = (ic_s.phone_number || '@s.whatsapp.net')
    LEFT JOIN ZWACHATSESSION cs_phone ON cs_phone.ZCONTACTJID = (ic_s.phone_number || '@s.whatsapp.net')
    LEFT JOIN ZWAMESSAGE qm ON qm.Z_PK = m.ZPARENTMESSAGE
    LEFT JOIN arch.contacts con_s
          ON con_s.number = COALESCE(
              CASE WHEN ({_IOS_SENDER_RAW}) LIKE '%@lid' THEN ic_s.phone_number END,
              ({_IOS_SENDER_JID})
          )
    LEFT JOIN arch.contacts con_lid_s
          ON con_lid_s.number = SUBSTR(({_IOS_SENDER_RAW}), 1,
                                       INSTR(({_IOS_SENDER_RAW}) || '@', '@') - 1)
    LEFT JOIN arch.contacts con_sq
          ON con_sq.number = SUBSTR(COALESCE(qm.ZFROMJID,''), 1,
                                    INSTR(COALESCE(qm.ZFROMJID,'') || '@', '@') - 1)
    LEFT JOIN arch.archive_copies ac
          ON ac.original_path = COALESCE('Message/' || mi.ZMEDIALOCALPATH, 'vcard:' || m.Z_PK)
    """
        ios_stat_aggregate_select = f"""
    SELECT
        m.Z_PK                                                       AS msg_id,
        CAST((m.ZMESSAGEDATE + 978307200) * 1000 AS INTEGER)         AS timestamp_ms,
        m.ZISFROMME                                                  AS from_me,
        CASE
            {ios_service_case}
            ELSE 'other'
        END                                                          AS media_type
    FROM ZWAMESSAGE m
    LEFT JOIN ZWAMEDIAITEM mi ON mi.Z_PK = m.ZMEDIAITEM
    """

    ios_media_id_select = f"""
    SELECT DISTINCT m.Z_PK, {_IOS_TS} AS timestamp_ms
    FROM ZWAMESSAGE m
    LEFT JOIN ZWAMEDIAITEM mi ON mi.Z_PK = m.ZMEDIAITEM
    {mdi_join}    LEFT JOIN arch.archive_copies ac ON ac.original_path = COALESCE('Message/' || mi.ZMEDIALOCALPATH, 'vcard:' || m.Z_PK)
    """

    return IosQueryBundle(
        ios_select=ios_select,
        ios_stat_aggregate_select=ios_stat_aggregate_select,
        ios_filter=ios_filter,
        ios_filter_ts=ios_filter_ts,
        ios_is_link=ios_is_link,
        ios_media_id_select=ios_media_id_select,
    )
