"""Payload enrichment helpers for chats, chat info, calls, contacts, and messages."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from .index import (
    _cached_contact_ident_map,
    _cached_group_jid_map,
    avatar_version_token,
    format_web_display_name,
    get_avatars_dir,
    get_enrichment_index,
    is_fallback_display_name,
    normalize_group_jid,
    verified_avatar_path,
)

if TYPE_CHECKING:
    from pathlib import Path

    from ..context import ViewerContext


def _resolve_fallback_name(
    index: Any,
    current_name: str | None,
    identifier: str | None,
) -> str | None:
    """Return a web-enrichment display name when current_name is an unsaved fallback."""
    if current_name and str(current_name).strip().lower() == "you":
        return None
    if not is_fallback_display_name(current_name, identifier):
        return None
    entry = index.resolve_contact(identifier or current_name, None)
    return format_web_display_name(entry)


def _enrich_system_event(index: Any, sys_ev: Any) -> None:
    """Replace fallback phone/LID identity params inside a system_event dict in-place."""
    if not isinstance(sys_ev, dict):
        return
    params = sys_ev.get("params")
    if not isinstance(params, dict):
        return
    for key in ("actor", "target", "contact"):
        val = params.get(key)
        if not isinstance(val, str):
            continue
        stripped = val.strip()
        if not stripped or (stripped.startswith("__") and stripped.endswith("__")):
            continue
        fallback = _resolve_fallback_name(index, stripped, None)
        if fallback:
            params[key] = fallback


def _apply_avatar_fields(
    target: dict[str, Any],
    entry: dict[str, Any] | None,
    avatars_dir: Path,
) -> None:
    """Populate ``has_avatar`` and ``avatar_v`` on a response dict from an enrichment entry."""
    av_file = entry.get("avatar_filename") if entry else None
    if av_file and verified_avatar_path(avatars_dir, av_file) is not None:
        target["has_avatar"] = True
        target["avatar_v"] = avatar_version_token(av_file)
    else:
        target["has_avatar"] = False
        target["avatar_v"] = None


def enrich_chat_list(ctx: ViewerContext, chats: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Enrich /api/chats items with fallback display names, business info, and avatar tokens."""
    if not chats:
        return chats
    index = get_enrichment_index(ctx)
    if not index.has_data:
        for chat in chats:
            chat["has_avatar"] = False
            chat["avatar_v"] = None
        return chats

    avatars_dir = get_avatars_dir(ctx.output_root)
    group_jids = _cached_group_jid_map(ctx)
    contact_idents = _cached_contact_ident_map(ctx)

    for chat in chats:
        ctype = str(chat.get("type") or "")
        cid = str(chat.get("id") or "")
        if ctype == "group":
            gjid = normalize_group_jid(cid) or group_jids.get(cid)
            entry = index.resolve_group(gjid)
            _apply_avatar_fields(chat, entry, avatars_dir)
            _enrich_system_event(index, chat.get("last_msg_system_event"))
            continue

        _enrich_system_event(index, chat.get("last_msg_system_event"))
        pn_hint = str(chat.get("phone_number") or "").strip() or None
        mapped_pn, mapped_lid = contact_idents.get(cid, (None, None))
        entry = index.resolve_contact(mapped_lid or cid, pn_hint or mapped_pn)

        if entry:
            if not chat.get("is_business") and entry.get("is_business"):
                chat["is_business"] = True
            if not chat.get("business_name") and entry.get("verified_name"):
                chat["business_name"] = entry["verified_name"]
            if is_fallback_display_name(chat.get("display_name"), pn_hint or mapped_pn or cid):
                fallback = format_web_display_name(entry)
                if fallback:
                    chat["display_name"] = fallback

        _apply_avatar_fields(chat, entry, avatars_dir)

    return chats


