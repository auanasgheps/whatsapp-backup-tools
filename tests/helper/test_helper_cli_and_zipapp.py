"""Tests for unified wab_helper CLI routing, stdlib purity, and standalone zipapp."""

from __future__ import annotations

import ast
import importlib
import importlib.metadata
import subprocess
import sys
import types
from pathlib import Path
from unittest.mock import patch

import pytest
from tools import build_helper_zipapp
from wab_helper import cli as helper_cli
from wab_helper import format_bytes, get_version

_REPO_ROOT = Path(__file__).resolve().parent.parent.parent
_HELPER_DIR = _REPO_ROOT / "wab_helper"

pytestmark = pytest.mark.helper


def test_all_wab_helper_modules_are_stdlib_only() -> None:
    """Every module inside wab_helper/ must strictly import only stdlib or wab_helper.*."""
    py_files = sorted(_HELPER_DIR.rglob("*.py"))
    assert py_files, "Expected Python modules under wab_helper/"
    stdlib_names = sys.stdlib_module_names

    for src_file in py_files:
        tree = ast.parse(src_file.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    root = alias.name.split(".", 1)[0]
                    assert root in stdlib_names, (
                        f"Non-stdlib import in {src_file.relative_to(_REPO_ROOT)}: {root}"
                    )
            elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module is not None:
                root = node.module.split(".", 1)[0]
                if root == "wab_helper":
                    continue
                assert root in stdlib_names, (
                    f"Non-stdlib import in {src_file.relative_to(_REPO_ROOT)}: {root}"
                )


def test_get_version_returns_string() -> None:
    version = get_version()
    assert isinstance(version, str)
    assert version


def test_get_version_resolution_precedence(monkeypatch: pytest.MonkeyPatch) -> None:
    """Verify zipapp embedded version, metadata fallback, and malformed pyproject fallback."""
    fake_ver_mod = types.SimpleNamespace(__version__="9.9.9-zipapp")
    real_import = importlib.import_module

    def _with_embedded(name: str, package: str | None = None):
        if name == "wab_helper._version":
            return fake_ver_mod
        return real_import(name, package)

    monkeypatch.setattr(importlib, "import_module", _with_embedded)
    assert get_version() == "9.9.9-zipapp"

    def _no_embedded(name: str, package: str | None = None):
        if name == "wab_helper._version":
            raise ImportError("no embedded version")
        return real_import(name, package)

    monkeypatch.setattr(importlib, "import_module", _no_embedded)
    monkeypatch.setattr(
        importlib.metadata,
        "version",
        lambda _name: (_ for _ in ()).throw(importlib.metadata.PackageNotFoundError()),
    )
    with patch.object(Path, "read_text", return_value="[invalid toml"):
        assert get_version() is None

    with patch.object(Path, "is_file", return_value=False):
        assert get_version() is None


@pytest.mark.parametrize(
    ("num_bytes", "expected"),
    [
        (0, "0 B"),
        (512, "512 B"),
        (1023, "1023 B"),
        (1024, "1.0 KB"),
        (1536, "1.5 KB"),
        (1024**2, "1.0 MB"),
        (1024**3, "1.0 GB"),
        (1024**4, "1.0 TB"),
        (2048 * 1024**4, "2048.0 TB"),
    ],
)
def test_format_bytes_iec_units(num_bytes: int, expected: str) -> None:
    assert format_bytes(num_bytes) == expected


def test_cli_version_flag(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit) as exc_info:
        helper_cli.main(["--version"])
    assert exc_info.value.code == 0
    out = capsys.readouterr().out
    assert out.startswith("wab-helper ")


def test_cli_dispatches_web_export_list_profiles(tmp_path: Path) -> None:
    with (
        patch("wab_helper.wa_web.cli.discover_profiles", return_value=[]),
        patch("pathlib.Path.home", return_value=tmp_path),
    ):
        rc = helper_cli.main(["web-export", "--list-profiles"])
    assert rc == 1


def test_cli_dispatches_icloud_backup_non_macos(capsys: pytest.CaptureFixture[str]) -> None:
    with patch("wab_helper.icloud.collector.sys.platform", "win32"):
        rc = helper_cli.main(["icloud-backup"])
    assert rc == 1
    assert "only runs on macOS" in capsys.readouterr().err


def test_zipapp_builds_and_runs_isolated(tmp_path: Path) -> None:
    """Build wab-helper.pyz and run it with ``python -I`` completely outside the repo."""
    pyz_path = tmp_path / "wab-helper.pyz"
    built = build_helper_zipapp.build_zipapp(pyz_path)
    assert built.is_file()
    assert built.stat().st_size > 0

    version_proc = subprocess.run(
        [sys.executable, "-I", str(built), "--version"],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        check=False,
    )
    assert version_proc.returncode == 0, version_proc.stderr
    assert version_proc.stdout.strip().startswith("wab-helper ")

    help_proc = subprocess.run(
        [sys.executable, "-I", str(built), "--help"],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        check=False,
    )
    assert help_proc.returncode == 0, help_proc.stderr
    assert "web-export" in help_proc.stdout
    assert "icloud-backup" in help_proc.stdout


def test_wab_helper_main_module_entrypoint() -> None:
    import runpy

    with (
        patch("wab_helper.cli.main", return_value=0) as mock_main,
        pytest.raises(SystemExit) as exc_info,
    ):
        runpy.run_module("wab_helper", run_name="__main__")
    assert exc_info.value.code == 0
    mock_main.assert_called_once()


def test_wab_helper_main_script_path_entrypoint() -> None:
    import runpy

    main_file = _HELPER_DIR / "__main__.py"
    with (
        patch("wab_helper.cli.main", return_value=42) as mock_main,
        pytest.raises(SystemExit) as exc_info,
    ):
        runpy.run_path(str(main_file), run_name="__main__")
    assert exc_info.value.code == 42
    mock_main.assert_called_once()
