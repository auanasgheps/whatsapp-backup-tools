"""Voice message transcription, LLM cleanup, and per-chat preferences routes."""

from __future__ import annotations

import json
import sqlite3
import threading
from typing import Any
from urllib.parse import urlparse

from flask import Blueprint, Response, jsonify, request

from ..context import get_viewer_context
from ..db_cache import MASKED_SECRET_PLACEHOLDER, VALID_PREF_VALUES
from ..fts import rebuild_indexed_fts
from ..preserved import _query_preserved_media
from ..queries.sql_builder import _ios_chat_filter, _resolve_android_chat_filter
from ..transcriber import (
    TranscriptionError,
    cleanup_single_message,
    get_chat_vt_prefs,
    get_vt_config,
    resolve_audio_disk_path,
    run_chat_cleanup_batch,
    run_chat_transcription_batch,
    test_endpoint_connection,
    transcribe_single_message,
)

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
    return (pa.port or default_port) == (pb.port or default_port)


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


def _fetch_chat_voice_notes(ctx, chat_id: str, chat_type: str) -> list[dict[str, Any]]:
    """Fetch all voice note messages (is_voice_note == 1) from both live DB and preserved_messages.db."""
    items: list[dict[str, Any]] = []
    seen_ids: set[int] = set()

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
        for r in conn.execute(sql, chat_params).fetchall():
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

    pres = ctx.get_preserved()
    if pres is not None:
        try:
            pres_rows = _query_preserved_media(
                pres,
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


@bp.route("/api/transcribe/message", methods=["POST"])
def api_transcribe_message():
    ctx = get_viewer_context()
    data, err_resp = _parse_json_body()
    if err_resp is not None or data is None:
        return err_resp
    try:
        msg_id = int(data["msg_id"])
    except (KeyError, TypeError, ValueError):
        return jsonify({"error": "msg_id must be an integer"}), 400
    chat_id = str(data.get("chat_id") or "").strip()
    chat_type = str(data.get("chat_type") or "").strip()
    if not chat_id or not chat_type:
        return jsonify({"error": "chat_id and chat_type are required"}), 400
    overwrite = bool(data.get("overwrite", False))

    msg_info = _lookup_single_audio_msg(ctx, msg_id, chat_id, chat_type)
    if msg_info is None:
        return jsonify({"error": "Message not found"}), 404
    if msg_info["media_type"] != "audio":
        return jsonify({"error": "Message is not an audio/voice message"}), 400
    if not msg_info["archive_path"]:
        return jsonify({"error": "Audio file is not archived on disk"}), 400

    cache = ctx.get_cache()
    try:
        row = transcribe_single_message(
            ctx,
            cache,
            msg_id=msg_id,
            chat_id=chat_id,
            chat_type=chat_type,
            archive_path=msg_info["archive_path"],
            timestamp_ms=msg_info["timestamp_ms"],
            overwrite=overwrite,
        )
    except TranscriptionError as e:
        return jsonify({"error": str(e)}), 400

    return jsonify({"ok": True, "transcription": _format_vt_payload(row)})


@bp.route("/api/transcribe/cleanup", methods=["POST"])
def api_transcribe_cleanup():
    ctx = get_viewer_context()
    data, err_resp = _parse_json_body()
    if err_resp is not None or data is None:
        return err_resp
    try:
        msg_id = int(data["msg_id"])
    except (KeyError, TypeError, ValueError):
        return jsonify({"error": "msg_id must be an integer"}), 400
    chat_id = str(data.get("chat_id") or "").strip()
    chat_type = str(data.get("chat_type") or "").strip()
    if not chat_id or not chat_type:
        return jsonify({"error": "chat_id and chat_type are required"}), 400

    msg_info = _lookup_single_audio_msg(ctx, msg_id, chat_id, chat_type)
    ts_ms = msg_info["timestamp_ms"] if msg_info else 0

    cache = ctx.get_cache()
    try:
        row = cleanup_single_message(
            ctx,
            cache,
            msg_id=msg_id,
            chat_id=chat_id,
            chat_type=chat_type,
            timestamp_ms=ts_ms,
        )
    except TranscriptionError as e:
        return jsonify({"error": str(e)}), 400

    return jsonify({"ok": True, "transcription": _format_vt_payload(row)})


def _delete_transcriptions_where(
    ctx,
    where_sql: str,
    params: tuple[Any, ...],
    priority_chat: tuple[str, str] | None = None,
) -> int:
    """Delete matching voice_transcriptions rows and immediately rebuild FTS5 if needed."""
    needs_rebuild = False
    with ctx.cache_write_lock:
        cache = ctx.get_cache()
        indexed_row = cache.execute(
            f"SELECT 1 FROM voice_transcriptions WHERE {where_sql} AND fts_indexed = 1 LIMIT 1",
            params,
        ).fetchone()
        if indexed_row is not None:
            needs_rebuild = True
            cache.execute(
                "INSERT OR REPLACE INTO sync_meta (key, value) VALUES ('fts_needs_rebuild', '1')"
            )
        cur = cache.execute(
            f"DELETE FROM voice_transcriptions WHERE {where_sql}",
            params,
        )
        cache.commit()
        deleted = cur.rowcount
    if needs_rebuild:
        rebuild_indexed_fts(ctx, priority_chat)
    return deleted


@bp.route("/api/transcribe/message", methods=["DELETE"])
def api_transcribe_delete():
    ctx = get_viewer_context()
    data, err_resp = _parse_json_body()
    if err_resp is not None or data is None:
        return err_resp
    try:
        msg_id = int(data["msg_id"])
    except (KeyError, TypeError, ValueError):
        return jsonify({"error": "msg_id must be an integer"}), 400
    chat_id = str(data.get("chat_id") or "").strip()
    chat_type = str(data.get("chat_type") or "").strip()
    if not chat_id or not chat_type:
        return jsonify({"error": "chat_id and chat_type are required"}), 400

    with ctx.vt_lock:
        if (
            ctx.vt_state.get("running")
            and ctx.vt_state.get("chat_id") == chat_id
            and ctx.vt_state.get("chat_type") == chat_type
        ):
            return jsonify(
                {"error": "Cannot delete while a batch job is running for this chat"}
            ), 409

    _delete_transcriptions_where(
        ctx,
        "msg_id = ? AND chat_id = ? AND chat_type = ?",
        (msg_id, chat_id, chat_type),
        (chat_id, chat_type),
    )
    return jsonify({"ok": True})


@bp.route("/api/transcribe/chat", methods=["DELETE"])
def api_transcribe_chat_clear():
    ctx = get_viewer_context()
    data, err_resp = _parse_json_body()
    if err_resp is not None or data is None:
        return err_resp
    chat_id = str(data.get("chat_id") or "").strip()
    chat_type = str(data.get("chat_type") or "").strip()
    if not chat_id or not chat_type:
        return jsonify({"error": "chat_id and chat_type are required"}), 400

    with ctx.vt_lock:
        if (
            ctx.vt_state.get("running")
            and ctx.vt_state.get("chat_id") == chat_id
            and ctx.vt_state.get("chat_type") == chat_type
        ):
            return jsonify(
                {"error": "Cannot clear while a batch job is running for this chat"}
            ), 409

    deleted = _delete_transcriptions_where(
        ctx,
        "chat_id = ? AND chat_type = ?",
        (chat_id, chat_type),
        (chat_id, chat_type),
    )
    return jsonify({"ok": True, "deleted": deleted})


@bp.route("/api/transcribe/all", methods=["DELETE"])
def api_transcribe_clear_all():
    ctx = get_viewer_context()
    with ctx.vt_lock:
        if ctx.vt_state.get("running"):
            return jsonify(
                {"error": "Cannot clear all transcriptions while a batch job is running"}
            ), 409
    deleted = _delete_transcriptions_where(ctx, "1 = 1", (), None)
    return jsonify({"ok": True, "deleted": deleted})


@bp.route("/api/transcribe/chat", methods=["POST"])
def api_transcribe_chat():
    ctx = get_viewer_context()
    data, err_resp = _parse_json_body()
    if err_resp is not None or data is None:
        return err_resp
    chat_id = str(data.get("chat_id") or "").strip()
    chat_type = str(data.get("chat_type") or "").strip()
    overwrite = bool(data.get("overwrite", False))
    if not chat_id or not chat_type:
        return jsonify({"error": "chat_id and chat_type are required"}), 400

    with ctx.vt_lock:
        if ctx.vt_state["running"]:
            return jsonify({"error": "A transcription batch is already running"}), 409

    cache = ctx.get_cache()
    cfg = get_vt_config(cache)
    if not cfg["enabled"]:
        return jsonify({"error": "Voice transcription is disabled in Settings"}), 400
    if not cfg["stt_url"]:
        return jsonify({"error": "STT Server URL is not configured in Settings"}), 400

    all_items = _fetch_chat_voice_notes(ctx, chat_id, chat_type)
    done_ids = {
        int(r["msg_id"])
        for r in cache.execute(
            "SELECT msg_id FROM voice_transcriptions "
            "WHERE chat_id = ? AND chat_type = ? AND status = 'done'",
            (chat_id, chat_type),
        ).fetchall()
    }
    pending = [
        it
        for it in all_items
        if (overwrite or int(it["msg_id"]) not in done_ids)
        and resolve_audio_disk_path(ctx.output_root, it["archive_path"], ctx.allowed_media_roots)
        is not None
    ]

    with ctx.vt_lock:
        if ctx.vt_state["running"]:
            return jsonify({"error": "A transcription batch is already running"}), 409
        ctx.vt_state.update(
            {
                "running": True,
                "mode": "transcribe",
                "chat_id": chat_id,
                "chat_type": chat_type,
                "total": len(pending),
                "processed": 0,
                "completed": 0,
                "failed": 0,
                "skipped_missing": 0,
                "cancel_requested": False,
                "aborted_reason": None,
                "recent_results": [],
            }
        )

    if not pending:
        with ctx.vt_lock:
            ctx.vt_state["running"] = False
        return jsonify({"ok": True, "total": 0})

    threading.Thread(
        target=run_chat_transcription_batch,
        args=(ctx, chat_id, chat_type, pending, overwrite),
        daemon=True,
    ).start()
    return jsonify({"ok": True, "total": len(pending)})


@bp.route("/api/transcribe/chat/cleanup", methods=["POST"])
def api_transcribe_chat_cleanup():
    ctx = get_viewer_context()
    data, err_resp = _parse_json_body()
    if err_resp is not None or data is None:
        return err_resp
    chat_id = str(data.get("chat_id") or "").strip()
    chat_type = str(data.get("chat_type") or "").strip()
    if not chat_id or not chat_type:
        return jsonify({"error": "chat_id and chat_type are required"}), 400

    with ctx.vt_lock:
        if ctx.vt_state["running"]:
            return jsonify({"error": "A transcription batch is already running"}), 409

    cache = ctx.get_cache()
    cfg = get_vt_config(cache)
    if not cfg["cleanup_enabled"]:
        return jsonify({"error": "Transcript cleanup is disabled in Settings"}), 400
    if not cfg["llm_url"] or not cfg["llm_model"]:
        return jsonify({"error": "Cleanup LLM URL and model must be configured"}), 400

    all_items = _fetch_chat_voice_notes(ctx, chat_id, chat_type)
    ts_map = {int(it["msg_id"]): int(it["timestamp_ms"]) for it in all_items}
    uncleaned_rows = cache.execute(
        """
        SELECT msg_id FROM voice_transcriptions
        WHERE chat_id = ? AND chat_type = ?
          AND status = 'done'
          AND TRIM(raw_text) != ''
          AND (cleaned_text IS NULL OR TRIM(cleaned_text) = '')
        """,
        (chat_id, chat_type),
    ).fetchall()
    pending = [
        {"msg_id": int(r["msg_id"]), "timestamp_ms": ts_map.get(int(r["msg_id"]), 0)}
        for r in uncleaned_rows
    ]

    with ctx.vt_lock:
        if ctx.vt_state["running"]:
            return jsonify({"error": "A transcription batch is already running"}), 409
        ctx.vt_state.update(
            {
                "running": True,
                "mode": "cleanup",
                "chat_id": chat_id,
                "chat_type": chat_type,
                "total": len(pending),
                "processed": 0,
                "completed": 0,
                "failed": 0,
                "skipped_missing": 0,
                "cancel_requested": False,
                "aborted_reason": None,
                "recent_results": [],
            }
        )

    if not pending:
        with ctx.vt_lock:
            ctx.vt_state["running"] = False
        return jsonify({"ok": True, "total": 0})

    threading.Thread(
        target=run_chat_cleanup_batch,
        args=(ctx, chat_id, chat_type, pending),
        daemon=True,
    ).start()
    return jsonify({"ok": True, "total": len(pending)})


@bp.route("/api/transcribe/progress")
def api_transcribe_progress():
    ctx = get_viewer_context()
    with ctx.vt_lock:
        state = dict(ctx.vt_state)
        raw_recent = list(ctx.vt_state.get("recent_results") or [])
        ctx.vt_state["recent_results"] = []
    state["recent_results"] = [_format_vt_payload(r) for r in raw_recent if r]
    return jsonify(state)


@bp.route("/api/transcribe/cancel", methods=["POST"])
def api_transcribe_cancel():
    ctx = get_viewer_context()
    with ctx.vt_lock:
        if ctx.vt_state["running"]:
            ctx.vt_state["cancel_requested"] = True
    return jsonify({"ok": True})


@bp.route("/api/transcribe/test", methods=["POST"])
def api_transcribe_test():
    ctx = get_viewer_context()
    data, err_resp = _parse_json_body()
    if err_resp is not None or data is None:
        return err_resp
    kind = str(data.get("kind") or "stt").strip().lower()
    url = str(data.get("url") or "").strip()
    api_key = str(data.get("api_key") or "").strip()
    if api_key == MASKED_SECRET_PLACEHOLDER:
        pref_key = "vt_stt_api_key" if kind == "stt" else "vt_llm_api_key"
        url_pref_key = "vt_stt_url" if kind == "stt" else "vt_llm_url"
        cache = ctx.get_cache()
        saved_url_row = cache.execute(
            "SELECT value FROM user_preferences WHERE key = ?", (url_pref_key,)
        ).fetchone()
        saved_url = str(saved_url_row["value"] or "") if saved_url_row else ""
        if not _same_endpoint_origin(url, saved_url):
            return (
                jsonify(
                    {
                        "ok": False,
                        "error": "Please re-enter your API key when testing a different server URL",
                    }
                ),
                400,
            )
        row = cache.execute(
            "SELECT value FROM user_preferences WHERE key = ?", (pref_key,)
        ).fetchone()
        api_key = str(row["value"] or "") if row else ""
    model = str(data.get("model") or "").strip()
    result = test_endpoint_connection(kind, url, api_key, model)
    status_code = 200 if result.get("ok") else 400
    return jsonify(result), status_code


@bp.route("/api/transcribe/chat-prefs", methods=["GET"])
def api_transcribe_chat_prefs_get():
    ctx = get_viewer_context()
    chat_id = str(request.args.get("chat_id") or "").strip()
    chat_type = str(request.args.get("chat_type") or "").strip()
    if not chat_id or not chat_type:
        return jsonify({"error": "chat_id and chat_type are required"}), 400

    cache = ctx.get_cache()
    prefs = get_chat_vt_prefs(cache, chat_id, chat_type)
    all_items = _fetch_chat_voice_notes(ctx, chat_id, chat_type)

    vt_rows = cache.execute(
        "SELECT msg_id, status, raw_text, cleaned_text FROM voice_transcriptions "
        "WHERE chat_id = ? AND chat_type = ?",
        (chat_id, chat_type),
    ).fetchall()
    done_ids = {int(r["msg_id"]) for r in vt_rows if r["status"] == "done"}
    uncleaned_count = sum(
        1
        for r in vt_rows
        if r["status"] == "done"
        and (r["raw_text"] or "").strip()
        and not (r["cleaned_text"] or "").strip()
    )

    done_count = 0
    pending_count = 0
    missing_count = 0
    for it in all_items:
        mid = int(it["msg_id"])
        if mid in done_ids:
            done_count += 1
        elif (
            resolve_audio_disk_path(ctx.output_root, it["archive_path"], ctx.allowed_media_roots)
            is not None
        ):
            pending_count += 1
        else:
            missing_count += 1

    return jsonify(
        {
            "auto_cleanup": prefs["auto_cleanup"],
            "language": prefs["language"] or "",
            "prompt": prefs["prompt"] or "",
            "summary": {
                "total": len(all_items),
                "done": done_count,
                "pending": pending_count,
                "missing": missing_count,
                "uncleaned": uncleaned_count,
            },
        }
    )


@bp.route("/api/transcribe/chat-prefs", methods=["POST"])
def api_transcribe_chat_prefs_post():
    ctx = get_viewer_context()
    data, err_resp = _parse_json_body()
    if err_resp is not None or data is None:
        return err_resp
    chat_id = str(data.get("chat_id") or "").strip()
    chat_type = str(data.get("chat_type") or "").strip()
    if not chat_id or not chat_type:
        return jsonify({"error": "chat_id and chat_type are required"}), 400

    auto_cleanup = 1 if data.get("auto_cleanup") else 0
    language = (data.get("language") or "").strip() or None
    if language is not None and language not in VALID_PREF_VALUES["vt_language"]:
        return jsonify({"error": f"Invalid language: {language}"}), 400
    prompt = (data.get("prompt") or "").strip() or None

    with ctx.cache_write_lock:
        cache = ctx.get_cache()
        cache.execute(
            """
            INSERT INTO chat_transcription_prefs (chat_id, chat_type, auto_cleanup, language, prompt)
            VALUES (?, ?, ?, ?, ?)
            ON CONFLICT(chat_id, chat_type) DO UPDATE SET
                auto_cleanup = excluded.auto_cleanup,
                language = excluded.language,
                prompt = excluded.prompt
            """,
            (chat_id, chat_type, auto_cleanup, language, prompt),
        )
        cache.commit()
    return jsonify({"ok": True})
