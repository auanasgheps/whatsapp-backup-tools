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
    assert client.get("/api/export/status/nonexistent").status_code == 404
    assert client.post("/api/export/cancel/nonexistent").status_code == 404
