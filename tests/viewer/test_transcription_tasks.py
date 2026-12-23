"""Route and worker unit tests for wab_viewer.routes.transcription.tasks."""

from __future__ import annotations

import time
from pathlib import Path
from unittest.mock import MagicMock

from tests.viewer.conftest import _make_android_app
from wab_viewer.context import get_app_viewer_context
from wab_viewer.routes.transcription import tasks as tasks_mod


def _insert_task(
    cache_conn,
    *,
    status: str,
    mode: str = "transcribe",
    chat_id: str = "10",
    chat_type: str = "contact",
    chat_name: str = "Alice",
    total: int = 2,
    failed: int = 1,
) -> int:
    now = int(time.time() * 1000)
    cur = cache_conn.execute(
        """
        INSERT INTO transcription_tasks
        (trigger, mode, chat_id, chat_type, chat_name, status, total,
         completed, failed, skipped_missing, started_at, finished_at)
        VALUES ('manual', ?, ?, ?, ?, ?, ?, 0, ?, 0, ?, ?)
        """,
        (mode, chat_id, chat_type, chat_name, status, total, failed, now, now),
    )
    cache_conn.commit()
    return int(cur.lastrowid)


def _set_vt_config(cache_conn, values: dict[str, str]) -> None:
    for key, val in values.items():
        cache_conn.execute(
            "INSERT OR REPLACE INTO user_preferences (key, value) VALUES (?, ?)",
            (f"vt_{key}", val),
        )
    cache_conn.commit()


def test_list_tasks_invalid_limit_and_status_filter(tmp_path: Path) -> None:
    """Non-integer limit falls back to 50 and status filter narrows task results."""
    app = _make_android_app(tmp_path)
    ctx = get_app_viewer_context(app)
    cache = ctx.get_cache()
    _insert_task(cache, status="failed", chat_id="10", chat_name="Alice")
    _insert_task(cache, status="completed", chat_id="11", chat_name="Bob", failed=0)

    client = app.test_client()
    resp = client.get("/api/transcribe/tasks?limit=not-a-number&status=failed")
    assert resp.status_code == 200
    data = resp.get_json()
    assert len(data["tasks"]) == 1
    assert data["tasks"][0]["chat_name"] == "Alice"
    assert data["has_failed_chats"] is True
    assert "scheduler" in data


