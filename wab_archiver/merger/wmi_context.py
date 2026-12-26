"""Protobuf message envelope, ContextInfo, JID sanitization, and ReactionRecord models."""

from __future__ import annotations

import re
import struct
from dataclasses import dataclass
from typing import Any

from shared.protobuf import (
    parse_varint as parse_varint,
)
from shared.protobuf import (
    parse_wire_fields as parse_wire_fields,
)
from shared.protobuf import (
    wire_bytes as _wire_bytes,
)
from shared.protobuf import (
    wire_int as _wire_int,
)
from shared.protobuf import (
    wire_str as _wire_str,
)

# Mapping from Protobuf WebMessageInfo.StubType enum integers to Android message_system.action_type
PROTO_STUB_TO_ANDROID_ACTION: dict[int, int] = {
    20: 11,  # GROUP_CREATE -> GROUP_CREATED
    21: 1,  # GROUP_CHANGE_SUBJECT -> SUBJECT_CHANGE
    22: 6,  # GROUP_CHANGE_ICON -> ICON_CHANGED
    24: 27,  # GROUP_CHANGE_DESCRIPTION -> DESCRIPTION_CHANGED
    25: 58,  # GROUP_CHANGE_RESTRICT -> ANNOUNCEMENT_MODE
    26: 58,  # GROUP_CHANGE_ANNOUNCE -> ANNOUNCEMENT_MODE
    27: 12,  # GROUP_PARTICIPANT_ADD -> PARTICIPANT_ADDED
    28: 14,  # GROUP_PARTICIPANT_REMOVE -> PARTICIPANT_REMOVED
    29: 15,  # GROUP_PARTICIPANT_PROMOTE -> ADMIN_PROMOTED
    30: 20,  # GROUP_PARTICIPANT_DEMOTE -> ADMIN_DEMOTED
    31: 79,  # GROUP_PARTICIPANT_INVITE -> JOINED_VIA_INVITE_LINK
    32: 13,  # GROUP_PARTICIPANT_LEAVE -> PARTICIPANT_LEFT
    67: 67,  # E2E_IDENTITY_CHANGED / EPHEMERAL_TIMER
}


def parse_message_key(key_bytes: bytes) -> dict:
    """Parse a serialized MessageKey protobuf into a dictionary."""
    kf = parse_wire_fields(key_bytes)
    remote_jid = _wire_str(kf, 1)
    from_me = 1 if (2 in kf and kf[2][0][1]) else 0
    key_id = _wire_str(kf, 3)
    participant = _wire_str(kf, 4)
    return {
        "remote_jid": remote_jid,
        "from_me": from_me,
        "key_id": key_id,
        "participant": participant,
    }


