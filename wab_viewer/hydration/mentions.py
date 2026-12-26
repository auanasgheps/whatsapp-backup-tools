"""Group and 1-to-1 @mention hydration orchestrator."""

from __future__ import annotations

import contextlib
import json
import re
import sqlite3

from ..protobuf import _extract_ios_mentions
from ._mention_resolvers import (
    _load_android_contact_chats,
    _load_ios_contact_chats,
    _resolve_android_mention_tokens,
    _resolve_ios_mention_jids,
    _split_jid_parts,
)

_MENTION_TOKEN_RE = re.compile(r"(?<![A-Za-z0-9_])@(\d{7,15})(?!\d)")


def _hydrate_mentions(
    rows: list[dict],
    source_type: str | None,
    wa_conn: sqlite3.Connection | None,
    pres_conn: sqlite3.Connection | None,
) -> None:
    """Resolve @mention tokens on message rows and attach chat_id links when a 1-to-1 chat exists."""
    if not rows or source_type not in ("android", "ios"):
        return

    ctx = None
    try:
        from ..context import get_viewer_context

        ctx = get_viewer_context()
    except Exception:
        ctx = None

    cache_lock = getattr(ctx, "cache_dict_lock", None) if ctx is not None else None
    gen = getattr(ctx, "contacts_generation", 0) if ctx is not None else 0
    if source_type == "android":
        cached_pair = None
        if ctx is not None:
            with cache_lock if cache_lock is not None else contextlib.nullcontext():
                cached_pair = ctx.android_contact_chats_cache
        if cached_pair is not None:
            token_to_chat, jid_to_chat = cached_pair
        elif wa_conn is not None:
            token_to_chat, jid_to_chat = _load_android_contact_chats(wa_conn, pres_conn)
            if ctx is not None:
                with cache_lock if cache_lock is not None else contextlib.nullcontext():
                    if getattr(ctx, "contacts_generation", 0) == gen:
                        ctx.android_contact_chats_cache = (token_to_chat, jid_to_chat)
        else:
            token_to_chat, jid_to_chat = {}, {}
    else:
        cached_pair = None
        if ctx is not None:
            with cache_lock if cache_lock is not None else contextlib.nullcontext():
                cached_pair = ctx.ios_contact_chats_cache
        if cached_pair is not None:
            token_to_chat, jid_to_chat = cached_pair
        elif wa_conn is not None:
            token_to_chat, jid_to_chat = _load_ios_contact_chats(wa_conn, pres_conn)
            if ctx is not None:
                with cache_lock if cache_lock is not None else contextlib.nullcontext():
                    if getattr(ctx, "contacts_generation", 0) == gen:
                        ctx.ios_contact_chats_cache = (token_to_chat, jid_to_chat)
        else:
            token_to_chat, jid_to_chat = {}, {}

    live_android_ids: list[int] = []
    ios_raw_jids_by_idx: dict[int, list[str]] = {}
    all_ios_jids: set[str] = set()
    legacy_tokens: set[str] = set()

    for idx, row in enumerate(rows):
        raw_mentions = row.get("mentions")
        if isinstance(raw_mentions, str) and raw_mentions.strip():
            try:
                parsed = json.loads(raw_mentions)
                if isinstance(parsed, dict):
                    row["mentions"] = parsed
                else:
                    row["mentions"] = None
            except ValueError:
                row["mentions"] = None
        mentions_dict = row.get("mentions")
        if isinstance(mentions_dict, dict):
            # Refresh chat_id against current chats
            for tok, info in mentions_dict.items():
                if not isinstance(info, dict):
                    continue
                if info.get("is_self"):
                    info["chat_id"] = None
                    info["chat_type"] = None
                    continue
                cid = (
                    token_to_chat.get(tok)
                    or jid_to_chat.get(f"{tok}@lid")
                    or jid_to_chat.get(f"{tok}@s.whatsapp.net")
                )
                info["chat_id"] = cid
                info["chat_type"] = "contact" if cid else None
            continue

        if row.get("is_preserved"):
            combined = " ".join(
                str(row.get(k) or "")
                for k in ("text_body", "text", "quoted_text", "original_text_body")
            )
            for tok in _MENTION_TOKEN_RE.findall(combined):
                legacy_tokens.add(tok)
            continue

        if source_type == "android":
            mid = row.get("msg_id") if row.get("msg_id") is not None else row.get("id")
            if isinstance(mid, int) and mid > 0:
                live_android_ids.append(mid)
        else:
            raw_meta = row.get("_raw_metadata")
            if raw_meta:
                extracted = _extract_ios_mentions(raw_meta)
                if extracted:
                    ios_raw_jids_by_idx[idx] = extracted
                    for j in extracted:
                        _, _, canon = _split_jid_parts(j)
                        if canon:
                            all_ios_jids.add(canon)

    if source_type == "android":
        per_msg, legacy_resolved = (
            _resolve_android_mention_tokens(wa_conn, live_android_ids, legacy_tokens, token_to_chat)
            if wa_conn is not None
            else ({}, {})
        )
        for row in rows:
            if isinstance(row.get("mentions"), dict):
                continue
            if row.get("is_preserved"):
                combined = " ".join(
                    str(row.get(k) or "")
                    for k in ("text_body", "text", "quoted_text", "original_text_body")
                )
                found = {
                    tok: dict(legacy_resolved[tok])
                    for tok in _MENTION_TOKEN_RE.findall(combined)
                    if tok in legacy_resolved
                }
                if found:
                    row["mentions"] = found
                else:
                    row.pop("mentions", None)
            else:
                mid = row.get("msg_id") if row.get("msg_id") is not None else row.get("id")
                m_map = per_msg.get(int(mid)) if isinstance(mid, int) else None
                if m_map:
                    row["mentions"] = m_map
                else:
                    row.pop("mentions", None)
    else:
        jid_resolved, legacy_resolved = (
            _resolve_ios_mention_jids(
                wa_conn, all_ios_jids, legacy_tokens, token_to_chat, jid_to_chat
            )
            if wa_conn is not None
            else ({}, {})
        )
        for idx, row in enumerate(rows):
            if isinstance(row.get("mentions"), dict):
                continue
            if row.get("is_preserved"):
                combined = " ".join(
                    str(row.get(k) or "")
                    for k in ("text_body", "text", "quoted_text", "original_text_body")
                )
                found = {
                    tok: dict(legacy_resolved[tok])
                    for tok in _MENTION_TOKEN_RE.findall(combined)
                    if tok in legacy_resolved
                }
                if found:
                    row["mentions"] = found
                else:
                    row.pop("mentions", None)
            elif idx in ios_raw_jids_by_idx:
                m_map: dict[str, dict] = {}
                for jid_str in ios_raw_jids_by_idx[idx]:
                    cu, _, canon = _split_jid_parts(jid_str)
                    if cu and canon in jid_resolved:
                        m_map[cu] = dict(jid_resolved[canon])
                if m_map:
                    row["mentions"] = m_map
                else:
                    row.pop("mentions", None)
            else:
                row.pop("mentions", None)
