"""Chat list row formatting, media-type normalization, and preview synthesis."""

from __future__ import annotations

import sqlite3
from typing import Any

from ...hydration import (
    _build_android_service_row,
    _build_ios_service_row,
    _media_type_from_path,
    _resolve_ios_jid,
)
from ...protobuf import _parse_ios_poll_blob
from ...system_events import format_participant_names
from ..sql_builder import _SUPPORTED_ANDROID_SYSTEM_ACTIONS

_ANDROID_TYPE_LABELS: dict[int, str] = {
    2: "audio",
    3: "video",
    5: "location",
    9: "document",
    13: "gif",
    16: "live_location",
    28: "video",
    81: "video",
}

_IOS_TYPE_LABELS: dict[int, str] = {
    2: "video",
    3: "audio",
    8: "document",
    11: "gif",
    16: "live_location",
    53: "audio",
    54: "video",
}


def _resolve_view_once_type(source_type: str, raw_type: int, media_path: str | None) -> str:
    if media_path:
        path = media_path if source_type == "android" else f"Message/{media_path}"
        return _media_type_from_path(path)
    if (source_type == "android" and raw_type in (3, 43)) or (
        source_type == "ios" and raw_type == 39
    ):
        return "video"
    if (source_type == "android" and raw_type in (2, 82)) or (
        source_type == "ios" and raw_type == 53
    ):
        return "audio"
    return "image"


def _resolve_regular_media_type(
    source_type: str,
    raw_type: int,
    media_path: str | None,
    last_msg_duration: Any,
) -> str:
    if media_path:
        path = media_path if source_type == "android" else f"Message/{media_path}"
        return _media_type_from_path(path)
    if source_type == "ios" and raw_type == 5:
        if last_msg_duration and last_msg_duration > 0:
            return "live_location"
        return "location"
    mapping = _ANDROID_TYPE_LABELS if source_type == "android" else _IOS_TYPE_LABELS
    return mapping.get(raw_type, "image")


def _apply_android_service_preview(
    d: dict[str, Any],
    last_msg_action_type: Any,
    last_msg_sender: str | None,
    last_msg_participant_names: list[str] | None,
    last_msg_participant_name: str | None,
) -> None:
    d["is_view_once"] = 0
    if d.get("type") == "contact" and last_msg_action_type == 1:
        d["last_msg_type"] = "deleted"
        d["last_msg_preview"] = (
            "You deleted this message" if d.get("last_msg_from_me") else "This message was deleted"
        )
        return
    if last_msg_action_type in _SUPPORTED_ANDROID_SYSTEM_ACTIONS:
        s_row = {
            "action_type": last_msg_action_type,
            "text_body": d.get("last_msg_preview", ""),
            "from_me": d.get("last_msg_from_me", 0),
            "sender": last_msg_sender,
            "participant_names": last_msg_participant_names,
            "participant_name": (
                format_participant_names(last_msg_participant_names)
                if last_msg_participant_names
                else (last_msg_participant_name or "")
            ),
        }
        preview_text, sys_ev = _build_android_service_row(s_row)
        d["last_msg_preview"] = preview_text
        if sys_ev is not None:
            d["last_msg_system_event"] = sys_ev
        d["last_msg_type"] = "service"
        return
    d["last_msg_preview"] = ""
    d["last_msg_type"] = "text"


def _apply_ios_service_preview(
    d: dict[str, Any],
    has_ios_group_event: bool,
    last_msg_group_event_type: Any,
    last_msg_sender_jid: str | None,
    last_msg_member_jid: str | None,
    ios_contacts_map: dict[str, tuple[str | None, str | None]],
) -> None:
    d["is_view_once"] = 0
    if not has_ios_group_event or (last_msg_group_event_type and last_msg_group_event_type > 0):
        sender_name = (
            _resolve_ios_jid(last_msg_sender_jid, ios_contacts_map) if last_msg_sender_jid else ""
        )
        s_row = {
            "group_event_type": last_msg_group_event_type,
            "text_body": d.get("last_msg_preview", ""),
            "from_me": d.get("last_msg_from_me", 0),
            "sender": sender_name,
            "member_jid": last_msg_member_jid or "",
            "chat_type": d.get("type", "contact"),
        }
        preview_text, sys_ev = _build_ios_service_row(s_row, ios_contacts_map)
        d["last_msg_preview"] = preview_text
        if sys_ev is not None:
            d["last_msg_system_event"] = sys_ev
        d["last_msg_type"] = "service"
        return
    d["last_msg_preview"] = ""
    d["last_msg_type"] = "text"


