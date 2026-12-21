"""Route and background job lifecycle tests for per-chat static export."""

from __future__ import annotations

import time
from pathlib import Path

from tests.viewer.conftest import _make_android_app


def _seed_export_route_chat(wa_conn, archive_conn, root: Path) -> None:
    wa_conn.execute("INSERT INTO jid (_id, user) VALUES (30, '5550199')")
    wa_conn.execute(
        "INSERT INTO chat (_id, jid_row_id, subject, hidden, sort_timestamp, display_message_row_id) "
        "VALUES (5, 30, NULL, 0, 1700000020000, 502)"
    )
    wa_conn.execute(
        "INSERT INTO message (_id, chat_row_id, from_me, sender_jid_row_id, timestamp, text_data, message_type) "
        "VALUES (501, 5, 0, 30, 1700000010000, 'Route test one', 0)"
    )
    wa_conn.execute(
        "INSERT INTO message (_id, chat_row_id, from_me, sender_jid_row_id, timestamp, text_data, message_type) "
        "VALUES (502, 5, 1, 30, 1700000020000, 'Route test two', 0)"
    )
    wa_conn.commit()


def test_export_estimate_and_markdown_job_flow(tmp_path: Path):
    app = _make_android_app(tmp_path, _seed_export_route_chat)
    client = app.test_client()

    est = client.get("/api/export/estimate?chat_id=5&chat_type=contact")
    assert est.status_code == 200
    est_data = est.get_json()
    assert est_data["message_count"] == 2
    assert est_data["media_count"] == 0

    start = client.post(
        "/api/export/start",
        json={"chat_id": "5", "chat_type": "contact", "format": "md"},
    )
    assert start.status_code == 200
    job_id = start.get_json()["job_id"]

    status_data = None
    for _ in range(50):
        st = client.get(f"/api/export/status/{job_id}")
        assert st.status_code == 200
        status_data = st.get_json()
        if status_data["status"] in ("ready", "error", "cancelled"):
            break
        time.sleep(0.05)

    assert status_data is not None
    assert status_data["status"] == "ready"

    dl = client.get(f"/api/export/download/{job_id}")
    assert dl.status_code == 200
    assert dl.headers.get("X-Accel-Buffering") == "no"
    body = dl.data.decode("utf-8")
    assert "Route test one" in body
    assert "Route test two" in body
    dl.close()


def test_export_invalid_requests_and_cancel(tmp_path: Path):
    app = _make_android_app(tmp_path, _seed_export_route_chat)
    client = app.test_client()

    assert client.get("/api/export/estimate").status_code == 400
    assert (
        client.post("/api/export/start", json={"chat_id": "5", "format": "pdf"}).status_code == 400
    )
    assert (
        client.post(
            "/api/export/start",
            json={"chat_id": "5", "format": "md", "start_ms": 2000, "end_ms": 1000},
        ).status_code
        == 400
    )
    assert client.get("/api/export/estimate?chat_id=5&start_ms=inf").status_code == 200
    assert client.get("/api/export/status/nonexistent").status_code == 404
    assert client.post("/api/export/cancel/nonexistent").status_code == 404


def test_export_concurrency_limit_and_late_cancel_cleanup(tmp_path: Path, monkeypatch):
    import threading

    from wab_viewer.context import get_app_viewer_context
    from wab_viewer.export import jobs as export_jobs_mod

    app = _make_android_app(tmp_path, _seed_export_route_chat)
    ctx = get_app_viewer_context(app)
    client = app.test_client()

    entered = threading.Event()
    release = threading.Event()

    def _blocking_md(c, opts, dest, progress_cb=None, cancel_check=None):
        entered.set()
        release.wait(timeout=5.0)
        dest.write_text("# Blocked\n", encoding="utf-8")
        return {"message_count": 1, "size_bytes": dest.stat().st_size}

    monkeypatch.setattr(export_jobs_mod, "_MAX_CONCURRENT_JOBS", 1)
    monkeypatch.setattr(export_jobs_mod, "export_chat_markdown", _blocking_md)

    r1 = client.post(
        "/api/export/start", json={"chat_id": "5", "chat_type": "contact", "format": "md"}
    )
    assert r1.status_code == 200
    job_id = r1.get_json()["job_id"]
    assert entered.wait(timeout=3.0)

    r2 = client.post(
        "/api/export/start", json={"chat_id": "5", "chat_type": "contact", "format": "md"}
    )
    assert r2.status_code == 429

    job = ctx.export_jobs.get_job(job_id)
    assert job is not None
    temp_dir = job.temp_dir
    assert temp_dir is not None and temp_dir.exists()

    assert client.post(f"/api/export/cancel/{job_id}").status_code == 200
    release.set()

    for _ in range(50):
        if not temp_dir.exists():
            break
        time.sleep(0.05)
    assert not temp_dir.exists()


def test_export_custom_tmp_dir_download_lease_and_reaper(tmp_path: Path, monkeypatch):
    from wab_viewer.context import get_app_viewer_context
    from wab_viewer.export import jobs as export_jobs_mod

    custom_tmp = tmp_path / "export_staging"
    monkeypatch.setenv("WAB_EXPORT_TMP_DIR", str(custom_tmp))
    monkeypatch.setattr(export_jobs_mod, "_JOB_TTL_SECONDS", 0.15)
    monkeypatch.setattr(export_jobs_mod, "_REAPER_RETRY_SECONDS", 0.05)

    app = _make_android_app(tmp_path, _seed_export_route_chat)
    ctx = get_app_viewer_context(app)
    client = app.test_client()

    start = client.post(
        "/api/export/start",
        json={"chat_id": "5", "chat_type": "contact", "format": "md"},
    )
    assert start.status_code == 200
    job_id = start.get_json()["job_id"]

    for _ in range(50):
        st = client.get(f"/api/export/status/{job_id}").get_json()
        if st["status"] == "ready":
            break
        time.sleep(0.02)

    job = ctx.export_jobs.get_job(job_id)
    assert job is not None and job.temp_dir is not None
    assert job.temp_dir.parent == custom_tmp.resolve()
    temp_dir = job.temp_dir

    # Acquire a download lease and let TTL elapse: file must remain protected while leased.
    leased = ctx.export_jobs.acquire_download(job_id)
    assert leased is not None and leased[0] == "ready"
    time.sleep(0.3)
    ctx.export_jobs.cleanup_expired()
    assert temp_dir.exists()
    assert ctx.export_jobs.get_job(job_id) is not None

    # Releasing the lease after TTL immediately reaps the expired artifact.
    ctx.export_jobs.release_download(job_id)
    assert not temp_dir.exists()
    assert ctx.export_jobs.get_job(job_id) is None

    # A second job with no download lease is reaped automatically by the background timer.
    start2 = client.post(
        "/api/export/start",
        json={"chat_id": "5", "chat_type": "contact", "format": "md"},
    )
    assert start2.status_code == 200
    job_id2 = start2.get_json()["job_id"]
    for _ in range(50):
        st2 = client.get(f"/api/export/status/{job_id2}").get_json()
        if st2["status"] == "ready":
            break
        time.sleep(0.02)

    job2 = ctx.export_jobs.get_job(job_id2)
    assert job2 is not None and job2.temp_dir is not None
    temp_dir2 = job2.temp_dir
    for _ in range(60):
        if not temp_dir2.exists():
            break
        time.sleep(0.05)
    assert not temp_dir2.exists()
