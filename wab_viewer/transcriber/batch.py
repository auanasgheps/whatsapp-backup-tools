"""Background batch workers for per-chat voice transcription and Stage 2 AI summary."""

from __future__ import annotations

import sqlite3
import traceback
from typing import TYPE_CHECKING, Any

from ..fts import delete_transcription_fts_entry, resolve_old_transcription_fts_text
from ..transcription_scheduler import (
    finalize_task_entry,
    is_within_schedule_window,
    update_task_progress,
)
from .config import TranscriptionError, get_vt_config
from .single import _cleanup_single_core, _transcribe_single_core
from .store import _locked_cache_tx, resolve_audio_disk_path, save_transcription_row

if TYPE_CHECKING:
    from ..context import ViewerContext

_CIRCUIT_BREAKER_THRESHOLD = 3


def _append_recent_result(ctx: ViewerContext, item: dict[str, Any]) -> None:
    """Append a batch result with a monotonic sequence number (caller holds vt_lock)."""
    seq = int(ctx.vt_state.get("recent_seq") or 0) + 1
    ctx.vt_state["recent_seq"] = seq
    entry = dict(item)
    entry["_seq"] = seq
    ctx.vt_state["recent_results"].append(entry)
    if len(ctx.vt_state["recent_results"]) > 50:
        ctx.vt_state["recent_results"] = ctx.vt_state["recent_results"][-50:]


def _wait_if_paused(
    ctx: ViewerContext,
    cache_conn: sqlite3.Connection,
    task_id: int | None,
) -> bool:
    """Block while batch is paused, returning True if cancelled while waiting."""
    was_paused = False
    while True:
        with ctx.vt_lock:
            if ctx.vt_state.get("cancel_requested"):
                return True
            is_paused = bool(ctx.vt_state.get("paused"))
            completed = int(ctx.vt_state.get("completed") or 0)
            failed = int(ctx.vt_state.get("failed") or 0)
            skipped = int(ctx.vt_state.get("skipped_missing") or 0)
        if not is_paused:
            if was_paused and task_id:
                update_task_progress(
                    ctx,
                    cache_conn,
                    task_id,
                    status="running",
                    completed=completed,
                    failed=failed,
                    skipped_missing=skipped,
                )
            return False
        if not was_paused:
            was_paused = True
            if task_id:
                update_task_progress(
                    ctx,
                    cache_conn,
                    task_id,
                    status="paused",
                    completed=completed,
                    failed=failed,
                    skipped_missing=skipped,
                )
        ctx.vt_pause_event.wait(0.25)


