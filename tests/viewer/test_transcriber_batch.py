"""Synthetic unit tests for wab_viewer.transcriber.batch background workers."""

from __future__ import annotations

import threading
import time
from pathlib import Path
from typing import Any
from unittest.mock import patch

from tests.viewer.conftest import _make_android_app
from wab_viewer.context import get_app_viewer_context
from wab_viewer.transcriber import batch
from wab_viewer.transcriber.config import TranscriptionError


def _create_task_row(ctx: Any, *, mode: str = "transcribe", total: int = 1) -> int:
    now_ms = int(time.time() * 1000)
    conn = ctx.get_cache()
    cur = conn.execute(
        """
        INSERT INTO transcription_tasks
        (trigger, mode, chat_id, chat_type, chat_name, status, total,
         completed, failed, skipped_missing, started_at)
        VALUES ('manual', ?, '123456789', 'contact', 'Alice', 'running', ?, 0, 0, 0, ?)
        """,
        (mode, total, now_ms),
    )
    conn.commit()
    return int(cur.lastrowid)


def _reset_vt_state(ctx: Any, total: int) -> None:
    with ctx.vt_lock:
        ctx.vt_state.update(
            {
                "running": True,
                "paused": False,
                "cancel_requested": False,
                "total": total,
                "processed": 0,
                "completed": 0,
                "failed": 0,
                "skipped_missing": 0,
                "aborted_reason": None,
                "recent_results": [],
                "active_stream": None,
            }
        )
        ctx.vt_pause_event.set()


def test_wait_if_paused_resumes_and_updates_task_status(tmp_path: Path) -> None:
    app = _make_android_app(tmp_path)
    ctx = get_app_viewer_context(app)
    task_id = _create_task_row(ctx, total=1)
    _reset_vt_state(ctx, total=1)

    with ctx.vt_lock:
        ctx.vt_state["paused"] = True
        ctx.vt_pause_event.clear()

    def _resume_soon() -> None:
        time.sleep(0.05)
        with ctx.vt_lock:
            ctx.vt_state["paused"] = False
            ctx.vt_pause_event.set()

    t = threading.Thread(target=_resume_soon, daemon=True)
    t.start()
    cancelled = batch._wait_if_paused(ctx, ctx.get_cache(), task_id)
    t.join(timeout=2.0)

    assert cancelled is False
    status = (
        ctx.get_cache()
        .execute("SELECT status FROM transcription_tasks WHERE id = ?", (task_id,))
        .fetchone()[0]
    )
    assert status == "running"


