"""Static Android and iOS SQL dialect expressions and default query clauses."""

from __future__ import annotations

from ._common import _MEDIA_TYPE_EXPR

_ANDROID_HD_DEDUP_CLAUSE = """
    AND NOT EXISTS (
        SELECT 1 FROM message_association ma
        JOIN message_media mm_hd ON mm_hd.message_row_id = ma.child_message_row_id
        WHERE ma.parent_message_row_id = m._id
          AND ma.association_type IN (12, 7)
          AND mm_hd.file_path IS NOT NULL
    )
"""


_IOS_HD_DEDUP_CLAUSE = """
    AND NOT EXISTS (
        SELECT 1 FROM ext.message_parent_association mpa
        JOIN ZWAMESSAGE m_hd ON m_hd.ZSTANZAID = mpa.stanza_id
        JOIN ZWAMEDIAITEM mi_hd ON mi_hd.Z_PK = m_hd.ZMEDIAITEM
        WHERE mpa.parent_stanza_id = m.ZSTANZAID
          AND mpa.type IN (10, 5)
          AND mi_hd.ZMEDIALOCALPATH IS NOT NULL
    )
"""


_ANDROID_JID_MAP = """
    LEFT JOIN _jid_map_resolved jm ON jm.lid_row_id = m.sender_jid_row_id
    LEFT JOIN jid j2 ON j2._id = jm.jid_row_id
"""


_IOS_CHAT_ID = "CAST(m.ZCHATSESSION AS TEXT)"
_IOS_CHAT_TYPE = "CASE WHEN cs.ZGROUPINFO IS NOT NULL THEN 'group' ELSE 'contact' END"

_IOS_SENDER_RAW = """COALESCE(
    gm.ZMEMBERJID,
    CASE WHEN m.ZFROMJID NOT LIKE '%@g.us' THEN m.ZFROMJID END,
    ''
)"""

_IOS_SENDER_JID = f"""NULLIF(SUBSTR({_IOS_SENDER_RAW}, 1,
                    INSTR({_IOS_SENDER_RAW} || '@', '@') - 1), '')"""


_ANDROID_TS = "m.timestamp"
_IOS_TS = "CAST((m.ZMESSAGEDATE + 978307200) * 1000 AS INTEGER)"


_ANDROID_IS_MEDIA = "NOT (m.message_type IS NULL OR m.message_type IN (0, 5, 7, 15, 16, 64, 66))"
_IOS_IS_MEDIA = "NOT (m.ZMESSAGETYPE IS NULL OR m.ZMESSAGETYPE IN (0, 5, 6, 7, 10, 14, 16, 46))"


_ANDROID_IS_LINK = (
    "(m.message_type IS NULL OR m.message_type = 0)"
    " AND m.text_data IS NOT NULL"
    " AND (INSTR(LOWER(m.text_data), 'http://') > 0"
    "      OR INSTR(LOWER(m.text_data), 'https://') > 0)"
)


_ANDROID_IS_DOCUMENT_UNDOWNLOADED = (
    "NOT (m.message_type IS NULL OR m.message_type IN (0, 1, 2, 3, 4, 5, 7, 14, 15, 16, 20, 28, 42, 43, 64, 66, 81, 82))"
    " AND mm.file_path IS NULL"
    " AND mm.media_name IS NOT NULL AND mm.media_name != ''"
)
_IOS_IS_DOCUMENT_UNDOWNLOADED = (
    "m.ZMESSAGETYPE = 8"
    " AND mi.ZMEDIALOCALPATH IS NULL"
    " AND mi.ZTITLE IS NOT NULL AND mi.ZTITLE != ''"
)


_BASE_IOS_FILTER = """
    AND (
        (m.ZTEXT IS NOT NULL AND m.ZTEXT != '' AND (m.ZMESSAGETYPE IS NULL OR m.ZMESSAGETYPE = 0))
        OR (m.ZMESSAGETYPE IS NOT NULL AND m.ZMESSAGETYPE != 0 AND m.ZMESSAGETYPE NOT IN (6, 10) AND (mi.ZMEDIALOCALPATH IS NOT NULL OR m.ZMESSAGETYPE IN (1, 2, 3, 5, 8, 11, 15, 16, 23, 38, 39, 54) OR mi.ZTITLE IS NOT NULL))
        OR (m.ZMESSAGETYPE = 4)
        OR (m.ZMESSAGETYPE = 14)
        OR (m.ZMESSAGETYPE IN (38, 39, 53))
        OR (m.ZMESSAGETYPE = 46)
        OR (m.ZMESSAGETYPE = 7)
        OR (m.ZMESSAGETYPE IN (6, 10))
    )
"""

