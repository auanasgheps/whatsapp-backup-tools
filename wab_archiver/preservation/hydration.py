"""Link preview and @mention hydration helpers for Android and iOS message preservation."""

from __future__ import annotations

import base64
import contextlib
import json
import re
import sqlite3
from pathlib import Path

from shared.db import extract_ios_link_description

from ._common import _is_masked_lid_display
from .ios_protobuf import _read_protobuf_varint


def hydrate_android_link_previews(
    conn: sqlite3.Connection,
    extracted_rows: list[dict],
    table_prefix: str,
    has_message_text: bool,
    has_message_thumbnail: bool,
) -> None:
    """Hydrate rich link preview metadata and thumbnail bytes into service_metadata for Android messages."""
    if not extracted_rows or (not has_message_text and not has_message_thumbnail):
        return

    candidate_rows = [r for r in extracted_rows if r.get("media_type") in ("link", "text")]
    if not candidate_rows:
        return

    m_ids = [r["msg_id"] for r in candidate_rows]
    chunk_size = 500
    lp_map: dict[int, dict] = {}

    if has_message_text:
        for i in range(0, len(m_ids), chunk_size):
            chunk = m_ids[i : i + chunk_size]
            ph = ",".join("?" * len(chunk))
            sql = f"""
                SELECT message_row_id, page_title, description, url, preview_type
                FROM {table_prefix}message_text
                WHERE message_row_id IN ({ph})
            """
            for mtr in conn.execute(sql, chunk).fetchall():
                lp_map[mtr[0]] = {
                    "title": mtr[1],
                    "desc": mtr[2],
                    "url": mtr[3],
                    "preview_type": mtr[4] or 0,
                }

    if has_message_thumbnail:
        for i in range(0, len(m_ids), chunk_size):
            chunk = m_ids[i : i + chunk_size]
            ph = ",".join("?" * len(chunk))
            sql = f"""
                SELECT message_row_id, thumbnail
                FROM {table_prefix}message_thumbnail
                WHERE message_row_id IN ({ph}) AND thumbnail IS NOT NULL
            """
            for tr in conn.execute(sql, chunk).fetchall():
                thumb_bytes = tr[1]
                if thumb_bytes:
                    tb_b64 = base64.b64encode(thumb_bytes).decode("ascii")
                    if tr[0] not in lp_map:
                        lp_map[tr[0]] = {
                            "title": None,
                            "desc": None,
                            "url": None,
                            "preview_type": 0,
                        }
                    lp_map[tr[0]]["thumbnail_b64"] = tb_b64

    for r in candidate_rows:
        mid = r.get("msg_id")
        if mid in lp_map:
            lp_data = lp_map[mid]
            if not lp_data.get("url") and r.get("text_body"):
                m_url = re.search(r"(?:https?://|www\.)[^\s<>\"']+", r["text_body"])
                if m_url:
                    cand_url = m_url.group(0).rstrip(".,;:!?)'\"")
                    if cand_url.startswith("www."):
                        cand_url = "https://" + cand_url
                    lp_data["url"] = cand_url

            existing_meta = {}
            if r.get("service_metadata"):
                try:
                    existing_meta = json.loads(r["service_metadata"])
                except Exception:
                    pass
            existing_meta["link_preview"] = lp_data
            r["service_metadata"] = json.dumps(
                existing_meta, ensure_ascii=False, separators=(",", ":")
            )


