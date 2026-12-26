"""Jump-to-message timestamp/ID window queries for Android, iOS, and preserved DBs."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from ...hydration import (
    _format_service_rows,
    _hydrate_link_preview_rows,
    _hydrate_live_photos,
    _hydrate_mentions,
    _hydrate_poll_rows,
    _hydrate_quoted_rows,
    _hydrate_sticker_audio,
    _hydrate_transcriptions,
    _ios_reactions,
    _normalize_message_rows,
    _resolve_and_cache_reactions,
    _strip_none_reactions,
)
from ...preserved import (
    _merge_messages,
    _query_preserved_messages,
    _resolve_quoted_msg_ids,
)
from ...web_enrichment import enrich_message_senders
from ..calls import (
    _fetch_chat_calls_for_window,
    _merge_chat_calls_with_messages,
    _preserve_target_in_slice,
)
from ..sql_builder import _ios_chat_filter, _resolve_android_chat_filter
from ._common import InvalidMessageQueryError, _ios_apple_bound

if TYPE_CHECKING:
    from ...context import ViewerContext


def get_messages_at(
    ctx: ViewerContext,
    chat_id: str,
    chat_type: str,
    ts_raw: str | None,
    msg_id_raw: str | None,
    limit: int,
) -> list[dict[str, Any]]:
    """Return a centered window of hydrated messages around a target timestamp or message ID."""
    target_msg_id: int | None = None
    if msg_id_raw:
        if not msg_id_raw.startswith("call:"):
            try:
                target_msg_id = int(msg_id_raw)
            except ValueError:
                raise InvalidMessageQueryError("msg_id must be an integer") from None

    ts: int | None = None
    if ts_raw:
        try:
            ts = int(ts_raw)
        except ValueError:
            raise InvalidMessageQueryError("ts must be an integer") from None

    conn = ctx.get_wa()
    pres = ctx.get_preserved()

    if target_msg_id is not None and ts is None:
        if target_msg_id < 0 and pres is not None:
            has_pres_tbl = bool(
                pres.execute(
                    "SELECT 1 FROM sqlite_master WHERE type='table' AND name='preserved_messages'"
                ).fetchone()
            )
            if has_pres_tbl:
                pres_lookup_id = abs(target_msg_id)
                row = pres.execute(
                    "SELECT timestamp_ms, chat_id, chat_type FROM preserved_messages WHERE rowid = ?",
                    (pres_lookup_id,),
                ).fetchone()
                if row:
                    ts = int(row[0])
                    if not chat_id and row[1]:
                        chat_id = str(row[1])
                    if not chat_type and row[2]:
                        chat_type = str(row[2])
        elif conn is not None and ctx.source_type == "android":
            has_msg_tbl = bool(
                conn.execute(
                    "SELECT 1 FROM sqlite_master WHERE type='table' AND name='message'"
                ).fetchone()
            )
            if has_msg_tbl:
                from ..sql_builder import android_is_group_pred

                is_grp_pred = android_is_group_pred(
                    ctx.caps.has_jid_server, ctx.caps.has_jid_raw_string, "c", "j"
                )
                row = conn.execute(
                    f"""SELECT m.timestamp, m.chat_row_id,
                              CASE WHEN {is_grp_pred} THEN 'group' ELSE 'contact' END
                       FROM message m
                       LEFT JOIN chat c ON c._id = m.chat_row_id
                       LEFT JOIN jid j ON j._id = c.jid_row_id
                       WHERE m._id = ?""",
                    (target_msg_id,),
                ).fetchone()
                if row:
                    ts = int(row[0])
                    if not chat_id and row[1] is not None:
                        chat_id = str(row[1])
                    if not chat_type and row[2]:
                        chat_type = str(row[2])
        elif conn is not None and ctx.source_type == "ios":
            has_zwamsg = bool(
                conn.execute(
                    "SELECT 1 FROM sqlite_master WHERE type='table' AND name='ZWAMESSAGE'"
                ).fetchone()
            )
            if has_zwamsg:
                row = conn.execute(
                    """SELECT m.ZMESSAGEDATE, m.ZCHATSESSION,
                              CASE WHEN s.ZCONTACTJID LIKE '%@g.us' THEN 'group' ELSE 'contact' END
                       FROM ZWAMESSAGE m
                       LEFT JOIN ZWACHATSESSION s ON s.Z_PK = m.ZCHATSESSION
                       WHERE m.Z_PK = ?""",
                    (target_msg_id,),
                ).fetchone()
                if row and row[0] is not None:
                    ts = int(round((float(row[0]) + 978307200.0) * 1000.0))
                    if not chat_id and row[1] is not None:
                        chat_id = str(row[1])
                    if not chat_type and row[2]:
                        chat_type = str(row[2])

    if ts is None:
        raise InvalidMessageQueryError("ts or valid msg_id is required")

    half = limit // 2
    conn = ctx.get_wa()
    if conn is None:
        pres = ctx.get_preserved()
        pres_before: list[dict] = []
        pres_after: list[dict] = []
        target_key = (
            msg_id_raw if (msg_id_raw and msg_id_raw.startswith("call:")) else target_msg_id
        )
        if pres is not None:
            pres_before = _query_preserved_messages(
                pres, chat_id, chat_type, ts, None, True, False, half
            )
            pres_after = _query_preserved_messages(
                pres, chat_id, chat_type, None, ts, False, False, half
            )
            _resolve_quoted_msg_ids(pres_before, ctx.source_type or "", None, pres)
            _resolve_quoted_msg_ids(pres_after, ctx.source_type or "", None, pres)
        _, pres_calls_before = _fetch_chat_calls_for_window(
            ctx.source_type or "",
            None,
            ctx.get_archive(),
            pres,
            ctx.wa_db_path,
            ctx.output_root,
            chat_id,
            chat_type,
            ts,
            None,
            True,
            False,
            half,
            ctx.android_chat_row_ids_cache,
        )
        _, pres_calls_after = _fetch_chat_calls_for_window(
            ctx.source_type or "",
            None,
            ctx.get_archive(),
            pres,
            ctx.wa_db_path,
            ctx.output_root,
            chat_id,
            chat_type,
            None,
            ts,
            False,
            False,
            half,
            ctx.android_chat_row_ids_cache,
        )
        merged_before = _merge_chat_calls_with_messages(
            pres_before, [], pres_calls_before, True, half
        )
        merged_after = _merge_chat_calls_with_messages(
            pres_after, [], pres_calls_after, False, half
        )
        merged_before = _preserve_target_in_slice(
            merged_before, pres_before + pres_calls_before, target_key
        )
        merged_after = _preserve_target_in_slice(
            merged_after, pres_after + pres_calls_after, target_key
        )
        combined = list(reversed(merged_before)) + merged_after
        _hydrate_transcriptions(combined, ctx.get_cache(), chat_id, chat_type)
        enrich_message_senders(ctx, combined)
        return _normalize_message_rows(combined)

    assert ctx.source_type is not None
    select = ctx.queries.android_select if ctx.source_type == "android" else ctx.queries.ios_select
    extra = ctx.queries.android_filter if ctx.source_type == "android" else ctx.queries.ios_filter

    if ctx.source_type == "android":
        chat_pred, chat_params = _resolve_android_chat_filter(
            conn, chat_id, chat_type, ctx.android_chat_row_ids_cache
        )
        ts_col = ctx.queries.android_ts
        sort_phys_col = "m._id"
        before_op, before_param = "<=", ts
        after_op, after_param = ">", ts
    else:
        chat_pred, chat_params = _ios_chat_filter(chat_id)
        ts_col = "m.ZMESSAGEDATE"
        sort_phys_col = "m.Z_PK"
        before_op, before_param = _ios_apple_bound(ts, True, True)
        after_op, after_param = _ios_apple_bound(ts, False, False)

    before_rows = conn.execute(
        f"{select} WHERE {chat_pred} AND {ts_col} {before_op} ? {extra} ORDER BY {ts_col} DESC, {sort_phys_col} DESC LIMIT ?",
        chat_params + [before_param, half],
    ).fetchall()
    after_rows = conn.execute(
        f"{select} WHERE {chat_pred} AND {ts_col} {after_op} ? {extra} ORDER BY {ts_col} ASC, {sort_phys_col} ASC LIMIT ?",
        chat_params + [after_param, half],
    ).fetchall()

    combined = [dict(r) for r in reversed(before_rows)] + [dict(r) for r in after_rows]
    if target_msg_id is not None and target_msg_id > 0:
        present_ids = {int(r["msg_id"]) for r in combined}
        if target_msg_id not in present_ids:
            id_col = "m._id" if ctx.source_type == "android" else "m.Z_PK"
            target_row = conn.execute(
                f"{select} WHERE {chat_pred} AND {id_col} = ? {extra} LIMIT 1",
                chat_params + [target_msg_id],
            ).fetchone()
            if target_row is not None:
                target_dict = dict(target_row)
                if int(target_dict["timestamp_ms"]) <= ts:
                    combined.insert(0, target_dict)
                else:
                    combined.append(target_dict)
    _format_service_rows(
        combined,
        ctx.source_type,
        conn,
        ctx.caps.has_mcp,
        ctx.caps.has_lid_dn,
        ctx.caps.has_jid_server,
        ctx.caps.has_jid_raw_string,
    )
    if ctx.source_type == "android" and combined and ctx.caps.has_reactions:
        _resolve_and_cache_reactions(
            ctx.source_type,
            conn,
            ctx.get_archive(),
            combined,
            archive_lock=ctx.archive_lock,
        )
    elif ctx.source_type == "ios" and combined and ctx.caps.has_ios_reactions:
        msg_ids = [r["msg_id"] for r in combined]
        ios_rx = _ios_reactions(conn, chat_id, msg_ids)
        for row in combined:
            reactors = ios_rx.get(row["msg_id"])
            if reactors:
                row["reactions"] = ",".join(e for _, e, _ in reactors)
                row["reactions_from_me"] = ",".join(str(f) for _, _, f in reactors)
            else:
                row["reactions"] = None
    for row in combined:
        row.pop("action_type", None)
        row.pop("participant_name", None)
        row.pop("group_event_type", None)
        row.pop("raw_msg_type", None)
        row.pop("member_jid", None)
        row.setdefault("is_starred", 0)
        row.setdefault("is_pinned", 0)
        row.setdefault("is_video_note", 0)
    pres = ctx.get_preserved()
    _hydrate_mentions(combined, ctx.source_type, conn, pres)
    _hydrate_poll_rows(combined, ctx.source_type, conn)
    _hydrate_quoted_rows(combined, ctx.source_type, conn)
    _hydrate_link_preview_rows(combined, ctx.source_type)
    _hydrate_live_photos(combined, ctx.source_type, conn)
    _hydrate_sticker_audio(combined, ctx.source_type, conn)
    live_before = [r for r in combined if r["timestamp_ms"] <= ts]
    live_after = [r for r in combined if r["timestamp_ms"] > ts]
    if pres is not None:
        pres_before = _query_preserved_messages(
            pres, chat_id, chat_type, ts, None, True, False, half
        )
        pres_after = _query_preserved_messages(
            pres, chat_id, chat_type, None, ts, False, False, half
        )
        if pres_before:
            _hydrate_mentions(pres_before, ctx.source_type, conn, pres)
        if pres_after:
            _hydrate_mentions(pres_after, ctx.source_type, conn, pres)
        merged_before = _merge_messages(live_before, pres_before, True, half)
        merged_after = _merge_messages(live_after, pres_after, False, half)
    else:
        merged_before = list(reversed(live_before))
        merged_after = live_after

    combined_msgs = list(reversed(merged_before)) + merged_after
    _resolve_quoted_msg_ids(combined_msgs, ctx.source_type, conn, pres)
    live_calls_before, pres_calls_before = _fetch_chat_calls_for_window(
        ctx.source_type,
        conn,
        ctx.get_archive(),
        pres,
        ctx.wa_db_path,
        ctx.output_root,
        chat_id,
        chat_type,
        ts,
        None,
        True,
        False,
        half,
        ctx.android_chat_row_ids_cache,
    )
    live_calls_after, pres_calls_after = _fetch_chat_calls_for_window(
        ctx.source_type,
        conn,
        ctx.get_archive(),
        pres,
        ctx.wa_db_path,
        ctx.output_root,
        chat_id,
        chat_type,
        None,
        ts,
        False,
        False,
        half,
        ctx.android_chat_row_ids_cache,
    )
    msgs_before = [r for r in combined_msgs if r["timestamp_ms"] <= ts]
    msgs_after = [r for r in combined_msgs if r["timestamp_ms"] > ts]
    target_key = msg_id_raw if (msg_id_raw and msg_id_raw.startswith("call:")) else target_msg_id
    final_before = _merge_chat_calls_with_messages(
        list(reversed(msgs_before)), live_calls_before, pres_calls_before, True, half
    )
    final_after = _merge_chat_calls_with_messages(
        msgs_after, live_calls_after, pres_calls_after, False, half
    )
    final_before = _preserve_target_in_slice(
        final_before,
        msgs_before + live_calls_before + pres_calls_before,
        target_key,
    )
    final_after = _preserve_target_in_slice(
        final_after,
        msgs_after + live_calls_after + pres_calls_after,
        target_key,
    )
    combined = list(reversed(final_before)) + final_after
    _hydrate_transcriptions(combined, ctx.get_cache(), chat_id, chat_type)
    enrich_message_senders(ctx, combined)
    return _strip_none_reactions(_normalize_message_rows(combined))
