"""Tests for wab_archiver."""

from __future__ import annotations

import argparse
import os
import sqlite3
import subprocess
from unittest.mock import MagicMock, patch

import pytest

_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))

import wab_archiver.adb_extractor as adb
import wab_archiver.android_handler as android_handler
import wab_archiver.archive_db as arc
import wab_archiver.main as wa
from tests.archiver.conftest import (
    _make_msgstore,
)


class TestCheckAdb:
    def test_found(self, logger):
        with patch("shared.adb.shutil.which", return_value="/usr/bin/adb"):
            assert adb.check_adb(logger) is True

    def test_not_found(self, logger):
        with patch("shared.adb.shutil.which", return_value=None):
            assert adb.check_adb(logger) is False


class TestParseAdbDevices:
    def test_empty_output(self):
        assert adb._parse_adb_devices("") == []
        assert adb._parse_adb_devices("List of devices attached\n\n") == []

    def test_daemon_noise_skipped(self):
        output = (
            "* daemon not running; starting now at tcp:5037 *\n"
            "* daemon started successfully *\n"
            "List of devices attached\n"
            "emulator-5554\tdevice\n"
        )
        assert adb._parse_adb_devices(output) == [("emulator-5554", "device")]

    def test_multiple_devices_and_states(self):
        output = (
            "List of devices attached\n"
            "dev1\tdevice\n"
            "dev2\tunauthorized\n"
            "dev3\toffline\n"
            "dev4\tno permissions (missing udev rules?); see [url]\n"
            "dev5\trecovery\n"
        )
        parsed = adb._parse_adb_devices(output)
        assert parsed == [
            ("dev1", "device"),
            ("dev2", "unauthorized"),
            ("dev3", "offline"),
            ("dev4", "no permissions"),
            ("dev5", "recovery"),
        ]


class TestCheckDeviceConnected:
    def _make_result(self, stdout):
        r = MagicMock()
        r.stdout = stdout.encode()
        return r

    def test_device_connected(self, logger):
        output = "List of devices attached\nemulator-5554\tdevice\n"
        with (
            patch("shared.adb.subprocess.run", return_value=self._make_result(output)),
            patch.object(logger, "info") as mock_info,
        ):
            assert adb.check_device_connected(logger) is True
            assert any("emulator-5554" in str(c) for c in mock_info.call_args_list)

    def test_no_devices(self, logger):
        output = "List of devices attached\n"
        with (
            patch("shared.adb.subprocess.run", return_value=self._make_result(output)),
            patch.object(logger, "error") as mock_err,
        ):
            assert adb.check_device_connected(logger) is False
            err_msg = mock_err.call_args[0][0]
            assert "No Android device detected" in err_msg
            assert "USB debugging is enabled" in err_msg

    @pytest.mark.parametrize(
        "is_tty, user_input",
        [
            (False, None),
            (True, "n"),
        ],
    )
    def test_unauthorized_device_exit(self, logger, is_tty, user_input):
        output = "List of devices attached\n98abc123\tunauthorized\n"
        with (
            patch("shared.adb.subprocess.run", return_value=self._make_result(output)),
            patch("sys.stdin.isatty", return_value=is_tty),
            patch("builtins.input", return_value=user_input),
            patch.object(logger, "error") as mock_err,
            patch.object(logger, "warning") as mock_warn,
        ):
            assert adb.check_device_connected(logger) is False
            assert "98abc123" in mock_err.call_args[0][0]
            assert "Unlock your phone" in mock_err.call_args[0][0]
            if not is_tty:
                assert "unauthorized" in mock_warn.call_args[0][0]

    def test_unauthorized_user_confirms_restart_success(self, logger):
        unauth_out = self._make_result("List of devices attached\n98abc123\tunauthorized\n")
        auth_out = self._make_result("List of devices attached\n98abc123\tdevice\n")
        kill_out = self._make_result("")

        with (
            patch(
                "shared.adb.subprocess.run",
                side_effect=[unauth_out, kill_out, unauth_out, auth_out],
            ) as mock_run,
            patch("sys.stdin.isatty", return_value=True),
            patch("builtins.input", side_effect=["y", ""]),
            patch("time.sleep") as mock_sleep,
            patch.object(logger, "info") as mock_info,
        ):
            assert adb.check_device_connected(logger) is True
            mock_sleep.assert_called_once_with(2)
            assert mock_run.call_args_list[1][0][0] == ["adb", "kill-server"]
            assert any(
                "connected and authorized: 98abc123" in str(c) for c in mock_info.call_args_list
            )

    def test_unauthorized_user_confirms_restart_still_unauthorized(self, logger):
        unauth_out = self._make_result("List of devices attached\n98abc123\tunauthorized\n")
        kill_out = self._make_result("")

        with (
            patch(
                "shared.adb.subprocess.run",
                side_effect=[unauth_out, kill_out, unauth_out, unauth_out],
            ),
            patch("sys.stdin.isatty", return_value=True),
            patch("builtins.input", side_effect=["yes", ""]),
            patch("time.sleep"),
            patch.object(logger, "error") as mock_err,
        ):
            assert adb.check_device_connected(logger) is False
            err_msg = mock_err.call_args[0][0]
            assert "still unauthorized" in err_msg
            assert "Revoke USB debugging authorizations" in err_msg

    def test_unauthorized_user_cancels_continue_prompt(self, logger):
        unauth_out = self._make_result("List of devices attached\n98abc123\tunauthorized\n")
        kill_out = self._make_result("")

        with (
            patch(
                "shared.adb.subprocess.run",
                side_effect=[unauth_out, kill_out, unauth_out],
            ),
            patch("sys.stdin.isatty", return_value=True),
            patch("builtins.input", side_effect=["y", KeyboardInterrupt()]),
            patch("time.sleep"),
            patch.object(logger, "error") as mock_err,
        ):
            assert adb.check_device_connected(logger) is False
            assert "cancelled" in mock_err.call_args[0][0]

    def test_offline_device(self, logger):
        output = "List of devices attached\n98abc123\toffline\n"
        with (
            patch("shared.adb.subprocess.run", return_value=self._make_result(output)),
            patch.object(logger, "error") as mock_err,
        ):
            assert adb.check_device_connected(logger) is False
            assert "offline" in mock_err.call_args[0][0]

    def test_no_permissions_device(self, logger):
        output = "List of devices attached\n98abc123\tno permissions (missing udev rules?)\n"
        with (
            patch("shared.adb.subprocess.run", return_value=self._make_result(output)),
            patch.object(logger, "error") as mock_err,
        ):
            assert adb.check_device_connected(logger) is False
            assert "host permissions" in mock_err.call_args[0][0]

    def test_recovery_device(self, logger):
        output = "List of devices attached\n98abc123\trecovery\n"
        with (
            patch("shared.adb.subprocess.run", return_value=self._make_result(output)),
            patch.object(logger, "error") as mock_err,
        ):
            assert adb.check_device_connected(logger) is False
            assert "recovery" in mock_err.call_args[0][0]

    def test_multiple_devices(self, logger):
        output = "List of devices attached\ndev1\tdevice\ndev2\tdevice\n"
        with (
            patch("shared.adb.subprocess.run", return_value=self._make_result(output)),
            patch.object(logger, "error") as mock_err,
        ):
            assert adb.check_device_connected(logger) is False
            assert "Multiple Android devices detected" in mock_err.call_args[0][0]

    def test_adb_failure(self, logger):
        with patch(
            "shared.adb.subprocess.run",
            side_effect=subprocess.CalledProcessError(1, "adb", stderr=b"error"),
        ):
            assert adb.check_device_connected(logger) is False


class TestPullMsgstore:
    def test_regular_path(self, logger, tmp_path):
        with patch("wab_archiver.adb_extractor.subprocess.run") as mock_run:
            result = adb.pull_msgstore(str(tmp_path), business=False, logger=logger)
            call_args = mock_run.call_args[0][0]
            assert "com.whatsapp/WhatsApp" in call_args[2]
            assert "com.whatsapp.w4b" not in call_args[2]
        assert result == str(tmp_path / "msgstore.db.crypt15") or result == os.path.join(
            str(tmp_path), "msgstore.db.crypt15"
        )

    def test_business_path(self, logger, tmp_path):
        with patch("wab_archiver.adb_extractor.subprocess.run") as mock_run:
            adb.pull_msgstore(str(tmp_path), business=True, logger=logger)
            call_args = mock_run.call_args[0][0]
            assert "com.whatsapp.w4b" in call_args[2]

    def test_failure_raises(self, logger, tmp_path):
        with patch(
            "wab_archiver.adb_extractor.subprocess.run",
            side_effect=subprocess.CalledProcessError(1, "adb", stderr=b"fail"),
        ):
            with pytest.raises(subprocess.CalledProcessError):
                adb.pull_msgstore(str(tmp_path), logger=logger)

    def test_failure_file_not_found_message(self, logger, tmp_path):
        with (
            patch(
                "wab_archiver.adb_extractor.subprocess.run",
                side_effect=subprocess.CalledProcessError(
                    1, "adb", stderr=b"remote object does not exist"
                ),
            ),
            patch.object(logger, "error") as mock_err,
        ):
            with pytest.raises(subprocess.CalledProcessError):
                adb.pull_msgstore(str(tmp_path), logger=logger)
            err_msg = mock_err.call_args[0][0]
            assert "WhatsApp backup file not found on device" in err_msg
            assert "End-to-end encrypted backup" in err_msg

    def test_failure_permission_denied_message(self, logger, tmp_path):
        with (
            patch(
                "wab_archiver.adb_extractor.subprocess.run",
                side_effect=subprocess.CalledProcessError(1, "adb", stderr=b"Permission denied"),
            ),
            patch.object(logger, "error") as mock_err,
        ):
            with pytest.raises(subprocess.CalledProcessError):
                adb.pull_msgstore(str(tmp_path), logger=logger)
            err_msg = mock_err.call_args[0][0]
            assert "Permission denied accessing" in err_msg