def unwrap_message_container(msg_fields: dict, max_depth: int) -> tuple[dict, dict]:
    """
    Recursively unwrap container messages (ephemeral, view-once, captioned document).
    Returns (unwrapped_fields, flags) where flags tracks is_view_once and is_ephemeral.
    """
    flags = {"is_view_once": 0, "is_ephemeral": 0}
    current_fields = msg_fields
    for _ in range(max_depth):
        # 40: ephemeralMessage -> field 1: message
        if 40 in current_fields and current_fields[40]:
            flags["is_ephemeral"] = 1
            payload = current_fields[40][0][1]
            if isinstance(payload, bytes):
                inner = parse_wire_fields(payload)
                if 1 in inner and inner[1] and isinstance(inner[1][0][1], bytes):
                    current_fields = parse_wire_fields(inner[1][0][1])
                    continue
        # 37: viewOnceMessage -> field 1: message
        if 37 in current_fields and current_fields[37]:
            flags["is_view_once"] = 1
            payload = current_fields[37][0][1]
            if isinstance(payload, bytes):
                inner = parse_wire_fields(payload)
                if 1 in inner and inner[1] and isinstance(inner[1][0][1], bytes):
                    current_fields = parse_wire_fields(inner[1][0][1])
                    continue
        # 55: viewOnceMessageV2 -> field 1: message
        if 55 in current_fields and current_fields[55]:
            flags["is_view_once"] = 1
            payload = current_fields[55][0][1]
            if isinstance(payload, bytes):
                inner = parse_wire_fields(payload)
                if 1 in inner and inner[1] and isinstance(inner[1][0][1], bytes):
                    current_fields = parse_wire_fields(inner[1][0][1])
                    continue
        # 59: viewOnceMessageV2Extension -> field 1: message
        if 59 in current_fields and current_fields[59]:
            flags["is_view_once"] = 1
            payload = current_fields[59][0][1]
            if isinstance(payload, bytes):
                inner = parse_wire_fields(payload)
                if 1 in inner and inner[1] and isinstance(inner[1][0][1], bytes):
                    current_fields = parse_wire_fields(inner[1][0][1])
                    continue
        # 53: documentWithCaptionMessage -> field 1: message
        if 53 in current_fields and current_fields[53]:
            payload = current_fields[53][0][1]
            if isinstance(payload, bytes):
                inner = parse_wire_fields(payload)
                if 1 in inner and inner[1] and isinstance(inner[1][0][1], bytes):
                    current_fields = parse_wire_fields(inner[1][0][1])
                    continue
        # 58: editedMessage -> field 1: message
        if 58 in current_fields and current_fields[58]:
            payload = current_fields[58][0][1]
            if isinstance(payload, bytes):
                inner = parse_wire_fields(payload)
                if 1 in inner and inner[1] and isinstance(inner[1][0][1], bytes):
                    current_fields = parse_wire_fields(inner[1][0][1])
                    continue
        # 62: groupMentionedMessage -> field 1: message
        if 62 in current_fields and current_fields[62]:
            payload = current_fields[62][0][1]
            if isinstance(payload, bytes):
                inner = parse_wire_fields(payload)
                if 1 in inner and inner[1] and isinstance(inner[1][0][1], bytes):
                    current_fields = parse_wire_fields(inner[1][0][1])
                    continue
        # 67: botInvokeMessage -> field 1: message
        if 67 in current_fields and current_fields[67]:
            payload = current_fields[67][0][1]
            if isinstance(payload, bytes):
                inner = parse_wire_fields(payload)
                if 1 in inner and inner[1] and isinstance(inner[1][0][1], bytes):
                    current_fields = parse_wire_fields(inner[1][0][1])
                    continue
        # 74: lottieStickerMessage, 134: audioStickerMessage, 142: audioStickerPackMessage (FutureProofMessage -> field 1: message)
        unwrapped_fp = False
        for fp_tag in (74, 134, 142):
            if fp_tag in current_fields and current_fields[fp_tag]:
                payload = current_fields[fp_tag][0][1]
                if isinstance(payload, bytes):
                    inner = parse_wire_fields(payload)
                    if 1 in inner and inner[1] and isinstance(inner[1][0][1], bytes):
                        current_fields = parse_wire_fields(inner[1][0][1])
                        unwrapped_fp = True
                        break
        if unwrapped_fp:
            continue
        break
    return current_fields, flags


PROTO_TO_ANDROID_STATUS: dict[int, int] = {
    0: 0,
    1: 0,
    2: 4,  # SERVER_ACK -> 4 (sent to server)
    3: 5,  # DELIVERY_ACK -> 5 (delivered to recipient)
    4: 13,  # READ -> 13 (read by recipient)
    5: 6,  # PLAYED -> 6 (played by recipient)
}


