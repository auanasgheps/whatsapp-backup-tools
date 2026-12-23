"""Persistent transcription task log CRUD and sweep/batch state coordination."""

from __future__ import annotations

import json
import sqlite3
import threading
import time
from typing import TYPE_CHECKING, Any

from .schedule import open_worker_cache_conn

if TYPE_CHECKING:
    from ..context import ViewerContext

_MAX_TASK_LOG_ROWS = 200


def create_task_entry(
    ctx: ViewerContext,
    cache_conn: sqlite3.Connection,
    *,
    trigger: str,
    mode: str,
    chat_id: str,
    chat_type: str,
    chat_name: str,
    total: int,
) -> int:
    """Insert a new running task into transcription_tasks and return its ID."""
    now = int(time.time())
    with ctx.cache_write_lock:
        cur = cache_conn.execute(
            """
            INSERT INTO transcription_tasks (
                trigger, mode, chat_id, chat_type, chat_name, status,
                total, completed, failed, skipped_missing, started_at
            ) VALUES (?, ?, ?, ?, ?, 'running', ?, 0, 0, 0, ?)
            """,
            (trigger, mode, chat_id, chat_type, chat_name, total, now),
        )
        task_id = int(cur.lastrowid or 0)
        _prune_old_tasks_locked(cache_conn)
        cache_conn.commit()
    return task_id


def update_task_progress(
    ctx: ViewerContext,
    cache_conn: sqlite3.Connection,
    task_id: int,
    *,
    status: str,
    completed: int,
    failed: int,
    skipped_missing: int,
) -> None:
    """Update live counters/status on an active task row."""
    if not task_id:
        return
    with ctx.cache_write_lock:
        cache_conn.execute(
            """
            UPDATE transcription_tasks
            SET status = ?, completed = ?, failed = ?, skipped_missing = ?
            WHERE id = ?
            """,
            (status, completed, failed, skipped_missing, task_id),
        )
        cache_conn.commit()


def finalize_task_entry(
    ctx: ViewerContext,
    cache_conn: sqlite3.Connection,
    task_id: int,
    *,
    status: str,
    completed: int,
    failed: int,
    skipped_missing: int,
    error_msg: str | None,
    failed_msg_ids: list[int],
) -> None:
    """Finalize a task row with terminal status, error summary, and failed message IDs."""
    if not task_id:
        return
    now = int(time.time())
    failed_json = json.dumps(failed_msg_ids) if failed_msg_ids else None
    with ctx.cache_write_lock:
        cache_conn.execute(
            """
            UPDATE transcription_tasks
            SET status = ?, completed = ?, failed = ?, skipped_missing = ?,
                error_msg = ?, failed_msg_ids_json = ?, finished_at = ?
            WHERE id = ?
            """,
            (status, completed, failed, skipped_missing, error_msg, failed_json, now, task_id),
        )
        cache_conn.commit()


def mark_interrupted_tasks_failed(ctx: ViewerContext) -> int:
    """Mark any stale running/paused tasks from a prior server session as failed."""
    now = int(time.time())
    conn = open_worker_cache_conn(ctx)
    try:
        with ctx.cache_write_lock:
            cur = conn.execute(
                """
                UPDATE transcription_tasks
                SET status = 'failed',
                    error_msg = COALESCE(error_msg, 'Interrupted by server restart'),
                    finished_at = COALESCE(finished_at, ?)
                WHERE status IN ('running', 'paused')
                """,
                (now,),
            )
            conn.commit()
            return cur.rowcount
    finally:
        conn.close()


def _prune_old_tasks_locked(cache_conn: sqlite3.Connection) -> None:
    """Keep transcription_tasks bounded to _MAX_TASK_LOG_ROWS most recent entries."""
    cache_conn.execute(
        """
        DELETE FROM transcription_tasks
        WHERE status NOT IN ('running', 'paused')
          AND id NOT IN (
              SELECT id FROM transcription_tasks
              ORDER BY started_at DESC, id DESC
              LIMIT ?
          )
        """,
        (_MAX_TASK_LOG_ROWS,),
    )


def format_task_row(row: sqlite3.Row | dict[str, Any]) -> dict[str, Any]:
    """Convert a transcription_tasks DB row into a JSON-serializable dict."""
    d = dict(row)
    failed_ids: list[int] = []
    raw_failed = d.get("failed_msg_ids_json")
    if raw_failed:
        try:
            parsed = json.loads(raw_failed)
            if isinstance(parsed, list):
                failed_ids = [int(x) for x in parsed]
        except (ValueError, TypeError, json.JSONDecodeError):
            failed_ids = []
    return {
        "id": int(d["id"]),
        "trigger": str(d["trigger"]),
        "mode": str(d["mode"]),
        "chat_id": str(d["chat_id"]),
        "chat_type": str(d["chat_type"]),
        "chat_name": str(d.get("chat_name") or d["chat_id"]),
        "status": str(d["status"]),
        "total": int(d.get("total") or 0),
        "completed": int(d.get("completed") or 0),
        "failed": int(d.get("failed") or 0),
        "skipped_missing": int(d.get("skipped_missing") or 0),
        "error_msg": d.get("error_msg"),
        "failed_msg_ids": failed_ids,
        "started_at": int(d["started_at"]),
        "finished_at": int(d["finished_at"]) if d.get("finished_at") is not None else None,
        "can_retry": d["status"] in ("failed", "partial", "cancelled"),
    }


