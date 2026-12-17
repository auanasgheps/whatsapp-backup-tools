"""Voice message transcription, LLM cleanup, and per-chat preferences routes."""

from __future__ import annotations

import json
import queue
import shutil
import threading
from typing import Any
from urllib.parse import urlparse

from flask import Blueprint, Response, jsonify, request, stream_with_context

from ..context import get_viewer_context
from ..db_cache import MASKED_SECRET_PLACEHOLDER, VALID_PREF_VALUES
from ..fts import delete_transcription_fts_entry, resolve_old_transcription_fts_text
from ..queries.sql_builder import _ios_chat_filter, _resolve_android_chat_filter
from ..transcriber import (
    TranscriptionError,
    cleanup_single_message,
    get_chat_vt_prefs,
    get_vt_config,
    parse_replacement_rules,
    resolve_audio_disk_path,
    run_chat_cleanup_batch,
    run_chat_transcription_batch,
    test_endpoint_connection,
    transcribe_single_message,
)
from ..transcription_scheduler import (
    claim_vt_sweep,
    clear_finished_tasks,
    collect_pending_archived_for_chat,
    fetch_chat_voice_notes_with_conn,
    get_task,
    is_within_schedule_window,
    list_active_failed_chat_targets,
    list_tasks,
    open_worker_cache_conn,
    release_vt_sweep,
    reserve_vt_sweep,
    resolve_chat_display_name,
    run_auto_transcribe_sweep,
    start_vt_batch_state,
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
    try:
        port_a = pa.port
        port_b = pb.port
    except ValueError:
        return False
    return (port_a or default_port) == (port_b or default_port)


def _collect_uncleaned_chat_items(ctx, cache, chat_id: str, chat_type: str) -> list[dict[str, Any]]:
    """Return pending Stage 2 cleanup items [{msg_id, timestamp_ms}] for a chat."""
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
    return [
        {"msg_id": int(r["msg_id"]), "timestamp_ms": ts_map.get(int(r["msg_id"]), 0)}
        for r in uncleaned_rows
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
    requested_stream = bool(data.get("stream", False))

    msg_info = _lookup_single_audio_msg(ctx, msg_id, chat_id, chat_type)
    if msg_info is None:
        return jsonify({"error": "Message not found"}), 404
    if msg_info["media_type"] != "audio":
        return jsonify({"error": "Message is not an audio/voice message"}), 400
    if not msg_info["archive_path"]:
        return jsonify({"error": "Audio file is not archived on disk"}), 400

    cache = ctx.get_cache()
    cfg = get_vt_config(cache)
    stream = requested_stream and bool(cfg["stream_enabled"])
    if not stream:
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

    if not cfg["enabled"]:
        return jsonify({"error": "Voice transcription is disabled in Settings"}), 400
    if not cfg["stt_url"]:
        return jsonify({"error": "STT Server URL is not configured in Settings"}), 400
    if (
        resolve_audio_disk_path(ctx.output_root, msg_info["archive_path"], ctx.allowed_media_roots)
        is None
    ):
        return jsonify({"error": "Audio file is missing on disk"}), 400

    event_q: queue.Queue[tuple[str, Any]] = queue.Queue()

    def _stream_worker() -> None:
        worker_cache = open_worker_cache_conn(ctx)
        try:
            row = transcribe_single_message(
                ctx,
                worker_cache,
                msg_id=msg_id,
                chat_id=chat_id,
                chat_type=chat_type,
                archive_path=msg_info["archive_path"],
                timestamp_ms=msg_info["timestamp_ms"],
                overwrite=overwrite,
                stream=True,
                on_stage1_text=lambda text: event_q.put(("delta", text)),
                on_stage2_start=lambda: event_q.put(("status", "cleaning_up")),
            )
        except TranscriptionError as e:
            event_q.put(("error", str(e)))
        except Exception as e:
            event_q.put(("error", f"Unexpected transcription error: {e}"))
        else:
            event_q.put(("done", row))
        finally:
            worker_cache.close()

    threading.Thread(target=_stream_worker, daemon=True).start()

    def _generate():
        while True:
            try:
                kind, payload = event_q.get(timeout=15.0)
            except queue.Empty:
                yield ": keepalive\n\n"
                continue
            if kind == "delta":
                yield f"event: delta\ndata: {json.dumps({'text': payload})}\n\n"
            elif kind == "status":
                yield f"event: status\ndata: {json.dumps({'stage': payload})}\n\n"
            elif kind == "done":
                yield (
                    "event: done\ndata: "
                    + json.dumps({"ok": True, "transcription": _format_vt_payload(payload)})
                    + "\n\n"
                )
                break
            elif kind == "error":
                yield f"event: error\ndata: {json.dumps({'ok': False, 'error': payload})}\n\n"
                break

    return Response(
        stream_with_context(_generate()),
        mimetype="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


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
    )
    return jsonify({"ok": True, "deleted": deleted})


@bp.route("/api/transcribe/all", methods=["DELETE"])
def api_transcribe_clear_all():
    ctx = get_viewer_context()
    with ctx.vt_lock:
        if ctx.vt_state.get("running") or ctx.vt_state.get("sweep_active"):
            return jsonify(
                {"error": "Cannot clear all transcriptions while a batch job is running"}
            ), 409
    deleted = _delete_transcriptions_where(ctx, "1 = 1", ())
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
    only_failed = bool(data.get("only_failed", False))
    if not chat_id or not chat_type:
        return jsonify({"error": "chat_id and chat_type are required"}), 400

    with ctx.vt_lock:
        if ctx.vt_state["running"] or ctx.vt_state.get("sweep_active"):
            return jsonify({"error": "A transcription batch is already running"}), 409

    cache = ctx.get_cache()
    cfg = get_vt_config(cache)
    if not cfg["enabled"]:
        return jsonify({"error": "Voice transcription is disabled in Settings"}), 400
    if not cfg["stt_url"]:
        return jsonify({"error": "STT Server URL is not configured in Settings"}), 400

    only_ids: set[int] | None = None
    if only_failed:
        only_ids = {
            int(r["msg_id"])
            for r in cache.execute(
                "SELECT msg_id FROM voice_transcriptions "
                "WHERE chat_id = ? AND chat_type = ? AND status = 'error'",
                (chat_id, chat_type),
            ).fetchall()
        }

    pending, done_count, archived_total = collect_pending_archived_for_chat(
        ctx,
        cache,
        ctx.get_wa(),
        ctx.get_preserved(),
        chat_id,
        chat_type,
        overwrite=overwrite,
        only_msg_ids=only_ids,
        use_chat_row_cache=True,
    )

    chat_name = resolve_chat_display_name(ctx, chat_id, chat_type)
    trigger = "retry" if only_failed else "manual"

    if not pending:
        return jsonify({"ok": True, "total": 0, "archived_total": archived_total})

    task_id = start_vt_batch_state(
        ctx,
        cache,
        trigger=trigger,
        mode="transcribe",
        chat_id=chat_id,
        chat_type=chat_type,
        chat_name=chat_name,
        total=len(pending),
        archived_total=archived_total,
        already_done=done_count,
    )
    if task_id is None:
        return jsonify({"error": "A transcription batch is already running"}), 409

    threading.Thread(
        target=run_chat_transcription_batch,
        args=(ctx, chat_id, chat_type, pending, overwrite),
        kwargs={"task_id": task_id, "enforce_schedule_window": False},
        daemon=True,
    ).start()
    return jsonify(
        {
            "ok": True,
            "total": len(pending),
            "archived_total": archived_total,
            "task_id": task_id,
        }
    )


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
        if ctx.vt_state["running"] or ctx.vt_state.get("sweep_active"):
            return jsonify({"error": "A transcription batch is already running"}), 409

    cache = ctx.get_cache()
    cfg = get_vt_config(cache)
    if not cfg["cleanup_enabled"]:
        return jsonify({"error": "Transcript cleanup is disabled in Settings"}), 400
    if not cfg["llm_url"] or not cfg["llm_model"]:
        return jsonify({"error": "Cleanup LLM URL and model must be configured"}), 400

    pending = _collect_uncleaned_chat_items(ctx, cache, chat_id, chat_type)

    if not pending:
        return jsonify({"ok": True, "total": 0})

    chat_name = resolve_chat_display_name(ctx, chat_id, chat_type)
    task_id = start_vt_batch_state(
        ctx,
        cache,
        trigger="manual",
        mode="cleanup",
        chat_id=chat_id,
        chat_type=chat_type,
        chat_name=chat_name,
        total=len(pending),
        archived_total=len(pending),
        already_done=0,
    )
    if task_id is None:
        return jsonify({"error": "A transcription batch is already running"}), 409

    threading.Thread(
        target=run_chat_cleanup_batch,
        args=(ctx, chat_id, chat_type, pending),
        kwargs={"task_id": task_id},
        daemon=True,
    ).start()
    return jsonify({"ok": True, "total": len(pending), "task_id": task_id})


@bp.route("/api/transcribe/progress")
def api_transcribe_progress():
    ctx = get_viewer_context()
    vis_chat_id = (request.args.get("chat_id") or "").strip()
    vis_chat_type = (request.args.get("chat_type") or "").strip()
    raw_vis_ids = (request.args.get("visible_ids") or "").strip()
    vis_ids: list[int] = []
    if vis_chat_id and vis_chat_type and raw_vis_ids:
        for tok in raw_vis_ids.split(",")[:200]:
            tok = tok.strip()
            if not tok:
                continue
            try:
                vis_ids.append(int(tok))
            except ValueError:
                continue
        ctx.mark_visible_vt_messages(vis_chat_id, vis_chat_type, vis_ids, ttl_sec=4.0)
    vis_id_set = set(vis_ids)

    with ctx.vt_lock:
        state = dict(ctx.vt_state)
        raw_recent = list(ctx.vt_state.get("recent_results") or [])
        ctx.vt_state["recent_results"] = []
        active_stream = state.get("active_stream")
        if (
            not isinstance(active_stream, dict)
            or not vis_chat_id
            or not vis_chat_type
            or str(active_stream.get("chat_id") or "") != vis_chat_id
            or str(active_stream.get("chat_type") or "") != vis_chat_type
            or int(active_stream.get("msg_id") or 0) not in vis_id_set
        ):
            state["active_stream"] = None
    state["recent_results"] = [_format_vt_payload(r) for r in raw_recent if r]
    return jsonify(state)


@bp.route("/api/transcribe/pause", methods=["POST"])
def api_transcribe_pause():
    ctx = get_viewer_context()
    with ctx.vt_lock:
        if not ctx.vt_state["running"]:
            return jsonify({"error": "No transcription batch is running"}), 400
        ctx.vt_state["paused"] = True
        ctx.vt_pause_event.clear()
    return jsonify({"ok": True, "paused": True})


@bp.route("/api/transcribe/resume", methods=["POST"])
def api_transcribe_resume():
    ctx = get_viewer_context()
    with ctx.vt_lock:
        if not ctx.vt_state["running"]:
            return jsonify({"error": "No transcription batch is running"}), 400
        ctx.vt_state["paused"] = False
        ctx.vt_pause_event.set()
    return jsonify({"ok": True, "paused": False})


@bp.route("/api/transcribe/cancel", methods=["POST"])
def api_transcribe_cancel():
    ctx = get_viewer_context()
    with ctx.vt_lock:
        if ctx.vt_state["running"] or ctx.vt_state.get("sweep_active"):
            ctx.vt_state["cancel_requested"] = True
            ctx.vt_state["paused"] = False
            ctx.vt_pause_event.set()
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
    cfg = get_vt_config(cache)
    all_items = _fetch_chat_voice_notes(ctx, chat_id, chat_type)

    vt_rows = cache.execute(
        "SELECT msg_id, status, raw_text, cleaned_text FROM voice_transcriptions "
        "WHERE chat_id = ? AND chat_type = ?",
        (chat_id, chat_type),
    ).fetchall()
    done_ids = {int(r["msg_id"]) for r in vt_rows if r["status"] == "done"}
    failed_ids = {int(r["msg_id"]) for r in vt_rows if r["status"] == "error"}
    uncleaned_count = sum(
        1
        for r in vt_rows
        if r["status"] == "done"
        and (r["raw_text"] or "").strip()
        and not (r["cleaned_text"] or "").strip()
    )

    done_count = 0
    pending_count = 0
    failed_count = 0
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
            if mid in failed_ids:
                failed_count += 1
        else:
            missing_count += 1

    archived_count = done_count + pending_count

    return jsonify(
        {
            "auto_cleanup": prefs["auto_cleanup"],
            "auto_transcribe": prefs["auto_transcribe"],
            "language": prefs["language"] or "",
            "prompt": prefs["prompt"] or "",
            "replacements": prefs["replacements"] or "",
            "summary": {
                "total": len(all_items),
                "archived": archived_count,
                "done": done_count,
                "pending": pending_count,
                "failed": failed_count,
                "missing": missing_count,
                "uncleaned": uncleaned_count,
            },
            "schedule": {
                "enabled": cfg["schedule_enabled"],
                "start": cfg["schedule_start"],
                "end": cfg["schedule_end"],
                "days": cfg["schedule_days"],
                "in_window": is_within_schedule_window(cfg),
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

    cache = ctx.get_cache()
    existing = get_chat_vt_prefs(cache, chat_id, chat_type)

    auto_cleanup = (
        (1 if data.get("auto_cleanup") else 0)
        if "auto_cleanup" in data
        else (1 if existing["auto_cleanup"] else 0)
    )
    auto_transcribe = (
        (1 if data.get("auto_transcribe") else 0)
        if "auto_transcribe" in data
        else (1 if existing["auto_transcribe"] else 0)
    )
    if "language" in data:
        language = (data.get("language") or "").strip() or None
        if language is not None and language not in VALID_PREF_VALUES["vt_language"]:
            return jsonify({"error": f"Invalid language: {language}"}), 400
    else:
        language = existing["language"]
    prompt = (
        ((data.get("prompt") or "").strip() or None) if "prompt" in data else existing["prompt"]
    )
    if "replacements" in data:
        replacements = (data.get("replacements") or "").strip() or None
        if replacements is not None:
            try:
                parse_replacement_rules(replacements)
            except ValueError as e:
                return jsonify({"error": str(e)}), 400
    else:
        replacements = existing["replacements"]

    with ctx.cache_write_lock:
        cache = ctx.get_cache()
        cache.execute(
            """
            INSERT INTO chat_transcription_prefs (
                chat_id, chat_type, auto_cleanup, auto_transcribe, language, prompt, replacements
            )
            VALUES (?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(chat_id, chat_type) DO UPDATE SET
                auto_cleanup = excluded.auto_cleanup,
                auto_transcribe = excluded.auto_transcribe,
                language = excluded.language,
                prompt = excluded.prompt,
                replacements = excluded.replacements
            """,
            (chat_id, chat_type, auto_cleanup, auto_transcribe, language, prompt, replacements),
        )
        cache.commit()

    if auto_transcribe:
        ctx.vt_scheduler_wakeup.set()
    return jsonify({"ok": True})


# ---------------------------------------------------------------------------
# Task Log & Scheduled Transcription Routes
# ---------------------------------------------------------------------------


@bp.route("/api/transcribe/tasks", methods=["GET"])
def api_transcribe_tasks_list():
    ctx = get_viewer_context()
    try:
        limit = int(request.args.get("limit") or 50)
    except ValueError:
        limit = 50
    status_filter = (request.args.get("status") or "").strip() or None
    cache = ctx.get_cache()
    cfg = get_vt_config(cache)
    flagged_row = cache.execute(
        "SELECT COUNT(*) AS cnt FROM chat_transcription_prefs WHERE auto_transcribe = 1"
    ).fetchone()
    flagged_count = int(flagged_row["cnt"]) if flagged_row else 0
    tasks = list_tasks(cache, limit=limit, status_filter=status_filter)
    active_failed = list_active_failed_chat_targets(cache)
    with ctx.vt_lock:
        running = bool(ctx.vt_state["running"])
        paused = bool(ctx.vt_state["paused"])
    return jsonify(
        {
            "tasks": tasks,
            "has_failed_chats": len(active_failed) > 0,
            "ffmpeg_available": bool(shutil.which("ffmpeg")),
            "scheduler": {
                "enabled": cfg["schedule_enabled"],
                "start": cfg["schedule_start"],
                "end": cfg["schedule_end"],
                "days": cfg["schedule_days"],
                "in_window": is_within_schedule_window(cfg),
                "flagged_chats": flagged_count,
                "running": running,
                "paused": paused,
            },
        }
    )


@bp.route("/api/transcribe/tasks", methods=["DELETE"])
def api_transcribe_tasks_clear():
    ctx = get_viewer_context()
    cache = ctx.get_cache()
    deleted = clear_finished_tasks(ctx, cache)
    return jsonify({"ok": True, "deleted": deleted})


@bp.route("/api/transcribe/tasks/<int:task_id>/retry", methods=["POST"])
def api_transcribe_task_retry(task_id: int):
    ctx = get_viewer_context()
    with ctx.vt_lock:
        if ctx.vt_state["running"] or ctx.vt_state.get("sweep_active"):
            return jsonify({"error": "A transcription batch is already running"}), 409

    cache = ctx.get_cache()
    task = get_task(cache, task_id)
    if task is None:
        return jsonify({"error": "Task not found"}), 404
    if not task["can_retry"]:
        return jsonify({"error": f"Task with status '{task['status']}' cannot be retried"}), 400

    chat_id = task["chat_id"]
    chat_type = task["chat_type"]
    chat_name = task["chat_name"] or resolve_chat_display_name(ctx, chat_id, chat_type)
    mode = task["mode"]
    cfg = get_vt_config(cache)

    if mode == "cleanup":
        if not cfg["cleanup_enabled"]:
            return jsonify({"error": "Transcript cleanup is disabled in Settings"}), 400
        if not cfg["llm_url"] or not cfg["llm_model"]:
            return jsonify({"error": "Cleanup LLM URL and model must be configured"}), 400
        pending = _collect_uncleaned_chat_items(ctx, cache, chat_id, chat_type)
        if not pending:
            return jsonify({"ok": True, "total": 0})
        new_task_id = start_vt_batch_state(
            ctx,
            cache,
            trigger="retry",
            mode="cleanup",
            chat_id=chat_id,
            chat_type=chat_type,
            chat_name=chat_name,
            total=len(pending),
            archived_total=len(pending),
            already_done=0,
        )
        if new_task_id is None:
            return jsonify({"error": "A transcription batch is already running"}), 409
        threading.Thread(
            target=run_chat_cleanup_batch,
            args=(ctx, chat_id, chat_type, pending),
            kwargs={"task_id": new_task_id},
            daemon=True,
        ).start()
        return jsonify({"ok": True, "total": len(pending), "task_id": new_task_id})

    if not cfg["enabled"]:
        return jsonify({"error": "Voice transcription is disabled in Settings"}), 400
    if not cfg["stt_url"]:
        return jsonify({"error": "STT Server URL is not configured in Settings"}), 400

    # Retry all untranscribed archived items (which includes previously failed items)
    pending, done_count, archived_total = collect_pending_archived_for_chat(
        ctx,
        cache,
        ctx.get_wa(),
        ctx.get_preserved(),
        chat_id,
        chat_type,
        overwrite=False,
        use_chat_row_cache=True,
    )
    if not pending:
        return jsonify({"ok": True, "total": 0, "archived_total": archived_total})

    new_task_id = start_vt_batch_state(
        ctx,
        cache,
        trigger="retry",
        mode="transcribe",
        chat_id=chat_id,
        chat_type=chat_type,
        chat_name=chat_name,
        total=len(pending),
        archived_total=archived_total,
        already_done=done_count,
    )
    if new_task_id is None:
        return jsonify({"error": "A transcription batch is already running"}), 409

    threading.Thread(
        target=run_chat_transcription_batch,
        args=(ctx, chat_id, chat_type, pending, False),
        kwargs={"task_id": new_task_id, "enforce_schedule_window": False},
        daemon=True,
    ).start()
    return jsonify(
        {
            "ok": True,
            "total": len(pending),
            "archived_total": archived_total,
            "task_id": new_task_id,
        }
    )


def _run_retry_failed_worker(ctx, chat_targets: list[tuple[str, str, str]]) -> None:
    """Sequentially retry failed transcription chats in a background daemon thread."""
    from ..transcription_scheduler import (
        _open_fresh_preserved_conn,
        _open_fresh_wa_conn,
    )

    if not claim_vt_sweep(ctx, "retry"):
        return
    cache_conn = open_worker_cache_conn(ctx)
    wa_conn = _open_fresh_wa_conn(ctx)
    pres_conn = _open_fresh_preserved_conn(ctx)
    try:
        for chat_id, chat_type, chat_name in chat_targets:
            with ctx.vt_lock:
                if ctx.vt_state.get("cancel_requested"):
                    break
            pending, done_count, archived_total = collect_pending_archived_for_chat(
                ctx,
                cache_conn,
                wa_conn,
                pres_conn,
                chat_id,
                chat_type,
                overwrite=False,
                use_chat_row_cache=False,
            )
            if not pending:
                continue
            new_task_id = start_vt_batch_state(
                ctx,
                cache_conn,
                trigger="retry",
                mode="transcribe",
                chat_id=chat_id,
                chat_type=chat_type,
                chat_name=chat_name,
                total=len(pending),
                archived_total=archived_total,
                already_done=done_count,
            )
            if new_task_id is None:
                break
            run_chat_transcription_batch(
                ctx,
                chat_id,
                chat_type,
                pending,
                False,
                task_id=new_task_id,
                enforce_schedule_window=False,
            )
            with ctx.vt_lock:
                if ctx.vt_state.get("aborted_reason"):
                    break
    finally:
        if wa_conn is not None:
            wa_conn.close()
        if pres_conn is not None:
            pres_conn.close()
        cache_conn.close()
        release_vt_sweep(ctx)


@bp.route("/api/transcribe/tasks/retry-failed", methods=["POST"])
def api_transcribe_tasks_retry_failed():
    ctx = get_viewer_context()
    with ctx.vt_lock:
        if ctx.vt_state["running"] or ctx.vt_state.get("sweep_active"):
            return jsonify({"error": "A transcription batch is already running"}), 409

    cache = ctx.get_cache()
    cfg = get_vt_config(cache)
    if not cfg["enabled"]:
        return jsonify({"error": "Voice transcription is disabled in Settings"}), 400
    if not cfg["stt_url"]:
        return jsonify({"error": "STT Server URL is not configured in Settings"}), 400

    targets = list_active_failed_chat_targets(cache)
    if not targets:
        return jsonify({"ok": True, "queued_chats": 0})

    if not reserve_vt_sweep(ctx, "retry"):
        return jsonify({"error": "A transcription batch is already running"}), 409

    try:
        threading.Thread(
            target=_run_retry_failed_worker,
            args=(ctx, targets),
            daemon=True,
        ).start()
    except Exception:
        release_vt_sweep(ctx)
        raise
    return jsonify({"ok": True, "queued_chats": len(targets)})


@bp.route("/api/transcribe/run-scheduled", methods=["POST"])
def api_transcribe_run_scheduled():
    ctx = get_viewer_context()
    with ctx.vt_lock:
        if ctx.vt_state["running"] or ctx.vt_state.get("sweep_active"):
            return jsonify({"error": "A transcription batch is already running"}), 409

    cache = ctx.get_cache()
    cfg = get_vt_config(cache)
    if not cfg["enabled"]:
        return jsonify({"error": "Voice transcription is disabled in Settings"}), 400
    if not cfg["stt_url"]:
        return jsonify({"error": "STT Server URL is not configured in Settings"}), 400

    flagged_row = cache.execute(
        "SELECT COUNT(*) AS cnt FROM chat_transcription_prefs WHERE auto_transcribe = 1"
    ).fetchone()
    flagged_count = int(flagged_row["cnt"]) if flagged_row else 0
    if flagged_count == 0:
        return jsonify({"ok": True, "flagged_chats": 0})

    if not reserve_vt_sweep(ctx, "scheduled"):
        return jsonify({"error": "A transcription batch is already running"}), 409

    try:
        threading.Thread(
            target=run_auto_transcribe_sweep,
            args=(ctx,),
            kwargs={"trigger": "scheduled", "ignore_schedule": True},
            daemon=True,
        ).start()
    except Exception:
        release_vt_sweep(ctx)
        raise
    return jsonify({"ok": True, "flagged_chats": flagged_count})
