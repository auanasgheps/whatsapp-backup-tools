"""Decoded WhatsApp Message (WebMessageInfo field 2) payload parser."""

from __future__ import annotations

import re
import struct
from dataclasses import dataclass, field

from shared.protobuf import (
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
    extract_context_info,
    parse_message_key,
    unwrap_message_container,
)


@dataclass(slots=True)
class WmiPayloadState:
    """Mutable accumulator populated while decoding WebMessageInfo field 2 (Message)."""

    message_type: int = 0
    text_data: str | None = None
    media_info: dict | None = None
    sticker_audio_info: dict | None = None
    vcard: str | None = None
    reaction_info: dict | None = None
    poll_info: dict | None = None
    poll_vote_info: dict | None = None
    pin_info: dict | None = None
    location_info: dict | None = None
    revoke_info: dict | None = None
    edit_info: dict | None = None
    is_view_once: int = 0
    is_ephemeral: int = 0
    quoted_info: dict | None = None
    link_preview_info: dict | None = None
    embedded_poll_votes: list[dict] = field(default_factory=list)


def _parse_sticker_payload(stk_fields: dict) -> tuple[dict, dict | None]:
    """Parse a StickerMessage protobuf into (media_info, sticker_audio_info)."""
    mimetype = _wire_str(stk_fields, 5, "image/webp")
    url = _wire_str(stk_fields, 1)
    file_sha256 = _wire_bytes(stk_fields, 2) or b""
    file_length = _wire_int(stk_fields, 9)
    media_info = {
        "mime_type": mimetype,
        "file_size": file_length,
        "file_sha256": file_sha256,
        "media_name": None,
        "message_url": url,
        "media_type": "sticker",
    }

    # StickerMessage Tag 26: oneof audio -> AudioMessage (WhatsApp Android 2.27+)
    sticker_audio_info: dict | None = None
    if (aud_bytes := _wire_bytes(stk_fields, 26)) is not None:
        aud_f = parse_wire_fields(aud_bytes)
        sticker_audio_info = {
            "url": _wire_str(aud_f, 1) or None,
            "mimetype": _wire_str(aud_f, 2, "audio/ogg; codecs=opus"),
            "file_sha256": _wire_bytes(aud_f, 3) or None,
            "file_length": _wire_int(aud_f, 4),
            "duration_seconds": _wire_int(aud_f, 5),
            "media_key": _wire_bytes(aud_f, 7) or None,
            "file_enc_sha256": _wire_bytes(aud_f, 8) or None,
            "direct_path": _wire_str(aud_f, 9) or None,
            "media_key_timestamp": _wire_int(aud_f, 10),
            "streaming_sidecar": _wire_bytes(aud_f, 18) or None,
            "waveform": _wire_bytes(aud_f, 19) or None,
        }
    return media_info, sticker_audio_info


