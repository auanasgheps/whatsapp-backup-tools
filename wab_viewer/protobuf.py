"""Pure-Python protobuf wire parsers for iOS WhatsApp payloads."""

from __future__ import annotations

import base64
import binascii

_IGNORED_EMOJI_MODIFIERS = frozenset({"\u200d", "\ufe0f"})


def _read_varint(data: bytes, offset: int) -> tuple[int, int]:
    """Read a base-128 varint from data starting at offset."""
    val = 0
    shift = 0
    n = len(data)
    while offset < n:
        if shift >= 70:
            raise ValueError("Varint exceeds 70-bit limit in protobuf payload")
        b = data[offset]
        offset += 1
        val |= (b & 0x7F) << shift
        if not (b & 0x80):
            return val, offset
        shift += 7
    raise ValueError("Truncated varint in protobuf payload")


def _iter_wire_fields(data: bytes) -> list[tuple[int, int, bytes | int]]:
    """Decode top-level protobuf wire fields as (field_num, wire_type, value)."""
    fields: list[tuple[int, int, bytes | int]] = []
    offset = 0
    n = len(data)
    while offset < n:
        try:
            tag, offset = _read_varint(data, offset)
        except ValueError:
            break
        field_num = tag >> 3
        wire_type = tag & 0x07
        if wire_type == 0:
            try:
                val, offset = _read_varint(data, offset)
            except ValueError:
                break
            fields.append((field_num, wire_type, val))
        elif wire_type == 2:
            try:
                length, offset = _read_varint(data, offset)
            except ValueError:
                break
            if length < 0 or offset + length > n:
                break
            fields.append((field_num, wire_type, data[offset : offset + length]))
            offset += length
        elif wire_type == 1:
            if offset + 8 > n:
                break
            fields.append((field_num, wire_type, data[offset : offset + 8]))
            offset += 8
        elif wire_type == 5:
            if offset + 4 > n:
                break
            fields.append((field_num, wire_type, data[offset : offset + 4]))
            offset += 4
        else:
            break
    return fields


def _parse_ios_chat_session_meta(raw_b64: str) -> tuple[int, bool, int]:
    """Extract (ephemeral_duration, is_pinned, pinned_time_ms) from iOS ZLASTMESSAGETEXT."""
    if not raw_b64:
        return 0, False, 0
    try:
        data = base64.b64decode(raw_b64)
    except (binascii.Error, ValueError):
        return 0, False, 0

    ephemeral_duration = 0
    is_pinned = False
    pinned_time = 0
    for field_num, wire_type, val in _iter_wire_fields(data):
        if wire_type == 0 and field_num == 2 and isinstance(val, int) and val > 0:
            ephemeral_duration = val
    return ephemeral_duration, is_pinned, pinned_time


def _parse_ios_community_link_entry(payload: bytes) -> dict | None:
    """Parse a single Tag 10 submessage from iOS ZLASTMESSAGETEXT."""
    jid = ""
    subject = ""
    is_announcement = False
    for fnum, wtype, val in _iter_wire_fields(payload):
        if wtype == 0 and fnum == 4 and val == 1:
            is_announcement = True
        elif wtype == 2 and isinstance(val, bytes):
            if fnum == 1:
                jid = val.decode("utf-8", errors="replace").strip()
            elif fnum == 2:
                subject = val.decode("utf-8", errors="replace").strip()
    if not jid:
        return None
    return {"jid": jid, "subject": subject, "is_announcement": is_announcement}


def parse_ios_community_meta(raw_b64: str) -> dict | None:
    """Extract community role_tag (Tag 131) and linked group entries (Tag 10) from iOS ZLASTMESSAGETEXT."""
    if not raw_b64:
        return None
    try:
        data = base64.b64decode(raw_b64)
    except (binascii.Error, ValueError):
        return None

    role_tag: int | None = None
    links: list[dict] = []
    for fnum, wtype, val in _iter_wire_fields(data):
        if wtype == 0 and fnum == 131 and isinstance(val, int):
            role_tag = val
        elif wtype == 2 and fnum == 10 and isinstance(val, bytes):
            entry = _parse_ios_community_link_entry(val)
            if entry is not None:
                links.append(entry)
    if role_tag is None and not links:
        return None
    return {"role_tag": role_tag, "links": links}