def test_retry_task_validation_and_mode_branches(tmp_path: Path, monkeypatch) -> None:
    """Exercise 409/404/400 guards and both cleanup & transcribe retry dispatch paths."""
    app = _make_android_app(tmp_path)
    ctx = get_app_viewer_context(app)
    cache = ctx.get_cache()
    client = app.test_client()

    # Unknown task -> 404
    assert client.post("/api/transcribe/tasks/9999/retry").status_code == 404

    # Completed task -> 400 non-retryable
    completed_id = _insert_task(cache, status="completed", failed=0)
    assert client.post(f"/api/transcribe/tasks/{completed_id}/retry").status_code == 400

    # Active sweep blocks retry -> 409
    with ctx.vt_lock:
        ctx.vt_state["sweep_active"] = True
    assert client.post(f"/api/transcribe/tasks/{completed_id}/retry").status_code == 409
    with ctx.vt_lock:
        ctx.vt_state["sweep_active"] = False

    # Transcribe task disabled / missing stt_url -> 400
    tx_id = _insert_task(cache, status="failed", mode="transcribe")
    _set_vt_config(cache, {"enabled": "0", "stt_url": ""})
    assert client.post(f"/api/transcribe/tasks/{tx_id}/retry").status_code == 400
    _set_vt_config(cache, {"enabled": "1", "stt_url": ""})
    assert client.post(f"/api/transcribe/tasks/{tx_id}/retry").status_code == 400

    # Transcribe task with no pending items -> 200 total=0
    _set_vt_config(cache, {"enabled": "1", "stt_url": "http://127.0.0.1:8080"})
    monkeypatch.setattr(
        tasks_mod,
        "collect_pending_archived_for_chat",
        lambda *args, **kwargs: ([], 0, 0),
    )
    resp_empty = client.post(f"/api/transcribe/tasks/{tx_id}/retry")
    assert resp_empty.status_code == 200
    assert resp_empty.get_json()["total"] == 0

    # Transcribe task where start_vt_batch_state returns None -> 409
    monkeypatch.setattr(
        tasks_mod,
        "collect_pending_archived_for_chat",
        lambda *args, **kwargs: ([{"msg_id": 1}], 0, 1),
    )
    monkeypatch.setattr(tasks_mod, "start_vt_batch_state", lambda *args, **kwargs: None)
    assert client.post(f"/api/transcribe/tasks/{tx_id}/retry").status_code == 409

    # Cleanup task guards & happy path
    cl_id = _insert_task(cache, status="failed", mode="cleanup")
    _set_vt_config(cache, {"cleanup_enabled": "0", "llm_url": "", "llm_model": ""})
    assert client.post(f"/api/transcribe/tasks/{cl_id}/retry").status_code == 400
    _set_vt_config(cache, {"cleanup_enabled": "1", "llm_url": "", "llm_model": ""})
    assert client.post(f"/api/transcribe/tasks/{cl_id}/retry").status_code == 400

    _set_vt_config(
        cache,
        {
            "cleanup_enabled": "1",
            "llm_url": "http://127.0.0.1:11434",
            "llm_model": "synthetic-model",
        },
    )
    monkeypatch.setattr(tasks_mod, "_collect_uncleaned_chat_items", lambda *args, **kwargs: [])
    r_cl_empty = client.post(f"/api/transcribe/tasks/{cl_id}/retry")
    assert r_cl_empty.status_code == 200
    assert r_cl_empty.get_json()["total"] == 0

    monkeypatch.setattr(
        tasks_mod,
        "_collect_uncleaned_chat_items",
        lambda *args, **kwargs: [{"msg_id": 10}],
    )
    assert client.post(f"/api/transcribe/tasks/{cl_id}/retry").status_code == 409

    fake_thread = MagicMock()
    monkeypatch.setattr(tasks_mod, "start_vt_batch_state", lambda *args, **kwargs: 77)
    monkeypatch.setattr(tasks_mod.threading, "Thread", lambda *a, **kw: fake_thread)
    r_cl_ok = client.post(f"/api/transcribe/tasks/{cl_id}/retry")
    assert r_cl_ok.status_code == 200
    assert r_cl_ok.get_json() == {"ok": True, "total": 1, "task_id": 77}
    fake_thread.start.assert_called_once()


def test_run_retry_failed_worker_sequences_and_abort(tmp_path: Path, monkeypatch) -> None:
    """Worker retries pending chats, skips empty chats, honors abort/cancel, and releases sweep."""
    app = _make_android_app(tmp_path)
    ctx = get_app_viewer_context(app)

    # Early exit when sweep claim fails
    monkeypatch.setattr(tasks_mod, "claim_vt_sweep", lambda *a, **kw: False)
    tasks_mod._run_retry_failed_worker(ctx, [("10", "contact", "Alice")])

    # Real claim/release across 3 targets: empty skip, processed+aborted, unreached
    monkeypatch.setattr(tasks_mod, "claim_vt_sweep", lambda *a, **kw: True)
    released = []
    monkeypatch.setattr(tasks_mod, "release_vt_sweep", lambda c: released.append(True))

    calls = []

    def _collect(_ctx, _cache, _wa, _pres, chat_id, *_args, **_kwargs):
        if chat_id == "1":
            return [], 0, 0
        return [{"msg_id": int(chat_id)}], 0, 1

    def _run_batch(c, chat_id, *_args, **_kwargs):
        calls.append(chat_id)
        with c.vt_lock:
            c.vt_state["aborted_reason"] = "stt_unreachable"

    monkeypatch.setattr(tasks_mod, "collect_pending_archived_for_chat", _collect)
    monkeypatch.setattr(tasks_mod, "start_vt_batch_state", lambda *a, **kw: 99)
    monkeypatch.setattr(tasks_mod, "run_chat_transcription_batch", _run_batch)

    tasks_mod._run_retry_failed_worker(
        ctx,
        [("1", "contact", "Alice"), ("2", "contact", "Bob"), ("3", "contact", "Carol")],
    )
    assert calls == ["2"]
    assert released == [True]

    # Cancel requested stops before collecting any chat
    with ctx.vt_lock:
        ctx.vt_state["aborted_reason"] = None
        ctx.vt_state["cancel_requested"] = True
    calls.clear()
    tasks_mod._run_retry_failed_worker(ctx, [("2", "contact", "Bob")])
    assert calls == []