class TestPullContacts:
    def test_filters_whatsapp_lines(self, logger, tmp_path):
        raw = (
            "Row: 0 display_name=Alice, data1=391234567890@s.whatsapp.net\n"
            "Row: 1 display_name=Bob, data1=bob@example.com\n"
            "Row: 2 display_name=Carol, data1=390987654321@s.whatsapp.net\n"
        )
        mock_result = MagicMock()
        mock_result.stdout = raw.encode()
        with patch("wab_archiver.adb_extractor.subprocess.run", return_value=mock_result):
            dest = adb.pull_contacts(str(tmp_path), logger=logger)

        content = open(dest, encoding="utf-8").read()
        assert "@s.whatsapp.net" in content
        assert "bob@example.com" not in content
        assert content.count("@s.whatsapp.net") == 2

    def test_retains_phone_and_whatsapp_lines(self, logger, tmp_path):
        raw = (
            "Row: 0 display_name=Alice, data1=391234567890@s.whatsapp.net, "
            "data4=NULL, mimetype=vnd.android.cursor.item/vnd.com.whatsapp.profile\n"
            "Row: 1 display_name=Bob, data1=bob@example.com, "
            "data4=NULL, mimetype=vnd.android.cursor.item/email_v2\n"
            "Row: 2 display_name=Carol, data1=+15551234567, "
            "data4=+15551234567, mimetype=vnd.android.cursor.item/phone_v2\n"
        )
        mock_result = MagicMock()
        mock_result.stdout = raw.encode()
        with patch("wab_archiver.adb_extractor.subprocess.run", return_value=mock_result):
            dest = adb.pull_contacts(str(tmp_path), logger=logger)

        content = open(dest, encoding="utf-8").read()
        assert "Alice" in content
        assert "Carol" in content
        assert "bob@example.com" not in content

    def test_joins_multiline_adb_rows(self, logger, tmp_path):
        raw = (
            "Row: 0 display_name=Alice\n"
            "Smith, data1=+1 555 010 0001, "
            "data4=+15550100001, mimetype=vnd.android.cursor.item/phone_v2\n"
            "Row: 1 display_name=Bob, data1=bob@example.com, "
            "data4=NULL, mimetype=vnd.android.cursor.item/email_v2\n"
        )
        mock_result = MagicMock()
        mock_result.stdout = raw.encode()
        with patch("wab_archiver.adb_extractor.subprocess.run", return_value=mock_result):
            dest = adb.pull_contacts(str(tmp_path), logger=logger)

        content = open(dest, encoding="utf-8").read()
        assert "Alice Smith" in content
        assert "+15550100001" in content
        assert "bob@example.com" not in content

    def test_failure_raises(self, logger, tmp_path):
        with patch(
            "wab_archiver.adb_extractor.subprocess.run",
            side_effect=subprocess.CalledProcessError(1, "adb", stderr=b"fail"),
        ):
            with pytest.raises(subprocess.CalledProcessError):
                adb.pull_contacts(str(tmp_path), logger=logger)

    def test_permission_denial_in_stderr_with_zero_exit_raises(self, logger, tmp_path):
        err = (
            "Error while accessing provider:com.android.contacts\n"
            "java.lang.SecurityException: Permission Denial: opening provider "
            "com.android.providers.contacts.ContactsProvider2 from (null) "
            "(pid=16499, uid=2000) requires android.permission.READ_CONTACTS\n"
            "\tat android.os.Parcel.createExceptionOrNull(Parcel.java:3361)\n"
        )
        mock_result = MagicMock(returncode=0, stdout=b"", stderr=err.encode())
        with (
            patch("wab_archiver.adb_extractor.subprocess.run", return_value=mock_result),
            patch.object(logger, "error") as mock_err,
        ):
            with pytest.raises(RuntimeError, match="blocked by device permissions"):
                adb.pull_contacts(str(tmp_path), logger=logger)
            err_msg = mock_err.call_args[0][0]
            assert "USB debugging (Security settings)" in err_msg
            assert "--contacts" in err_msg
            assert "Parcel.java" not in err_msg

    def test_permission_denial_merged_into_stdout_raises(self, logger, tmp_path):
        err = (
            "Error while accessing provider:com.android.contacts\n"
            "java.lang.SecurityException: Permission Denial: requires android.permission.READ_CONTACTS\n"
        )
        mock_result = MagicMock(returncode=0, stdout=err.encode(), stderr=b"")
        with patch("wab_archiver.adb_extractor.subprocess.run", return_value=mock_result):
            with pytest.raises(RuntimeError, match="blocked by device permissions"):
                adb.pull_contacts(str(tmp_path), logger=logger)

    def test_no_result_found_does_not_raise(self, logger, tmp_path):
        mock_result = MagicMock(returncode=0, stdout=b"No result found.\n", stderr=b"")
        with patch("wab_archiver.adb_extractor.subprocess.run", return_value=mock_result):
            dest = adb.pull_contacts(str(tmp_path), logger=logger)
        assert os.path.isfile(dest)

    def test_valid_row_with_error_marker_in_display_name_does_not_raise(self, logger, tmp_path):
        raw = (
            "Row: 0 display_name=SecurityException Bot, data1=+15550100001, "
            "data4=+15550100001, mimetype=vnd.android.cursor.item/phone_v2\n"
        )
        mock_result = MagicMock(returncode=0, stdout=raw.encode(), stderr=b"")
        with patch("wab_archiver.adb_extractor.subprocess.run", return_value=mock_result):
            dest = adb.pull_contacts(str(tmp_path), logger=logger)
        assert "SecurityException Bot" in open(dest, encoding="utf-8").read()

    def test_nonzero_exit_with_error_in_stdout_logs_permission_guidance(self, logger, tmp_path):
        err = (
            "Error while accessing provider:com.android.contacts\n"
            "java.lang.SecurityException: Permission Denial: requires android.permission.READ_CONTACTS\n"
        )
        with (
            patch(
                "wab_archiver.adb_extractor.subprocess.run",
                side_effect=subprocess.CalledProcessError(
                    1, "adb", output=err.encode(), stderr=b""
                ),
            ),
            patch.object(logger, "error") as mock_err,
        ):
            with pytest.raises(subprocess.CalledProcessError):
                adb.pull_contacts(str(tmp_path), logger=logger)
            err_msg = mock_err.call_args[0][0]
            assert "blocked by device permissions" in err_msg
            assert "Permission Denial" in err_msg


class TestGetDeviceSerial:
    def test_returns_serial(self, logger):
        mock = MagicMock(returncode=0, stdout=b"emulator-5554\n", stderr=b"")
        with patch("shared.adb.subprocess.run", return_value=mock):
            assert adb.get_device_serial(logger) == "emulator-5554"

    def test_nonzero_returncode_raises(self, logger):
        mock = MagicMock(returncode=1, stdout=b"", stderr=b"no device")
        with patch("shared.adb.subprocess.run", return_value=mock):
            with pytest.raises(RuntimeError):
                adb.get_device_serial(logger)

    def test_empty_output_raises(self, logger):
        mock = MagicMock(returncode=0, stdout=b"\n", stderr=b"")
        with patch("shared.adb.subprocess.run", return_value=mock):
            with pytest.raises(RuntimeError):
                adb.get_device_serial(logger)

    def test_unknown_output_raises(self, logger):
        mock = MagicMock(returncode=0, stdout=b"unknown\n", stderr=b"")
        with patch("shared.adb.subprocess.run", return_value=mock):
            with pytest.raises(RuntimeError):
                adb.get_device_serial(logger)


class TestProbeMd5Binary:
    def test_md5sum_found(self, logger):
        mock = MagicMock(returncode=0, stdout=b"/usr/bin/md5sum\n", stderr=b"")
        with patch("shared.adb.subprocess.run", return_value=mock):
            assert adb.probe_md5_binary(logger) == "md5sum"

    def test_md5_found(self, logger):
        mock = MagicMock(returncode=0, stdout=b"/usr/bin/md5\n", stderr=b"")
        with patch("shared.adb.subprocess.run", return_value=mock):
            assert adb.probe_md5_binary(logger) == "md5"

    def test_neither_found_raises(self, logger):
        mock = MagicMock(returncode=0, stdout=b"\n", stderr=b"")
        with patch("shared.adb.subprocess.run", return_value=mock):
            with pytest.raises(RuntimeError):
                adb.probe_md5_binary(logger)


class TestRunAdb:
    def test_success_returns_result(self, logger):
        mock = MagicMock(returncode=0, stdout=b"", stderr=b"")
        with (
            patch("shared.adb.subprocess.run", return_value=mock),
            patch("shared.adb.time.sleep"),
        ):
            result = adb._run_adb(["adb", "pull", "/remote", "/local"], logger)
        assert result is mock

    def test_transient_error_retries_and_succeeds(self, logger):
        first = MagicMock(returncode=1, stdout=b"", stderr=b"error: closed")
        second = MagicMock(returncode=0, stdout=b"", stderr=b"")
        with (
            patch("shared.adb.subprocess.run", side_effect=[first, second]) as mock_run,
            patch("shared.adb.time.sleep"),
        ):
            result = adb._run_adb(["adb", "test"], logger)
        assert mock_run.call_count == 2
        assert result is second

    def test_non_transient_error_raises_immediately(self, logger):
        mock = MagicMock(returncode=1, stdout=b"", stderr=b"fatal: something")
        with (
            patch("shared.adb.subprocess.run", return_value=mock) as mock_run,
            patch("shared.adb.time.sleep"),
        ):
            with pytest.raises(subprocess.CalledProcessError):
                adb._run_adb(["adb", "test"], logger)
        assert mock_run.call_count == 1

    def test_timeout_retries_then_raises(self, logger):
        with (
            patch(
                "shared.adb.subprocess.run",
                side_effect=subprocess.TimeoutExpired("adb", 120),
            ) as mock_run,
            patch("shared.adb.time.sleep"),
        ):
            with pytest.raises(RuntimeError):
                adb._run_adb(["adb", "test"], logger)
        assert mock_run.call_count == adb._ADB_RETRIES + 1

    def test_transient_exhausted_raises(self, logger):
        mock = MagicMock(returncode=1, stdout=b"", stderr=b"error: closed")
        with (
            patch("shared.adb.subprocess.run", return_value=mock) as mock_run,
            patch("shared.adb.time.sleep"),
        ):
            with pytest.raises(subprocess.CalledProcessError):
                adb._run_adb(["adb", "test"], logger)
        assert mock_run.call_count == adb._ADB_RETRIES + 1

    def test_exhausted_loop_fallback(self, logger):
        with patch("shared.adb._ADB_RETRIES", -1):
            with pytest.raises(subprocess.CalledProcessError):
                adb._run_adb(["adb", "test"], logger)


class TestClassifyAdbError:
    def test_path_not_found(self):
        assert adb._classify_adb_error("'/path/foo' does not exist") == "Remote path not found"

    def test_permission_denied(self):
        result = adb._classify_adb_error("Permission denied")
        assert "Permission denied" in result

    def test_open_failed(self):
        result = adb._classify_adb_error("open failed: /path: Operation not permitted")
        assert "Permission denied" in result

    def test_device_offline(self):
        result = adb._classify_adb_error("error: device offline")
        assert "offline" in result or "Disconnected" in result

    def test_disk_full(self):
        assert adb._classify_adb_error("No space left on device") == "Host disk is full"

    def test_unknown_falls_back_to_stripped_stderr(self):
        assert adb._classify_adb_error("  some random error  ") == "some random error"