def _extract_ios_group_description(raw_pic_id: str) -> str | None:
    """Extract group description text from iOS ZWAGROUPINFO.ZPICTUREID protobuf."""
    if not raw_pic_id:
        return None
    s = raw_pic_id[1:] if raw_pic_id.startswith("+") else raw_pic_id
    try:
        data = base64.b64decode(s, validate=True)
    except (binascii.Error, ValueError):
        return None

    for field_num, wire_type, val in _iter_wire_fields(data):
        if field_num == 1 and wire_type == 2 and isinstance(val, bytes):
            for sub_num, sub_wire, sub_val in _iter_wire_fields(val):
                if sub_num == 3 and sub_wire == 2 and isinstance(sub_val, bytes):
                    desc = sub_val.decode("utf-8", errors="replace").strip()
                    return desc if desc else None
    return None


def _parse_ios_poll_blob(data: bytes) -> dict | None:
    """Parse poll question, options, selection mode, and votes from iOS ZRECEIPTINFO protobuf."""
    if not data:
        return None
    poll_blob: bytes | None = None
    for field_num, wire_type, val in _iter_wire_fields(data):
        if field_num == 8 and wire_type == 2 and isinstance(val, bytes):
            poll_blob = val

    if not poll_blob:
        return None

    question = ""
    options: list[str] = []
    selectable_count = 0
    votes: list[dict] = []

    for p_num, p_wire, p_val in _iter_wire_fields(poll_blob):
        if p_wire == 0 and p_num == 4 and isinstance(p_val, int):
            selectable_count = p_val
        elif p_wire == 2 and isinstance(p_val, bytes):
            if p_num == 2:
                question = p_val.decode("utf-8", errors="replace")
            elif p_num == 3:
                opt_name = ""
                for o_num, o_wire, o_val in _iter_wire_fields(p_val):
                    if o_num == 1 and o_wire == 2 and isinstance(o_val, bytes):
                        opt_name = o_val.decode("utf-8", errors="replace")
                options.append(opt_name)
            elif p_num == 5:
                v_opt_indices: list[int] = []
                client_ts = 0
                stanza_id = ""
                voter_jid = ""
                server_ts = 0
                for v_num, v_wire, v_val in _iter_wire_fields(p_val):
                    if v_wire == 0 and isinstance(v_val, int):
                        if v_num == 1:
                            v_opt_indices.append(v_val)
                        elif v_num == 2:
                            client_ts = v_val
                        elif v_num == 5:
                            server_ts = v_val
                    elif v_wire == 2 and isinstance(v_val, bytes):
                        if v_num == 1:
                            p_idx = 0
                            while p_idx < len(v_val):
                                try:
                                    idx_val, p_idx = _read_varint(v_val, p_idx)
                                except ValueError:
                                    break
                                v_opt_indices.append(idx_val)
                        elif v_num == 3:
                            stanza_id = v_val.decode("utf-8", errors="replace")
                        elif v_num == 4:
                            voter_jid = v_val.decode("utf-8", errors="replace")
                votes.append(
                    {
                        "option_indices": v_opt_indices,
                        "client_ts": client_ts,
                        "stanza_id": stanza_id,
                        "voter_jid": voter_jid,
                        "server_ts": server_ts,
                    }
                )

    return {
        "question": question,
        "options": options,
        "multiple_answers": (selectable_count == 0),
        "votes": votes,
    }


def _parse_protobuf(data: bytes) -> list:
    """Parse a protobuf blob into (field, wire_type, value) triples.

    Handles wire types: 0=varint, 1=fixed64, 2=length-delimited, 5=fixed32.
    Wire types 3,4,6,7 are deprecated protobuf — stopped.
    """
    results = []
    for f, w, val in _iter_wire_fields(data):
        if w == 0:
            results.append((f, "varint", val))
        elif w == 1 and isinstance(val, bytes):
            results.append((f, "fixed64", int.from_bytes(val, "little")))
        elif w == 2:
            results.append((f, "len", val))
    return results


def _decode_reaction_emoji(raw: bytes) -> str | None:
    """Decode a reaction sub-field as UTF-8 emoji text, preserving ZWJ/flags/skin tones/keycaps."""
    if not raw:
        return None
    try:
        text = raw.decode("utf-8").strip()
    except UnicodeDecodeError:
        return None
    if not text or "@" in text or text.isascii():
        return None
    if not any(
        ch not in _IGNORED_EMOJI_MODIFIERS and (ord(ch) == 0x20E3 or ord(ch) >= 0x2190)
        for ch in text
    ):
        return None
    return text


