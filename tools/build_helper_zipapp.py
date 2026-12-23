"""Build the standalone, zero-dependency ``wab-helper.pyz`` zipapp archive.

Uses Python 3.11+ standard library modules only.
"""

from __future__ import annotations

import argparse
import shutil
import tempfile
import tomllib
import zipapp
from collections.abc import Sequence
from pathlib import Path

_REPO_ROOT = Path(__file__).resolve().parent.parent
_DEFAULT_OUTPUT = _REPO_ROOT / "dist-helper" / "wab-helper.pyz"
_HELPER_PACKAGE_DIR = _REPO_ROOT / "wab_helper"
_PYPROJECT_PATH = _REPO_ROOT / "pyproject.toml"

_MAIN_ENTRY = """from wab_helper.cli import main

if __name__ == "__main__":
    raise SystemExit(main())
"""


def _read_project_version(pyproject_path: Path) -> str:
    data = tomllib.loads(pyproject_path.read_text(encoding="utf-8"))
    version = data.get("project", {}).get("version")
    if not isinstance(version, str) or not version:
        raise RuntimeError(f"Could not read [project].version from {pyproject_path}")
    return version


def _ignore_build_artifacts(directory: str, names: list[str]) -> set[str]:
    del directory
    ignored: set[str] = set()
    for name in names:
        if name == "__pycache__" or name == "_version.py" or name.endswith((".pyc", ".pyo")):
            ignored.add(name)
    return ignored


def build_zipapp(output_path: Path) -> Path:
    """Create a standalone ``wab-helper.pyz`` archive at ``output_path``."""
    if not _HELPER_PACKAGE_DIR.is_dir():
        raise FileNotFoundError(f"Helper package directory not found: {_HELPER_PACKAGE_DIR}")

    version = _read_project_version(_PYPROJECT_PATH)
    resolved_output = output_path.resolve()
    resolved_output.parent.mkdir(parents=True, exist_ok=True)

    with tempfile.TemporaryDirectory(prefix="wab_helper_zipapp_") as tmp_dir:
        staging_root = Path(tmp_dir)
        staged_pkg = staging_root / "wab_helper"
        shutil.copytree(
            _HELPER_PACKAGE_DIR,
            staged_pkg,
            ignore=_ignore_build_artifacts,
        )
        (staged_pkg / "_version.py").write_text(
            f'__version__ = "{version}"\n',
            encoding="utf-8",
        )
        (staging_root / "__main__.py").write_text(_MAIN_ENTRY, encoding="utf-8")

        zipapp.create_archive(
            staging_root,
            target=resolved_output,
            interpreter="/usr/bin/env python3",
            compressed=True,
        )

    return resolved_output


def main(argv: Sequence[str] | None = None) -> int:
    """CLI entrypoint for building ``wab-helper.pyz``."""
    parser = argparse.ArgumentParser(
        description="Build the standalone wab-helper.pyz zipapp archive."
    )
    parser.add_argument(
        "-o",
        "--output",
        type=Path,
        default=_DEFAULT_OUTPUT,
        help=f"Output .pyz path (default: {_DEFAULT_OUTPUT})",
    )
    args = parser.parse_args(list(argv) if argv is not None else None)
    built = build_zipapp(args.output)
    print(f"Built standalone zipapp: {built} ({built.stat().st_size} bytes)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
