"""Shared contacts lookup, call-bubble builder, and timeline merge helpers."""

from __future__ import annotations

import sqlite3

from shared.db import resolve_number_change_family_donors

from ...db_cache import load_android_number_change_map


def _get_contacts_lookup(
    arch_conn: sqlite3.Connection | None,
    wa_conn: sqlite3.Connection | None,
) -> dict[str, str]:
    """Load contacts mapping once into an in-memory dictionary to eliminate N+1 queries.

    When an Android wa_conn is provided, propagates display names across
    message_system_number_change chains so historical calls resolve to the contact.
    """
    if arch_conn is None:
        return {}
    try:
        rows = arch_conn.execute("SELECT number, display_name, folder FROM contacts").fetchall()
        lookup: dict[str, str] = {}
        for r in rows:
            num = r[0]
            if num:
                name = r[1] or (r[2].split(" (")[0] if r[2] else "")
                lookup[str(num)] = name
        if wa_conn is not None and lookup:
            number_change_map = load_android_number_change_map(wa_conn)
            for m, donor_num in resolve_number_change_family_donors(
                number_change_map, lookup
            ).items():
                lookup[m] = lookup[donor_num]
        return lookup
    except (sqlite3.OperationalError, Exception):
        return {}


def _build_chat_call_bubble(
    call_id: str,
    source: str,
    timestamp_ms: int,
    from_me: bool,
    is_video: bool,
    call_type: str,
    outcome: str,
    duration_sec: int,
    participants: int,
    is_group: bool,
    sender_name: str | None,
    is_preserved: bool,
    preservation_reason: str | None,
    preserved_at: str | int | None,
    source_platform: str | None,
) -> dict:
    """Build a message-compatible call bubble payload for chat timelines."""
    return {
        "msg_id": f"call:{call_id}",
        "sort_id": 0,
        "stanza_id": None,
        "timestamp_ms": int(timestamp_ms),
        "sender": sender_name,
        "from_me": 1 if from_me else 0,
        "archive_path": None,
        "media_type": "call",
        "media_name": None,
        "text_body": None,
        "quoted_text": None,
        "quoted_sender": None,
        "quoted_ts": None,
        "quoted_msg_id": None,
        "quoted_has_thumb": 0,
        "reactions": None,
        "is_edited": 0,
        "edited_ts": None,
        "is_view_once": 0,
        "link_title": None,
        "link_desc": None,
        "link_url": None,
        "link_preview_type": 0,
        "has_thumbnail": 0,
        "is_starred": 0,
        "is_pinned": 0,
        "is_forwarded": 0,
        "is_frequently_forwarded": 0,
        "is_preserved": 1 if is_preserved else 0,
        "preservation_reason": preservation_reason,
        "preserved_at": preserved_at,
        "source_platform": source_platform,
        "call": {
            "id": str(call_id),
            "source": source,
            "video": bool(is_video),
            "from_me": bool(from_me),
            "call_type": call_type,
            "outcome": outcome,
            "duration_sec": max(0, int(duration_sec)),
            "participants": max(0, int(participants)),
            "is_group": bool(is_group),
            "sender_name": sender_name,
        },
    }


def _merge_chat_calls_with_messages(
    msg_rows: list[dict],
    live_calls: list[dict],
    pres_calls: list[dict],
    descending: bool,
    limit: int,
) -> list[dict]:
    """Deduplicate preserved vs live calls and merge sorted items up to limit."""
    deduped_calls = list(live_calls)
    live_ids = {c["call"]["id"] for c in live_calls}
    for pc in pres_calls:
        if pc["call"]["id"] in live_ids:
            continue
        pc_ts = pc["timestamp_ms"]
        pc_fm = pc["from_me"]
        pc_vid = pc["call"]["video"]
        is_dup = any(
            lc["from_me"] == pc_fm
            and lc["call"]["video"] == pc_vid
            and abs(lc["timestamp_ms"] - pc_ts) <= 2000
            for lc in live_calls
        )
        if not is_dup:
            deduped_calls.append(pc)

    if not deduped_calls:
        return msg_rows[:limit]

    combined = list(msg_rows) + deduped_calls
    combined.sort(
        key=lambda r: (
            int(r.get("timestamp_ms") or 0),
            int(r["sort_id"])
            if isinstance(r.get("sort_id"), int)
            else (int(r["msg_id"]) if isinstance(r.get("msg_id"), int) else 0),
            str(r.get("msg_id") or ""),
        ),
        reverse=descending,
    )
    return combined[:limit]


def _preserve_target_in_slice(
    sliced: list[dict],
    candidates: list[dict],
    target_key: int | str | None,
) -> list[dict]:
    """Ensure a jumped-to target item is not displaced past limit by co-located calls."""
    if target_key is None or not sliced:
        return sliced
    t_str = str(target_key)
    if any(str(r.get("msg_id")) == t_str for r in sliced):
        return sliced
    for item in candidates:
        if str(item.get("msg_id")) == t_str:
            return sliced[:-1] + [item]
    return sliced