def _resolve_ios_thumbnail_bytes(
    thumb_path: str | None,
    metadata_blob: bytes | None,
    archive_root: Path,
    old_db_dir: Path,
    conn: sqlite3.Connection,
    has_arch_copies: bool,
) -> bytes | None:
    """Resolve iOS thumbnail bytes from on-disk files or embedded protobuf metadata."""
    if thumb_path:
        clean_path = thumb_path.replace("\\", "/").lstrip("/")
        clean_name = Path(clean_path).name
        cand_paths: list[Path] = [
            (archive_root / "Whatsapp Databases" / ".thumbnails" / clean_name).resolve(),
            (archive_root / clean_path).resolve(),
            (archive_root / "Message" / clean_path).resolve(),
            (
                archive_root / "AppDomainGroup-group.net.whatsapp.WhatsApp.shared" / clean_path
            ).resolve(),
            (
                archive_root / "AppDomainGroup-group.net.whatsapp.WhatsAppSMB.shared" / clean_path
            ).resolve(),
            (old_db_dir / ".thumbnails" / clean_name).resolve(),
            (old_db_dir / clean_path).resolve(),
            (old_db_dir / "Message" / clean_path).resolve(),
        ]

        for cand in cand_paths:
            if cand.is_file():
                try:
                    data = cand.read_bytes()
                    if data:
                        return data
                except OSError:
                    pass

        if has_arch_copies:
            with contextlib.suppress(sqlite3.OperationalError):
                ac_row = conn.execute(
                    "SELECT archive_path FROM arch.archive_copies WHERE original_path IN (?, ?, ?, ?)",
                    (
                        clean_path,
                        "Message/" + clean_path,
                        "Media/" + clean_path,
                        clean_name,
                    ),
                ).fetchone()
                if ac_row and ac_row[0]:
                    cand_ac = (archive_root / ac_row[0]).resolve()
                    if cand_ac.is_file():
                        try:
                            data = cand_ac.read_bytes()
                            if data:
                                return data
                        except OSError:
                            pass

    if metadata_blob and isinstance(metadata_blob, (bytes, bytearray)):
        jpeg_idx = metadata_blob.find(b"\xff\xd8\xff")
        if jpeg_idx != -1:
            eoi_idx = metadata_blob.find(b"\xff\xd9", jpeg_idx)
            if eoi_idx != -1:
                return bytes(metadata_blob[jpeg_idx : eoi_idx + 2])

    return None


