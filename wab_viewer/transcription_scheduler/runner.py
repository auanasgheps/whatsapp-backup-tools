"""Auto-transcribe sweep execution and background scheduler/watcher daemon loop."""

from __future__ import annotations

import sqlite3
import threading
import time
from typing import TYPE_CHECKING, Any

from .schedule import (
    _open_fresh_preserved_conn,
    _open_fresh_wa_conn,
    fetch_chat_voice_notes_with_conn,
    is_within_schedule_window,
    open_worker_cache_conn,
    resolve_chat_display_name,
)
from .tasks import (
    claim_vt_sweep,
    mark_interrupted_tasks_failed,
    release_vt_sweep,
    start_vt_batch_state,
)

if TYPE_CHECKING:
    from ..context import ViewerContext

_SCHEDULER_POLL_INTERVAL = 60.0


def collect_pending_archived_for_chat(
    ctx: ViewerContext,
    cache_conn: sqlite3.Connection,
    wa_conn: sqlite3.Connection | None,
    pres_conn: sqlite3.Connection | None,
    chat_id: str,
    chat_type: str,
    *,
    overwrite: bool = False,
    only_msg_ids: set[int] | None = None,
    use_chat_row_cache: bool = True,
) -> tuple[list[dict[str, Any]], int, int]:
    """Return (pending_archived_items, done_count, archived_total) for a chat.

    Only items whose audio file actually exists on disk are included in pending_archived_items
    and archived_total.
    """
    from ..transcriber import resolve_audio_disk_path

    all_items = fetch_chat_voice_notes_with_conn(
        ctx,
        wa_conn,
        pres_conn,
        chat_id,
        chat_type,
        use_chat_row_cache=use_chat_row_cache,
    )
    done_ids = {
        int(r["msg_id"])
        for r in cache_conn.execute(
            "SELECT msg_id FROM voice_transcriptions "
            "WHERE chat_id = ? AND chat_type = ? AND status = 'done'",
            (chat_id, chat_type),
        ).fetchall()
    }

    done_count = 0
    pending: list[dict[str, Any]] = []
    archived_undone = 0
    for it in all_items:
        mid = int(it["msg_id"])
        is_done = mid in done_ids
        if is_done:
            done_count += 1
        disk_ok = (
            resolve_audio_disk_path(ctx.output_root, it["archive_path"], ctx.allowed_media_roots)
            is not None
        )
        if not disk_ok:
            continue
        if not is_done:
            archived_undone += 1
        if only_msg_ids is not None and mid not in only_msg_ids:
            continue
        if overwrite or not is_done:
            pending.append(it)

    archived_total = done_count + archived_undone
    return pending, done_count, archived_total


