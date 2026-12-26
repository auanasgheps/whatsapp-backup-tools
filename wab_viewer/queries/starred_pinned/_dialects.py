"""iOS protobuf pin-list parser and chat-session PK resolver."""

from __future__ import annotations

import base64
import io
import sqlite3

from ..calls import _resolve_ios_chat_jids


def _parse_proto_fields(data: bytes) -> list[tuple[int, int, int | bytes]]:
    """Parse raw protobuf wire bytes into a list of (tag, wire_type, value) tuples."""
    stream = io.BytesIO(data)
    fields: list[tuple[int, int, int | bytes]] = []
    while True:
        key = 0
        shift = 0
        while True:
            b = stream.read(1)
            if not b:
                return fields
            byte = b[0]
            key |= (byte & 0x7F) << shift
            if not (byte & 0x80):
                break
            shift += 7
        tag = key >> 3
        wire = key & 7
        if wire == 0:  # varint
            val = 0
            shift = 0
            while True:
                b = stream.read(1)
                if not b:
                    break
                byte = b[0]
                val |= (byte & 0x7F) << shift
                if not (byte & 0x80):
                    break
                shift += 7
            fields.append((tag, wire, val))
        elif wire == 1:  # 64-bit
            val = stream.read(8)
            fields.append((tag, wire, val))
        elif wire == 2:  # length-delimited
            length = 0
            shift = 0
            while True:
                b = stream.read(1)
                if not b:
                    break
                byte = b[0]
                length |= (byte & 0x7F) << shift
                if not (byte & 0x80):
                    break
                shift += 7
            val = stream.read(length)
            fields.append((tag, wire, val))
        elif wire == 5:  # 32-bit
            val = stream.read(4)
            fields.append((tag, wire, val))
        else:
            break
    return fields


def _parse_ios_chat_session_pins(b64_text: str | None) -> list[dict]:
    """Parse ZLASTMESSAGETEXT base64 protobuf from ZWACHATSESSION for active pinned messages.

    In modern WhatsApp iOS (v24+), chat session sync state is stored as a base64-encoded
    protobuf in ZWACHATSESSION.ZLASTMESSAGETEXT.
    Pinned messages are represented by tag 31 and tag 34:
      - tag 1 (string): Pin action stanza ID
      - tag 2 (string): Target message composite key (<chat_jid>_<stanza_id>_<from_me>_<sender_jid>)
      - tag 3 (string): Pinner LID / JID
      - tag 4 (embedded message):
          - tag 1 (varint): Pin duration in seconds (e.g. 86400, 604800, 2592000)
          - tag 2 (varint): Pin status (1 = active pin, 2 = unpinned)
      - tag 5 (varint): Pin timestamp in ms
    """
    if not b64_text or not isinstance(b64_text, str):
        return []
    try:
        data = base64.b64decode(b64_text.strip())
    except Exception:
        return []

    root_fields = _parse_proto_fields(data)
    pin_blobs = [
        val
        for tag, wire, val in root_fields
        if tag in (31, 34) and isinstance(val, (bytes, bytearray))
    ]
    pins: list[dict] = []
    seen_stanzas: set[str] = set()

    for blob in pin_blobs:
        sub_fields = _parse_proto_fields(blob)
        target_key: str | None = None
        duration = 0
        status = 1
        timestamp_ms = 0

        for stag, swire, sval in sub_fields:
            if stag == 2 and isinstance(sval, (bytes, bytearray)):
                target_key = sval.decode("utf-8", errors="ignore")
            elif stag == 4 and isinstance(sval, (bytes, bytearray)):
                meta_fields = _parse_proto_fields(sval)
                for mtag, mwire, mval in meta_fields:
                    if mtag == 1 and mwire == 0:
                        duration = int(mval)
                    elif mtag == 2 and mwire == 0:
                        status = int(mval)
            elif stag == 5 and swire == 0:
                timestamp_ms = int(sval)

        # Status 1 = active pin, Status 2 = unpinned / expired
        if status != 1 or not target_key:
            continue

        parts = target_key.split("_")
        stanza_id = parts[1] if len(parts) >= 2 else target_key

        if not stanza_id or stanza_id in seen_stanzas:
            continue
        seen_stanzas.add(stanza_id)

        pins.append(
            {
                "stanza_id": stanza_id,
                "duration": duration,
                "status": status,
                "pin_ts_sec": timestamp_ms / 1000 if timestamp_ms > 0 else 0,
                "target_key": target_key,
            }
        )
    return pins


def _resolve_ios_chat_session_pks(
    conn: sqlite3.Connection,
    chat_id: str,
) -> set[int]:
    """Resolve a target chat_id (PK, phone, JID, or LID) to ZWACHATSESSION Z_PK values."""
    session_pks: set[int] = set()
    has_cs = bool(
        conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='ZWACHATSESSION'"
        ).fetchone()
    )
    if not has_cs:
        if str(chat_id).isdigit():
            session_pks.add(int(chat_id))
        return session_pks

    cs_cols = {r[1] for r in conn.execute("PRAGMA table_info(ZWACHATSESSION)").fetchall()}
    if str(chat_id).isdigit():
        row = conn.execute(
            "SELECT 1 FROM ZWACHATSESSION WHERE Z_PK = ?",
            (int(chat_id),),
        ).fetchone()
        if row:
            session_pks.add(int(chat_id))

    cand_jids = _resolve_ios_chat_jids(conn, chat_id)
    if cand_jids:
        j_ph = ",".join("?" * len(cand_jids))
        ident_cond = (
            f" OR ZCONTACTIDENTIFIER IN ({j_ph})" if "ZCONTACTIDENTIFIER" in cs_cols else ""
        )
        cs_params = cand_jids * (2 if ident_cond else 1)
        for csr in conn.execute(
            f"SELECT Z_PK FROM ZWACHATSESSION WHERE ZCONTACTJID IN ({j_ph}){ident_cond}",
            cs_params,
        ).fetchall():
            session_pks.add(int(csr[0]))
    return session_pks
