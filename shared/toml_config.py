"""TOML configuration loader with automatic Windows backslash path conversion."""

from __future__ import annotations

import contextlib
import os
import sys
import tempfile
import tomllib
from typing import Any

_BARE_KEY_CHARS = frozenset("ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789_-")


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


class _TomlPathRewriter:
    """Scanner that rewrites backslashes to forward slashes strictly in ``path_keys`` values."""

    def __init__(self, text: str, path_keys: frozenset[str]) -> None:
        self._text = text
        self._n = len(text)
        self._i = 0
        self._out: list[str] = []
        self._path_keys = path_keys

    def _copy_slice(self, end: int) -> None:
        if end > self._i:
            self._out.append(self._text[self._i : end])
            self._i = end

    def _skip_horizontal_ws(self) -> None:
        j = self._i
        while j < self._n and self._text[j] in " \t":
            j += 1
        self._copy_slice(j)

    def _skip_ws(self) -> None:
        j = self._i
        while j < self._n and self._text[j] in " \t\r\n":
            j += 1
        self._copy_slice(j)

    def _copy_to_eol(self) -> None:
        j = self._i
        while j < self._n and self._text[j] != "\n":
            j += 1
        self._copy_slice(j)

    def _copy_multiline_basic_string(self) -> None:
        j = self._i + 3
        while j < self._n:
            ch = self._text[j]
            if ch == "\\" and j + 1 < self._n:
                j += 2
                continue
            if self._text.startswith('"""', j):
                j += 3
                extra = 0
                while j < self._n and self._text[j] == '"' and extra < 2:
                    j += 1
                    extra += 1
                break
            j += 1
        self._copy_slice(j)

    def _copy_multiline_literal_string(self) -> None:
        j = self._i + 3
        while j < self._n:
            if self._text.startswith("'''", j):
                j += 3
                extra = 0
                while j < self._n and self._text[j] == "'" and extra < 2:
                    j += 1
                    extra += 1
                break
            j += 1
        self._copy_slice(j)

    def _copy_basic_string(self, rewrite_backslashes: bool) -> None:
        if self._text.startswith('"""', self._i):
            self._copy_multiline_basic_string()
            return

        if rewrite_backslashes:
            start = self._i + 1
            j = start
            while j < self._n and self._text[j] not in '"\r\n':
                j += 1
            if j < self._n and self._text[j] == '"':
                inner = self._text[start:j].replace("\\", "/")
                self._out.append('"' + inner + '"')
                self._i = j + 1
            else:
                self._copy_slice(j)
            return

        j = self._i + 1
        while j < self._n:
            ch = self._text[j]
            if ch == "\\" and j + 1 < self._n and self._text[j + 1] not in "\r\n":
                j += 2
                continue
            if ch == '"':
                j += 1
                break
            if ch in "\r\n":
                break
            j += 1
        self._copy_slice(j)

    def _copy_literal_string(self) -> None:
        if self._text.startswith("'''", self._i):
            self._copy_multiline_literal_string()
            return
        j = self._i + 1
        while j < self._n and self._text[j] not in "'\r\n":
            j += 1
        if j < self._n and self._text[j] == "'":
            j += 1
        self._copy_slice(j)

    def _parse_key_segment(self) -> str | None:
        if self._i >= self._n:
            return None
        ch = self._text[self._i]
        if ch == '"' and not self._text.startswith('"""', self._i):
            start = self._i
            self._copy_basic_string(False)
            raw = self._text[start : self._i]
            return raw[1:-1] if len(raw) >= 2 and raw.endswith('"') else None
        if ch == "'" and not self._text.startswith("'''", self._i):
            start = self._i
            self._copy_literal_string()
            raw = self._text[start : self._i]
            return raw[1:-1] if len(raw) >= 2 and raw.endswith("'") else None
        j = self._i
        while j < self._n and self._text[j] in _BARE_KEY_CHARS:
            j += 1
        if j == self._i:
            return None
        segment = self._text[self._i : j]
        self._copy_slice(j)
        return segment

    def _parse_dotted_key(self) -> str | None:
        leaf = self._parse_key_segment()
        if leaf is None:
            return None
        while self._i < self._n:
            self._skip_horizontal_ws()
            if self._i < self._n and self._text[self._i] == ".":
                self._copy_slice(self._i + 1)
                self._skip_horizontal_ws()
                next_seg = self._parse_key_segment()
                if next_seg is None:
                    return None
                leaf = next_seg
            else:
                break
        return leaf

    def _copy_array(self, is_path: bool) -> None:
        self._copy_slice(self._i + 1)  # '['
        while self._i < self._n:
            self._skip_ws()
            if self._i >= self._n:
                break
            ch = self._text[self._i]
            if ch == "#":
                self._copy_to_eol()
                continue
            if ch == "]":
                self._copy_slice(self._i + 1)
                break
            if ch == ",":
                self._copy_slice(self._i + 1)
                continue
            prev = self._i
            self._copy_value(is_path)
            if self._i == prev:
                self._copy_slice(self._i + 1)

    def _copy_inline_table(self) -> None:
        self._copy_slice(self._i + 1)  # '{'
        while self._i < self._n:
            self._skip_ws()
            if self._i >= self._n:
                break
            ch = self._text[self._i]
            if ch == "#":
                self._copy_to_eol()
                continue
            if ch == "}":
                self._copy_slice(self._i + 1)
                break
            if ch == ",":
                self._copy_slice(self._i + 1)
                continue
            prev = self._i
            leaf = self._parse_dotted_key()
            self._skip_horizontal_ws()
            if leaf is not None and self._i < self._n and self._text[self._i] == "=":
                self._copy_slice(self._i + 1)
                self._copy_value(leaf in self._path_keys)
            elif self._i == prev:
                self._copy_slice(self._i + 1)

    def _copy_value(self, is_path: bool) -> None:
        self._skip_horizontal_ws()
        if self._i >= self._n:
            return
        ch = self._text[self._i]
        if ch == '"':
            self._copy_basic_string(is_path)
        elif ch == "'":
            self._copy_literal_string()
        elif ch == "[":
            self._copy_array(is_path)
        elif ch == "{":
            self._copy_inline_table()
        else:
            j = self._i
            while j < self._n and self._text[j] not in ",]}#\r\n":
                j += 1
            self._copy_slice(j)

    def rewrite(self) -> str:
        while self._i < self._n:
            self._skip_ws()
            if self._i >= self._n:
                break
            ch = self._text[self._i]
            if ch in "#[":
                self._copy_to_eol()
                continue
            prev = self._i
            leaf = self._parse_dotted_key()
            self._skip_horizontal_ws()
            if leaf is not None and self._i < self._n and self._text[self._i] == "=":
                self._copy_slice(self._i + 1)
                self._copy_value(leaf in self._path_keys)
            else:
                self._copy_to_eol()
                if self._i == prev and self._i < self._n:
                    self._copy_slice(self._i + 1)
        return "".join(self._out)


