"""WhatsApp Web offline enrichment lookup, merge helpers, and avatar path resolution."""

from __future__ import annotations

import contextlib
import re
import sqlite3
from pathlib import Path
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from .context import ViewerContext

AVATAR_MIME_BY_EXT: dict[str, str] = {
    "jpg": "image/jpeg",
    "jpeg": "image/jpeg",
    "png": "image/png",
    "webp": "image/webp",
}

_SAFE_AVATAR_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,127}$")


def get_avatars_dir(output_root: Path) -> Path:
    """Return content-addressed avatar directory under <output_root>/Whatsapp Databases/.avatars/."""
    return output_root / "Whatsapp Databases" / ".avatars"


def canonical_digits(raw: str | None) -> str:
    """Normalize a phone number or JID local part to canonical digits."""
    if not raw or not isinstance(raw, str):
        return ""
    user = raw.strip().split("@", 1)[0].split(":", 1)[0]
    digits = re.sub(r"\D+", "", user)
    if digits.startswith("00") and len(digits) > 4:
        return digits[2:]
    return digits


def normalize_group_jid(raw: str | None) -> str | None:
    """Normalize an @g.us group JID string, returning None if invalid."""
    if not raw or not isinstance(raw, str):
        return None
    low = raw.strip().lower()
    if low.endswith("@g.us") and len(low) > 5:
        return low
    return None


def is_fallback_display_name(current_name: str | None, phone: str | None) -> bool:
    """Return True when current display_name is an unsaved phone/UID fallback, never a saved name."""
    if current_name is None:
        return True
    trimmed = str(current_name).strip()
    if not trimmed:
        return True
    low = trimmed.lower()
    if low in ("unknown", "someone") or "(unknown)" in low or low.startswith("unknown ("):
        return True
    if "••••" in trimmed or low.endswith("@lid") or low.endswith("@s.whatsapp.net"):
        return True
    digits_only = re.sub(r"[\s\-\(\)\+]+", "", trimmed)
    if digits_only.isdigit():
        return True
    if phone:
        p_canon = canonical_digits(phone)
        if p_canon and digits_only == p_canon:
            return True
    return False


def format_web_display_name(entry: dict[str, Any] | None) -> str | None:
    """Format imported Web enrichment name: verified business name or ~pushname."""
    if not entry:
        return None
    verified = entry.get("verified_name")
    if entry.get("is_business") and isinstance(verified, str) and verified.strip():
        return verified.strip()
    push = entry.get("pushname")
    if isinstance(push, str) and push.strip():
        return f"~{push.strip()}"
    return None


def avatar_version_token(filename: str | None) -> str | None:
    """Return short cache-busting token for a content-addressed avatar filename."""
    if not filename or not isinstance(filename, str):
        return None
    stem = filename.split(".", 1)[0]
    return stem[:8] if stem else None


