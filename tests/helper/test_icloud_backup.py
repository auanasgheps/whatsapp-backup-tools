"""Unit tests for wab_helper.icloud."""

from __future__ import annotations

import hashlib
import json
import os
import plistlib
from datetime import datetime
from pathlib import Path
from unittest.mock import patch

import pytest
from wab_helper.icloud import collector as helper


def _write_icloud_placeholder(path: Path, logical_name: str, expected_size: int) -> None:
    payload = {
        "NSURLNameKey": logical_name,
        "NSURLFileSizeKey": expected_size,
        "NSURLFileResourceTypeKey": "NSURLFileResourceTypeRegular",
    }
    with path.open("wb") as handle:
        plistlib.dump(payload, handle, fmt=plistlib.FMT_BINARY)


def _create_backup_dir(
    mobile_docs: Path,
    container: str,
    account: str,
    files: dict[str, bytes] | None = None,
    placeholders: dict[str, tuple[str, int]] | None = None,
) -> Path:
    backup_dir = mobile_docs / container / "Accounts" / account / "backup"
    backup_dir.mkdir(parents=True, exist_ok=True)
    for name, content in (files or {}).items():
        (backup_dir / name).write_bytes(content)
    for ph_name, (logical_name, size) in (placeholders or {}).items():
        _write_icloud_placeholder(backup_dir / ph_name, logical_name, size)
    return backup_dir


def test_ensure_macos_allows_darwin_and_rejects_others() -> None:
    helper.ensure_macos("darwin")
    with pytest.raises(helper.HelperError, match="only runs on macOS"):
        helper.ensure_macos("win32")
    with pytest.raises(helper.HelperError, match="only runs on macOS"):
        helper.ensure_macos("linux")


def test_format_header_with_and_without_version() -> None:
    with patch("wab_helper.icloud.collector.get_version", return_value="0.90"):
        assert helper.format_header() == "=== WhatsApp Backup Tools - iOS iCloud Helper v0.90 ==="
    with patch("wab_helper.icloud.collector.get_version", return_value=None):
        assert helper.format_header() == "=== WhatsApp Backup Tools - iOS iCloud Helper ==="


def test_deprecated_archiver_shim_warns_and_delegates(capsys: pytest.CaptureFixture[str]) -> None:
    from wab_archiver import ios_icloud_helper as shim

    assert shim.HelperError is helper.HelperError
    assert shim.discover_backups is helper.discover_backups
    with patch("wab_archiver.ios_icloud_helper._icloud_main", return_value=0) as mock_main:
        exit_code = shim.main()
    assert exit_code == 0
    mock_main.assert_called_once_with()
    stderr = capsys.readouterr().err
    assert "deprecated" in stderr.lower()
    assert "wab-helper icloud-backup" in stderr


def test_parse_icloud_placeholder_reads_plist_and_handles_corrupt(tmp_path: Path) -> None:
    good = tmp_path / ".Media.tar.icloud"
    _write_icloud_placeholder(good, "Media.tar", 4096)
    info = helper.parse_icloud_placeholder(good)
    assert info.logical_name == "Media.tar"
    assert info.expected_size == 4096

    bad = tmp_path / ".Document.tar.icloud"
    bad.write_bytes(b"not-a-plist")
    fallback = helper.parse_icloud_placeholder(bad)
    assert fallback.logical_name == "Document.tar"
    assert fallback.expected_size is None


def test_discover_backups_handles_missing_and_permission_error(tmp_path: Path) -> None:
    missing = tmp_path / "Mobile Documents"
    with pytest.raises(helper.HelperError, match="iCloud Drive folder not found"):
        helper.discover_backups(missing)

    missing.mkdir()
    with patch.object(Path, "iterdir", side_effect=PermissionError("denied")):
        with pytest.raises(helper.HelperError, match="Full Disk Access"):
            helper.discover_backups(missing)


