"""Shared Blueprint and request/lookup helpers for transcription routes."""

from __future__ import annotations

import json
from typing import Any
from urllib.parse import urlparse

from flask import Blueprint, Response, jsonify, request

from ...fts import delete_transcription_fts_entry, resolve_old_transcription_fts_text
from ...queries.sql_builder import _ios_chat_filter, _resolve_android_chat_filter
from ...transcriber import is_summarizable_transcript
from ...transcription_scheduler import fetch_chat_voice_notes_with_conn

bp = Blueprint("transcription", __name__)


def _parse_json_body() -> tuple[dict[str, Any] | None, tuple[Response, int] | None]:
    """Parse a strict JSON dict body, rejecting non-JSON requests."""
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        return None, (jsonify({"error": "JSON request body required"}), 400)
    return data, None


def _same_endpoint_origin(url_a: str, url_b: str) -> bool:
    """Return True if two http/https URLs share the same scheme, host, and port."""
    pa = urlparse((url_a or "").strip())
    pb = urlparse((url_b or "").strip())
    if not pa.scheme or not pb.scheme or pa.scheme.lower() != pb.scheme.lower():
        return False
    ha = (pa.hostname or "").lower()
    hb = (pb.hostname or "").lower()
    if not ha or ha != hb:
        return False
    default_port = 443 if pa.scheme.lower() == "https" else 80
    try:
        port_a = pa.port
        port_b = pb.port
    except ValueError:
        return False
    return (port_a or default_port) == (port_b or default_port)


def _fetch_chat_voice_notes(ctx, chat_id: str, chat_type: str) -> list[dict[str, Any]]:
    """Fetch all voice note messages (is_voice_note == 1) from both live DB and preserved_messages.db."""
    return fetch_chat_voice_notes_with_conn(
        ctx,
        ctx.get_wa(),
        ctx.get_preserved(),
        chat_id,
        chat_type,
        use_chat_row_cache=True,
    )


def _collect_uncleaned_chat_items(ctx, cache, chat_id: str, chat_type: str) -> list[dict[str, Any]]:
    """Return pending Stage 2 AI summary items [{msg_id, timestamp_ms}] for a chat."""
    all_items = _fetch_chat_voice_notes(ctx, chat_id, chat_type)
    ts_map = {int(it["msg_id"]): int(it["timestamp_ms"]) for it in all_items}
    uncleaned_rows = cache.execute(
        """
        SELECT msg_id, raw_text FROM voice_transcriptions
        WHERE chat_id = ? AND chat_type = ?
          AND status = 'done'
          AND TRIM(raw_text) != ''
          AND (cleaned_text IS NULL OR TRIM(cleaned_text) = '')
        """,
        (chat_id, chat_type),
    ).fetchall()
    return [
        {"msg_id": int(r["msg_id"]), "timestamp_ms": ts_map.get(int(r["msg_id"]), 0)}
        for r in uncleaned_rows
        if is_summarizable_transcript(r["raw_text"] or "")
    ]


def _format_vt_payload(row: dict[str, Any]) -> dict[str, Any]:
    """Convert a voice_transcriptions DB dict into the frontend JSON payload."""
    raw_words: list = []
    clean_words: list = []
    if row.get("raw_words_json"):
        try:
            raw_words = json.loads(row["raw_words_json"])
        except json.JSONDecodeError:
            raw_words = []
    if row.get("clean_words_json"):
        try:
            clean_words = json.loads(row["clean_words_json"])
        except json.JSONDecodeError:
            clean_words = []
    return {
        "msg_id": row["msg_id"],
        "chat_id": row["chat_id"],
        "chat_type": row["chat_type"],
        "raw_text": row.get("raw_text") or "",
        "cleaned_text": row.get("cleaned_text"),
        "raw_words": raw_words,
        "clean_words": clean_words,
        "timing_kind": row.get("timing_kind") or "none",
        "language": row.get("language"),
        "stt_model": row.get("stt_model"),
        "cleanup_model": row.get("cleanup_model"),
        "status": row.get("status") or "done",
        "error_msg": row.get("error_msg"),
    }


def _lookup_single_audio_msg(
    ctx, msg_id: int, chat_id: str, chat_type: str
) -> dict[str, Any] | None:
    """Look up a single audio message (live or preserved) scoped to (chat_id, chat_type)."""
    if msg_id < 0:
        pres = ctx.get_preserved()
        if pres is None:
            return None
        row = pres.execute(
            "SELECT rowid, chat_id, chat_type, timestamp_ms, media_type, archive_path "
            "FROM preserved_messages WHERE rowid = ? AND chat_id = ? AND chat_type = ?",
            (abs(msg_id), chat_id, chat_type),
        ).fetchone()
        if row is None:
            return None
        return {
            "msg_id": -int(row["rowid"]),
            "chat_id": str(row["chat_id"]),
            "chat_type": str(row["chat_type"]),
            "timestamp_ms": int(row["timestamp_ms"] or 0),
            "media_type": row["media_type"],
            "archive_path": row["archive_path"] or "",
        }

    conn = ctx.get_wa()
    if conn is None or ctx.source_type is None:
        return None
    select = ctx.queries.android_select if ctx.source_type == "android" else ctx.queries.ios_select
    extra = ctx.queries.android_filter if ctx.source_type == "android" else ctx.queries.ios_filter
    id_col = "m._id" if ctx.source_type == "android" else "m.Z_PK"
    if ctx.source_type == "android":
        chat_pred, chat_params = _resolve_android_chat_filter(
            conn, chat_id, chat_type, ctx.android_chat_row_ids_cache
        )
    else:
        chat_pred, chat_params = _ios_chat_filter(chat_id)
    row = conn.execute(
        f"{select} WHERE {id_col} = ? AND {chat_pred} {extra} LIMIT 1",
        (msg_id, *chat_params),
    ).fetchone()
    if row is None:
        return None
    d = dict(row)
    return {
        "msg_id": int(d["msg_id"]),
        "chat_id": chat_id,
        "chat_type": chat_type,
        "timestamp_ms": int(d.get("timestamp_ms") or 0),
        "media_type": d.get("media_type"),
        "archive_path": d.get("archive_path") or "",
    }


def _delete_transcriptions_where(
    ctx,
    where_sql: str,
    params: tuple[Any, ...],
) -> int:
    """Delete matching voice_transcriptions rows and purge their FTS5 entries directly."""
    with ctx.cache_write_lock:
        cache = ctx.get_cache()
        indexed_rows = cache.execute(
            f"SELECT msg_id, fts_text, raw_text, cleaned_text "
            f"FROM voice_transcriptions WHERE {where_sql} AND fts_indexed = 1",
            params,
        ).fetchall()
        for r in indexed_rows:
            delete_transcription_fts_entry(
                cache, int(r["msg_id"]), resolve_old_transcription_fts_text(r)
            )
        cur = cache.execute(
            f"DELETE FROM voice_transcriptions WHERE {where_sql}",
            params,
        )
        cache.commit()
        return cur.rowcount
