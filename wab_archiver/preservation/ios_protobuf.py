"""iOS CoreData protobuf parsers for receipts, polls, reactions, and quoted thumbnails."""

from __future__ import annotations

import base64
import json

from shared.protobuf import read_varint


def _read_protobuf_varint(buf: bytes, pos: int) -> tuple[int, int]:
    """Read a base-128 varint from buf starting at pos. Returns (value, new_pos)."""
    return read_varint(buf, pos)


def _parse_ios_receipt_reactions(data: bytes) -> str | None:
    """Extract comma-separated reactions string from iOS ZRECEIPTINFO protobuf blob."""
    if not data:
        return None
    try:
        offset = 0
        emojis: list[str] = []
        while offset < len(data):
            tag, offset = _read_protobuf_varint(data, offset)
            field_num = tag >> 3
            wire_type = tag & 0x07
            if wire_type == 0:
                _, offset = _read_protobuf_varint(data, offset)
            elif wire_type == 1:
                offset += 8
            elif wire_type == 2:
                length, offset = _read_protobuf_varint(data, offset)
                val = data[offset : offset + length]
                offset += length
                if field_num == 7:  # Field 7: repeated reactions group
                    r_offset = 0
                    while r_offset < len(val):
                        r_tag, r_offset = _read_protobuf_varint(val, r_offset)
                        r_wire = r_tag & 0x07
                        if r_wire == 0:
                            _, r_offset = _read_protobuf_varint(val, r_offset)
                        elif r_wire == 1:
                            r_offset += 8
                        elif r_wire == 2:
                            r_len, r_offset = _read_protobuf_varint(val, r_offset)
                            r_bytes = val[r_offset : r_offset + r_len]
                            r_offset += r_len
                            sub_offset = 0
                            while sub_offset < len(r_bytes):
                                s_tag, sub_offset = _read_protobuf_varint(r_bytes, sub_offset)
                                s_num = s_tag >> 3
                                s_wire = s_tag & 0x07
                                if s_wire == 0:
                                    _, sub_offset = _read_protobuf_varint(r_bytes, sub_offset)
                                elif s_wire == 1:
                                    sub_offset += 8
                                elif s_wire == 2:
                                    s_len, sub_offset = _read_protobuf_varint(r_bytes, sub_offset)
                                    s_bytes = r_bytes[sub_offset : sub_offset + s_len]
                                    sub_offset += s_len
                                    if s_num in (2, 3):
                                        emoji_cand = s_bytes.decode(
                                            "utf-8", errors="ignore"
                                        ).strip()
                                        if emoji_cand and not emoji_cand.endswith(
                                            ("@s.whatsapp.net", "@lid")
                                        ):
                                            emojis.append(emoji_cand)
                                elif s_wire == 5:
                                    sub_offset += 4
                                else:
                                    break
                        elif r_wire == 5:
                            r_offset += 4
                        else:
                            break
            elif wire_type == 5:
                offset += 4
            else:
                break
        return ",".join(emojis) if emojis else None
    except Exception:
        return None