class TestEnumerateRemoteFiles:
    def test_parses_path_and_size(self, logger):
        stdout = b"/storage/WA/Media/img.jpg\t12345\n"
        with patch("shared.adb._run_adb", return_value=MagicMock(stdout=stdout)):
            entries = adb.enumerate_remote_files("/storage/WA/Media", logger)
        assert entries == [("/storage/WA/Media/img.jpg", 12345)]

    def test_multiple_files(self, logger):
        stdout = b"/storage/WA/Media/img.jpg\t12345\n/storage/WA/Media/vid.mp4\t67890\n"
        with patch("shared.adb._run_adb", return_value=MagicMock(stdout=stdout)):
            entries = adb.enumerate_remote_files("/storage/WA/Media", logger)
        assert len(entries) == 2
        assert entries[1] == ("/storage/WA/Media/vid.mp4", 67890)

    def test_skips_permission_denied_lines(self, logger):
        stdout = b"/storage/WA/Media/img.jpg\t12345\n/storage/WA/restricted: Permission denied\n"
        with patch("shared.adb._run_adb", return_value=MagicMock(stdout=stdout)):
            entries = adb.enumerate_remote_files("/storage/WA/Media", logger)
        assert entries == [("/storage/WA/Media/img.jpg", 12345)]

    def test_skips_unparseable_lines(self, logger):
        stdout = b"badline\n/storage/WA/Media/img.jpg\t12345\n"
        with patch("shared.adb._run_adb", return_value=MagicMock(stdout=stdout)):
            entries = adb.enumerate_remote_files("/storage/WA/Media", logger)
        assert entries == [("/storage/WA/Media/img.jpg", 12345)]


_EMPTY_MD5_HEX = "d41d8cd98f00b204e9800998ecf8427e"


class TestRemoteMd5:
    def test_md5sum_format(self, logger):
        stdout = f"{_EMPTY_MD5_HEX}  /path/file\n".encode()
        with patch("shared.adb._run_adb", return_value=MagicMock(stdout=stdout)):
            result = adb._remote_md5("/path/file", "md5sum", logger)
        assert result == bytes.fromhex(_EMPTY_MD5_HEX)

    def test_md5_format(self, logger):
        # "<name>: <hash>" format produced by older md5 binaries on non-absolute paths
        stdout = f"img.jpg: {_EMPTY_MD5_HEX}\n".encode()
        with patch("shared.adb._run_adb", return_value=MagicMock(stdout=stdout)):
            result = adb._remote_md5("img.jpg", "md5", logger)
        assert result == bytes.fromhex(_EMPTY_MD5_HEX)


class TestStagingPath:
    def test_strips_prefix_and_joins(self):
        result = adb._staging_path(
            "/storage/WA/Media/img.jpg",
            "/storage/WA/Media",
            "/tmp/stage",
        )
        assert result == os.path.join("/tmp/stage", "Media", "img.jpg")

    def test_nested_subdir(self):
        result = adb._staging_path(
            "/storage/WA/Media/WhatsApp Images/img.jpg",
            "/storage/WA/Media",
            "/tmp/stage",
        )
        assert result == os.path.join("/tmp/stage", "Media", "WhatsApp Images", "img.jpg")

    def test_staging_dir_passes_validate_wa_root(self, tmp_path, logger):
        stage_dir = str(tmp_path / "stage")
        remote_path = "/storage/WA/Media/WhatsApp Images/img.jpg"
        local = adb._staging_path(remote_path, "/storage/WA/Media", stage_dir)
        os.makedirs(os.path.dirname(local), exist_ok=True)
        # Should validate without error since staging_dir now contains Media/
        android_handler.validate_wa_root([stage_dir], logger)


class TestWriteAdbConflictsReport:
    def test_no_conflicts_no_file(self, tmp_path, logger):
        report = str(tmp_path / "conflicts.csv")
        adb.write_adb_conflicts_report(report, [], logger)
        assert not os.path.exists(report)

    def test_conflicts_written_as_csv(self, tmp_path, logger):
        report = str(tmp_path / "conflicts.csv")
        conflicts = [
            {
                "remote_path": "/storage/WA/Media/img.jpg",
                "remote_md5": "aabbccdd",
                "archived_md5": "11223344",
            }
        ]
        adb.write_adb_conflicts_report(report, conflicts, logger)
        assert os.path.exists(report)
        content = open(report, encoding="utf-8").read()
        assert "remote_path" in content
        assert "/storage/WA/Media/img.jpg" in content
        assert "aabbccdd" in content


class TestPullMedia:
    def _make_conn(self, tmp_path):
        return arc.open_archive_db(str(tmp_path))

    def test_nothing_to_pull_returns_zeros(self, tmp_path, logger):
        conn = self._make_conn(tmp_path)
        with (
            patch("wab_archiver.adb_extractor.get_device_serial", return_value="serial-1"),
            patch("wab_archiver.adb_extractor.probe_md5_binary", return_value="md5sum"),
            patch("wab_archiver.adb_extractor.enumerate_remote_files", return_value=[]),
        ):
            pulled, skipped, conflicts = adb.pull_media(
                str(tmp_path / "stage"), False, conn, logger, None
            )
        assert pulled == 0
        assert skipped == 0
        assert conflicts == []
        conn.close()

    def test_already_done_file_skipped(self, tmp_path, logger):
        conn = self._make_conn(tmp_path)
        remote_path = adb._WA_MEDIA_ROOT + "/WhatsApp Images/img.jpg"
        stage_dir = str(tmp_path / "stage")
        local = adb._staging_path(remote_path, adb._WA_MEDIA_ROOT, stage_dir)
        os.makedirs(os.path.dirname(local), exist_ok=True)
        with open(local, "wb") as f:
            f.write(b"\x00" * 1024)
        arc.upsert_adb_pull_state(conn, remote_path, "serial-1", "done")
        with (
            patch("wab_archiver.adb_extractor.get_device_serial", return_value="serial-1"),
            patch("wab_archiver.adb_extractor.probe_md5_binary", return_value="md5sum"),
            patch(
                "wab_archiver.adb_extractor.enumerate_remote_files",
                return_value=[(remote_path, 1024)],
            ),
        ):
            pulled, skipped, conflicts = adb.pull_media(stage_dir, False, conn, logger, None)
        assert pulled == 0
        assert skipped == 1
        assert conflicts == []
        conn.close()

    def test_stale_done_file_in_archive_db_but_missing_from_staging_verifies_md5(
        self, tmp_path, logger
    ):
        conn = self._make_conn(tmp_path)
        remote_path = adb._WA_MEDIA_ROOT + "/WhatsApp Images/img.jpg"
        stage_dir = str(tmp_path / "stage")
        md5_bytes = bytes.fromhex("11" * 16)
        _seed_archived_file(
            conn,
            tmp_path,
            "Media/WhatsApp Images/img.jpg",
            "Contacts/Alice/2025/Received/img.jpg",
            md5_bytes,
            1024,
        )
        arc.upsert_adb_pull_state(conn, remote_path, "serial-1", "done")
        with (
            patch("wab_archiver.adb_extractor.get_device_serial", return_value="serial-1"),
            patch("wab_archiver.adb_extractor.probe_md5_binary", return_value="md5sum"),
            patch(
                "wab_archiver.adb_extractor.enumerate_remote_files",
                return_value=[(remote_path, 1024)],
            ),
            patch("wab_archiver.adb_extractor._remote_md5", return_value=md5_bytes) as mock_md5,
        ):
            pulled, skipped, conflicts = adb.pull_media(stage_dir, False, conn, logger, None)
        assert pulled == 0
        assert skipped == 1
        assert conflicts == []
        mock_md5.assert_called_once()
        conn.close()

    def test_stale_done_file_missing_from_staging_and_archive_repulled(self, tmp_path, logger):
        conn = self._make_conn(tmp_path)
        remote_path = adb._WA_MEDIA_ROOT + "/WhatsApp Images/img.jpg"
        stage_dir = str(tmp_path / "stage")
        remote_size = 100
        local = adb._staging_path(remote_path, adb._WA_MEDIA_ROOT, stage_dir)
        arc.upsert_adb_pull_state(conn, remote_path, "serial-1", "done")

        def _fake_run_adb(cmd, logger):
            if cmd[1] == "pull":
                os.makedirs(os.path.dirname(local), exist_ok=True)
                with open(local, "wb") as f:
                    f.write(b"\x00" * remote_size)
            return MagicMock(returncode=0, stdout=b"", stderr=b"")

        with (
            patch("wab_archiver.adb_extractor.get_device_serial", return_value="serial-1"),
            patch("wab_archiver.adb_extractor.probe_md5_binary", return_value="md5sum"),
            patch(
                "wab_archiver.adb_extractor.enumerate_remote_files",
                return_value=[(remote_path, remote_size)],
            ),
            patch("wab_archiver.adb_extractor._run_adb", side_effect=_fake_run_adb),
        ):
            pulled, skipped, conflicts = adb.pull_media(stage_dir, False, conn, logger, None)

        assert pulled == 1
        assert skipped == 0
        assert conflicts == []
        assert os.path.exists(local)
        assert remote_path in arc.get_adb_done_paths(conn, "serial-1")
        conn.close()

    def test_stale_done_file_truncated_in_staging_repulled(self, tmp_path, logger):
        conn = self._make_conn(tmp_path)
        remote_path = adb._WA_MEDIA_ROOT + "/WhatsApp Images/img.jpg"
        stage_dir = str(tmp_path / "stage")
        remote_size = 100
        local = adb._staging_path(remote_path, adb._WA_MEDIA_ROOT, stage_dir)
        os.makedirs(os.path.dirname(local), exist_ok=True)
        with open(local, "wb") as f:
            f.write(b"\x00" * 10)
        arc.upsert_adb_pull_state(conn, remote_path, "serial-1", "done")

        def _fake_run_adb(cmd, logger):
            if cmd[1] == "pull":
                with open(local, "wb") as f:
                    f.write(b"\x00" * remote_size)
            return MagicMock(returncode=0, stdout=b"", stderr=b"")

        with (
            patch("wab_archiver.adb_extractor.get_device_serial", return_value="serial-1"),
            patch("wab_archiver.adb_extractor.probe_md5_binary", return_value="md5sum"),
            patch(
                "wab_archiver.adb_extractor.enumerate_remote_files",
                return_value=[(remote_path, remote_size)],
            ),
            patch("wab_archiver.adb_extractor._run_adb", side_effect=_fake_run_adb),
        ):
            pulled, skipped, conflicts = adb.pull_media(stage_dir, False, conn, logger, None)

        assert pulled == 1
        assert skipped == 0
        assert conflicts == []
        assert os.path.getsize(local) == remote_size
        assert remote_path in arc.get_adb_done_paths(conn, "serial-1")
        conn.close()

    def test_new_file_pulled_marks_done(self, tmp_path, logger):
        conn = self._make_conn(tmp_path)
        remote_path = adb._WA_MEDIA_ROOT + "/WhatsApp Images/img.jpg"
        stage_dir = str(tmp_path / "stage")
        remote_size = 100
        local = adb._staging_path(remote_path, adb._WA_MEDIA_ROOT, stage_dir)

        def _fake_run_adb(cmd, logger):
            if cmd[1] == "pull":
                os.makedirs(os.path.dirname(local), exist_ok=True)
                with open(local, "wb") as f:
                    f.write(b"\x00" * remote_size)
            return MagicMock(returncode=0, stdout=b"", stderr=b"")

        with (
            patch("wab_archiver.adb_extractor.get_device_serial", return_value="serial-1"),
            patch("wab_archiver.adb_extractor.probe_md5_binary", return_value="md5sum"),
            patch(
                "wab_archiver.adb_extractor.enumerate_remote_files",
                return_value=[(remote_path, remote_size)],
            ),
            patch("wab_archiver.adb_extractor._run_adb", side_effect=_fake_run_adb),
        ):
            pulled, skipped, conflicts = adb.pull_media(stage_dir, False, conn, logger, None)

        assert pulled == 1
        assert skipped == 0
        assert conflicts == []
        assert remote_path in arc.get_adb_done_paths(conn, "serial-1")
        conn.close()

    def test_target_paths_filters_unmatched_files(self, tmp_path, logger):
        conn = self._make_conn(tmp_path)
        path1 = adb._WA_MEDIA_ROOT + "/WhatsApp Images/keep.jpg"
        path2 = adb._WA_MEDIA_ROOT + "/WhatsApp Images/ignore.jpg"
        stage_dir = str(tmp_path / "stage")

        target_paths = {"Media/WhatsApp Images/keep.jpg"}

        def _fake_run_adb(cmd, logger):
            if cmd[1] == "pull":
                local = cmd[3]
                os.makedirs(os.path.dirname(local), exist_ok=True)
                with open(local, "wb") as f:
                    f.write(b"data")
            return MagicMock(returncode=0, stdout=b"", stderr=b"")

        with (
            patch("wab_archiver.adb_extractor.get_device_serial", return_value="serial-1"),
            patch("wab_archiver.adb_extractor.probe_md5_binary", return_value="md5sum"),
            patch(
                "wab_archiver.adb_extractor.enumerate_remote_files",
                return_value=[(path1, 4), (path2, 4)],
            ),
            patch("wab_archiver.adb_extractor._run_adb", side_effect=_fake_run_adb),
        ):
            pulled, skipped, conflicts = adb.pull_media(
                stage_dir, False, conn, logger, target_paths
            )

        assert pulled == 1
        assert skipped == 0
        assert conflicts == []
        assert path1 in arc.get_adb_done_paths(conn, "serial-1")
        assert path2 not in arc.get_adb_done_paths(conn, "serial-1")
        conn.close()

    def test_target_paths_empty_returns_zeros(self, tmp_path, logger):
        conn = self._make_conn(tmp_path)
        path1 = adb._WA_MEDIA_ROOT + "/WhatsApp Images/img.jpg"
        stage_dir = str(tmp_path / "stage")

        with (
            patch("wab_archiver.adb_extractor.get_device_serial", return_value="serial-1"),
            patch("wab_archiver.adb_extractor.probe_md5_binary", return_value="md5sum"),
            patch("wab_archiver.adb_extractor.enumerate_remote_files", return_value=[(path1, 100)]),
        ):
            pulled, skipped, conflicts = adb.pull_media(stage_dir, False, conn, logger, set())

        assert pulled == 0
        assert skipped == 0
        assert conflicts == []
        conn.close()