class WebEnrichmentIndex:
    """In-memory per-request lookup over web_enrichment and web_lid_mappings tables."""

    def __init__(
        self,
        contacts: dict[str, dict[str, Any]],
        lids: dict[str, dict[str, Any]],
        groups: dict[str, dict[str, Any]],
        lid_to_phone: dict[str, str],
        phone_to_lids: dict[str, list[str]],
    ) -> None:
        self.contacts = contacts
        self.lids = lids
        self.groups = groups
        self.lid_to_phone = lid_to_phone
        self.phone_to_lids = phone_to_lids
        self.has_data = bool(contacts or lids or groups)

    def resolve_contact(
        self, identifier: str | None, extra_phone: str | None
    ) -> dict[str, Any] | None:
        """Resolve contact enrichment across digits, @lid, and linked LID<->phone aliases."""
        if not self.has_data:
            return None

        candidates: list[dict[str, Any]] = []
        seen_keys: set[tuple[str, str]] = set()

        def _add_lid(lid_str: str) -> None:
            norm = lid_str.strip().lower()
            if not norm.endswith("@lid"):
                norm = f"{norm}@lid"
            if ("lid", norm) not in seen_keys and norm in self.lids:
                seen_keys.add(("lid", norm))
                candidates.append(self.lids[norm])
            mapped_pn = self.lid_to_phone.get(norm)
            if mapped_pn:
                _add_phone(mapped_pn)

        def _add_phone(digits_str: str) -> None:
            canon = canonical_digits(digits_str)
            if not canon:
                return
            if ("contact", canon) not in seen_keys and canon in self.contacts:
                seen_keys.add(("contact", canon))
                candidates.append(self.contacts[canon])
            for linked_lid in self.phone_to_lids.get(canon, ()):
                if ("lid", linked_lid) not in seen_keys and linked_lid in self.lids:
                    seen_keys.add(("lid", linked_lid))
                    candidates.append(self.lids[linked_lid])

        for raw in (identifier, extra_phone):
            if not raw or not isinstance(raw, str):
                continue
            trimmed = raw.strip()
            if not trimmed:
                continue
            low = trimmed.lower()
            if low.endswith("@lid"):
                _add_lid(low)
            elif low.endswith("@g.us"):
                continue
            else:
                digits = canonical_digits(trimmed)
                if digits:
                    _add_phone(digits)
                    # Handle bare numeric LID user IDs saved in Android chat.id/msg rows.
                    bare_lid = f"{digits}@lid"
                    if bare_lid in self.lids or bare_lid in self.lid_to_phone:
                        _add_lid(bare_lid)

        if not candidates:
            return None
        if len(candidates) == 1:
            return candidates[0]

        merged: dict[str, Any] = dict(candidates[0])
        for extra in candidates[1:]:
            if not merged.get("pushname") and extra.get("pushname"):
                merged["pushname"] = extra["pushname"]
            if extra.get("about"):
                if not merged.get("about") or int(extra.get("about_ts") or 0) > int(
                    merged.get("about_ts") or 0
                ):
                    merged["about"] = extra["about"]
                    if extra.get("about_ts") is not None:
                        merged["about_ts"] = extra["about_ts"]
            if extra.get("is_business"):
                merged["is_business"] = 1
            if not merged.get("verified_name") and extra.get("verified_name"):
                merged["verified_name"] = extra["verified_name"]
            if not merged.get("business_level") and extra.get("business_level"):
                merged["business_level"] = extra["business_level"]
            if extra.get("is_smb"):
                merged["is_smb"] = 1
            if extra.get("is_api"):
                merged["is_api"] = 1
            if not merged.get("avatar_filename") and extra.get("avatar_filename"):
                merged["avatar_filename"] = extra["avatar_filename"]
        return merged

    def resolve_group(self, group_jid: str | None) -> dict[str, Any] | None:
        """Resolve group enrichment by canonical @g.us JID."""
        if not self.has_data:
            return None
        norm = normalize_group_jid(group_jid)
        if norm is None:
            return None
        return self.groups.get(norm)


def load_enrichment_index(cache_conn: sqlite3.Connection) -> WebEnrichmentIndex:
    """Load imported web enrichment and LID mappings from .wa_viewer.db into memory."""
    has_table = bool(
        cache_conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='web_enrichment'"
        ).fetchone()
    )
    if not has_table:
        return WebEnrichmentIndex({}, {}, {}, {}, {})

    rows = cache_conn.execute(
        """
        SELECT entity_type, entity_id, pushname, about, about_ts,
               is_business, verified_name, business_level, is_smb, is_api,
               avatar_filename, source_updated_at
        FROM web_enrichment
        """
    ).fetchall()
    if not rows:
        return WebEnrichmentIndex({}, {}, {}, {}, {})

    contacts: dict[str, dict[str, Any]] = {}
    lids: dict[str, dict[str, Any]] = {}
    groups: dict[str, dict[str, Any]] = {}
    for r in rows:
        item = dict(r)
        etype = item["entity_type"]
        eid = item["entity_id"]
        if etype == "contact":
            contacts[eid] = item
        elif etype == "lid":
            lids[eid] = item
        elif etype == "group":
            groups[eid] = item

    lid_to_phone: dict[str, str] = {}
    phone_to_lids: dict[str, list[str]] = {}
    has_lid_tbl = bool(
        cache_conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='web_lid_mappings'"
        ).fetchone()
    )
    if has_lid_tbl:
        for lr in cache_conn.execute("SELECT lid, phone_digits FROM web_lid_mappings").fetchall():
            lid_s = str(lr[0])
            pn_s = str(lr[1])
            lid_to_phone[lid_s] = pn_s
            phone_to_lids.setdefault(pn_s, []).append(lid_s)

    return WebEnrichmentIndex(contacts, lids, groups, lid_to_phone, phone_to_lids)


