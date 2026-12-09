"""Direct unit tests for shared.adb device-scoped helpers and transport primitives."""

from __future__ import annotations

import logging
import subprocess
from unittest.mock import MagicMock, patch

import pytest
from shared import adb


def _make_logger() -> logging.Logger:
    logger = logging.getLogger("test_shared_adb")
    logger.handlers.clear()
    logger.addHandler(logging.NullHandler())
    return logger


class TestBuildAdbCmdAndShQuote:
    def test_build_adb_cmd_with_and_without_serial(self):
        assert adb.build_adb_cmd(None, ["shell", "ls"]) == ["adb", "shell", "ls"]
        assert adb.build_adb_cmd("DEV-123", ["shell", "ls"]) == [
            "adb",
            "-s",
            "DEV-123",
            "shell",
            "ls",
        ]

    def test_sh_quote_escapes_single_quotes(self):
        assert adb.sh_quote("a'b c") == "'a'\\''b c'"


class TestResolveConnectedDevice:
    def test_single_authorized_device(self):
        logger = _make_logger()
        with patch("shared.adb._query_adb_devices", return_value=[("SER-1", "device")]):
            assert adb.resolve_connected_device(None, logger) == "SER-1"

    def test_preferred_serial_selected_among_multiple(self):
        logger = _make_logger()
        with patch(
            "shared.adb._query_adb_devices",
            return_value=[("SER-1", "device"), ("SER-2", "device")],
        ):
            assert adb.resolve_connected_device("SER-2", logger) == "SER-2"

    def test_multiple_without_preferred_raises(self):
        logger = _make_logger()
        with patch(
            "shared.adb._query_adb_devices",
            return_value=[("SER-1", "device"), ("SER-2", "device")],
        ):
            with pytest.raises(RuntimeError, match="Multiple Android devices"):
                adb.resolve_connected_device(None, logger)

    def test_preferred_missing_raises(self):
        logger = _make_logger()
        with patch("shared.adb._query_adb_devices", return_value=[("SER-1", "device")]):
            with pytest.raises(RuntimeError, match="is not connected"):
                adb.resolve_connected_device("SER-999", logger)

    def test_unauthorized_device_raises(self):
        logger = _make_logger()
        with patch("shared.adb._query_adb_devices", return_value=[("SER-1", "unauthorized")]):
            with pytest.raises(RuntimeError, match="not ready"):
                adb.resolve_connected_device(None, logger)


class TestProbeMd5AndEnumerateWhitespace:
    def test_probe_md5_binary_nonzero_returncode_raises(self):
        logger = _make_logger()
        mock_res = MagicMock(returncode=1, stdout=b"/system/bin/md5sum\n", stderr=b"not found")
        with patch("shared.adb.subprocess.run", return_value=mock_res):
            with pytest.raises(RuntimeError, match="Neither md5sum nor md5 found"):
                adb.probe_md5_binary_for_device("SER-1", logger)

    def test_probe_md5_binary_unexpected_stdout_raises(self):
        logger = _make_logger()
        mock_res = MagicMock(returncode=0, stdout=b"/system/bin/busybox\n", stderr=b"")
        with patch("shared.adb.subprocess.run", return_value=mock_res):
            with pytest.raises(RuntimeError, match="Unexpected md5 binary probe output"):
                adb.probe_md5_binary_for_device("SER-1", logger)

    def test_enumerate_remote_files_preserves_filename_whitespace(self):
        logger = _make_logger()
        stdout = (
            b"/storage/emulated/0/Media/WhatsApp Documents/trail .pdf\t42\r\n"
            b"/storage/emulated/0/Media/WhatsApp Images/ two  spaces .jpg\t108\n"
        )
        with patch("shared.adb._run_adb", return_value=MagicMock(stdout=stdout)):
            entries = adb.enumerate_remote_files_for_device(
                "/storage/emulated/0/Media", "SER-1", logger
            )
        assert entries == [
            ("/storage/emulated/0/Media/WhatsApp Documents/trail .pdf", 42),
            ("/storage/emulated/0/Media/WhatsApp Images/ two  spaces .jpg", 108),
        ]


