"""Whole-file date-order inference and timestamp conversion for WhatsApp exports."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, tzinfo
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

VALID_DATE_ORDERS = ("dmy", "mdy", "ymd")


class AmbiguousDateOrder(ValueError):
    """Raised when a chat export's date order cannot be determined unambiguously."""


@dataclass(frozen=True)
class RawDateParts:
    """Unresolved numeric date/time components parsed from an export message header."""

    p1: int
    p2: int
    p3: int
    hour: int
    minute: int
    second: int
    ampm: str | None
    raw: str


def resolve_timezone(tz_name: str | None) -> tzinfo | None:
    """Resolve an IANA timezone name to a ZoneInfo instance, or None for local time."""
    if not tz_name:
        return None
    try:
        return ZoneInfo(tz_name)
    except ZoneInfoNotFoundError as e:
        raise ValueError(
            f"Unknown timezone {tz_name!r}. "
            "Use a valid IANA name (e.g. 'Europe/Rome', 'America/New_York', 'UTC'). "
            "On Windows, ensure 'tzdata' is installed."
        ) from e


def infer_date_order(raw_dates: list[RawDateParts]) -> str:
    """Infer 'dmy', 'mdy', or 'ymd' from all timestamps in an export file.

    Raises:
        ValueError: If no timestamps are supplied.
        AmbiguousDateOrder: If both 'dmy' and 'mdy' remain valid and dates differ.
    """
    if not raw_dates:
        raise ValueError("Cannot infer date order from an empty list of timestamps.")

    candidates: set[str] = {"dmy", "mdy", "ymd"}
    has_swappable_pair = False

    for d in raw_dates:
        if d.p1 >= 1000:
            candidates.discard("dmy")
            candidates.discard("mdy")
        else:
            candidates.discard("ymd")

        if d.p1 > 12:
            candidates.discard("mdy")
        if d.p2 > 12:
            candidates.discard("dmy")
        if d.p1 <= 12 and d.p2 <= 12 and d.p1 != d.p2:
            has_swappable_pair = True

    if not candidates:
        samples = ", ".join(d.raw for d in raw_dates[:5])
        raise ValueError(
            f"Inconsistent date components in chat export (sample: {samples}). "
            "Pass --date-order explicitly if needed."
        )

    if candidates == {"ymd"}:
        return "ymd"
    if candidates == {"dmy"}:
        return "dmy"
    if candidates == {"mdy"}:
        return "mdy"

    # Both dmy and mdy remain valid
    if not has_swappable_pair:
        # Every timestamp has p1 == p2 (e.g. 05/05/2025), so dmy and mdy agree identically.
        return "dmy"

    samples = ", ".join(
        list(dict.fromkeys(d.raw for d in raw_dates if d.p1 <= 12 and d.p2 <= 12))[:5]
    )
    raise AmbiguousDateOrder(
        f"Date order is ambiguous (could be DD/MM/YYYY or MM/DD/YYYY; samples: {samples}). "
        "Pass --date-order dmy or --date-order mdy to disambiguate."
    )


def _expand_year(year: int) -> int:
    if year < 100:
        return 2000 + year
    return year


def _normalize_hour(hour: int, ampm: str | None) -> int:
    if ampm is None:
        if not (0 <= hour <= 23):
            raise ValueError(f"Hour out of range for 24-hour clock: {hour}")
        return hour
    token = ampm.lower().replace(".", "").replace(" ", "")
    if token in ("am", "vorm", "a", "matt"):
        if hour == 12:
            return 0
        if 1 <= hour <= 11:
            return hour
        raise ValueError(f"Hour out of range for AM clock: {hour}")
    if token in ("pm", "nachm", "p", "pom"):
        if hour == 12:
            return 12
        if 1 <= hour <= 11:
            return hour + 12
        raise ValueError(f"Hour out of range for PM clock: {hour}")
    raise ValueError(f"Unrecognized AM/PM indicator: {ampm!r}")


def parse_timestamp_ms(raw: RawDateParts, date_order: str, tz: tzinfo | None) -> int:
    """Convert parsed date/time components into Unix epoch milliseconds."""
    if date_order not in VALID_DATE_ORDERS:
        raise ValueError(f"Invalid date_order {date_order!r}; expected one of {VALID_DATE_ORDERS}")

    if date_order == "dmy":
        day, month, year = raw.p1, raw.p2, _expand_year(raw.p3)
    elif date_order == "mdy":
        month, day, year = raw.p1, raw.p2, _expand_year(raw.p3)
    else:
        year, month, day = _expand_year(raw.p1), raw.p2, raw.p3

    hour = _normalize_hour(raw.hour, raw.ampm)
    try:
        dt = datetime(year, month, day, hour, raw.minute, raw.second, tzinfo=tz)
    except ValueError as e:
        raise ValueError(
            f"Invalid calendar date {raw.raw!r} using date_order={date_order!r}: {e}"
        ) from e
    return int(round(dt.timestamp() * 1000))