def _load_group_row_to_jid_map(ctx: ViewerContext) -> dict[str, str]:
    """Map Android chat._id / iOS Z_PK string and preserved IDs to canonical @g.us JIDs."""
    mapping: dict[str, str] = {}
    wa_conn = ctx.get_wa()
    if wa_conn is not None:
        if ctx.source_type == "android":
            has_raw = ctx.caps.has_jid_raw_string
            has_srv = ctx.caps.has_jid_server
            sel = "j.raw_string" if has_raw else "NULL"
            srv_pred = "j.server = 'g.us'" if has_srv else "j.raw_string LIKE '%@g.us'"
            try:
                rows = wa_conn.execute(
                    f"""
                    SELECT CAST(c._id AS TEXT) AS cid, j.user AS juser, {sel} AS jraw
                    FROM chat c
                    JOIN jid j ON j._id = c.jid_row_id
                    WHERE c.subject IS NOT NULL OR ({srv_pred})
                    """
                ).fetchall()
                for r in rows:
                    jid_val = normalize_group_jid(r["jraw"])
                    if jid_val is None and r["juser"]:
                        jid_val = normalize_group_jid(f"{r['juser']}@g.us")
                    if jid_val:
                        mapping[str(r["cid"])] = jid_val
            except sqlite3.OperationalError:
                pass
        elif ctx.source_type == "ios":
            try:
                rows = wa_conn.execute(
                    """
                    SELECT CAST(Z_PK AS TEXT) AS cid, ZCONTACTJID AS cjid
                    FROM ZWACHATSESSION
                    WHERE ZGROUPINFO IS NOT NULL OR ZCONTACTJID LIKE '%@g.us'
                    """
                ).fetchall()
                for r in rows:
                    jid_val = normalize_group_jid(r["cjid"])
                    if jid_val:
                        mapping[str(r["cid"])] = jid_val
            except sqlite3.OperationalError:
                pass

    pres = ctx.get_preserved()
    if pres is not None:
        try:
            prows = pres.execute(
                "SELECT chat_id, chat_jid FROM preserved_chats WHERE chat_type = 'group'"
            ).fetchall()
            for r in prows:
                jid_val = normalize_group_jid(r["chat_jid"]) or normalize_group_jid(r["chat_id"])
                if jid_val:
                    mapping.setdefault(str(r["chat_id"]), jid_val)
        except sqlite3.OperationalError:
            pass
    return mapping


def _load_contact_chat_ident_map(ctx: ViewerContext) -> dict[str, tuple[str | None, str | None]]:
    """Map chat.id strings (especially iOS Z_PK) to (phone_digits, lid_jid)."""
    mapping: dict[str, tuple[str | None, str | None]] = {}
    wa_conn = ctx.get_wa()
    if wa_conn is not None:
        if ctx.source_type == "ios":
            has_ic = bool(
                wa_conn.execute(
                    "SELECT 1 FROM sqlite_temp_master WHERE type='table' AND name='_ios_contacts'"
                ).fetchone()
            )
            ic_join = "LEFT JOIN _ios_contacts ic ON ic.jid = cs.ZCONTACTJID" if has_ic else ""
            ic_pn = "ic.phone_number" if has_ic else "NULL"
            cs_ident = "cs.ZCONTACTIDENTIFIER" if ctx.caps.has_cs_ident else "NULL"
            try:
                rows = wa_conn.execute(
                    f"""
                    SELECT CAST(cs.Z_PK AS TEXT) AS cid,
                           cs.ZCONTACTJID AS cjid,
                           {cs_ident} AS cident,
                           {ic_pn} AS ic_phone
                    FROM ZWACHATSESSION cs
                    {ic_join}
                    WHERE cs.ZGROUPINFO IS NULL
                    """
                ).fetchall()
                for r in rows:
                    cjid = str(r["cjid"] or "").strip()
                    cident = str(r["cident"] or "").strip()
                    pn_raw = str(r["ic_phone"] or "").strip()
                    lid_jid = cjid.lower() if cjid.lower().endswith("@lid") else None
                    digits = canonical_digits(pn_raw)
                    if not digits and cjid.lower().endswith("@s.whatsapp.net"):
                        digits = canonical_digits(cjid)
                    if not digits and cident.lower().endswith("@s.whatsapp.net"):
                        digits = canonical_digits(cident)
                    mapping[str(r["cid"])] = (digits or None, lid_jid)
            except sqlite3.OperationalError:
                pass
        elif ctx.source_type == "android":
            has_jmr = bool(
                wa_conn.execute(
                    "SELECT 1 FROM sqlite_temp_master WHERE type='table' AND name='_jid_map_resolved'"
                ).fetchone()
            )
            jmr_join = (
                "LEFT JOIN _jid_map_resolved jm ON jm.lid_row_id = c.jid_row_id "
                "LEFT JOIN jid j_real ON j_real._id = jm.jid_row_id"
                if has_jmr
                else ""
            )
            real_user = "j_real.user" if has_jmr else "NULL"
            raw_col = "j.raw_string" if ctx.caps.has_jid_raw_string else "NULL"
            try:
                rows = wa_conn.execute(
                    f"""
                    SELECT j.user AS juser, {raw_col} AS jraw, {real_user} AS ruser
                    FROM chat c
                    JOIN jid j ON j._id = c.jid_row_id
                    {jmr_join}
                    WHERE c.subject IS NULL
                    """
                ).fetchall()
                for r in rows:
                    cid = str(r["juser"] or "").strip()
                    if not cid:
                        continue
                    jraw = str(r["jraw"] or "").strip().lower()
                    lid_jid = jraw if jraw.endswith("@lid") else None
                    pn = canonical_digits(r["ruser"]) or (
                        None if lid_jid else canonical_digits(cid)
                    )
                    mapping[cid] = (pn, lid_jid)
            except sqlite3.OperationalError:
                pass

    pres = ctx.get_preserved()
    if pres is not None:
        try:
            prows = pres.execute(
                "SELECT chat_id, chat_jid FROM preserved_chats WHERE chat_type = 'contact'"
            ).fetchall()
            for r in prows:
                cid = str(r["chat_id"])
                if cid in mapping:
                    continue
                cjid = str(r["chat_jid"] or "").strip().lower()
                lid_jid = cjid if cjid.endswith("@lid") else None
                pn = None if lid_jid else canonical_digits(cjid or cid)
                mapping[cid] = (pn or None, lid_jid)
        except sqlite3.OperationalError:
            pass
    return mapping


