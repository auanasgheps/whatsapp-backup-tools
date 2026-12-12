"""Shared SQLite introspection helpers, constants, and Python aggregators for stats."""

from __future__ import annotations

import sqlite3
import statistics
from datetime import datetime
from typing import Any

APPLE_EPOCH_OFFSET_S = 978307200
CONVERSATION_GAP_MS = 6 * 3600 * 1000  # 6 hours

PARTICIPATION_WINDOWS: tuple[tuple[str, int | None], ...] = (
    ("all", None),
    ("12m", 365 * 86400 * 1000),
    ("3m", 90 * 86400 * 1000),
    ("1m", 30 * 86400 * 1000),
)


def table_exists(conn: sqlite3.Connection, table_name: str) -> bool:
    """Return True when `table_name` exists in the connected SQLite database."""
    row = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name = ?",
        (table_name,),
    ).fetchone()
    return row is not None


def table_columns(conn: sqlite3.Connection, table_name: str) -> set[str]:
    """Return the set of column names for `table_name`."""
    return {r[1] for r in conn.execute(f"PRAGMA table_info({table_name})").fetchall()}


def has_archive_copies(conn: sqlite3.Connection) -> bool:
    """Return True when the attached `arch` database contains `archive_copies`."""
    return (
        conn.execute(
            "SELECT 1 FROM arch.sqlite_master WHERE type='table' AND name='archive_copies'"
        ).fetchone()
        is not None
    )


def compute_streak_and_peak(
    day_counts: list[tuple[str, int]],
) -> tuple[int, dict[str, Any] | None]:
    """Compute longest consecutive daily streak and single busiest day from sorted (YYYY-MM-DD, count) rows."""
    if not day_counts:
        return 0, None
    best_streak = 0
    cur_streak = 0
    prev_ord: int | None = None
    peak_day: str = day_counts[0][0]
    peak_cnt: int = -1

    for day_str, cnt in day_counts:
        if cnt > peak_cnt:
            peak_cnt = cnt
            peak_day = day_str
        try:
            d_ord = datetime.strptime(day_str, "%Y-%m-%d").date().toordinal()
        except ValueError:
            continue
        if prev_ord is not None and d_ord == prev_ord + 1:
            cur_streak += 1
        else:
            cur_streak = 1
        if cur_streak > best_streak:
            best_streak = cur_streak
        prev_ord = d_ord

    return best_streak, {"date": peak_day, "count": peak_cnt}


def compute_heatmap(rows: list[sqlite3.Row]) -> list[list[int]]:
    """Build a 7x24 matrix [Mon=0..Sun=6][0..23] from (dow_sun0, hour, cnt) rows."""
    grid = [[0] * 24 for _ in range(7)]
    for r in rows:
        sun0 = int(r["dow"])
        mon0 = (sun0 - 1) % 7
        hr = int(r["hr"])
        if 0 <= mon0 < 7 and 0 <= hr < 24:
            grid[mon0][hr] += int(r["cnt"])
    return grid


def count_words(text: str | None) -> int:
    """Return whitespace-delimited word count for a message text."""
    if not text:
        return 0
    return len(text.split())


def duration_summary(durs: list[int]) -> dict[str, int]:
    """Compute total, mean, and median duration in seconds."""
    return {
        "duration_s": sum(durs),
        "avg_s": round(sum(durs) / len(durs)) if durs else 0,
        "median_s": round(statistics.median(durs)) if durs else 0,
    }


def compute_conversation_balance(rows: Any) -> dict[str, Any]:
    """Compute 1:1 message counts and average words per text message from (from_me, text) rows."""
    you_cnt = them_cnt = you_text_cnt = them_text_cnt = you_words = them_words = 0
    for from_me, text_val in rows:
        w = count_words(text_val)
        if from_me == 1:
            you_cnt += 1
            if w > 0:
                you_text_cnt += 1
                you_words += w
        else:
            them_cnt += 1
            if w > 0:
                them_text_cnt += 1
                them_words += w
    return {
        "you_count": you_cnt,
        "them_count": them_cnt,
        "you_avg_words": round(you_words / you_text_cnt, 1) if you_text_cnt else 0.0,
        "them_avg_words": round(them_words / them_text_cnt, 1) if them_text_cnt else 0.0,
    }


def collect_voice_durations(rows: list[Any]) -> tuple[list[int], list[int], list[int]]:
    """Split (from_me, duration) rows into all, sent, and received duration lists."""
    voice_durs: list[int] = []
    you_voice_durs: list[int] = []
    them_voice_durs: list[int] = []
    for r in rows:
        dur = int(r[1])
        voice_durs.append(dur)
        if int(r[0] or 0) == 1:
            you_voice_durs.append(dur)
        else:
            them_voice_durs.append(dur)
    return voice_durs, you_voice_durs, them_voice_durs


def compute_participation_windows(
    sender_last_ts: dict[str, int],
    roster_keys: set[str],
    ref_ts_ms: int,
    total: int,
) -> dict[str, Any]:
    """Compute active-member counts across standard participation windows."""
    windows: dict[str, int] = {}
    for key, delta_ms in PARTICIPATION_WINDOWS:
        if delta_ms is None:
            active_keys = set(sender_last_ts.keys())
        elif ref_ts_ms <= 0:
            active_keys = set()
        else:
            cutoff_ms = ref_ts_ms - delta_ms
            active_keys = {k for k, ts in sender_last_ts.items() if ts >= cutoff_ms}
        matched = len(active_keys & roster_keys) if roster_keys else len(active_keys)
        windows[key] = min(matched, total)
    return {
        "active_members": windows["all"],
        "total_members": total,
        "windows": windows,
    }


def format_chat_dist(rows: list[sqlite3.Row]) -> list[dict[str, Any]]:
    """Serialize per-chat media distribution rows."""
    return [
        {
            "chat_id": r["chat_id"],
            "chat_type": r["chat_type"],
            "name": r["name"],
            "file_count": int(r["file_count"] or 0),
            "bytes": int(r["bytes"] or 0),
        }
        for r in rows
    ]


def build_chat_storage_result(
    type_rows: list[sqlite3.Row],
    missing_files: int,
    archived_bytes: int | None,
    top_contributors: list[dict[str, Any]],
) -> dict[str, Any]:
    """Build the standardized per-chat storage payload from query results."""
    total_bytes = sum(int(r["bytes"] or 0) for r in type_rows)
    total_files = sum(int(r["cnt"] or 0) for r in type_rows)
    return {
        "total_bytes": total_bytes,
        "expected_bytes": total_bytes,
        "archived_bytes": archived_bytes,
        "total_files": total_files,
        "missing_files": missing_files,
        "by_media_type": [
            {
                "media_type": r["media_type"],
                "count": int(r["cnt"] or 0),
                "bytes": int(r["bytes"] or 0),
            }
            for r in type_rows
        ],
        "top_contributors": top_contributors,
    }