class TestAdbPullState:
    def test_upsert_and_get_done_paths(self, tmp_path):
        conn = arc.open_archive_db(str(tmp_path))
        arc.upsert_adb_pull_state(conn, "/sdcard/Media/a.jpg", "ABC123", "done")
        arc.upsert_adb_pull_state(conn, "/sdcard/Media/b.jpg", "ABC123", "done")
        arc.upsert_adb_pull_state(conn, "/sdcard/Media/c.jpg", "ABC123", "partial")
        done = arc.get_adb_done_paths(conn, "ABC123")
        assert done == {"/sdcard/Media/a.jpg", "/sdcard/Media/b.jpg"}
        conn.close()

    def test_partial_paths_returned(self, tmp_path):
        conn = arc.open_archive_db(str(tmp_path))
        arc.upsert_adb_pull_state(conn, "/sdcard/Media/x.jpg", "DEV1", "partial")
        arc.upsert_adb_pull_state(conn, "/sdcard/Media/y.jpg", "DEV1", "done")
        partials = arc.get_adb_partial_paths(conn, "DEV1")
        assert partials == ["/sdcard/Media/x.jpg"]
        conn.close()

    def test_upsert_updates_status(self, tmp_path):
        conn = arc.open_archive_db(str(tmp_path))
        arc.upsert_adb_pull_state(conn, "/sdcard/Media/a.jpg", "DEV1", "partial")
        arc.upsert_adb_pull_state(conn, "/sdcard/Media/a.jpg", "DEV1", "done")
        done = arc.get_adb_done_paths(conn, "DEV1")
        assert "/sdcard/Media/a.jpg" in done
        partials = arc.get_adb_partial_paths(conn, "DEV1")
        assert partials == []
        conn.close()

    def test_different_devices_isolated(self, tmp_path):
        conn = arc.open_archive_db(str(tmp_path))
        arc.upsert_adb_pull_state(conn, "/sdcard/Media/a.jpg", "DEV1", "done")
        arc.upsert_adb_pull_state(conn, "/sdcard/Media/a.jpg", "DEV2", "partial")
        assert "/sdcard/Media/a.jpg" in arc.get_adb_done_paths(conn, "DEV1")
        assert "/sdcard/Media/a.jpg" not in arc.get_adb_done_paths(conn, "DEV2")
        assert "/sdcard/Media/a.jpg" in arc.get_adb_partial_paths(conn, "DEV2")
        conn.close()

    def test_remove_pull_state(self, tmp_path):
        conn = arc.open_archive_db(str(tmp_path))
        arc.upsert_adb_pull_state(conn, "/sdcard/Media/a.jpg", "DEV1", "done")
        arc.remove_adb_pull_state(conn, "/sdcard/Media/a.jpg", "DEV1")
        assert arc.get_adb_done_paths(conn, "DEV1") == set()
        conn.close()


class TestPrepareInputAdb:
    def test_prepare_input_adb_not_found(self, tmp_path, logger):
        args = argparse.Namespace(
            ios_backup=None,
            wa_roots=[],
            from_adb=True,
            contacts=None,
            msgstore="dummy",
            output=str(tmp_path),
        )
        with patch("wab_archiver.adb_extractor.check_adb", return_value=False):
            with pytest.raises(SystemExit):
                wa._prepare_input(args, None, logger)

    def test_prepare_input_adb_device_not_connected(self, tmp_path, logger):
        args = argparse.Namespace(
            ios_backup=None,
            wa_roots=[],
            from_adb=True,
            contacts=None,
            msgstore="dummy",
            output=str(tmp_path),
        )
        with (
            patch("wab_archiver.adb_extractor.check_adb", return_value=True),
            patch("wab_archiver.adb_extractor.check_device_connected", return_value=False),
        ):
            with pytest.raises(SystemExit):
                wa._prepare_input(args, None, logger)

    def test_prepare_input_adb_pull_called_process_error(self, tmp_path, logger):
        args = argparse.Namespace(
            ios_backup=None,
            wa_roots=[],
            from_adb=True,
            pull_media=False,
            business=False,
            contacts=None,
            msgstore="dummy",
            output=str(tmp_path),
        )
        with (
            patch("wab_archiver.adb_extractor.check_adb", return_value=True),
            patch("wab_archiver.adb_extractor.check_device_connected", return_value=True),
            patch(
                "wab_archiver.adb_extractor.pull_msgstore",
                side_effect=subprocess.CalledProcessError(1, "adb"),
            ),
        ):
            with pytest.raises(SystemExit):
                wa._prepare_input(args, None, logger)

    def test_prepare_input_adb_pull_media_success(self, tmp_path, logger):
        stage_dir = str(tmp_path / "staging")
        args = argparse.Namespace(
            ios_backup=None,
            wa_roots=[],
            from_adb=True,
            pull_media=True,
            staging=stage_dir,
            business=False,
            contacts=None,
            msgstore="dummy",
            output=str(tmp_path),
        )
        conflicts = [{"original_path": "Media/p.jpg", "reason": "size_mismatch"}]
        with (
            patch("wab_archiver.adb_extractor.check_adb", return_value=True),
            patch("wab_archiver.adb_extractor.check_device_connected", return_value=True),
            patch("wab_archiver.adb_extractor.pull_msgstore", return_value="/pulled/msgstore.db"),
            patch("wab_archiver.adb_extractor.pull_contacts", return_value="/pulled/contacts.txt"),
            patch(
                "wab_archiver.archive_db.open_archive_db", return_value=sqlite3.connect(":memory:")
            ),
            patch(
                "wab_archiver.adb_extractor.pull_media", return_value=(5, 1, conflicts)
            ) as mock_pull_media,
            patch("wab_archiver.adb_extractor.write_adb_conflicts_report") as mock_conf_report,
        ):
            wa._prepare_input(args, None, logger)

        assert args.msgstore == "/pulled/msgstore.db"
        assert args.contacts == "/pulled/contacts.txt"
        assert args.wa_roots == [stage_dir]
        mock_conf_report.assert_called_once()
        mock_pull_media.assert_called_once()
        assert mock_pull_media.call_args[0][4] is None

    def test_prepare_input_adb_pull_media_with_since_ms(self, tmp_path, logger):
        stage_dir = str(tmp_path / "staging")
        db_file = tmp_path / "pulled_msgstore.db"
        conn = _make_msgstore()
        conn.execute("INSERT INTO chat VALUES (1, 'Test Group', 10)")
        conn.execute("INSERT INTO jid VALUES (10, 'group1')")
        conn.execute("INSERT INTO message VALUES (1, 1705000000000, 10, 0)")
        conn.execute(
            "INSERT INTO message_media VALUES ('Media/WhatsApp Images/photo1.jpg', 'image/jpeg', 1, 1, 'url', NULL)"
        )
        conn.commit()
        # Dump memory DB to disk file
        disk_conn = sqlite3.connect(str(db_file))
        conn.backup(disk_conn)
        disk_conn.close()
        conn.close()

        args = argparse.Namespace(
            ios_backup=None,
            wa_roots=[],
            from_adb=True,
            pull_media=True,
            staging=stage_dir,
            business=False,
            contacts=None,
            msgstore="dummy",
            output=str(tmp_path),
            since="2024-01-01",
        )
        with (
            patch("wab_archiver.adb_extractor.check_adb", return_value=True),
            patch("wab_archiver.adb_extractor.check_device_connected", return_value=True),
            patch("wab_archiver.adb_extractor.pull_msgstore", return_value=str(db_file)),
            patch("wab_archiver.adb_extractor.pull_contacts", return_value="/pulled/contacts.txt"),
            patch(
                "wab_archiver.archive_db.open_archive_db", return_value=sqlite3.connect(":memory:")
            ),
            patch(
                "wab_archiver.adb_extractor.pull_media", return_value=(1, 0, [])
            ) as mock_pull_media,
        ):
            wa._prepare_input(args, 1704067200000, logger)

        mock_pull_media.assert_called_once()
        target_paths = mock_pull_media.call_args[0][4]
        assert target_paths == {"Media/WhatsApp Images/photo1.jpg"}

    def test_prepare_input_adb_pull_media_runtime_error(self, tmp_path, logger):
        stage_dir = str(tmp_path / "staging")
        args = argparse.Namespace(
            ios_backup=None,
            wa_roots=[],
            from_adb=True,
            pull_media=True,
            staging=stage_dir,
            business=False,
            contacts=None,
            msgstore="dummy",
            output=str(tmp_path),
        )
        with (
            patch("wab_archiver.adb_extractor.check_adb", return_value=True),
            patch("wab_archiver.adb_extractor.check_device_connected", return_value=True),
            patch("wab_archiver.adb_extractor.pull_msgstore", return_value="/pulled/msgstore.db"),
            patch("wab_archiver.adb_extractor.pull_contacts", return_value="/pulled/contacts.txt"),
            patch(
                "wab_archiver.archive_db.open_archive_db", return_value=sqlite3.connect(":memory:")
            ),
            patch("wab_archiver.adb_extractor.pull_media", side_effect=RuntimeError("USB error")),
        ):
            with pytest.raises(SystemExit):
                wa._prepare_input(args, None, logger)

    def test_prepare_input_adb_pull_contacts_runtime_error(self, tmp_path, logger):
        args = argparse.Namespace(
            ios_backup=None,
            wa_roots=[str(tmp_path)],
            from_adb=True,
            pull_media=False,
            staging=None,
            business=False,
            contacts=None,
            msgstore="dummy",
            output=str(tmp_path),
        )
        with (
            patch("wab_archiver.adb_extractor.check_adb", return_value=True),
            patch("wab_archiver.adb_extractor.check_device_connected", return_value=True),
            patch(
                "wab_archiver.adb_extractor.pull_msgstore_and_increments",
                return_value=("/pulled/msgstore.db", []),
            ),
            patch("wab_archiver.adb_extractor.pull_chat_settings", return_value=None),
            patch(
                "wab_archiver.adb_extractor.pull_contacts",
                side_effect=RuntimeError("ADB contacts query was blocked by device permissions"),
            ),
        ):
            with pytest.raises(SystemExit):
                wa._prepare_input(args, None, logger)

    def test_prepare_input_adb_skips_pull_contacts_when_explicit_file_provided(
        self, tmp_path, logger
    ):
        csv_path = str(tmp_path / "contacts.csv")
        args = argparse.Namespace(
            ios_backup=None,
            wa_roots=[str(tmp_path)],
            from_adb=True,
            pull_media=False,
            staging=None,
            business=False,
            contacts=csv_path,
            msgstore="dummy",
            output=str(tmp_path),
        )
        with (
            patch("wab_archiver.adb_extractor.check_adb", return_value=True),
            patch("wab_archiver.adb_extractor.check_device_connected", return_value=True),
            patch(
                "wab_archiver.adb_extractor.pull_msgstore_and_increments",
                return_value=("/pulled/msgstore.db", []),
            ),
            patch("wab_archiver.adb_extractor.pull_chat_settings", return_value=None),
            patch("wab_archiver.adb_extractor.pull_contacts") as mock_pull_contacts,
            patch(
                "wab_archiver.android_handler.load_contacts",
                return_value={"15550100001": "Alice"},
            ) as mock_load_contacts,
        ):
            _, _, _, contacts = wa._prepare_input(args, None, logger)

        mock_pull_contacts.assert_not_called()
        mock_load_contacts.assert_called_once_with(csv_path, logger)
        assert contacts == {"15550100001": "Alice"}

    def test_prepare_input_loads_android_contacts(self, tmp_path, logger):
        args = argparse.Namespace(
            ios_backup=None,
            wa_roots=[str(tmp_path)],
            from_adb=False,
            contacts=str(tmp_path / "contacts.txt"),
            msgstore="dummy",
        )
        with patch(
            "wab_archiver.android_handler.load_contacts", return_value={"39012345": "Alice"}
        ):
            platform, resolver, ios_contacts, contacts = wa._prepare_input(args, None, logger)
        assert contacts == {"39012345": "Alice"}


