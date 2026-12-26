"""Shared pagination parameter parsers and Apple-epoch boundary helpers."""

from __future__ import annotations

from ..sql_builder import ios_apple_lower_bound, ios_apple_upper_bound


class InvalidMessageQueryError(ValueError):
    """Raised when client-supplied message pagination or jump query parameters are invalid."""


def _ios_apple_bound(ms_val: int, inclusive: bool, is_upper: bool) -> tuple[str, float]:
    """Return (SQLite operator, Apple CoreData timestamp) for a Unix-ms boundary."""
    if is_upper:
        return ios_apple_upper_bound(ms_val, inclusive)
    return ios_apple_lower_bound(ms_val, inclusive)


def _parse_limit_param(raw: str | None, default: int, max_limit: int) -> int:
    """Parse a positive integer limit query parameter clamped to [1, max_limit]."""
    if raw is None or raw == "":
        return default
    try:
        val = int(raw)
    except (ValueError, TypeError):
        return default
    return max(1, min(val, max_limit))


def _parse_cursor_id(raw: str | None) -> int | None:
    """Parse the optional tie-breaking message id of a pagination cursor."""
    if raw is None or raw == "":
        return None
    try:
        return int(raw)
    except ValueError:
        raise InvalidMessageQueryError(f"cursor_id must be an integer, got {raw!r}") from None