def test_discover_backups_filters_and_reads_dates(tmp_path: Path) -> None:
    mobile_docs = tmp_path / "Mobile Documents"
    mobile_docs.mkdir()

    # Non-WhatsApp container should be ignored
    _create_backup_dir(
        mobile_docs,
        "com~apple~CloudDocs",
        "15550100",
        files={"ChatStorage.sqlite.enc": b"ignored"},
    )

    # WhatsApp container without ChatStorage should be ignored
    _create_backup_dir(
        mobile_docs,
        "57T9237FN3~net~whatsapp~WhatsApp",
        "15550199",
        files={"Backup.plist": b"no-chatstorage"},
    )

    # Valid standard WhatsApp backup with Backup.plist Date and AppleDouble noise
    plist_dt = datetime(2026, 5, 1, 12, 30, 0)
    plist_bytes = plistlib.dumps({"Date": plist_dt, "Version": 7}, fmt=plistlib.FMT_BINARY)
    b1 = _create_backup_dir(
        mobile_docs,
        "57T9237FN3~net~whatsapp~WhatsApp",
        "15550100",
        files={
            "ChatStorage.sqlite.enc": b"enc-db",
            "Backup.plist": plist_bytes,
            "._ChatStorage.sqlite.enc": b"appledouble",
            ".DS_Store": b"dsstore",
        },
        placeholders={".Media.tar.icloud": ("Media.tar", 2048)},
    )

    # Valid Business placeholder-only backup
    b2 = _create_backup_dir(
        mobile_docs,
        "57T9237FN3~net~whatsapp~WhatsAppSMB",
        "15550101",
        placeholders={".ChatStorage.sqlite.enc.icloud": ("ChatStorage.sqlite.enc", 1024)},
    )

    candidates = helper.discover_backups(mobile_docs)
    assert len(candidates) == 2

    assert candidates[0].backup_dir == b1
    assert candidates[0].app_label == "WhatsApp"
    assert candidates[0].date_source == "Backup.plist"
    assert candidates[0].estimated_bytes == len(b"enc-db") + len(plist_bytes) + 2048
    assert len(candidates[0].materialized_files) == 2
    assert len(candidates[0].placeholders) == 1

    assert candidates[1].backup_dir == b2
    assert candidates[1].app_label == "WhatsApp Business"
    assert candidates[1].date_source == "ChatStorage.sqlite.enc (iCloud placeholder)"
    assert candidates[1].estimated_bytes == 1024


def test_select_candidate_single_multiple_and_empty(tmp_path: Path) -> None:
    outputs: list[str] = []
    with pytest.raises(helper.HelperError, match="No WhatsApp iOS E2E backups"):
        helper.select_candidate([], lambda _: "", outputs.append)

    c1 = helper.BackupCandidate(
        container_name="c1",
        app_label="WhatsApp",
        account_name="15550100",
        backup_dir=tmp_path / "b1",
        materialized_files=(),
        placeholders=(),
        estimated_date=None,
        date_source="unknown",
        estimated_bytes=100,
    )
    c2 = helper.BackupCandidate(
        container_name="c2",
        app_label="WhatsApp Business",
        account_name="15550101",
        backup_dir=tmp_path / "b2",
        materialized_files=(),
        placeholders=(),
        estimated_date=None,
        date_source="unknown",
        estimated_bytes=200,
    )

    assert helper.select_candidate([c1], lambda _: "", outputs.append) == c1

    answers = iter(["invalid", "9", "2"])
    selected = helper.select_candidate([c1, c2], lambda _: next(answers), outputs.append)
    assert selected == c2
    assert any("Please enter a number between 1 and 2." in line for line in outputs)


