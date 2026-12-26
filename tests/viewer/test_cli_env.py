"""Tests for wab_viewer CLI environment variable defaults."""

from unittest.mock import patch

import pytest
from wab_viewer import main as viewer


def test_wab_port_default_without_env(monkeypatch):
    monkeypatch.delenv("WAB_PORT", raising=False)
    with patch("sys.argv", ["wab-viewer", "/archive"]):
        args = viewer.parse_args()
    assert args.port == 5000
    assert args.host == "127.0.0.1"
    assert args.no_browser is False


def test_wab_port_env_var(monkeypatch):
    monkeypatch.setenv("WAB_PORT", "8080")
    with patch("sys.argv", ["wab-viewer", "/archive"]):
        args = viewer.parse_args()
    assert args.port == 8080


def test_cli_port_overrides_wab_port(monkeypatch):
    monkeypatch.setenv("WAB_PORT", "8080")
    with patch("sys.argv", ["wab-viewer", "/archive", "--port", "9090"]):
        args = viewer.parse_args()
    assert args.port == 9090


def test_invalid_wab_port_exits(monkeypatch):
    monkeypatch.setenv("WAB_PORT", "not-a-number")
    with patch("sys.argv", ["wab-viewer", "/archive"]):
        with pytest.raises(SystemExit):
            viewer.parse_args()


def test_wab_trust_proxy_default_without_env(monkeypatch):
    monkeypatch.delenv("WAB_TRUST_PROXY", raising=False)
    with patch("sys.argv", ["wab-viewer", "/archive"]):
        args = viewer.parse_args()
    assert args.trust_proxy == 0


def test_wab_trust_proxy_env_var(monkeypatch):
    monkeypatch.setenv("WAB_TRUST_PROXY", "2")
    with patch("sys.argv", ["wab-viewer", "/archive"]):
        args = viewer.parse_args()
    assert args.trust_proxy == 2


def test_cli_trust_proxy_overrides_env(monkeypatch):
    monkeypatch.setenv("WAB_TRUST_PROXY", "1")
    with patch("sys.argv", ["wab-viewer", "/archive", "--trust-proxy", "3"]):
        args = viewer.parse_args()
    assert args.trust_proxy == 3


@pytest.mark.parametrize("raw", ["not-a-number", "-1"])
def test_invalid_wab_trust_proxy_exits(monkeypatch, raw):
    monkeypatch.setenv("WAB_TRUST_PROXY", raw)
    with patch("sys.argv", ["wab-viewer", "/archive"]):
        with pytest.raises(SystemExit):
            viewer.parse_args()


def test_negative_cli_trust_proxy_exits(monkeypatch):
    monkeypatch.delenv("WAB_TRUST_PROXY", raising=False)
    with patch("sys.argv", ["wab-viewer", "/archive", "--trust-proxy", "-2"]):
        with pytest.raises(SystemExit):
            viewer.parse_args()


def test_wab_auth_defaults_without_env(monkeypatch):
    monkeypatch.delenv("WAB_AUTH_HEADER", raising=False)
    monkeypatch.delenv("WAB_AUTH_LOGIN_URL", raising=False)
    monkeypatch.delenv("WAB_AUTH_TRUSTED_PROXIES", raising=False)
    with patch("sys.argv", ["wab-viewer", "/archive"]):
        args = viewer.parse_args()
    assert args.auth_header == ""
    assert args.auth_login_url == ""
    assert args.auth_trusted_proxies == ""


def test_wab_auth_env_vars(monkeypatch):
    monkeypatch.setenv("WAB_AUTH_HEADER", "X-Forwarded-User")
    monkeypatch.setenv("WAB_AUTH_LOGIN_URL", "https://auth.example.com/?rd={url}")
    monkeypatch.setenv("WAB_AUTH_TRUSTED_PROXIES", "127.0.0.1,172.18.0.0/16")
    with patch("sys.argv", ["wab-viewer", "/archive"]):
        args = viewer.parse_args()
    assert args.auth_header == "X-Forwarded-User"
    assert args.auth_login_url == "https://auth.example.com/?rd={url}"
    assert args.auth_trusted_proxies == "127.0.0.1,172.18.0.0/16"


def test_cli_auth_flags_override_env(monkeypatch):
    monkeypatch.setenv("WAB_AUTH_HEADER", "X-Forwarded-User")
    monkeypatch.setenv("WAB_AUTH_LOGIN_URL", "https://old.example.com/")
    monkeypatch.setenv("WAB_AUTH_TRUSTED_PROXIES", "10.0.0.1")
    with patch(
        "sys.argv",
        [
            "wab-viewer",
            "/archive",
            "--auth-header",
            "Remote-User",
            "--auth-login-url",
            "https://new.example.com/",
            "--auth-trusted-proxies",
            "172.18.0.0/16",
        ],
    ):
        args = viewer.parse_args()
    assert args.auth_header == "Remote-User"
    assert args.auth_login_url == "https://new.example.com/"
    assert args.auth_trusted_proxies == "172.18.0.0/16"


@pytest.mark.parametrize("bad_header", ["Bad Header", "Header:Value", "Remote-User\r\nX-Evil: 1"])
def test_invalid_wab_auth_header_exits(monkeypatch, bad_header):
    monkeypatch.setenv("WAB_AUTH_HEADER", bad_header)
    monkeypatch.delenv("WAB_AUTH_LOGIN_URL", raising=False)
    monkeypatch.delenv("WAB_AUTH_TRUSTED_PROXIES", raising=False)
    with patch("sys.argv", ["wab-viewer", "/archive"]):
        with pytest.raises(SystemExit):
            viewer.parse_args()


@pytest.mark.parametrize(
    "bad_url",
    [
        "javascript:alert(1)",
        "//evil.example.com/login",
        "/\\evil.example.com/login",
        "ftp://auth.example.com/login",
        "not-a-url",
        "{url}",
        "https://{url}/login",
        "https://auth.example.com/\r\nX-Injected: 1",
    ],
)
def test_invalid_wab_auth_login_url_exits(monkeypatch, bad_url):
    monkeypatch.delenv("WAB_AUTH_HEADER", raising=False)
    monkeypatch.setenv("WAB_AUTH_LOGIN_URL", bad_url)
    monkeypatch.delenv("WAB_AUTH_TRUSTED_PROXIES", raising=False)
    with patch("sys.argv", ["wab-viewer", "/archive"]):
        with pytest.raises(SystemExit):
            viewer.parse_args()


@pytest.mark.parametrize("bad_proxies", ["not-an-ip", "172.18.0.1,,10.0.0.1", "999.0.0.1/24"])
def test_invalid_wab_auth_trusted_proxies_exits(monkeypatch, bad_proxies):
    monkeypatch.setenv("WAB_AUTH_HEADER", "Remote-User")
    monkeypatch.delenv("WAB_AUTH_LOGIN_URL", raising=False)
    monkeypatch.setenv("WAB_AUTH_TRUSTED_PROXIES", bad_proxies)
    with patch("sys.argv", ["wab-viewer", "/archive"]):
        with pytest.raises(SystemExit):
            viewer.parse_args()


def test_trusted_proxies_without_auth_enabled_exits(monkeypatch):
    monkeypatch.delenv("WAB_AUTH_HEADER", raising=False)
    monkeypatch.delenv("WAB_AUTH_LOGIN_URL", raising=False)
    monkeypatch.setenv("WAB_AUTH_TRUSTED_PROXIES", "172.18.0.0/16")
    with patch("sys.argv", ["wab-viewer", "/archive"]):
        with pytest.raises(SystemExit):
            viewer.parse_args()
