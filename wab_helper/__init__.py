"""Unified, stdlib-only desktop helper suite for WhatsApp Backup Tools.

Provides ``wab-helper`` (installed via pip) and the standalone ``wab-helper.pyz``
zipapp for machines where ``whatsapp-backup-tools`` is not installed.
"""

from __future__ import annotations

import importlib
import importlib.metadata
import tomllib
from pathlib import Path

_PACKAGE_NAME = "whatsapp-backup-tools"


def get_version() -> str | None:
    """Resolve the package version across zipapp, installed, and source modes."""
    try:
        version_mod = importlib.import_module("wab_helper._version")
        embedded = getattr(version_mod, "__version__", None)
        if isinstance(embedded, str) and embedded:
            return embedded
    except ImportError:
        pass

    try:
        return importlib.metadata.version(_PACKAGE_NAME)
    except importlib.metadata.PackageNotFoundError:
        pass

    pyproject = Path(__file__).resolve().parent.parent / "pyproject.toml"
    if pyproject.is_file():
        try:
            data = tomllib.loads(pyproject.read_text(encoding="utf-8"))
            project_version = data.get("project", {}).get("version")
            if isinstance(project_version, str) and project_version:
                return project_version
        except (OSError, tomllib.TOMLDecodeError):
            pass

    return None


def format_bytes(num_bytes: int) -> str:
    """Format a byte count into a human-readable IEC-style string."""
    value = float(num_bytes)
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if value < 1024.0 or unit == "TB":
            return f"{value:.1f} {unit}" if unit != "B" else f"{int(value)} B"
        value /= 1024.0
    return f"{num_bytes} B"


__all__ = ["format_bytes", "get_version"]