_DEFAULT_ANDROID_FILTER = """
    AND (
        (m.text_data IS NOT NULL AND m.text_data != '' AND (m.message_type IS NULL OR m.message_type = 0 OR m.message_type IN (5, 16)))
        OR (m.message_type IS NOT NULL AND m.message_type != 0 AND m.message_type != 7 AND (mm.file_path IS NOT NULL OR mm.message_row_id IS NOT NULL OR m.message_type IN (1, 2, 3, 5, 9, 13, 16, 20, 28)))
        OR (m.message_type IN (4, 14))
        OR (m.message_type IN (15, 64))
        OR (m.message_type IN (42, 43, 82))
        OR (m.message_type = 7)
        OR (m.message_type = 66)
    )
"""

quoted_stanza_id_ios = "NULL"
ios_starred_expr = "COALESCE(m.ZSTARRED, 0)"
ios_pinned_expr = "0"

_DEFAULT_IOS_SELECT = f"""
    SELECT
        m.Z_PK                                                       AS msg_id,
        m.Z_PK                                                       AS sort_id,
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
            WHEN m.ZMESSAGETYPE IN (6, 10) THEN 'service'
            WHEN m.ZMESSAGETYPE = 4 THEN 'vcard'
            WHEN m.ZMESSAGETYPE = 16 OR (m.ZMESSAGETYPE = 5 AND ((mi.ZMOVIEDURATION IS NOT NULL AND mi.ZMOVIEDURATION > 0) OR (mi.ZVCARDSTRING IS NOT NULL AND INSTR(mi.ZVCARDSTRING, ';') > 0))) THEN 'live_location'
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
                CASE WHEN m.ZTEXT IS NOT NULL
                      AND (INSTR(LOWER(m.ZTEXT), 'http://') > 0
                           OR INSTR(LOWER(m.ZTEXT), 'https://') > 0)
                     THEN 'link' ELSE 'text' END
            ELSE {_MEDIA_TYPE_EXPR.format(col="('Message/' || COALESCE(mi.ZMEDIALOCALPATH,''))")}
        END                                                           AS media_type,
        COALESCE(
            CASE WHEN m.ZMESSAGETYPE = 8 THEN NULLIF(m.ZTEXT, '') END,
            CASE WHEN m.ZMESSAGETYPE = 11 THEN '' END,
            CASE WHEN m.ZMESSAGETYPE IN (3, 53) AND (mi.ZMEDIAORIGIN = 1 OR LOWER(COALESCE(ac.archive_path, mi.ZMEDIALOCALPATH, '')) LIKE '%.opus') THEN 'Voice message' END,
            CASE WHEN m.ZMESSAGETYPE IN (3, 53) THEN COALESCE(NULLIF(mi.ZTITLE, ''), 'Audio') END,
            mi.ZMEDIALOCALPATH,
            ''
        )                                                             AS media_name,
        COALESCE(
            CASE
                WHEN m.ZISFROMME = 1 AND m.ZMESSAGETYPE = 14 THEN 'You deleted this message'
                WHEN m.ZMESSAGETYPE = 14 THEN 'This message was deleted'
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
        CASE WHEN (m.ZMESSAGETYPE IN (3, 53) AND (mi.ZMEDIAORIGIN = 1 OR LOWER(COALESCE(ac.archive_path, mi.ZMEDIALOCALPATH, '')) LIKE '%.opus')) THEN 1 ELSE 0 END AS is_voice_note,
        {ios_starred_expr}                                           AS is_starred,
        {ios_pinned_expr}                                            AS is_pinned,
        0                                                            AS is_forwarded,
        0                                                            AS is_frequently_forwarded,
        m.ZMESSAGETYPE                                               AS raw_msg_type,
        0                                                            AS group_event_type,
        gm.ZMEMBERJID                                                AS member_jid,
        0                                                            AS media_width,
        0                                                            AS media_height,
        0                                                            AS media_size,
        0                                                            AS media_duration,
        0.0                                                          AS aspect_ratio,
        0                                                            AS has_thumbnail,
        CASE WHEN m.ZMESSAGETYPE = 7 THEN NULLIF(mi.ZTITLE, '') END  AS link_title,
        NULL                                                         AS link_desc,
        CASE WHEN m.ZMESSAGETYPE = 7 THEN NULLIF(mi.ZMEDIAURL, '') END AS link_url,
        0                                                            AS link_preview_type,
        mi.ZLATITUDE                                                 AS latitude,
        mi.ZLONGITUDE                                                AS longitude,
        COALESCE(
            CASE WHEN m.ZMESSAGETYPE IN (5, 16) AND mi.ZVCARDNAME IS NOT NULL THEN
                CASE WHEN INSTR(mi.ZVCARDNAME, CHAR(10)) > 0
                     THEN SUBSTR(mi.ZVCARDNAME, 1, INSTR(mi.ZVCARDNAME, CHAR(10)) - 1)
                     ELSE mi.ZVCARDNAME END
            END,
            CASE WHEN m.ZMESSAGETYPE IN (5, 16) THEN NULLIF(mi.ZTITLE, '') END
        )                                                            AS location_name,
        COALESCE(
            CASE WHEN m.ZMESSAGETYPE IN (5, 16) AND mi.ZVCARDNAME IS NOT NULL AND INSTR(mi.ZVCARDNAME, CHAR(10)) > 0
                 THEN NULLIF(SUBSTR(mi.ZVCARDNAME, INSTR(mi.ZVCARDNAME, CHAR(10)) + 1), '')
            END,
            CASE WHEN m.ZMESSAGETYPE IN (5, 16) AND mi.ZTITLE IS NOT NULL AND m.ZTEXT != mi.ZTITLE THEN NULLIF(m.ZTEXT, '') END
        )                                                            AS location_address,
        CASE WHEN m.ZMESSAGETYPE IN (5, 16) THEN NULLIF(mi.ZMEDIAURL, '') END AS location_url,
        CASE
            WHEN m.ZMESSAGETYPE IN (5, 16) AND mi.ZMOVIEDURATION IS NOT NULL AND mi.ZMOVIEDURATION > 0
                THEN mi.ZMOVIEDURATION
            WHEN m.ZMESSAGETYPE IN (5, 16) AND mi.ZVCARDSTRING IS NOT NULL AND INSTR(mi.ZVCARDSTRING, ';') > 0
                THEN CAST(ROUND(CAST(SUBSTR(SUBSTR(mi.ZVCARDSTRING, INSTR(mi.ZVCARDSTRING, ';') + 1), INSTR(SUBSTR(mi.ZVCARDSTRING, INSTR(mi.ZVCARDSTRING, ';') + 1), ';') + 1) AS REAL)) AS INTEGER)
        END                                                          AS live_location_share_duration,
        NULL                                                         AS _raw_metadata,
        NULL                                                         AS audio_waveform
    FROM ZWAMESSAGE m
    LEFT JOIN ZWAMEDIAITEM mi ON mi.Z_PK = m.ZMEDIAITEM
    LEFT JOIN ZWACHATSESSION cs ON cs.Z_PK = m.ZCHATSESSION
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

_DEFAULT_IOS_IS_LINK = (
    "(m.ZMESSAGETYPE = 7 OR ((m.ZMESSAGETYPE IS NULL OR m.ZMESSAGETYPE = 0)"
    " AND m.ZTEXT IS NOT NULL"
    " AND (INSTR(LOWER(m.ZTEXT), 'http://') > 0"
    "      OR INSTR(LOWER(m.ZTEXT), 'https://') > 0)))"
)


_ANDROID_SELECT = None
_ANDROID_STAT_SELECT = None
_ANDROID_FILTER = _DEFAULT_ANDROID_FILTER
_ANDROID_FILTER_TS = _ANDROID_FILTER
_BASE_IOS_FILTER_TS = _BASE_IOS_FILTER
_IOS_FILTER = _BASE_IOS_FILTER
_IOS_FILTER_TS = _BASE_IOS_FILTER_TS
_IOS_IS_LINK = _DEFAULT_IOS_IS_LINK
_IOS_SELECT = _DEFAULT_IOS_SELECT
