"""Schedule window evaluation, worker DB connections, and chat voice-note queries."""

from __future__ import annotations

import sqlite3
from datetime import datetime
from typing import TYPE_CHECKING, Any

from ..preserved import _query_preserved_media
from ..queries.sql_builder import _ios_chat_filter, _resolve_android_chat_filter

if TYPE_CHECKING:
    from ..context import ViewerContext

_DEFAULT_SCHEDULE_START = "02:00"
_DEFAULT_SCHEDULE_END = "06:00"
_DEFAULT_SCHEDULE_DAYS = (0, 1, 2, 3, 4, 5, 6)


def parse_hhmm(raw: str, fallback: str) -> tuple[int, int]:
    """Parse an 'HH:MM' 24-hour time string into (hour, minute), falling back safely."""
    for candidate in (raw, fallback):
        parts = (candidate or "").strip().split(":")
        if len(parts) == 2 and all(p.isdigit() for p in parts):
            hh, mm = int(parts[0]), int(parts[1])
            if 0 <= hh <= 23 and 0 <= mm <= 59:
                return hh, mm
    return 2, 0


def parse_schedule_days(raw: str | None) -> list[int]:
    """Parse comma-separated weekday indices (0=Mon..6=Sun). Empty/None defaults to all days."""
    if raw is None or not str(raw).strip():
        return list(_DEFAULT_SCHEDULE_DAYS)
    days: list[int] = []
    for part in str(raw).split(","):
        p = part.strip()
        if p.isdigit() and 0 <= int(p) <= 6:
            d = int(p)
            if d not in days:
                days.append(d)
    days.sort()
    return days


def is_within_schedule_window(cfg: dict[str, Any], now: datetime | None = None) -> bool:
    """Return True if ``now`` (local server time) falls inside the configured schedule window."""
    dt = now if now is not None else datetime.now()
    days = cfg.get("schedule_days")
    if days is None:
        days = list(_DEFAULT_SCHEDULE_DAYS)
    if not days:
        return False

    start_h, start_m = parse_hhmm(str(cfg.get("schedule_start") or ""), _DEFAULT_SCHEDULE_START)
    end_h, end_m = parse_hhmm(str(cfg.get("schedule_end") or ""), _DEFAULT_SCHEDULE_END)
    start_min = start_h * 60 + start_m
    end_min = end_h * 60 + end_m
    now_min = dt.hour * 60 + dt.minute
    today = dt.weekday()

    if start_min == end_min:
        return today in days
    if start_min < end_min:
        return today in days and start_min <= now_min < end_min
    # Overnight wrap-around window (e.g. 22:00 -> 06:00)
    yesterday = (today - 1) % 7
    return (today in days and now_min >= start_min) or (yesterday in days and now_min < end_min)


def open_worker_cache_conn(ctx: ViewerContext) -> sqlite3.Connection:
    """Open an independent thread-local SQLite connection to .wa_viewer.db."""
    conn = sqlite3.connect(str(ctx.cache_db_path))
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA busy_timeout = 5000")
    conn.execute("PRAGMA synchronous = NORMAL")
    return conn


def _open_fresh_wa_conn(ctx: ViewerContext) -> sqlite3.Connection | None:
    """Open a fresh short-lived connection to the WhatsApp source DB for background workers."""
    if ctx.source_type is None or ctx.wa_db_path is None:
        return None
    from ..db_cache import _ensure_jid_map_resolved

    conn = sqlite3.connect(ctx.wa_db_path)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA busy_timeout = 5000")
    conn.execute("PRAGMA cache_size = -16000")
    conn.execute("PRAGMA temp_store = MEMORY")
    conn.execute("ATTACH DATABASE ? AS arch", (str(ctx.archive_db_path),))
    if ctx.source_type == "android":
        _ensure_jid_map_resolved(conn, None)
    elif ctx.source_type == "ios":
        ctx._init_ios_connection(conn)
    return conn


def _open_fresh_preserved_conn(ctx: ViewerContext) -> sqlite3.Connection | None:
    """Open a fresh short-lived connection to preserved_messages.db if present."""
    if ctx.preserved_db_path is None or not ctx.preserved_db_path.is_file():
        return None
    conn = sqlite3.connect(str(ctx.preserved_db_path))
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA busy_timeout = 5000")
    return conn