class TestInteractivePromptsAndServerLifecycle:
    def test_confirm_restart_prompt_eof_and_interrupt(self):
        with patch("sys.stdin.isatty", return_value=True):
            with patch("builtins.input", side_effect=EOFError):
                assert adb._confirm_restart_prompt("Prompt: ") is False
            with patch("builtins.input", side_effect=KeyboardInterrupt):
                assert adb._confirm_restart_prompt("Prompt: ") is False

    def test_prompt_user_to_continue_non_tty_and_exceptions(self):
        with patch("sys.stdin.isatty", return_value=False):
            assert adb._prompt_user_to_continue("Prompt: ") is False
        with patch("sys.stdin.isatty", return_value=True):
            with patch("builtins.input", side_effect=EOFError):
                assert adb._prompt_user_to_continue("Prompt: ") is False
            with patch("builtins.input", side_effect=KeyboardInterrupt):
                assert adb._prompt_user_to_continue("Prompt: ") is False
            with patch("builtins.input", return_value=""):
                assert adb._prompt_user_to_continue("Prompt: ") is True

    def test_restart_adb_server_handles_errors(self, logger):
        with (
            patch(
                "shared.adb.subprocess.run",
                side_effect=subprocess.CalledProcessError(1, "adb kill-server"),
            ),
            patch("shared.adb.time.sleep") as mock_sleep,
            patch.object(logger, "warning") as mock_warn,
        ):
            adb._restart_adb_server(logger)
            mock_sleep.assert_called_once_with(2)
            mock_warn.assert_called_once()
            assert "adb kill-server" in mock_warn.call_args[0][0]

        with (
            patch(
                "shared.adb.subprocess.run",
                side_effect=subprocess.TimeoutExpired("adb kill-server", 120),
            ),
            patch("shared.adb.time.sleep"),
            patch.object(logger, "warning") as mock_warn,
        ):
            adb._restart_adb_server(logger)
            mock_warn.assert_called_once()


class TestDeviceConnectedAdditionalStates:
    def test_sideload_and_bootloader_modes(self, logger):
        for state in ("sideload", "bootloader"):
            output = f"List of devices attached\nDEV123\t{state}\n"
            r = MagicMock(stdout=output.encode())
            with (
                patch("shared.adb.subprocess.run", return_value=r),
                patch.object(logger, "error") as mock_err,
            ):
                assert adb.check_device_connected(logger) is False
                assert f"'{state}' mode" in mock_err.call_args[0][0]

    def test_unexpected_state(self, logger):
        output = "List of devices attached\nDEV123\tauthorizing\n"
        r = MagicMock(stdout=output.encode())
        with (
            patch("shared.adb.subprocess.run", return_value=r),
            patch.object(logger, "error") as mock_err,
        ):
            assert adb.check_device_connected(logger) is False
            assert "unexpected state 'authorizing'" in mock_err.call_args[0][0]


class TestPullMsgstoreErrorDiagnostics:
    def test_pull_msgstore_device_offline_message(self, logger, tmp_path):
        with (
            patch(
                "wab_archiver.adb_extractor.subprocess.run",
                side_effect=subprocess.CalledProcessError(
                    1, "adb", stderr=b"error: device offline"
                ),
            ),
            patch.object(logger, "error") as mock_err,
        ):
            with pytest.raises(subprocess.CalledProcessError):
                adb.pull_msgstore(str(tmp_path), logger=logger)
            assert "disconnected or went offline" in mock_err.call_args[0][0]

    def test_pull_msgstore_generic_adb_failure_message(self, logger, tmp_path):
        with (
            patch(
                "wab_archiver.adb_extractor.subprocess.run",
                side_effect=subprocess.CalledProcessError(
                    1, "adb", stderr=b"unexpected adb transport failure"
                ),
            ),
            patch.object(logger, "error") as mock_err,
        ):
            with pytest.raises(subprocess.CalledProcessError):
                adb.pull_msgstore(str(tmp_path), logger=logger)
            assert "ADB pull failed" in mock_err.call_args[0][0]


class TestEnumerateRemoteBackupFiles:
    def test_standard_base_and_increments(self, logger):
        stdout = (
            b"msgstore.db.crypt15\n"
            b"msgstore-increment-1.db.crypt15\n"
            b"msgstore-increment-2.db.crypt15\n"
        )
        mock_res = MagicMock(returncode=0, stdout=stdout)
        with patch("wab_archiver.adb_extractor._run_adb", return_value=mock_res):
            base, incs = adb.enumerate_remote_backup_files(business=False, logger=logger)

        assert (
            base
            == "/storage/emulated/0/Android/media/com.whatsapp/WhatsApp/Databases/msgstore.db.crypt15"
        )
        assert len(incs) == 2
        assert incs[0].endswith("msgstore-increment-1.db.crypt15")
        assert incs[1].endswith("msgstore-increment-2.db.crypt15")

    def test_business_path_selection(self, logger):
        stdout = b"msgstore.db.crypt15\n"
        mock_res = MagicMock(returncode=0, stdout=stdout)
        with patch("wab_archiver.adb_extractor._run_adb", return_value=mock_res) as mock_run:
            base, incs = adb.enumerate_remote_backup_files(business=True, logger=logger)

        assert base is not None
        assert "com.whatsapp.w4b" in base
        cmd = mock_run.call_args[0][0]
        assert "com.whatsapp.w4b" in cmd[2]

    def test_rotated_base_fallback_when_unrotated_absent(self, logger):
        stdout = (
            b"msgstore-2024-01-01.1.db.crypt15\n"
            b"msgstore-2024-02-01.1.db.crypt15\n"
            b"msgstore-increment-1.db.crypt15\n"
        )
        mock_res = MagicMock(returncode=0, stdout=stdout)
        with patch("wab_archiver.adb_extractor._run_adb", return_value=mock_res):
            base, incs = adb.enumerate_remote_backup_files(business=False, logger=logger)

        assert base is not None
        assert base.endswith("msgstore-2024-02-01.1.db.crypt15")

    def test_active_increments_filtering(self, logger):
        # 1 active unrotated increment and 1 duplicate/tagged increment of same ID
        stdout = (
            b"\n"
            b"msgstore.db.crypt15\n"
            b"msgstore-increment-1.db.crypt15\n"
            b"msgstore-increment-1-20240101.db.crypt15\n"
        )
        mock_res = MagicMock(returncode=0, stdout=stdout)
        with patch("wab_archiver.adb_extractor._run_adb", return_value=mock_res):
            base, incs = adb.enumerate_remote_backup_files(business=False, logger=logger)

        assert base is not None
        assert base.endswith("msgstore.db.crypt15")
        assert len(incs) == 1
        assert incs[0].endswith("msgstore-increment-1.db.crypt15")

    def test_no_base_file_found_warns(self, logger):
        stdout = b"unrelated.txt\n"
        mock_res = MagicMock(returncode=0, stdout=stdout)
        with (
            patch("wab_archiver.adb_extractor._run_adb", return_value=mock_res),
            patch.object(logger, "warning") as mock_warn,
        ):
            base, incs = adb.enumerate_remote_backup_files(business=False, logger=logger)

        assert base is None
        assert incs == []
        assert "Base msgstore backup not found" in mock_warn.call_args[0][0]

    def test_shell_listing_failure_warns_and_returns_empty(self, logger):
        with (
            patch(
                "wab_archiver.adb_extractor._run_adb",
                side_effect=subprocess.CalledProcessError(1, "adb"),
            ),
            patch.object(logger, "warning") as mock_warn,
        ):
            base, incs = adb.enumerate_remote_backup_files(business=False, logger=logger)

        assert base is None
        assert incs == []
        assert "Failed to list remote backups" in mock_warn.call_args[0][0]