def extract_context_info(payload_fields: dict) -> dict | None:
    """Extract quoted message information from a ContextInfo protobuf field."""
    raw_ctx = None
    if 17 in payload_fields and isinstance(payload_fields[17][0][1], bytes):
        raw_ctx = payload_fields[17][0][1]
    elif 14 in payload_fields and isinstance(payload_fields[14][0][1], bytes):
        raw_ctx = payload_fields[14][0][1]
    elif 15 in payload_fields and isinstance(payload_fields[15][0][1], bytes):
        raw_ctx = payload_fields[15][0][1]
    if raw_ctx is None:
        return None

    ctx_fields = parse_wire_fields(raw_ctx)
    stanza_id = _wire_str(ctx_fields, 1)
    participant = _wire_str(ctx_fields, 2)

    quoted_text = None
    q_from_me = 0
    q_type = 0
    q_thumb = None
    q_media_info: dict | None = None
    q_loc_info: dict | None = None
    q_vcard: str | None = None
    if 3 in ctx_fields and isinstance(ctx_fields[3][0][1], bytes):
        raw_q_fields = parse_wire_fields(ctx_fields[3][0][1])
        q_fields, _ = unwrap_message_container(raw_q_fields, 4)
        if (q1_bytes := _wire_bytes(q_fields, 1)) is not None:
            quoted_text = q1_bytes.decode("utf-8", errors="replace")
            q_type = 0
        elif (q6_bytes := _wire_bytes(q_fields, 6)) is not None:
            sub = parse_wire_fields(q6_bytes)
            quoted_text = _wire_str(sub, 1)
            q_type = 0
            if thumb := _wire_bytes(sub, 16):
                q_thumb = thumb
        elif (q3_bytes := _wire_bytes(q_fields, 3)) is not None:
            sub = parse_wire_fields(q3_bytes)
            quoted_text = _wire_str(sub, 3)
            q_type = 1
            if thumb := _wire_bytes(sub, 16):
                q_thumb = thumb
            q_media_info = {
                "mime_type": _wire_str(sub, 2, "image/jpeg"),
                "file_size": _wire_int(sub, 5),
                "file_sha256": _wire_bytes(sub, 4) or b"",
                "file_enc_sha256": _wire_bytes(sub, 9) or b"",
                "media_key": _wire_bytes(sub, 8) or b"",
                "direct_path": _wire_str(sub, 11),
                "message_url": _wire_str(sub, 1),
                "height": _wire_int(sub, 6),
                "width": _wire_int(sub, 7),
                "media_name": quoted_text,
            }
        elif (q7_bytes := _wire_bytes(q_fields, 7)) is not None:
            sub = parse_wire_fields(q7_bytes)
            quoted_text = _wire_str(sub, 3) or _wire_str(sub, 8)
            q_type = 9
            if thumb := _wire_bytes(sub, 16):
                q_thumb = thumb
            q_media_info = {
                "mime_type": _wire_str(sub, 2, "application/octet-stream"),
                "file_size": _wire_int(sub, 5),
                "file_sha256": _wire_bytes(sub, 4) or b"",
                "file_enc_sha256": _wire_bytes(sub, 9) or b"",
                "media_key": _wire_bytes(sub, 8) or b"",
                "direct_path": _wire_str(sub, 11),
                "message_url": _wire_str(sub, 1),
                "media_name": quoted_text,
            }
        elif (q9_bytes := _wire_bytes(q_fields, 9)) is not None:
            sub = parse_wire_fields(q9_bytes)
            quoted_text = _wire_str(sub, 7)
            q_type = 3
            if thumb := _wire_bytes(sub, 16):
                q_thumb = thumb
            q_media_info = {
                "mime_type": _wire_str(sub, 2, "video/mp4"),
                "file_size": _wire_int(sub, 5),
                "file_sha256": _wire_bytes(sub, 4) or b"",
                "file_enc_sha256": _wire_bytes(sub, 9) or b"",
                "media_key": _wire_bytes(sub, 8) or b"",
                "direct_path": _wire_str(sub, 11),
                "message_url": _wire_str(sub, 1),
                "height": _wire_int(sub, 6),
                "width": _wire_int(sub, 7),
                "media_duration": _wire_int(sub, 8),
                "media_name": quoted_text,
            }
        elif (stk_payload := _wire_bytes(q_fields, 20) or _wire_bytes(q_fields, 26)) is not None:
            sub = parse_wire_fields(stk_payload)
            q_type = 20
            quoted_text = ""
            if thumb := _wire_bytes(sub, 16):
                q_thumb = thumb
            q_media_info = {
                "mime_type": _wire_str(sub, 2, "image/webp"),
                "file_size": _wire_int(sub, 5),
                "file_sha256": _wire_bytes(sub, 4) or b"",
                "file_enc_sha256": _wire_bytes(sub, 9) or b"",
                "media_key": _wire_bytes(sub, 8) or b"",
                "direct_path": _wire_str(sub, 11),
                "message_url": _wire_str(sub, 1),
                "height": _wire_int(sub, 6),
                "width": _wire_int(sub, 7),
            }
        elif (q8_bytes := _wire_bytes(q_fields, 8)) is not None:
            sub = parse_wire_fields(q8_bytes)
            is_ptt = bool(_wire_int(sub, 6))
            quoted_text = "🎵 Voice message" if is_ptt else "🎵 Audio"
            q_type = 2
            q_media_info = {
                "mime_type": _wire_str(sub, 2, "audio/ogg"),
                "file_size": _wire_int(sub, 4),
                "file_sha256": _wire_bytes(sub, 3) or b"",
                "file_enc_sha256": _wire_bytes(sub, 9) or b"",
                "media_key": _wire_bytes(sub, 7) or b"",
                "direct_path": _wire_str(sub, 10),
                "message_url": _wire_str(sub, 1),
                "media_duration": _wire_int(sub, 5),
                "media_name": quoted_text,
            }
        elif (q5_bytes := _wire_bytes(q_fields, 5) or _wire_bytes(q_fields, 18)) is not None:
            sub = parse_wire_fields(q5_bytes)
            loc_name = _wire_str(sub, 3)
            loc_addr = _wire_str(sub, 4)
            quoted_text = loc_name or loc_addr or "📍 Location"
            q_type = 5
            if thumb := _wire_bytes(sub, 16):
                q_thumb = thumb
            lat_b = _wire_bytes(sub, 1)
            lat = struct.unpack("<d", lat_b)[0] if lat_b is not None and len(lat_b) == 8 else 0.0
            lng_b = _wire_bytes(sub, 2)
            lng = struct.unpack("<d", lng_b)[0] if lng_b is not None and len(lng_b) == 8 else 0.0
            loc_url = _wire_str(sub, 5)
            q_loc_info = {
                "latitude": lat,
                "longitude": lng,
                "place_name": loc_name or None,
                "place_address": loc_addr or None,
                "url": loc_url or None,
                "thumbnail": q_thumb,
            }
        elif (c_bytes := _wire_bytes(q_fields, 4) or _wire_bytes(q_fields, 12)) is not None:
            sub = parse_wire_fields(c_bytes)
            c_name = _wire_str(sub, 1)
            quoted_text = c_name or "👤 Contact"
            q_type = 4
            if (vcard_bytes := _wire_bytes(sub, 2)) is not None:
                q_vcard = vcard_bytes.decode("utf-8", errors="replace")
        elif any(t in q_fields for t in (49, 60, 64, 93, 111)):
            p_tag = next(t for t in (49, 60, 64, 93, 111) if t in q_fields)
            raw_p = q_fields[p_tag][0][1]
            sub = parse_wire_fields(raw_p) if isinstance(raw_p, bytes) else {}
            if 1 in sub and isinstance(sub[1][0][1], bytes):
                try:
                    inner_cand = parse_wire_fields(sub[1][0][1])
                    nested_tag = next((t for t in (49, 60, 64, 93, 111) if t in inner_cand), None)
                    if (
                        nested_b := _wire_bytes(inner_cand, nested_tag)
                        if nested_tag is not None
                        else None
                    ) is not None:
                        sub = parse_wire_fields(nested_b)
                    elif 2 in inner_cand and any(
                        isinstance(opt[1], bytes) for opt in inner_cand.get(2, [])
                    ):
                        sub = inner_cand
                except Exception:
                    pass
            poll_name = ""
            if p_tag == 49 and 2 in sub and isinstance(sub[2][0][1], bytes):
                poll_name = sub[2][0][1].decode("utf-8", errors="replace")
            elif 1 in sub and isinstance(sub[1][0][1], bytes):
                poll_name = sub[1][0][1].decode("utf-8", errors="replace")
            elif 2 in sub and isinstance(sub[2][0][1], bytes):
                poll_name = sub[2][0][1].decode("utf-8", errors="replace")
            quoted_text = poll_name or "Poll"
            q_type = 66

    if (
        not q_thumb
        and 16 in ctx_fields
        and isinstance(ctx_fields[16][0][1], bytes)
        and ctx_fields[16][0][1]
    ):
        q_thumb = ctx_fields[16][0][1]

    mentioned_jids: list[str] = []
    for entry in ctx_fields.get(15, []):
        if entry[0] == 2 and isinstance(entry[1], bytes) and entry[1]:
            jid_s = entry[1].decode("utf-8", errors="replace").strip()
            if jid_s and "@" in jid_s:
                mentioned_jids.append(jid_s)
    mentioned_jids = list(dict.fromkeys(mentioned_jids))

    quoted_mentioned_jids: list[str] = []
    if 3 in ctx_fields and isinstance(ctx_fields[3][0][1], bytes):
        raw_q_fields_m = parse_wire_fields(ctx_fields[3][0][1])
        q_fields_m, _ = unwrap_message_container(raw_q_fields_m, 4)
        for q_sub_tag in (6, 3, 7, 8, 9, 20, 4, 5, 18, 42, 45, 49, 60, 64, 75, 93, 111):
            if q_sub_tag in q_fields_m and isinstance(q_fields_m[q_sub_tag][0][1], bytes):
                try:
                    qs_f = parse_wire_fields(q_fields_m[q_sub_tag][0][1])
                    for c_tag in (17, 14, 15):
                        if (q_ctx_b := _wire_bytes(qs_f, c_tag)) is not None:
                            q_ctx = parse_wire_fields(q_ctx_b)
                            for m_entry in q_ctx.get(15, []):
                                if m_entry[0] == 2 and isinstance(m_entry[1], bytes) and m_entry[1]:
                                    qj = m_entry[1].decode("utf-8", errors="replace").strip()
                                    if qj and "@" in qj:
                                        quoted_mentioned_jids.append(qj)
                except (ValueError, Exception):
                    pass
    quoted_mentioned_jids = list(dict.fromkeys(quoted_mentioned_jids))

    if (
        not stanza_id
        and not quoted_text
        and not participant
        and not q_thumb
        and not mentioned_jids
        and not quoted_mentioned_jids
    ):
        return None

    return {
        "stanza_id": stanza_id,
        "participant": participant,
        "quoted_text": quoted_text or "",
        "from_me": q_from_me,
        "message_type": q_type,
        "thumbnail": q_thumb,
        "media_info": q_media_info,
        "location_info": q_loc_info,
        "vcard": q_vcard,
        "mentioned_jids": mentioned_jids,
        "quoted_mentioned_jids": quoted_mentioned_jids,
    }