def run_chat_transcription_batch(
    ctx: ViewerContext,
    chat_id: str,
    chat_type: str,
    items: list[dict[str, Any]],
    overwrite: bool,
    *,
    task_id: int | None = None,
    enforce_schedule_window: bool = False,
) -> None:
    """Background daemon worker for per-chat voice note transcription."""
    cache_conn: sqlite3.Connection | None = None
    consecutive_conn_errors = 0
    failed_msg_ids: list[int] = []
    window_closed = False
    cancelled = False
    circuit_tripped = False
    crashed = False
    try:
        cache_conn = sqlite3.connect(str(ctx.cache_db_path))
        cache_conn.row_factory = sqlite3.Row
        cache_conn.execute("PRAGMA busy_timeout = 5000")
        cache_conn.execute("PRAGMA synchronous = NORMAL")
        for item in items:
            if _wait_if_paused(ctx, cache_conn, task_id):
                cancelled = True
                with ctx.vt_lock:
                    ctx.vt_state["aborted_reason"] = "Cancelled by user"
                break

            cfg = get_vt_config(cache_conn)
            if (
                enforce_schedule_window
                and cfg["schedule_enabled"]
                and not is_within_schedule_window(cfg)
            ):
                window_closed = True
                with ctx.vt_lock:
                    ctx.vt_state["aborted_reason"] = "Paused: outside schedule window"
                break

            msg_id = int(item["msg_id"])
            archive_path = str(item.get("archive_path") or "")
            ts_ms = int(item.get("timestamp_ms") or 0)
            disk_path = resolve_audio_disk_path(
                ctx.output_root, archive_path, ctx.allowed_media_roots
            )
            if disk_path is None:
                with ctx.vt_lock:
                    ctx.vt_state["skipped_missing"] += 1
                    ctx.vt_state["processed"] += 1
                    comp = int(ctx.vt_state["completed"])
                    fail = int(ctx.vt_state["failed"])
                    skip = int(ctx.vt_state["skipped_missing"])
                if task_id:
                    update_task_progress(
                        ctx,
                        cache_conn,
                        task_id,
                        status="running",
                        completed=comp,
                        failed=fail,
                        skipped_missing=skip,
                    )
                continue

            try:
                stream_item = bool(cfg["stream_enabled"]) and ctx.is_vt_msg_displayed(
                    chat_id, chat_type, msg_id
                )

                def _on_batch_stage1_text(
                    text: str,
                    _mid: int = msg_id,
                    _cid: str = chat_id,
                    _ctype: str = chat_type,
                ) -> None:
                    with ctx.vt_lock:
                        ctx.vt_state["active_stream"] = {
                            "msg_id": _mid,
                            "chat_id": _cid,
                            "chat_type": _ctype,
                            "text": text,
                            "stage": "transcribing",
                        }

                def _on_batch_stage2_start(
                    _mid: int = msg_id,
                    _cid: str = chat_id,
                    _ctype: str = chat_type,
                ) -> None:
                    with ctx.vt_lock:
                        cur_stream = ctx.vt_state.get("active_stream")
                        cur_text = (
                            str(cur_stream.get("text") or "")
                            if isinstance(cur_stream, dict)
                            and int(cur_stream.get("msg_id") or 0) == _mid
                            else ""
                        )
                        ctx.vt_state["active_stream"] = {
                            "msg_id": _mid,
                            "chat_id": _cid,
                            "chat_type": _ctype,
                            "text": cur_text,
                            "stage": "cleaning_up",
                        }

                try:
                    result = _transcribe_single_core(
                        ctx,
                        cache_conn,
                        msg_id=msg_id,
                        chat_id=chat_id,
                        chat_type=chat_type,
                        archive_path=archive_path,
                        timestamp_ms=ts_ms,
                        overwrite=overwrite,
                        stream=stream_item,
                        on_stage1_text=_on_batch_stage1_text if stream_item else None,
                        on_stage2_start=_on_batch_stage2_start if stream_item else None,
                    )
                finally:
                    with ctx.vt_lock:
                        ctx.vt_state["active_stream"] = None
                consecutive_conn_errors = 0
                with ctx.vt_lock:
                    ctx.vt_state["completed"] += 1
                    ctx.vt_state["processed"] += 1
                    comp = int(ctx.vt_state["completed"])
                    fail = int(ctx.vt_state["failed"])
                    skip = int(ctx.vt_state["skipped_missing"])
                    _append_recent_result(ctx, result)
                if task_id:
                    update_task_progress(
                        ctx,
                        cache_conn,
                        task_id,
                        status="running",
                        completed=comp,
                        failed=fail,
                        skipped_missing=skip,
                    )
            except TranscriptionError as e:
                failed_msg_ids.append(msg_id)
                err_row_dict: dict[str, Any] = {
                    "msg_id": msg_id,
                    "chat_id": chat_id,
                    "chat_type": chat_type,
                    "raw_text": "",
                    "cleaned_text": None,
                    "raw_words_json": None,
                    "clean_words_json": None,
                    "timing_kind": "none",
                    "language": "",
                    "stt_model": "",
                    "cleanup_model": None,
                    "status": "error",
                    "error_msg": str(e),
                }
                with _locked_cache_tx(ctx, cache_conn):
                    cur_row = cache_conn.execute(
                        "SELECT status, fts_indexed, fts_text, raw_text, cleaned_text FROM voice_transcriptions "
                        "WHERE msg_id = ? AND chat_id = ? AND chat_type = ?",
                        (msg_id, chat_id, chat_type),
                    ).fetchone()
                    preserve_done = bool(
                        overwrite
                        and e.is_connection_error
                        and cur_row
                        and cur_row["status"] == "done"
                    )
                    if not preserve_done:
                        if cur_row and cur_row["fts_indexed"]:
                            delete_transcription_fts_entry(
                                cache_conn, msg_id, resolve_old_transcription_fts_text(cur_row)
                            )
                        save_transcription_row(
                            cache_conn,
                            msg_id=msg_id,
                            chat_id=chat_id,
                            chat_type=chat_type,
                            archive_path=archive_path,
                            raw_text="",
                            cleaned_text=None,
                            raw_words_json=None,
                            clean_words_json=None,
                            timing_kind="none",
                            language="",
                            stt_model="",
                            cleanup_model=None,
                            status="error",
                            error_msg=str(e),
                            fts_indexed=0,
                            fts_text=None,
                        )
                if e.is_connection_error:
                    consecutive_conn_errors += 1
                else:
                    consecutive_conn_errors = 0
                with ctx.vt_lock:
                    ctx.vt_state["failed"] += 1
                    ctx.vt_state["processed"] += 1
                    comp = int(ctx.vt_state["completed"])
                    fail = int(ctx.vt_state["failed"])
                    skip = int(ctx.vt_state["skipped_missing"])
                    _append_recent_result(ctx, err_row_dict)
                if task_id:
                    update_task_progress(
                        ctx,
                        cache_conn,
                        task_id,
                        status="running",
                        completed=comp,
                        failed=fail,
                        skipped_missing=skip,
                    )
                if consecutive_conn_errors >= _CIRCUIT_BREAKER_THRESHOLD:
                    circuit_tripped = True
                    with ctx.vt_lock:
                        ctx.vt_state["aborted_reason"] = (
                            f"Aborted after {_CIRCUIT_BREAKER_THRESHOLD} consecutive server errors: {e}"
                        )
                    break
    except Exception as e:
        crashed = True
        print(f"[wab_viewer] Transcription batch worker crashed:\n{traceback.format_exc()}")
        with ctx.vt_lock:
            ctx.vt_state["aborted_reason"] = f"Unexpected worker error: {e}"
    finally:
        with ctx.vt_lock:
            comp = int(ctx.vt_state["completed"])
            fail = int(ctx.vt_state["failed"])
            skip = int(ctx.vt_state["skipped_missing"])
            aborted = ctx.vt_state.get("aborted_reason")
        if task_id and cache_conn is not None:
            if cancelled:
                final_status = "cancelled"
            elif crashed or (circuit_tripped and comp == 0) or (fail > 0 and comp == 0):
                final_status = "failed"
            elif window_closed or circuit_tripped or fail > 0:
                final_status = "partial"
            else:
                final_status = "completed"
            err_summary = aborted
            if not err_summary and fail > 0:
                err_summary = f"{fail} voice note(s) failed to transcribe"
            try:
                finalize_task_entry(
                    ctx,
                    cache_conn,
                    task_id,
                    status=final_status,
                    completed=comp,
                    failed=fail,
                    skipped_missing=skip,
                    error_msg=err_summary,
                    failed_msg_ids=failed_msg_ids,
                )
            except Exception:
                print(
                    f"[wab_viewer] Failed to finalize transcription task {task_id}:\n"
                    f"{traceback.format_exc()}"
                )
        if cache_conn is not None:
            try:
                cache_conn.close()
            except Exception:
                print(
                    f"[wab_viewer] Failed to close transcription cache connection:\n"
                    f"{traceback.format_exc()}"
                )
        with ctx.vt_lock:
            ctx.vt_state["running"] = False
            ctx.vt_state["paused"] = False
            ctx.vt_state["active_stream"] = None
            ctx.vt_pause_event.set()