def test_materialize_backup_downloads_placeholders_and_detects_stall(tmp_path: Path) -> None:
    mobile_docs = tmp_path / "Mobile Documents"
    backup_dir = _create_backup_dir(
        mobile_docs,
        "57T9237FN3~net~whatsapp~WhatsApp",
        "15550100",
        files={"ChatStorage.sqlite.enc": b"db-bytes"},
        placeholders={".Media.tar.icloud": ("Media.tar", 12)},
    )
    cand = helper.discover_backups(mobile_docs)[0]
    outputs: list[str] = []

    def fake_brctl(path: Path) -> None:
        # Simulate iCloud replacing the placeholder with the real file on download
        path.unlink()
        (backup_dir / "Media.tar").write_bytes(b"media-bytes!")

    with patch.object(helper, "trigger_brctl_download", side_effect=fake_brctl) as brctl_mock:
        snapshots = helper.materialize_backup(
            cand,
            input_fn=lambda _: "y",
            output_fn=outputs.append,
            poll_interval=0.0,
            stall_timeout=10.0,
        )

    brctl_mock.assert_called_once()
    assert [s.name for s in snapshots] == ["ChatStorage.sqlite.enc", "Media.tar"]

    # Now test stall timeout abort when placeholder never clears
    backup_dir2 = _create_backup_dir(
        mobile_docs,
        "57T9237FN3~net~whatsapp~WhatsAppSMB",
        "15550101",
        placeholders={".ChatStorage.sqlite.enc.icloud": ("ChatStorage.sqlite.enc", 50)},
    )
    cand2 = [c for c in helper.discover_backups(mobile_docs) if c.backup_dir == backup_dir2][0]

    clock = iter([0.0, 0.0, 5.0, 10.0])
    with (
        patch.object(helper, "trigger_brctl_download"),
        patch("time.monotonic", side_effect=lambda: next(clock, 10.0)),
        patch("time.sleep"),
        pytest.raises(helper.HelperError, match="aborted by user"),
    ):
        helper.materialize_backup(
            cand2,
            input_fn=lambda _: "n",
            output_fn=outputs.append,
            poll_interval=0.0,
            stall_timeout=4.0,
        )


def test_prompt_output_dir_defaults_and_rejects_nonempty(tmp_path: Path) -> None:
    default_dir = tmp_path / "WhatsApp-iOS-E2E-Backup"
    existing_nonempty = tmp_path / "Existing"
    existing_nonempty.mkdir()
    (existing_nonempty / "file.txt").write_text("hi", encoding="utf-8")

    existing_file = tmp_path / "NotADir"
    existing_file.write_text("hi", encoding="utf-8")

    outputs: list[str] = []
    prompts = iter([str(existing_file), str(existing_nonempty), ""])
    chosen = helper.prompt_output_dir(
        default_dir=default_dir,
        required_bytes=100,
        input_fn=lambda _: next(prompts),
        output_fn=outputs.append,
    )
    assert chosen == default_dir
    assert any("not a directory" in line for line in outputs)
    assert any("not empty" in line for line in outputs)


def test_copy_and_verify_backup_writes_inventory_and_detects_source_change(
    tmp_path: Path,
) -> None:
    mobile_docs = tmp_path / "Mobile Documents"
    backup_dir = _create_backup_dir(
        mobile_docs,
        "57T9237FN3~net~whatsapp~WhatsApp",
        "15550100",
        files={
            "ChatStorage.sqlite.enc": b"encrypted-db-content",
            "Media.tar": b"encrypted-media-content",
            "._Media.tar": b"appledouble",
            ".DS_Store": b"dsstore",
        },
    )
    cand = helper.discover_backups(mobile_docs)[0]
    snapshots = helper.snapshot_backup_dir(backup_dir)
    dest_dir = tmp_path / "Out"
    outputs: list[str] = []

    collected = helper.copy_and_verify_backup(cand, snapshots, dest_dir, outputs.append)
    assert [c.name for c in collected] == ["ChatStorage.sqlite.enc", "Media.tar"]
    assert not (dest_dir / "._Media.tar").exists()
    assert not (dest_dir / ".DS_Store").exists()

    inv_path = dest_dir / "collection_inventory.json"
    assert inv_path.is_file()
    inv = json.loads(inv_path.read_text(encoding="utf-8"))
    assert inv["format_version"] == 1
    assert inv["total_files"] == 2
    assert inv["total_bytes"] == len(b"encrypted-db-content") + len(b"encrypted-media-content")
    assert inv["files"][0]["sha256"] == hashlib.sha256(b"encrypted-db-content").hexdigest()

    # Simulate mid-copy source mutation
    stale_snap = helper.FileSnapshot(
        name="ChatStorage.sqlite.enc",
        size=999,
        mtime_ns=snapshots[0].mtime_ns,
    )
    with pytest.raises(helper.HelperError, match="Source file changed mid-copy"):
        helper.copy_and_verify_backup(cand, [stale_snap], tmp_path / "Out2", outputs.append)