def _scan_emojis(data: bytes) -> list[str]:
    """Decode UTF-8 emoji sequences from raw bytes as hex strings."""
    emoji = _decode_reaction_emoji(data)
    if emoji is None:
        return []
    return [emoji.encode("utf-8").hex()]


def _parse_reactor_entry(data: bytes) -> tuple:
    """Extract (sender_hex, [emoji_hex, ...]) from a reactor entry sub-blob.

    Sub-fields 2 and 3 may contain emoji bytes. Sub-field 1 is the sender phone and
    must NOT be scanned for emojis.
    """
    sender = None
    all_emojis: list[str] = []
    for sf, sw, sv in _iter_wire_fields(data):
        if sw == 2 and isinstance(sv, bytes):
            if sf == 1:
                sender = sv.hex()
            elif sf in (2, 3):
                emoji = _decode_reaction_emoji(sv)
                if emoji is not None:
                    all_emojis.append(emoji.encode("utf-8").hex())
    return sender, all_emojis


def _extract_ios_reactions(receipt_bytes: bytes) -> list:
    """Extract (sender_hex, emoji_char) pairs from a ZRECEIPTINFO blob.

    Field 7 is the reactor group; each reactor is a repeated length-delimited
    sub-field (field 1 or 2). Sub-field 1 holds the sender, sub-fields 2/3 the emoji.
    """
    reactors = []
    for f, w, v in _iter_wire_fields(receipt_bytes):
        if f == 7 and w == 2 and isinstance(v, bytes):
            for _ef, ew, ev in _iter_wire_fields(v):
                if ew != 2 or not isinstance(ev, bytes):
                    continue
                sender = None
                emojis: list[str] = []
                for sf, sw, sv in _iter_wire_fields(ev):
                    if sw == 2 and isinstance(sv, bytes):
                        if sf == 1:
                            sender = sv.hex()
                        elif sf in (2, 3):
                            emoji = _decode_reaction_emoji(sv)
                            if emoji is not None:
                                emojis.append(emoji)
                for emoji_char in emojis:
                    reactors.append((sender, emoji_char))
            return reactors
    return []


def _extract_ios_reaction_reactors(receipt_bytes: bytes) -> list:
    """Extract per-reactor details from a ZRECEIPTINFO reaction group (field 7).

    Returns a list of dicts: {"phone": str|None, "lid": str|None, "emoji": str}.
    """
    out = []
    for f, w, v in _iter_wire_fields(receipt_bytes):
        if f == 7 and w == 2 and isinstance(v, bytes):
            for _ef, ew, ev in _iter_wire_fields(v):
                if ew != 2 or not isinstance(ev, bytes):
                    continue
                emojis: list[str] = []
                phone = None
                lid = None
                for sf, sw, sv in _iter_wire_fields(ev):
                    if sw != 2 or not isinstance(sv, bytes):
                        continue
                    if sf in (2, 3):
                        emoji = _decode_reaction_emoji(sv)
                        if emoji is not None:
                            emojis.append(emoji)
                    if sv.endswith(b"@s.whatsapp.net"):
                        phone = sv.decode("utf-8", errors="ignore").split("@")[0]
                    elif sv.endswith(b"@lid"):
                        lid = sv.decode("utf-8", errors="ignore")
                if not emojis:
                    continue
                out.append({"phone": phone, "lid": lid, "emoji": "".join(emojis)})
            return out
    return []