def get_enrichment_index(ctx: ViewerContext) -> WebEnrichmentIndex:
    """Return the enrichment index, reloading only when a new web import changed it."""
    cache_conn = ctx.get_cache()
    row = cache_conn.execute("SELECT value FROM sync_meta WHERE key = 'web_import_at'").fetchone()
    version = str(row["value"]) if row else None
    gen = getattr(ctx, "contacts_generation", 0)
    lock = getattr(ctx, "cache_dict_lock", None)
    with lock if lock is not None else contextlib.nullcontext():
        cached = ctx.web_index_cache
        if cached is not None and cached[0] == version:
            return cached[1]
    index = load_enrichment_index(cache_conn)
    with lock if lock is not None else contextlib.nullcontext():
        if getattr(ctx, "contacts_generation", 0) == gen:
            ctx.web_index_cache = (version, index)
    return index


def _cached_contact_ident_map(ctx: ViewerContext) -> dict[str, tuple[str | None, str | None]]:
    """Return the chat identity map, rebuilt only when the contacts generation changes."""
    generation = ctx.contacts_generation
    lock = getattr(ctx, "cache_dict_lock", None)
    with lock if lock is not None else contextlib.nullcontext():
        cached = ctx.web_contact_ident_cache
        if cached is not None and cached[0] == generation:
            return cached[1]
    mapping = _load_contact_chat_ident_map(ctx)
    with lock if lock is not None else contextlib.nullcontext():
        if ctx.contacts_generation == generation:
            ctx.web_contact_ident_cache = (generation, mapping)
    return mapping


def _cached_group_jid_map(ctx: ViewerContext) -> dict[str, str]:
    """Return the group row to JID map, rebuilt only when the contacts generation changes."""
    generation = ctx.contacts_generation
    lock = getattr(ctx, "cache_dict_lock", None)
    with lock if lock is not None else contextlib.nullcontext():
        cached = ctx.web_group_jid_cache
        if cached is not None and cached[0] == generation:
            return cached[1]
    mapping = _load_group_row_to_jid_map(ctx)
    with lock if lock is not None else contextlib.nullcontext():
        if ctx.contacts_generation == generation:
            ctx.web_group_jid_cache = (generation, mapping)
    return mapping


def verified_avatar_path(avatars_dir: Path, filename: str | None) -> Path | None:
    """Validate and return an existing avatar file path inside .avatars/, or None."""
    if not filename or not isinstance(filename, str):
        return None
    if not _SAFE_AVATAR_NAME_RE.match(filename):
        return None
    ext = filename.rsplit(".", 1)[-1].lower() if "." in filename else ""
    if ext not in AVATAR_MIME_BY_EXT:
        return None
    base = avatars_dir.resolve()
    candidate = (base / filename).resolve()
    if not candidate.is_relative_to(base) or candidate == base:
        return None
    if not candidate.is_file():
        return None
    return candidate