def _parse_ios_receipt_poll(data: bytes) -> str | None:
    """Extract poll_data JSON string from iOS ZRECEIPTINFO protobuf blob."""
    if not data:
        return None
    try:
        offset = 0
        poll_blob = None
        while offset < len(data):
            tag, offset = _read_protobuf_varint(data, offset)
            field_num = tag >> 3
            wire_type = tag & 0x07
            if wire_type == 0:
                _, offset = _read_protobuf_varint(data, offset)
            elif wire_type == 1:
                offset += 8
            elif wire_type == 2:
                length, offset = _read_protobuf_varint(data, offset)
                val = data[offset : offset + length]
                offset += length
                if field_num == 8:  # Field 8: poll envelope
                    poll_blob = val
            elif wire_type == 5:
                offset += 4
            else:
                break

        if not poll_blob:
            return None

        p_offset = 0
        options: list[str] = []
        selectable_count = 1
        votes: list[list[int]] = []

        while p_offset < len(poll_blob):
            p_tag, p_offset = _read_protobuf_varint(poll_blob, p_offset)
            p_num = p_tag >> 3
            p_wire = p_tag & 0x07
            if p_wire == 0:
                val, p_offset = _read_protobuf_varint(poll_blob, p_offset)
                if p_num == 4:
                    selectable_count = val
            elif p_wire == 1:
                p_offset += 8
            elif p_wire == 2:
                p_len, p_offset = _read_protobuf_varint(poll_blob, p_offset)
                p_data = poll_blob[p_offset : p_offset + p_len]
                p_offset += p_len
                if p_num == 3:  # Option submessage
                    opt_offset = 0
                    opt_name = ""
                    while opt_offset < len(p_data):
                        o_tag, opt_offset = _read_protobuf_varint(p_data, opt_offset)
                        o_num = o_tag >> 3
                        o_wire = o_tag & 0x07
                        if o_wire == 0:
                            _, opt_offset = _read_protobuf_varint(p_data, opt_offset)
                        elif o_wire == 1:
                            opt_offset += 8
                        elif o_wire == 2:
                            o_len, opt_offset = _read_protobuf_varint(p_data, opt_offset)
                            o_bytes = p_data[opt_offset : opt_offset + o_len]
                            opt_offset += o_len
                            if o_num == 1:
                                opt_name = o_bytes.decode("utf-8", errors="replace")
                        elif o_wire == 5:
                            opt_offset += 4
                        else:
                            break
                    if opt_name:
                        options.append(opt_name)
                elif p_num == 5:  # Vote submessage
                    v_offset = 0
                    v_opt_indices: list[int] = []
                    while v_offset < len(p_data):
                        v_tag, v_offset = _read_protobuf_varint(p_data, v_offset)
                        v_num = v_tag >> 3
                        v_wire = v_tag & 0x07
                        if v_wire == 0:
                            v_val, v_offset = _read_protobuf_varint(p_data, v_offset)
                            if v_num == 1:
                                v_opt_indices.append(v_val)
                        elif v_wire == 1:
                            v_offset += 8
                        elif v_wire == 2:
                            v_len, v_offset = _read_protobuf_varint(p_data, v_offset)
                            v_bytes = p_data[v_offset : v_offset + v_len]
                            v_offset += v_len
                            if v_num == 1:
                                p_idx = 0
                                while p_idx < len(v_bytes):
                                    idx_val, p_idx = _read_protobuf_varint(v_bytes, p_idx)
                                    v_opt_indices.append(idx_val)
                        elif v_wire == 5:
                            v_offset += 4
                        else:
                            break
                    votes.append(v_opt_indices)
            elif p_wire == 5:
                p_offset += 4
            else:
                break

        if not options:
            return None

        option_votes = [0] * len(options)
        for voter_choices in votes:
            for idx in voter_choices:
                if 0 <= idx < len(options):
                    option_votes[idx] += 1

        poll_payload = {
            "selectable_options_count": selectable_count,
            "multiple_answers": (selectable_count == 0),
            "options": [
                {
                    "id": i,
                    "name": opt,
                    "votes": option_votes[i],
                    "vote_count": option_votes[i],
                }
                for i, opt in enumerate(options)
            ],
            "total_votes": sum(option_votes),
            "total_voters": len(votes),
        }
        return json.dumps(poll_payload, ensure_ascii=False, separators=(",", ":"))
    except Exception:
        return None


