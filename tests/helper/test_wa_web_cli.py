"""Unit tests for wab_helper.wa_web.cli argument handling, selection, and export dispatch."""

from __future__ import annotations

from pathlib import Path
from unittest.mock import patch

import pytest
from wab_helper.wa_web import cli as web_cli
from wab_helper.wa_web.models import BrowserLockedError, DiscoveredProfile, ExporterError

pytestmark = pytest.mark.helper


def _make_profile(
    browser_name: str,
    profile_folder: str,
    profile_display_name: str,
    tmp_path: Path,
    wa_phone: str | None = None,
    wa_pushname: str | None = None,
    is_locked: bool = False,
    lock_reason: str = "",
    browser_account_email: str | None = None,
    last_active_ts: float | None = None,
    storage_size_bytes: int | None = None,
) -> DiscoveredProfile:
    user_data_dir = tmp_path / browser_name
    return DiscoveredProfile(
        browser_name=browser_name,
        user_data_dir=user_data_dir,
        profile_folder=profile_folder,
        profile_display_name=profile_display_name,
        profile_dir=user_data_dir / profile_folder,
        leveldb_dir=user_data_dir / profile_folder / "IndexedDB" / "wa.leveldb",
        cache_dirs=(),
        is_locked=is_locked,
        lock_reason=lock_reason,
        wa_phone=wa_phone,
        wa_pushname=wa_pushname,
        browser_account_email=browser_account_email,
        last_active_ts=last_active_ts,
        storage_size_bytes=storage_size_bytes,
    )


def test_filter_profiles_by_browser_and_profile(tmp_path: Path) -> None:
    p1 = _make_profile("Chrome", "Default", "Alice Work", tmp_path)
    p2 = _make_profile("Microsoft Edge", "Profile 1", "Personal", tmp_path)

    assert web_cli._filter_profiles([p1, p2], " chrome ", None) == [p1]
    assert web_cli._filter_profiles([p1, p2], None, "profile 1") == [p2]
    assert web_cli._filter_profiles([p1, p2], None, "alice work") == [p1]
    assert web_cli._filter_profiles([p1, p2], "Brave", None) == []