def hydrate_ios_link_previews(
    conn: sqlite3.Connection,
    extracted_rows: list[dict],
    old_tables: set[str],
    mi_cols: set[str],
    has_arch_copies: bool,
    archive_root: Path,
    old_db_dir: Path,
) -> None:
    """Hydrate rich link preview metadata and thumbnail bytes into service_metadata for iOS messages."""
    if not extracted_rows or "ZWAMEDIAITEM" not in old_tables:
        return

    candidate_rows = [
        r for r in extracted_rows if r.get("media_type") == "link" or r.get("raw_msg_type") == 7
    ]
    if not candidate_rows:
        return

    has_mdi = "ZWAMESSAGEDATAITEM" in old_tables
    mdi_cols = (
        {r[1] for r in conn.execute("PRAGMA old_db.table_info(ZWAMESSAGEDATAITEM)").fetchall()}
        if has_mdi
        else set()
    )

    lp_title_col = "mi.ZTITLE" if "ZTITLE" in mi_cols else "NULL"
    lp_url_col = "mi.ZMEDIAURL" if "ZMEDIAURL" in mi_cols else "NULL"
    lp_meta_col = "mi.ZMETADATA" if "ZMETADATA" in mi_cols else "NULL"
    lp_xmpp_thumb = "mi.ZXMPPTHUMBPATH" if "ZXMPPTHUMBPATH" in mi_cols else "NULL"
    lp_local_thumb = "mi.ZTHUMBNAILLOCALPATH" if "ZTHUMBNAILLOCALPATH" in mi_cols else "NULL"

    has_mdi_thumb = "ZTHUMBNAILPATH" in mdi_cols
    has_mdi_summary = "ZSUMMARY" in mdi_cols
    has_mdi_title = "ZTITLE" in mdi_cols
    has_mdi_matched = "ZMATCHEDTEXT" in mdi_cols

    mdi_thumb_col = "mdi.ZTHUMBNAILPATH" if has_mdi_thumb else "NULL"
    mdi_summary_col = "mdi.ZSUMMARY" if has_mdi_summary else "NULL"
    mdi_title_col = "mdi.ZTITLE" if has_mdi_title else "NULL"
    mdi_matched_col = "mdi.ZMATCHEDTEXT" if has_mdi_matched else "NULL"

    mdi_join = (
        "LEFT JOIN old_db.ZWAMESSAGEDATAITEM mdi ON mdi.ZMESSAGE = m.Z_PK AND mdi.ZINDEX = 0"
        if has_mdi
        else ""
    )

    pks = [r["msg_id"] for r in candidate_rows]
    chunk_size = 500
    lp_map: dict[int, dict] = {}

    for i in range(0, len(pks), chunk_size):
        chunk = pks[i : i + chunk_size]
        ph = ",".join("?" * len(chunk))
        sql = f"""
            SELECT m.Z_PK,
                   {lp_title_col},
                   {lp_url_col},
                   {lp_meta_col},
                   {lp_xmpp_thumb},
                   {lp_local_thumb},
                   {mdi_thumb_col},
                   {mdi_summary_col},
                   {mdi_title_col},
                   {mdi_matched_col}
            FROM old_db.ZWAMESSAGE m
            JOIN old_db.ZWAMEDIAITEM mi ON mi.Z_PK = m.ZMEDIAITEM
            {mdi_join}
            WHERE m.Z_PK IN ({ph})
        """
        for lpr in conn.execute(sql, chunk).fetchall():
            mid = lpr[0]
            mi_title = lpr[1]
            mi_url = lpr[2]
            mi_meta = lpr[3]
            mi_xmpp_thumb = lpr[4]
            mi_local_thumb = lpr[5]
            mdi_thumb = lpr[6]
            mdi_summary = lpr[7]
            mdi_title = lpr[8]
            mdi_matched = lpr[9]

            resolved_title = mdi_title or mi_title or None
            resolved_desc = extract_ios_link_description(mi_meta) or mdi_summary or None
            resolved_url = mi_url or mdi_matched or None
            thumb_path = mi_xmpp_thumb or mi_local_thumb or mdi_thumb or None

            thumb_bytes = _resolve_ios_thumbnail_bytes(
                thumb_path,
                mi_meta,
                archive_root,
                old_db_dir,
                conn,
                has_arch_copies,
            )

            tb_b64 = base64.b64encode(thumb_bytes).decode("ascii") if thumb_bytes else None

            lp_map[mid] = {
                "title": resolved_title,
                "desc": resolved_desc,
                "url": resolved_url,
                "preview_type": 0,
            }
            if tb_b64:
                lp_map[mid]["thumbnail_b64"] = tb_b64

    for r in candidate_rows:
        mid = r.get("msg_id")
        if mid in lp_map:
            lp_data = lp_map[mid]
            if not lp_data.get("url") and r.get("text_body"):
                m_url = re.search(r"(?:https?://|www\.)[^\s<>\"']+", r["text_body"])
                if m_url:
                    cand_url = m_url.group(0).rstrip(".,;:!?)'\"")
                    if cand_url.startswith("www."):
                        cand_url = "https://" + cand_url
                    lp_data["url"] = cand_url

            existing_meta = {}
            if r.get("service_metadata"):
                try:
                    existing_meta = json.loads(r["service_metadata"])
                except Exception:
                    pass
            existing_meta["link_preview"] = lp_data
            r["service_metadata"] = json.dumps(
                existing_meta, ensure_ascii=False, separators=(",", ":")
            )


