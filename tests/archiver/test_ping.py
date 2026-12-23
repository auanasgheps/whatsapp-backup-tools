"""Tests for wab_archiver.ping (--ping-url). No real network access."""

import email.message
import http.client
import logging
import urllib.error
import urllib.request
from unittest.mock import MagicMock, patch

import pytest
import wab_archiver.main as wa
from wab_archiver import ping

URL = "http://kuma.example.com:3001/api/push/TOKEN"
HC_URL = "https://hc.example.com/ping/00000000-0000-0000-0000-000000000000"


class TestBuildUrl:
    def test_uptime_kuma_success(self):
        assert ping.build_url(URL, 0, "uptime-kuma") == f"{URL}?status=up&msg=OK"

    def test_uptime_kuma_failure_carries_exit_code(self):
        assert ping.build_url(URL, 2, "uptime-kuma") == f"{URL}?status=down&msg=wab-archiver+exit+2"

    def test_uptime_kuma_existing_query_kept(self):
        assert ping.build_url(f"{URL}?ping=", 0, "uptime-kuma") == f"{URL}?ping=&status=up&msg=OK"

    def test_uptime_kuma_upserts_status_and_msg_without_duplicates(self):
        existing = f"{URL}?status=up&msg=OK&ping="
        assert (
            ping.build_url(existing, 2, "uptime-kuma")
            == f"{URL}?ping=&status=down&msg=wab-archiver+exit+2"
        )

    @pytest.mark.parametrize(
        "url",
        [
            "http://kuma.example.com/api/push/TOK EN",
            "http://kuma.example.com/api/push/TOKEN\r\nX-Injected: 1",
            " http://kuma.example.com/api/push/TOKEN",
            "http://kuma.example.com/api/push/TOKEN\x00",
            "http://kuma.example.com/api/push/TOKEN\x7f",
        ],
    )
    def test_whitespace_and_control_chars_rejected(self, url):
        with pytest.raises(ValueError, match="whitespace or control"):
            ping.validate_url(url)

    def test_healthchecks_success(self):
        assert ping.build_url(HC_URL, 0, "healthchecks") == HC_URL

    def test_healthchecks_failure_carries_exit_code(self):
        assert ping.build_url(HC_URL, 2, "healthchecks") == f"{HC_URL}/2"

    def test_healthchecks_trailing_slash_stripped_on_failure(self):
        assert ping.build_url(f"{HC_URL}/", 1, "healthchecks") == f"{HC_URL}/1"

    @pytest.mark.parametrize("code", [-1, 256])
    def test_healthchecks_out_of_range_exit_code_uses_fail(self, code):
        assert ping.build_url(HC_URL, code, "healthchecks") == f"{HC_URL}/fail"

    def test_healthchecks_preserves_query_on_failure(self):
        assert ping.build_url(f"{HC_URL}?rid=abc", 1, "healthchecks") == f"{HC_URL}/1?rid=abc"

    @pytest.mark.parametrize("url", ["file:///etc/passwd", "kuma.example.com/push", "https://", ""])
    def test_invalid_url_rejected(self, url):
        with pytest.raises(ValueError):
            ping.build_url(url, 0, "uptime-kuma")

    def test_unknown_format_rejected(self):
        with pytest.raises(ValueError, match="unsupported ping format"):
            ping.build_url(URL, 0, "unknown")


class TestExitCode:
    @pytest.mark.parametrize(
        "exc,code",
        [
            (None, 0),
            (SystemExit(None), 0),
            (SystemExit(0), 0),
            (SystemExit(2), 2),
            (SystemExit("message"), 1),
            (RuntimeError("boom"), 1),
            (KeyboardInterrupt(), 1),
        ],
    )
    def test_mapping(self, exc, code):
        assert ping.exit_code(exc) == code


