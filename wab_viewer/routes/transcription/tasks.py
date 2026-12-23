"""Transcription task log and scheduled sweep routes."""

from __future__ import annotations

import shutil
import threading

from flask import jsonify, request

from ...context import get_viewer_context
from ...transcriber import (
    get_vt_config,
    run_chat_cleanup_batch,
    run_chat_transcription_batch,
)
from ...transcription_scheduler import (
    _open_fresh_preserved_conn,
    _open_fresh_wa_conn,
    claim_vt_sweep,
    clear_finished_tasks,
    collect_pending_archived_for_chat,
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
from ._common import _collect_uncleaned_chat_items, bp


@bp.route("/api/transcribe/tasks", methods=["GET"])
def api_transcribe_tasks_list():
    """List persisted transcription tasks alongside current scheduler status."""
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
    """Delete finished transcription task log entries."""
    ctx = get_viewer_context()
    cache = ctx.get_cache()
    deleted = clear_finished_tasks(ctx, cache)
    return jsonify({"ok": True, "deleted": deleted})


@bp.route("/api/transcribe/tasks/<int:task_id>/retry", methods=["POST"])
def api_transcribe_task_retry(task_id: int):
    """Retry remaining or failed items from a previous transcription/summary task."""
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
            return jsonify({"error": "AI summary is disabled in Settings"}), 400
        if not cfg["llm_url"] or not cfg["llm_model"]:
            return jsonify({"error": "Summary LLM URL and model must be configured"}), 400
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
    if not claim_vt_sweep(ctx, "retry"):
        return
    cache_conn = None
    wa_conn = None
    pres_conn = None
    try:
        cache_conn = open_worker_cache_conn(ctx)
        wa_conn = _open_fresh_wa_conn(ctx)
        pres_conn = _open_fresh_preserved_conn(ctx)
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
        for conn in (wa_conn, pres_conn, cache_conn):
            if conn is not None:
                try:
                    conn.close()
                except Exception:
                    pass
        release_vt_sweep(ctx)


@bp.route("/api/transcribe/tasks/retry-failed", methods=["POST"])
def api_transcribe_tasks_retry_failed():
    """Queue a background sweep retrying all chats with active failed transcriptions."""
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
    """Trigger an immediate auto-transcribe sweep across all flagged chats."""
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