def list_tasks(
    cache_conn: sqlite3.Connection,
    *,
    limit: int = 50,
    status_filter: str | None = None,
) -> list[dict[str, Any]]:
    """Return recent transcription task log entries newest-first."""
    clamped = max(1, min(_MAX_TASK_LOG_ROWS, limit))
    if status_filter:
        rows = cache_conn.execute(
            "SELECT * FROM transcription_tasks WHERE status = ? "
            "ORDER BY started_at DESC, id DESC LIMIT ?",
            (status_filter, clamped),
        ).fetchall()
    else:
        rows = cache_conn.execute(
            "SELECT * FROM transcription_tasks ORDER BY started_at DESC, id DESC LIMIT ?",
            (clamped,),
        ).fetchall()
    return [format_task_row(r) for r in rows]


def get_task(cache_conn: sqlite3.Connection, task_id: int) -> dict[str, Any] | None:
    """Return a single transcription task entry by ID, or None."""
    row = cache_conn.execute(
        "SELECT * FROM transcription_tasks WHERE id = ?", (task_id,)
    ).fetchone()
    return format_task_row(row) if row is not None else None


def reserve_vt_sweep(ctx: ViewerContext, trigger: str) -> bool:
    """Reserve ctx.vt_state for an incoming background sweep thread."""
    with ctx.vt_lock:
        if ctx.vt_state["running"] or ctx.vt_state.get("sweep_active"):
            return False
        ctx.vt_state.update(
            {
                "sweep_active": True,
                "mode": "transcribe",
                "trigger": trigger,
                "cancel_requested": False,
                "aborted_reason": None,
            }
        )
        ctx._vt_sweep_owner_tid = None
        return True


def claim_vt_sweep(ctx: ViewerContext, trigger: str) -> bool:
    """Claim or take ownership of the active VT sweep on the current thread."""
    tid = threading.get_ident()
    with ctx.vt_lock:
        if ctx.vt_state.get("sweep_active"):
            if ctx._vt_sweep_owner_tid is None:
                ctx._vt_sweep_owner_tid = tid
                return True
            return ctx._vt_sweep_owner_tid == tid
        if ctx.vt_state["running"]:
            return False
        ctx.vt_state.update(
            {
                "sweep_active": True,
                "mode": "transcribe",
                "trigger": trigger,
                "cancel_requested": False,
                "aborted_reason": None,
            }
        )
        ctx._vt_sweep_owner_tid = tid
        return True


def release_vt_sweep(ctx: ViewerContext) -> None:
    """Release VT sweep ownership held by the current thread (or unowned reservation)."""
    tid = threading.get_ident()
    with ctx.vt_lock:
        if ctx._vt_sweep_owner_tid in (None, tid):
            ctx.vt_state["sweep_active"] = False
            ctx._vt_sweep_owner_tid = None


def start_vt_batch_state(
    ctx: ViewerContext,
    cache_conn: sqlite3.Connection,
    *,
    trigger: str,
    mode: str,
    chat_id: str,
    chat_type: str,
    chat_name: str,
    total: int,
    archived_total: int,
    already_done: int,
) -> int | None:
    """Atomically claim ctx.vt_state, create a task log row, and return task_id (or None if busy)."""
    with ctx.vt_lock:
        if ctx.vt_state["running"]:
            return None
        if ctx.vt_state.get("sweep_active") and ctx._vt_sweep_owner_tid != threading.get_ident():
            return None
        ctx.vt_pause_event.set()
        task_id = create_task_entry(
            ctx,
            cache_conn,
            trigger=trigger,
            mode=mode,
            chat_id=chat_id,
            chat_type=chat_type,
            chat_name=chat_name,
            total=total,
        )
        keep_cancel = bool(
            ctx.vt_state.get("sweep_active") and ctx.vt_state.get("cancel_requested")
        )
        ctx.vt_state.update(
            {
                "running": True,
                "paused": False,
                "mode": mode,
                "trigger": trigger,
                "task_id": task_id,
                "chat_id": chat_id,
                "chat_type": chat_type,
                "chat_name": chat_name,
                "total": total,
                "archived_total": archived_total,
                "already_done": already_done,
                "processed": 0,
                "completed": 0,
                "failed": 0,
                "skipped_missing": 0,
                "started_at": int(time.time()),
                "cancel_requested": keep_cancel,
                "aborted_reason": None,
                "recent_results": [],
            }
        )
        return task_id


def list_active_failed_chat_targets(cache_conn: sqlite3.Connection) -> list[tuple[str, str, str]]:
    """Return (chat_id, chat_type, chat_name) for chats whose latest transcribe task failed/partial."""
    rows = cache_conn.execute(
        """
        SELECT t.chat_id, t.chat_type, t.chat_name, t.status
        FROM transcription_tasks t
        INNER JOIN (
            SELECT chat_id, chat_type, MAX(id) AS max_id
            FROM transcription_tasks
            WHERE mode = 'transcribe'
            GROUP BY chat_id, chat_type
        ) latest ON latest.max_id = t.id
        WHERE t.status IN ('failed', 'partial')
        ORDER BY t.started_at DESC, t.id DESC
        """
    ).fetchall()
    return [
        (str(r["chat_id"]), str(r["chat_type"]), str(r["chat_name"] or r["chat_id"])) for r in rows
    ]


def clear_finished_tasks(ctx: ViewerContext, cache_conn: sqlite3.Connection) -> int:
    """Delete all finished task log rows, keeping any currently running/paused task."""
    with ctx.cache_write_lock:
        cur = cache_conn.execute(
            "DELETE FROM transcription_tasks WHERE status NOT IN ('running', 'paused')"
        )
        cache_conn.commit()
        return cur.rowcount