_VALID_JID_SERVERS = (
    "s.whatsapp.net",
    "g.us",
    "lid",
    "broadcast",
    "newsletter",
    "bot",
    "temp",
    "hosted",
    "hosted.lid",
    "status_me",
    "lid_me",
)


def sanitize_jid_string(jid_str: str) -> str:
    """Strip companion device and agent tokens from a JID string."""
    if not isinstance(jid_str, str) or not jid_str:
        return ""
    if "@" in jid_str:
        user, server = jid_str.split("@", 1)
        if server in ("s.whatsapp.net", "lid"):
            if ":" in user:
                user = user.split(":", 1)[0]
            if "." in user:
                user = user.split(".", 1)[0]
        elif ":" in user:
            user = user.split(":", 1)[0]
        return f"{user}@{server}"
    if ":" in jid_str:
        jid_str = jid_str.split(":", 1)[0]
    if "." in jid_str:
        jid_str = jid_str.split(".", 1)[0]
    return jid_str


def is_valid_jid_string(s: str) -> bool:
    """Validate that a string conforms to a WhatsApp JID structure."""
    if not isinstance(s, str) or not s or len(s) > 150:
        return False
    if any(ord(c) < 32 or ord(c) > 126 for c in s):
        return False
    if "@" in s:
        user_part, server_part = s.split("@", 1)
        if ":" in user_part:
            user_part = user_part.split(":", 1)[0]
        if not user_part:
            return False
        if server_part not in _VALID_JID_SERVERS and not server_part.endswith(
            (".whatsapp.net", ".g.us")
        ):
            return False
        if not re.match(r"^[a-zA-Z0-9_\-\.]+$", user_part):
            return False
        return True
    return s == "0"


@dataclass(frozen=True, slots=True)
class ReactionRecord:
    target_key_id: str
    target_remote_jid: str
    target_from_me: int
    reaction_key_id: str
    reactor_jid: str
    emoji: str
    sender_ts: int
    is_revocation: bool
    unread: int

    def __getitem__(self, item: str) -> Any:
        if item == "from_me":
            return self.target_from_me
        if item == "participant":
            return self.reactor_jid
        return getattr(self, item)

    def get(self, item: str, default: Any = None) -> Any:
        try:
            return self[item]
        except AttributeError:
            return default
