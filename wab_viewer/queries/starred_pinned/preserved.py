"""Preserved-messages database starred and pinned SQL queries."""

from __future__ import annotations

import sqlite3
from pathlib import Path

from ._common import _is_unreadable_token


def _query_preserved_starred(
    pres_conn: sqlite3.Connection | None,
    target_chat_id: str | None,
    fetch_limit: int | None,
) -> list[dict]:
    """Query starred messages from preserved_messages.db."""
    if pres_conn is None:
        return []

    try:
        has_table = pres_conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='preserved_messages'"
        ).fetchone()
        if not has_table:
            return []

        cols = {r[1] for r in pres_conn.execute("PRAGMA table_info(preserved_messages)").fetchall()}
        if "is_starred" not in cols:
            return []

        where_clauses = ["is_starred = 1"]
        params: list = []
        if target_chat_id is not None:
            where_clauses.append("chat_id = ?")
            params.append(target_chat_id)

        where_sql = " AND ".join(where_clauses)
        limit_sql = f"LIMIT {int(fetch_limit)}" if fetch_limit is not None else ""
        sender_col = (
            "sender"
            if "sender" in cols
            else (
                "sender_name"
                if "sender_name" in cols
                else ("participant_name" if "participant_name" in cols else "NULL")
            )
        )
        chat_type_col = "chat_type" if "chat_type" in cols else "'contact'"
        msg_id_col = "msg_id" if "msg_id" in cols else "rowid"
        dur_col = "media_duration" if "media_duration" in cols else "0"
        name_col = "original_path" if "original_path" in cols else "NULL"
        lat_col = "latitude" if "latitude" in cols else "NULL"
        lng_col = "longitude" if "longitude" in cols else "NULL"
        place_col = "location_name" if "location_name" in cols else "''"
        sql = f"""
            SELECT
                rowid,
                {msg_id_col} AS msg_id,
                chat_id,
                {chat_type_col} AS chat_type,
                timestamp_ms,
                text_body,
                media_type,
                from_me,
                {dur_col} AS media_duration,
                {name_col} AS original_path,
                {lat_col} AS latitude,
                {lng_col} AS longitude,
                {place_col} AS place_name,
                {sender_col} AS sender_display
            FROM preserved_messages
            WHERE {where_sql}
            ORDER BY timestamp_ms DESC
            {limit_sql}
        """
        rows = pres_conn.execute(sql, params).fetchall()
    except sqlite3.OperationalError:
        return []

    results = []
    for r in rows:
        row_dict = dict(r)
        mt = row_dict["media_type"]
        if mt in ("image", "photo"):
            media_type = "photo"
        elif mt in ("video", "audio", "document", "link", "location", "poll"):
            media_type = mt
        else:
            media_type = None

        from_me = int(row_dict["from_me"])
        sender_name = "You" if from_me == 1 else (row_dict["sender_display"] or "Unknown")

        file_name = Path(row_dict["original_path"]).name if row_dict.get("original_path") else ""
        dur_sec = int(row_dict.get("media_duration") or 0)
        lat = row_dict.get("latitude")
        lng = row_dict.get("longitude")
        place = row_dict.get("place_name") or ""

        results.append(
            {
                "id": -int(row_dict["rowid"]),
                "chat_id": str(row_dict["chat_id"]),
                "chat_type": row_dict.get("chat_type") or "contact",
                "chat_name": f"Chat {row_dict['chat_id']}",
                "sender_name": sender_name,
                "timestamp": int(round(int(row_dict["timestamp_ms"]) / 1000)),
                "text": row_dict["text_body"] or "",
                "text_body": row_dict["text_body"] or "",
                "media_type": media_type,
                "duration": dur_sec,
                "file_name": file_name,
                "latitude": lat,
                "longitude": lng,
                "place_name": place,
            }
        )
    return results


def _query_preserved_pinned(
    pres_conn: sqlite3.Connection | None,
    chat_id: str,
) -> list[dict]:
    """Query active pinned messages from preserved_messages.db."""
    if pres_conn is None:
        return []

    try:
        has_table = pres_conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='preserved_messages'"
        ).fetchone()
        if not has_table:
            return []

        cols = {r[1] for r in pres_conn.execute("PRAGMA table_info(preserved_messages)").fetchall()}
        if "is_pinned" not in cols:
            return []

        dur_col = "media_duration" if "media_duration" in cols else "0"
        name_col = "original_path" if "original_path" in cols else "NULL"
        lat_col = "latitude" if "latitude" in cols else "NULL"
        lng_col = "longitude" if "longitude" in cols else "NULL"
        place_col = "location_name" if "location_name" in cols else "''"
        mt_col = "media_type" if "media_type" in cols else "NULL"
        sender_col = (
            "sender"
            if "sender" in cols
            else (
                "sender_name"
                if "sender_name" in cols
                else ("participant_name" if "participant_name" in cols else "NULL")
            )
        )

        rows = pres_conn.execute(
            f"""
            SELECT
                rowid,
                msg_id,
                chat_id,
                timestamp_ms,
                text_body,
                from_me,
                {sender_col} AS sender_display,
                pin_expiry_ts,
                {mt_col} AS media_type,
                {dur_col} AS media_duration,
                {name_col} AS original_path,
                {lat_col} AS latitude,
                {lng_col} AS longitude,
                {place_col} AS place_name
            FROM preserved_messages
            WHERE chat_id = ?
              AND is_pinned = 1
            ORDER BY timestamp_ms DESC
            LIMIT 3
        """,
            (chat_id,),
        ).fetchall()
    except sqlite3.OperationalError:
        return []

    pins = []
    for r in rows:
        row_dict = dict(r)
        mt = (row_dict.get("media_type") or "").lower()
        if mt in ("image", "photo"):
            media_type = "photo"
        elif mt in (
            "video",
            "audio",
            "document",
            "link",
            "location",
            "live_location",
            "poll",
            "vcard",
            "sticker",
            "gif",
            "deleted",
        ):
            media_type = mt
        else:
            media_type = None

        text = row_dict["text_body"] or ""
        if _is_unreadable_token(text):
            text = ""

        from_me = int(row_dict["from_me"])
        sender_name = "You" if from_me == 1 else (row_dict["sender_display"] or "Unknown")
        if _is_unreadable_token(sender_name):
            sender_name = "Unknown"
        file_name = Path(row_dict["original_path"]).name if row_dict.get("original_path") else ""
        dur_sec = int(row_dict.get("media_duration") or 0)
        lat = row_dict.get("latitude")
        lng = row_dict.get("longitude")
        place = row_dict.get("place_name") or ""

        fallback_text = text or ("Pinned message" if not media_type else "")

        pins.append(
            {
                "id": -int(row_dict["rowid"]),
                "sender_name": sender_name,
                "text": fallback_text,
                "text_body": fallback_text,
                "media_type": media_type,
                "duration": dur_sec,
                "file_name": file_name,
                "latitude": lat,
                "longitude": lng,
                "place_name": place,
                "is_pinned": True,
                "timestamp": int(round(int(row_dict["timestamp_ms"]) / 1000)),
            }
        )
    return pins
