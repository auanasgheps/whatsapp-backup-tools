"""Shared media gallery constants, query param parsers, and archive candidate scoring."""

from __future__ import annotations

_NON_GALLERY_TYPES = ("text", "service", "deleted", "poll", "location", "live_location", "omitted")


def _parse_optional_int(raw: str | None) -> int | None:
    """Parse an optional integer query parameter (accepting numeric strings), returning None if invalid."""
    if raw is None or raw == "":
        return None
    try:
        return int(float(raw))
    except (ValueError, TypeError):
        return None


def _parse_optional_limit(raw: str | None, max_limit: int = 500) -> int | None:
    """Parse an optional positive integer limit clamped to [1, max_limit], returning None if invalid."""
    if raw is None or raw == "":
        return None
    try:
        val = int(raw)
    except (ValueError, TypeError):
        return None
    return max(1, min(val, max_limit))


def _select_preferred_archive_row(candidates: list[dict], chat_type: str) -> dict:
    """Pick the best archive_copies candidate row for a message given its chat_type and direction."""
    if len(candidates) == 1:
        return candidates[0]

    def _score(row: dict) -> int:
        raw_path = row.get("archive_path") or ""
        if not raw_path:
            return 0
        norm = raw_path.replace("\\", "/")
        score = 1
        if chat_type == "group":
            if norm.startswith("Groups/"):
                score += 10
        else:
            if norm.startswith("Contacts/"):
                score += 4
            from_me = row.get("from_me")
            if from_me == 1 and "/Sent/" in norm:
                score += 6
            elif from_me == 0 and "/Received/" in norm:
                score += 6
        return score

    return max(candidates, key=_score)