def enrich_chat_info(
    ctx: ViewerContext, chat_id: str, chat_type: str, info: dict[str, Any]
) -> dict[str, Any]:
    """Enrich /api/chat-info with imported about, business info, pushname, and avatar status."""
    index = get_enrichment_index(ctx)
    info.setdefault("pushname", None)
    if not index.has_data:
        info["has_avatar"] = False
        info["avatar_v"] = None
        return info

    avatars_dir = get_avatars_dir(ctx.output_root)
    if chat_type == "group":
        gjid = normalize_group_jid(chat_id) or _cached_group_jid_map(ctx).get(str(chat_id))
        entry = index.resolve_group(gjid)
    else:
        mapped_pn, mapped_lid = _cached_contact_ident_map(ctx).get(str(chat_id), (None, None))
        entry = index.resolve_contact(
            info.get("jid") or mapped_lid or chat_id,
            info.get("number") or mapped_pn,
        )
        if entry:
            if not info.get("about") and entry.get("about"):
                info["about"] = entry["about"]
                if not info.get("about_ts") and entry.get("about_ts"):
                    info["about_ts"] = entry["about_ts"]
            if not info.get("is_business") and entry.get("is_business"):
                info["is_business"] = True
            if not info.get("business_name") and entry.get("verified_name"):
                info["business_name"] = entry["verified_name"]
            if not info.get("pushname") and entry.get("pushname"):
                info["pushname"] = entry["pushname"]
            if is_fallback_display_name(
                info.get("display_name"), info.get("number") or mapped_pn or chat_id
            ):
                fallback = format_web_display_name(entry)
                if fallback:
                    info["display_name"] = fallback

    _apply_avatar_fields(info, entry, avatars_dir)

    if chat_type == "group":
        cre_num = str(info.get("creator_number") or "").strip() or None
        if cre_num:
            cre_fallback = _resolve_fallback_name(index, info.get("creator_name"), cre_num)
            if cre_fallback:
                info["creator_name"] = cre_fallback

    members = info.get("members")
    if isinstance(members, list) and members:
        enrich_group_members(ctx, members)

    comm = info.get("community")
    if isinstance(comm, dict):
        group_jids = _cached_group_jid_map(ctx)
        for node in [comm, *(comm.get("siblings") or [])]:
            if not isinstance(node, dict):
                continue
            nid = str(node.get("id") or "")
            ngjid = (
                normalize_group_jid(node.get("raw_jid"))
                or normalize_group_jid(nid)
                or group_jids.get(nid)
            )
            n_entry = index.resolve_group(ngjid)
            _apply_avatar_fields(node, n_entry, avatars_dir)
    return info