class TestBatchMd5SdkQuotaBackupAndShellScript:
    def test_batch_remote_md5_for_device_parses_mixed_and_whitespace(self):
        logger = _make_logger()
        h1 = "0123456789abcdef0123456789abcdef"
        h2 = "fedcba9876543210fedcba9876543210"
        stdout = (
            f"/m/a .jpg\t{h1}  /m/a .jpg\n/m/missing.jpg\t\n/m/b.jpg\tMD5 (/m/b.jpg) = {h2}\n"
        ).encode()
        with patch(
            "shared.adb.run_adb_shell_script",
            return_value=subprocess.CompletedProcess(["adb"], 0, stdout, b""),
        ):
            res = adb.batch_remote_md5_for_device(
                ["/m/a .jpg", "/m/missing.jpg", "/m/b.jpg"], "md5sum", "SER-1", logger
            )
        assert res == {
            "/m/a .jpg": bytes.fromhex(h1),
            "/m/b.jpg": bytes.fromhex(h2),
        }

    def test_get_android_sdk_level_and_errors(self):
        logger = _make_logger()
        with patch("shared.adb._run_adb", return_value=MagicMock(stdout=b"34\n")):
            assert adb.get_android_sdk_level("SER-1", logger) == 34

        with patch("shared.adb._run_adb", return_value=MagicMock(stdout=b"invalid\n")):
            with pytest.raises(RuntimeError, match="Unexpected Android SDK level"):
                adb.get_android_sdk_level("SER-1", logger)

    def test_get_remote_free_kb_parses_df(self):
        logger = _make_logger()
        df_line = b"/dev/fuse  117187500  50000000  67187500  43% /storage/emulated\n"
        with patch("shared.adb._run_adb", return_value=MagicMock(stdout=df_line)):
            assert adb.get_remote_free_kb("SER-1", "/storage/emulated/0", logger) == 67187500

        with patch("shared.adb._run_adb", return_value=MagicMock(stdout=b"")):
            with pytest.raises(RuntimeError, match="Unexpected 'df -k' output"):
                adb.get_remote_free_kb("SER-1", "/missing", logger)

    def test_check_active_whatsapp_backup_and_wakelock(self):
        logger = _make_logger()
        dumpsys = b"  * ServiceRecord{123 u0 com.whatsapp/.backup.GoogleBackupService}\n"
        with patch("shared.adb._run_adb", return_value=MagicMock(stdout=dumpsys)):
            assert adb.check_active_whatsapp_backup("SER-1", "com.whatsapp", logger) is True

        with patch("shared.adb._run_adb", return_value=MagicMock(stdout=b"  (nothing)\n")):
            assert adb.check_active_whatsapp_backup("SER-1", "com.whatsapp", logger) is False

        with patch("shared.adb._run_adb", side_effect=RuntimeError("restricted")):
            assert adb.set_usb_wake_lock("SER-1", True, logger) is False

    def test_run_adb_shell_script_retries_transient_and_normalizes_crlf(self):
        logger = _make_logger()
        transient = subprocess.CompletedProcess(["adb"], 1, b"", b"error: closed")
        ok = subprocess.CompletedProcess(["adb"], 0, b"OK\n", b"")
        with (
            patch("shared.adb.subprocess.run", side_effect=[transient, ok]) as mock_run,
            patch("shared.adb.time.sleep"),
        ):
            res = adb.run_adb_shell_script("SER-1", "echo hi\r\n", logger)
        assert res.stdout == b"OK\n"
        assert mock_run.call_args.kwargs["input"] == b"echo hi\n"

    def test_push_file_invokes_adb_push(self):
        logger = _make_logger()
        with patch("shared.adb._run_adb", return_value=MagicMock(returncode=0)) as mock_run:
            adb.push_file("SER-1", "/local/a.jpg", "/remote/a.jpg", logger)
        assert mock_run.call_args[0][0] == [
            "adb",
            "-s",
            "SER-1",
            "push",
            "/local/a.jpg",
            "/remote/a.jpg",
        ]
