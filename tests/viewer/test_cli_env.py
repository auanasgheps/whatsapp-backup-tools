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
