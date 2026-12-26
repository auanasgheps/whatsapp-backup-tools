"""Per-chat shared links and documents queries across Android, iOS, and preserved DBs."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from ...hydration import (
    _hydrate_link_preview_rows,
    _hydrate_live_photos,
    _hydrate_quoted_rows,
    _hydrate_transcriptions,
)
from ...preserved import _merge_messages, _query_preserved_media
from ..sql_builder import _ios_chat_filter, _resolve_android_chat_filter
from ._common import _parse_optional_int, _parse_optional_limit

if TYPE_CHECKING:
    from ...context import ViewerContext


def get_chat_links(
    ctx: ViewerContext,
    chat_id: str,
    chat_type: str,
    before: str | None,
    before_id: str | None,
    limit: str | None,
) -> list[dict[str, Any]]:
    """Return paginated link-containing messages for a chat."""
    before_val = _parse_optional_int(before)
    before_id_val = _parse_optional_int(before_id)
    limit_val = _parse_optional_limit(limit)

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
            is_link = ctx.queries.android_is_link
            ts_col = ctx.queries.android_ts
            id_col = "m._id"
        else:
            chat_pred, chat_params = _ios_chat_filter(chat_id)
            is_link = ctx.queries.ios_is_link
            ts_col = ctx.queries.ios_ts
            id_col = "m.Z_PK"

        params = list(chat_params)
        ts_clause = ""
        if before_val is not None:
            if before_id_val is not None:
                ts_clause = f"AND ({ts_col} < ? OR ({ts_col} = ? AND {id_col} < ?))"
                params.extend([before_val, before_val, before_id_val])
            else:
                ts_clause = f"AND {ts_col} < ?"
                params.append(before_val)

        lim_clause = ""
        if limit_val is not None:
            lim_clause = "LIMIT ?"
            params.append(limit_val)

        sql = (
            f"{select} WHERE {chat_pred} {extra} AND {is_link} {ts_clause} "
            f"ORDER BY {ts_col} DESC, {id_col} DESC {lim_clause}"
        )
        rows = [dict(r) for r in conn.execute(sql, params).fetchall()]
        if rows:
            _hydrate_link_preview_rows(rows, ctx.source_type)

    pres = ctx.get_preserved()
    if pres is not None:
        try:
            pres_rows = _query_preserved_media(
                pres,
                chat_id=chat_id,
                chat_type=chat_type,
                media_types={"link"},
                include_voice=False,
                include_audio=False,
                archived_only=False,
                before_ts=before_val,
                before_id=before_id_val,
                limit=limit_val or 500,
            )
            if pres_rows:
                rows = _merge_messages(
                    rows,
                    pres_rows,
                    descending=True,
                    limit=limit_val or (len(rows) + len(pres_rows)),
                )
        except Exception:
            pass

    for r in rows:
        r.pop("audio_waveform", None)
        r.pop("waveform", None)
        r.pop("_raw_metadata", None)
    _hydrate_transcriptions(rows, ctx.get_cache(), chat_id, chat_type)
    return rows


def get_chat_documents(
    ctx: ViewerContext,
    chat_id: str,
    chat_type: str,
) -> list[dict[str, Any]]:
    """Return document messages for a chat."""
    rows: list[dict] = []
    conn = ctx.get_wa()
    if conn is not None and ctx.source_type is not None:
        select = (
            ctx.queries.android_select if ctx.source_type == "android" else ctx.queries.ios_select
        )
        if ctx.source_type == "android":
            chat_pred, chat_params = _resolve_android_chat_filter(
                conn, chat_id, chat_type, ctx.android_chat_row_ids_cache
            )
            is_doc = (
                f"({ctx.queries.android_is_document_undownloaded} OR (m.message_type IN (8, 9)))"
            )
            ts_col = ctx.queries.android_ts
        else:
            chat_pred, chat_params = _ios_chat_filter(chat_id)
            is_doc = f"({ctx.queries.ios_is_document_undownloaded} OR (m.ZMESSAGETYPE = 8))"
            ts_col = ctx.queries.ios_ts
        sql = f"{select} WHERE {chat_pred} AND {is_doc} ORDER BY {ts_col} DESC"
        rows = [dict(r) for r in conn.execute(sql, chat_params).fetchall()]
        _hydrate_quoted_rows(rows, ctx.source_type, conn)
        _hydrate_link_preview_rows(rows, ctx.source_type)
        _hydrate_live_photos(rows, ctx.source_type, conn)
        for r in rows:
            r.pop("_quoted_sender_jid", None)

    pres = ctx.get_preserved()
    if pres is not None:
        try:
            pres_rows = _query_preserved_media(
                pres,
                chat_id=chat_id,
                chat_type=chat_type,
                media_types={"document"},
                include_voice=False,
                include_audio=False,
                archived_only=False,
                before_ts=None,
                before_id=None,
                limit=500,
            )
            if pres_rows:
                rows = _merge_messages(
                    rows,
                    pres_rows,
                    descending=True,
                    limit=len(rows) + len(pres_rows),
                )
        except Exception:
            pass

    for r in rows:
        r.pop("audio_waveform", None)
        r.pop("waveform", None)
        r.pop("_raw_metadata", None)
    _hydrate_transcriptions(rows, ctx.get_cache(), chat_id, chat_type)
    return rows
