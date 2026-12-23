"""Single-message transcription, AI summary, and deletion endpoints."""

from __future__ import annotations

import json
import queue
import threading
from typing import Any

from flask import Response, jsonify, stream_with_context

from ...context import get_viewer_context
from ...transcriber import (
    TranscriptionError,
    cleanup_single_message,
    get_vt_config,
    resolve_audio_disk_path,
    transcribe_single_message,
)
from ...transcription_scheduler import open_worker_cache_conn
from ._common import (
    _delete_transcriptions_where,
    _format_vt_payload,
    _lookup_single_audio_msg,
    _parse_json_body,
    bp,
)


@bp.route("/api/transcribe/message", methods=["POST"])
def api_transcribe_message():
    """Transcribe a single voice message (JSON response or SSE live stream)."""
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
        worker_cache = None
        try:
            worker_cache = open_worker_cache_conn(ctx)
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
            if worker_cache is not None:
                worker_cache.close()

    worker = threading.Thread(target=_stream_worker, daemon=True)
    worker.start()

    def _generate():
        while True:
            try:
                kind, payload = event_q.get(timeout=15.0)
            except queue.Empty:
                if not worker.is_alive():
                    try:
                        kind, payload = event_q.get_nowait()
                    except queue.Empty:
                        yield (
                            "event: error\ndata: "
                            + json.dumps(
                                {"ok": False, "error": "Transcription worker exited unexpectedly"}
                            )
                            + "\n\n"
                        )
                        break
                else:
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
    """Run Stage 2 AI summary on an existing raw transcription."""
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


@bp.route("/api/transcribe/message", methods=["DELETE"])
def api_transcribe_delete():
    """Delete a single saved voice transcription and its FTS5 index entry."""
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
    """Delete all saved voice transcriptions for a single chat."""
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
    """Delete every saved voice transcription across all chats."""
    ctx = get_viewer_context()
    with ctx.vt_lock:
        if ctx.vt_state.get("running") or ctx.vt_state.get("sweep_active"):
            return jsonify(
                {"error": "Cannot clear all transcriptions while a batch job is running"}
            ), 409
    deleted = _delete_transcriptions_where(ctx, "1 = 1", ())
    return jsonify({"ok": True, "deleted": deleted})
