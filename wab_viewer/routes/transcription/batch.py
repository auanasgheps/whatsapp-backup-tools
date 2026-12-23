"""Per-chat batch transcription, batch AI summary, and live progress/control routes."""

from __future__ import annotations

import threading

from flask import jsonify, request

from ...context import get_viewer_context
from ...transcriber import (
    get_vt_config,
    run_chat_cleanup_batch,
    run_chat_transcription_batch,
)
from ...transcription_scheduler import (
    collect_pending_archived_for_chat,
    resolve_chat_display_name,
    start_vt_batch_state,
)
from ._common import (
    _collect_uncleaned_chat_items,
    _format_vt_payload,
    _parse_json_body,
    bp,
)


@bp.route("/api/transcribe/chat", methods=["POST"])
def api_transcribe_chat():
    """Start a background batch transcription job for a single chat."""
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
    """Start a background Stage 2 AI summary batch for unsummarized transcripts in a chat."""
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
        return jsonify({"error": "AI summary is disabled in Settings"}), 400
    if not cfg["llm_url"] or not cfg["llm_model"]:
        return jsonify({"error": "Summary LLM URL and model must be configured"}), 400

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
    """Return current batch transcription progress and any active displayed stream."""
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

    raw_since = (request.args.get("since") or "").strip()
    since_seq: int | None = None
    if raw_since:
        try:
            since_seq = int(raw_since)
        except ValueError:
            since_seq = None

    with ctx.vt_lock:
        state = dict(ctx.vt_state)
        all_recent = list(ctx.vt_state.get("recent_results") or [])
        if since_seq is not None:
            raw_recent = [r for r in all_recent if int(r.get("_seq") or 0) > since_seq]
        else:
            raw_recent = all_recent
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
    """Pause the active batch transcription job after its current item."""
    ctx = get_viewer_context()
    with ctx.vt_lock:
        if not ctx.vt_state["running"]:
            return jsonify({"error": "No transcription batch is running"}), 400
        ctx.vt_state["paused"] = True
        ctx.vt_pause_event.clear()
    return jsonify({"ok": True, "paused": True})


@bp.route("/api/transcribe/resume", methods=["POST"])
def api_transcribe_resume():
    """Resume a paused batch transcription job."""
    ctx = get_viewer_context()
    with ctx.vt_lock:
        if not ctx.vt_state["running"]:
            return jsonify({"error": "No transcription batch is running"}), 400
        ctx.vt_state["paused"] = False
        ctx.vt_pause_event.set()
    return jsonify({"ok": True, "paused": False})


@bp.route("/api/transcribe/cancel", methods=["POST"])
def api_transcribe_cancel():
    """Request cancellation of the active batch transcription job or sweep."""
    ctx = get_viewer_context()
    with ctx.vt_lock:
        if ctx.vt_state["running"] or ctx.vt_state.get("sweep_active"):
            ctx.vt_state["cancel_requested"] = True
            ctx.vt_state["paused"] = False
            ctx.vt_pause_event.set()
    return jsonify({"ok": True})
