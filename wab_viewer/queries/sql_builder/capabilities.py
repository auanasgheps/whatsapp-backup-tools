"""Source database schema capability probing for Android and iOS."""

from __future__ import annotations

import contextlib
import sqlite3
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from ...context import SchemaCapabilities


def _check_android_hd_association(wa_conn: sqlite3.Connection) -> bool:
    try:
        has_table = wa_conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='message_association'"
        ).fetchone()
        if not has_table:
            return False
        has_hd = wa_conn.execute(
            "SELECT 1 FROM message_association WHERE association_type IN (12, 7) LIMIT 1"
        ).fetchone()
        return bool(has_hd)
    except sqlite3.OperationalError:
        return False


def _check_ios_hd_association(wa_db_path: str, ext_db_path: Path | None) -> bool:
    if ext_db_path is None or not ext_db_path.is_file():
        return False
    try:
        with contextlib.closing(sqlite3.connect(wa_db_path)) as conn:
            conn.execute("ATTACH DATABASE ? AS ext", (str(ext_db_path),))
            has_table = conn.execute(
                "SELECT 1 FROM ext.sqlite_master WHERE type='table' AND name='message_parent_association'"
            ).fetchone()
            if not has_table:
                return False
            has_hd = conn.execute(
                "SELECT 1 FROM ext.message_parent_association WHERE type IN (10, 5) LIMIT 1"
            ).fetchone()
            return bool(has_hd)
    except sqlite3.OperationalError:
        return False


