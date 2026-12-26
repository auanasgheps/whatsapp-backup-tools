"""WebMessageInfo envelope decoder and messages.bin frame reader."""

from __future__ import annotations

import io
from typing import Any

from shared.protobuf import (
    parse_varint,
    parse_wire_fields,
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

from .wmi_context import (
    PROTO_STUB_TO_ANDROID_ACTION,
    PROTO_TO_ANDROID_STATUS,
    ReactionRecord,
    is_valid_jid_string,
    parse_message_key,
)
from .wmi_payload import WmiPayloadState, decode_wmi_message_payload


def decode_wmi(wmi_bytes: bytes) -> dict:
    """Decode a serialized WebMessageInfo (WMI) protobuf into a normalized message dictionary."""
    fields = parse_wire_fields(wmi_bytes)

    key_id = ""
    from_me = 0
    remote_jid = ""
    participant = ""

    # Field 1: MessageKey (remoteJid=1, fromMe=2, id=3, participant=4)
    if (key_bytes := _wire_bytes(fields, 1)) is not None:
        parsed_key = parse_message_key(key_bytes)
        remote_jid = parsed_key["remote_jid"]
        from_me = parsed_key["from_me"]
        key_id = parsed_key["key_id"]
        participant = parsed_key["participant"]

    # Field 5: participant (optional string participant = 5 in modern WebMessageInfo)
    if not participant and (p5 := _wire_str(fields, 5).strip()):
        participant = p5

    # Field 21: fallback participant
    if not participant and (p21 := _wire_str(fields, 21).strip()):
        participant = p21

    # Field 3: messageTimestamp
    timestamp_raw = _wire_int(fields, 3)
    # Convert seconds to milliseconds if timestamp is in Unix epoch seconds
    timestamp_ms = timestamp_raw * 1000 if timestamp_raw < 10000000000 else timestamp_raw

    # Field 4: status
    raw_status = _wire_int(fields, 4)
    status = PROTO_TO_ANDROID_STATUS.get(raw_status, raw_status) if from_me else 0

    # Field 16: starred
    starred = 1 if _wire_int(fields, 16) else 0

    # Field 39: photoChange (PhotoChange; e.g. group icon updates containing JPEG image bytes)
    # Field 40: userReceipt (repeated UserReceipt)
    user_receipts: list[dict] = []
    if 40 in fields:
        for tuple_item in fields[40]:
            ur_bytes = tuple_item[1]
            if not isinstance(ur_bytes, bytes):
                continue
            try:
                ur_fields = parse_wire_fields(ur_bytes)
            except Exception:
                continue
            ujid = _wire_str(ur_fields, 1)
            if ujid and not is_valid_jid_string(ujid):
                continue
            rec_raw = _wire_int(ur_fields, 2)
            read_raw = _wire_int(ur_fields, 3)
            play_raw = _wire_int(ur_fields, 4)

            def _ts_to_ms(ts_val: int) -> int | None:
                if not ts_val:
                    return None
                return ts_val * 1000 if ts_val < 10000000000 else ts_val

            user_receipts.append(
                {
                    "user_jid": ujid,
                    "receipt_timestamp": _ts_to_ms(rec_raw),
                    "read_timestamp": _ts_to_ms(read_raw),
                    "played_timestamp": _ts_to_ms(play_raw),
                }
            )

    # Field 19: pushName
    push_name = ""
    if 19 in fields and fields[19]:
        val = fields[19][0][1]
        if isinstance(val, bytes):
            push_name = val.decode("utf-8", errors="replace").strip()

    # Field 38: MediaData (localPath=1)
    local_path = None
    if 38 in fields and fields[38]:
        for tuple_item in fields[38]:
            md_bytes = tuple_item[1]
            if isinstance(md_bytes, bytes):
                try:
                    md_fields = parse_wire_fields(md_bytes)
                    if 1 in md_fields and isinstance(md_fields[1][0][1], bytes):
                        raw_lp = (
                            md_fields[1][0][1]
                            .decode("utf-8", errors="replace")
                            .strip()
                            .replace("\\", "/")
                        )
                        while raw_lp.startswith("./"):
                            raw_lp = raw_lp[2:]
                        if raw_lp.startswith("/"):
                            raw_lp = raw_lp.lstrip("/")
                        if raw_lp:
                            local_path = raw_lp
                            break
                except (ValueError, Exception):
                    pass

    # Field 24: messageStubType
    stub_type = None
    if 24 in fields and fields[24]:
        raw_stub = fields[24][0][1]
        if raw_stub == 1:
            # Protobuf StubType.REVOKE (1): message deleted by sender, maps to Android message_type = 15
            message_type = 15
            stub_type = None
        elif raw_stub == 132:
            # Protobuf StubType.ADMIN_REVOKE (132): message deleted by group admin, maps to Android message_type = 64
            message_type = 64
            stub_type = None
        else:
            stub_type = PROTO_STUB_TO_ANDROID_ACTION.get(raw_stub, raw_stub)
            message_type = 7
    else:
        message_type = 0

    # Field 25: messageStubParameters
    stub_params: list[str] = []
    if 25 in fields and fields[25]:
        for sp in fields[25]:
            if isinstance(sp[1], bytes):
                stub_params.append(sp[1].decode("utf-8", errors="replace"))
    text_data = None
    media_info = None
    sticker_audio_info = None
    vcard = None
    reaction_info = None
    poll_info = None
    poll_vote_info = None
    pin_info = None
    location_info = None
    revoke_info = None
    edit_info = None
    quoted_info = None
    link_preview_info = None
    is_view_once = 0
    is_ephemeral = 0

    # Field 41: Embedded reactions (repeated Reaction in WMI)
    embedded_reactions: list[ReactionRecord] = []
    if 41 in fields and fields[41]:
        for entry in fields[41]:
            if not isinstance(entry[1], bytes):
                continue
            try:
                rx_fields = parse_wire_fields(entry[1])
                target_key = (
                    parse_message_key(rx_fields[1][0][1])
                    if 1 in rx_fields and isinstance(rx_fields[1][0][1], bytes)
                    else {}
                )
                rx_emoji = _wire_str(rx_fields, 2)
                rx_ts_raw = _wire_int(rx_fields, 4) or _wire_int(rx_fields, 3)
                rx_sender_ts = (
                    rx_ts_raw * 1000
                    if 0 < rx_ts_raw < 10000000000
                    else (rx_ts_raw if rx_ts_raw else timestamp_ms)
                )
                unread = _wire_int(rx_fields, 5)
                embedded_reactions.append(
                    ReactionRecord(
                        target_key_id=target_key.get("key_id", ""),
                        target_remote_jid=target_key.get("remote_jid", ""),
                        target_from_me=target_key.get("from_me", 0),
                        reaction_key_id=target_key.get("key_id", ""),
                        reactor_jid=target_key.get("participant", ""),
                        emoji=rx_emoji,
                        sender_ts=rx_sender_ts,
                        is_revocation=(not rx_emoji),
                        unread=unread,
                    )
                )
            except (ValueError, Exception):
                pass

    # Field 45: Embedded poll votes (in poll creation/update WMI envelope)
    embedded_poll_votes: list[dict[str, Any]] = []
    if 45 in fields and fields[45]:
        for entry in fields[45]:
            if not isinstance(entry[1], bytes):
                continue
            try:
                sub = parse_wire_fields(entry[1])
                v_key = (
                    parse_message_key(sub[1][0][1])
                    if 1 in sub and isinstance(sub[1][0][1], bytes)
                    else {}
                )
                v_sender_ts = sub.get(3, [(0, 0)])[0][1] if 3 in sub else timestamp_ms
                v2 = (
                    parse_wire_fields(sub[2][0][1])
                    if 2 in sub and isinstance(sub[2][0][1], bytes)
                    else {}
                )
                selected_hashes = [
                    h[1] for h in v2.get(1, []) if isinstance(h[1], bytes) and len(h[1]) == 32
                ]
                embedded_poll_votes.append(
                    {
                        "key_id": v_key.get("key_id", ""),
                        "from_me": v_key.get("from_me", 0),
                        "participant": v_key.get("participant"),
                        "sender_ts": v_sender_ts,
                        "selected_option_hashes": selected_hashes,
                    }
                )
            except (ValueError, Exception):
                pass

    # Field 2: Message payload

    if (msg_payload := _wire_bytes(fields, 2)) is not None:
        _state = WmiPayloadState(
            message_type=message_type,
            text_data=text_data,
            media_info=media_info,
            sticker_audio_info=sticker_audio_info,
            vcard=vcard,
            reaction_info=reaction_info,
            poll_info=poll_info,
            poll_vote_info=poll_vote_info,
            pin_info=pin_info,
            location_info=location_info,
            revoke_info=revoke_info,
            edit_info=edit_info,
            is_view_once=is_view_once,
            is_ephemeral=is_ephemeral,
            quoted_info=quoted_info,
            link_preview_info=link_preview_info,
            embedded_poll_votes=embedded_poll_votes,
        )
        decode_wmi_message_payload(msg_payload, fields, timestamp_ms, _state)
        message_type = _state.message_type
        text_data = _state.text_data
        media_info = _state.media_info
        sticker_audio_info = _state.sticker_audio_info
        vcard = _state.vcard
        reaction_info = _state.reaction_info
        poll_info = _state.poll_info
        poll_vote_info = _state.poll_vote_info
        pin_info = _state.pin_info
        location_info = _state.location_info
        revoke_info = _state.revoke_info
        edit_info = _state.edit_info
        is_view_once = _state.is_view_once
        is_ephemeral = _state.is_ephemeral
        quoted_info = _state.quoted_info
        link_preview_info = _state.link_preview_info

    if media_info is not None and local_path:
        media_info["file_path"] = local_path

    has_content = bool(
        (text_data is not None and text_data != "")
        or media_info is not None
        or vcard is not None
        or poll_info is not None
        or poll_vote_info is not None
        or reaction_info is not None
        or pin_info is not None
        or location_info is not None
        or revoke_info is not None
        or edit_info is not None
        or link_preview_info is not None
        or embedded_poll_votes
        or embedded_reactions
        or stub_type is not None
        or message_type in (15, 64)
        or user_receipts
        or (from_me and status > 0)
    )

    return {
        "key_id": key_id,
        "from_me": from_me,
        "remote_jid": remote_jid,
        "participant": participant,
        "timestamp": timestamp_ms,
        "status": status,
        "starred": starred,
        "message_type": message_type,
        "text_data": text_data,
        "media_info": media_info,
        "sticker_audio_info": sticker_audio_info,
        "local_path": local_path,
        "vcard": vcard,
        "reaction_info": reaction_info,
        "embedded_reactions": embedded_reactions,
        "poll_info": poll_info,
        "poll_vote_info": poll_vote_info,
        "pin_info": pin_info,
        "location_info": location_info,
        "revoke_info": revoke_info,
        "edit_info": edit_info,
        "is_view_once": is_view_once,
        "is_ephemeral": is_ephemeral,
        "user_receipts": user_receipts,
        "quoted_info": quoted_info,
        "push_name": push_name,
        "embedded_poll_votes": embedded_poll_votes,
        "link_preview_info": link_preview_info,
        "stub_type": stub_type,
        "stub_params": stub_params,
        "has_content": has_content,
    }


def extract_messages_from_proto_frame(data: bytes) -> list[dict]:
    """
    Extract a list of normalized message dicts from a single protobuf frame.
    Supports both HistorySync payloads and direct WebMessageInfo records.
    """
    try:
        fields = parse_wire_fields(data)
    except (ValueError, Exception):
        return []

    # HistorySync: field 2 contains repeated conversations
    if 2 in fields:
        results = []
        for conv_tuple in fields[2]:
            conv_bytes = conv_tuple[1]
            if not isinstance(conv_bytes, bytes):
                continue
            try:
                conv_fields = parse_wire_fields(conv_bytes)
            except (ValueError, Exception):
                continue
            conv_id = _wire_str(conv_fields, 1)

            # Repeated HistorySyncMsg records (field 2 of Conversation)
            for hsm_tuple in conv_fields.get(2, []):
                hsm_bytes = hsm_tuple[1]
                if not isinstance(hsm_bytes, bytes):
                    continue
                try:
                    hsm_fields = parse_wire_fields(hsm_bytes)
                except (ValueError, Exception):
                    continue
                order_id = None
                if 2 in hsm_fields and hsm_fields[2]:
                    order_id = hsm_fields[2][0][1]

                # WebMessageInfo is field 1 of HistorySyncMsg
                for wmi_tuple in hsm_fields.get(1, []):
                    wmi_bytes = wmi_tuple[1]
                    if isinstance(wmi_bytes, bytes):
                        try:
                            msg = decode_wmi(wmi_bytes)
                        except (ValueError, Exception):
                            continue
                        if order_id is not None:
                            msg["order_id"] = int(order_id)
                        if not msg.get("remote_jid") and conv_id:
                            msg["remote_jid"] = conv_id
                        if is_valid_jid_string(msg.get("remote_jid", "")):
                            results.append(msg)
        if results:
            return results

    # Direct WebMessageInfo: field 1 contains MessageKey
    if 1 in fields:
        try:
            msg = decode_wmi(data)
        except (ValueError, Exception):
            return []
        if msg and is_valid_jid_string(msg.get("remote_jid", "")):
            return [msg]

    return []


def read_delimited_messages_bin(messages_bin_path: str) -> list[dict]:
    """Read all length-delimited protobuf records from a messages.bin file."""
    messages = []
    with open(messages_bin_path, "rb") as f:
        data = f.read()
    stream = io.BytesIO(data)
    while True:
        try:
            frame_len = parse_varint(stream)
            if frame_len is None:
                break
            frame_bytes = stream.read(frame_len)
            if len(frame_bytes) < frame_len:
                break
            extracted = extract_messages_from_proto_frame(frame_bytes)
            messages.extend(extracted)
        except (ValueError, IndexError):
            break
    return messages
