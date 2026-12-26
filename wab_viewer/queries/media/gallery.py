"""Per-chat media gallery queries across Android, iOS, and preserved DBs."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from ...db_cache import GALLERY_PAGE_SIZE
from ...hydration import (
    _hydrate_link_preview_rows,
    _hydrate_live_photos,
    _hydrate_quoted_rows,
    _hydrate_sticker_audio,
    _hydrate_transcriptions,
)
from ...preserved import _merge_messages, _query_preserved_media
from ..sql_builder import (
    _ANDROID_HD_DEDUP_CLAUSE,
    _IOS_HD_DEDUP_CLAUSE,
    _ios_chat_filter,
    _resolve_android_chat_filter,
)
from ._common import (
    _NON_GALLERY_TYPES,
    _parse_optional_int,
    _select_preferred_archive_row,
)

if TYPE_CHECKING:
    from ...context import ViewerContext


def get_chat_media(
    ctx: ViewerContext,
    chat_id: str,
    chat_type: str,
    before: str | None,
    before_id: str | None,
    types_raw: str | None,
    is_archived_only: bool,
) -> list[dict[str, Any]]:
    """Return a paginated list of media gallery items for a chat."""
    before_val = _parse_optional_int(before)
    before_id_val = _parse_optional_int(before_id)

    types_set = (
        {t.strip().lower() for t in types_raw.split(",") if t.strip()} if types_raw else set()
    )
    has_all = "all" in types_set
    has_link = (has_all or "link" in types_set) and not is_archived_only
    has_doc = has_all or "document" in types_set
    has_voice = has_all or "voice" in types_set
    has_audio = has_all or "audio" in types_set
    media_types = (types_set - {"link", "document", "all"}) if not has_all else set()
    if "voice" in media_types:
        media_types.remove("voice")
        media_types.add("audio")
    has_media = has_all or bool(media_types) or not types_set

    rows: list[dict] = []
    conn = ctx.get_wa()
    if conn is not None and ctx.source_type is not None:
        select = (
            ctx.queries.android_select if ctx.source_type == "android" else ctx.queries.ios_select
        )
        extra = (
            ctx.queries.android_filter if ctx.source_type == "android" else ctx.queries.ios_filter
        )
        if ctx.source_type == "android":
            chat_pred, chat_params = _resolve_android_chat_filter(
                conn, chat_id, chat_type, ctx.android_chat_row_ids_cache
            )
            is_media, ts_col = ctx.queries.android_is_media, ctx.queries.android_ts
            is_link = ctx.queries.android_is_link
            is_doc = ctx.queries.android_is_document_undownloaded
        else:
            chat_pred, chat_params = _ios_chat_filter(chat_id)
            is_media, ts_col = ctx.queries.ios_is_media, ctx.queries.ios_ts
            is_link = ctx.queries.ios_is_link
            is_doc = ctx.queries.ios_is_document_undownloaded

        cand_clauses = []
        if has_media:
            if not has_all and media_types:
                ext_conds = []
                for mt in media_types:
                    if mt == "video":
                        if ctx.source_type == "android":
                            ext_conds.append(
                                f"((m.message_type IN (3, 28, 43, 81) OR (COALESCE(m.message_type, 0) != 9 AND (LOWER(COALESCE(ac.archive_path, mm.file_path, mm.media_name, '')) LIKE '%.mp4' OR LOWER(COALESCE(ac.archive_path, mm.file_path, mm.media_name, '')) LIKE '%.mov' OR LOWER(COALESCE(ac.archive_path, mm.file_path, mm.media_name, '')) LIKE '%.3gp' OR LOWER(COALESCE(ac.archive_path, mm.file_path, mm.media_name, '')) LIKE '%.mkv'))) AND NOT COALESCE(({ctx.queries.android_gif_cond}), 0))"
                            )
                        else:
                            ext_conds.append(
                                "((m.ZMESSAGETYPE IN (2, 39, 54) OR (COALESCE(m.ZMESSAGETYPE, 0) != 8 AND (LOWER(COALESCE(ac.archive_path, mi.ZMEDIALOCALPATH, '')) LIKE '%.mp4' OR LOWER(COALESCE(ac.archive_path, mi.ZMEDIALOCALPATH, '')) LIKE '%.mov' OR LOWER(COALESCE(ac.archive_path, mi.ZMEDIALOCALPATH, '')) LIKE '%.3gp' OR LOWER(COALESCE(ac.archive_path, mi.ZMEDIALOCALPATH, '')) LIKE '%.mkv'))) AND m.ZMESSAGETYPE != 11)"
                            )
                    elif mt == "gif":
                        is_gif = (
                            f"({ctx.queries.android_gif_cond} AND COALESCE(m.message_type, 0) != 9)"
                            if ctx.source_type == "android"
                            else "((LOWER(COALESCE(ac.archive_path, mi.ZMEDIALOCALPATH, '')) LIKE '%.gif' OR m.ZMESSAGETYPE = 11) AND COALESCE(m.ZMESSAGETYPE, 0) != 8)"
                        )
                        ext_conds.append(is_gif)
                    elif mt == "image":
                        if ctx.source_type == "android":
                            ext_conds.append(
                                "(m.message_type IN (1, 42) OR (COALESCE(m.message_type, 0) NOT IN (2, 3, 4, 5, 9, 13, 14, 15, 16, 20, 28, 43, 64, 66, 81, 82) AND (LOWER(COALESCE(ac.archive_path, mm.file_path, mm.media_name, '')) LIKE '%.jpg' OR LOWER(COALESCE(ac.archive_path, mm.file_path, mm.media_name, '')) LIKE '%.jpeg' OR LOWER(COALESCE(ac.archive_path, mm.file_path, mm.media_name, '')) LIKE '%.png' OR LOWER(COALESCE(ac.archive_path, mm.file_path, mm.media_name, '')) LIKE '%.heic' OR LOWER(COALESCE(ac.archive_path, mm.file_path, mm.media_name, '')) LIKE '%.heif')))"
                            )
                        else:
                            ext_conds.append(
                                "(m.ZMESSAGETYPE IN (1, 38) OR (COALESCE(m.ZMESSAGETYPE, 0) NOT IN (2, 3, 4, 5, 6, 7, 8, 10, 11, 14, 15, 16, 39, 46, 53, 54) AND (LOWER(COALESCE(ac.archive_path, mi.ZMEDIALOCALPATH, '')) LIKE '%.jpg' OR LOWER(COALESCE(ac.archive_path, mi.ZMEDIALOCALPATH, '')) LIKE '%.jpeg' OR LOWER(COALESCE(ac.archive_path, mi.ZMEDIALOCALPATH, '')) LIKE '%.png' OR LOWER(COALESCE(ac.archive_path, mi.ZMEDIALOCALPATH, '')) LIKE '%.heic' OR LOWER(COALESCE(ac.archive_path, mi.ZMEDIALOCALPATH, '')) LIKE '%.heif')))"
                            )
                    elif mt == "audio":
                        if ctx.source_type == "android":
                            ext_conds.append(
                                "(m.message_type IN (2, 82) OR (COALESCE(m.message_type, 0) != 9 AND (LOWER(COALESCE(ac.archive_path, mm.file_path, mm.media_name, '')) LIKE '%.opus' OR LOWER(COALESCE(ac.archive_path, mm.file_path, mm.media_name, '')) LIKE '%.m4a' OR LOWER(COALESCE(ac.archive_path, mm.file_path, mm.media_name, '')) LIKE '%.mp3' OR LOWER(COALESCE(ac.archive_path, mm.file_path, mm.media_name, '')) LIKE '%.ogg' OR LOWER(COALESCE(ac.archive_path, mm.file_path, mm.media_name, '')) LIKE '%.aac')))"
                            )
                        else:
                            ext_conds.append(
                                "(m.ZMESSAGETYPE IN (3, 53) OR (COALESCE(m.ZMESSAGETYPE, 0) != 8 AND (LOWER(COALESCE(ac.archive_path, mi.ZMEDIALOCALPATH, '')) LIKE '%.opus' OR LOWER(COALESCE(ac.archive_path, mi.ZMEDIALOCALPATH, '')) LIKE '%.m4a' OR LOWER(COALESCE(ac.archive_path, mi.ZMEDIALOCALPATH, '')) LIKE '%.mp3' OR LOWER(COALESCE(ac.archive_path, mi.ZMEDIALOCALPATH, '')) LIKE '%.ogg' OR LOWER(COALESCE(ac.archive_path, mi.ZMEDIALOCALPATH, '')) LIKE '%.aac')))"
                            )
                    elif mt == "sticker":
                        if ctx.source_type == "android":
                            ext_conds.append(
                                "(m.message_type = 20 OR (COALESCE(m.message_type, 0) != 9 AND (mm.file_path LIKE '%sticker%' OR LOWER(COALESCE(ac.archive_path, mm.file_path, mm.media_name, '')) LIKE '%.webp' OR LOWER(COALESCE(ac.archive_path, mm.file_path, mm.media_name, '')) LIKE '%.was')))"
                            )
                        else:
                            ext_conds.append(
                                "(m.ZMESSAGETYPE = 15 OR (COALESCE(m.ZMESSAGETYPE, 0) != 8 AND (LOWER(COALESCE(ac.archive_path, mi.ZMEDIALOCALPATH, '')) LIKE '%.webp' OR LOWER(COALESCE(ac.archive_path, mi.ZMEDIALOCALPATH, '')) LIKE '%.was')))"
                            )
                    elif mt == "vcard":
                        if ctx.source_type == "android":
                            ext_conds.append("m.message_type IN (4, 14)")
                        else:
                            ext_conds.append("m.ZMESSAGETYPE = 4")
                if ext_conds:
                    prune_sql = " OR ".join(ext_conds)
                    cand_clauses.append(f"({is_media} AND ({prune_sql}))")
                else:
                    cand_clauses.append(f"({is_media})")
            else:
                cand_clauses.append(f"({is_media})")
        if has_link:
            cand_clauses.append(f"({is_link})")
        if has_doc:
            cand_clauses.append(
                f"({is_doc} OR (m.message_type IN (8, 9)))"
                if ctx.source_type == "android"
                else f"({is_doc} OR (m.ZMESSAGETYPE = 8))"
            )

        if not cand_clauses:
            return []

        cand_pred = " OR ".join(cand_clauses)

        if has_all:
            non_gal_placeholders = ", ".join("?" for _ in _NON_GALLERY_TYPES)
            type_filter = f"media_type NOT IN ({non_gal_placeholders})"
            type_params = list(_NON_GALLERY_TYPES)
        elif not types_set:
            non_default = list(_NON_GALLERY_TYPES) + ["link", "document"]
            non_def_placeholders = ", ".join("?" for _ in non_default)
            type_filter = f"media_type NOT IN ({non_def_placeholders})"
            type_params = non_default
        else:
            filter_types = set(types_set)
            if "voice" in filter_types:
                filter_types.remove("voice")
                filter_types.add("audio")
            placeholders = ", ".join("?" for _ in filter_types)
            type_filter = f"media_type IN ({placeholders})"
            type_params = list(filter_types)

        if has_voice and not has_audio and not has_all:
            type_filter = f"({type_filter}) AND is_voice_note = 1"
        elif has_audio and not has_voice and not has_all:
            type_filter = f"({type_filter}) AND is_voice_note = 0"

        if ctx.source_type == "android" and ctx.caps.has_android_hd:
            hd_dedup_clause = _ANDROID_HD_DEDUP_CLAUSE
        elif ctx.source_type == "ios" and ctx.caps.has_ios_hd:
            hd_dedup_clause = _IOS_HD_DEDUP_CLAUSE
        else:
            hd_dedup_clause = ""

        id_select = (
            ctx.queries.android_media_id_select
            if ctx.source_type == "android"
            else ctx.queries.ios_media_id_select
        )
        id_col = "m._id" if ctx.source_type == "android" else "m.Z_PK"

        curr_before = before_val
        curr_before_id = before_id_val
        seen_ids: set = set()
        while len(rows) < GALLERY_PAGE_SIZE:
            batch_ts_clause = ""
            batch_params = list(chat_params)
            if curr_before is not None:
                if curr_before_id is not None:
                    batch_ts_clause = f"AND ({ts_col} < ? OR ({ts_col} = ? AND {id_col} < ?))"
                    batch_params.extend([curr_before, curr_before, curr_before_id])
                else:
                    batch_ts_clause = f"AND {ts_col} < ?"
                    batch_params.append(curr_before)
            needed = GALLERY_PAGE_SIZE - len(rows)
            batch_limit = max(needed, GALLERY_PAGE_SIZE)

            archived_clause = (
                "AND ac.archive_path IS NOT NULL AND ac.archive_path != ''"
                if is_archived_only
                else ""
            )

            # Stage 1: Fast candidate ID selection (scans indexed table with limit)
            stage1_sql = f"""
                {id_select}
                WHERE {chat_pred} {extra} {hd_dedup_clause} {archived_clause} AND ({cand_pred}) {batch_ts_clause}
                ORDER BY {ts_col} DESC, {id_col} DESC
                LIMIT ?
            """
            id_rows = conn.execute(stage1_sql, batch_params + [batch_limit]).fetchall()
            if not id_rows:
                break
            cand_ids = [r[0] for r in id_rows]

            # Stage 2: Targeted hydration of selected IDs with full joins
            ph = ", ".join("?" for _ in cand_ids)
            stage2_type_filter = (
                f"({type_filter}) AND archive_path IS NOT NULL AND archive_path != '' AND media_type != 'link'"
                if is_archived_only
                else type_filter
            )
            stage2_sql = f"""
                SELECT * FROM (
                    {select}
                    WHERE {id_col} IN ({ph})
                )
                WHERE {stage2_type_filter}
                ORDER BY timestamp_ms DESC, msg_id DESC
            """
            raw_rows = [
                dict(r) for r in conn.execute(stage2_sql, cand_ids + type_params).fetchall()
            ]
            if raw_rows and ctx.source_type is not None:
                grouped: list[list[dict]] = []
                by_msg_id: dict[object, list[dict]] = {}
                for r in raw_rows:
                    mid = r.get("msg_id")
                    if mid is None:
                        grouped.append([r])
                    elif mid in by_msg_id:
                        by_msg_id[mid].append(r)
                    else:
                        bucket = [r]
                        by_msg_id[mid] = bucket
                        grouped.append(bucket)
                deduped_rows = [
                    _select_preferred_archive_row(bucket, chat_type) for bucket in grouped
                ]
                _hydrate_quoted_rows(deduped_rows, ctx.source_type, conn)
                _hydrate_link_preview_rows(deduped_rows, ctx.source_type)
                _hydrate_live_photos(deduped_rows, ctx.source_type, conn)
                _hydrate_sticker_audio(deduped_rows, ctx.source_type, conn)
                for r in deduped_rows:
                    r.pop("_quoted_sender_jid", None)
                    mid = r.get("msg_id")
                    if mid and mid in seen_ids:
                        continue
                    if r.get("is_live_photo_video"):
                        continue
                    if r.get("is_view_once") and not r.get("archive_path"):
                        continue
                    if mid:
                        seen_ids.add(mid)
                    rows.append(r)
                    if len(rows) >= GALLERY_PAGE_SIZE:
                        break
            if len(id_rows) < batch_limit:
                break
            last_id, last_ts = id_rows[-1][0], id_rows[-1][1]
            if curr_before is not None and (
                last_ts > curr_before
                or (
                    last_ts == curr_before
                    and curr_before_id is not None
                    and last_id >= curr_before_id
                )
            ):
                curr_before = curr_before - 1
                curr_before_id = None
            else:
                curr_before = last_ts
                curr_before_id = last_id

    pres = ctx.get_preserved()
    if pres is not None:
        try:
            if has_all:
                pres_types = {
                    "image",
                    "video",
                    "audio",
                    "gif",
                    "sticker",
                    "document",
                    "vcard",
                    "link",
                }
            elif not types_set:
                pres_types = {"image", "video", "audio", "gif", "sticker", "vcard"}
            else:
                pres_types = set(media_types)
                if has_link:
                    pres_types.add("link")
                if has_doc:
                    pres_types.add("document")

            if is_archived_only:
                pres_types.discard("link")

            pres_rows = (
                _query_preserved_media(
                    pres,
                    chat_id=chat_id,
                    chat_type=chat_type,
                    media_types=pres_types,
                    include_voice=has_voice,
                    include_audio=has_audio,
                    archived_only=is_archived_only,
                    before_ts=before_val,
                    before_id=before_id_val,
                    limit=GALLERY_PAGE_SIZE,
                )
                if pres_types
                else []
            )
            filtered_pres = [
                pr
                for pr in pres_rows
                if not (pr.get("is_view_once") and not pr.get("archive_path"))
            ]
            if filtered_pres:
                rows = _merge_messages(
                    rows, filtered_pres, descending=True, limit=GALLERY_PAGE_SIZE
                )
        except Exception:
            pass

    if is_archived_only:
        rows = [r for r in rows if r.get("archive_path")]

    for r in rows:
        r.pop("audio_waveform", None)
        r.pop("waveform", None)
        r.pop("_raw_metadata", None)
        if not r.get("archive_path") and r.get("media_type") not in (
            "link",
            "text",
            "vcard",
        ):
            r["is_missing"] = 1
        else:
            r["is_missing"] = 0

    _hydrate_transcriptions(rows, ctx.get_cache(), chat_id, chat_type)
    return rows