def run_chat_cleanup_batch(
    ctx: ViewerContext,
    chat_id: str,
    chat_type: str,
    items: list[dict[str, Any]],
    *,
    task_id: int | None = None,
) -> None:
    """Background daemon worker for per-chat Stage 2 AI summary."""
    cache_conn: sqlite3.Connection | None = None
    consecutive_conn_errors = 0
    failed_msg_ids: list[int] = []
    cancelled = False
    circuit_tripped = False
    crashed = False
    try:
        cache_conn = sqlite3.connect(str(ctx.cache_db_path))
        cache_conn.row_factory = sqlite3.Row
        cache_conn.execute("PRAGMA busy_timeout = 5000")
        cache_conn.execute("PRAGMA synchronous = NORMAL")
        for item in items:
            if _wait_if_paused(ctx, cache_conn, task_id):
                cancelled = True
                with ctx.vt_lock:
                    ctx.vt_state["aborted_reason"] = "Cancelled by user"
                break

            msg_id = int(item["msg_id"])
            ts_ms = int(item.get("timestamp_ms") or 0)
            try:
                result = _cleanup_single_core(
                    ctx,
                    cache_conn,
                    msg_id=msg_id,
                    chat_id=chat_id,
                    chat_type=chat_type,
                    timestamp_ms=ts_ms,
                )
                consecutive_conn_errors = 0
                with ctx.vt_lock:
                    ctx.vt_state["completed"] += 1
                    ctx.vt_state["processed"] += 1
                    comp = int(ctx.vt_state["completed"])
                    fail = int(ctx.vt_state["failed"])
                    skip = int(ctx.vt_state["skipped_missing"])
                    _append_recent_result(ctx, result)
                if task_id:
                    update_task_progress(
                        ctx,
                        cache_conn,
                        task_id,
                        status="running",
                        completed=comp,
                        failed=fail,
                        skipped_missing=skip,
                    )
            except TranscriptionError as e:
                failed_msg_ids.append(msg_id)
                if e.is_connection_error:
                    consecutive_conn_errors += 1
                else:
                    consecutive_conn_errors = 0
                with ctx.vt_lock:
                    ctx.vt_state["failed"] += 1
                    ctx.vt_state["processed"] += 1
                    comp = int(ctx.vt_state["completed"])
                    fail = int(ctx.vt_state["failed"])
                    skip = int(ctx.vt_state["skipped_missing"])
                if task_id:
                    update_task_progress(
                        ctx,
                        cache_conn,
                        task_id,
                        status="running",
                        completed=comp,
                        failed=fail,
                        skipped_missing=skip,
                    )
                if consecutive_conn_errors >= _CIRCUIT_BREAKER_THRESHOLD:
                    circuit_tripped = True
                    with ctx.vt_lock:
                        ctx.vt_state["aborted_reason"] = (
                            f"Aborted after {_CIRCUIT_BREAKER_THRESHOLD} consecutive server errors: {e}"
                        )
                    break
    except Exception as e:
        crashed = True
        print(f"[wab_viewer] AI summary batch worker crashed:\n{traceback.format_exc()}")
        with ctx.vt_lock:
            ctx.vt_state["aborted_reason"] = f"Unexpected worker error: {e}"
    finally:
        with ctx.vt_lock:
            comp = int(ctx.vt_state["completed"])
            fail = int(ctx.vt_state["failed"])
            skip = int(ctx.vt_state["skipped_missing"])
            aborted = ctx.vt_state.get("aborted_reason")
        if task_id and cache_conn is not None:
            if cancelled:
                final_status = "cancelled"
            elif crashed or (circuit_tripped and comp == 0) or (fail > 0 and comp == 0):
                final_status = "failed"
            elif circuit_tripped or fail > 0:
                final_status = "partial"
            else:
                final_status = "completed"
            err_summary = aborted
            if not err_summary and fail > 0:
                err_summary = f"{fail} transcript(s) failed summarization"
            try:
                finalize_task_entry(
                    ctx,
                    cache_conn,
                    task_id,
                    status=final_status,
                    completed=comp,
                    failed=fail,
                    skipped_missing=skip,
                    error_msg=err_summary,
                    failed_msg_ids=failed_msg_ids,
                )
            except Exception:
                print(
                    f"[wab_viewer] Failed to finalize summary task {task_id}:\n"
                    f"{traceback.format_exc()}"
                )
        if cache_conn is not None:
            try:
                cache_conn.close()
            except Exception:
                print(
                    f"[wab_viewer] Failed to close summary cache connection:\n"
                    f"{traceback.format_exc()}"
                )
        with ctx.vt_lock:
            ctx.vt_state["running"] = False
            ctx.vt_state["paused"] = False
            ctx.vt_state["active_stream"] = None
            ctx.vt_pause_event.set()
