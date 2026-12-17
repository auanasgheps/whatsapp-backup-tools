"""Transcription scheduling, archive-change watcher, and persistent task log."""

from __future__ import annotations

import json
import sqlite3
import threading
import time
from datetime import datetime
from typing import TYPE_CHECKING, Any

from .preserved import _query_preserved_media
from .queries.sql_builder import _ios_chat_filter, _resolve_android_chat_filter

if TYPE_CHECKING:
    from .context import ViewerContext

_DEFAULT_SCHEDULE_START = "02:00"
_DEFAULT_SCHEDULE_END = "06:00"
_DEFAULT_SCHEDULE_DAYS = (0, 1, 2, 3, 4, 5, 6)
_MAX_TASK_LOG_ROWS = 200
_SCHEDULER_POLL_INTERVAL = 60.0


def parse_hhmm(raw: str, fallback: str) -> tuple[int, int]:
    """Parse an 'HH:MM' 24-hour time string into (hour, minute), falling back safely."""
    for candidate in (raw, fallback):
        parts = (candidate or "").strip().split(":")
        if len(parts) == 2 and all(p.isdigit() for p in parts):
            hh, mm = int(parts[0]), int(parts[1])
            if 0 <= hh <= 23 and 0 <= mm <= 59:
                return hh, mm
    return 2, 0


def parse_schedule_days(raw: str | None) -> list[int]:
    """Parse comma-separated weekday indices (0=Mon..6=Sun). Empty/None defaults to all days."""
    if raw is None or not str(raw).strip():
        return list(_DEFAULT_SCHEDULE_DAYS)
    days: list[int] = []
    for part in str(raw).split(","):
        p = part.strip()
        if p.isdigit() and 0 <= int(p) <= 6:
            d = int(p)
            if d not in days:
                days.append(d)
    days.sort()
    return days


def is_within_schedule_window(cfg: dict[str, Any], now: datetime | None = None) -> bool:
    """Return True if ``now`` (local server time) falls inside the configured schedule window."""
    dt = now if now is not None else datetime.now()
    days = cfg.get("schedule_days")
    if days is None:
        days = list(_DEFAULT_SCHEDULE_DAYS)
    if not days:
        return False

    start_h, start_m = parse_hhmm(str(cfg.get("schedule_start") or ""), _DEFAULT_SCHEDULE_START)
    end_h, end_m = parse_hhmm(str(cfg.get("schedule_end") or ""), _DEFAULT_SCHEDULE_END)
    start_min = start_h * 60 + start_m
    end_min = end_h * 60 + end_m
    now_min = dt.hour * 60 + dt.minute
    today = dt.weekday()

    if start_min == end_min:
        return today in days
    if start_min < end_min:
        return today in days and start_min <= now_min < end_min
    # Overnight wrap-around window (e.g. 22:00 -> 06:00)
    yesterday = (today - 1) % 7
    return (today in days and now_min >= start_min) or (yesterday in days and now_min < end_min)


def open_worker_cache_conn(ctx: ViewerContext) -> sqlite3.Connection:
    """Open an independent thread-local SQLite connection to .wa_viewer.db."""
    conn = sqlite3.connect(str(ctx.cache_db_path))
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA busy_timeout = 5000")
    conn.execute("PRAGMA synchronous = NORMAL")
    return conn


def _open_fresh_wa_conn(ctx: ViewerContext) -> sqlite3.Connection | None:
    """Open a fresh short-lived connection to the WhatsApp source DB for background workers."""
    if ctx.source_type is None or ctx.wa_db_path is None:
        return None
    from .db_cache import _ensure_jid_map_resolved

    conn = sqlite3.connect(ctx.wa_db_path)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA busy_timeout = 5000")
    conn.execute("PRAGMA cache_size = -16000")
    conn.execute("PRAGMA temp_store = MEMORY")
    conn.execute("ATTACH DATABASE ? AS arch", (str(ctx.archive_db_path),))
    if ctx.source_type == "android":
        _ensure_jid_map_resolved(conn, None)
    elif ctx.source_type == "ios":
        ctx._init_ios_connection(conn)
    return conn


def _open_fresh_preserved_conn(ctx: ViewerContext) -> sqlite3.Connection | None:
    """Open a fresh short-lived connection to preserved_messages.db if present."""
    if ctx.preserved_db_path is None or not ctx.preserved_db_path.is_file():
        return None
    conn = sqlite3.connect(str(ctx.preserved_db_path))
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA busy_timeout = 5000")
    return conn


def fetch_chat_voice_notes_with_conn(
    ctx: ViewerContext,
    wa_conn: sqlite3.Connection | None,
    pres_conn: sqlite3.Connection | None,
    chat_id: str,
    chat_type: str,
    *,
    use_chat_row_cache: bool = True,
) -> list[dict[str, Any]]:
    """Fetch all voice note messages (is_voice_note == 1) from live DB and preserved_messages.db."""
    items: list[dict[str, Any]] = []
    seen_ids: set[int] = set()

    if wa_conn is not None and ctx.source_type is not None:
        select = (
            ctx.queries.android_select if ctx.source_type == "android" else ctx.queries.ios_select
        )
        extra = (
            ctx.queries.android_filter if ctx.source_type == "android" else ctx.queries.ios_filter
        )
        if ctx.source_type == "android":
            row_cache = ctx.android_chat_row_ids_cache if use_chat_row_cache else {}
            chat_pred, chat_params = _resolve_android_chat_filter(
                wa_conn, chat_id, chat_type, row_cache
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
        for r in wa_conn.execute(sql, chat_params).fetchall():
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

    if pres_conn is not None:
        try:
            pres_rows = _query_preserved_media(
                pres_conn,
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


def resolve_chat_display_name(
    ctx: ViewerContext,
    chat_id: str,
    chat_type: str,
) -> str:
    """Resolve a human-readable display name for a chat from .wa_media_archiver.db."""
    try:
        with ctx.archive_lock:
            arch = sqlite3.connect(str(ctx.archive_db_path))
            arch.row_factory = sqlite3.Row
            arch.execute("PRAGMA busy_timeout = 5000")
            try:
                if chat_type == "group":
                    row = arch.execute(
                        "SELECT subject, folder FROM groups WHERE chat_row_id = ? LIMIT 1",
                        (chat_id,),
                    ).fetchone()
                    if row:
                        name = (row["subject"] or row["folder"] or "").strip()
                        if name:
                            return name
                else:
                    clean = "".join(ch for ch in chat_id if ch.isdigit())
                    row = arch.execute(
                        "SELECT display_name, folder FROM contacts "
                        "WHERE number = ? OR number = ? LIMIT 1",
                        (chat_id, clean),
                    ).fetchone()
                    if row:
                        name = (row["display_name"] or row["folder"] or "").strip()
                        if name:
                            return name
            finally:
                arch.close()
    except sqlite3.Error:
        pass
    return chat_id


# ---------------------------------------------------------------------------
# Persistent Task Log CRUD
# ---------------------------------------------------------------------------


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
                "cancel_requested": False,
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


# ---------------------------------------------------------------------------
# Auto-Transcribe Sweep & Background Scheduler / Archive Watcher
# ---------------------------------------------------------------------------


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
    from .transcriber import resolve_audio_disk_path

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
    from .transcriber import get_vt_config, run_chat_transcription_batch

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
    from .transcriber import get_vt_config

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