class TestSend:
    def test_ok(self, logger):
        resp = MagicMock(status=200)
        resp.__enter__.return_value = resp
        with patch.object(ping._OPENER, "open", return_value=resp) as op:
            assert ping.send(URL, 0, "uptime-kuma", logger) is True
        assert op.call_args.args[0] == f"{URL}?status=up&msg=OK"
        assert op.call_args.kwargs["timeout"] == ping.TIMEOUT

    def test_healthchecks_failure(self, logger):
        resp = MagicMock(status=200)
        resp.__enter__.return_value = resp
        with patch.object(ping._OPENER, "open", return_value=resp) as op:
            assert ping.send(HC_URL, 1, "healthchecks", logger) is True
        assert op.call_args.args[0] == f"{HC_URL}/1"

    @pytest.mark.parametrize(
        "error",
        [
            OSError("unreachable"),
            urllib.error.URLError("no route"),
            TimeoutError("timed out"),
            http.client.BadStatusLine("garbage"),
        ],
    )
    def test_network_error_is_logged_not_raised(self, logger, error):
        with (
            patch.object(ping._OPENER, "open", side_effect=error) as op,
            patch("wab_archiver.ping.time.sleep"),
        ):
            assert ping.send(URL, 0, "uptime-kuma", logger) is False
        assert op.call_count == ping._MAX_RETRIES + 1

    def test_bad_url_is_logged_not_raised(self, logger):
        with patch.object(ping._OPENER, "open") as op:
            assert ping.send("ftp://example.com/push", 0, "uptime-kuma", logger) is False
        op.assert_not_called()

    @pytest.mark.parametrize("status_code", [400, 401, 403, 404])
    def test_permanent_4xx_not_retried(self, logger, status_code):
        err = urllib.error.HTTPError(
            URL, status_code, "Client Error", email.message.Message(), None
        )
        with (
            patch.object(ping._OPENER, "open", side_effect=err) as op,
            patch("wab_archiver.ping.time.sleep") as mock_sleep,
        ):
            assert ping.send(URL, 0, "uptime-kuma", logger) is False
        assert op.call_count == 1
        mock_sleep.assert_not_called()

    @pytest.mark.parametrize("status_code", [408, 429, 500, 503])
    def test_transient_http_errors_are_retried(self, logger, status_code):
        err = urllib.error.HTTPError(URL, status_code, "Transient", email.message.Message(), None)
        with (
            patch.object(ping._OPENER, "open", side_effect=err) as op,
            patch("wab_archiver.ping.time.sleep") as mock_sleep,
        ):
            assert ping.send(URL, 0, "uptime-kuma", logger) is False
        assert op.call_count == ping._MAX_RETRIES + 1
        assert mock_sleep.call_count == ping._MAX_RETRIES

    def test_error_logs_do_not_leak_push_token(self, caplog):
        secret_url = "https://kuma.example.com/api/push/SUPER_SECRET_TOKEN_999"
        err = urllib.error.URLError(f"failed reaching {secret_url}")
        test_logger = logging.getLogger("test_ping_sanitize")
        with (
            caplog.at_level(logging.WARNING, logger="test_ping_sanitize"),
            patch.object(ping._OPENER, "open", side_effect=err),
            patch("wab_archiver.ping.time.sleep"),
        ):
            assert ping.send(secret_url, 0, "uptime-kuma", test_logger) is False
        assert caplog.records
        for rec in caplog.records:
            assert "SUPER_SECRET_TOKEN_999" not in rec.getMessage()

    def test_opener_restricts_handlers_and_blocks_non_http_redirects(self):
        handler_types = {type(h) for h in getattr(ping._OPENER, "handlers", ())}
        assert urllib.request.FileHandler not in handler_types
        assert urllib.request.FTPHandler not in handler_types
        assert urllib.request.DataHandler not in handler_types

        redir = ping._HttpOnlyRedirectHandler()
        req = urllib.request.Request(URL)
        hdrs = email.message.Message()
        with pytest.raises(urllib.error.URLError, match="blocked redirect"):
            redir.redirect_request(req, None, 302, "Found", hdrs, "file:///etc/passwd")
        with pytest.raises(urllib.error.URLError, match="blocked redirect"):
            redir.redirect_request(req, None, 302, "Found", hdrs, "ftp://example.com/a")

        allowed = redir.redirect_request(
            req, None, 302, "Found", hdrs, "https://kuma.example.com/api/push/NEW"
        )
        assert allowed is not None
        assert allowed.full_url == "https://kuma.example.com/api/push/NEW"