class TestPullMsgstoreAndIncrements:
    def test_base_remote_none_falls_back_to_pull_msgstore(self, tmp_path, logger):
        staging_dir = str(tmp_path / "stage")
        with (
            patch(
                "wab_archiver.adb_extractor.enumerate_remote_backup_files",
                return_value=(None, []),
            ),
            patch(
                "wab_archiver.adb_extractor.pull_msgstore",
                return_value=os.path.join(staging_dir, "msgstore.db.crypt15"),
            ) as mock_pull_base,
        ):
            base, incs = adb.pull_msgstore_and_increments(staging_dir, False, logger)

        assert base == os.path.join(staging_dir, "msgstore.db.crypt15")
        assert incs == []
        mock_pull_base.assert_called_once_with(staging_dir, False, logger)

    def test_pull_base_and_increments_success(self, tmp_path, logger):
        staging_dir = str(tmp_path / "stage")
        remote_base = "/storage/Databases/msgstore.db.crypt15"
        remote_incs = [
            "/storage/Databases/msgstore-increment-1.db.crypt15",
            "/storage/Databases/msgstore-increment-2.db.crypt15",
        ]

        with (
            patch(
                "wab_archiver.adb_extractor.enumerate_remote_backup_files",
                return_value=(remote_base, remote_incs),
            ),
            patch("wab_archiver.adb_extractor.subprocess.run") as mock_run,
        ):
            base, incs = adb.pull_msgstore_and_increments(staging_dir, False, logger)

        assert base == os.path.join(staging_dir, "msgstore.db.crypt15")
        assert len(incs) == 2
        assert mock_run.call_count == 3

    def test_pull_base_failure_raises(self, tmp_path, logger):
        staging_dir = str(tmp_path / "stage")
        remote_base = "/storage/Databases/msgstore.db.crypt15"

        with (
            patch(
                "wab_archiver.adb_extractor.enumerate_remote_backup_files",
                return_value=(remote_base, []),
            ),
            patch(
                "wab_archiver.adb_extractor.subprocess.run",
                side_effect=subprocess.CalledProcessError(1, "adb", stderr=b"permission denied"),
            ),
            patch.object(logger, "error") as mock_err,
        ):
            with pytest.raises(subprocess.CalledProcessError):
                adb.pull_msgstore_and_increments(staging_dir, False, logger)
            assert "Failed to pull base backup" in mock_err.call_args[0][0]

    def test_pull_increment_failure_raises(self, tmp_path, logger):
        staging_dir = str(tmp_path / "stage")
        remote_base = "/storage/Databases/msgstore.db.crypt15"
        remote_incs = ["/storage/Databases/msgstore-increment-1.db.crypt15"]

        def _fake_run(cmd, check=True, stderr=None, **_kwargs):
            if cmd[2] == remote_incs[0]:
                raise subprocess.CalledProcessError(1, cmd, stderr=b"increment pull failed")
            return MagicMock(returncode=0)

        with (
            patch(
                "wab_archiver.adb_extractor.enumerate_remote_backup_files",
                return_value=(remote_base, remote_incs),
            ),
            patch("wab_archiver.adb_extractor.subprocess.run", side_effect=_fake_run),
            patch.object(logger, "error") as mock_err,
        ):
            with pytest.raises(subprocess.CalledProcessError):
                adb.pull_msgstore_and_increments(staging_dir, False, logger)
            assert "Failed to pull increment" in mock_err.call_args[0][0]


class TestEnumerateRemoteFilesEdgeCases:
    def test_skips_no_such_file_and_empty_lines(self, logger):
        stdout = b"\n   \n/storage/WA/Media/missing: No such file or directory\n/storage/WA/Media/img.jpg\t500\n"
        with patch("shared.adb._run_adb", return_value=MagicMock(stdout=stdout)):
            entries = adb.enumerate_remote_files("/storage/WA/Media", logger)
        assert entries == [("/storage/WA/Media/img.jpg", 500)]

    def test_skips_invalid_size_integer(self, logger):
        stdout = b"/storage/WA/Media/img.jpg\tnot_a_number\n/storage/WA/Media/valid.jpg\t250\n"
        with patch("shared.adb._run_adb", return_value=MagicMock(stdout=stdout)):
            entries = adb.enumerate_remote_files("/storage/WA/Media", logger)
        assert entries == [("/storage/WA/Media/valid.jpg", 250)]


def _seed_archived_file(conn, output_root, original_path, archive_path, md5_bytes, size):
    """Insert files + archive_copies rows and create the archived file on disk."""
    dest = output_root / archive_path
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_bytes(b"\x00" * (size if size is not None else 1))
    conn.execute(
        "INSERT INTO files (original_path, md5, size) VALUES (?, ?, ?)",
        (original_path, md5_bytes, size),
    )
    conn.execute(
        "INSERT INTO archive_copies (original_path, archive_path) VALUES (?, ?)",
        (original_path, archive_path),
    )
    conn.commit()