def _extract_ios_quoted_info(metadata_bytes: bytes | None) -> dict | None:
    """Extract quoted message metadata from iOS ZWAMEDIAITEM.ZMETADATA protobuf blob."""
    if not metadata_bytes or not isinstance(metadata_bytes, (bytes, bytearray)):
        return None
    q_stanza = None
    q_sender = None
    q_text = None
    q_has_thumb = False

    for field_num, wire_type, val in _iter_wire_fields(bytes(metadata_bytes)):
        if wire_type != 2 or not isinstance(val, bytes):
            continue
        if field_num == 5:
            q_stanza = val.decode("utf-8", errors="replace")
        elif field_num == 6:
            q_sender = val.decode("utf-8", errors="replace")
        elif field_num == 19:
            for sfield, swire, sdata in _iter_wire_fields(val):
                if swire != 2 or not isinstance(sdata, bytes):
                    continue
                if sfield == 1:
                    q_text = sdata.decode("utf-8", errors="replace")
                elif sfield == 6:
                    ex_text = None
                    ex_matched = None
                    for efield, ewire, edata in _iter_wire_fields(sdata):
                        if ewire != 2 or not isinstance(edata, bytes):
                            continue
                        if efield == 1:
                            ex_text = edata.decode("utf-8", errors="replace")
                        elif efield == 2 and not ex_text:
                            ex_matched = edata.decode("utf-8", errors="replace")
                        elif efield == 16 and edata:
                            q_has_thumb = True
                    q_text = ex_text or ex_matched or ""
                elif sfield == 3:
                    q_has_thumb = True
                    im_caption = None
                    for ifield, iwire, idata in _iter_wire_fields(sdata):
                        if iwire == 2 and ifield == 3 and isinstance(idata, bytes):
                            im_caption = idata.decode("utf-8", errors="replace")
                    q_text = f"📷 {im_caption}" if im_caption else "📷 Photo"
                elif sfield == 8:
                    q_text = "🎵 Audio"
                elif sfield == 9:
                    q_has_thumb = True
                    q_text = "🎥 Video"
                elif sfield == 26:
                    q_has_thumb = True
                    q_text = "Sticker"
                elif sfield == 7:
                    q_text = "📄 Document"

    if q_stanza:
        return {
            "quoted_stanza_id": q_stanza,
            "quoted_sender": q_sender,
            "quoted_text": q_text or "",
            "quoted_has_thumb": q_has_thumb,
        }
    return None


def _extract_ios_link_description(metadata_bytes: bytes | None) -> str | None:
    """Extract page description string from wire tag 3 of an iOS ZMETADATA protobuf blob."""
    if not metadata_bytes or not isinstance(metadata_bytes, (bytes, bytearray)):
        return None
    for field_num, wire_type, val in _iter_wire_fields(bytes(metadata_bytes)):
        if field_num == 3 and wire_type == 2 and isinstance(val, bytes):
            if b"\x00" not in val and b"\xff\xd8\xff" not in val:
                decoded = val.decode("utf-8", errors="replace")
                if not decoded.startswith("http"):
                    return decoded
    return None


def _extract_context_mentioned_jids(ctx_bytes: bytes) -> list[str]:
    """Extract Tag 15 / Tag 8 (mentionedJid) strings from a serialized ContextInfo blob."""
    jids: list[str] = []
    for field_num, wire_type, val in _iter_wire_fields(ctx_bytes):
        if field_num in (8, 15) and wire_type == 2 and isinstance(val, bytes) and val:
            jid = val.decode("utf-8", errors="replace").strip()
            if jid and "@" in jid:
                jids.append(jid)
    return jids


def _extract_ios_mentions(metadata_bytes: bytes | None) -> list[str]:
    """Extract mentioned JIDs (Tag 8 root, Tag 15 fallback/ContextInfo) from an iOS ZWAMEDIAITEM.ZMETADATA blob."""
    if not metadata_bytes or not isinstance(metadata_bytes, (bytes, bytearray)):
        return []
    raw = bytes(metadata_bytes)
    jids: list[str] = []
    for field_num, wire_type, val in _iter_wire_fields(raw):
        if field_num in (8, 15) and wire_type == 2 and isinstance(val, bytes) and val:
            jid = val.decode("utf-8", errors="replace").strip()
            if jid and "@" in jid:
                jids.append(jid)
        elif field_num == 19 and wire_type == 2 and isinstance(val, bytes) and val:
            # Quoted WebMessageInfo may contain nested sub-messages with ContextInfo (tags 17, 14, 15)
            for q_field, q_wire, q_val in _iter_wire_fields(val):
                if q_wire != 2 or not isinstance(q_val, bytes) or not q_val:
                    continue
                if q_field in (3, 6, 7, 8, 9, 18, 20, 26, 42, 45, 49, 60, 62, 64, 66, 75, 93, 111):
                    for sub_field, sub_wire, sub_val in _iter_wire_fields(q_val):
                        if (
                            sub_field in (14, 15, 17)
                            and sub_wire == 2
                            and isinstance(sub_val, bytes)
                            and sub_val
                        ):
                            jids.extend(_extract_context_mentioned_jids(sub_val))
    return list(dict.fromkeys(jids))