def _extract_ios_last_msg_meta(raw_b64: str | None) -> tuple[int, dict[str, int | None]]:
    """Extract (ephemeral_duration, {pinned_stanza_id: pin_expiry_ts}) from iOS ZLASTMESSAGETEXT."""
    if not raw_b64 or not isinstance(raw_b64, str):
        return 0, {}
    try:
        raw = base64.b64decode(raw_b64.strip())
    except Exception:
        return 0, {}
    ephem_dur = 0
    pins: dict[str, int | None] = {}
    pos = 0
    n = len(raw)
    while pos < n:
        try:
            tag, pos = _read_protobuf_varint(raw, pos)
        except Exception:
            break
        field_num = tag >> 3
        wire_type = tag & 0x07
        if wire_type == 0:
            try:
                val, pos = _read_protobuf_varint(raw, pos)
            except Exception:
                break
            if field_num == 2:
                ephem_dur = int(val)
        elif wire_type == 2:
            try:
                length, pos = _read_protobuf_varint(raw, pos)
            except Exception:
                break
            end = pos + length
            if end > n:
                break
            chunk = raw[pos:end]
            pos = end
            if field_num in (31, 34):
                # PinInChat: field 2 = composite key (<chat>_<stanza>_...), field 4 = (dur_sec, state)
                p_pos = 0
                pn = len(chunk)
                target_stanza = None
                pin_state = None
                pin_dur_sec = None
                while p_pos < pn:
                    try:
                        ptag, p_pos = _read_protobuf_varint(chunk, p_pos)
                    except Exception:
                        break
                    pf = ptag >> 3
                    pw = ptag & 0x07
                    if pw == 0:
                        try:
                            _, p_pos = _read_protobuf_varint(chunk, p_pos)
                        except Exception:
                            break
                    elif pw == 2:
                        try:
                            plen, p_pos = _read_protobuf_varint(chunk, p_pos)
                        except Exception:
                            break
                        pend = p_pos + plen
                        if pend > pn:
                            break
                        pchunk = chunk[p_pos:pend]
                        p_pos = pend
                        if pf == 2:
                            parts = pchunk.decode("utf-8", errors="ignore").split("_")
                            if len(parts) >= 2 and parts[1]:
                                target_stanza = parts[1]
                        elif pf == 4:
                            s_pos = 0
                            sn = len(pchunk)
                            while s_pos < sn:
                                try:
                                    stag, s_pos = _read_protobuf_varint(pchunk, s_pos)
                                except Exception:
                                    break
                                sf = stag >> 3
                                sw = stag & 0x07
                                if sw == 0:
                                    try:
                                        sval, s_pos = _read_protobuf_varint(pchunk, s_pos)
                                    except Exception:
                                        break
                                    if sf == 1:
                                        pin_dur_sec = int(sval)
                                    elif sf == 2:
                                        pin_state = int(sval)
                                elif sw == 2:
                                    try:
                                        slen, s_pos = _read_protobuf_varint(pchunk, s_pos)
                                    except Exception:
                                        break
                                    s_pos += slen
                                else:
                                    break
                    else:
                        break
                if target_stanza:
                    if pin_state == 1:
                        pins[target_stanza] = pin_dur_sec
                    else:
                        pins.pop(target_stanza, None)
        elif wire_type == 1:
            pos += 8
        elif wire_type == 5:
            pos += 4
        else:
            break
    return ephem_dur, pins


def _extract_ios_quoted_thumb(raw_meta: bytes | None) -> bytes | None:
    """Extract embedded JPEG micro-thumbnail from iOS ZWAMEDIAITEM.ZMETADATA Tag 19 (quotedMessage)."""
    if not raw_meta or not isinstance(raw_meta, (bytes, bytearray)):
        return None
    data = bytes(raw_meta)
    pos = 0
    n = len(data)
    while pos < n:
        try:
            tag, pos = _read_protobuf_varint(data, pos)
        except Exception:
            break
        field_num = tag >> 3
        wire_type = tag & 0x07
        if wire_type == 0:
            try:
                _, pos = _read_protobuf_varint(data, pos)
            except Exception:
                break
        elif wire_type == 2:
            try:
                length, pos = _read_protobuf_varint(data, pos)
            except Exception:
                break
            end = pos + length
            if end > n:
                break
            chunk = data[pos:end]
            pos = end
            if field_num == 19:
                soi = chunk.find(b"\xff\xd8\xff")
                if soi != -1:
                    eoi = chunk.find(b"\xff\xd9", soi + 3)
                    if eoi != -1:
                        return chunk[soi : eoi + 2]
        elif wire_type == 1:
            pos += 8
        elif wire_type == 5:
            pos += 4
        else:
            break
    return None