def test_transcription_batch_cancel_window_missing_and_streaming(tmp_path: Path) -> None:
    app = _make_android_app(tmp_path)
    ctx = get_app_viewer_context(app)

    # 1. Cancelled while paused
    t_cancel = _create_task_row(ctx, total=1)
    _reset_vt_state(ctx, total=1)
    with ctx.vt_lock:
        ctx.vt_state["paused"] = True
        ctx.vt_state["cancel_requested"] = True
    batch.run_chat_transcription_batch(
        ctx,
        "123456789",
        "contact",
        [{"msg_id": 1, "archive_path": "a.opus", "timestamp_ms": 1000}],
        False,
        task_id=t_cancel,
    )
    row = (
        ctx.get_cache()
        .execute("SELECT status, error_msg FROM transcription_tasks WHERE id = ?", (t_cancel,))
        .fetchone()
    )
    assert row["status"] == "cancelled"
    assert "Cancelled" in row["error_msg"]

    # 2. Outside schedule window -> partial when 1 already completed
    t_win = _create_task_row(ctx, total=1)
    _reset_vt_state(ctx, total=1)
    ctx.get_cache().execute(
        "INSERT OR REPLACE INTO user_preferences (key, value) VALUES ('vt_schedule_enabled', '1')"
    )
    ctx.get_cache().commit()
    with ctx.vt_lock:
        ctx.vt_state["completed"] = 1
    with patch.object(batch, "is_within_schedule_window", return_value=False):
        batch.run_chat_transcription_batch(
            ctx,
            "123456789",
            "contact",
            [{"msg_id": 1, "archive_path": "a.opus", "timestamp_ms": 1000}],
            False,
            task_id=t_win,
            enforce_schedule_window=True,
        )
    row_w = (
        ctx.get_cache()
        .execute("SELECT status, error_msg FROM transcription_tasks WHERE id = ?", (t_win,))
        .fetchone()
    )
    assert row_w["status"] == "partial"
    assert "schedule window" in row_w["error_msg"]

    # 3. Missing file skipped + streaming callbacks + 50-item recent_results cap
    t_mix = _create_task_row(ctx, total=2)
    _reset_vt_state(ctx, total=2)
    with ctx.vt_lock:
        ctx.vt_state["recent_results"] = [{"msg_id": i} for i in range(50)]
    ctx.get_cache().execute(
        "INSERT OR REPLACE INTO user_preferences (key, value) VALUES ('vt_stream_enabled', '1')"
    )
    ctx.get_cache().execute(
        "INSERT OR REPLACE INTO user_preferences (key, value) VALUES ('vt_schedule_enabled', '0')"
    )
    ctx.get_cache().commit()

    def _fake_core(
        *args: Any, on_stage1_text: Any = None, on_stage2_start: Any = None, **kwargs: Any
    ) -> dict[str, Any]:
        assert on_stage1_text is not None
        assert on_stage2_start is not None
        on_stage1_text("hello synthetic")
        on_stage2_start()
        return {"msg_id": kwargs["msg_id"], "status": "ok"}

    with (
        patch.object(ctx, "is_vt_msg_displayed", return_value=True),
        patch.object(
            batch,
            "resolve_audio_disk_path",
            side_effect=[None, tmp_path / "voice.opus"],
        ),
        patch.object(batch, "_transcribe_single_core", side_effect=_fake_core),
    ):
        batch.run_chat_transcription_batch(
            ctx,
            "123456789",
            "contact",
            [
                {"msg_id": 10, "archive_path": "missing.opus", "timestamp_ms": 1000},
                {"msg_id": 11, "archive_path": "voice.opus", "timestamp_ms": 2000},
            ],
            False,
            task_id=t_mix,
        )
    row_m = (
        ctx.get_cache()
        .execute(
            "SELECT status, completed, skipped_missing FROM transcription_tasks WHERE id = ?",
            (t_mix,),
        )
        .fetchone()
    )
    assert row_m["status"] == "completed"
    assert row_m["completed"] == 1
    assert row_m["skipped_missing"] == 1
    assert len(ctx.vt_state["recent_results"]) == 50


def test_transcription_batch_fts_cleanup_circuit_breaker_and_crash(tmp_path: Path) -> None:
    app = _make_android_app(tmp_path)
    ctx = get_app_viewer_context(app)
    cache = ctx.get_cache()

    # Pre-seed an FTS-indexed transcription row so TranscriptionError deletes it
    cache.execute(
        """
        INSERT INTO voice_transcriptions (
            msg_id, chat_id, chat_type, archive_path, raw_text, status,
            fts_indexed, fts_text, created_at, updated_at
        ) VALUES (20, '123456789', 'contact', 'a.opus', 'old speech', 'ok', 1, 'old speech', 1700000000000, 1700000000000)
        """
    )
    cache.commit()

    # 3 consecutive connection errors trip the circuit breaker (with 50-item cap)
    t_cb = _create_task_row(ctx, total=4)
    _reset_vt_state(ctx, total=4)
    with ctx.vt_lock:
        ctx.vt_state["recent_results"] = [{"msg_id": i} for i in range(50)]

    with (
        patch.object(batch, "resolve_audio_disk_path", return_value=tmp_path / "a.opus"),
        patch.object(
            batch,
            "_transcribe_single_core",
            side_effect=TranscriptionError("stt down", is_connection_error=True),
        ),
        patch.object(batch, "delete_transcription_fts_entry") as mock_del_fts,
    ):
        batch.run_chat_transcription_batch(
            ctx,
            "123456789",
            "contact",
            [
                {"msg_id": 20 + i, "archive_path": "a.opus", "timestamp_ms": 1000 + i}
                for i in range(4)
            ],
            True,
            task_id=t_cb,
        )
    mock_del_fts.assert_called_once()
    row_cb = cache.execute(
        "SELECT status, failed, error_msg FROM transcription_tasks WHERE id = ?", (t_cb,)
    ).fetchone()
    assert row_cb["status"] == "failed"
    assert row_cb["failed"] == 3
    assert "3 consecutive server errors" in row_cb["error_msg"]
    assert len(ctx.vt_state["recent_results"]) == 50

    # Unexpected worker crash
    t_crash = _create_task_row(ctx, total=1)
    _reset_vt_state(ctx, total=1)
    with patch.object(batch, "resolve_audio_disk_path", side_effect=RuntimeError("boom")):
        batch.run_chat_transcription_batch(
            ctx,
            "123456789",
            "contact",
            [{"msg_id": 30, "archive_path": "a.opus", "timestamp_ms": 1000}],
            False,
            task_id=t_crash,
        )
    row_cr = cache.execute(
        "SELECT status, error_msg FROM transcription_tasks WHERE id = ?", (t_crash,)
    ).fetchone()
    assert row_cr["status"] == "failed"
    assert "Unexpected worker error" in row_cr["error_msg"]


