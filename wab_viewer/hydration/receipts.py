"""iOS receipt protobuf and per-device receipt table parsers."""

from __future__ import annotations

import sqlite3


def _parse_ios_receipt_blob(blob: bytes, conn, is_group: bool = False, msg_ts_s: int = 0) -> list:
    """Decode iOS ZRECEIPTINFO into per-recipient delivered/read timestamps.

    Blob layout (validated against real DB + phone screenshots):
      top field 3 = base_ts (unix seconds = send time)
      top field 2 = repeated recipient entry
    Recipient entry:
      field 1  = LID bytes (value[1:] hex, strip a trailing 'f')
      field 5  = read delta in seconds (present => read at base + field5)
      field 10 = repeated delivered event {1: delta_seconds}; delivered = base + min(deltas)
      field 9  = repeated event {1: delta_seconds}; delivered fallback when field 10 absent
                 (compact format: no base_ts, no field 5 => delivered-only, read blank)
      field 4  = unrelated large value; NOT a delivered/read gate => ignored
    """

    def _read_receipt_varint(data, pos):
        result = 0
        shift = 0
        while pos < len(data):
            b = data[pos]
            pos += 1
            result |= (b & 0x7F) << shift
            if not (b & 0x80):
                break
            shift += 7
        return result, pos

    def _event_delta(value):
        """Return sub-field 1 (delta in seconds) of a field-9/field-10 event, or None."""
        pos = 0
        delta = None
        while pos < len(value):
            tag_byte, pos = _read_receipt_varint(value, pos)
            field = tag_byte >> 3
            wire = tag_byte & 0x07
            if wire == 0:
                v, pos = _read_receipt_varint(value, pos)
                if field == 1:
                    delta = v
            elif wire == 2:
                length, pos = _read_receipt_varint(value, pos)
                pos += length
            elif wire == 1:
                pos += 8
            elif wire == 5:
                pos += 4
            else:
                break
        return delta

    def _parse_member_entry(data):
        """Return (lid, delivered_delta, read_delta). Deltas are seconds; None when absent."""
        pos = 0
        lid = ""
        read_delta = None
        delivered_deltas = []
        fallback_deltas = []
        while pos < len(data):
            tag_byte, pos = _read_receipt_varint(data, pos)
            field = tag_byte >> 3
            wire = tag_byte & 0x07
            if wire == 2:
                length, pos = _read_receipt_varint(data, pos)
                value = data[pos : pos + length]
                pos += length
                if field == 1:
                    if len(value) > 1:
                        s = value[1:].hex()
                        lid = s[:-1] if s.endswith("f") else s
                elif field == 10:
                    d = _event_delta(value)
                    if d is not None:
                        delivered_deltas.append(d)
                elif field == 9:
                    d = _event_delta(value)
                    if d is not None:
                        fallback_deltas.append(d)
            elif wire == 0:
                value, pos = _read_receipt_varint(data, pos)
                if field == 5:
                    read_delta = value
            elif wire == 1:
                pos += 8
            elif wire == 5:
                pos += 4
            else:
                break
        if delivered_deltas:
            delivered_delta = min(delivered_deltas)
        elif fallback_deltas:
            delivered_delta = min(fallback_deltas)
        else:
            delivered_delta = None
        return lid, delivered_delta, read_delta

    base_ts = None
    entries = []
    pos = 0
    while pos < len(blob):
        try:
            tag_byte, pos = _read_receipt_varint(blob, pos)
        except Exception:
            break
        field = tag_byte >> 3
        wire = tag_byte & 0x07
        if wire == 2:
            try:
                length, pos = _read_receipt_varint(blob, pos)
            except Exception:
                break
            value = blob[pos : pos + length]
            pos += length
            if field == 2:
                entries.append(value)
        elif wire == 0:
            try:
                value, pos = _read_receipt_varint(blob, pos)
            except Exception:
                break
            if field == 3:
                base_ts = value
        elif wire == 1:
            pos += 8
        elif wire == 5:
            pos += 4
        else:
            break

    anchor = base_ts if base_ts is not None else msg_ts_s
    if anchor is None or not entries:
        return []

    parsed = []
    for entry_bytes in entries:
        try:
            parsed.append(_parse_member_entry(entry_bytes))
        except Exception:
            continue

    if not is_group:
        delivered_deltas = [dd for _, dd, _ in parsed if dd is not None]
        read_deltas = [rd for _, _, rd in parsed if rd is not None]
        if not delivered_deltas and not read_deltas:
            return []
        return [
            {
                "name": "",
                "jid": "",
                "delivered_ts": (anchor + min(delivered_deltas)) * 1000
                if delivered_deltas
                else None,
                "read_ts": (anchor + min(read_deltas)) * 1000 if read_deltas else None,
                "played_ts": None,
            }
        ]

    has_phone_col = False
    try:
        ic_cols = {
            r["name"] if isinstance(r, sqlite3.Row) else r[1]
            for r in conn.execute("PRAGMA table_info(_ios_contacts)").fetchall()
        }
        has_phone_col = "phone_number" in ic_cols
    except Exception:
        pass
    phone_col_expr = ", phone_number" if has_phone_col else ", NULL AS phone_number"

    merged_members: dict[str, dict] = {}
    anon_idx = 0
    for lid, delivered_delta, read_delta in parsed:
        name = lid
        resolved_phone = None
        if lid:
            row = None
            try:
                row = conn.execute(
                    f"SELECT full_name {phone_col_expr} FROM _ios_contacts WHERE jid = ?",
                    (f"{lid}@lid",),
                ).fetchone()
                if not row:
                    row = conn.execute(
                        f"SELECT full_name {phone_col_expr} FROM _ios_contacts WHERE jid = ?",
                        (f"{lid}@s.whatsapp.net",),
                    ).fetchone()
            except Exception:
                row = None
            if row and row[1]:
                resolved_phone = row[1]
            if row and row[0]:
                name = row[0]
            elif row and row[1]:
                c_row = conn.execute(
                    "SELECT display_name FROM arch.contacts WHERE number = ?", (row[1],)
                ).fetchone()
                if c_row and c_row[0]:
                    name = c_row[0]
                else:
                    name = f"+{row[1]}"
            else:
                c_row = conn.execute(
                    "SELECT display_name FROM arch.contacts WHERE number = ?", (lid,)
                ).fetchone()
                if c_row and c_row[0]:
                    name = c_row[0]
                    resolved_phone = lid

        deliv_ts = (anchor + delivered_delta) * 1000 if delivered_delta is not None else None
        read_ts = (anchor + read_delta) * 1000 if read_delta is not None else None

        if resolved_phone:
            key = f"phone:{resolved_phone}"
        elif lid:
            key = f"id:{lid}"
        else:
            key = f"anon:{anon_idx}"
            anon_idx += 1

        if key not in merged_members:
            merged_members[key] = {
                "name": name or lid or "",
                "jid": lid or "",
                "delivered_ts": deliv_ts,
                "read_ts": read_ts,
                "played_ts": None,
            }
        else:
            entry = merged_members[key]
            if name and (not entry["name"] or entry["name"] == entry["jid"]):
                entry["name"] = name
            _merge_receipt_timestamps(entry, deliv_ts, read_ts, None)
    return list(merged_members.values())