def resolve_avatar_file(
    ctx: ViewerContext,
    chat_type: str,
    chat_id: str,
    explicit_phone: str | None,
) -> Path | None:
    """Resolve safe local avatar file path for /api/avatar endpoints."""
    index = get_enrichment_index(ctx)
    if not index.has_data:
        return None
    avatars_dir = get_avatars_dir(ctx.output_root)

    entry: dict[str, Any] | None = None
    if chat_type == "group":
        gjid = normalize_group_jid(chat_id)
        if gjid is None:
            g_map = _cached_group_jid_map(ctx)
            gjid = g_map.get(str(chat_id))
        entry = index.resolve_group(gjid)
    elif chat_type == "contact":
        ident_map = _cached_contact_ident_map(ctx)
        pn, lid = ident_map.get(str(chat_id), (None, None))
        entry = index.resolve_contact(lid or str(chat_id), explicit_phone or pn)

    if not entry:
        return None
    return verified_avatar_path(avatars_dir, entry.get("avatar_filename"))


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
            av_file = entry.get("avatar_filename") if entry else None
            if av_file and verified_avatar_path(avatars_dir, av_file) is not None:
                chat["has_avatar"] = True
                chat["avatar_v"] = avatar_version_token(av_file)
            else:
                chat["has_avatar"] = False
                chat["avatar_v"] = None
            continue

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

        av_file = entry.get("avatar_filename") if entry else None
        if av_file and verified_avatar_path(avatars_dir, av_file) is not None:
            chat["has_avatar"] = True
            chat["avatar_v"] = avatar_version_token(av_file)
        else:
            chat["has_avatar"] = False
            chat["avatar_v"] = None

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

    av_file = entry.get("avatar_filename") if entry else None
    if av_file and verified_avatar_path(avatars_dir, av_file) is not None:
        info["has_avatar"] = True
        info["avatar_v"] = avatar_version_token(av_file)
    else:
        info["has_avatar"] = False
        info["avatar_v"] = None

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
            n_av = n_entry.get("avatar_filename") if n_entry else None
            if n_av and verified_avatar_path(avatars_dir, n_av) is not None:
                node["has_avatar"] = True
                node["avatar_v"] = avatar_version_token(n_av)
            else:
                node["has_avatar"] = False
                node["avatar_v"] = None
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
        av_file = entry.get("avatar_filename") if entry else None
        if av_file and verified_avatar_path(avatars_dir, av_file) is not None:
            call["has_avatar"] = True
            call["avatar_v"] = avatar_version_token(av_file)
        else:
            call["has_avatar"] = False
            call["avatar_v"] = None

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

        av_file = entry.get("avatar_filename") if entry else None
        if av_file and verified_avatar_path(avatars_dir, av_file) is not None:
            item["has_avatar"] = True
            item["avatar_v"] = avatar_version_token(av_file)
        else:
            item["has_avatar"] = False
            item["avatar_v"] = None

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
        av_file = entry.get("avatar_filename") if entry else None
        if av_file and verified_avatar_path(avatars_dir, av_file) is not None:
            grp["has_avatar"] = True
            grp["avatar_v"] = avatar_version_token(av_file)
        else:
            grp["has_avatar"] = False
            grp["avatar_v"] = None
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
            av_file = entry.get("avatar_filename")
            if av_file and verified_avatar_path(avatars_dir, av_file) is not None:
                contact["has_avatar"] = True
                contact["avatar_v"] = avatar_version_token(av_file)
            else:
                contact["has_avatar"] = False
                contact["avatar_v"] = None
        else:
            contact["has_avatar"] = False
            contact["avatar_v"] = None

    for grp in groups:
        if not index.has_data:
            grp["has_avatar"] = False
            grp["avatar_v"] = None
            continue
        cid = str(grp.get("chat_id") or "")
        gjid = normalize_group_jid(cid) or group_jids.get(cid)
        entry = index.resolve_group(gjid)
        av_file = entry.get("avatar_filename") if entry else None
        if av_file and verified_avatar_path(avatars_dir, av_file) is not None:
            grp["has_avatar"] = True
            grp["avatar_v"] = avatar_version_token(av_file)
        else:
            grp["has_avatar"] = False
            grp["avatar_v"] = None


def enrich_message_senders(ctx: ViewerContext, rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Replace fallback phone-string senders and fallback @mention names on message rows in-place."""
    if not rows:
        return rows
    index = get_enrichment_index(ctx)
    if not index.has_data:
        return rows

    for row in rows:
        if not row.get("from_me") and row.get("chat_type") == "group":
            sender = row.get("sender")
            if is_fallback_display_name(sender, None):
                s_entry = index.resolve_contact(sender, None)
                fallback = format_web_display_name(s_entry)
                if fallback:
                    row["sender"] = fallback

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