def test_retry_failed_and_run_scheduled_routes(tmp_path: Path, monkeypatch) -> None:
    """Validate disabled/missing-url/empty/dispatch/exception-release paths on sweep routes."""
    app = _make_android_app(tmp_path)
    ctx = get_app_viewer_context(app)
    cache = ctx.get_cache()
    client = app.test_client()

    # retry-failed guards
    _set_vt_config(cache, {"enabled": "0", "stt_url": ""})
    assert client.post("/api/transcribe/tasks/retry-failed").status_code == 400
    _set_vt_config(cache, {"enabled": "1", "stt_url": ""})
    assert client.post("/api/transcribe/tasks/retry-failed").status_code == 400
    _set_vt_config(cache, {"enabled": "1", "stt_url": "http://127.0.0.1:8080"})

    r_none = client.post("/api/transcribe/tasks/retry-failed")
    assert r_none.status_code == 200
    assert r_none.get_json() == {"ok": True, "queued_chats": 0}

    _insert_task(cache, status="failed", chat_id="10", chat_name="Alice")
    fake_thread = MagicMock()
    monkeypatch.setattr(tasks_mod.threading, "Thread", lambda *a, **kw: fake_thread)
    r_ok = client.post("/api/transcribe/tasks/retry-failed")
    assert r_ok.status_code == 200
    assert r_ok.get_json() == {"ok": True, "queued_chats": 1}
    fake_thread.start.assert_called_once()
    tasks_mod.release_vt_sweep(ctx)

    # Thread.start() failure releases sweep reservation
    bad_thread = MagicMock()
    bad_thread.start.side_effect = RuntimeError("thread boom")
    monkeypatch.setattr(tasks_mod.threading, "Thread", lambda *a, **kw: bad_thread)
    try:
        client.post("/api/transcribe/tasks/retry-failed")
    except RuntimeError:
        pass
    with ctx.vt_lock:
        assert ctx.vt_state.get("sweep_active") is False

    # run-scheduled guards
    _set_vt_config(cache, {"enabled": "0", "stt_url": ""})
    assert client.post("/api/transcribe/run-scheduled").status_code == 400
    _set_vt_config(cache, {"enabled": "1", "stt_url": ""})
    assert client.post("/api/transcribe/run-scheduled").status_code == 400
    _set_vt_config(cache, {"enabled": "1", "stt_url": "http://127.0.0.1:8080"})

    r_sched_empty = client.post("/api/transcribe/run-scheduled")
    assert r_sched_empty.status_code == 200
    assert r_sched_empty.get_json() == {"ok": True, "flagged_chats": 0}

    cache.execute(
        "INSERT INTO chat_transcription_prefs (chat_id, chat_type, auto_transcribe) "
        "VALUES ('10', 'contact', 1)"
    )
    cache.commit()
    sched_thread = MagicMock()
    monkeypatch.setattr(tasks_mod.threading, "Thread", lambda *a, **kw: sched_thread)
    r_sched_ok = client.post("/api/transcribe/run-scheduled")
    assert r_sched_ok.status_code == 200
    assert r_sched_ok.get_json() == {"ok": True, "flagged_chats": 1}
    sched_thread.start.assert_called_once()