def test_print_discovery_summary_variants(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    p_phone_only = _make_profile(
        "Chrome",
        "Default",
        "Default",
        tmp_path,
        wa_phone="+15550101",
        browser_account_email="alice@example.com",
        last_active_ts=1700000000.0,
        storage_size_bytes=2048,
    )
    p_full = _make_profile(
        "Brave",
        "Profile 2",
        "Work",
        tmp_path,
        wa_phone="+15550102",
        wa_pushname="Bob",
        is_locked=True,
        lock_reason="LOCK held",
    )
    web_cli._print_discovery_summary([p_phone_only, p_full])
    out = capsys.readouterr().out
    assert "Found 2 WhatsApp Web browser profile(s):" in out
    assert "Account:   +15550101" in out
    assert "Account:   +15550102 (Bob)" in out
    assert "Browser:   alice@example.com" in out
    assert "2.0 KB" in out
    assert "LOCKED (LOCK held)" in out
    assert "Note: Brave is currently running and using its profile." in out
    assert "Please close Brave completely" in out

    p_other_locked = _make_profile(
        "Chrome",
        "Default",
        "Personal",
        tmp_path,
        is_locked=True,
        lock_reason="LOCK held",
    )
    web_cli._print_discovery_summary([p_other_locked, p_full])
    out_multi = capsys.readouterr().out
    assert "Note: Brave, Chrome are currently running and using their profiles." in out_multi


def test_select_profile_interactive_single_paths(tmp_path: Path) -> None:
    prof = _make_profile("Chrome", "Default", "Alice", tmp_path)

    assert web_cli._select_profile_interactive([prof], auto_yes=True) is prof

    with patch("builtins.input", return_value="y"):
        assert web_cli._select_profile_interactive([prof], auto_yes=False) is prof

    with patch("builtins.input", return_value=""):
        assert web_cli._select_profile_interactive([prof], auto_yes=False) is prof

    with (
        patch("builtins.input", return_value="n"),
        pytest.raises(ExporterError, match="cancelled"),
    ):
        web_cli._select_profile_interactive([prof], auto_yes=False)


def test_select_profile_interactive_locked_single_and_multi(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    locked_prof = _make_profile(
        "Chrome",
        "Default",
        "Alice",
        tmp_path,
        is_locked=True,
        lock_reason="LOCK held",
    )
    unlocked_prof = _make_profile("Edge", "Profile 1", "Bob", tmp_path)

    with pytest.raises(BrowserLockedError, match="close Chrome completely"):
        web_cli._select_profile_interactive([locked_prof], auto_yes=True)

    # Single locked profile: still locked on first retry, unlocked on second, then proceed.
    with (
        patch(
            "wab_helper.wa_web.cli.probe_profile_lock",
            side_effect=[(True, "LOCK held"), (False, "")],
        ) as mock_probe,
        patch("builtins.input", side_effect=["y", "", "y"]),
    ):
        chosen = web_cli._select_profile_interactive([locked_prof], auto_yes=False)
    assert chosen.is_locked is False
    assert mock_probe.call_count == 2
    assert "Chrome profile 'Default' is now ready." in capsys.readouterr().out

    # Single locked profile: user declines to re-check.
    with (
        patch("builtins.input", return_value="n"),
        pytest.raises(ExporterError, match="cancelled"),
    ):
        web_cli._select_profile_interactive([locked_prof], auto_yes=False)

    # Multi-profile: user picks locked profile, closes browser, re-check succeeds.
    with (
        patch("wab_helper.wa_web.cli.probe_profile_lock", return_value=(False, "")),
        patch("builtins.input", side_effect=["1", "y"]),
    ):
        chosen_multi = web_cli._select_profile_interactive(
            [locked_prof, unlocked_prof], auto_yes=False
        )
    assert chosen_multi.browser_name == "Chrome"
    assert chosen_multi.is_locked is False

    # Firefox/gecko re-check uses probe_firefox_lock.
    ff_locked = DiscoveredProfile(
        browser_name="Firefox",
        user_data_dir=tmp_path / "Firefox",
        profile_folder="abc.default",
        profile_display_name="default",
        profile_dir=tmp_path / "Firefox" / "abc.default",
        leveldb_dir=tmp_path / "Firefox" / "abc.default" / "storage",
        cache_dirs=(),
        is_locked=True,
        lock_reason="parent.lock in use",
        engine="gecko",
    )
    with (
        patch("wab_helper.wa_web.cli.probe_firefox_lock", return_value=(False, "")) as mock_ff,
        patch("builtins.input", side_effect=["y", "y"]),
    ):
        chosen_ff = web_cli._select_profile_interactive([ff_locked], auto_yes=False)
    assert chosen_ff.is_locked is False
    mock_ff.assert_called_once()


def test_select_profile_interactive_multi_paths(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    p1 = _make_profile("Chrome", "Default", "Alice", tmp_path)
    p2 = _make_profile("Edge", "Profile 1", "Bob", tmp_path)

    with pytest.raises(ExporterError, match="Multiple WhatsApp Web profiles"):
        web_cli._select_profile_interactive([p1, p2], auto_yes=True)

    with patch("builtins.input", side_effect=["abc", "9", "2"]):
        chosen = web_cli._select_profile_interactive([p1, p2], auto_yes=False)
    assert chosen is p2
    assert "Please enter a number between 1 and 2" in capsys.readouterr().out

    with (
        patch("builtins.input", return_value="q"),
        pytest.raises(ExporterError, match="cancelled"),
    ):
        web_cli._select_profile_interactive([p1, p2], auto_yes=False)


def test_main_list_profiles_and_no_match(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    prof = _make_profile("Chrome", "Default", "Alice", tmp_path)

    with (
        patch("wab_helper.wa_web.cli.discover_profiles", return_value=[prof]),
        patch("pathlib.Path.home", return_value=tmp_path),
    ):
        rc_list = web_cli.main(["--list-profiles"])
    assert rc_list == 0
    assert "Chrome - Default [Alice]" in capsys.readouterr().out

    with (
        patch("wab_helper.wa_web.cli.discover_profiles", return_value=[]),
        patch("pathlib.Path.home", return_value=tmp_path),
    ):
        rc_empty = web_cli.main(["--yes"])
    assert rc_empty == 1
    assert "No browser profiles" in capsys.readouterr().err


def test_main_export_success_and_error(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    prof = _make_profile("Chrome", "Default", "Alice", tmp_path)
    out_zip = tmp_path / "export.zip"
    fake_manifest = {
        "contacts": [{"id": "15550101", "avatar_file": "avatars/a.jpg"}],
        "groups": [{"id": "120363000001", "avatar_file": "avatars/a.jpg"}],
        "lid_mappings": {"900001": "15550101"},
    }

    with (
        patch("wab_helper.wa_web.cli.discover_profiles", return_value=[prof]),
        patch("pathlib.Path.home", return_value=tmp_path),
        patch("wab_helper.wa_web.cli.export_profile_to_zip", return_value=fake_manifest),
    ):
        rc_ok = web_cli.main(["-o", str(out_zip), "-y", "-v"])
    assert rc_ok == 0
    out = capsys.readouterr().out
    assert "Reading LevelDB from" in out
    assert "Contacts extracted: 1" in out
    assert "Groups extracted:   1" in out
    assert "@lid mappings:      1" in out
    assert "Avatars bundled:    1" in out

    # Default output path + ExporterError handling
    with (
        patch("wab_helper.wa_web.cli.discover_profiles", return_value=[prof]),
        patch("pathlib.Path.home", return_value=tmp_path),
        patch(
            "wab_helper.wa_web.cli.export_profile_to_zip",
            side_effect=ExporterError("database locked"),
        ),
    ):
        rc_err = web_cli.main(["-y"])
    assert rc_err == 1
    assert "Error: database locked" in capsys.readouterr().err


def test_select_profile_rejects_non_ascii_digits(tmp_path: Path) -> None:
    p1 = _make_profile("Chrome", "Default", "One", tmp_path)
    p2 = _make_profile("Brave", "Profile 1", "Two", tmp_path)
    with patch("builtins.input", side_effect=["\u0662", "\u00b2", "2"]):
        chosen = web_cli._select_profile_interactive([p1, p2], auto_yes=False)
    assert chosen == p2


def test_main_handles_interrupt_eof_and_oserror(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    prof = _make_profile("Chrome", "Default", "Alice", tmp_path)

    for exc, expected_rc, expected_msg in (
        (KeyboardInterrupt(), 130, "Cancelled by user"),
        (EOFError(), 1, "Input ended unexpectedly"),
        (OSError("disk full"), 1, "Error: disk full"),
    ):
        with (
            patch("wab_helper.wa_web.cli.discover_profiles", return_value=[prof]),
            patch("pathlib.Path.home", return_value=tmp_path),
            patch("wab_helper.wa_web.cli.export_profile_to_zip", side_effect=exc),
        ):
            rc = web_cli.main(["-y"])
        assert rc == expected_rc
        assert expected_msg in capsys.readouterr().err
