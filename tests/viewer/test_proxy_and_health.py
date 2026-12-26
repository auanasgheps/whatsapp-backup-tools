"""Tests for GET /api/health, opt-in ProxyFix handling, and loopback detection."""

from __future__ import annotations

import pytest
from flask import g, jsonify, request
from tests.conftest import make_android_db, make_archive_db, seed_android_db
from wab_viewer import main as viewer


@pytest.fixture
def make_app(tmp_path):
    wa_conn = make_android_db(tmp_path / "msgstore.db")
    archive_conn = make_archive_db(tmp_path / ".wa_media_archiver.db")
    seed_android_db(wa_conn, archive_conn)
    wa_conn.close()
    archive_conn.close()

    def _make(
        base_path: str = "",
        trust_proxy: int = 0,
        auth_header: str = "",
        auth_login_url: str = "",
        auth_trusted_proxies: str = "",
    ):
        app = viewer.create_app(
            tmp_path,
            rescan=False,
            base_path=base_path,
            trust_proxy=trust_proxy,
            auth_header=auth_header,
            auth_login_url=auth_login_url,
            auth_trusted_proxies=auth_trusted_proxies,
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
                    "remote_user": getattr(g, "remote_user", None),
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
    monkeypatch.setattr(
        viewer, "create_app", lambda *a, **kw: SimpleNamespace(config={"AUTH_CONFIG": None})
    )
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


# ---------------------------------------------------------------------------
# External forward-auth guard & IdP redirects
# ---------------------------------------------------------------------------


def test_auth_disabled_by_default_allows_requests(make_app):
    client = make_app().test_client()
    assert client.get("/").status_code == 200
    assert client.get("/api/chats").status_code == 200


def test_auth_browser_navigation_redirects_to_static_login_url(make_app):
    client = make_app(auth_login_url="https://wa.example.com/").test_client()
    resp = client.get("/")
    assert resp.status_code == 302
    assert resp.headers["Location"] == "https://wa.example.com/"
    assert resp.headers["Cache-Control"] == "no-store"


def test_auth_login_url_only_defaults_header_to_remote_user(make_app):
    client = make_app(auth_login_url="https://auth.example.com/login").test_client()
    assert client.get("/").status_code == 302

    authed = client.get("/_test/request-meta", headers={"Remote-User": "alice"})
    assert authed.status_code == 200
    assert authed.get_json()["remote_user"] == "alice"


def test_auth_placeholder_url_expands_with_proxy_fix_and_base_path(make_app):
    client = make_app(
        base_path="/whatsapp",
        trust_proxy=1,
        auth_login_url="https://auth.example.com/?rd={url}",
    ).test_client()
    resp = client.get(
        "/whatsapp/",
        headers={
            "X-Forwarded-Proto": "https",
            "X-Forwarded-Host": "wa.example.com",
        },
    )
    assert resp.status_code == 302
    assert (
        resp.headers["Location"]
        == "https://auth.example.com/?rd=https%3A%2F%2Fwa.example.com%2Fwhatsapp%2F"
    )
    assert resp.headers["Cache-Control"] == "no-store"


def test_auth_custom_header_and_whitespace_rejection(make_app):
    client = make_app(
        auth_header="Cf-Access-Authenticated-User-Email",
        auth_login_url="https://wa.example.com/",
    ).test_client()

    # Wrong header and whitespace-only header must be rejected
    assert client.get("/", headers={"Remote-User": "alice"}).status_code == 302
    assert client.get("/", headers={"Cf-Access-Authenticated-User-Email": "   "}).status_code == 302

    resp = client.get(
        "/_test/request-meta",
        headers={"Cf-Access-Authenticated-User-Email": "alice@example.com"},
    )
    assert resp.status_code == 200
    assert resp.get_json()["remote_user"] == "alice@example.com"


def test_auth_exempts_health_endpoint_root_and_base_path(make_app):
    root_client = make_app(auth_login_url="https://auth.example.com/").test_client()
    resp = root_client.get("/api/health")
    assert resp.status_code == 200
    assert resp.get_json() == {"status": "ok"}

    prefixed_client = make_app(
        base_path="/whatsapp", auth_login_url="https://auth.example.com/"
    ).test_client()
    resp_prefixed = prefixed_client.get("/whatsapp/api/health")
    assert resp_prefixed.status_code == 200
    assert resp_prefixed.get_json() == {"status": "ok"}


@pytest.mark.parametrize(
    ("method", "path", "headers"),
    [
        ("GET", "/api/chats", {}),
        ("GET", "/media/Contacts/Alice/photo.jpg", {}),
        ("GET", "/static/app.js", {}),
        ("POST", "/api/preferences", {}),
        ("GET", "/", {"X-Requested-With": "XMLHttpRequest"}),
        ("GET", "/", {"Sec-Fetch-Dest": "empty"}),
    ],
)
def test_auth_non_navigation_returns_401_json_with_login_url(make_app, method, path, headers):
    client = make_app(auth_login_url="https://auth.example.com/login").test_client()
    resp = client.open(path, method=method, headers=headers)
    assert resp.status_code == 401
    assert resp.headers["Cache-Control"] == "no-store"
    assert resp.get_json() == {
        "error": "Authentication required",
        "login_url": "https://auth.example.com/login",
    }


def test_auth_header_without_login_url_returns_401(make_app):
    client = make_app(auth_header="Remote-User").test_client()

    browser_resp = client.get("/")
    assert browser_resp.status_code == 401
    assert browser_resp.headers["Cache-Control"] == "no-store"
    assert "Authentication required" in browser_resp.get_data(as_text=True)

    api_resp = client.get("/api/chats")
    assert api_resp.status_code == 401
    assert api_resp.get_json() == {"error": "Authentication required"}


def test_auth_root_relative_login_url_allowed(make_app):
    client = make_app(auth_login_url="/oauth2/start?rd={url}").test_client()
    resp = client.get("/")
    assert resp.status_code == 302
    assert resp.headers["Location"].startswith("/oauth2/start?rd=")


def test_auth_authenticated_api_chats_and_vary_header(make_app):
    client = make_app(auth_login_url="https://wa.example.com/").test_client()
    resp = client.get("/api/chats", headers={"Remote-User": "alice"})
    assert resp.status_code == 200
    assert "Remote-User" in resp.headers.get("Vary", "")

    health = client.get("/api/health")
    assert health.status_code == 200
    assert "Remote-User" not in health.headers.get("Vary", "")


def test_auth_trusted_proxies_blocks_spoofed_headers_even_with_proxy_fix(make_app):
    client = make_app(
        trust_proxy=1,
        auth_login_url="https://wa.example.com/",
        auth_trusted_proxies="172.18.0.0/16,::1",
    ).test_client()

    # Attacker on LAN connects directly to exposed port and spoofs both X-Forwarded-For and Remote-User
    spoofed_browser = client.get(
        "/",
        headers={"Remote-User": "admin", "X-Forwarded-For": "172.18.0.2"},
        environ_base={"REMOTE_ADDR": "192.168.1.99"},
    )
    assert spoofed_browser.status_code == 302
    assert spoofed_browser.headers["Location"] == "https://wa.example.com/"

    spoofed_api = client.get(
        "/api/chats",
        headers={"Remote-User": "admin", "X-Forwarded-For": "172.18.0.2"},
        environ_base={"REMOTE_ADDR": "192.168.1.99"},
    )
    assert spoofed_api.status_code == 401
    assert spoofed_api.get_json() == {
        "error": "Authentication required",
        "login_url": "https://wa.example.com/",
    }

    # Genuine reverse proxy in 172.18.0.0/16 forwarding a public client IP succeeds
    proxied = client.get(
        "/_test/request-meta",
        headers={
            "Remote-User": "alice",
            "X-Forwarded-For": "203.0.113.10",
            "X-Forwarded-Proto": "https",
        },
        environ_base={"REMOTE_ADDR": "172.18.0.2"},
    )
    assert proxied.status_code == 200
    data = proxied.get_json()
    assert data["remote_user"] == "alice"
    assert data["remote_addr"] == "203.0.113.10"
    assert data["scheme"] == "https"


@pytest.mark.parametrize("peer_ip", ["::ffff:172.18.0.5", "::1"])
def test_auth_trusted_proxies_accepts_ipv4_mapped_and_ipv6(make_app, peer_ip):
    client = make_app(
        auth_header="Remote-User",
        auth_trusted_proxies="172.18.0.0/16,::1",
    ).test_client()
    resp = client.get(
        "/api/chats",
        headers={"Remote-User": "alice"},
        environ_base={"REMOTE_ADDR": peer_ip},
    )
    assert resp.status_code == 200


def test_startup_notice_with_auth_enabled(monkeypatch, capsys, tmp_path):
    from types import SimpleNamespace

    from wab_viewer.auth import validate_auth_config

    fake_args = SimpleNamespace(
        output_root=str(tmp_path),
        port=5000,
        host="0.0.0.0",
        no_browser=True,
        rescan=False,
        base_path="",
        trust_proxy=0,
        auth_header="",
        auth_login_url="https://auth.example.com/?rd={url}",
        auth_trusted_proxies="172.18.0.0/16",
        verbose=False,
    )
    cfg = validate_auth_config(
        fake_args.auth_header, fake_args.auth_login_url, fake_args.auth_trusted_proxies
    )
    monkeypatch.setattr(viewer, "parse_args", lambda: fake_args)
    monkeypatch.setattr(viewer, "validate_output_root", lambda _p: None)
    monkeypatch.setattr(
        viewer, "create_app", lambda *a, **kw: SimpleNamespace(config={"AUTH_CONFIG": cfg})
    )
    monkeypatch.setattr(viewer, "waitress", SimpleNamespace(serve=lambda *a, **kw: None))

    viewer.main()
    out = capsys.readouterr().out
    assert "no built-in authentication" not in out
    assert "External auth guard enabled (header: Remote-User" in out
    assert "trusted proxies: 172.18.0.0/16" in out
    assert "--auth-login-url contains {url} while --trust-proxy is 0" in out