def test_run_interactive_end_to_end_and_cancel(tmp_path: Path) -> None:
    mobile_docs = tmp_path / "Mobile Documents"
    backup_dir = _create_backup_dir(
        mobile_docs,
        "57T9237FN3~net~whatsapp~WhatsApp",
        "15550100",
        files={"ChatStorage.sqlite.enc": b"db-data"},
        placeholders={".Media.tar.icloud": ("Media.tar", 5)},
    )
    outputs: list[str] = []

    # User cancels at confirmation
    with (
        patch.object(Path, "home", return_value=tmp_path),
        pytest.raises(helper.HelperError, match="Cancelled by user"),
    ):
        helper.run_interactive(
            platform="darwin",
            mobile_docs_root=mobile_docs,
            input_fn=lambda _: "n",
            output_fn=outputs.append,
            poll_interval=0.0,
            stall_timeout=10.0,
        )

    # Full run
    outputs.clear()

    def fake_brctl(path: Path) -> None:
        path.unlink()
        (backup_dir / "Media.tar").write_bytes(b"12345")

    answers = iter(["y", ""])
    with (
        patch.object(Path, "home", return_value=tmp_path),
        patch.object(helper, "trigger_brctl_download", side_effect=fake_brctl),
    ):
        result_dir = helper.run_interactive(
            platform="darwin",
            mobile_docs_root=mobile_docs,
            input_fn=lambda _: next(answers),
            output_fn=outputs.append,
            poll_interval=0.0,
            stall_timeout=10.0,
        )

    assert result_dir == tmp_path / "WhatsApp-iOS-E2E-Backup"
    assert (result_dir / "ChatStorage.sqlite.enc").read_bytes() == b"db-data"
    assert (result_dir / "Media.tar").read_bytes() == b"12345"
    assert (result_dir / "collection_inventory.json").is_file()
    joined = "\n".join(outputs)
    assert "=== WhatsApp Backup Tools - iOS iCloud Helper" in joined
    assert "What's next with wab-archiver:" in joined
    assert "--e2e-key" in joined
    assert "--ios-backup" in joined


def test_run_interactive_keyboard_interrupt_reports_partial_output(tmp_path: Path) -> None:
    mobile_docs = tmp_path / "Mobile Documents"
    _create_backup_dir(
        mobile_docs,
        "57T9237FN3~net~whatsapp~WhatsApp",
        "15550100",
        files={"ChatStorage.sqlite.enc": b"db-data"},
    )
    outputs: list[str] = []
    partial_dir = tmp_path / "WhatsApp-iOS-E2E-Backup"
    partial_dir.mkdir()

    with (
        patch.object(Path, "home", return_value=tmp_path),
        patch.object(helper, "prompt_output_dir", return_value=partial_dir),
        patch.object(helper, "copy_and_verify_backup", side_effect=KeyboardInterrupt),
        pytest.raises(SystemExit) as exc_info,
    ):
        helper.run_interactive(
            platform="darwin",
            mobile_docs_root=mobile_docs,
            input_fn=lambda _: "y",
            output_fn=outputs.append,
            poll_interval=0.0,
            stall_timeout=10.0,
        )

    assert exc_info.value.code == 130
    assert any("Interrupted during output selection and copy." in line for line in outputs)
    # Note: os.linesep/multiline check
    assert any("Partial output folder" in line for line in outputs)
    os.path.exists(partial_dir)