def detect_schema_capabilities(
    wa_db_path: str | None,
    source_type: str | None,
    output_root: Path,
) -> SchemaCapabilities:
    """Inspect source database tables and columns to build immutable SchemaCapabilities."""
    from ...context import SchemaCapabilities
    from ...db_cache import _find_ios_db

    has_android_hd = False
    has_ios_hd = False
    has_ios_ext_pinned = False
    ext_pin_key_col = "key_id"
    has_ext_thread_id_deleted = False
    if source_type == "android" and wa_db_path is not None:
        try:
            tmp_chk = sqlite3.connect(wa_db_path)
            has_android_hd = _check_android_hd_association(tmp_chk)
            tmp_chk.close()
        except sqlite3.OperationalError:
            has_android_hd = False
    if source_type == "ios" and wa_db_path is not None:
        ext_db_init = _find_ios_db(wa_db_path, "ExtChatDatabase.sqlite", output_root)
        if not ext_db_init:
            ext_db_init = _find_ios_db(wa_db_path, "ExtChatDB/ExtChatDatabase.sqlite", output_root)
        has_ios_hd = _check_ios_hd_association(wa_db_path, ext_db_init)
        if ext_db_init and ext_db_init.is_file():
            try:
                with sqlite3.connect(
                    f"file:{ext_db_init.resolve().as_posix()}?mode=ro", uri=True
                ) as _ec:
                    has_tm = _ec.execute(
                        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='thread_messages'"
                    ).fetchone()
                    if has_tm:
                        has_ios_ext_pinned = True
                        tm_cols = {
                            r[1]
                            for r in _ec.execute("PRAGMA table_info(thread_messages)").fetchall()
                        }
                        ext_pin_key_col = (
                            "key_id"
                            if "key_id" in tm_cols
                            else ("stanza_id" if "stanza_id" in tm_cols else "key_id")
                        )
                        has_ti = _ec.execute(
                            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='thread_id'"
                        ).fetchone()
                        if has_ti:
                            ti_cols = {
                                r[1] for r in _ec.execute("PRAGMA table_info(thread_id)").fetchall()
                            }
                            has_ext_thread_id_deleted = (
                                "deleted" in ti_cols and "thread_key_id" in tm_cols
                            )
            except Exception:
                has_ios_ext_pinned = False
                has_ext_thread_id_deleted = False

    has_reactions = False
    has_ios_reactions = False
    has_audio_data = False
    has_lid_dn = False
    has_message_system = False
    has_mcp = False
    has_ios_group_event = False
    has_jid_server = False
    has_jid_raw_string = False
    has_android_edit_info = False
    has_android_add_on = False
    has_mei_ts = False
    has_mao_ts = False
    has_android_key_id = False
    has_ios_stanza_id = False
    has_message_thumbnail = False
    has_media_hash_thumbnail = False
    has_message_quoted_media = False
    has_message_quoted_text = False
    has_message_quoted_location = False
    has_mm_width = False
    has_mm_height = False
    has_mm_size = False
    has_mm_duration = False
    has_mm_file_hash = False
    has_mm_gif_attribution = False
    has_ios_aspect_ratio = False
    has_ios_filesize = False
    has_ios_duration = False
    has_mq_key_id = False
    has_mq_msg_type = False
    has_mq_pm_chat = False
    has_message_view_once_media = False
    has_message_revoked = False
    has_message_location = False
    has_ml_lat = False
    has_ml_lng = False
    has_ml_name = False
    has_ml_address = False
    has_ml_url = False
    has_ml_duration = False
    has_ios_lat = False
    has_ios_lng = False
    _mi_cols = set()
    _mdi_cols = set()
    has_ios_mdi = False
    has_ios_mdi_thumb = False
    has_ios_mdi_matched = False
    has_ios_mdi_title = False
    has_ios_mdi_summary = False
    has_pin_in_chat_table = False
    has_chat_archived = False
    has_chat_unseen = False
    has_chat_ephemeral = False
    has_chat_business_state = False
    has_msg_sys_biz_state = False
    has_chat_group_type = False
    has_community_chat = False
    has_msg_sys_group_nodes = False
    has_msg_sys_comm_link = False
    has_msg_sys_group_parent = False
    has_msg_sys_sibling_link = False
    has_parent_group_participants = False
    has_cs_archived = False
    has_cs_unread = False
    has_cs_last_msg_text = False
    has_cs_ident = False
    has_cs_last_msg_date = False
    has_msg_origination_flags = False
    has_message_forwarded = False
    has_mf_forward_score = False
    has_ios_zflags = False
    if wa_db_path is not None:
        with contextlib.closing(sqlite3.connect(str(wa_db_path))) as _tmp_wa:
            _wa_tables = {
                r[0]
                for r in _tmp_wa.execute(
                    "SELECT name FROM sqlite_master WHERE type='table'"
                ).fetchall()
            }
            has_message_view_once_media = "message_view_once_media" in _wa_tables
            has_message_revoked = "message_revoked" in _wa_tables
            has_reactions = (
                "message_add_on" in _wa_tables and "message_add_on_reaction" in _wa_tables
            )
            has_message_poll = "message_poll" in _wa_tables
            has_pin_in_chat_table = "message_add_on_pin_in_chat" in _wa_tables
            _mao_cols = (
                {r[1] for r in _tmp_wa.execute("PRAGMA table_info(message_add_on)").fetchall()}
                if "message_add_on" in _wa_tables
                else set()
            )
            has_message_add_on = (
                "message_add_on" in _wa_tables and "message_add_on_type" in _mao_cols
            )
            has_audio_data = "audio_data" in _wa_tables
            has_ios_reactions = "ZWAMESSAGEINFO" in _wa_tables
            has_lid_dn = "lid_display_name" in _wa_tables
            has_message_system = "message_system" in _wa_tables
            has_mcp = "message_system_chat_participant" in _wa_tables
            has_message_thumbnail = "message_thumbnail" in _wa_tables
            has_media_hash_thumbnail = "media_hash_thumbnail" in _wa_tables
            has_message_quoted_media = "message_quoted_media" in _wa_tables
            has_message_quoted_text = "message_quoted_text" in _wa_tables
            has_message_quoted_location = "message_quoted_location" in _wa_tables
            _mq_cols = (
                {r[1] for r in _tmp_wa.execute("PRAGMA table_info(message_quoted)").fetchall()}
                if "message_quoted" in _wa_tables
                else set()
            )
            has_mq_key_id = "key_id" in _mq_cols
            has_mq_msg_type = "message_type" in _mq_cols
            has_mq_pm_chat = "parent_message_chat_row_id" in _mq_cols
            _mm_cols = (
                {r[1] for r in _tmp_wa.execute("PRAGMA table_info(message_media)").fetchall()}
                if "message_media" in _wa_tables
                else set()
            )
            has_mm_width = "width" in _mm_cols
            has_mm_height = "height" in _mm_cols
            has_mm_size = "file_size" in _mm_cols
            has_mm_duration = "media_duration" in _mm_cols
            has_mm_file_hash = "file_hash" in _mm_cols
            has_mm_gif_attribution = "gif_attribution" in _mm_cols
            _msg_cols = (
                {r[1] for r in _tmp_wa.execute("PRAGMA table_info(message)").fetchall()}
                if "message" in _wa_tables
                else set()
            )
            has_msg_origin = "origin" in _msg_cols
            has_android_key_id = "key_id" in _msg_cols
            _mei_cols = (
                {r[1] for r in _tmp_wa.execute("PRAGMA table_info(message_edit_info)").fetchall()}
                if "message_edit_info" in _wa_tables
                else set()
            )
            has_android_edit_info = (
                "message_edit_info" in _wa_tables and "message_row_id" in _mei_cols
            )
            has_mei_ts = "edited_timestamp" in _mei_cols

            _mao_cols = (
                {r[1] for r in _tmp_wa.execute("PRAGMA table_info(message_add_on)").fetchall()}
                if "message_add_on" in _wa_tables
                else set()
            )
            has_android_add_on = (
                "message_add_on" in _wa_tables
                and "message_add_on_type" in _mao_cols
                and "parent_message_row_id" in _mao_cols
            )
            has_mao_ts = "timestamp" in _mao_cols
            has_message_media_map = (
                "message_media_map" in _wa_tables
                and "extended_media_data" in _wa_tables
                and bool(_tmp_wa.execute("SELECT 1 FROM message_media_map LIMIT 1").fetchone())
            )
            _jid_cols = (
                {r[1] for r in _tmp_wa.execute("PRAGMA table_info(jid)").fetchall()}
                if "jid" in _wa_tables
                else set()
            )
            has_jid_server = "server" in _jid_cols
            has_jid_raw_string = "raw_string" in _jid_cols
            _mi_cols = (
                {r[1] for r in _tmp_wa.execute("PRAGMA table_info(ZWAMEDIAITEM)").fetchall()}
                if "ZWAMEDIAITEM" in _wa_tables
                else set()
            )
            has_ios_media_origin = "ZMEDIAORIGIN" in _mi_cols
            has_ios_vcard_name = "ZVCARDNAME" in _mi_cols
            has_ios_vcard_string = "ZVCARDSTRING" in _mi_cols
            has_ios_aspect_ratio = "ZASPECTRATIO" in _mi_cols
            has_ios_filesize = "ZFILESIZE" in _mi_cols
            has_ios_duration = "ZMOVIEDURATION" in _mi_cols
            has_ios_title = "ZTITLE" in _mi_cols
            has_ios_mediaurl = "ZMEDIAURL" in _mi_cols
            has_ios_metadata = "ZMETADATA" in _mi_cols
            has_message_text = "message_text" in _wa_tables
            _mt_cols = (
                {r[1] for r in _tmp_wa.execute("PRAGMA table_info(message_text)").fetchall()}
                if has_message_text
                else set()
            )
            has_mt_title = "page_title" in _mt_cols
            has_mt_desc = "description" in _mt_cols
            has_mt_url = "url" in _mt_cols
            has_mt_preview_type = "preview_type" in _mt_cols
            has_message_location = "message_location" in _wa_tables
            _ml_cols = (
                {r[1] for r in _tmp_wa.execute("PRAGMA table_info(message_location)").fetchall()}
                if has_message_location
                else set()
            )
            has_ml_lat = "latitude" in _ml_cols
            has_ml_lng = "longitude" in _ml_cols
            has_ml_name = "place_name" in _ml_cols
            has_ml_address = "place_address" in _ml_cols
            has_ml_url = "url" in _ml_cols
            has_ml_duration = "live_location_share_duration" in _ml_cols
            has_ios_lat = "ZLATITUDE" in _mi_cols
            has_ios_lng = "ZLONGITUDE" in _mi_cols
            _mdi_cols = (
                {r[1] for r in _tmp_wa.execute("PRAGMA table_info(ZWAMESSAGEDATAITEM)").fetchall()}
                if "ZWAMESSAGEDATAITEM" in _wa_tables
                else set()
            )
            has_ios_mdi = bool(_mdi_cols)
            has_ios_mdi_thumb = "ZTHUMBNAILPATH" in _mdi_cols
            has_ios_mdi_matched = "ZMATCHEDTEXT" in _mdi_cols
            has_ios_mdi_title = "ZTITLE" in _mdi_cols
            has_ios_mdi_summary = "ZSUMMARY" in _mdi_cols
            _zwa_cols = (
                {r[1] for r in _tmp_wa.execute("PRAGMA table_info(ZWAMESSAGE)").fetchall()}
                if "ZWAMESSAGE" in _wa_tables
                else set()
            )
            has_ios_group_event = "ZGROUPEVENTTYPE" in _zwa_cols
            has_ios_stanza_id = "ZSTANZAID" in _zwa_cols
            has_ios_zflags = "ZFLAGS" in _zwa_cols
            has_message_forwarded = "message_forwarded" in _wa_tables
            _mf_cols = (
                {r[1] for r in _tmp_wa.execute("PRAGMA table_info(message_forwarded)").fetchall()}
                if has_message_forwarded
                else set()
            )
            has_mf_forward_score = "forward_score" in _mf_cols
            _chat_cols = (
                {r[1] for r in _tmp_wa.execute("PRAGMA table_info(chat)").fetchall()}
                if "chat" in _wa_tables
                else set()
            )
            has_chat_archived = "archived" in _chat_cols
            has_chat_unseen = "unseen_message_count" in _chat_cols
            has_chat_ephemeral = "ephemeral_expiration" in _chat_cols
            has_chat_business_state = "business_chat_state" in _chat_cols
            has_msg_sys_biz_state = "message_system_business_state" in _wa_tables
            has_chat_group_type = "group_type" in _chat_cols
            has_community_chat = "community_chat" in _wa_tables
            has_msg_sys_group_nodes = "message_system_with_group_nodes" in _wa_tables
            has_msg_sys_comm_link = "message_system_community_link_changed" in _wa_tables
            has_msg_sys_group_parent = "message_system_group_with_parent" in _wa_tables
            has_msg_sys_sibling_link = "message_system_sibling_group_link_change" in _wa_tables
            has_parent_group_participants = "parent_group_participants" in _wa_tables
            _cs_cols = (
                {r[1] for r in _tmp_wa.execute("PRAGMA table_info(ZWACHATSESSION)").fetchall()}
                if "ZWACHATSESSION" in _wa_tables
                else set()
            )
            has_cs_archived = "ZARCHIVED" in _cs_cols or "ZISARCHIVED" in _cs_cols
            has_cs_unread = "ZUNREADCOUNT" in _cs_cols
            has_cs_last_msg_text = "ZLASTMESSAGETEXT" in _cs_cols
            cs_archived_col_name = (
                "ZARCHIVED"
                if "ZARCHIVED" in _cs_cols
                else ("ZISARCHIVED" if "ZISARCHIVED" in _cs_cols else "ZARCHIVED")
            )
            has_cs_ident = "ZCONTACTIDENTIFIER" in _cs_cols
            has_cs_last_msg_date = "ZLASTMESSAGEDATE" in _cs_cols

    has_ios_sort = "ZSORT" in _zwa_cols if wa_db_path is not None else False
    has_ios_starred = "ZSTARRED" in _zwa_cols if wa_db_path is not None else False
    has_msg_starred = "starred" in _msg_cols if wa_db_path is not None else False
    has_msg_origination_flags = (
        "origination_flags" in _msg_cols if wa_db_path is not None else False
    )
    has_wa_zwamessage_parent = (
        ("ZWAMESSAGE" in _wa_tables and "ZPARENTMESSAGE" in _zwa_cols)
        if wa_db_path is not None
        else False
    )
    return SchemaCapabilities(
        has_android_hd=has_android_hd,
        has_ios_hd=has_ios_hd,
        has_ios_ext_pinned=has_ios_ext_pinned,
        ext_pin_key_col=ext_pin_key_col,
        has_ext_thread_id_deleted=has_ext_thread_id_deleted,
        has_reactions=has_reactions,
        has_ios_reactions=has_ios_reactions,
        has_message_poll=has_message_poll if wa_db_path is not None else False,
        has_message_add_on=has_message_add_on,
        has_pin_in_chat_table=has_pin_in_chat_table,
        has_lid_dn=has_lid_dn,
        has_message_system=has_message_system,
        has_mcp=has_mcp,
        has_ios_group_event=has_ios_group_event,
        has_jid_server=has_jid_server,
        has_jid_raw_string=has_jid_raw_string,
        has_android_edit_info=has_android_edit_info,
        has_android_add_on=has_android_add_on,
        has_mei_ts=has_mei_ts,
        has_mao_ts=has_mao_ts,
        has_android_key_id=has_android_key_id,
        has_ios_stanza_id=has_ios_stanza_id,
        has_ios_sort=has_ios_sort,
        has_ios_starred=has_ios_starred,
        has_msg_starred=has_msg_starred,
        has_wa_zwamessage_parent=has_wa_zwamessage_parent,
        has_message_thumbnail=has_message_thumbnail,
        has_media_hash_thumbnail=has_media_hash_thumbnail,
        has_message_quoted_media=has_message_quoted_media,
        has_message_quoted_text=has_message_quoted_text,
        has_message_quoted_location=has_message_quoted_location,
        has_mm_width=has_mm_width,
        has_mm_height=has_mm_height,
        has_mm_size=has_mm_size,
        has_mm_duration=has_mm_duration,
        has_mm_file_hash=has_mm_file_hash,
        has_mm_gif_attribution=has_mm_gif_attribution,
        has_message_media_map=has_message_media_map if wa_db_path is not None else False,
        has_ios_vcard_name=has_ios_vcard_name if wa_db_path is not None else False,
        has_ios_vcard_string=has_ios_vcard_string if wa_db_path is not None else False,
        has_ios_aspect_ratio=has_ios_aspect_ratio,
        has_ios_filesize=has_ios_filesize,
        has_ios_duration=has_ios_duration,
        has_ios_title=has_ios_title if wa_db_path is not None else False,
        has_ios_mediaurl=has_ios_mediaurl if wa_db_path is not None else False,
        has_ios_metadata=has_ios_metadata if wa_db_path is not None else False,
        has_ios_lat=has_ios_lat,
        has_ios_lng=has_ios_lng,
        has_mq_key_id=has_mq_key_id,
        has_mq_msg_type=has_mq_msg_type,
        has_mq_pm_chat=has_mq_pm_chat,
        has_message_view_once_media=has_message_view_once_media,
        has_message_revoked=has_message_revoked,
        has_message_location=has_message_location,
        has_ml_lat=has_ml_lat,
        has_ml_lng=has_ml_lng,
        has_ml_name=has_ml_name,
        has_ml_address=has_ml_address,
        has_ml_url=has_ml_url,
        has_ml_duration=has_ml_duration,
        has_message_text=has_message_text if wa_db_path is not None else False,
        has_mt_title=has_mt_title if wa_db_path is not None else False,
        has_mt_desc=has_mt_desc if wa_db_path is not None else False,
        has_mt_url=has_mt_url if wa_db_path is not None else False,
        has_mt_preview_type=has_mt_preview_type if wa_db_path is not None else False,
        has_chat_archived=has_chat_archived,
        has_cs_archived=has_cs_archived,
        cs_archived_col_name=cs_archived_col_name,
        has_cs_ident=has_cs_ident,
        has_cs_last_msg_date=has_cs_last_msg_date,
        mi_cols=frozenset(_mi_cols),
        mdi_cols=frozenset(_mdi_cols),
        has_ios_mdi=has_ios_mdi,
        has_ios_mdi_thumb=has_ios_mdi_thumb,
        has_ios_mdi_matched=has_ios_mdi_matched,
        has_ios_mdi_title=has_ios_mdi_title,
        has_ios_mdi_summary=has_ios_mdi_summary,
        has_msg_origin=has_msg_origin if wa_db_path is not None else False,
        has_ios_media_origin=has_ios_media_origin if wa_db_path is not None else False,
        has_audio_data=has_audio_data,
        has_chat_unseen=has_chat_unseen,
        has_chat_ephemeral=has_chat_ephemeral,
        has_chat_business_state=has_chat_business_state,
        has_msg_sys_biz_state=has_msg_sys_biz_state,
        has_cs_unread=has_cs_unread,
        has_cs_last_msg_text=has_cs_last_msg_text,
        has_msg_origination_flags=has_msg_origination_flags,
        has_message_forwarded=has_message_forwarded if wa_db_path is not None else False,
        has_mf_forward_score=has_mf_forward_score if wa_db_path is not None else False,
        has_ios_zflags=has_ios_zflags if wa_db_path is not None else False,
        has_chat_group_type=has_chat_group_type,
        has_community_chat=has_community_chat,
        has_msg_sys_group_nodes=has_msg_sys_group_nodes,
        has_msg_sys_comm_link=has_msg_sys_comm_link,
        has_msg_sys_group_parent=has_msg_sys_group_parent,
        has_msg_sys_sibling_link=has_msg_sys_sibling_link,
        has_parent_group_participants=has_parent_group_participants,
    )
