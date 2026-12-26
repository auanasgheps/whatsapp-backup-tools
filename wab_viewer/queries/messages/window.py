"""Paginated message timeline window queries for Android, iOS, and preserved DBs."""

from __future__ import annotations

import sqlite3
import threading
from typing import TYPE_CHECKING, Any

from ...fts import _maybe_start_indexing
from ...hydration import (
    _backfill_recent_messages,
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
)
from ...preserved import (
    _merge_messages,
    _query_preserved_messages,
    _resolve_quoted_msg_ids,
)
from ...web_enrichment import enrich_message_senders
from ..calls import _fetch_chat_calls_for_window, _merge_chat_calls_with_messages
from ..sql_builder import _ios_chat_filter, _resolve_android_chat_filter
from ._common import _ios_apple_bound

if TYPE_CHECKING:
    from ...context import ViewerContext


def get_messages_window(
    ctx: ViewerContext,
    chat_id: str,
    chat_type: str,
    before: str | None,
    after: str | None,
    inclusive: bool,
    limit: int,
    cursor_id: int | None,
) -> list[dict[str, Any]]:
    """Return a paginated window of hydrated messages and interleaved call bubbles."""
    b_val = None
    if before:
        try:
            b_val = int(float(before))
        except (ValueError, TypeError):
            b_val = None

    a_val = None
    if after:
        try:
            a_val = int(float(after))
        except (ValueError, TypeError):
            a_val = None

    if b_val is None and a_val is None and ctx.source_type == "android":
        arch_conn = ctx.get_archive()
        rows = arch_conn.execute(
            """SELECT * FROM recent_messages
               WHERE chat_id = ? AND chat_type = ?
               ORDER BY timestamp_ms DESC, msg_id DESC LIMIT ?""",
            (chat_id, chat_type, limit),
        ).fetchall()
        if rows:
            if ctx.wa_db_path is not None and ctx.source_type is not None:
                _maybe_start_indexing(
                    chat_id,
                    chat_type,
                    ctx.get_cache(),
                    ctx.source_type,
                    ctx.wa_db_path,
                    ctx.output_root,
                    ctx.indexing_state,
                    ctx.indexing_lock,
                    ctx.cache_write_lock,
                )
            if ctx.source_type == "android" and rows:
                rows = [dict(r) for r in rows]
                for r in rows:
                    r.setdefault("is_starred", 0)
                    r.setdefault("is_pinned", 0)
                    r.setdefault("is_forwarded", 0)
                    r.setdefault("is_frequently_forwarded", 0)
                    if r.get("chat_type") == "contact" and r.get("media_type") == "service":
                        tb_low = (r.get("text_body") or "").strip().lower()
                        if (
                            not tb_low
                            or "group subject" in tb_low
                            or "group description" in tb_low
                            or tb_low in ("you deleted this message", "this message was deleted")
                        ):
                            r["media_type"] = "deleted"
                            r["text_body"] = (
                                "You deleted this message"
                                if r.get("from_me") == 1
                                else "This message was deleted"
                            )
                needs_refresh = False
                wa_conn = ctx.get_wa()
                if wa_conn is not None and ctx.caps.has_message_revoked and rows:
                    cached_mids = {r["msg_id"] for r in rows}
                    min_ts = rows[-1]["timestamp_ms"]
                    max_ts = rows[0]["timestamp_ms"]
                    chat_pred, chat_params = _resolve_android_chat_filter(
                        wa_conn, chat_id, chat_type, ctx.android_chat_row_ids_cache
                    )
                    try:
                        missing_rev = wa_conn.execute(
                            f"""SELECT m._id FROM message m
                                   JOIN message_revoked mr ON mr.message_row_id = m._id
                                   WHERE {chat_pred} AND m.timestamp >= ? AND m.timestamp <= ?
                                   LIMIT 1""",
                            chat_params + [min_ts, max_ts],
                        ).fetchone()
                        if missing_rev and missing_rev[0] not in cached_mids:
                            needs_refresh = True
                    except sqlite3.OperationalError:
                        pass
                if not needs_refresh:
                    if ctx.caps.has_android_hd and ctx.get_wa() is not None:
                        mids = [r["msg_id"] for r in rows]
                        if mids and wa_conn is not None:
                            placeholders = ",".join("?" * len(mids))
                            try:
                                hd_parents = {
                                    r[0]
                                    for r in wa_conn.execute(
                                        f"""SELECT ma.parent_message_row_id FROM message_association ma
                                           JOIN message_media mm_hd ON mm_hd.message_row_id = ma.child_message_row_id
                                           WHERE ma.parent_message_row_id IN ({placeholders})
                                             AND ma.association_type IN (12, 7)
                                             AND mm_hd.file_path IS NOT NULL""",
                                        mids,
                                    ).fetchall()
                                }
                                if hd_parents:
                                    rows = [r for r in rows if r["msg_id"] not in hd_parents]
                            except sqlite3.OperationalError:
                                pass
                    call_after_ms = None
                    if len(rows) < limit and wa_conn is not None and rows:
                        chat_pred, chat_params = _resolve_android_chat_filter(
                            wa_conn, chat_id, chat_type, ctx.android_chat_row_ids_cache
                        )
                        has_older = wa_conn.execute(
                            f"""SELECT 1 FROM message m
                                WHERE {chat_pred} AND m.timestamp < ?
                                LIMIT 1""",
                            chat_params + [rows[-1]["timestamp_ms"]],
                        ).fetchone()
                        if has_older:
                            call_after_ms = rows[-1]["timestamp_ms"]
                if not needs_refresh:
                    unresolved_media = [
                        r
                        for r in rows
                        if r.get("media_type") not in ("text", "link", "deleted", "service")
                        and not r.get("archive_path")
                    ]
                    if unresolved_media and wa_conn is not None:
                        mids = [r["msg_id"] for r in unresolved_media]
                        placeholders = ",".join("?" * len(mids))
                        try:
                            found_copies = wa_conn.execute(
                                f"""SELECT m._id, ac.archive_path
                                   FROM message m
                                   JOIN message_media mm ON mm.message_row_id = m._id
                                   JOIN arch.archive_copies ac ON ac.original_path IN (
                                       COALESCE(mm.file_path, 'vcard:' || m._id),
                                       REPLACE(COALESCE(mm.file_path, ''), '\\', '/'),
                                       REPLACE(COALESCE(mm.file_path, ''), '/', '\\'),
                                       CASE WHEN mm.file_path LIKE 'WhatsApp/%' OR mm.file_path LIKE 'WhatsApp\\%'
                                            THEN SUBSTR(REPLACE(mm.file_path, '\\', '/'), 10) END,
                                       CASE WHEN mm.file_path LIKE 'WhatsApp/%' OR mm.file_path LIKE 'WhatsApp\\%'
                                            THEN REPLACE(SUBSTR(REPLACE(mm.file_path, '\\', '/'), 10), '/', '\\') END,
                                       CASE WHEN mm.file_path NOT LIKE 'WhatsApp/%' AND mm.file_path NOT LIKE 'WhatsApp\\%' AND mm.file_path IS NOT NULL
                                            THEN 'WhatsApp/' || REPLACE(mm.file_path, '\\', '/') END,
                                       CASE WHEN mm.file_path NOT LIKE 'WhatsApp/%' AND mm.file_path NOT LIKE 'WhatsApp\\%' AND mm.file_path IS NOT NULL
                                            THEN 'WhatsApp\\' || REPLACE(mm.file_path, '/', '\\') END
                                   )
                                   WHERE m._id IN ({placeholders}) AND ac.archive_path IS NOT NULL""",
                                mids,
                            ).fetchall()
                            if found_copies:
                                copy_map = {r[0]: r[1] for r in found_copies}
                                with ctx.archive_lock:
                                    for r in rows:
                                        if r["msg_id"] in copy_map:
                                            r["archive_path"] = copy_map[r["msg_id"]]
                                            arch_conn.execute(
                                                "UPDATE recent_messages SET archive_path = ? WHERE msg_id = ?",
                                                (copy_map[r["msg_id"]], r["msg_id"]),
                                            )
                                    arch_conn.commit()
                        except sqlite3.OperationalError:
                            pass
                    missing_rx = [r["msg_id"] for r in rows if r.get("reactions") is None]
                    if missing_rx:
                        rx_cache = arch_conn.execute(
                            """SELECT msg_id, reactions FROM reactions_cache
                               WHERE chat_id = ? AND msg_id IN ("""
                            + ",".join("?" * len(missing_rx))
                            + """)""",
                            [chat_id] + missing_rx,
                        ).fetchall()
                        rx_map = {r["msg_id"]: r["reactions"] for r in rx_cache}
                        still_missing = [mid for mid in missing_rx if mid not in rx_map]
                        cache_inserts: list[tuple[str, int, str]] = []
                        if still_missing and wa_conn is not None and ctx.caps.has_reactions:
                            wa_rows = wa_conn.execute(
                                f"""
                                    SELECT ao.parent_message_row_id AS msg_id,
                                           GROUP_CONCAT(r.reaction) AS reactions
                                    FROM message_add_on ao
                                    JOIN message_add_on_reaction r ON r.message_add_on_row_id = ao._id
                                    WHERE ao.parent_message_row_id IN ({",".join("?" * len(still_missing))})
                                    GROUP BY ao.parent_message_row_id
                                """,
                                still_missing,
                            ).fetchall()
                            found_ids = set()
                            for wr in wa_rows:
                                rx_map[wr["msg_id"]] = wr["reactions"]
                                found_ids.add(wr["msg_id"])
                                cache_inserts.append((chat_id, wr["msg_id"], wr["reactions"]))
                            for mid in still_missing:
                                if mid not in found_ids:
                                    rx_map[mid] = ""
                                    cache_inserts.append((chat_id, mid, ""))
                        with ctx.archive_lock:
                            if cache_inserts:
                                arch_conn.executemany(
                                    "INSERT INTO reactions_cache (chat_id, msg_id, reactions) "
                                    "VALUES (?, ?, ?) "
                                    "ON CONFLICT(chat_id, msg_id) DO UPDATE SET reactions = excluded.reactions",
                                    cache_inserts,
                                )
                            updated_recent = False
                            for row in rows:
                                if row["msg_id"] in rx_map:
                                    val = rx_map[row["msg_id"]]
                                    row["reactions"] = val if val else None
                                    arch_conn.execute(
                                        "UPDATE recent_messages SET reactions = ? WHERE chat_id = ? AND msg_id = ?",
                                        (row["reactions"], chat_id, row["msg_id"]),
                                    )
                                    updated_recent = True
                            if cache_inserts or updated_recent:
                                arch_conn.commit()
                    if wa_conn is not None:
                        _hydrate_poll_rows(rows, ctx.source_type, wa_conn)
                    _hydrate_quoted_rows(rows, ctx.source_type, wa_conn)
                    _hydrate_link_preview_rows(rows, ctx.source_type)
                    _hydrate_live_photos(rows, ctx.source_type, wa_conn)
                    _hydrate_sticker_audio(rows, ctx.source_type, wa_conn)
                    pres = ctx.get_preserved()
                    if pres is not None:
                        pres_rows = _query_preserved_messages(
                            pres, chat_id, chat_type, None, None, False, False, limit
                        )
                        if call_after_ms is not None and pres_rows:
                            pres_rows = [r for r in pres_rows if r["timestamp_ms"] >= call_after_ms]
                        if pres_rows:
                            rows = _merge_messages(rows, pres_rows, True, limit)
                    _hydrate_mentions(rows, ctx.source_type, ctx.get_wa(), pres)
                    _resolve_quoted_msg_ids(rows, ctx.source_type, ctx.get_wa(), pres)
                    live_calls, pres_calls = _fetch_chat_calls_for_window(
                        ctx.source_type,
                        ctx.get_wa(),
                        ctx.get_archive(),
                        pres,
                        ctx.wa_db_path,
                        ctx.output_root,
                        chat_id,
                        chat_type,
                        None,
                        call_after_ms,
                        False,
                        call_after_ms is not None,
                        limit,
                        ctx.android_chat_row_ids_cache,
                    )
                    rows = _merge_chat_calls_with_messages(
                        rows, live_calls, pres_calls, True, limit
                    )
                    _hydrate_transcriptions(rows, ctx.get_cache(), chat_id, chat_type)
                    enrich_message_senders(ctx, rows)
                    return _normalize_message_rows(rows)

    conn = ctx.get_wa()
    if conn is None:
        src_type = ctx.source_type or ""
        pres = ctx.get_preserved()
        pres_rows: list[dict] = []
        if pres is not None:
            pres_rows = _query_preserved_messages(
                pres, chat_id, chat_type, b_val, a_val, inclusive, inclusive, limit
            )
            _resolve_quoted_msg_ids(pres_rows, src_type, None, pres)
        descending = a_val is None
        _, pres_calls = _fetch_chat_calls_for_window(
            src_type,
            None,
            ctx.get_archive(),
            pres,
            ctx.wa_db_path,
            ctx.output_root,
            chat_id,
            chat_type,
            b_val,
            a_val,
            inclusive,
            inclusive,
            limit,
            ctx.android_chat_row_ids_cache,
        )
        merged = _merge_chat_calls_with_messages(pres_rows, [], pres_calls, descending, limit)
        _hydrate_transcriptions(merged, ctx.get_cache(), chat_id, chat_type)
        enrich_message_senders(ctx, merged)
        return _normalize_message_rows(merged)

    assert ctx.source_type is not None
    if b_val is None and a_val is None and ctx.wa_db_path is not None:
        _maybe_start_indexing(
            chat_id,
            chat_type,
            ctx.get_cache(),
            ctx.source_type,
            ctx.wa_db_path,
            ctx.output_root,
            ctx.indexing_state,
            ctx.indexing_lock,
            ctx.cache_write_lock,
        )

    select = ctx.queries.android_select if ctx.source_type == "android" else ctx.queries.ios_select
    extra = ctx.queries.android_filter if ctx.source_type == "android" else ctx.queries.ios_filter

    if ctx.source_type == "android":
        chat_pred, chat_params = _resolve_android_chat_filter(
            conn, chat_id, chat_type, ctx.android_chat_row_ids_cache
        )
        ts_col = ctx.queries.android_ts
        sort_phys_col = "m._id"
    else:
        chat_pred, chat_params = _ios_chat_filter(chat_id)
        ts_col = "m.ZMESSAGEDATE"
        sort_phys_col = "m.Z_PK"

    if b_val is not None and cursor_id is not None and ctx.source_type == "android":
        # Composite (timestamp, _id) cursor: pages through messages sharing one timestamp.
        sql = f"{select} WHERE {chat_pred} AND ({ts_col}, {sort_phys_col}) < (?, ?) {extra} ORDER BY {ts_col} DESC, {sort_phys_col} DESC LIMIT ?"
        rows = conn.execute(sql, chat_params + [b_val, cursor_id, limit]).fetchall()
    elif a_val is not None and cursor_id is not None and ctx.source_type == "android":
        sql = f"{select} WHERE {chat_pred} AND ({ts_col}, {sort_phys_col}) > (?, ?) {extra} ORDER BY {ts_col} ASC, {sort_phys_col} ASC LIMIT ?"
        rows = conn.execute(sql, chat_params + [a_val, cursor_id, limit]).fetchall()
    elif b_val is not None:
        if ctx.source_type == "ios":
            b_op, b_param = _ios_apple_bound(b_val, inclusive, True)
        else:
            b_op, b_param = ("<=" if inclusive else "<"), b_val
        sql = f"{select} WHERE {chat_pred} AND {ts_col} {b_op} ? {extra} ORDER BY {ts_col} DESC, {sort_phys_col} DESC LIMIT ?"
        rows = conn.execute(sql, chat_params + [b_param, limit]).fetchall()
    elif a_val is not None:
        if ctx.source_type == "ios":
            a_op, a_param = _ios_apple_bound(a_val, inclusive, False)
        else:
            a_op, a_param = (">=" if inclusive else ">"), a_val
        sql = f"{select} WHERE {chat_pred} AND {ts_col} {a_op} ? {extra} ORDER BY {ts_col} ASC, {sort_phys_col} ASC LIMIT ?"
        rows = conn.execute(sql, chat_params + [a_param, limit]).fetchall()
    else:
        sql = f"{select} WHERE {chat_pred} {extra} ORDER BY {ts_col} DESC, {sort_phys_col} DESC LIMIT ?"
        rows = conn.execute(sql, chat_params + [limit]).fetchall()

    rows = [dict(r) for r in rows]
    _format_service_rows(
        rows,
        ctx.source_type,
        conn,
        ctx.caps.has_mcp,
        ctx.caps.has_lid_dn,
        ctx.caps.has_jid_server,
        ctx.caps.has_jid_raw_string,
    )

    if ctx.source_type == "android" and rows and ctx.caps.has_reactions:
        msg_ids = [r["msg_id"] for r in rows]
        placeholders = ",".join("?" * len(msg_ids))
        arch_conn = ctx.get_archive()
        cached = arch_conn.execute(
            f"SELECT msg_id, reactions FROM reactions_cache "
            f"WHERE chat_id = ? AND msg_id IN ({placeholders})",
            [chat_id] + msg_ids,
        ).fetchall()
        cached_map = {r["msg_id"]: r["reactions"] for r in cached}
        missing = [mid for mid in msg_ids if mid not in cached_map]
        if missing:
            missing_ph = ",".join("?" * len(missing))
            from_wa = conn.execute(
                f"""
                SELECT ao.parent_message_row_id AS msg_id,
                       GROUP_CONCAT(r.reaction) AS reactions
                FROM message_add_on ao
                JOIN message_add_on_reaction r ON r.message_add_on_row_id = ao._id
                WHERE ao.parent_message_row_id IN ({missing_ph})
                GROUP BY ao.parent_message_row_id
            """,
                missing,
            ).fetchall()
            wa_map = {r["msg_id"]: r["reactions"] for r in from_wa}
            cache_inserts = [(chat_id, mid, wa_map.get(mid, "")) for mid in missing]
            if cache_inserts:
                with ctx.archive_lock:
                    arch_conn.executemany(
                        "INSERT INTO reactions_cache (chat_id, msg_id, reactions) "
                        "VALUES (?, ?, ?) "
                        "ON CONFLICT(chat_id, msg_id) DO UPDATE SET reactions = excluded.reactions",
                        cache_inserts,
                    )
                    arch_conn.commit()
            cached_map.update({mid: wa_map.get(mid, "") for mid in missing})
        for row in rows:
            rx_val = cached_map.get(row["msg_id"])
            row["reactions"] = rx_val if rx_val else None
    elif ctx.source_type == "ios" and rows and ctx.caps.has_ios_reactions:
        msg_ids = [r["msg_id"] for r in rows]
        ios_rx = _ios_reactions(conn, chat_id, msg_ids)
        for row in rows:
            reactors = ios_rx.get(row["msg_id"])
            if reactors:
                row["reactions"] = ",".join(e for _, e, _ in reactors)
                row["reactions_from_me"] = ",".join(str(f) for _, _, f in reactors)
            else:
                row["reactions"] = None
    else:
        for row in rows:
            row.setdefault("reactions", None)

    for row in rows:
        row.pop("action_type", None)
        row.pop("participant_name", None)
        row.pop("group_event_type", None)
        row.pop("raw_msg_type", None)
        row.pop("member_jid", None)
        row.setdefault("is_starred", 0)
        row.setdefault("is_pinned", 0)
        row.setdefault("is_video_note", 0)

    pres = ctx.get_preserved()
    _hydrate_mentions(rows, ctx.source_type, conn, pres)
    _hydrate_poll_rows(rows, ctx.source_type, conn)
    _hydrate_quoted_rows(rows, ctx.source_type, conn)
    _hydrate_link_preview_rows(rows, ctx.source_type)
    _hydrate_live_photos(rows, ctx.source_type, conn)
    _hydrate_sticker_audio(rows, ctx.source_type, conn)
    if pres is not None:
        pres_rows = _query_preserved_messages(
            pres, chat_id, chat_type, b_val, a_val, inclusive, inclusive, limit
        )
        if pres_rows:
            _hydrate_mentions(pres_rows, ctx.source_type, conn, pres)
            descending = a_val is None
            rows = _merge_messages(rows, pres_rows, descending, limit)
    _resolve_quoted_msg_ids(rows, ctx.source_type, conn, pres)

    if b_val is None and a_val is None:
        threading.Thread(
            target=_backfill_recent_messages,
            args=(ctx.archive_db_path, [dict(r) for r in rows]),
            kwargs={"archive_lock": ctx.archive_lock},
            daemon=True,
        ).start()

    descending = a_val is None
    live_calls, pres_calls = _fetch_chat_calls_for_window(
        ctx.source_type,
        conn,
        ctx.get_archive(),
        pres,
        ctx.wa_db_path,
        ctx.output_root,
        chat_id,
        chat_type,
        b_val,
        a_val,
        inclusive,
        inclusive,
        limit,
        ctx.android_chat_row_ids_cache,
    )
    rows = _merge_chat_calls_with_messages(rows, live_calls, pres_calls, descending, limit)
    _hydrate_transcriptions(rows, ctx.get_cache(), chat_id, chat_type)
    enrich_message_senders(ctx, rows)
    return _normalize_message_rows(rows)