def test_prompt_output_dir_strips_quotes_and_reprompts_on_low_space(tmp_path: Path) -> None:
    default_dir = tmp_path / "DefaultOut"
    alt_dir = tmp_path / "ExternalOut"
    responses = iter(["", f'"{alt_dir}"'])
    outputs: list[str] = []

    def fake_check_space(target_path: Path, required_bytes: int, label: str) -> None:
        if target_path == default_dir:
            raise helper.HelperError("Insufficient free disk space on destination volume")

    with patch.object(helper, "check_free_space", side_effect=fake_check_space):
        chosen = helper.prompt_output_dir(
            default_dir,
            required_bytes=1024,
            input_fn=lambda _: next(responses),
            output_fn=outputs.append,
        )

    assert chosen == alt_dir
    assert any("Insufficient free disk space" in line for line in outputs)


def test_materialize_backup_tracks_partial_file_growth_without_false_stall(
    tmp_path: Path,
) -> None:
    mobile_docs = tmp_path / "Mobile Documents"
    backup_dir = _create_backup_dir(
        mobile_docs,
        "57T9237FN3~net~whatsapp~WhatsApp",
        "15550100",
        files={"ChatStorage.sqlite.enc": b"db"},
    )
    _write_icloud_placeholder(backup_dir / ".Media.tar.icloud", "Media.tar", 10)
    cand = helper.discover_backups(mobile_docs)[0]

    poll_count = 0

    def fake_sleep(_seconds: float) -> None:
        nonlocal poll_count
        poll_count += 1
        media_path = backup_dir / "Media.tar"
        if poll_count == 1:
            (backup_dir / ".Media.tar.icloud").unlink()
            media_path.write_bytes(b"12345")
        elif poll_count == 2:
            media_path.write_bytes(b"1234567890")

    outputs: list[str] = []
    with (
        patch.object(helper, "trigger_brctl_download"),
        patch("wab_helper.icloud.collector.time.sleep", side_effect=fake_sleep),
    ):
        snapshots = helper.materialize_backup(
            cand,
            input_fn=lambda _: pytest.fail("Should not prompt for stall while file is growing"),
            output_fn=outputs.append,
            poll_interval=0.0,
            stall_timeout=180.0,
        )

    assert [s.name for s in snapshots] == ["ChatStorage.sqlite.enc", "Media.tar"]
    assert any("7 B / 12 B" in line for line in outputs)


def test_run_interactive_checks_only_pending_placeholder_bytes_on_home(tmp_path: Path) -> None:
    mobile_docs = tmp_path / "Mobile Documents"
    _create_backup_dir(
        mobile_docs,
        "57T9237FN3~net~whatsapp~WhatsApp",
        "15550100",
        files={"ChatStorage.sqlite.enc": b"x" * 1000},
    )
    out_dir = tmp_path / "ExternalOut"
    checked_home_bytes: list[int] = []

    def fake_check_space(target_path: Path, required_bytes: int, label: str) -> None:
        if label == "home volume":
            checked_home_bytes.append(required_bytes)

    responses = iter(["y", str(out_dir)])
    with (
        patch.object(Path, "home", return_value=tmp_path),
        patch.object(helper, "check_free_space", side_effect=fake_check_space),
    ):
        helper.run_interactive(
            platform="darwin",
            mobile_docs_root=mobile_docs,
            input_fn=lambda _: next(responses),
            output_fn=lambda _: None,
            poll_interval=0.0,
            stall_timeout=10.0,
        )

    assert checked_home_bytes == [0]


