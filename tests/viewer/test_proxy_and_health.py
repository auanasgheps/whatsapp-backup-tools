"""Tests for GET /api/health, opt-in ProxyFix handling, and loopback detection."""

from __future__ import annotations

import pytest
from flask import jsonify, request
from tests.conftest import make_android_db, make_archive_db, seed_android_db
from wab_viewer import main as viewer


@pytest.fixture
def make_app(tmp_path):
    wa_conn = make_android_db(tmp_path / "msgstore.db")
    archive_conn = make_archive_db(tmp_path / ".wa_media_archiver.db")
    seed_android_db(wa_conn, archive_conn)
    wa_conn.close()
    archive_conn.close()

    def _make(base_path: str = "", trust_proxy: int = 0):
        app = viewer.create_app(
            tmp_path,
            rescan=False,
            base_path=base_path,
            trust_proxy=trust_proxy,
        )
        app.config["TESTING"] = True

        @app.route("/_test/request-meta")
        def _request_meta():
            return jsonify(
                {
                    "scheme": request.scheme,
                    "host": request.host,
                    "remote_addr": request.remote_addr,
                    "script_root": request.script_root,
                }
            )

        return app

    return _make


def test_health_endpoint_root(make_app):
    client = make_app().test_client()
    resp = client.get("/api/health")
    assert resp.status_code == 200
    assert resp.get_json() == {"status": "ok"}


def test_health_endpoint_under_base_path(make_app):
    client = make_app(base_path="/whatsapp").test_client()
    resp = client.get("/whatsapp/api/health")
    assert resp.status_code == 200
    assert resp.get_json() == {"status": "ok"}


def test_proxy_headers_ignored_when_trust_proxy_disabled(make_app):
    client = make_app(trust_proxy=0).test_client()
    resp = client.get(
        "/_test/request-meta",
        headers={
            "X-Forwarded-Proto": "https",
            "X-Forwarded-Host": "wa.example.com",
            "X-Forwarded-For": "203.0.113.10",
        },
        environ_base={"REMOTE_ADDR": "10.0.0.2"},
    )
    data = resp.get_json()
    assert data["scheme"] == "http"
    assert data["host"] == "localhost"
    assert data["remote_addr"] == "10.0.0.2"


def test_proxy_headers_honored_when_trust_proxy_enabled(make_app):
    client = make_app(trust_proxy=1).test_client()
    resp = client.get(
        "/_test/request-meta",
        headers={
            "X-Forwarded-Proto": "https",
            "X-Forwarded-Host": "wa.example.com",
            "X-Forwarded-For": "203.0.113.10",
        },
        environ_base={"REMOTE_ADDR": "10.0.0.2"},
    )
    data = resp.get_json()
    assert data["scheme"] == "https"
    assert data["host"] == "wa.example.com"
    assert data["remote_addr"] == "203.0.113.10"


def test_forwarded_prefix_ignored_with_base_path(make_app):
    client = make_app(base_path="/whatsapp", trust_proxy=1).test_client()
    resp = client.get(
        "/whatsapp/_test/request-meta",
        headers={
            "X-Forwarded-Proto": "https",
            "X-Forwarded-Host": "wa.example.com",
            "X-Forwarded-Prefix": "/evil-prefix",
        },
    )
    assert resp.status_code == 200
    data = resp.get_json()
    assert data["scheme"] == "https"
    assert data["host"] == "wa.example.com"
    assert data["script_root"] == "/whatsapp"


def test_proxy_headers_multi_hop_trust_proxy(make_app):
    client = make_app(trust_proxy=2).test_client()
    resp = client.get(
        "/_test/request-meta",
        headers={
            "X-Forwarded-Proto": "https, http",
            "X-Forwarded-Host": "wa.example.com, internal.local",
            "X-Forwarded-For": "198.51.100.7, 203.0.113.10",
        },
        environ_base={"REMOTE_ADDR": "10.0.0.2"},
    )
    data = resp.get_json()
    assert data["scheme"] == "https"
    assert data["host"] == "wa.example.com"
    assert data["remote_addr"] == "198.51.100.7"


def test_create_app_rejects_negative_trust_proxy(tmp_path):
    with pytest.raises(ValueError, match="non-negative"):
        viewer.create_app(tmp_path, trust_proxy=-1)


@pytest.mark.parametrize(
    ("host", "trust_proxy", "expect_notice"),
    [
        ("0.0.0.0", 0, True),
        ("0.0.0.0", 1, False),
        ("127.0.0.1", 0, False),
    ],
)
def test_startup_notice_for_non_loopback_host(
    monkeypatch, capsys, tmp_path, host, trust_proxy, expect_notice
):
    from types import SimpleNamespace
    from unittest.mock import MagicMock

    fake_args = SimpleNamespace(
        output_root=str(tmp_path),
        port=5000,
        host=host,
        no_browser=True,
        rescan=False,
        base_path="",
        trust_proxy=trust_proxy,
        verbose=False,
    )
    monkeypatch.setattr(viewer, "parse_args", lambda: fake_args)
    monkeypatch.setattr(viewer, "validate_output_root", lambda _p: None)
    monkeypatch.setattr(viewer, "create_app", lambda *a, **kw: MagicMock())
    monkeypatch.setattr(viewer, "waitress", SimpleNamespace(serve=lambda *a, **kw: None))

    viewer.main()
    out = capsys.readouterr().out
    assert ("no built-in authentication" in out) is expect_notice


@pytest.mark.parametrize(
    ("host", "expected"),
    [
        ("127.0.0.1", True),
        ("::1", True),
        ("localhost", True),
        ("LOCALHOST", True),
        ("0.0.0.0", False),
        ("::", False),
        ("192.168.1.10", False),
        ("example.com", False),
    ],
)
def test_is_loopback_host(host, expected):
    assert viewer.is_loopback_host(host) is expected
