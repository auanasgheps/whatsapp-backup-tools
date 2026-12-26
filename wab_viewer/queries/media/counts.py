"""Per-chat media, link, and document count queries across Android, iOS, and preserved DBs."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from ..sql_builder import (
    _ANDROID_HD_DEDUP_CLAUSE,
    _IOS_HD_DEDUP_CLAUSE,
    _build_android_archive_path_subquery,
    _build_ios_archive_path_subquery,
    _ios_chat_filter,
    _resolve_android_chat_filter,
)
from ._common import _NON_GALLERY_TYPES

if TYPE_CHECKING:
    from ...context import ViewerContext


def get_chat_media_count(
    ctx: ViewerContext,
    chat_id: str,
    chat_type: str,
) -> dict[str, Any]:
    """Return cached or freshly queried media/link/document category counts for a chat."""
    conn = ctx.get_wa()
    pres = ctx.get_preserved()
    if conn is None and pres is None:
        return {}

    cache_key = (chat_id, chat_type)
    with ctx.cache_dict_lock:
        if cache_key in ctx.media_counts_cache:
            return ctx.media_counts_cache[cache_key]

    by_type: dict = {}
    archived = 0
    if conn is not None and ctx.source_type is not None:
        if ctx.source_type == "android":
            chat_pred, chat_params = _resolve_android_chat_filter(
                conn, chat_id, chat_type, ctx.android_chat_row_ids_cache
            )
            mvom_join = (
                "LEFT JOIN message_view_once_media mvom ON mvom.message_row_id = m._id"
                if ctx.caps.has_message_view_once_media
                else ""
            )
            mrev_join = (
                "LEFT JOIN message_revoked mrev ON mrev.message_row_id = m._id"
                if ctx.caps.has_message_revoked
                else ""
            )
            android_origin_check = "m.origin = 1" if ctx.caps.has_msg_origin else "0"
            android_file_path = (
                "COALESCE(mm.file_path, emd_map.file_path)"
                if ctx.caps.has_message_media_map
                else "mm.file_path"
            )
            android_gif_attr_expr = (
                "CASE WHEN mm.gif_attribution IS NOT NULL AND mm.gif_attribution > 0 THEN 1 ELSE 0 END"
                if ctx.caps.has_mm_gif_attribution
                else "0"
            )
            mvom_flag_expr = (
                "CASE WHEN mvom.message_row_id IS NOT NULL THEN 1 ELSE 0 END"
                if ctx.caps.has_message_view_once_media
                else "0"
            )
            mrev_flag_expr = (
                "CASE WHEN mrev.message_row_id IS NOT NULL THEN 1 ELSE 0 END"
                if ctx.caps.has_message_revoked
                else "0"
            )
            android_ac_subquery = _build_android_archive_path_subquery(android_file_path)
            android_voice_cond = (
                "(msg_type IN (2, 82) AND (is_origin_voice = 1 "
                "OR COALESCE(ac_path, raw_file_path, '') LIKE '%Voice Notes%' "
                "OR LOWER(COALESCE(ac_path, raw_file_path, '')) LIKE '%.opus'))"
            )
            android_gif_cond_count = (
                "(msg_type = 13 "
                "OR is_gif_attr = 1 "
                "OR COALESCE(mm_file_path, '') LIKE '%WhatsApp Animated Gifs/%' "
                "OR COALESCE(mm_file_path, '') LIKE '%/Animated Gifs/%' "
                "OR COALESCE(mm_file_path, '') LIKE '%/GIF-%' "
                "OR COALESCE(mm_file_path, '') LIKE 'GIF-%' "
                "OR COALESCE(ac_path, '') LIKE '%WhatsApp Animated Gifs/%' "
                "OR COALESCE(ac_path, '') LIKE '%/Animated Gifs/%' "
                "OR COALESCE(ac_path, '') LIKE '%/GIF-%' "
                "OR COALESCE(ac_path, '') LIKE '%.gif')"
            )
            hd_dedup_clause = _ANDROID_HD_DEDUP_CLAUSE if ctx.caps.has_android_hd else ""
            has_msg_assoc = bool(
                conn.execute(
                    "SELECT 1 FROM sqlite_master WHERE type='table' AND name='message_association'"
                ).fetchone()
            )
            motion_photo_clause = (
                "AND m._id NOT IN (SELECT child_message_row_id FROM message_association WHERE association_type = 11)"
                if has_msg_assoc
                else ""
            )
            sql_media = f"""
                SELECT
                    CASE
                        WHEN msg_type IN (15, 64) OR is_revoked = 1 THEN 'deleted'
                        WHEN msg_type IN (1, 42) THEN 'image'
                        WHEN {android_gif_cond_count} THEN 'gif'
                        WHEN msg_type IN (3, 28, 43, 81) THEN 'video'
                        WHEN msg_type = 20 THEN 'sticker'
                        WHEN msg_type IN (4, 14) THEN 'vcard'
                        WHEN msg_type IN (8, 9) OR (mm_file_path IS NULL AND mm_media_name IS NOT NULL AND mm_media_name != '') THEN 'document'
                        WHEN msg_type IN (2, 82) THEN
                            CASE WHEN {android_voice_cond} THEN 'voice' ELSE 'audio' END
                        ELSE 'other'
                    END AS m_type,
                    CASE WHEN (msg_type IN (42, 43, 82) OR has_mvom = 1) THEN 1 ELSE 0 END AS is_vo,
                    CASE WHEN ac_path IS NOT NULL AND ac_path != '' THEN 1 ELSE 0 END AS is_arch,
                    COUNT(*) AS cnt
                FROM (
                    SELECT
                        m.message_type AS msg_type,
                        {android_file_path} AS raw_file_path,
                        mm.file_path AS mm_file_path,
                        mm.media_name AS mm_media_name,
                        {android_gif_attr_expr} AS is_gif_attr,
                        CASE WHEN {android_origin_check} THEN 1 ELSE 0 END AS is_origin_voice,
                        {mvom_flag_expr} AS has_mvom,
                        {mrev_flag_expr} AS is_revoked,
                        {android_ac_subquery} AS ac_path
                    FROM message m
                    LEFT JOIN message_media mm ON mm.message_row_id = m._id
                    {ctx.queries.android_emd_join}
                    {mvom_join}
                    {mrev_join}
                    WHERE {chat_pred} {hd_dedup_clause} {motion_photo_clause}
                      AND m.message_type NOT IN (0, 5, 7, 15, 16, 64, 66)
                )
                GROUP BY m_type, is_vo, is_arch
            """
            sql_link = f"""
                SELECT COUNT(*)
                FROM message m
                WHERE {chat_pred}
                  AND (m.message_type IS NULL OR m.message_type = 0)
                  AND m.text_data IS NOT NULL
                  AND (m.text_data LIKE '%http://%' OR m.text_data LIKE '%https://%')
            """
        else:
            chat_pred, chat_params = _ios_chat_filter(chat_id)
            ios_origin_check = "mi.ZMEDIAORIGIN = 1" if ctx.caps.has_ios_media_origin else "0"
            ios_voice_cond = (
                "(msg_type IN (3, 53) AND (is_origin_voice = 1 "
                "OR LOWER(COALESCE(ac_path, local_path, '')) LIKE '%.opus'))"
            )
            hd_dedup_clause = _IOS_HD_DEDUP_CLAUSE if ctx.caps.has_ios_hd else ""
            ios_live_photo_clause = (
                "AND m.ZSTANZAID NOT IN (SELECT stanza_id FROM ext.message_parent_association WHERE type = 11)"
                if ctx.caps.has_ios_hd
                else ""
            )
            ios_ac_subquery = _build_ios_archive_path_subquery()
            sql_media = f"""
                SELECT
                    CASE
                        WHEN msg_type = 14 THEN 'deleted'
                        WHEN msg_type IN (1, 38) THEN 'image'
                        WHEN msg_type IN (2, 39, 54) THEN 'video'
                        WHEN msg_type = 11 THEN 'gif'
                        WHEN msg_type = 15 THEN 'sticker'
                        WHEN msg_type = 8 THEN 'document'
                        WHEN msg_type = 4 THEN 'vcard'
                        WHEN msg_type IN (3, 53) THEN
                            CASE WHEN {ios_voice_cond} THEN 'voice' ELSE 'audio' END
                        ELSE 'other'
                    END AS m_type,
                    CASE WHEN msg_type IN (38, 39, 53) THEN 1 ELSE 0 END AS is_vo,
                    CASE WHEN ac_path IS NOT NULL AND ac_path != '' THEN 1 ELSE 0 END AS is_arch,
                    COUNT(*) AS cnt
                FROM (
                    SELECT
                        m.ZMESSAGETYPE AS msg_type,
                        mi.ZMEDIALOCALPATH AS local_path,
                        CASE WHEN {ios_origin_check} THEN 1 ELSE 0 END AS is_origin_voice,
                        {ios_ac_subquery} AS ac_path
                    FROM ZWAMESSAGE m
                    LEFT JOIN ZWAMEDIAITEM mi ON mi.Z_PK = m.ZMEDIAITEM
                    WHERE {chat_pred} {hd_dedup_clause} {ios_live_photo_clause}
                      AND NOT (m.ZMESSAGETYPE IS NULL OR m.ZMESSAGETYPE IN (0, 5, 6, 7, 10, 14, 16, 46))
                )
                GROUP BY m_type, is_vo, is_arch
            """
            sql_link = f"""
                SELECT COUNT(*)
                FROM ZWAMESSAGE m
                WHERE {chat_pred}
                  AND (
                    m.ZMESSAGETYPE = 7
                    OR (
                        (m.ZMESSAGETYPE IS NULL OR m.ZMESSAGETYPE = 0)
                        AND m.ZTEXT IS NOT NULL
                        AND (m.ZTEXT LIKE '%http://%' OR m.ZTEXT LIKE '%https://%')
                    )
                  )
            """

        m_rows = conn.execute(sql_media, chat_params).fetchall()
        link_cnt = conn.execute(sql_link, chat_params).fetchone()[0]

        for r in m_rows:
            t = r[0]
            if t in _NON_GALLERY_TYPES or t == "other":
                continue
            is_vo = r[1]
            is_arch = r[2]
            cnt = r[3]
            if is_vo and not is_arch:
                continue
            by_type.setdefault(t, {"count": 0, "missing": 0})
            by_type[t]["count"] += cnt
            if is_arch:
                archived += cnt
            elif t not in ("link", "text", "vcard"):
                by_type[t]["missing"] += cnt

        if link_cnt > 0:
            by_type.setdefault("link", {"count": 0, "missing": 0})
            by_type["link"]["count"] += link_cnt

    if pres is not None:
        try:
            type_clause = " AND chat_type = ?" if chat_type else ""
            type_params = [chat_type] if chat_type else []
            sql_pres = f"""
                SELECT
                    media_type,
                    CASE
                        WHEN media_type = 'audio' AND (
                            LOWER(COALESCE(archive_path, original_path, '')) LIKE '%voice notes%'
                            OR LOWER(COALESCE(archive_path, original_path, '')) LIKE '%.opus'
                        ) THEN 1
                        ELSE 0
                    END AS is_vn,
                    CASE WHEN archive_path IS NOT NULL AND archive_path != '' THEN 1 ELSE 0 END AS is_arch,
                    COALESCE(is_view_once, 0) AS is_vo,
                    COUNT(*) as cnt
                FROM preserved_messages
                WHERE chat_id = ?{type_clause}
                GROUP BY media_type, is_vn, is_arch, is_vo
            """
            for pr in pres.execute(sql_pres, [chat_id] + type_params).fetchall():
                pt = pr[0]
                if pt in _NON_GALLERY_TYPES:
                    continue
                if pt in ("image", "video", "audio", "gif", "sticker", "document", "vcard", "link"):
                    effective_pt = "voice" if (pt == "audio" and pr[1]) else pt
                    is_arch = pr[2]
                    is_vo = pr[3]
                    cnt = pr[4]
                    if is_vo and not is_arch:
                        continue
                    by_type.setdefault(effective_pt, {"count": 0, "missing": 0})
                    by_type[effective_pt]["count"] += cnt
                    if is_arch:
                        archived += cnt
                    elif effective_pt not in ("link", "text", "vcard"):
                        by_type[effective_pt]["missing"] += cnt
            sql_pres_links = f"""
                SELECT COUNT(*)
                FROM preserved_messages
                WHERE chat_id = ?{type_clause}
                  AND media_type != 'service'
                  AND media_type != 'link'
                  AND (LOWER(COALESCE(text_body, '')) LIKE '%http://%'
                       OR LOWER(COALESCE(text_body, '')) LIKE '%https://%')
            """
            pres_link_cnt = pres.execute(sql_pres_links, [chat_id] + type_params).fetchone()[0]
            if pres_link_cnt > 0:
                by_type.setdefault("link", {"count": 0, "missing": 0})
                by_type["link"]["count"] += pres_link_cnt
        except Exception:
            pass

    total = sum(d["count"] for d in by_type.values())
    result = {"total": total, "archived": archived, "by_type": by_type}
    with ctx.cache_dict_lock:
        ctx.media_counts_cache[cache_key] = result
    return result