def fetch_chat_voice_notes_with_conn(
    ctx: ViewerContext,
    wa_conn: sqlite3.Connection | None,
    pres_conn: sqlite3.Connection | None,
    chat_id: str,
    chat_type: str,
    *,
    use_chat_row_cache: bool = True,
) -> list[dict[str, Any]]:
    """Fetch all voice note messages (is_voice_note == 1) from live DB and preserved_messages.db."""
    items: list[dict[str, Any]] = []
    seen_ids: set[int] = set()

    if wa_conn is not None and ctx.source_type is not None:
        select = (
            ctx.queries.android_select if ctx.source_type == "android" else ctx.queries.ios_select
        )
        extra = (
            ctx.queries.android_filter if ctx.source_type == "android" else ctx.queries.ios_filter
        )
        if ctx.source_type == "android":
            row_cache = ctx.android_chat_row_ids_cache if use_chat_row_cache else {}
            chat_pred, chat_params = _resolve_android_chat_filter(
                wa_conn, chat_id, chat_type, row_cache
            )
            type_filter = "m.message_type IN (2, 82)"
        else:
            chat_pred, chat_params = _ios_chat_filter(chat_id)
            type_filter = "m.ZMESSAGETYPE IN (3, 53)"

        sql = (
            f"SELECT msg_id, archive_path, timestamp_ms, is_voice_note, media_type "
            f"FROM ({select} WHERE {chat_pred} AND {type_filter} {extra}) "
            f"WHERE media_type = 'audio' AND is_voice_note = 1 "
            f"ORDER BY timestamp_ms ASC, msg_id ASC"
        )
        for r in wa_conn.execute(sql, chat_params).fetchall():
            mid = int(r["msg_id"])
            if mid not in seen_ids:
                seen_ids.add(mid)
                items.append(
                    {
                        "msg_id": mid,
                        "archive_path": r["archive_path"] or "",
                        "timestamp_ms": int(r["timestamp_ms"] or 0),
                    }
                )

    if pres_conn is not None:
        try:
            pres_rows = _query_preserved_media(
                pres_conn,
                chat_id=chat_id,
                chat_type=chat_type,
                media_types={"audio"},
                include_voice=True,
                include_audio=False,
                archived_only=False,
                before_ts=None,
                before_id=None,
                limit=100000,
            )
            for pr in pres_rows:
                mid = int(pr["msg_id"])
                if mid not in seen_ids and pr.get("is_voice_note"):
                    seen_ids.add(mid)
                    items.append(
                        {
                            "msg_id": mid,
                            "archive_path": pr.get("archive_path") or "",
                            "timestamp_ms": int(pr.get("timestamp_ms") or 0),
                        }
                    )
        except sqlite3.Error:
            pass

    return items


def resolve_chat_display_name(
    ctx: ViewerContext,
    chat_id: str,
    chat_type: str,
) -> str:
    """Resolve a human-readable display name for a chat from .wa_media_archiver.db."""
    try:
        with ctx.archive_lock:
            arch = sqlite3.connect(str(ctx.archive_db_path))
            arch.row_factory = sqlite3.Row
            arch.execute("PRAGMA busy_timeout = 5000")
            try:
                if chat_type == "group":
                    row = arch.execute(
                        "SELECT subject, folder FROM groups WHERE chat_row_id = ? LIMIT 1",
                        (chat_id,),
                    ).fetchone()
                    if row:
                        name = (row["subject"] or row["folder"] or "").strip()
                        if name:
                            return name
                else:
                    clean = "".join(ch for ch in chat_id if ch.isdigit())
                    row = arch.execute(
                        "SELECT display_name, folder FROM contacts "
                        "WHERE number = ? OR number = ? LIMIT 1",
                        (chat_id, clean),
                    ).fetchone()
                    if row:
                        name = (row["display_name"] or row["folder"] or "").strip()
                        if name:
                            return name
            finally:
                arch.close()
    except sqlite3.Error:
        pass
    return chat_id