def _fix_path_key_backslashes(text: str, path_keys: frozenset[str]) -> str:
    """Convert backslashes to forward slashes strictly in basic-string values of *path_keys*."""
    if not path_keys:
        return text
    return _TomlPathRewriter(text, path_keys).rewrite()


def _atomic_write_text(path: str, content: str) -> None:
    """Write *content* to *path* atomically via a same-directory temporary file and ``os.replace``."""
    parent = os.path.dirname(os.path.abspath(path))
    tmp_path: str | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="wb",
            prefix=".toml_fix_",
            suffix=".tmp",
            dir=parent,
            delete=False,
        ) as f:
            tmp_path = f.name
            f.write(content.encode("utf-8"))
        os.replace(tmp_path, path)
        tmp_path = None
    finally:
        if tmp_path is not None:
            with contextlib.suppress(OSError):
                os.remove(tmp_path)


def load_toml_with_path_fix(
    path: str,
    path_keys: frozenset[str] = frozenset(),
) -> dict[str, Any]:
    """Load a TOML file, converting unescaped Windows backslashes to forward slashes in place.

    Only basic-string values (including arrays of strings) under *path_keys* are rewritten;
    passwords, other strings, comments, literal strings, and multiline strings are never altered.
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
        if not path_keys:
            raise
        needs_fix = True

    if not needs_fix:
        return parsed

    fixed = _fix_path_key_backslashes(text, path_keys)
    result = tomllib.loads(fixed)
    if fixed != text:
        try:
            _atomic_write_text(path, fixed)
        except OSError as exc:
            print(
                f"WARNING: Backslashes in paths in {path} were converted in memory, "
                f"but the file could not be updated ({exc}).",
                file=sys.stderr,
            )
        else:
            print(
                f"NOTE: Backslashes in paths in {path} were automatically converted "
                "to forward slashes and the file was updated.",
                file=sys.stderr,
            )
    return result