def _argv(tmp_path, *extra):
    return ["wab-archiver", "archive", "-o", str(tmp_path), "--wa-root", str(tmp_path), *extra]


def _run_main(tmp_path, *extra, run_effect=None):
    with (
        patch("sys.argv", _argv(tmp_path, *extra)),
        patch.object(wa, "run_forward_mode", side_effect=run_effect),
        patch.object(ping, "send") as send,
    ):
        wa.main()
    return send


class TestMainIntegration:
    def test_ping_up_after_success(self, tmp_path):
        send = _run_main(tmp_path, "--ping-url", URL)
        assert send.call_args.args[:3] == (URL, 0, "uptime-kuma")

    def test_ping_healthchecks_cli_flag(self, tmp_path):
        send = _run_main(tmp_path, "--ping-url", HC_URL, "--ping-format", "healthchecks")
        assert send.call_args.args[:3] == (HC_URL, 0, "healthchecks")

    def test_ping_down_on_exit_code_and_exit_propagates(self, tmp_path):
        with (
            patch("sys.argv", _argv(tmp_path, "--ping-url", URL)),
            patch.object(wa, "run_forward_mode", side_effect=SystemExit(2)),
            patch.object(ping, "send") as send,
            pytest.raises(SystemExit) as exc,
        ):
            wa.main()
        assert exc.value.code == 2
        assert send.call_args.args[:3] == (URL, 2, "uptime-kuma")

    def test_ping_down_on_crash_and_error_propagates(self, tmp_path):
        with (
            patch("sys.argv", _argv(tmp_path, "--ping-url", URL)),
            patch.object(wa, "run_forward_mode", side_effect=RuntimeError("boom")),
            patch.object(ping, "send") as send,
            pytest.raises(RuntimeError),
        ):
            wa.main()
        assert send.call_args.args[:3] == (URL, 1, "uptime-kuma")

    def test_no_ping_without_url(self, tmp_path):
        send = _run_main(tmp_path)
        send.assert_not_called()

    def test_no_ping_on_dry_run(self, tmp_path):
        send = _run_main(tmp_path, "--ping-url", URL, "--dry-run")
        send.assert_not_called()

    def test_ping_url_from_config(self, tmp_path):
        cfg = tmp_path / "config.toml"
        cfg.write_text(
            f'output = "{tmp_path.as_posix()}"\n'
            f'wa_root = "{tmp_path.as_posix()}"\n'
            f'ping_url = "{HC_URL}"\n'
            'ping_format = "healthchecks"\n',
            encoding="utf-8",
        )
        with (
            patch("sys.argv", ["wab-archiver", "archive", "--config", str(cfg)]),
            patch.object(wa, "run_forward_mode"),
            patch.object(ping, "send") as send,
        ):
            wa.main()
        assert send.call_args.args[:3] == (HC_URL, 0, "healthchecks")

    @pytest.mark.parametrize("bad_url", ["file:///etc/passwd", "kuma.example.com/push", "https://"])
    def test_invalid_ping_url_fails_fast(self, tmp_path, bad_url):
        with (
            patch("sys.argv", _argv(tmp_path, "--ping-url", bad_url)),
            pytest.raises(SystemExit) as exc,
        ):
            wa.parse_args()
        assert exc.value.code == 2

    def test_invalid_ping_format_in_config_fails_fast(self, tmp_path):
        cfg = tmp_path / "config.toml"
        cfg.write_text(
            f'output = "{tmp_path.as_posix()}"\n'
            f'wa_root = "{tmp_path.as_posix()}"\n'
            f'ping_url = "{URL}"\n'
            'ping_format = "invalid"\n',
            encoding="utf-8",
        )
        with (
            patch("sys.argv", ["wab-archiver", "archive", "--config", str(cfg)]),
            pytest.raises(SystemExit) as exc,
        ):
            wa.parse_args()
        assert exc.value.code == 2
