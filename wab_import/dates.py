"""Date-order and 12/24h detection and timestamp parsing for WhatsApp chat exports."""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime
from typing import Literal

Order = Literal["dmy", "mdy", "ymd"]
_ORDERS: tuple[Order, ...] = ("dmy", "mdy", "ymd")

_DATE_RE = re.compile(r"^\s*(\d{1,4})[/.\-](\d{1,2})[/.\-](\d{1,4})\s*$")
_TIME_RE = re.compile(
    r"^\s*(\d{1,2}):(\d{2})(?::(\d{2}))?"
    r"(?:[\s\u00a0\u202f]*([AaPp])\.?[\s\u00a0\u202f]*[Mm]\.?)?\s*$"
)


class AmbiguousDateOrder(ValueError):
    """The date order (dmy/mdy) cannot be determined from the chat."""


@dataclass(frozen=True)
class DateFormat:
    order: Order
    hour12: bool


def _split_date(date_str: str) -> tuple[str, str, str]:
    m = _DATE_RE.match(date_str)
    if not m:
        raise ValueError(f"Unrecognised date: {date_str!r}")
    return m.group(1), m.group(2), m.group(3)


def _year(text: str) -> int:
    y = int(text)
    return 2000 + y if len(text) <= 2 else y


def _build_date(date_str: str, order: Order) -> tuple[int, int, int] | None:
    """Return (year, month, day) if valid under `order`, else None."""
    a, b, c = _split_date(date_str)
    if order == "ymd":
        if len(a) != 4:
            return None
        y, mo, d = int(a), int(b), int(c)
    else:
        if len(c) not in (2, 4):
            return None
        y = _year(c)
        d, mo = (int(a), int(b)) if order == "dmy" else (int(b), int(a))
    try:
        datetime(y, mo, d)
    except ValueError:
        return None
    return y, mo, d


def _parse_time(time_str: str) -> tuple[int, int, int, str | None]:
    m = _TIME_RE.match(time_str)
    if not m:
        raise ValueError(f"Unrecognised time: {time_str!r}")
    marker = m.group(4).lower() if m.group(4) else None
    return int(m.group(1)), int(m.group(2)), int(m.group(3) or 0), marker


def _to_datetime(date_str: str, time_str: str, order: Order) -> datetime | None:
    ymd = _build_date(date_str, order)
    if ymd is None:
        return None
    hour, minute, second, marker = _parse_time(time_str)
    if marker:
        if not 1 <= hour <= 12:
            return None
        hour = hour % 12 + (12 if marker == "p" else 0)
    try:
        return datetime(*ymd, hour, minute, second)
    except ValueError:
        return None


def detect_format(pairs: list[tuple[str, str]], forced_order: str | None = None) -> DateFormat:
    """Infer the date order and 12/24h clock from raw (date, time) strings in file order."""
    hour12 = any(_parse_time(t)[3] for _, t in pairs)
    if forced_order is not None:
        if forced_order not in _ORDERS:
            raise ValueError(f"Unknown date order: {forced_order!r}")
        return DateFormat(forced_order, hour12)

    feasible: list[Order] = []
    for order in _ORDERS:
        if all(_build_date(d, order) is not None for d, _ in pairs):
            feasible.append(order)
    if not feasible:
        raise ValueError("No date order fits the dates in this chat")
    if len(feasible) > 1:
        monotonic = []
        for order in feasible:
            stamps = [_to_datetime(d, t, order) for d, t in pairs]
            if None in stamps:
                continue
            if all(x <= y for x, y in zip(stamps, stamps[1:])):  # type: ignore[operator]
                monotonic.append(order)
        feasible = monotonic
    if len(feasible) != 1:
        raise AmbiguousDateOrder(
            "Cannot tell whether dates are day-first or month-first; "
            "re-run with --date-order dmy or --date-order mdy"
        )
    return DateFormat(feasible[0], hour12)


def parse_timestamp(date_str: str, time_str: str, fmt: DateFormat) -> datetime:
    """Parse a raw header date and time into a naive datetime."""
    ts = _to_datetime(date_str, time_str, fmt.order)
    if ts is None:
        raise ValueError(f"Invalid timestamp {date_str!r} {time_str!r} for order {fmt.order}")
    return ts
