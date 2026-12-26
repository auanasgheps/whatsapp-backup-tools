"""Unified call-log and in-chat call-bubble query helpers."""

from __future__ import annotations

import sqlite3
from pathlib import Path

from ...db_cache import _find_ios_call_history_db
from ._common import (
    _build_chat_call_bubble,
    _get_contacts_lookup,
    _merge_chat_calls_with_messages,
    _preserve_target_in_slice,
)
from ._dialects import (
    _fetch_ios_contacts_map,
    _get_call_log_present_jids,
    _map_android_call_outcome,
    _map_ios_call_outcome,
    _resolve_android_call_targets,
    _resolve_android_caller_info,
    _resolve_ios_call_schema,
    _resolve_ios_chat_jids,
    _resolve_preserved_call_jids,
)
from .android import _query_android_calls, _query_android_chat_calls
from .ios import _query_ios_calls, _query_ios_chat_calls
from .preserved import _query_preserved_calls, _query_preserved_chat_calls


def _fetch_chat_calls_for_window(
    source_type: str,
    wa_conn: sqlite3.Connection | None,
    arch_conn: sqlite3.Connection | None,
    pres_conn: sqlite3.Connection | None,
    wa_db_path: str | None,
    output_root: Path | None,
    chat_id: str,
    chat_type: str,
    before_ms: int | None,
    after_ms: int | None,
    before_inclusive: bool,
    after_inclusive: bool,
    limit: int,
    row_ids_cache: dict[tuple[str, str], list[int]],
) -> tuple[list[dict], list[dict]]:
    """Fetch (live_calls, preserved_calls) for a chat pagination window."""
    live_calls: list[dict] = []
    if wa_conn is not None:
        if source_type == "android":
            live_calls = _query_android_chat_calls(
                wa_conn,
                arch_conn,
                chat_id,
                chat_type,
                before_ms,
                after_ms,
                before_inclusive,
                after_inclusive,
                limit,
                row_ids_cache,
            )
        elif source_type == "ios" and wa_db_path is not None:
            call_db_p = _find_ios_call_history_db(wa_db_path, output_root)
            live_calls = _query_ios_chat_calls(
                call_db_p,
                wa_conn,
                arch_conn,
                chat_id,
                chat_type,
                before_ms,
                after_ms,
                before_inclusive,
                after_inclusive,
                limit,
            )

    pres_calls = _query_preserved_chat_calls(
        pres_conn,
        wa_conn,
        source_type,
        chat_id,
        chat_type,
        before_ms,
        after_ms,
        before_inclusive,
        after_inclusive,
        limit,
        row_ids_cache,
    )
    return live_calls, pres_calls


__all__ = [
    "_build_chat_call_bubble",
    "_fetch_chat_calls_for_window",
    "_fetch_ios_contacts_map",
    "_get_call_log_present_jids",
    "_get_contacts_lookup",
    "_map_android_call_outcome",
    "_map_ios_call_outcome",
    "_merge_chat_calls_with_messages",
    "_preserve_target_in_slice",
    "_query_android_calls",
    "_query_android_chat_calls",
    "_query_ios_calls",
    "_query_ios_chat_calls",
    "_query_preserved_calls",
    "_query_preserved_chat_calls",
    "_resolve_android_call_targets",
    "_resolve_android_caller_info",
    "_resolve_ios_call_schema",
    "_resolve_ios_chat_jids",
    "_resolve_preserved_call_jids",
]
