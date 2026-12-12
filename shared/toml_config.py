"""TOML configuration loader with automatic Windows backslash path conversion."""

from __future__ import annotations

import re
import sys
import tomllib
from typing import Any

_QUOTED_STR_RE = re.compile(r'"([^"\r\n]*)"')


def _has_control_chars_in_keys(data: Any, path_keys: frozenset[str]) -> bool:
    """Return True if any path-typed string value contains ASCII control chars (< 0x20)."""
    if not isinstance(data, dict):
        return False
    for key, value in data.items():
        if key in path_keys:
            items = value if isinstance(value, list) else [value]
            if any(isinstance(item, str) and any(ord(ch) < 32 for ch in item) for item in items):
                return True
        elif isinstance(value, dict) and _has_control_chars_in_keys(value, path_keys):
            return True
    return False


def load_toml_with_path_fix(
    path: str,
    path_keys: frozenset[str] = frozenset(),
) -> dict[str, Any]:
    """Load a TOML file, converting unescaped Windows backslashes to forward slashes in place.

    Handles both syntax errors (e.g. ``C:\\Users\\...`` or trailing ``\\"``) and
    valid-escape collisions in path keys (e.g. ``C:\\temp\\new`` parsed as tab/newline).
    """
    with open(path, "rb") as f:
        raw = f.read()
    text = raw.decode("utf-8-sig")

    needs_fix = False
    parsed: dict[str, Any] = {}
    try:
        parsed = tomllib.loads(text)
        if path_keys and "\\" in text and _has_control_chars_in_keys(parsed, path_keys):
            needs_fix = True
    except tomllib.TOMLDecodeError:
        needs_fix = True

    if not needs_fix:
        return parsed

    fixed = _QUOTED_STR_RE.sub(lambda m: '"' + m.group(1).replace("\\", "/") + '"', text)
    result = tomllib.loads(fixed)
    with open(path, "wb") as f:
        f.write(fixed.encode("utf-8"))
    print(
        f"NOTE: Backslashes in paths in {path} were automatically converted "
        "to forward slashes and the file was updated.",
        file=sys.stderr,
    )
    return result