class TestPullMediaAdvancedScenarios:
    def test_cleans_partial_files_from_previous_run(self, tmp_path, logger):
        conn = arc.open_archive_db(str(tmp_path))
        serial = "DEV_SYNTH_01"
        remote_path = adb._WA_MEDIA_ROOT + "/WhatsApp Images/partial_old.jpg"
        stage_dir = str(tmp_path / "stage")
        local_path = adb._staging_path(remote_path, adb._WA_MEDIA_ROOT, stage_dir)
        os.makedirs(os.path.dirname(local_path), exist_ok=True)
        with open(local_path, "wb") as f:
            f.write(b"partial_bytes")

        arc.upsert_adb_pull_state(conn, remote_path, serial, "partial")
        assert os.path.exists(local_path)

        with (
            patch("wab_archiver.adb_extractor.get_device_serial", return_value=serial),
            patch("wab_archiver.adb_extractor.probe_md5_binary", return_value="md5sum"),
            patch("wab_archiver.adb_extractor.enumerate_remote_files", return_value=[]),
        ):
            pulled, skipped, conflicts = adb.pull_media(stage_dir, False, conn, logger, None)

        assert not os.path.exists(local_path)
        assert arc.get_adb_partial_paths(conn, serial) == []
        conn.close()

    def test_prefilter_exact_hash_match_marks_done(self, tmp_path, logger):
        conn = arc.open_archive_db(str(tmp_path))
        serial = "DEV_SYNTH_01"
        remote_path = adb._WA_MEDIA_ROOT + "/WhatsApp Images/img_match.jpg"
        stage_dir = str(tmp_path / "stage")
        md5_bytes = bytes.fromhex("11" * 16)

        _seed_archived_file(
            conn,
            tmp_path,
            "Media/WhatsApp Images/img_match.jpg",
            "Contacts/Alice/2025/Received/img_match.jpg",
            md5_bytes,
            1024,
        )

        with (
            patch("wab_archiver.adb_extractor.get_device_serial", return_value=serial),
            patch("wab_archiver.adb_extractor.probe_md5_binary", return_value="md5sum"),
            patch(
                "wab_archiver.adb_extractor.enumerate_remote_files",
                return_value=[(remote_path, 1024)],
            ),
            patch("wab_archiver.adb_extractor._remote_md5", return_value=md5_bytes),
            patch("wab_archiver.adb_extractor._run_adb") as mock_run,
        ):
            pulled, skipped, conflicts = adb.pull_media(stage_dir, False, conn, logger, None)

        assert pulled == 0
        assert skipped == 1
        assert conflicts == []
        assert remote_path in arc.get_adb_done_paths(conn, serial)
        mock_run.assert_not_called()
        conn.close()

    def test_prefilter_content_conflict_logged_and_skipped(self, tmp_path, logger):
        conn = arc.open_archive_db(str(tmp_path))
        serial = "DEV_SYNTH_01"
        remote_path = adb._WA_MEDIA_ROOT + "/WhatsApp Images/img_conflict.jpg"
        stage_dir = str(tmp_path / "stage")
        archived_md5 = bytes.fromhex("11" * 16)
        remote_md5 = bytes.fromhex("22" * 16)

        _seed_archived_file(
            conn,
            tmp_path,
            "Media/WhatsApp Images/img_conflict.jpg",
            "Contacts/Alice/2025/Received/img_conflict.jpg",
            archived_md5,
            1024,
        )

        with (
            patch("wab_archiver.adb_extractor.get_device_serial", return_value=serial),
            patch("wab_archiver.adb_extractor.probe_md5_binary", return_value="md5sum"),
            patch(
                "wab_archiver.adb_extractor.enumerate_remote_files",
                return_value=[(remote_path, 1024)],
            ),
            patch("wab_archiver.adb_extractor._remote_md5", return_value=remote_md5),
            patch("wab_archiver.adb_extractor._run_adb") as mock_run,
            patch.object(logger, "warning") as mock_warn,
        ):
            pulled, skipped, conflicts = adb.pull_media(stage_dir, False, conn, logger, None)

        assert pulled == 0
        assert skipped == 0
        assert len(conflicts) == 1
        assert conflicts[0]["remote_path"] == remote_path
        assert conflicts[0]["remote_md5"] == remote_md5.hex()
        assert conflicts[0]["archived_md5"] == archived_md5.hex()
        mock_run.assert_not_called()
        assert any("CONFLICT" in str(c) for c in mock_warn.call_args_list)
        conn.close()

    def test_prefilter_size_mismatch_triggers_pull(self, tmp_path, logger):
        conn = arc.open_archive_db(str(tmp_path))
        serial = "DEV_SYNTH_01"
        remote_path = adb._WA_MEDIA_ROOT + "/WhatsApp Images/img_diff_size.jpg"
        stage_dir = str(tmp_path / "stage")
        local_path = adb._staging_path(remote_path, adb._WA_MEDIA_ROOT, stage_dir)
        archived_md5 = bytes.fromhex("11" * 16)

        _seed_archived_file(
            conn,
            tmp_path,
            "Media/WhatsApp Images/img_diff_size.jpg",
            "Contacts/Alice/2025/Received/img_diff_size.jpg",
            archived_md5,
            1024,
        )

        def _fake_run_adb(cmd, logger):
            if cmd[1] == "pull":
                os.makedirs(os.path.dirname(local_path), exist_ok=True)
                with open(local_path, "wb") as f:
                    f.write(b"\x00" * 2048)
            return MagicMock(returncode=0)

        with (
            patch("wab_archiver.adb_extractor.get_device_serial", return_value=serial),
            patch("wab_archiver.adb_extractor.probe_md5_binary", return_value="md5sum"),
            patch(
                "wab_archiver.adb_extractor.enumerate_remote_files",
                return_value=[(remote_path, 2048)],
            ),
            patch("wab_archiver.adb_extractor._remote_md5") as mock_md5,
            patch("wab_archiver.adb_extractor._run_adb", side_effect=_fake_run_adb),
        ):
            pulled, skipped, conflicts = adb.pull_media(stage_dir, False, conn, logger, None)

        mock_md5.assert_not_called()
        assert pulled == 1
        assert remote_path in arc.get_adb_done_paths(conn, serial)
        conn.close()

    def test_prefilter_remote_md5_exception_falls_back_to_pull(self, tmp_path, logger):
        conn = arc.open_archive_db(str(tmp_path))
        serial = "DEV_SYNTH_01"
        remote_path = adb._WA_MEDIA_ROOT + "/WhatsApp Images/img_md5_err.jpg"
        stage_dir = str(tmp_path / "stage")
        local_path = adb._staging_path(remote_path, adb._WA_MEDIA_ROOT, stage_dir)
        archived_md5 = bytes.fromhex("11" * 16)

        _seed_archived_file(
            conn,
            tmp_path,
            "Media/WhatsApp Images/img_md5_err.jpg",
            "Contacts/Alice/2025/Received/img_md5_err.jpg",
            archived_md5,
            1024,
        )

        def _fake_run_adb(cmd, logger):
            if cmd[1] == "pull":
                os.makedirs(os.path.dirname(local_path), exist_ok=True)
                with open(local_path, "wb") as f:
                    f.write(b"\x00" * 1024)
            return MagicMock(returncode=0)

        with (
            patch("wab_archiver.adb_extractor.get_device_serial", return_value=serial),
            patch("wab_archiver.adb_extractor.probe_md5_binary", return_value="md5sum"),
            patch(
                "wab_archiver.adb_extractor.enumerate_remote_files",
                return_value=[(remote_path, 1024)],
            ),
            patch("wab_archiver.adb_extractor._remote_md5", side_effect=RuntimeError("hash error")),
            patch("wab_archiver.adb_extractor._run_adb", side_effect=_fake_run_adb),
            patch.object(logger, "warning") as mock_warn,
        ):
            pulled, skipped, conflicts = adb.pull_media(stage_dir, False, conn, logger, None)

        assert pulled == 1
        assert any("Could not hash remote file" in str(c) for c in mock_warn.call_args_list)
        assert remote_path in arc.get_adb_done_paths(conn, serial)
        conn.close()

    def test_orphaned_files_row_missing_from_archive_disk_triggers_pull(self, tmp_path, logger):
        conn = arc.open_archive_db(str(tmp_path))
        serial = "DEV_SYNTH_01"
        remote_path = adb._WA_MEDIA_ROOT + "/WhatsApp Images/img_orphan.jpg"
        stage_dir = str(tmp_path / "stage")
        local_path = adb._staging_path(remote_path, adb._WA_MEDIA_ROOT, stage_dir)
        md5_bytes = bytes.fromhex("33" * 16)

        conn.execute(
            "INSERT INTO files (original_path, md5, size) VALUES (?, ?, ?)",
            ("Media/WhatsApp Images/img_orphan.jpg", md5_bytes, 1024),
        )
        conn.execute(
            "INSERT INTO archive_copies (original_path, archive_path) VALUES (?, ?)",
            ("Media/WhatsApp Images/img_orphan.jpg", "Contacts/Alice/2025/Received/img_orphan.jpg"),
        )
        conn.commit()

        def _fake_run_adb(cmd, logger):
            if cmd[1] == "pull":
                os.makedirs(os.path.dirname(local_path), exist_ok=True)
                with open(local_path, "wb") as f:
                    f.write(b"\x00" * 1024)
            return MagicMock(returncode=0)

        with (
            patch("wab_archiver.adb_extractor.get_device_serial", return_value=serial),
            patch("wab_archiver.adb_extractor.probe_md5_binary", return_value="md5sum"),
            patch(
                "wab_archiver.adb_extractor.enumerate_remote_files",
                return_value=[(remote_path, 1024)],
            ),
            patch("wab_archiver.adb_extractor._remote_md5") as mock_md5,
            patch("wab_archiver.adb_extractor._run_adb", side_effect=_fake_run_adb),
        ):
            pulled, skipped, conflicts = adb.pull_media(stage_dir, False, conn, logger, None)

        mock_md5.assert_not_called()
        assert pulled == 1
        assert skipped == 0
        assert conflicts == []
        assert os.path.exists(local_path)
        conn.close()

    def test_pull_keyboard_interrupt_preserves_partial_state(self, tmp_path, logger):
        conn = arc.open_archive_db(str(tmp_path))
        serial = "DEV_SYNTH_01"
        remote_path = adb._WA_MEDIA_ROOT + "/WhatsApp Images/interrupt.jpg"
        stage_dir = str(tmp_path / "stage")

        with (
            patch("wab_archiver.adb_extractor.get_device_serial", return_value=serial),
            patch("wab_archiver.adb_extractor.probe_md5_binary", return_value="md5sum"),
            patch(
                "wab_archiver.adb_extractor.enumerate_remote_files",
                return_value=[(remote_path, 1024)],
            ),
            patch("wab_archiver.adb_extractor._run_adb", side_effect=KeyboardInterrupt),
        ):
            with pytest.raises(KeyboardInterrupt):
                adb.pull_media(stage_dir, False, conn, logger, None)

        assert remote_path in arc.get_adb_partial_paths(conn, serial)
        conn.close()

    def test_pull_device_offline_raises_runtime_error(self, tmp_path, logger):
        conn = arc.open_archive_db(str(tmp_path))
        serial = "DEV_SYNTH_01"
        remote_path = adb._WA_MEDIA_ROOT + "/WhatsApp Images/offline.jpg"
        stage_dir = str(tmp_path / "stage")
        err = subprocess.CalledProcessError(1, "adb", stderr=b"error: device offline")

        with (
            patch("wab_archiver.adb_extractor.get_device_serial", return_value=serial),
            patch("wab_archiver.adb_extractor.probe_md5_binary", return_value="md5sum"),
            patch(
                "wab_archiver.adb_extractor.enumerate_remote_files",
                return_value=[(remote_path, 1024)],
            ),
            patch("wab_archiver.adb_extractor._run_adb", side_effect=err),
        ):
            with pytest.raises(RuntimeError) as exc_info:
                adb.pull_media(stage_dir, False, conn, logger, None)
            assert "Device disconnected during pull" in str(exc_info.value)

        assert remote_path in arc.get_adb_partial_paths(conn, serial)
        conn.close()

    def test_pull_generic_failure_continues_loop(self, tmp_path, logger):
        conn = arc.open_archive_db(str(tmp_path))
        serial = "DEV_SYNTH_01"
        p1 = adb._WA_MEDIA_ROOT + "/WhatsApp Images/fail.jpg"
        p2 = adb._WA_MEDIA_ROOT + "/WhatsApp Images/success.jpg"
        stage_dir = str(tmp_path / "stage")
        local_p2 = adb._staging_path(p2, adb._WA_MEDIA_ROOT, stage_dir)

        def _fake_run_adb(cmd, logger):
            if cmd[2] == p1:
                raise subprocess.CalledProcessError(1, cmd, stderr=b"Permission denied")
            if cmd[2] == p2:
                os.makedirs(os.path.dirname(local_p2), exist_ok=True)
                with open(local_p2, "wb") as f:
                    f.write(b"\x00" * 500)
            return MagicMock(returncode=0)

        with (
            patch("wab_archiver.adb_extractor.get_device_serial", return_value=serial),
            patch("wab_archiver.adb_extractor.probe_md5_binary", return_value="md5sum"),
            patch(
                "wab_archiver.adb_extractor.enumerate_remote_files",
                return_value=[(p1, 500), (p2, 500)],
            ),
            patch("wab_archiver.adb_extractor._run_adb", side_effect=_fake_run_adb),
            patch.object(logger, "error") as mock_err,
        ):
            pulled, skipped, conflicts = adb.pull_media(stage_dir, False, conn, logger, None)

        assert pulled == 1
        assert p1 in arc.get_adb_partial_paths(conn, serial)
        assert p2 in arc.get_adb_done_paths(conn, serial)
        assert any("Failed to pull" in str(c) for c in mock_err.call_args_list)
        conn.close()

    def test_pull_missing_local_file_after_success(self, tmp_path, logger):
        conn = arc.open_archive_db(str(tmp_path))
        serial = "DEV_SYNTH_01"
        remote_path = adb._WA_MEDIA_ROOT + "/WhatsApp Images/vanished.jpg"
        stage_dir = str(tmp_path / "stage")

        with (
            patch("wab_archiver.adb_extractor.get_device_serial", return_value=serial),
            patch("wab_archiver.adb_extractor.probe_md5_binary", return_value="md5sum"),
            patch(
                "wab_archiver.adb_extractor.enumerate_remote_files",
                return_value=[(remote_path, 1024)],
            ),
            patch(
                "wab_archiver.adb_extractor._run_adb",
                return_value=MagicMock(returncode=0),
            ),
            patch.object(logger, "error") as mock_err,
        ):
            pulled, skipped, conflicts = adb.pull_media(stage_dir, False, conn, logger, None)

        assert pulled == 0
        assert remote_path in arc.get_adb_partial_paths(conn, serial)
        assert any("file not found locally" in str(c) for c in mock_err.call_args_list)
        conn.close()

    def test_pull_truncated_file_marked_partial(self, tmp_path, logger):
        conn = arc.open_archive_db(str(tmp_path))
        serial = "DEV_SYNTH_01"
        remote_path = adb._WA_MEDIA_ROOT + "/WhatsApp Images/truncated.jpg"
        stage_dir = str(tmp_path / "stage")
        local_path = adb._staging_path(remote_path, adb._WA_MEDIA_ROOT, stage_dir)

        def _fake_run_adb(cmd, logger):
            os.makedirs(os.path.dirname(local_path), exist_ok=True)
            with open(local_path, "wb") as f:
                f.write(b"SHORT")  # 5 bytes instead of 100
            return MagicMock(returncode=0)

        with (
            patch("wab_archiver.adb_extractor.get_device_serial", return_value=serial),
            patch("wab_archiver.adb_extractor.probe_md5_binary", return_value="md5sum"),
            patch(
                "wab_archiver.adb_extractor.enumerate_remote_files",
                return_value=[(remote_path, 100)],
            ),
            patch("wab_archiver.adb_extractor._run_adb", side_effect=_fake_run_adb),
            patch.object(logger, "warning") as mock_warn,
        ):
            pulled, skipped, conflicts = adb.pull_media(stage_dir, False, conn, logger, None)

        assert pulled == 0
        assert remote_path in arc.get_adb_partial_paths(conn, serial)
        assert any("Pulled file is truncated" in str(c) for c in mock_warn.call_args_list)
        conn.close()

    def test_target_paths_filter_no_matches_returns_zeros(self, tmp_path, logger):
        conn = arc.open_archive_db(str(tmp_path))
        serial = "DEV_SYNTH_01"
        remote_path = adb._WA_MEDIA_ROOT + "/WhatsApp Images/unmatched.jpg"
        stage_dir = str(tmp_path / "stage")

        with (
            patch("wab_archiver.adb_extractor.get_device_serial", return_value=serial),
            patch("wab_archiver.adb_extractor.probe_md5_binary", return_value="md5sum"),
            patch(
                "wab_archiver.adb_extractor.enumerate_remote_files",
                return_value=[(remote_path, 100)],
            ),
        ):
            pulled, skipped, conflicts = adb.pull_media(
                stage_dir, False, conn, logger, {"Media/WhatsApp Images/other.jpg"}
            )

        assert pulled == 0
        assert skipped == 0
        assert conflicts == []
        conn.close()