def _lookup_ios_poll_question(conn: sqlite3.Connection, last_msg_id: Any) -> str:
    if not last_msg_id:
        return ""
    try:
        info_r = conn.execute(
            "SELECT ZRECEIPTINFO FROM ZWAMESSAGEINFO WHERE ZMESSAGE = ? AND ZRECEIPTINFO IS NOT NULL",
            (last_msg_id,),
        ).fetchone()
        if info_r and info_r[0]:
            parsed = _parse_ios_poll_blob(bytes(info_r[0]))
            if parsed and parsed["question"]:
                return str(parsed["question"])
    except sqlite3.OperationalError:
        pass
    return ""


def apply_last_message_preview(
    d: dict[str, Any],
    ctx: Any,
    conn: sqlite3.Connection,
    android_p_map: dict[int, list[str]],
    android_poll_mids: set[int],
    android_vom_mids: set[int],
    android_revoked_mids: set[int],
    ios_contacts_map: dict[str, tuple[str | None, str | None]],
) -> None:
    """Normalize raw last-message fields on chat dict `d` in place."""
    raw_type = d.pop("last_msg_type", 0)
    media_path = d.pop("last_msg_media_path", None)
    last_msg_id = d.pop("last_msg_id", None)
    last_msg_action_type = d.pop("last_msg_action_type", None)
    last_msg_participant_name = d.pop("last_msg_participant_name", None)
    last_msg_participant_names = android_p_map.get(last_msg_id) if last_msg_id else None
    if not last_msg_participant_names and last_msg_participant_name:
        last_msg_participant_names = [last_msg_participant_name]
    last_msg_group_event_type = d.pop("last_msg_group_event_type", None)
    last_msg_sender = d.pop("last_msg_sender", None)
    last_msg_sender_jid = d.pop("last_msg_sender_jid", None)
    last_msg_member_jid = d.pop("last_msg_member_jid", None)
    last_msg_duration = d.pop("last_msg_duration", None)

    src = ctx.source_type
    if (src == "android" and (raw_type in (15, 64) or last_msg_id in android_revoked_mids)) or (
        src == "ios" and raw_type == 14
    ):
        d["last_msg_type"] = "deleted"
        if src == "android" and raw_type == 64:
            d["last_msg_preview"] = "This message was deleted by an admin"
        elif d.get("last_msg_from_me"):
            d["last_msg_preview"] = "You deleted this message"
        else:
            d["last_msg_preview"] = "This message was deleted"
        d["is_view_once"] = 0
    elif (src == "android" and (raw_type in (42, 43, 82) or last_msg_id in android_vom_mids)) or (
        src == "ios" and raw_type in (38, 39, 53)
    ):
        d["is_view_once"] = 1
        d["last_msg_type"] = _resolve_view_once_type(src, raw_type, media_path)
    elif src == "android" and raw_type == 7:
        _apply_android_service_preview(
            d,
            last_msg_action_type,
            last_msg_sender,
            last_msg_participant_names,
            last_msg_participant_name,
        )
    elif src == "ios" and raw_type in (6, 10):
        _apply_ios_service_preview(
            d,
            ctx.caps.has_ios_group_event,
            last_msg_group_event_type,
            last_msg_sender_jid,
            last_msg_member_jid,
            ios_contacts_map,
        )
    elif (
        src == "android" and (raw_type == 66 or (last_msg_id and last_msg_id in android_poll_mids))
    ) or (src == "ios" and raw_type == 46):
        d["is_view_once"] = 0
        d["last_msg_type"] = "poll"
        if src == "android":
            d["last_msg_preview"] = d.get("last_msg_preview") or "Poll"
        else:
            d["last_msg_preview"] = _lookup_ios_poll_question(conn, last_msg_id) or "Poll"
    elif (src == "android" and raw_type in (4, 14)) or (src == "ios" and raw_type == 4):
        d["is_view_once"] = 0
        d["last_msg_type"] = "vcard"
    elif (src == "android" and raw_type == 20) or (src == "ios" and raw_type == 15):
        d["is_view_once"] = 0
        d["last_msg_type"] = "sticker"
    elif (src == "ios" and raw_type == 7) or (
        (raw_type == 0 or raw_type is None)
        and (
            "http://" in (d.get("last_msg_preview") or "").lower()
            or "https://" in (d.get("last_msg_preview") or "").lower()
        )
    ):
        d["is_view_once"] = 0
        d["last_msg_type"] = "link"
    elif raw_type != 0:
        d["is_view_once"] = 0
        d["last_msg_type"] = _resolve_regular_media_type(
            src, raw_type, media_path, last_msg_duration
        )
    else:
        d["is_view_once"] = 0
        d["last_msg_type"] = "text"