def hydrate_android_mentions_for_preservation(
    conn: sqlite3.Connection,
    extracted_rows: list[dict],
    db_prefix: str,
    contacts_map: dict[str, str],
) -> None:
    """Populate serialized mentions JSON on Android extracted rows before source deletion."""
    if not extracted_rows:
        return
    schema_name = db_prefix.rstrip(".") or "main"
    tables = {
        r[0]
        for r in conn.execute(
            f"SELECT name FROM {schema_name}.sqlite_master WHERE type='table'"
        ).fetchall()
    }
    if "jid" not in tables:
        return
    mention_tables = [t for t in ("message_mentions", "message_quoted_mentions") if t in tables]
    if not mention_tables:
        return

    has_jid_map = "jid_map" in tables
    has_ldn = "lid_display_name" in tables
    jid_cols = {r[1] for r in conn.execute(f"PRAGMA {schema_name}.table_info(jid)").fetchall()}
    has_server = "server" in jid_cols
    has_raw = "raw_string" in jid_cols

    jm_join = (
        f"LEFT JOIN {db_prefix}jid_map jm ON jm.lid_row_id = j._id "
        f"LEFT JOIN {db_prefix}jid j2 ON j2._id = jm.jid_row_id "
        if has_jid_map
        else ""
    )
    ldn_join = (
        f"LEFT JOIN {db_prefix}lid_display_name ldn ON ldn.lid_row_id = j._id " if has_ldn else ""
    )
    j_srv = "j.server" if has_server else "''"
    j_raw = "j.raw_string" if has_raw else "''"
    j2_usr = "j2.user" if has_jid_map else "NULL"
    j2_raw = ("j2.raw_string" if has_raw else "''") if has_jid_map else "''"
    ldn_col = "ldn.display_name" if has_ldn else "NULL"

    m_ids = [int(r["msg_id"]) for r in extracted_rows if r.get("msg_id")]
    if not m_ids:
        return

    per_msg: dict[int, dict[str, dict]] = {}
    for tbl in mention_tables:
        for i in range(0, len(m_ids), 400):
            chunk = m_ids[i : i + 400]
            ph = ",".join("?" * len(chunk))
            sql = f"""
                SELECT mm.message_row_id, j.user, {j_srv}, {j_raw}, {j2_usr}, {j2_raw}, {ldn_col}
                FROM {db_prefix}{tbl} mm
                JOIN {db_prefix}jid j ON j._id = mm.jid_row_id
                {jm_join}
                {ldn_join}
                WHERE mm.message_row_id IN ({ph})
            """
            with contextlib.suppress(sqlite3.OperationalError):
                for row in conn.execute(sql, chunk).fetchall():
                    mid = int(row[0])
                    cu = (row[1] or "").split(":")[0]
                    if not cu:
                        continue
                    c2 = (row[4] or "").split(":")[0]
                    is_self = (
                        (row[3] == "lid_me") or (cu == "me") or (row[5] == "lid_me") or (c2 == "me")
                    )
                    is_lid = (row[2] == "lid") or (row[3] or "").endswith("@lid")
                    c_name = contacts_map.get(c2 or cu) or contacts_map.get(cu)
                    if is_self:
                        name = "You"
                    elif c_name:
                        name = c_name
                    elif row[6] and not _is_masked_lid_display(row[6]):
                        name = str(row[6]).strip()
                    elif c2:
                        name = f"+{c2}"
                    elif not is_lid and cu.isdigit():
                        name = f"+{cu}"
                    else:
                        name = f"{cu} (Unknown)"
                    per_msg.setdefault(mid, {})[cu] = {
                        "name": name,
                        "chat_id": None,
                        "chat_type": None,
                        "is_self": is_self,
                    }

    for r in extracted_rows:
        mid = int(r["msg_id"]) if r.get("msg_id") else 0
        if mid in per_msg:
            r["mentions"] = json.dumps(per_msg[mid], ensure_ascii=False, separators=(",", ":"))


def _extract_zmetadata_mentions(raw_meta: bytes | None) -> list[str]:
    """Extract Tag 8 root / Tag 15 (mentionedJid) strings from an iOS ZWAMEDIAITEM.ZMETADATA blob."""
    if not raw_meta or not isinstance(raw_meta, (bytes, bytearray)):
        return []
    data = bytes(raw_meta)
    jids: list[str] = []
    offset = 0
    n = len(data)
    while offset < n:
        try:
            tag, offset = _read_protobuf_varint(data, offset)
        except ValueError:
            break
        field_num = tag >> 3
        wire_type = tag & 0x07
        if wire_type == 0:
            try:
                _, offset = _read_protobuf_varint(data, offset)
            except ValueError:
                break
        elif wire_type == 2:
            try:
                length, offset = _read_protobuf_varint(data, offset)
            except ValueError:
                break
            if length < 0 or offset + length > n:
                break
            val = data[offset : offset + length]
            offset += length
            if field_num in (8, 15) and val:
                j = val.decode("utf-8", errors="replace").strip()
                if j and "@" in j:
                    jids.append(j)
        elif wire_type == 1:
            offset += 8
        elif wire_type == 5:
            offset += 4
        else:
            break
    return list(dict.fromkeys(jids))


