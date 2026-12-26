"""Quoted-reply message hydration across Android and iOS."""

from __future__ import annotations

import sqlite3

from ..protobuf import _extract_ios_quoted_info


def _hydrate_quoted_rows(
    rows: list[dict],
    source_type: str,
    wa_conn: sqlite3.Connection | None,
) -> None:
    """Hydrate quoted message fields on iOS rows from embedded ZMETADATA blobs, and Android rows for quoted thumbnails."""
    if not rows:
        return

    if source_type == "android":
        for row in rows:
            qt = row.get("quoted_text")
            if qt and (
                qt.startswith("📷")
                or qt.startswith("🎥")
                or qt.startswith("Sticker")
                or qt.startswith("📄")
            ):
                row["quoted_has_thumb"] = 1

        need_thumb = [
            r
            for r in rows
            if (r.get("quoted_text") or r.get("quoted_msg_id")) and not r.get("quoted_has_thumb")
        ]
        if need_thumb and wa_conn is not None:
            mids = [r["msg_id"] for r in need_thumb if r.get("msg_id")]
            q_mids = [r["quoted_msg_id"] for r in need_thumb if r.get("quoted_msg_id")]
            has_thumb_mids = set()
            try:
                tables = {
                    r[0]
                    for r in wa_conn.execute(
                        "SELECT name FROM sqlite_master WHERE type='table'"
                    ).fetchall()
                }
                if "message_quoted_media" in tables and mids:
                    ph = ",".join("?" * len(mids))
                    has_thumb_mids.update(
                        r[0]
                        for r in wa_conn.execute(
                            f"SELECT message_row_id FROM message_quoted_media WHERE message_row_id IN ({ph}) AND thumbnail IS NOT NULL",
                            mids,
                        ).fetchall()
                    )
                if "message_quoted_text" in tables and mids:
                    ph = ",".join("?" * len(mids))
                    has_thumb_mids.update(
                        r[0]
                        for r in wa_conn.execute(
                            f"SELECT message_row_id FROM message_quoted_text WHERE message_row_id IN ({ph}) AND thumbnail IS NOT NULL",
                            mids,
                        ).fetchall()
                    )
                if q_mids:
                    ph_q = ",".join("?" * len(q_mids))
                    if "message_thumbnail" in tables:
                        has_thumb_mids.update(
                            r[0]
                            for r in wa_conn.execute(
                                f"SELECT message_row_id FROM message_thumbnail WHERE message_row_id IN ({ph_q}) AND thumbnail IS NOT NULL",
                                q_mids,
                            ).fetchall()
                        )
                    if "message_quoted_media" in tables:
                        has_thumb_mids.update(
                            r[0]
                            for r in wa_conn.execute(
                                f"SELECT message_row_id FROM message_quoted_media WHERE message_row_id IN ({ph_q}) AND thumbnail IS NOT NULL",
                                q_mids,
                            ).fetchall()
                        )
                    if "message_quoted_text" in tables:
                        has_thumb_mids.update(
                            r[0]
                            for r in wa_conn.execute(
                                f"SELECT message_row_id FROM message_quoted_text WHERE message_row_id IN ({ph_q}) AND thumbnail IS NOT NULL",
                                q_mids,
                            ).fetchall()
                        )
                    if "media_hash_thumbnail" in tables and "message_media" in tables:
                        has_thumb_mids.update(
                            r[0]
                            for r in wa_conn.execute(
                                f"""SELECT mm.message_row_id FROM message_media mm
                                   JOIN media_hash_thumbnail mht ON mht.media_hash = mm.file_hash
                                   WHERE mm.message_row_id IN ({ph_q}) AND mht.thumbnail IS NOT NULL""",
                                q_mids,
                            ).fetchall()
                        )
                    if "message" in tables:
                        has_thumb_mids.update(
                            r[0]
                            for r in wa_conn.execute(
                                f"SELECT _id FROM message WHERE _id IN ({ph_q}) AND message_type IN (1, 3, 9, 20, 26, 42, 43)",
                                q_mids,
                            ).fetchall()
                        )
            except sqlite3.OperationalError:
                pass

            for row in need_thumb:
                if (
                    row.get("msg_id") in has_thumb_mids
                    or row.get("quoted_msg_id") in has_thumb_mids
                ):
                    row["quoted_has_thumb"] = 1
        return

    if source_type != "ios":
        return

    extracted_senders = {}
    for row in rows:
        if row.get("quoted_stanza_id"):
            continue
        raw_meta = row.get("_raw_metadata")
        if not raw_meta:
            continue
        q_info = _extract_ios_quoted_info(raw_meta)
        if q_info:
            row["quoted_stanza_id"] = q_info["quoted_stanza_id"]
            if not row.get("quoted_text"):
                row["quoted_text"] = q_info["quoted_text"]
            if q_info.get("quoted_has_thumb"):
                row["quoted_has_thumb"] = 1
            if row.get("media_type") != "link" and row.get("raw_msg_type") != 7:
                row["link_title"] = None
                row["link_url"] = None
                row["link_desc"] = None
                if row.get("media_type") == "text":
                    row["has_thumbnail"] = 0

            sender_jid = q_info.get("quoted_sender")
            if sender_jid and not row.get("quoted_sender"):
                extracted_senders[row["msg_id"]] = sender_jid
            elif not row.get("quoted_sender"):
                if row.get("from_me") == 1:
                    row["quoted_sender"] = "You"
                elif row.get("sender"):
                    row["quoted_sender"] = row["sender"]

    if extracted_senders and wa_conn is not None:
        jids = list(set(extracted_senders.values()))
        ph = ",".join("?" * len(jids))
        contact_map = {}
        try:
            c_rows = wa_conn.execute(
                f"SELECT jid, full_name, phone_number FROM _ios_contacts WHERE jid IN ({ph})",
                jids,
            ).fetchall()
            for cr in c_rows:
                name = cr["full_name"] or cr["phone_number"]
                if name:
                    contact_map[cr["jid"]] = name
        except sqlite3.OperationalError:
            pass

        for row in rows:
            mid = row.get("msg_id")
            if mid in extracted_senders:
                raw_s = extracted_senders[mid]
                row["_quoted_sender_jid"] = raw_s
                if raw_s in contact_map:
                    row["quoted_sender"] = contact_map[raw_s]
                else:
                    phone = raw_s.split("@")[0] if "@" in raw_s else raw_s
                    row["quoted_sender"] = f"+{phone}" if phone.isdigit() else phone