def test_enumerate_remote_backup_files_sorts_rotated_bases_numerically(logger):
    ls_output = "\n".join(
        [
            "msgstore-2026-10-10.9.db.crypt15",
            "msgstore-2026-10-10.10.db.crypt15",
            "msgstore-2026-10-10.2.db.crypt15",
        ]
    )
    mock_res = MagicMock(returncode=0, stdout=ls_output.encode("utf-8"))
    with patch("wab_archiver.adb_extractor._run_adb", return_value=mock_res) as mock_run:
        base_file, incs = adb.enumerate_remote_backup_files(False, logger)

    assert base_file is not None
    assert base_file.endswith("msgstore-2026-10-10.10.db.crypt15")
    assert incs == []
    assert "ls -1 '" in mock_run.call_args[0][0][2]


def test_enumerate_remote_backup_files_prefers_crypt15_and_skips_legacy_crypt14_incs(logger):
    # Reverse order verifies .crypt15 wins regardless of ls -1 sorting
    ls_output = "\n".join(
        [
            "msgstore.db.crypt15",
            "msgstore.db.crypt14",
            "msgstore-increment-1-2026-12-20.1.db.crypt14",
            "msgstore-increment-2-2026-12-20.1.db.crypt14",
            "msgstore-increment-3-2026-12-20.1.db.crypt14",
        ]
    )
    mock_res = MagicMock(returncode=0, stdout=ls_output.encode("utf-8"))
    with (
        patch("wab_archiver.adb_extractor._run_adb", return_value=mock_res),
        patch.object(logger, "warning") as mock_warn,
    ):
        base_file, incs = adb.enumerate_remote_backup_files(False, logger)

    assert base_file is not None
    assert base_file.endswith("msgstore.db.crypt15")
    assert incs == []
    assert any("legacy .crypt14 increment" in call.args[0] for call in mock_warn.call_args_list)


def test_enumerate_remote_backup_files_prefers_crypt15_for_same_rotated_date(logger):
    # Reverse order verifies .crypt15 beats .crypt14 for the same date/rotation regardless of ls -1 order
    ls_output = "\n".join(
        [
            "msgstore-2026-12-20.1.db.crypt15",
            "msgstore-2026-12-20.1.db.crypt14",
        ]
    )
    mock_res = MagicMock(returncode=0, stdout=ls_output.encode("utf-8"))
    with patch("wab_archiver.adb_extractor._run_adb", return_value=mock_res):
        base_file, incs = adb.enumerate_remote_backup_files(False, logger)

    assert base_file is not None
    assert base_file.endswith("msgstore-2026-12-20.1.db.crypt15")
    assert incs == []


def test_pull_media_skips_sweeper_restored_exif_stamped_copy_legacy_size(tmp_path, logger):
    """Legacy archive row (post-EXIF size, pre-EXIF md5) does not conflict when phone has stamped copy."""
    from shared import hashing

    conn = arc.open_archive_db(str(tmp_path))
    serial = "DEV_SYNTH_01"
    remote_path = adb._WA_MEDIA_ROOT + "/WhatsApp Images/Sent/IMG-20251009-WA0008.jpg"
    stage_dir = str(tmp_path / "stage")
    pre_exif_md5 = bytes.fromhex("7a" * 16)
    stamped_bytes = b"\xff\xd8\xff\xe1\x00\x10Exif\x00\x00" + b"\x00" * 100
    stamped_md5 = hashing.bytes_md5(stamped_bytes)

    arc_rel = "Contacts/Alice/2025/Sent/IMG-20251009-WA0008.jpg"
    arc_abs = tmp_path / arc_rel
    arc_abs.parent.mkdir(parents=True, exist_ok=True)
    arc_abs.write_bytes(stamped_bytes)

    arc.record_file_archived(
        conn.cursor(),
        "Media/WhatsApp Images/Sent/IMG-20251009-WA0008.jpg",
        pre_exif_md5,
        arc_rel,
        len(stamped_bytes),
        0,
        1760000000000,
    )
    arc.mark_metadata_stamped(conn.cursor(), arc_rel, 1)
    conn.commit()

    with (
        patch("wab_archiver.adb_extractor.get_device_serial", return_value=serial),
        patch("wab_archiver.adb_extractor.probe_md5_binary", return_value="md5sum"),
        patch(
            "wab_archiver.adb_extractor.enumerate_remote_files",
            return_value=[(remote_path, len(stamped_bytes))],
        ),
        patch("wab_archiver.adb_extractor._remote_md5", return_value=stamped_md5),
        patch("wab_archiver.adb_extractor._run_adb") as mock_run,
    ):
        pulled, skipped, conflicts = adb.pull_media(stage_dir, False, conn, logger, None)

    assert pulled == 0
    assert skipped == 1
    assert conflicts == []
    assert remote_path in arc.get_adb_done_paths(conn, serial)
    mock_run.assert_not_called()
    conn.close()


def test_pull_media_skips_sweeper_restored_exif_stamped_copy_pre_exif_size(tmp_path, logger):
    """New archive row (pre-EXIF size, pre-EXIF md5) skips re-pull when phone has stamped copy."""
    from shared import hashing

    conn = arc.open_archive_db(str(tmp_path))
    serial = "DEV_SYNTH_01"
    remote_path = adb._WA_MEDIA_ROOT + "/WhatsApp Images/Sent/IMG-20251009-WA0009.jpg"
    stage_dir = str(tmp_path / "stage")
    pre_exif_size = 80
    pre_exif_md5 = bytes.fromhex("3c" * 16)
    stamped_bytes = b"\xff\xd8\xff\xe1\x00\x10Exif\x00\x00" + b"\x00" * 100
    stamped_md5 = hashing.bytes_md5(stamped_bytes)

    arc_rel = "Contacts/Alice/2025/Sent/IMG-20251009-WA0009.jpg"
    arc_abs = tmp_path / arc_rel
    arc_abs.parent.mkdir(parents=True, exist_ok=True)
    arc_abs.write_bytes(stamped_bytes)

    arc.record_file_archived(
        conn.cursor(),
        "Media/WhatsApp Images/Sent/IMG-20251009-WA0009.jpg",
        pre_exif_md5,
        arc_rel,
        pre_exif_size,
        0,
        1760000000000,
    )
    arc.mark_metadata_stamped(conn.cursor(), arc_rel, 1)
    conn.commit()

    with (
        patch("wab_archiver.adb_extractor.get_device_serial", return_value=serial),
        patch("wab_archiver.adb_extractor.probe_md5_binary", return_value="md5sum"),
        patch(
            "wab_archiver.adb_extractor.enumerate_remote_files",
            return_value=[(remote_path, len(stamped_bytes))],
        ),
        patch("wab_archiver.adb_extractor._remote_md5", return_value=stamped_md5),
        patch("wab_archiver.adb_extractor._run_adb") as mock_run,
    ):
        pulled, skipped, conflicts = adb.pull_media(stage_dir, False, conn, logger, None)

    assert pulled == 0
    assert skipped == 1
    assert conflicts == []
    assert remote_path in arc.get_adb_done_paths(conn, serial)
    mock_run.assert_not_called()
    conn.close()


def test_pull_media_pulls_when_exif_size_matches_but_md5_differs(tmp_path, logger):
    """If remote matches stamped size but differs from both pre-EXIF and stamped MD5, pull it."""
    conn = arc.open_archive_db(str(tmp_path))
    serial = "DEV_SYNTH_01"
    remote_path = adb._WA_MEDIA_ROOT + "/WhatsApp Images/Sent/IMG-20251009-WA0010.jpg"
    stage_dir = str(tmp_path / "stage")
    local_path = adb._staging_path(remote_path, adb._WA_MEDIA_ROOT, stage_dir)
    pre_exif_size = 80
    pre_exif_md5 = bytes.fromhex("3c" * 16)
    stamped_bytes = b"\xff\xd8\xff\xe1\x00\x10Exif\x00\x00" + b"\x00" * 100
    other_md5 = bytes.fromhex("9f" * 16)

    arc_rel = "Contacts/Alice/2025/Sent/IMG-20251009-WA0010.jpg"
    arc_abs = tmp_path / arc_rel
    arc_abs.parent.mkdir(parents=True, exist_ok=True)
    arc_abs.write_bytes(stamped_bytes)

    arc.record_file_archived(
        conn.cursor(),
        "Media/WhatsApp Images/Sent/IMG-20251009-WA0010.jpg",
        pre_exif_md5,
        arc_rel,
        pre_exif_size,
        0,
        1760000000000,
    )
    arc.mark_metadata_stamped(conn.cursor(), arc_rel, 1)
    conn.commit()

    def _fake_run_adb(cmd, logger):
        if cmd[1] == "pull":
            os.makedirs(os.path.dirname(local_path), exist_ok=True)
            with open(local_path, "wb") as f:
                f.write(b"\x01" * len(stamped_bytes))
        return MagicMock(returncode=0)

    with (
        patch("wab_archiver.adb_extractor.get_device_serial", return_value=serial),
        patch("wab_archiver.adb_extractor.probe_md5_binary", return_value="md5sum"),
        patch(
            "wab_archiver.adb_extractor.enumerate_remote_files",
            return_value=[(remote_path, len(stamped_bytes))],
        ),
        patch("wab_archiver.adb_extractor._remote_md5", return_value=other_md5),
        patch("wab_archiver.adb_extractor._run_adb", side_effect=_fake_run_adb),
    ):
        pulled, skipped, conflicts = adb.pull_media(stage_dir, False, conn, logger, None)

    assert pulled == 1
    assert skipped == 0
    assert conflicts == []
    conn.close()
