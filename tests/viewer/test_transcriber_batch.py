"""Synthetic unit tests for wab_viewer.transcriber.batch background workers."""

from __future__ import annotations

import threading
import time
from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest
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


def _setup_viewer(tmp_path: Path) -> tuple[Any, Any]:
    app = _make_android_app(tmp_path)
    return app, get_app_viewer_context(app)


class TestTranscriptionAuditFixes:
    """Regression tests for transcriber worker and route audit findings."""

    def test_batch_connect_and_finalize_errors_still_clear_running(self, tmp_path):
        _app, ctx = _setup_viewer(tmp_path)
        _reset_vt_state(ctx, total=1)
        with patch("wab_viewer.transcriber.batch.sqlite3.connect", side_effect=OSError("no db")):
            batch.run_chat_transcription_batch(
                ctx, "123456789", "contact", [{"msg_id": 1, "archive_path": "a.opus"}], False
            )
        assert ctx.vt_state["running"] is False

        t_id = _create_task_row(ctx, mode="transcribe", total=1)
        _reset_vt_state(ctx, total=1)
        with (
            patch.object(batch, "finalize_task_entry", side_effect=RuntimeError("fin boom")),
            patch.object(batch, "resolve_audio_disk_path", return_value=tmp_path / "a.opus"),
            patch.object(batch, "_transcribe_single_core", return_value={"msg_id": 1}),
        ):
            batch.run_chat_transcription_batch(
                ctx,
                "123456789",
                "contact",
                [{"msg_id": 1, "archive_path": "a.opus", "timestamp_ms": 1000}],
                False,
                task_id=t_id,
            )
        assert ctx.vt_state["running"] is False

        _reset_vt_state(ctx, total=1)
        with patch("wab_viewer.transcriber.batch.sqlite3.connect", side_effect=OSError("no db")):
            batch.run_chat_cleanup_batch(
                ctx, "123456789", "contact", [{"msg_id": 1, "timestamp_ms": 1000}]
            )
        assert ctx.vt_state["running"] is False

    def test_overwrite_connection_error_preserves_done_row_and_fts(self, tmp_path):
        _app, ctx = _setup_viewer(tmp_path)
        cache = ctx.get_cache()
        cache.execute(
            "INSERT INTO voice_transcriptions "
            "(msg_id, chat_id, chat_type, archive_path, status, raw_text, cleaned_text, fts_indexed, fts_text, created_at, updated_at) "
            "VALUES (77, '123456789', 'contact', 'Media/77.opus', 'done', 'keep this text', NULL, 1, 'keep this text', 1700000000, 1700000000)"
        )
        cache.execute(
            "INSERT INTO message_index_fts (rowid, text_body) VALUES (77, 'keep this text')"
        )
        cache.commit()

        _reset_vt_state(ctx, total=1)
        with (
            patch.object(batch, "resolve_audio_disk_path", return_value=tmp_path / "77.opus"),
            patch.object(
                batch,
                "_transcribe_single_core",
                side_effect=TranscriptionError("timeout", is_connection_error=True),
            ),
        ):
            batch.run_chat_transcription_batch(
                ctx,
                "123456789",
                "contact",
                [{"msg_id": 77, "archive_path": "Media/77.opus", "timestamp_ms": 1000}],
                overwrite=True,
            )

        row = cache.execute(
            "SELECT status, raw_text, fts_indexed FROM voice_transcriptions WHERE msg_id = 77"
        ).fetchone()
        assert row["status"] == "done"
        assert row["raw_text"] == "keep this text"
        assert row["fts_indexed"] == 1
        hits = cache.execute(
            "SELECT COUNT(*) FROM message_index_fts WHERE message_index_fts MATCH 'keep'"
        ).fetchone()[0]
        assert hits == 1

    def test_retry_failed_worker_releases_sweep_on_open_error(self, tmp_path):
        from wab_viewer.routes.transcription import tasks as tasks_route
        from wab_viewer.transcription_scheduler import reserve_vt_sweep

        _app, ctx = _setup_viewer(tmp_path)
        assert reserve_vt_sweep(ctx, "retry") is True
        with patch.object(
            tasks_route, "open_worker_cache_conn", side_effect=RuntimeError("open boom")
        ):
            with pytest.raises(RuntimeError, match="open boom"):
                tasks_route._run_retry_failed_worker(ctx, [("123456789", "contact", "Alice")])
        assert ctx.vt_state["sweep_active"] is False

    def test_start_vt_batch_state_preserves_cancel_during_active_sweep(self, tmp_path):
        from wab_viewer.transcription_scheduler import (
            claim_vt_sweep,
            release_vt_sweep,
            reserve_vt_sweep,
            start_vt_batch_state,
        )

        _app, ctx = _setup_viewer(tmp_path)
        cache = ctx.get_cache()
        assert reserve_vt_sweep(ctx, "retry") is True
        assert claim_vt_sweep(ctx, "retry") is True
        try:
            with ctx.vt_lock:
                ctx.vt_state["cancel_requested"] = True
            tid = start_vt_batch_state(
                ctx,
                cache,
                trigger="retry",
                mode="transcribe",
                chat_id="123456789",
                chat_type="contact",
                chat_name="Alice",
                total=1,
                archived_total=1,
                already_done=0,
            )
            assert tid is not None
            assert ctx.vt_state["cancel_requested"] is True
        finally:
            release_vt_sweep(ctx)

    def test_cleanup_single_core_raises_if_row_deleted_concurrently(self, tmp_path):
        from wab_viewer.transcriber import single as vt_single

        _app, ctx = _setup_viewer(tmp_path)
        cache = ctx.get_cache()
        cache.execute(
            "INSERT INTO user_preferences (key, value) VALUES ('vt_cleanup_enabled', '1'), "
            "('vt_llm_url', 'http://localhost:11434'), ('vt_llm_model', 'llama3')"
        )
        cache.execute(
            "INSERT INTO voice_transcriptions "
            "(msg_id, chat_id, chat_type, archive_path, status, raw_text, cleaned_text, fts_indexed, created_at, updated_at) "
            "VALUES (88, '123456789', 'contact', 'Media/88.opus', 'done', 'This is a long enough transcript for summary testing', NULL, 0, 1700000000, 1700000000)"
        )
        cache.commit()

        def _delete_during_llm(*args, **kwargs):
            cache.execute("DELETE FROM voice_transcriptions WHERE msg_id = 88")
            cache.commit()
            return "Short summary"

        with (
            patch.object(vt_single, "is_summarizable_transcript", return_value=True),
            patch.object(vt_single, "call_llm_cleanup", side_effect=_delete_during_llm),
            pytest.raises(TranscriptionError, match="deleted"),
        ):
            vt_single._cleanup_single_core(
                ctx,
                cache,
                msg_id=88,
                chat_id="123456789",
                chat_type="contact",
                timestamp_ms=1700000000000,
            )
        assert (
            cache.execute("SELECT COUNT(*) FROM message_index WHERE rowid = 88").fetchone()[0] == 0
        )

    def test_chat_prefs_post_validates_chat_type_and_string_fields(self, tmp_path):
        app, _ctx = _setup_viewer(tmp_path)
        app.config["TESTING"] = True
        with app.test_client() as client:
            r_type = client.post(
                "/api/transcribe/chat-prefs",
                json={"chat_id": "123456789", "chat_type": "channel"},
            )
            assert r_type.status_code == 400
            for field in ("language", "prompt", "replacements"):
                r_bad = client.post(
                    "/api/transcribe/chat-prefs",
                    json={"chat_id": "123456789", "chat_type": "contact", field: 123},
                )
                assert r_bad.status_code == 400, f"Expected 400 for {field}"

    def test_progress_uses_non_destructive_since_cursor(self, tmp_path):
        app, ctx = _setup_viewer(tmp_path)
        app.config["TESTING"] = True
        with ctx.vt_lock:
            ctx.vt_state["recent_results"] = []
            ctx.vt_state["recent_seq"] = 0
            batch._append_recent_result(
                ctx,
                {
                    "msg_id": 1,
                    "chat_id": "123456789",
                    "chat_type": "contact",
                    "raw_text": "first",
                    "status": "done",
                },
            )
            batch._append_recent_result(
                ctx,
                {
                    "msg_id": 2,
                    "chat_id": "123456789",
                    "chat_type": "contact",
                    "raw_text": "second",
                    "status": "done",
                },
            )
        with app.test_client() as client:
            p1 = client.get("/api/transcribe/progress").get_json()
            p2 = client.get("/api/transcribe/progress").get_json()
            # Reading progress must not wipe recent_results for other clients/tabs
            assert [r["msg_id"] for r in p1["recent_results"]] == [1, 2]
            assert [r["msg_id"] for r in p2["recent_results"]] == [1, 2]
            assert p1["recent_seq"] == 2
            p_since1 = client.get("/api/transcribe/progress?since=1").get_json()
            assert [r["msg_id"] for r in p_since1["recent_results"]] == [2]
            p_since2 = client.get("/api/transcribe/progress?since=2").get_json()
            assert p_since2["recent_results"] == []

    def test_stream_worker_dead_exits_sse_instead_of_hanging(self, tmp_path):
        import queue as std_queue

        from wab_viewer.routes.transcription import single as single_route

        app, ctx = _setup_viewer(tmp_path)
        cache = ctx.get_cache()
        cache.execute(
            "INSERT INTO user_preferences (key, value) VALUES "
            "('vt_enabled', '1'), ('vt_stt_url', 'http://localhost:8000'), ('vt_stream_enabled', '1')"
        )
        cache.commit()
        audio_dir = tmp_path / "Media" / "WhatsApp Voice Notes"
        audio_dir.mkdir(parents=True, exist_ok=True)
        (audio_dir / "note.opus").write_bytes(b"OggS")

        app.config["TESTING"] = True
        with (
            patch.object(
                single_route,
                "_lookup_single_audio_msg",
                return_value={
                    "media_type": "audio",
                    "archive_path": "Media/WhatsApp Voice Notes/note.opus",
                    "timestamp_ms": 1700000000000,
                },
            ),
            patch.object(
                single_route,
                "open_worker_cache_conn",
                side_effect=RuntimeError("conn failed"),
            ),
            patch.object(std_queue.Queue, "get", side_effect=std_queue.Empty),
            app.test_client() as client,
        ):
            resp = client.post(
                "/api/transcribe/message",
                json={
                    "msg_id": 1,
                    "chat_id": "123456789",
                    "chat_type": "contact",
                    "stream": True,
                },
            )
            body = resp.get_data(as_text=True)
        assert "event: error" in body