def _merge_receipt_timestamps(entry: dict, deliv, read, played) -> None:
    """Merge earliest non-None delivery/read/played timestamps into an existing receipt dict."""
    if deliv is not None:
        entry["delivered_ts"] = (
            min(entry["delivered_ts"], deliv) if entry["delivered_ts"] is not None else deliv
        )
    if read is not None:
        entry["read_ts"] = min(entry["read_ts"], read) if entry["read_ts"] is not None else read
    if played is not None:
        entry["played_ts"] = (
            min(entry["played_ts"], played) if entry["played_ts"] is not None else played
        )


def _ios_read_without_timestamp(msg_status: int, read_ts) -> bool:
    """iOS aggregate ZMESSAGESTATUS 8 = read (in groups WhatsApp only sets it once
    every recipient has read). Recent messages (~mid-2026 onward) keep this flag but
    no longer persist the per-recipient read timestamp. Return True when the message
    is confirmed read yet no timestamp is stored, so the UI can show that state
    instead of a blank."""
    return msg_status == 8 and read_ts is None


def _parse_ios_receipt_device_rows(infra_rows: list, conn, is_group: bool) -> list[dict]:
    """Group per-device receipt rows from infra.receipt_device by canonical user identity."""
    has_phone_col = False
    try:
        ic_cols = {
            r["name"] if isinstance(r, sqlite3.Row) else r[1]
            for r in conn.execute("PRAGMA table_info(_ios_contacts)").fetchall()
        }
        has_phone_col = "phone_number" in ic_cols
    except Exception:
        pass
    phone_col_expr = ", phone_number" if has_phone_col else ", NULL AS phone_number"

    lid_to_canonical: dict[str, str] = {}
    by_user: dict[str, dict] = {}
    for row in infra_rows:
        ujid = row["user_jid"]
        if not ujid:
            continue
        if ":" in ujid and "@" in ujid:
            user_part, domain_part = ujid.split("@", 1)
            clean_ujid = f"{user_part.split(':', 1)[0]}@{domain_part}"
        else:
            clean_ujid = ujid

        canonical_jid = clean_ujid
        if has_phone_col and (clean_ujid.endswith("@lid") or "@" not in clean_ujid):
            if clean_ujid in lid_to_canonical:
                canonical_jid = lid_to_canonical[clean_ujid]
            else:
                lookup_jid = clean_ujid if "@" in clean_ujid else f"{clean_ujid}@lid"
                try:
                    p_row = conn.execute(
                        "SELECT phone_number FROM _ios_contacts WHERE jid = ?",
                        (lookup_jid,),
                    ).fetchone()
                    if p_row and p_row[0]:
                        canonical_jid = f"{p_row[0]}@s.whatsapp.net"
                except Exception:
                    pass
                lid_to_canonical[clean_ujid] = canonical_jid

        deliv = row["delivered_timestamp"]
        read = row["read_timestamp"]
        played = row["played_timestamp"]

        if canonical_jid not in by_user:
            by_user[canonical_jid] = {
                "delivered_ts": deliv,
                "read_ts": read,
                "played_ts": played,
                "alt_jids": [clean_ujid] if clean_ujid != canonical_jid else [],
            }
        else:
            entry = by_user[canonical_jid]
            if clean_ujid != canonical_jid and clean_ujid not in entry["alt_jids"]:
                entry["alt_jids"].append(clean_ujid)
            _merge_receipt_timestamps(entry, deliv, read, played)

    if not is_group:
        delivered_secs = [
            d["delivered_ts"] for d in by_user.values() if d["delivered_ts"] is not None
        ]
        read_secs = [d["read_ts"] for d in by_user.values() if d["read_ts"] is not None]
        played_secs = [d["played_ts"] for d in by_user.values() if d["played_ts"] is not None]
        if not delivered_secs and not read_secs and not played_secs:
            return []
        deliv_ts = min(delivered_secs) * 1000 if delivered_secs else None
        read_ts = min(read_secs) * 1000 if read_secs else None
        played_ts = min(played_secs) * 1000 if played_secs else None
        return [
            {
                "name": "",
                "jid": "",
                "delivered_ts": deliv_ts,
                "read_ts": read_ts,
                "played_ts": played_ts,
                "read_known": read_ts is not None,
            }
        ]

    members = []
    for ujid, data in by_user.items():
        name = None
        for lookup_jid in [ujid, *data["alt_jids"]]:
            c_row = conn.execute(
                f"SELECT full_name {phone_col_expr} FROM _ios_contacts WHERE jid = ?",
                (lookup_jid,),
            ).fetchone()
            if c_row and c_row[0]:
                name = c_row[0]
                break
            if c_row and c_row[1]:
                con_row = conn.execute(
                    "SELECT display_name FROM arch.contacts WHERE number = ?", (c_row[1],)
                ).fetchone()
                name = con_row[0] if (con_row and con_row[0]) else f"+{c_row[1]}"
                break

        if not name:
            prefix = ujid.split("@")[0]
            c_row2 = conn.execute(
                f"SELECT full_name {phone_col_expr} FROM _ios_contacts WHERE jid = ?", (prefix,)
            ).fetchone()
            if c_row2 and c_row2[0]:
                name = c_row2[0]
            elif c_row2 and c_row2[1]:
                con_row = conn.execute(
                    "SELECT display_name FROM arch.contacts WHERE number = ?", (c_row2[1],)
                ).fetchone()
                name = con_row[0] if (con_row and con_row[0]) else f"+{c_row2[1]}"
            else:
                for lookup_jid in [ujid, *data["alt_jids"]]:
                    p_row = conn.execute(
                        "SELECT ZPUSHNAME FROM ZWAPROFILEPUSHNAME WHERE ZJID = ?", (lookup_jid,)
                    ).fetchone()
                    if p_row and p_row[0]:
                        name = p_row[0]
                        break
                if not name:
                    name = prefix

        jid_clean = ujid.split("@")[0]
        deliv_ts = data["delivered_ts"] * 1000 if data["delivered_ts"] is not None else None
        read_ts = data["read_ts"] * 1000 if data["read_ts"] is not None else None
        played_ts = data["played_ts"] * 1000 if data["played_ts"] is not None else None

        members.append(
            {
                "name": name or jid_clean or "",
                "jid": jid_clean,
                "delivered_ts": deliv_ts,
                "read_ts": read_ts,
                "played_ts": played_ts,
                "read_known": read_ts is not None,
            }
        )
    return members