def run_auto_transcribe_sweep(
    ctx: ViewerContext,
    *,
    trigger: str,
    ignore_schedule: bool,
) -> int:
    """Transcribe new archived voice notes for all chats flagged with auto_transcribe = 1.

    Returns the number of chats processed.
    """
    from ..transcriber import get_vt_config, run_chat_transcription_batch

    if not claim_vt_sweep(ctx, trigger):
        return 0
    cache_conn = open_worker_cache_conn(ctx)
    wa_conn: sqlite3.Connection | None = None
    pres_conn: sqlite3.Connection | None = None
    chats_started = 0
    try:
        cfg = get_vt_config(cache_conn)
        if not cfg["enabled"] or not cfg["stt_url"]:
            return 0
        if not ignore_schedule and cfg["schedule_enabled"] and not is_within_schedule_window(cfg):
            return 0

        flagged = cache_conn.execute(
            "SELECT chat_id, chat_type FROM chat_transcription_prefs WHERE auto_transcribe = 1"
        ).fetchall()
        if not flagged:
            return 0

        wa_conn = _open_fresh_wa_conn(ctx)
        pres_conn = _open_fresh_preserved_conn(ctx)

        for row in flagged:
            if ctx.vt_scheduler_stop.is_set():
                break
            with ctx.vt_lock:
                if ctx.vt_state.get("cancel_requested"):
                    break
            cfg = get_vt_config(cache_conn)
            if not cfg["enabled"] or not cfg["stt_url"]:
                break
            if (
                not ignore_schedule
                and cfg["schedule_enabled"]
                and not is_within_schedule_window(cfg)
            ):
                break

            chat_id = str(row["chat_id"])
            chat_type = str(row["chat_type"])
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

            chat_name = resolve_chat_display_name(ctx, chat_id, chat_type)
            task_id = start_vt_batch_state(
                ctx,
                cache_conn,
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
                break

            chats_started += 1
            enforce_window = (not ignore_schedule) and bool(cfg["schedule_enabled"])
            run_chat_transcription_batch(
                ctx,
                chat_id,
                chat_type,
                pending,
                False,
                task_id=task_id,
                enforce_schedule_window=enforce_window,
            )

            # Stop sweeping remaining chats if user cancelled or circuit breaker tripped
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
    return chats_started


def _scheduler_loop(ctx: ViewerContext, poll_interval: float) -> None:
    """Background daemon loop watching archive changes and transcription schedule windows."""
    from ..transcriber import get_vt_config

    last_fingerprint = ""
    # Wait briefly on startup before first check so app finishes initializing
    if ctx.vt_scheduler_stop.wait(1.0):
        return

    while not ctx.vt_scheduler_stop.is_set():
        if not ctx.cache_db_path.is_file():
            return
        woken = ctx.vt_scheduler_wakeup.is_set()
        ctx.vt_scheduler_wakeup.clear()
        try:
            cache_conn = open_worker_cache_conn(ctx)
            try:
                cfg = get_vt_config(cache_conn)
                has_flagged = bool(
                    cache_conn.execute(
                        "SELECT 1 FROM chat_transcription_prefs WHERE auto_transcribe = 1 LIMIT 1"
                    ).fetchone()
                )
                if not last_fingerprint:
                    meta_row = cache_conn.execute(
                        "SELECT value FROM sync_meta WHERE key = 'vt_last_fingerprint'"
                    ).fetchone()
                    last_fingerprint = (
                        str(meta_row["value"]) if meta_row and meta_row["value"] else ""
                    )
            finally:
                cache_conn.close()

            current_fp = ctx.get_source_fingerprint()
            archive_changed = bool(current_fp and current_fp != last_fingerprint)

            if cfg["enabled"] and cfg["stt_url"] and has_flagged:
                with ctx.vt_lock:
                    is_busy = bool(ctx.vt_state["running"] or ctx.vt_state.get("sweep_active"))
                if not is_busy:
                    if cfg["schedule_enabled"]:
                        if is_within_schedule_window(cfg):
                            run_auto_transcribe_sweep(
                                ctx, trigger="scheduled", ignore_schedule=False
                            )
                            with ctx.vt_lock:
                                aborted = ctx.vt_state.get("aborted_reason")
                            if not aborted:
                                last_fingerprint = current_fp
                                _save_vt_fingerprint(ctx, current_fp)
                    elif archive_changed or woken:
                        run_auto_transcribe_sweep(ctx, trigger="auto", ignore_schedule=True)
                        with ctx.vt_lock:
                            aborted = ctx.vt_state.get("aborted_reason")
                        if not aborted:
                            last_fingerprint = current_fp
                            _save_vt_fingerprint(ctx, current_fp)
            elif archive_changed:
                last_fingerprint = current_fp
        except Exception:
            pass

        # Wait until either stop signal, wakeup signal, or poll_interval elapses
        deadline = time.monotonic() + poll_interval
        while not ctx.vt_scheduler_stop.is_set() and not ctx.vt_scheduler_wakeup.is_set():
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                break
            ctx.vt_scheduler_wakeup.wait(min(remaining, 1.0))


def _save_vt_fingerprint(ctx: ViewerContext, fingerprint: str) -> None:
    """Persist the latest source DB fingerprint used by the auto-transcription scheduler."""
    conn = open_worker_cache_conn(ctx)
    try:
        with ctx.cache_write_lock:
            conn.execute(
                "INSERT OR REPLACE INTO sync_meta (key, value) VALUES ('vt_last_fingerprint', ?)",
                (fingerprint,),
            )
            conn.commit()
    finally:
        conn.close()


def start_transcription_scheduler(
    ctx: ViewerContext,
    poll_interval: float = _SCHEDULER_POLL_INTERVAL,
) -> threading.Thread:
    """Recover interrupted tasks and start the background scheduler/watcher daemon thread."""
    mark_interrupted_tasks_failed(ctx)
    t = threading.Thread(
        target=_scheduler_loop,
        args=(ctx, poll_interval),
        name="wab-vt-scheduler",
        daemon=True,
    )
    t.start()
    return t
