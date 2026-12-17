"""Chronological batched message & media fetcher for per-chat static exports."""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from ..context import _ALLOWED_MEDIA_CONTAINERS, ViewerContext, _discover_allowed_media_roots
from ..hydration import (
    _format_service_rows,
    _hydrate_link_preview_rows,
    _hydrate_live_photos,
    _hydrate_mentions,
    _hydrate_poll_rows,
    _hydrate_quoted_rows,
    _hydrate_transcriptions,
    _ios_reactions,
    _normalize_message_rows,
)
from ..preserved import _merge_messages, _query_preserved_messages, _resolve_quoted_msg_ids
from ..queries.calls import _fetch_chat_calls_for_window, _merge_chat_calls_with_messages
from ..queries.chats import get_chat_info
from ..queries.sql_builder import _ios_chat_filter, _resolve_android_chat_filter
from ..web_enrichment import enrich_message_senders

_APPLE_EPOCH_OFFSET = 978307200.0
_NON_MEDIA_TYPES = frozenset(
    {
        "text",
        "link",
        "service",
        "deleted",
        "poll",
        "location",
        "live_location",
        "call",
        "contact",
    }
)


@dataclass(frozen=True)
class ExportOptions:
    """Configuration for a single per-chat static export job."""

    chat_id: str
    chat_type: str
    export_format: str  # "md" or "html"
    include_media: bool
    include_videos: bool
    start_ms: int | None
    end_ms: int | None


def _ios_apple_bound(ms_val: int, inclusive: bool, is_upper: bool) -> tuple[str, float]:
    """Return (SQLite operator, Apple CoreData timestamp) for a Unix-ms boundary."""
    if is_upper:
        adj_ms = ms_val + 1 if inclusive else ms_val
        return "<", (adj_ms / 1000.0) - _APPLE_EPOCH_OFFSET
    adj_ms = ms_val if inclusive else ms_val + 1
    return ">=", (adj_ms / 1000.0) - _APPLE_EPOCH_OFFSET


def resolve_export_media_path(ctx: ViewerContext, raw_archive_path: str | None) -> Path | None:
    """Resolve an archive_path to an existing file inside allowed media roots."""
    if not raw_archive_path:
        return None
    rel = str(raw_archive_path).replace("\\", "/").lstrip("/")
    if not rel:
        return None
    try:
        candidate = (ctx.output_root / rel).resolve()
    except (OSError, ValueError):
        return None
    allowed_roots = getattr(ctx, "allowed_media_roots", None)
    if allowed_roots is None:
        allowed_roots = _discover_allowed_media_roots(ctx.output_root)
        ctx.allowed_media_roots = allowed_roots
    if not any(candidate.is_relative_to(root) for root in allowed_roots):
        first_part = Path(rel).parts[0] if Path(rel).parts else ""
        if first_part in _ALLOWED_MEDIA_CONTAINERS:
            allowed_roots = _discover_allowed_media_roots(ctx.output_root)
            ctx.allowed_media_roots = allowed_roots
            if not any(candidate.is_relative_to(root) for root in allowed_roots):
                return None
        else:
            return None
    if not candidate.is_file():
        return None
    return candidate


def get_export_chat_meta(ctx: ViewerContext, chat_id: str, chat_type: str) -> dict[str, Any]:
    """Return chat display title, type, and participant names for export headers."""
    info = get_chat_info(ctx, chat_id, chat_type)
    title = (info.get("name") or info.get("display_name") or chat_id or "WhatsApp Chat").strip()
    members = info.get("members") or []
    participants: list[str] = []
    for m in members:
        if isinstance(m, dict):
            name = (m.get("name") or m.get("number") or "").strip()
            if name:
                participants.append(name)
    return {
        "chat_id": chat_id,
        "chat_type": chat_type,
        "title": title,
        "participants": participants,
        "member_count": info.get("member_count") or len(participants),
        "first_ts_ms": info.get("first_ts_ms"),
        "last_ts_ms": info.get("last_ts_ms"),
    }