def hydrate_ios_mentions_for_preservation(
    conn: sqlite3.Connection,
    extracted_rows: list[dict],
    old_tables: set[str],
    mi_cols: set[str],
    contacts_map: dict[str, str],
) -> None:
    """Populate serialized mentions JSON on iOS extracted rows before source deletion."""
    if not extracted_rows or "ZWAMEDIAITEM" not in old_tables or "ZMETADATA" not in mi_cols:
        return
    m_ids = [int(r["msg_id"]) for r in extracted_rows if r.get("msg_id")]
    if not m_ids:
        return

    pp_map: dict[str, str] = {}
    if "ZWAPROFILEPUSHNAME" in old_tables:
        with contextlib.suppress(sqlite3.OperationalError):
            for zjid, zpname in conn.execute(
                "SELECT ZJID, ZPUSHNAME FROM old_db.ZWAPROFILEPUSHNAME WHERE ZPUSHNAME IS NOT NULL AND ZPUSHNAME != ''"
            ).fetchall():
                pp_map[str(zjid)] = str(zpname)

    cs_map: dict[str, str] = {}
    if "ZWACHATSESSION" in old_tables:
        with contextlib.suppress(sqlite3.OperationalError):
            for zjid, zpname in conn.execute(
                "SELECT ZCONTACTJID, ZPARTNERNAME FROM old_db.ZWACHATSESSION WHERE ZCONTACTJID IS NOT NULL AND ZPARTNERNAME IS NOT NULL AND ZPARTNERNAME != ''"
            ).fetchall():
                cs_map[str(zjid)] = str(zpname)

    meta_by_mid: dict[int, list[str]] = {}
    for i in range(0, len(m_ids), 400):
        chunk = m_ids[i : i + 400]
        ph = ",".join("?" * len(chunk))
        with contextlib.suppress(sqlite3.OperationalError):
            for mid, raw_meta in conn.execute(
                f"""
                SELECT m.Z_PK, mi.ZMETADATA
                FROM old_db.ZWAMESSAGE m
                JOIN old_db.ZWAMEDIAITEM mi ON mi.Z_PK = m.ZMEDIAITEM
                WHERE m.Z_PK IN ({ph}) AND mi.ZMETADATA IS NOT NULL
                """,
                chunk,
            ).fetchall():
                jids = _extract_zmetadata_mentions(raw_meta)
                if jids:
                    meta_by_mid[int(mid)] = jids

    for r in extracted_rows:
        mid = int(r["msg_id"]) if r.get("msg_id") else 0
        jids = meta_by_mid.get(mid)
        if not jids:
            continue
        m_dict: dict[str, dict] = {}
        for jid_str in jids:
            user_part, _, server = jid_str.partition("@")
            cu = user_part.split(":")[0]
            if not cu:
                continue
            canon = f"{cu}@{server}" if server else cu
            is_lid = server == "lid"
            c_name = contacts_map.get(cu) if not is_lid else None
            push = pp_map.get(canon) or cs_map.get(canon)
            if c_name:
                name = c_name
            elif push:
                name = push
            elif not is_lid and cu.isdigit():
                name = f"+{cu}"
            else:
                name = f"{cu} (Unknown)"
            m_dict[cu] = {
                "name": name,
                "chat_id": None,
                "chat_type": None,
                "is_self": False,
            }
        if m_dict:
            r["mentions"] = json.dumps(m_dict, ensure_ascii=False, separators=(",", ":"))
