"""Shared cached WhatsApp Business state lookups for chat list and chat info."""

from __future__ import annotations

import contextlib
import json
import sqlite3
from typing import Any

# (latest_ts, latest_msg_id, is_business, best_non1_name, name_ts, name_msg_id)
AndroidBizRecord = tuple[int, int, bool, str | None, int, int]


def _get_fingerprint(ctx: Any) -> str | None:
    """Return the current ViewerContext source fingerprint if supported."""
    fn = getattr(ctx, "get_source_fingerprint", None)
    if callable(fn):
        return fn()
    return None


def _get_cached(ctx: Any, attr: str, fingerprint: str | None) -> Any:
    """Read a fingerprint-keyed business cache attribute under cache_dict_lock."""
    if fingerprint is None or not hasattr(ctx, attr):
        return None
    lock = getattr(ctx, "cache_dict_lock", None)
    with lock if lock is not None else contextlib.nullcontext():
        cached = getattr(ctx, attr, None)
        if cached is not None and cached[0] == fingerprint:
            return cached[1]
    return None


def _set_cached(ctx: Any, attr: str, fingerprint: str | None, value: Any) -> None:
    """Store a fingerprint-keyed business cache attribute under cache_dict_lock."""
    if fingerprint is None or not hasattr(ctx, attr):
        return
    lock = getattr(ctx, "cache_dict_lock", None)
    with lock if lock is not None else contextlib.nullcontext():
        setattr(ctx, attr, (fingerprint, value))


def get_android_business_state_map(
    conn: sqlite3.Connection, ctx: Any
) -> dict[int, AndroidBizRecord]:
    """Load and cache per-chat_row_id business state from ``message_system_business_state``."""
    if not ctx.caps.has_msg_sys_biz_state:
        return {}
    fp = _get_fingerprint(ctx)
    cached = _get_cached(ctx, "android_business_cache", fp)
    if cached is not None:
        return cached

    try:
        rows = conn.execute(
            """
            SELECT m.chat_row_id, b.privacy_message_type, b.business_name, m.timestamp, m._id
            FROM message_system_business_state b
            CROSS JOIN message m ON m._id = b.message_row_id
            WHERE m.message_type = 7
            ORDER BY m.timestamp DESC, m._id DESC
            """
        ).fetchall()
    except sqlite3.OperationalError:
        return {}

    state_map: dict[int, AndroidBizRecord] = {}
    for row in rows:
        cid = row[0]
        if cid is None:
            continue
        cid_int = int(cid)
        ptype = row[1]
        ts_int = int(row[3] or 0)
        mid_int = int(row[4] or 0)
        is_biz = ptype is not None and int(ptype) != 1
        bname = (str(row[2]).strip() or None) if (is_biz and row[2]) else None
        existing = state_map.get(cid_int)
        if existing is None:
            state_map[cid_int] = (ts_int, mid_int, is_biz, bname, ts_int, mid_int)
        elif existing[3] is None and bname is not None:
            state_map[cid_int] = (existing[0], existing[1], existing[2], bname, ts_int, mid_int)

    _set_cached(ctx, "android_business_cache", fp, state_map)
    return state_map


def get_android_business_chats(conn: sqlite3.Connection, ctx: Any) -> dict[int, str | None]:
    """Return ``chat_row_id -> business_name`` for active Android business chats."""
    state_map = get_android_business_state_map(conn, ctx)
    return {cid: rec[3] for cid, rec in state_map.items() if rec[2]}


def resolve_android_business_for_chats(
    conn: sqlite3.Connection, ctx: Any, chat_row_ids: list[int]
) -> tuple[bool, str | None]:
    """Resolve ``(is_business, business_name)`` across one or more ``chat_row_id`` values."""
    if not chat_row_ids or not ctx.caps.has_msg_sys_biz_state:
        return False, None
    state_map = get_android_business_state_map(conn, ctx)
    matches = [state_map[cid] for cid in chat_row_ids if cid in state_map]
    if not matches:
        return False, None
    latest = max(matches, key=lambda rec: (rec[0], rec[1]))
    if not latest[2]:
        return False, None
    named = [rec for rec in matches if rec[3] is not None]
    best_name = max(named, key=lambda rec: (rec[4], rec[5]))[3] if named else None
    return True, best_name


def get_ios_business_chats(conn: sqlite3.Connection, ctx: Any) -> dict[str, str | None]:
    """Load and cache ``ZCHATSESSION Z_PK -> business_name`` from iOS business system events."""
    if not ctx.caps.has_ios_group_event:
        return {}
    fp = _get_fingerprint(ctx)
    cached = _get_cached(ctx, "ios_business_cache", fp)
    if cached is not None:
        return cached

    try:
        rows = conn.execute(
            """
            SELECT ZCHATSESSION, ZTEXT
            FROM ZWAMESSAGE
            WHERE ZMESSAGETYPE IN (6, 10)
              AND ZGROUPEVENTTYPE IN (38, 61, 69)
            ORDER BY ZMESSAGEDATE DESC
            """
        ).fetchall()
    except sqlite3.OperationalError:
        return {}

    biz_map: dict[str, str | None] = {}
    for row in rows:
        cid = row[0]
        if cid is None:
            continue
        cid_str = str(cid)
        bname: str | None = None
        raw_txt = (row[1] or "").strip()
        if raw_txt.startswith("{"):
            try:
                bdata = json.loads(raw_txt)
                raw_bname = bdata.get("verified_biz_name") or bdata.get("business_name")
                if raw_bname:
                    bname = str(raw_bname).strip() or None
            except (json.JSONDecodeError, AttributeError):
                pass
        if cid_str not in biz_map:
            biz_map[cid_str] = bname
        elif not biz_map[cid_str] and bname:
            biz_map[cid_str] = bname

    _set_cached(ctx, "ios_business_cache", fp, biz_map)
    return biz_map