def _build_time_filter_sql(
    source_type: str,
    ts_col: str,
    start_ms: int | None,
    end_ms: int | None,
) -> tuple[str, list[Any]]:
    """Build SQL time-window predicate and parameter list for Android or iOS."""
    clauses: list[str] = []
    params: list[Any] = []
    if start_ms is not None:
        if source_type == "ios":
            op, bound = _ios_apple_bound(start_ms, True, False)
            clauses.append(f"{ts_col} {op} ?")
            params.append(bound)
        else:
            clauses.append(f"{ts_col} >= ?")
            params.append(start_ms)
    if end_ms is not None:
        if source_type == "ios":
            op, bound = _ios_apple_bound(end_ms, True, True)
            clauses.append(f"{ts_col} {op} ?")
            params.append(bound)
        else:
            clauses.append(f"{ts_col} <= ?")
            params.append(end_ms)
    if not clauses:
        return "", []
    return " AND " + " AND ".join(clauses), params


def estimate_chat_export(
    ctx: ViewerContext,
    chat_id: str,
    chat_type: str,
    start_ms: int | None,
    end_ms: int | None,
) -> dict[str, Any]:
    """Compute pre-flight counts and media sizes for a chat export."""
    wa_conn = ctx.get_wa()
    pres_conn = ctx.get_preserved()

    message_count = 0
    first_ts_ms: int | None = None
    last_ts_ms: int | None = None
    total_chars = 0
    seen_media_paths: dict[str, str] = {}

    if wa_conn is not None and ctx.source_type in ("android", "ios"):
        if ctx.source_type == "android":
            chat_pred, chat_params = _resolve_android_chat_filter(
                wa_conn, chat_id, chat_type, ctx.android_chat_row_ids_cache
            )
            select_sql = ctx.queries.android_select
            extra = ctx.queries.android_filter
            ts_col = ctx.queries.android_ts
        else:
            chat_pred, chat_params = _ios_chat_filter(chat_id)
            select_sql = ctx.queries.ios_select
            extra = ctx.queries.ios_filter
            ts_col = "m.ZMESSAGEDATE"

        time_sql, time_params = _build_time_filter_sql(ctx.source_type, ts_col, start_ms, end_ms)
        base_sql = f"{select_sql} WHERE {chat_pred} {time_sql} {extra}"
        all_params = chat_params + time_params

        agg = wa_conn.execute(
            f"""
            SELECT
                COUNT(*) AS cnt,
                MIN(timestamp_ms) AS min_ts,
                MAX(timestamp_ms) AS max_ts,
                COALESCE(SUM(LENGTH(COALESCE(text_body, ''))), 0) AS total_chars
            FROM ({base_sql})
            """,
            all_params,
        ).fetchone()
        if agg:
            message_count += int(agg["cnt"] or 0)
            if agg["min_ts"] is not None:
                first_ts_ms = int(agg["min_ts"])
            if agg["max_ts"] is not None:
                last_ts_ms = int(agg["max_ts"])
            total_chars += int(agg["total_chars"] or 0)

        media_rows = wa_conn.execute(
            f"""
            SELECT DISTINCT archive_path, media_type
            FROM ({base_sql})
            WHERE archive_path IS NOT NULL AND archive_path != ''
            """,
            all_params,
        ).fetchall()
        for mr in media_rows:
            ap = str(mr["archive_path"])
            mtype = str(mr["media_type"] or "")
            if mtype not in _NON_MEDIA_TYPES and ap not in seen_media_paths:
                seen_media_paths[ap] = mtype

    if pres_conn is not None:
        has_pres = bool(
            pres_conn.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='preserved_messages'"
            ).fetchone()
        )
        if has_pres:
            p_clauses = ["chat_id = ?"]
            p_params: list[Any] = [chat_id]
            if chat_type:
                p_clauses.append("chat_type = ?")
                p_params.append(chat_type)
            if start_ms is not None:
                p_clauses.append("timestamp_ms >= ?")
                p_params.append(start_ms)
            if end_ms is not None:
                p_clauses.append("timestamp_ms <= ?")
                p_params.append(end_ms)
            p_where = " AND ".join(p_clauses)
            p_agg = pres_conn.execute(
                f"""
                SELECT
                    COUNT(*) AS cnt,
                    MIN(timestamp_ms) AS min_ts,
                    MAX(timestamp_ms) AS max_ts,
                    COALESCE(SUM(LENGTH(COALESCE(text_body, ''))), 0) AS total_chars
                FROM preserved_messages
                WHERE {p_where}
                """,
                p_params,
            ).fetchone()
            if p_agg and p_agg["cnt"]:
                message_count += int(p_agg["cnt"])
                if p_agg["min_ts"] is not None:
                    p_min = int(p_agg["min_ts"])
                    first_ts_ms = p_min if first_ts_ms is None else min(first_ts_ms, p_min)
                if p_agg["max_ts"] is not None:
                    p_max = int(p_agg["max_ts"])
                    last_ts_ms = p_max if last_ts_ms is None else max(last_ts_ms, p_max)
                total_chars += int(p_agg["total_chars"] or 0)

            p_media = pres_conn.execute(
                f"""
                SELECT DISTINCT archive_path, media_type
                FROM preserved_messages
                WHERE {p_where} AND archive_path IS NOT NULL AND archive_path != ''
                """,
                p_params,
            ).fetchall()
            for mr in p_media:
                ap = str(mr["archive_path"])
                mtype = str(mr["media_type"] or "")
                if mtype not in _NON_MEDIA_TYPES and ap not in seen_media_paths:
                    seen_media_paths[ap] = mtype

    media_count = 0
    media_bytes = 0
    video_count = 0
    video_bytes = 0
    for ap, mtype in seen_media_paths.items():
        resolved = resolve_export_media_path(ctx, ap)
        if resolved is None:
            continue
        try:
            sz = resolved.stat().st_size
        except OSError:
            continue
        media_count += 1
        media_bytes += sz
        if mtype == "video":
            video_count += 1
            video_bytes += sz

    estimated_md_words = max(0, (total_chars // 5) + (message_count * 4))
    return {
        "message_count": message_count,
        "media_count": media_count,
        "media_bytes": media_bytes,
        "video_count": video_count,
        "video_bytes": video_bytes,
        "first_ts_ms": first_ts_ms,
        "last_ts_ms": last_ts_ms,
        "estimated_md_words": estimated_md_words,
    }


def _attach_reactions_readonly(
    rows: list[dict[str, Any]],
    ctx: ViewerContext,
    wa_conn: sqlite3.Connection,
    arch_conn: sqlite3.Connection,
    chat_id: str,
) -> None:
    """Populate `reactions` on live rows without mutating archive caches."""
    if not rows:
        return
    if ctx.source_type == "android" and ctx.caps.has_reactions:
        msg_ids = [r["msg_id"] for r in rows]
        cached_map: dict[Any, Any] = {}
        for idx in range(0, len(msg_ids), 900):
            chunk = msg_ids[idx : idx + 900]
            placeholders = ",".join("?" * len(chunk))
            cached = arch_conn.execute(
                f"SELECT msg_id, reactions FROM reactions_cache "
                f"WHERE chat_id = ? AND msg_id IN ({placeholders})",
                [chat_id] + chunk,
            ).fetchall()
            for r in cached:
                cached_map[r["msg_id"]] = r["reactions"]
        missing = [mid for mid in msg_ids if mid not in cached_map]
        for idx in range(0, len(missing), 900):
            m_chunk = missing[idx : idx + 900]
            missing_ph = ",".join("?" * len(m_chunk))
            from_wa = wa_conn.execute(
                f"""
                SELECT ao.parent_message_row_id AS msg_id,
                       GROUP_CONCAT(r.reaction) AS reactions
                FROM message_add_on ao
                JOIN message_add_on_reaction r ON r.message_add_on_row_id = ao._id
                WHERE ao.parent_message_row_id IN ({missing_ph})
                GROUP BY ao.parent_message_row_id
                """,
                m_chunk,
            ).fetchall()
            for wr in from_wa:
                cached_map[wr["msg_id"]] = wr["reactions"]
        for row in rows:
            rx_val = cached_map.get(row["msg_id"])
            row["reactions"] = rx_val if rx_val else None
    elif ctx.source_type == "ios" and ctx.caps.has_ios_reactions:
        msg_ids = [r["msg_id"] for r in rows]
        ios_rx = _ios_reactions(wa_conn, chat_id, msg_ids)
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


def _hydrate_live_batch(
    rows: list[dict[str, Any]],
    ctx: ViewerContext,
    wa_conn: sqlite3.Connection,
    arch_conn: sqlite3.Connection,
    pres_conn: sqlite3.Connection | None,
    chat_id: str,
) -> None:
    """Hydrate a batch of raw Android/iOS message rows in place."""
    if not rows or ctx.source_type is None:
        return
    _format_service_rows(
        rows,
        ctx.source_type,
        wa_conn,
        ctx.caps.has_mcp,
        ctx.caps.has_lid_dn,
        ctx.caps.has_jid_server,
        ctx.caps.has_jid_raw_string,
    )
    _attach_reactions_readonly(rows, ctx, wa_conn, arch_conn, chat_id)
    for row in rows:
        row.pop("action_type", None)
        row.pop("participant_name", None)
        row.pop("group_event_type", None)
        row.pop("raw_msg_type", None)
        row.pop("member_jid", None)
        row.setdefault("is_starred", 0)
        row.setdefault("is_pinned", 0)
        row.setdefault("is_forwarded", 0)
        row.setdefault("is_frequently_forwarded", 0)
        row.setdefault("is_video_note", 0)
    _hydrate_mentions(rows, ctx.source_type, wa_conn, pres_conn)
    _hydrate_poll_rows(rows, ctx.source_type, wa_conn)
    _hydrate_quoted_rows(rows, ctx.source_type, wa_conn)
    _hydrate_link_preview_rows(rows, ctx.source_type)
    _hydrate_live_photos(rows, ctx.source_type, wa_conn)


def iter_chat_messages_batched(
    ctx: ViewerContext,
    chat_id: str,
    chat_type: str,
    start_ms: int | None,
    end_ms: int | None,
    batch_size: int = 1000,
) -> Iterator[list[dict[str, Any]]]:
    """Yield chronological (ASC) normalized message batches including preserved & calls.

    Must be called on the worker thread so `ctx.get_wa()`, `ctx.get_archive()`,
    `ctx.get_preserved()`, and `ctx.get_cache()` open thread-local SQLite connections.
    """
    wa_conn = ctx.get_wa()
    arch_conn = ctx.get_archive()
    pres_conn = ctx.get_preserved()
    cache_conn = ctx.get_cache()
    src_type = ctx.source_type or ""

    if wa_conn is None or src_type not in ("android", "ios"):
        pres_rows: list[dict[str, Any]] = []
        if pres_conn is not None:
            pres_rows = _query_preserved_messages(
                pres_conn, chat_id, chat_type, end_ms, start_ms, True, True, 1_000_000
            )
            _resolve_quoted_msg_ids(pres_rows, src_type, None, pres_conn)
        _, pres_calls = _fetch_chat_calls_for_window(
            src_type,
            None,
            arch_conn,
            pres_conn,
            ctx.wa_db_path,
            ctx.output_root,
            chat_id,
            chat_type,
            end_ms,
            start_ms,
            True,
            True,
            1_000_000,
            ctx.android_chat_row_ids_cache,
        )
        merged = _merge_chat_calls_with_messages(
            pres_rows, [], pres_calls, False, len(pres_rows) + len(pres_calls) + 100
        )
        _hydrate_transcriptions(merged, cache_conn, chat_id, chat_type)
        enrich_message_senders(ctx, merged)
        normalized = _normalize_message_rows(merged)
        for i in range(0, len(normalized), batch_size):
            yield normalized[i : i + batch_size]
        return

    if src_type == "android":
        chat_pred, chat_params = _resolve_android_chat_filter(
            wa_conn, chat_id, chat_type, ctx.android_chat_row_ids_cache
        )
        select_sql = ctx.queries.android_select
        extra = ctx.queries.android_filter
        ts_col = ctx.queries.android_ts
        phys_col = "m._id"
    else:
        chat_pred, chat_params = _ios_chat_filter(chat_id)
        select_sql = ctx.queries.ios_select
        extra = ctx.queries.ios_filter
        ts_col = "m.ZMESSAGEDATE"
        phys_col = "m.Z_PK"

    assert select_sql is not None
    upper_sql, upper_params = _build_time_filter_sql(src_type, ts_col, None, end_ms)

    cursor_raw_ts: int | float | None = None
    cursor_phys_id: int | None = None
    prev_window_ms: int | None = start_ms
    prev_after_inclusive = True

    while True:
        if cursor_raw_ts is not None and cursor_phys_id is not None:
            sql = (
                f"{select_sql} WHERE {chat_pred} AND ({ts_col}, {phys_col}) > (?, ?) "
                f"{upper_sql} {extra} ORDER BY {ts_col} ASC, {phys_col} ASC LIMIT ?"
            )
            params = chat_params + [cursor_raw_ts, cursor_phys_id] + upper_params + [batch_size]
        else:
            lower_sql, lower_params = _build_time_filter_sql(src_type, ts_col, start_ms, None)
            sql = (
                f"{select_sql} WHERE {chat_pred} {lower_sql} {upper_sql} {extra} "
                f"ORDER BY {ts_col} ASC, {phys_col} ASC LIMIT ?"
            )
            params = chat_params + lower_params + upper_params + [batch_size]

        raw_rows = wa_conn.execute(sql, params).fetchall()
        rows = [dict(r) for r in raw_rows]
        is_last = len(rows) < batch_size

        if rows:
            last_row = rows[-1]
            cursor_phys_id = int(last_row["msg_id"])
            last_ts_ms = int(last_row["timestamp_ms"])
            if src_type == "ios":
                raw_apple_row = wa_conn.execute(
                    "SELECT ZMESSAGEDATE FROM ZWAMESSAGE WHERE Z_PK = ?",
                    (cursor_phys_id,),
                ).fetchone()
                cursor_raw_ts = (
                    float(raw_apple_row[0])
                    if raw_apple_row and raw_apple_row[0] is not None
                    else (last_ts_ms / 1000.0) - _APPLE_EPOCH_OFFSET
                )
            else:
                cursor_raw_ts = last_ts_ms
            window_before_ms = end_ms if is_last else last_ts_ms
            before_inclusive = True
        else:
            window_before_ms = end_ms
            before_inclusive = True

        _hydrate_live_batch(rows, ctx, wa_conn, arch_conn, pres_conn, chat_id)

        if pres_conn is not None:
            pres_rows = _query_preserved_messages(
                pres_conn,
                chat_id,
                chat_type,
                window_before_ms,
                prev_window_ms,
                before_inclusive,
                prev_after_inclusive,
                1_000_000,
            )
            if pres_rows:
                _hydrate_mentions(pres_rows, src_type, wa_conn, pres_conn)
                rows = _merge_messages(rows, pres_rows, False, len(rows) + len(pres_rows) + 100)

        _resolve_quoted_msg_ids(rows, src_type, wa_conn, pres_conn)

        live_calls, pres_calls = _fetch_chat_calls_for_window(
            src_type,
            wa_conn,
            arch_conn,
            pres_conn,
            ctx.wa_db_path,
            ctx.output_root,
            chat_id,
            chat_type,
            window_before_ms,
            prev_window_ms,
            before_inclusive,
            prev_after_inclusive,
            1_000_000,
            ctx.android_chat_row_ids_cache,
        )
        if live_calls or pres_calls:
            rows = _merge_chat_calls_with_messages(
                rows,
                live_calls,
                pres_calls,
                False,
                len(rows) + len(live_calls) + len(pres_calls) + 100,
            )

        if rows:
            _hydrate_transcriptions(rows, cache_conn, chat_id, chat_type)
            enrich_message_senders(ctx, rows)
            yield _normalize_message_rows(rows)

        if is_last:
            break

        prev_window_ms = int(last_row["timestamp_ms"])
        prev_after_inclusive = False