def enrich_calls_list(ctx: ViewerContext, calls: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Enrich /api/calls rows and call participants with fallback names and avatar status."""
    if not calls:
        return calls
    index = get_enrichment_index(ctx)
    avatars_dir = get_avatars_dir(ctx.output_root)
    group_jids = _cached_group_jid_map(ctx) if index.has_data else {}
    contact_idents = _cached_contact_ident_map(ctx) if index.has_data else {}

    for call in calls:
        if not index.has_data:
            call["has_avatar"] = False
            call["avatar_v"] = None
            continue
        is_group = bool(call.get("is_group"))
        cid = str(call.get("chat_id") or "")
        phone = str(call.get("caller_phone") or "").strip() or None
        if is_group:
            gjid = normalize_group_jid(cid) or group_jids.get(cid)
            entry = index.resolve_group(gjid)
        else:
            mapped_pn, mapped_lid = contact_idents.get(cid, (None, None))
            entry = index.resolve_contact(mapped_lid or phone or cid, phone or mapped_pn or cid)
            if entry and is_fallback_display_name(
                call.get("caller_name"), phone or mapped_pn or cid
            ):
                fallback = format_web_display_name(entry)
                if fallback:
                    call["caller_name"] = fallback
        _apply_avatar_fields(call, entry, avatars_dir)

        parts = call.get("participants")
        if isinstance(parts, list):
            for part in parts:
                if not isinstance(part, dict):
                    continue
                p_phone = str(part.get("phone") or "").strip() or None
                p_entry = index.resolve_contact(p_phone, None)
                if p_entry and is_fallback_display_name(part.get("name"), p_phone):
                    fallback = format_web_display_name(p_entry)
                    if fallback:
                        part["name"] = fallback
    return calls


def enrich_starred_pinned(ctx: ViewerContext, items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Enrich starred/pinned message rows with fallback chat_name, sender_name, and avatar status."""
    if not items:
        return items
    index = get_enrichment_index(ctx)
    avatars_dir = get_avatars_dir(ctx.output_root)
    group_jids = _cached_group_jid_map(ctx) if index.has_data else {}
    contact_idents = _cached_contact_ident_map(ctx) if index.has_data else {}

    for item in items:
        if not index.has_data:
            item["has_avatar"] = False
            item["avatar_v"] = None
            continue
        ctype = str(item.get("chat_type") or "")
        cid = str(item.get("chat_id") or "")
        if ctype == "group":
            gjid = normalize_group_jid(cid) or group_jids.get(cid)
            entry = index.resolve_group(gjid)
        else:
            mapped_pn, mapped_lid = contact_idents.get(cid, (None, None))
            entry = index.resolve_contact(mapped_lid or cid, mapped_pn)
            if entry and is_fallback_display_name(item.get("chat_name"), mapped_pn or cid):
                fallback = format_web_display_name(entry)
                if fallback:
                    item["chat_name"] = fallback

        _apply_avatar_fields(item, entry, avatars_dir)

        s_num = str(item.get("sender_number") or "").strip() or None
        if s_num and is_fallback_display_name(item.get("sender_name"), s_num):
            s_entry = index.resolve_contact(s_num, None)
            fallback = format_web_display_name(s_entry)
            if fallback:
                item["sender_name"] = fallback

    return items


def enrich_group_members(ctx: ViewerContext, members: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Enrich unsaved group member rows with verified business name or ~pushname."""
    if not members:
        return members
    index = get_enrichment_index(ctx)
    if not index.has_data:
        return members
    for member in members:
        num = str(member.get("number") or "").strip() or None
        entry = index.resolve_contact(num, None)
        if entry and is_fallback_display_name(member.get("name"), num):
            fallback = format_web_display_name(entry)
            if fallback:
                member["name"] = fallback
    return members


def enrich_common_groups(ctx: ViewerContext, groups: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Attach avatar status to common group items returned by /api/chat-info/common-groups."""
    if not groups:
        return groups
    index = get_enrichment_index(ctx)
    avatars_dir = get_avatars_dir(ctx.output_root)
    group_jids = _cached_group_jid_map(ctx) if index.has_data else {}
    for grp in groups:
        if not index.has_data:
            grp["has_avatar"] = False
            grp["avatar_v"] = None
            continue
        cid = str(grp.get("id") or "")
        gjid = normalize_group_jid(cid) or group_jids.get(cid)
        entry = index.resolve_group(gjid)
        _apply_avatar_fields(grp, entry, avatars_dir)
    return groups


def enrich_contacts_list(
    ctx: ViewerContext,
    contacts: list[dict[str, Any]],
    groups: list[dict[str, Any]],
) -> None:
    """Enrich Contacts Management contacts and groups with push_name and avatar metadata."""
    index = get_enrichment_index(ctx)
    avatars_dir = get_avatars_dir(ctx.output_root)
    group_jids = _cached_group_jid_map(ctx) if index.has_data else {}

    for contact in contacts:
        if not index.has_data:
            contact["has_avatar"] = False
            contact["avatar_v"] = None
            continue
        num = str(contact.get("number") or "").strip() or None
        db_num = str(contact.get("db_number") or "").strip() or None
        entry = index.resolve_contact(num, db_num)
        if entry:
            if not contact.get("push_name"):
                web_label = entry.get("verified_name") if entry.get("is_business") else None
                if not web_label:
                    web_label = entry.get("pushname")
                if web_label:
                    contact["push_name"] = str(web_label)
        _apply_avatar_fields(contact, entry, avatars_dir)

    for grp in groups:
        if not index.has_data:
            grp["has_avatar"] = False
            grp["avatar_v"] = None
            continue
        cid = str(grp.get("chat_id") or "")
        gjid = normalize_group_jid(cid) or group_jids.get(cid)
        entry = index.resolve_group(gjid)
        _apply_avatar_fields(grp, entry, avatars_dir)


def enrich_message_senders(ctx: ViewerContext, rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Replace fallback sender, quoted_sender, system_event, and @mention names in-place."""
    if not rows:
        return rows
    index = get_enrichment_index(ctx)
    if not index.has_data:
        for row in rows:
            row.pop("_quoted_sender_jid", None)
        return rows

    for row in rows:
        quoted_jid = row.pop("_quoted_sender_jid", None)
        if not row.get("from_me") and row.get("chat_type") == "group":
            sender = row.get("sender")
            if is_fallback_display_name(sender, None):
                s_entry = index.resolve_contact(sender, None)
                fallback = format_web_display_name(s_entry)
                if fallback:
                    row["sender"] = fallback

        qs = row.get("quoted_sender")
        if qs or quoted_jid:
            qs_fallback = _resolve_fallback_name(index, qs, quoted_jid)
            if qs_fallback:
                row["quoted_sender"] = qs_fallback

        _enrich_system_event(index, row.get("system_event"))

        mentions = row.get("mentions")
        if isinstance(mentions, dict):
            for tok, info in mentions.items():
                if not isinstance(info, dict):
                    continue
                if is_fallback_display_name(info.get("name"), None):
                    m_entry = index.resolve_contact(str(tok), str(info.get("chat_id") or ""))
                    fallback = format_web_display_name(m_entry)
                    if fallback:
                        info["name"] = fallback
    return rows


def build_avatar_index_payload(ctx: ViewerContext) -> dict[str, Any]:
    """Return compact avatar index lookup for active chats and phone numbers."""
    index = get_enrichment_index(ctx)
    if not index.has_data:
        return {"version": "0", "entities": {}, "phones": {}}

    avatars_dir = get_avatars_dir(ctx.output_root)
    entities: dict[str, str] = {}
    phones: dict[str, str] = {}

    for digits, entry in index.contacts.items():
        tok = avatar_version_token(entry.get("avatar_filename"))
        if tok and verified_avatar_path(avatars_dir, entry.get("avatar_filename")) is not None:
            phones[digits] = tok

    for cid, (pn, lid) in _cached_contact_ident_map(ctx).items():
        entry = index.resolve_contact(lid or cid, pn)
        tok = avatar_version_token(entry.get("avatar_filename")) if entry else None
        if (
            tok
            and entry
            and verified_avatar_path(avatars_dir, entry.get("avatar_filename")) is not None
        ):
            entities[f"contact:{cid}"] = tok

    for cid, gjid in _cached_group_jid_map(ctx).items():
        entry = index.resolve_group(gjid)
        tok = avatar_version_token(entry.get("avatar_filename")) if entry else None
        if (
            tok
            and entry
            and verified_avatar_path(avatars_dir, entry.get("avatar_filename")) is not None
        ):
            entities[f"group:{cid}"] = tok

    for gjid, entry in index.groups.items():
        tok = avatar_version_token(entry.get("avatar_filename"))
        if tok and verified_avatar_path(avatars_dir, entry.get("avatar_filename")) is not None:
            entities[f"group:{gjid}"] = tok

    row = (
        ctx.get_cache()
        .execute("SELECT value FROM sync_meta WHERE key = 'web_import_at'")
        .fetchone()
    )
    ver = str(row["value"]) if row and row["value"] else "1"
    return {"version": ver, "entities": entities, "phones": phones}