def test_run_interactive_handles_eof_and_partial_cleanup_note(tmp_path: Path) -> None:
    mobile_docs = tmp_path / "Mobile Documents"
    _create_backup_dir(
        mobile_docs,
        "57T9237FN3~net~whatsapp~WhatsApp",
        "15550100",
        files={"ChatStorage.sqlite.enc": b"db-data"},
    )
    outputs: list[str] = []

    with (
        patch.object(Path, "home", return_value=tmp_path),
        pytest.raises(helper.HelperError, match="EOF"),
    ):
        helper.run_interactive(
            platform="darwin",
            mobile_docs_root=mobile_docs,
            input_fn=lambda _: (_ for _ in ()).throw(EOFError()),
            output_fn=outputs.append,
            poll_interval=0.0,
            stall_timeout=10.0,
        )

    assert any("Interrupted during discovery." in line for line in outputs)

    outputs.clear()
    partial_dir = tmp_path / "PartialOut"
    partial_dir.mkdir()
    with (
        patch.object(Path, "home", return_value=tmp_path),
        patch.object(helper, "prompt_output_dir", return_value=partial_dir),
        patch.object(
            helper, "copy_and_verify_backup", side_effect=helper.HelperError("mid-copy fail")
        ),
        pytest.raises(helper.HelperError, match="mid-copy fail"),
    ):
        helper.run_interactive(
            platform="darwin",
            mobile_docs_root=mobile_docs,
            input_fn=lambda _: "y",
            output_fn=outputs.append,
            poll_interval=0.0,
            stall_timeout=10.0,
        )

    assert any("Partial output folder" in line for line in outputs)


def test_select_candidate_rejects_non_ascii_digits(tmp_path: Path) -> None:
    c1 = helper.BackupCandidate(
        container_name="c1",
        app_label="WhatsApp",
        account_name="15550100",
        backup_dir=tmp_path / "b1",
        materialized_files=(),
        placeholders=(),
        estimated_date=None,
        date_source="unknown",
        estimated_bytes=100,
    )
    c2 = helper.BackupCandidate(
        container_name="c2",
        app_label="WhatsApp Business",
        account_name="15550101",
        backup_dir=tmp_path / "b2",
        materialized_files=(),
        placeholders=(),
        estimated_date=None,
        date_source="unknown",
        estimated_bytes=200,
    )
    outputs: list[str] = []
    # U+0662 (Arabic-Indic digit 2) and U+00B2 (superscript 2) must be rejected.
    answers = iter(["\u0662", "\u00b2", "2"])
    selected = helper.select_candidate([c1, c2], lambda _: next(answers), outputs.append)
    assert selected == c2
    assert sum("Please enter a number between 1 and 2." in line for line in outputs) == 2


def test_parse_icloud_placeholder_and_scan_handle_toctou_race(tmp_path: Path) -> None:
    ph = tmp_path / ".Media.tar.icloud"
    _write_icloud_placeholder(ph, "Media.tar", 4096)

    with (
        patch.object(Path, "open", side_effect=FileNotFoundError("vanished")),
        pytest.raises(FileNotFoundError),
    ):
        helper.parse_icloud_placeholder(ph)

    (tmp_path / "ChatStorage.sqlite.enc").write_bytes(b"db-bytes")
    orig_parse = helper.parse_icloud_placeholder

    def flaky_parse(path: Path) -> helper.PlaceholderInfo:
        if path.name == ".Media.tar.icloud":
            raise FileNotFoundError("materialized mid-scan")
        return orig_parse(path)

    with patch.object(helper, "parse_icloud_placeholder", side_effect=flaky_parse):
        remaining, ready_files, ready_bytes, in_progress = helper._scan_materialization_state(
            tmp_path, {"ChatStorage.sqlite.enc": 8, "Media.tar": 4096}
        )

    assert remaining == []
    assert ready_files == 1
    assert ready_bytes == 8
    assert in_progress == 0


def test_copy_and_verify_backup_raises_helper_error_if_source_vanishes(tmp_path: Path) -> None:
    mobile_docs = tmp_path / "Mobile Documents"
    backup_dir = _create_backup_dir(
        mobile_docs,
        "57T9237FN3~net~whatsapp~WhatsApp",
        "15550100",
        files={"ChatStorage.sqlite.enc": b"db-bytes"},
    )
    cand = helper.discover_backups(mobile_docs)[0]
    snapshots = helper.snapshot_backup_dir(backup_dir)

    with (
        patch.object(helper, "_copy_file_with_sha256", side_effect=FileNotFoundError("gone")),
        pytest.raises(helper.HelperError, match="Source file disappeared during copy"),
    ):
        helper.copy_and_verify_backup(cand, snapshots, tmp_path / "OutVanished", lambda _: None)