def decode_wmi_message_payload(
    msg_payload: bytes,
    fields: dict[int, list[tuple[int, bytes | int]]],
    timestamp_ms: int,
    state: WmiPayloadState,
) -> None:
    """Decode WebMessageInfo field 2 (Message protobuf) into state."""
    raw_msg_fields = parse_wire_fields(msg_payload)
    message_type = state.message_type
    text_data = state.text_data
    media_info = state.media_info
    sticker_audio_info = state.sticker_audio_info
    vcard = state.vcard
    reaction_info = state.reaction_info
    poll_info = state.poll_info
    poll_vote_info = state.poll_vote_info
    pin_info = state.pin_info
    location_info = state.location_info
    revoke_info = state.revoke_info
    edit_info = state.edit_info
    is_view_once = state.is_view_once
    is_ephemeral = state.is_ephemeral
    quoted_info = state.quoted_info
    link_preview_info = state.link_preview_info
    embedded_poll_votes = state.embedded_poll_votes

    msg_fields, container_flags = unwrap_message_container(raw_msg_fields, 4)
    is_view_once = container_flags["is_view_once"]
    is_ephemeral = container_flags["is_ephemeral"]

    # 1: conversation (plain text)
    if (conv_bytes := _wire_bytes(msg_fields, 1)) is not None:
        message_type = 0
        text_data = conv_bytes.decode("utf-8", errors="replace")

    # 3: imageMessage
    elif (img_bytes := _wire_bytes(msg_fields, 3)) is not None:
        message_type = 42 if is_view_once else 1
        img_fields = parse_wire_fields(img_bytes)
        cap_b = _wire_bytes(img_fields, 3)
        caption = cap_b.decode("utf-8", errors="replace") if cap_b is not None else None
        text_data = caption
        mimetype = _wire_str(img_fields, 2, "image/jpeg")
        url = _wire_str(img_fields, 1)
        file_sha256 = _wire_bytes(img_fields, 4) or b""
        file_length = _wire_int(img_fields, 5)
        media_info = {
            "mime_type": mimetype,
            "file_size": file_length,
            "file_sha256": file_sha256,
            "media_name": caption,
            "message_url": url,
            "media_type": "image",
        }

    # 4: contactMessage
    elif (con_bytes := _wire_bytes(msg_fields, 4)) is not None:
        message_type = 4
        contact_fields = parse_wire_fields(con_bytes)
        dn_b = _wire_bytes(contact_fields, 1)
        display_name = dn_b.decode("utf-8", errors="replace") if dn_b is not None else None
        vc_b = _wire_bytes(contact_fields, 2)
        vcard_text = vc_b.decode("utf-8", errors="replace") if vc_b is not None else None
        text_data = display_name
        vcard = vcard_text

    # 5: locationMessage
    elif (loc_bytes := _wire_bytes(msg_fields, 5)) is not None:
        message_type = 5
        loc_fields = parse_wire_fields(loc_bytes)
        lat_b = _wire_bytes(loc_fields, 1)
        lat = struct.unpack("<d", lat_b)[0] if lat_b is not None and len(lat_b) == 8 else 0.0
        lng_b = _wire_bytes(loc_fields, 2)
        lng = struct.unpack("<d", lng_b)[0] if lng_b is not None and len(lng_b) == 8 else 0.0
        name_b = _wire_bytes(loc_fields, 3)
        name = name_b.decode("utf-8", errors="replace") if name_b is not None else None
        addr_b = _wire_bytes(loc_fields, 4)
        address = addr_b.decode("utf-8", errors="replace") if addr_b is not None else None
        url_b = _wire_bytes(loc_fields, 5)
        url = url_b.decode("utf-8", errors="replace") if url_b is not None else None
        cmt_b = _wire_bytes(loc_fields, 7)
        comment = cmt_b.decode("utf-8", errors="replace") if cmt_b is not None else None
        jpeg_thumbnail = _wire_bytes(loc_fields, 16) or None
        text_data = name or address or comment or f"{lat}, {lng}"
        location_info = {
            "latitude": lat,
            "longitude": lng,
            "place_name": name,
            "place_address": address,
            "url": url,
            "thumbnail": jpeg_thumbnail,
        }

    # 6: extendedTextMessage
    elif (ext_bytes := _wire_bytes(msg_fields, 6)) is not None:
        message_type = 0
        ext_fields = parse_wire_fields(ext_bytes)
        t1_b = _wire_bytes(ext_fields, 1)
        text_data = t1_b.decode("utf-8", errors="replace") if t1_b is not None else None
        t2_b = _wire_bytes(ext_fields, 2)
        matched_text = t2_b.decode("utf-8", errors="replace") if t2_b is not None else None
        t4_b = _wire_bytes(ext_fields, 4)
        canonical_url = t4_b.decode("utf-8", errors="replace") if t4_b is not None else None
        t5_b = _wire_bytes(ext_fields, 5)
        description = t5_b.decode("utf-8", errors="replace") if t5_b is not None else None
        t6_b = _wire_bytes(ext_fields, 6)
        title = t6_b.decode("utf-8", errors="replace") if t6_b is not None else None
        preview_type = _wire_int(ext_fields, 10)
        jpeg_thumbnail = _wire_bytes(ext_fields, 16) or None
        if not jpeg_thumbnail and (f16 := _wire_bytes(fields, 16)):
            jpeg_thumbnail = f16
        target_url = canonical_url or matched_text
        if not target_url and text_data:
            m_url = re.search(r"https?://[^\s<>\"']+", text_data)
            if m_url:
                target_url = m_url.group(0).rstrip(".,;:!?)'\"")
        dp_b = _wire_bytes(ext_fields, 19)
        direct_path = dp_b.decode("utf-8", errors="replace") if dp_b is not None else None
        thumb_sha256 = (
            ext_fields[20][0][1]
            if 20 in ext_fields and isinstance(ext_fields[20][0][1], bytes)
            else None
        )
        thumb_enc_sha256 = (
            ext_fields[21][0][1]
            if 21 in ext_fields and isinstance(ext_fields[21][0][1], bytes)
            else None
        )
        media_key = (
            ext_fields[22][0][1]
            if 22 in ext_fields and isinstance(ext_fields[22][0][1], bytes)
            else None
        )
        media_key_ts = (
            ext_fields[23][0][1]
            if 23 in ext_fields and isinstance(ext_fields[23][0][1], int)
            else None
        )
        thumb_height = (
            ext_fields[24][0][1]
            if 24 in ext_fields and isinstance(ext_fields[24][0][1], int)
            else None
        )
        thumb_width = (
            ext_fields[25][0][1]
            if 25 in ext_fields and isinstance(ext_fields[25][0][1], int)
            else None
        )
        if target_url or description or title or jpeg_thumbnail or direct_path:
            link_preview_info = {
                "url": target_url,
                "title": title,
                "description": description,
                "preview_type": preview_type,
                "thumbnail": jpeg_thumbnail,
                "thumbnail_direct_path": direct_path,
                "thumbnail_sha256": thumb_sha256,
                "thumbnail_enc_sha256": thumb_enc_sha256,
                "media_key": media_key,
                "media_key_timestamp": media_key_ts,
                "thumbnail_height": thumb_height,
                "thumbnail_width": thumb_width,
            }

    # 7: documentMessage
    elif (doc_bytes := _wire_bytes(msg_fields, 7)) is not None:
        message_type = 9
        doc_fields = parse_wire_fields(doc_bytes)
        t3_b = _wire_bytes(doc_fields, 3)
        title = t3_b.decode("utf-8", errors="replace") if t3_b is not None else None
        t8_b = _wire_bytes(doc_fields, 8)
        file_name = t8_b.decode("utf-8", errors="replace") if t8_b is not None else title
        text_data = title or file_name
        mimetype = _wire_str(doc_fields, 2, "application/octet-stream")
        url = _wire_str(doc_fields, 1)
        file_sha256 = _wire_bytes(doc_fields, 4) or b""
        file_length = _wire_int(doc_fields, 5)
        media_info = {
            "mime_type": mimetype,
            "file_size": file_length,
            "file_sha256": file_sha256,
            "media_name": file_name,
            "message_url": url,
            "media_type": "document",
        }

    # 8: audioMessage
    elif (aud_bytes := _wire_bytes(msg_fields, 8)) is not None:
        message_type = 82 if is_view_once else 2
        aud_fields = parse_wire_fields(aud_bytes)
        mimetype = _wire_str(aud_fields, 2, "audio/ogg")
        url = _wire_str(aud_fields, 1)
        file_sha256 = _wire_bytes(aud_fields, 3) or b""
        file_length = _wire_int(aud_fields, 4)
        is_ptt = bool(_wire_int(aud_fields, 6))
        waveform = _wire_bytes(aud_fields, 19)
        media_info = {
            "mime_type": mimetype,
            "file_size": file_length,
            "file_sha256": file_sha256,
            "media_name": None,
            "message_url": url,
            "media_type": "audio",
            "ptt": is_ptt,
            "waveform": waveform,
        }

    # 9: videoMessage
    elif (vid_bytes := _wire_bytes(msg_fields, 9)) is not None:
        message_type = 43 if is_view_once else 3
        vid_fields = parse_wire_fields(vid_bytes)
        cap_b = _wire_bytes(vid_fields, 7)
        caption = cap_b.decode("utf-8", errors="replace") if cap_b is not None else None
        text_data = caption
        mimetype = _wire_str(vid_fields, 2, "video/mp4")
        url = _wire_str(vid_fields, 1)
        file_sha256 = _wire_bytes(vid_fields, 3) or b""
        file_length = _wire_int(vid_fields, 4)
        media_info = {
            "mime_type": mimetype,
            "file_size": file_length,
            "file_sha256": file_sha256,
            "media_name": caption,
            "message_url": url,
            "media_type": "video",
        }

    # 12: protocolMessage (Revoke / Message Edit)
    elif (proto_bytes := _wire_bytes(msg_fields, 12)) is not None:
        proto_fields = parse_wire_fields(proto_bytes)
        pk_bytes = _wire_bytes(proto_fields, 1)
        target_key = parse_message_key(pk_bytes) if pk_bytes is not None else {}
        proto_type = _wire_int(proto_fields, 2)
        if proto_type == 0:  # REVOKE
            message_type = 15
            revoke_info = {"target_key_id": target_key.get("key_id", "")}
        elif proto_type == 14:  # MESSAGE_EDIT
            edited_ts = _wire_int(proto_fields, 10, timestamp_ms)
            new_text = None
            if (edit_bytes := _wire_bytes(proto_fields, 14)) is not None:
                edit_msg_fields = parse_wire_fields(edit_bytes)
                unwrapped_edit, edit_container_flags = unwrap_message_container(edit_msg_fields, 4)
                edit_vo = edit_container_flags.get("is_view_once", 0)

                # 1: conversation (plain text)
                if (ec_bytes := _wire_bytes(unwrapped_edit, 1)) is not None:
                    message_type = 0
                    new_text = ec_bytes.decode("utf-8", errors="replace")

                # 3: imageMessage
                elif (eimg_bytes := _wire_bytes(unwrapped_edit, 3)) is not None:
                    message_type = 42 if edit_vo else 1
                    img_f = parse_wire_fields(eimg_bytes)
                    cap_b = _wire_bytes(img_f, 3)
                    caption = cap_b.decode("utf-8", errors="replace") if cap_b is not None else None
                    new_text = caption
                    mimetype = _wire_str(img_f, 2, "image/jpeg")
                    url = _wire_str(img_f, 1)
                    file_sha256 = _wire_bytes(img_f, 4) or b""
                    file_length = _wire_int(img_f, 5)
                    media_info = {
                        "mime_type": mimetype,
                        "file_size": file_length,
                        "file_sha256": file_sha256,
                        "media_name": caption,
                        "message_url": url,
                        "media_type": "image",
                    }

                # 4: contactMessage
                elif (econ_bytes := _wire_bytes(unwrapped_edit, 4)) is not None:
                    message_type = 4
                    ct_f = parse_wire_fields(econ_bytes)
                    nt_b = _wire_bytes(ct_f, 1)
                    new_text = nt_b.decode("utf-8", errors="replace") if nt_b is not None else None
                    vc_b = _wire_bytes(ct_f, 2)
                    vcard = vc_b.decode("utf-8", errors="replace") if vc_b is not None else None

                # 5: locationMessage
                elif (eloc_bytes := _wire_bytes(unwrapped_edit, 5)) is not None:
                    message_type = 5
                    loc_f = parse_wire_fields(eloc_bytes)
                    lat_b = _wire_bytes(loc_f, 1)
                    lat = (
                        struct.unpack("<d", lat_b)[0]
                        if lat_b is not None and len(lat_b) == 8
                        else 0.0
                    )
                    lng_b = _wire_bytes(loc_f, 2)
                    lng = (
                        struct.unpack("<d", lng_b)[0]
                        if lng_b is not None and len(lng_b) == 8
                        else 0.0
                    )
                    name_b = _wire_bytes(loc_f, 3)
                    name = name_b.decode("utf-8", errors="replace") if name_b is not None else None
                    addr_b = _wire_bytes(loc_f, 4)
                    addr = addr_b.decode("utf-8", errors="replace") if addr_b is not None else None
                    new_text = name or addr or f"{lat}, {lng}"
                    location_info = {
                        "latitude": lat,
                        "longitude": lng,
                        "place_name": name,
                        "place_address": addr,
                    }

                # 6: extendedTextMessage
                elif (eext_bytes := _wire_bytes(unwrapped_edit, 6)) is not None:
                    message_type = 0
                    ext = parse_wire_fields(eext_bytes)
                    nt_b = _wire_bytes(ext, 1)
                    new_text = nt_b.decode("utf-8", errors="replace") if nt_b is not None else None

                # 7: documentMessage
                elif (edoc_bytes := _wire_bytes(unwrapped_edit, 7)) is not None:
                    message_type = 9
                    doc_f = parse_wire_fields(edoc_bytes)
                    t3_b = _wire_bytes(doc_f, 3)
                    title = t3_b.decode("utf-8", errors="replace") if t3_b is not None else None
                    t8_b = _wire_bytes(doc_f, 8)
                    fname = t8_b.decode("utf-8", errors="replace") if t8_b is not None else title
                    new_text = title or fname
                    mimetype = _wire_str(doc_f, 2, "application/octet-stream")
                    url = _wire_str(doc_f, 1)
                    file_sha256 = _wire_bytes(doc_f, 4) or b""
                    file_length = _wire_int(doc_f, 5)
                    media_info = {
                        "mime_type": mimetype,
                        "file_size": file_length,
                        "file_sha256": file_sha256,
                        "media_name": fname,
                        "message_url": url,
                        "media_type": "document",
                    }

                # 8: audioMessage
                elif (eaud_bytes := _wire_bytes(unwrapped_edit, 8)) is not None:
                    message_type = 82 if edit_vo else 2
                    aud_f = parse_wire_fields(eaud_bytes)
                    mimetype = _wire_str(aud_f, 2, "audio/ogg")
                    url = _wire_str(aud_f, 1)
                    file_sha256 = _wire_bytes(aud_f, 3) or b""
                    file_length = _wire_int(aud_f, 4)
                    waveform = _wire_bytes(aud_f, 19)
                    media_info = {
                        "mime_type": mimetype,
                        "file_size": file_length,
                        "file_sha256": file_sha256,
                        "media_name": None,
                        "message_url": url,
                        "media_type": "audio",
                        "waveform": waveform,
                    }

                # 9: videoMessage
                elif (evid_bytes := _wire_bytes(unwrapped_edit, 9)) is not None:
                    message_type = 43 if edit_vo else 3
                    vid_f = parse_wire_fields(evid_bytes)
                    cap_b = _wire_bytes(vid_f, 7)
                    caption = cap_b.decode("utf-8", errors="replace") if cap_b is not None else None
                    new_text = caption
                    mimetype = _wire_str(vid_f, 2, "video/mp4")
                    url = _wire_str(vid_f, 1)
                    file_sha256 = _wire_bytes(vid_f, 3) or b""
                    file_length = _wire_int(vid_f, 4)
                    media_info = {
                        "mime_type": mimetype,
                        "file_size": file_length,
                        "file_sha256": file_sha256,
                        "media_name": caption,
                        "message_url": url,
                        "media_type": "video",
                    }

                # 20 or 26: stickerMessage
                elif (
                    estk_bytes := _wire_bytes(unwrapped_edit, 20) or _wire_bytes(unwrapped_edit, 26)
                ) is not None:
                    message_type = 20
                    media_info, sticker_audio_info = _parse_sticker_payload(
                        parse_wire_fields(estk_bytes)
                    )

                # 64, 65, 66, 49, 93, 111: pollCreationMessage
                elif any(t in unwrapped_edit for t in (64, 65, 66, 49, 93, 111)):
                    message_type = 66
                    poll_tag = next(t for t in (64, 65, 66, 49, 93, 111) if t in unwrapped_edit)
                    poll_raw = _wire_bytes(unwrapped_edit, poll_tag)
                    p_fields = parse_wire_fields(poll_raw) if poll_raw is not None else {}
                    p_name = ""
                    p_opts = []
                    tag3_has_options = False
                    if 3 in p_fields and p_fields[3]:
                        first_opt = p_fields[3][0][1]
                        if isinstance(first_opt, bytes):
                            try:
                                f_opt = parse_wire_fields(first_opt)
                                if 1 in f_opt:
                                    tag3_has_options = True
                            except Exception:
                                pass

                    if tag3_has_options:
                        p_name = _wire_str(p_fields, 2)
                        raw_opts = p_fields.get(3, [])
                        selectable_count = _wire_int(p_fields, 4)
                    else:
                        p_name = _wire_str(p_fields, 1)
                        raw_opts = p_fields.get(2, [])
                        selectable_count = _wire_int(p_fields, 3)

                    for opt_t in raw_opts:
                        if isinstance(opt_t[1], bytes):
                            try:
                                of = parse_wire_fields(opt_t[1])
                                oname = _wire_str(of, 1)
                                if oname:
                                    p_opts.append(oname)
                            except Exception:
                                pass
                    new_text = p_name
                    poll_info = {
                        "name": p_name,
                        "options": p_opts,
                        "selectable_options_count": selectable_count,
                    }

            text_data = new_text
            edit_info = {
                "target_key_id": target_key.get("key_id", ""),
                "new_text": new_text,
                "edited_ts": edited_ts,
                "media_info": media_info,
                "message_type": message_type,
                "location_info": location_info,
                "vcard": vcard,
                "poll_info": poll_info,
            }

    # 13: contactsArrayMessage
    elif (ca_bytes := _wire_bytes(msg_fields, 13)) is not None:
        message_type = 14
        ca_fields = parse_wire_fields(ca_bytes)
        ca_b = _wire_bytes(ca_fields, 1)
        text_data = ca_b.decode("utf-8", errors="replace") if ca_b is not None else None

    # 18: liveLocationMessage
    elif (ll_bytes := _wire_bytes(msg_fields, 18)) is not None:
        message_type = 16
        ll_fields = parse_wire_fields(ll_bytes)
        lat_b = _wire_bytes(ll_fields, 1)
        lat = struct.unpack("<d", lat_b)[0] if lat_b is not None and len(lat_b) == 8 else 0.0
        lng_b = _wire_bytes(ll_fields, 2)
        lng = struct.unpack("<d", lng_b)[0] if lng_b is not None and len(lng_b) == 8 else 0.0
        cap_b = _wire_bytes(ll_fields, 6)
        caption = cap_b.decode("utf-8", errors="replace") if cap_b is not None else None
        duration = _wire_int(ll_fields, 8)
        seq_num = _wire_int(ll_fields, 7)
        jpeg_thumbnail = _wire_bytes(ll_fields, 16) or None
        text_data = caption or f"Live Location: {lat}, {lng}"
        location_info = {
            "latitude": lat,
            "longitude": lng,
            "place_name": None,
            "place_address": None,
            "url": None,
            "duration": duration,
            "sequence_number": seq_num,
            "thumbnail": jpeg_thumbnail,
        }

    # 20 or 26: stickerMessage
    elif (stk_payload := _wire_bytes(msg_fields, 20) or _wire_bytes(msg_fields, 26)) is not None:
        message_type = 20
        media_info, sticker_audio_info = _parse_sticker_payload(parse_wire_fields(stk_payload))

    # 42: buttonsMessage
    elif (btn_bytes := _wire_bytes(msg_fields, 42)) is not None:
        message_type = 0
        btn_fields = parse_wire_fields(btn_bytes)
        btn_b = _wire_bytes(btn_fields, 6)
        text_data = btn_b.decode("utf-8", errors="replace") if btn_b is not None else None

    # 45: interactiveMessage
    elif (im_bytes := _wire_bytes(msg_fields, 45)) is not None:
        message_type = 0
        im_fields = parse_wire_fields(im_bytes)
        if (body_bytes := _wire_bytes(im_fields, 1)) is not None:
            body_fields = parse_wire_fields(body_bytes)
            tb = _wire_bytes(body_fields, 1)
            text_data = tb.decode("utf-8", errors="replace") if tb is not None else None

    # 16, 46, 48, 56: reactionMessage (Tag 16 standard, 46 official, 48 backwards-compat, 56 encReactionMessage)
    elif any(t in msg_fields for t in (16, 46, 48, 56)):
        message_type = 25
        rx_tag = next(t for t in (16, 46, 48, 56) if t in msg_fields)
        react_payload = _wire_bytes(msg_fields, rx_tag)
        react_fields = parse_wire_fields(react_payload) if react_payload is not None else {}
        rk_b = _wire_bytes(react_fields, 1)
        target_key = parse_message_key(rk_b) if rk_b is not None else {}
        text_data = _wire_str(react_fields, 2)
        sender_ts_raw = _wire_int(react_fields, 4) or _wire_int(react_fields, 3)
        sender_ts = (
            sender_ts_raw * 1000
            if 0 < sender_ts_raw < 10000000000
            else (sender_ts_raw if sender_ts_raw else timestamp_ms)
        )
        reaction_info = {
            "target_key_id": target_key.get("key_id", ""),
            "target_remote_jid": target_key.get("remote_jid", ""),
            "target_from_me": target_key.get("from_me", 0),
            "target_participant": target_key.get("participant", ""),
            "emoji": text_data,
            "sender_ts": sender_ts,
        }

    # 49, 60, 64, 93, 111: pollCreationMessage (v1, v2, v3, v4, v5)
    elif any(t in msg_fields for t in (49, 60, 64, 93, 111)):
        message_type = 66
        poll_tag = next(t for t in (49, 60, 64, 93, 111) if t in msg_fields)
        raw_poll_payload = msg_fields[poll_tag][0][1]
        poll_fields = parse_wire_fields(raw_poll_payload)

        # Check if wrapped in FutureProofMessage (field 1 contains inner message or poll)
        if 1 in poll_fields and isinstance(poll_fields[1][0][1], bytes):
            try:
                inner_candidate = parse_wire_fields(poll_fields[1][0][1])
                nested_tag = next((t for t in (49, 60, 64, 93, 111) if t in inner_candidate), None)
                if (
                    nested_b := _wire_bytes(inner_candidate, nested_tag)
                    if nested_tag is not None
                    else None
                ) is not None:
                    poll_fields = parse_wire_fields(nested_b)
                elif 2 in inner_candidate and any(
                    isinstance(opt[1], bytes) for opt in inner_candidate.get(2, [])
                ):
                    poll_fields = inner_candidate
            except Exception:
                pass

        # Polymorphic field extraction:
        # Pattern A (V1, Tag 49): 1=encKey, 2=name (str), 3=options, 4=selectableCount
        # Pattern B (V3/V4/V5, Tag 64/93/111): 1=name (str), 2=options, 3=selectableCount
        name = ""
        options = []
        selectable_count = 0

        tag3_has_options = False
        if 3 in poll_fields and poll_fields[3]:
            first_opt = poll_fields[3][0][1]
            if isinstance(first_opt, bytes):
                try:
                    f_opt = parse_wire_fields(first_opt)
                    if 1 in f_opt:
                        tag3_has_options = True
                except Exception:
                    pass

        if tag3_has_options:
            if 2 in poll_fields and isinstance(poll_fields[2][0][1], bytes):
                name = poll_fields[2][0][1].decode("utf-8", errors="replace")
            raw_opts = poll_fields.get(3, [])
            selectable_count = poll_fields.get(4, [(0, 0)])[0][1] if 4 in poll_fields else 0
        else:
            if 1 in poll_fields and isinstance(poll_fields[1][0][1], bytes):
                name = poll_fields[1][0][1].decode("utf-8", errors="replace")
            raw_opts = poll_fields.get(2, [])
            selectable_count = poll_fields.get(3, [(0, 0)])[0][1] if 3 in poll_fields else 0

        for opt_tuple in raw_opts:
            if isinstance(opt_tuple[1], bytes):
                try:
                    opt_f = parse_wire_fields(opt_tuple[1])
                    opt_name = _wire_str(opt_f, 1)
                    if opt_name:
                        options.append(opt_name)
                except Exception:
                    pass

        text_data = name

        m_secret = None
        for container_fields in (msg_fields, poll_fields):
            if 35 in container_fields and isinstance(container_fields[35][0][1], bytes):
                try:
                    ctx_f = parse_wire_fields(container_fields[35][0][1])
                    if (
                        3 in ctx_f
                        and isinstance(ctx_f[3][0][1], bytes)
                        and len(ctx_f[3][0][1]) == 32
                    ):
                        m_secret = ctx_f[3][0][1]
                        break
                except (ValueError, Exception):
                    pass

        if quoted_info is None:
            quoted_info = extract_context_info(poll_fields)

        poll_info = {
            "question": name,
            "options": options,
            "selectable_count": selectable_count,
            "message_secret": m_secret,
            "embedded_votes": embedded_poll_votes,
        }

    # 50: pollUpdateMessage (poll vote)
    elif 50 in msg_fields:
        message_type = 67
        pu_fields = parse_wire_fields(msg_fields[50][0][1])
        poll_key = (
            parse_message_key(pu_fields[1][0][1])
            if 1 in pu_fields and isinstance(pu_fields[1][0][1], bytes)
            else {}
        )
        sender_ts = pu_fields.get(3, [(0, 0)])[0][1] if 3 in pu_fields else timestamp_ms
        opt_hashes: list[bytes] = []
        enc_payload: bytes | None = None
        enc_iv: bytes | None = None
        if 2 in pu_fields and isinstance(pu_fields[2][0][1], bytes):
            try:
                v2_fields = parse_wire_fields(pu_fields[2][0][1])
                for h in v2_fields.get(1, []) + v2_fields.get(3, []):
                    if isinstance(h[1], bytes) and len(h[1]) == 32:
                        opt_hashes.append(h[1])
                if not opt_hashes:
                    if 1 in v2_fields and isinstance(v2_fields[1][0][1], bytes):
                        enc_payload = v2_fields[1][0][1]
                    if (
                        2 in v2_fields
                        and isinstance(v2_fields[2][0][1], bytes)
                        and len(v2_fields[2][0][1]) == 12
                    ):
                        enc_iv = v2_fields[2][0][1]
            except (ValueError, Exception):
                pass
        poll_vote_info = {
            "poll_key_id": poll_key.get("key_id", ""),
            "sender_ts": sender_ts,
            "selected_option_hashes": opt_hashes,
            "enc_payload": enc_payload,
            "enc_iv": enc_iv,
        }

    # 63: pinInChatMessage
    elif 63 in msg_fields:
        message_type = 79
        pin_fields = parse_wire_fields(msg_fields[63][0][1])
        target_key = (
            parse_message_key(pin_fields[1][0][1])
            if 1 in pin_fields and isinstance(pin_fields[1][0][1], bytes)
            else {}
        )
        pin_type = pin_fields.get(2, [(0, 1)])[0][1] if 2 in pin_fields else 1
        sender_ts = pin_fields.get(3, [(0, 0)])[0][1] if 3 in pin_fields else timestamp_ms
        pin_info = {
            "target_key_id": target_key.get("key_id", ""),
            "pin_state": 1 if pin_type == 1 else 0,
            "sender_ts": sender_ts,
        }

    # 66: ptvMessage (Push-To-Video / Video Note)
    elif (ptv_bytes := _wire_bytes(msg_fields, 66)) is not None:
        message_type = 28
        ptv_fields = parse_wire_fields(ptv_bytes)
        mimetype = _wire_str(ptv_fields, 2, "video/mp4")
        url = _wire_str(ptv_fields, 1)
        file_sha256 = _wire_bytes(ptv_fields, 3) or b""
        file_length = _wire_int(ptv_fields, 4)
        media_info = {
            "mime_type": mimetype,
            "file_size": file_length,
            "file_sha256": file_sha256,
            "media_name": None,
            "message_url": url,
            "media_type": "video",
        }

    # 75: eventMessage (Scheduled Calendar Event)
    elif (ev_bytes := _wire_bytes(msg_fields, 75)) is not None:
        message_type = 0
        ev_fields = parse_wire_fields(ev_bytes)
        title = _wire_str(ev_fields, 1)
        desc = _wire_str(ev_fields, 2)
        text_data = (
            f"📅 {title}" + (f" - {desc}" if desc else "") if title else (desc or "📅 Event")
        )

    if quoted_info is None:
        for sub_tag in (6, 3, 7, 8, 9, 20, 4, 5, 18, 42, 45, 75):
            if (
                sub_tag in msg_fields
                and msg_fields[sub_tag]
                and isinstance(msg_fields[sub_tag][0][1], bytes)
            ):
                try:
                    sub_fields = parse_wire_fields(msg_fields[sub_tag][0][1])
                    qi = extract_context_info(sub_fields)
                    if qi:
                        quoted_info = qi
                        break
                except (ValueError, Exception):
                    pass

    state.message_type = message_type
    state.text_data = text_data
    state.media_info = media_info
    state.sticker_audio_info = sticker_audio_info
    state.vcard = vcard
    state.reaction_info = reaction_info
    state.poll_info = poll_info
    state.poll_vote_info = poll_vote_info
    state.pin_info = pin_info
    state.location_info = location_info
    state.revoke_info = revoke_info
    state.edit_info = edit_info
    state.is_view_once = is_view_once
    state.is_ephemeral = is_ephemeral
    state.quoted_info = quoted_info
    state.link_preview_info = link_preview_info