def test_cleanup_batch_success_cancel_errors_and_crash(tmp_path: Path) -> None:
    app = _make_android_app(tmp_path)
    ctx = get_app_viewer_context(app)
    cache = ctx.get_cache()

    # 1. Happy path + 50-item recent_results cap
    t_ok = _create_task_row(ctx, mode="cleanup", total=1)
    _reset_vt_state(ctx, total=1)
    with ctx.vt_lock:
        ctx.vt_state["recent_results"] = [{"msg_id": i} for i in range(50)]
    with patch.object(
        batch, "_cleanup_single_core", return_value={"msg_id": 1, "cleaned_text": "Clean"}
    ):
        batch.run_chat_cleanup_batch(
            ctx,
            "123456789",
            "contact",
            [{"msg_id": 1, "timestamp_ms": 1000}],
            task_id=t_ok,
        )
    assert (
        cache.execute("SELECT status FROM transcription_tasks WHERE id = ?", (t_ok,)).fetchone()[0]
        == "completed"
    )
    assert len(ctx.vt_state["recent_results"]) == 50

    # 2. Cancelled
    t_can = _create_task_row(ctx, mode="cleanup", total=1)
    _reset_vt_state(ctx, total=1)
    with ctx.vt_lock:
        ctx.vt_state["cancel_requested"] = True
    batch.run_chat_cleanup_batch(
        ctx, "123456789", "contact", [{"msg_id": 1, "timestamp_ms": 1000}], task_id=t_can
    )
    assert (
        cache.execute("SELECT status FROM transcription_tasks WHERE id = ?", (t_can,)).fetchone()[0]
        == "cancelled"
    )

    # 3. Partial: 1 success, 1 non-connection error, 3 connection errors trip circuit breaker
    t_part = _create_task_row(ctx, mode="cleanup", total=6)
    _reset_vt_state(ctx, total=6)
    effects = [
        {"msg_id": 1, "cleaned_text": "ok"},
        TranscriptionError("bad json", is_connection_error=False),
        TranscriptionError("down 1", is_connection_error=True),
        TranscriptionError("down 2", is_connection_error=True),
        TranscriptionError("down 3", is_connection_error=True),
        {"msg_id": 6, "cleaned_text": "never reached"},
    ]
    with patch.object(batch, "_cleanup_single_core", side_effect=effects):
        batch.run_chat_cleanup_batch(
            ctx,
            "123456789",
            "contact",
            [{"msg_id": i, "timestamp_ms": 1000 + i} for i in range(1, 7)],
            task_id=t_part,
        )
    row_p = cache.execute(
        "SELECT status, completed, failed FROM transcription_tasks WHERE id = ?", (t_part,)
    ).fetchone()
    assert row_p["status"] == "partial"
    assert row_p["completed"] == 1
    assert row_p["failed"] == 4

    # 4. Unexpected crash
    t_crash = _create_task_row(ctx, mode="cleanup", total=1)
    _reset_vt_state(ctx, total=1)
    with patch.object(batch, "_cleanup_single_core", side_effect=RuntimeError("llm crash")):
        batch.run_chat_cleanup_batch(
            ctx, "123456789", "contact", [{"msg_id": 9, "timestamp_ms": 1000}], task_id=t_crash
        )
    assert (
        cache.execute("SELECT status FROM transcription_tasks WHERE id = ?", (t_crash,)).fetchone()[
            0
        ]
        == "failed"
    )
