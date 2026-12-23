"""Unit tests for wab_viewer.queries.starred_pinned across Android, iOS, and preserved DBs."""

from __future__ import annotations

import base64
import sqlite3
import struct
from pathlib import Path

from tests.fixtures.protobuf_factory import encode_varint
from wab_viewer.queries import starred_pinned as sp


def _pb_bytes(field_num: int, payload: bytes) -> bytes:
    return encode_varint((field_num << 3) | 2) + encode_varint(len(payload)) + payload


def _pb_varint(field_num: int, value: int) -> bytes:
    return encode_varint((field_num << 3) | 0) + encode_varint(value)


def _pb_fixed64(field_num: int, value: int) -> bytes:
    return encode_varint((field_num << 3) | 1) + struct.pack("<Q", value)


def _pb_fixed32(field_num: int, value: int) -> bytes:
    return encode_varint((field_num << 3) | 5) + struct.pack("<I", value)


def _make_arch_conn() -> sqlite3.Connection:
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.executescript("""
        CREATE TABLE contacts (number TEXT PRIMARY KEY, display_name TEXT, folder TEXT);
        CREATE TABLE groups (chat_row_id TEXT PRIMARY KEY, subject TEXT, folder TEXT);
        INSERT INTO contacts VALUES ('15550101', 'Alice', 'Alice (+15550101)');
        INSERT INTO groups VALUES ('2', 'Project Group', 'Project Group (2)');
    """)
    return conn


def test_stanza_and_unreadable_token_helpers() -> None:
    assert sp._is_stanza_id("3EB0ABCDEF123456") is True
    assert sp._is_stanza_id("0123456789ABCDEF0123") is True
    assert sp._is_stanza_id("Hello world") is False
    assert sp._is_stanza_id(None) is False

    assert sp._is_unreadable_token("3EB0ABCDEF123456") is True
    assert sp._is_unreadable_token("900001234@lid") is True
    assert sp._is_unreadable_token("QUJDREVGR0hJSktMTU5PUA==") is True
    assert sp._is_unreadable_token("Meet at noon") is False
    assert sp._is_unreadable_token("") is False


def test_parse_proto_fields_wire_types() -> None:
    blob = (
        _pb_varint(1, 42)
        + _pb_fixed64(2, 999)
        + _pb_bytes(3, b"abc")
        + _pb_fixed32(4, 7)
        + bytes([(5 << 3) | 3])  # unknown wire type 3 stops parsing
    )
    fields = sp._parse_proto_fields(blob)
    assert fields == [
        (1, 0, 42),
        (2, 1, struct.pack("<Q", 999)),
        (3, 2, b"abc"),
        (4, 5, struct.pack("<I", 7)),
    ]


def test_parse_ios_chat_session_pins() -> None:
    assert sp._parse_ios_chat_session_pins(None) == []
    assert sp._parse_ios_chat_session_pins("!!!not-base64!!!") == []

    active_pin = _pb_bytes(
        31,
        _pb_bytes(1, b"ACTION1")
        + _pb_bytes(2, b"15550101@s.whatsapp.net_3EB0PIN1111_0_15550101@s.whatsapp.net")
        + _pb_bytes(4, _pb_varint(1, 604800) + _pb_varint(2, 1))
        + _pb_varint(5, 1700000000000),
    )
    dup_pin = _pb_bytes(
        34,
        _pb_bytes(2, b"15550101@s.whatsapp.net_3EB0PIN1111_0_15550101@s.whatsapp.net")
        + _pb_bytes(4, _pb_varint(1, 86400) + _pb_varint(2, 1)),
    )
    unpinned = _pb_bytes(
        34,
        _pb_bytes(2, b"15550101@s.whatsapp.net_3EB0UNPIN22_0_15550101@s.whatsapp.net")
        + _pb_bytes(4, _pb_varint(1, 86400) + _pb_varint(2, 2)),
    )
    b64 = base64.b64encode(active_pin + dup_pin + unpinned).decode("ascii")
    pins = sp._parse_ios_chat_session_pins(b64)
    assert len(pins) == 1
    assert pins[0]["stanza_id"] == "3EB0PIN1111"
    assert pins[0]["duration"] == 604800
    assert pins[0]["pin_ts_sec"] == 1700000000.0


def test_query_android_starred_missing_schema_and_media_types() -> None:
    empty = sqlite3.connect(":memory:")
    empty.row_factory = sqlite3.Row
    assert sp._query_android_starred(empty, None, None, None, {}) == []
    empty.execute("CREATE TABLE message (_id INTEGER PRIMARY KEY)")
    assert sp._query_android_starred(empty, None, None, None, {}) == []
    empty.close()

    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.executescript("""
        CREATE TABLE jid (_id INTEGER PRIMARY KEY, user TEXT, server TEXT, raw_string TEXT);
        CREATE TABLE chat (_id INTEGER PRIMARY KEY, jid_row_id INTEGER, subject TEXT);
        CREATE TABLE message (
            _id INTEGER PRIMARY KEY,
            chat_row_id INTEGER,
            from_me INTEGER,
            sender_jid_row_id INTEGER,
            timestamp INTEGER,
            text_data TEXT,
            message_type INTEGER,
            starred INTEGER
        );
        CREATE TABLE message_media (
            message_row_id INTEGER PRIMARY KEY,
            file_path TEXT,
            mime_type TEXT,
            media_duration INTEGER,
            media_name TEXT
        );
        CREATE TABLE message_location (
            message_row_id INTEGER PRIMARY KEY,
            latitude REAL,
            longitude REAL,
            place_name TEXT,
            place_address TEXT
        );
        CREATE TABLE lid_display_name (lid_row_id INTEGER PRIMARY KEY, display_name TEXT, username TEXT);

        INSERT INTO jid VALUES (1, '15550101', 's.whatsapp.net', '15550101@s.whatsapp.net');
        INSERT INTO jid VALUES (2, '1203630001', 'g.us', '1203630001@g.us');
        INSERT INTO jid VALUES (3, '0', 's.whatsapp.net', '0@s.whatsapp.net');
        INSERT INTO jid VALUES (4, '900001', 'lid', '900001@lid');
        INSERT INTO jid VALUES (5, '15550109', 's.whatsapp.net', '15550109@s.whatsapp.net');

        INSERT INTO lid_display_name VALUES (4, 'LidDisplay', 'liduser');

        INSERT INTO chat VALUES (1, 1, NULL);
        INSERT INTO chat VALUES (2, 2, NULL);
        INSERT INTO chat VALUES (3, 3, NULL);
        INSERT INTO chat VALUES (4, 4, NULL);

        INSERT INTO message VALUES (1, 1, 1, 0, 1700000010000, 'photo cap', 1, 1);
        INSERT INTO message VALUES (2, 2, 0, 4, 1700000009000, 'video cap', 2, 1);
        INSERT INTO message VALUES (3, 2, 0, 3, 1700000008000, '', 3, 1);
        INSERT INTO message VALUES (4, 2, 0, 5, 1700000007000, '', 9, 1);
        INSERT INTO message VALUES (5, 3, 0, 3, 1700000006000, 'https://example.com', 0, 1);
        INSERT INTO message VALUES (6, 4, 0, 4, 1700000005000, '', 5, 1);
        INSERT INTO message VALUES (7, 1, 0, 1, 1700000004000, 'Vote?', 66, 1);

        INSERT INTO message_media VALUES (1, 'Media/a.jpg', 'image/jpeg', 0, '');
        INSERT INTO message_media VALUES (2, 'Media/v.mp4', 'video/mp4', 12, '');
        INSERT INTO message_media VALUES (3, 'Media/s.opus', 'audio/ogg', 5, '');
        INSERT INTO message_media VALUES (4, 'Media/doc.pdf', 'application/pdf', 0, 'Report.pdf');
        INSERT INTO message_location VALUES (6, 45.0, 9.0, 'Cafe', 'Main St');
    """)
    arch_conn = _make_arch_conn()
    results = sp._query_android_starred(conn, None, arch_conn, None, {})
    by_id = {r["id"]: r for r in results}
    assert by_id[1]["media_type"] == "photo"
    assert by_id[1]["sender_name"] == "You"
    assert by_id[2]["media_type"] == "video"
    assert by_id[2]["chat_name"] == "Project Group"
    assert by_id[2]["sender_name"] == "LidDisplay"
    assert by_id[3]["media_type"] == "audio"
    assert by_id[3]["sender_name"] == "WhatsApp"
    assert by_id[4]["media_type"] == "document"
    assert by_id[4]["file_name"] == "Report.pdf"
    assert by_id[4]["sender_name"] == "+15550109"
    assert by_id[5]["media_type"] == "link"
    assert by_id[5]["chat_name"] == "WhatsApp"
    assert by_id[6]["media_type"] == "location"
    assert by_id[6]["chat_name"] == "LidDisplay"
    assert by_id[7]["media_type"] == "poll"

    # Filtered by chat phone
    only_alice = sp._query_android_starred(conn, "15550101", arch_conn, 1, {})
    assert len(only_alice) == 1
    assert only_alice[0]["id"] == 1
    # Unmatched string chat_id returns empty
    assert sp._query_android_starred(conn, "no-such-chat", arch_conn, None, {}) == []

    arch_conn.close()
    conn.close()


def test_query_ios_starred_all_media_types_and_guards() -> None:
    empty = sqlite3.connect(":memory:")
    empty.row_factory = sqlite3.Row
    assert sp._query_ios_starred(empty, None, None, None) == []
    empty.execute("CREATE TABLE ZWAMESSAGE (Z_PK INTEGER PRIMARY KEY)")
    assert sp._query_ios_starred(empty, None, None, None) == []
    empty.close()

    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.executescript("""
        CREATE TABLE ZWACHATSESSION (
            Z_PK INTEGER PRIMARY KEY,
            ZCONTACTJID TEXT,
            ZCONTACTIDENTIFIER TEXT,
            ZPARTNERNAME TEXT,
            ZGROUPINFO INTEGER
        );
        CREATE TABLE ZWAGROUPMEMBER (Z_PK INTEGER PRIMARY KEY, ZMEMBERJID TEXT);
        CREATE TABLE ZWAPROFILEPUSHNAME (ZJID TEXT, ZPUSHNAME TEXT);
        CREATE TABLE ZWAMEDIAITEM (
            Z_PK INTEGER PRIMARY KEY,
            ZTITLE TEXT,
            ZMEDIALOCALPATH TEXT,
            ZMETADATA BLOB,
            ZMOVIEDURATION INTEGER,
            ZLATITUDE REAL,
            ZLONGITUDE REAL,
            ZVCARDNAME TEXT
        );
        CREATE TABLE ZWAMESSAGE (
            Z_PK INTEGER PRIMARY KEY,
            ZCHATSESSION INTEGER,
            ZISFROMME INTEGER,
            ZMESSAGEDATE REAL,
            ZTEXT TEXT,
            ZMESSAGETYPE INTEGER,
            ZPUSHNAME TEXT,
            ZFROMJID TEXT,
            ZGROUPMEMBER INTEGER,
            ZMEDIAITEM INTEGER,
            ZSTARRED INTEGER
        );

        INSERT INTO ZWACHATSESSION VALUES (1, '15550101@s.whatsapp.net', NULL, '', NULL);
        INSERT INTO ZWACHATSESSION VALUES (2, '1203630001@g.us', NULL, 'Team', 1);
        INSERT INTO ZWAGROUPMEMBER VALUES (1, '15550105@s.whatsapp.net');
        INSERT INTO ZWAPROFILEPUSHNAME VALUES ('15550105@s.whatsapp.net', 'Eve Push');

        INSERT INTO ZWAMEDIAITEM VALUES (1, 'Doc Caption', 'Media/guide.pdf', NULL, 0, NULL, NULL, NULL);
        INSERT INTO ZWAMEDIAITEM VALUES (2, 'Park', NULL, NULL, 0, 12.3, 45.6, NULL);
        INSERT INTO ZWAMEDIAITEM VALUES (3, NULL, 'Media/a.jpg', NULL, 0, NULL, NULL, NULL);
        INSERT INTO ZWAMEDIAITEM VALUES (4, NULL, 'Media/v.mp4', NULL, 9, NULL, NULL, NULL);
        INSERT INTO ZWAMEDIAITEM VALUES (5, NULL, 'Media/a.opus', NULL, 4, NULL, NULL, NULL);
        INSERT INTO ZWAMEDIAITEM VALUES (6, NULL, NULL, NULL, 0, NULL, NULL, 'Bob vCard');

        INSERT INTO ZWAMESSAGE VALUES (1, 1, 1, 700000001, 'guide.pdf', 8, NULL, NULL, NULL, 1, 1);
        INSERT INTO ZWAMESSAGE VALUES (2, 2, 0, 700000002, '', 5, NULL, '1203630001@g.us', 1, 2, 1);
        INSERT INTO ZWAMESSAGE VALUES (3, 1, 0, 700000003, '', 16, 'RawPush', '15550109@s.whatsapp.net', NULL, 2, 1);
        INSERT INTO ZWAMESSAGE VALUES (4, 1, 0, 700000004, '', 15, NULL, '900002@lid', NULL, NULL, 1);
        INSERT INTO ZWAMESSAGE VALUES (5, 1, 0, 700000005, '', 4, NULL, '15550101@s.whatsapp.net', NULL, 6, 1);
        INSERT INTO ZWAMESSAGE VALUES (6, 1, 0, 700000006, 'fun gif', 11, NULL, '15550101@s.whatsapp.net', NULL, NULL, 1);
        INSERT INTO ZWAMESSAGE VALUES (7, 1, 0, 700000007, 'Poll Q', 46, NULL, '15550101@s.whatsapp.net', NULL, NULL, 1);
        INSERT INTO ZWAMESSAGE VALUES (8, 1, 0, 700000008, '', 14, NULL, '15550101@s.whatsapp.net', NULL, NULL, 1);
        INSERT INTO ZWAMESSAGE VALUES (9, 1, 0, 700000009, 'https://example.com', 7, NULL, '15550101@s.whatsapp.net', NULL, NULL, 1);
        INSERT INTO ZWAMESSAGE VALUES (10, 1, 0, 700000010, '3EB0ABCDEF123456', 1, NULL, '15550101@s.whatsapp.net', NULL, 3, 1);
        INSERT INTO ZWAMESSAGE VALUES (11, 1, 0, 700000011, '', 2, NULL, '15550101@s.whatsapp.net', NULL, 4, 1);
        INSERT INTO ZWAMESSAGE VALUES (12, 1, 0, 700000012, '', 3, NULL, '15550101@s.whatsapp.net', NULL, 5, 1);
    """)
    arch_conn = _make_arch_conn()
    rows = sp._query_ios_starred(conn, None, arch_conn, None)
    by_id = {r["id"]: r for r in rows}
    assert by_id[1]["media_type"] == "document"
    assert by_id[1]["text"] == "Doc Caption"
    assert by_id[1]["file_name"] == "guide.pdf"
    assert by_id[2]["media_type"] == "location"
    assert by_id[2]["sender_name"] == "Eve Push"
    assert by_id[3]["media_type"] == "live_location"
    assert by_id[3]["sender_name"] == "RawPush"
    assert by_id[4]["media_type"] == "sticker"
    assert by_id[4]["sender_name"] == "Unknown"
    assert by_id[5]["media_type"] == "vcard"
    assert by_id[5]["text"] == "Bob vCard"
    assert by_id[6]["media_type"] == "gif"
    assert by_id[7]["media_type"] == "poll"
    assert by_id[8]["media_type"] == "deleted"
    assert by_id[8]["text"] == "This message was deleted"
    assert by_id[9]["media_type"] == "link"
    assert by_id[10]["media_type"] == "photo"
    assert by_id[10]["text"] == ""  # unreadable stanza token suppressed
    assert by_id[11]["media_type"] == "video"
    assert by_id[12]["media_type"] == "audio"

    assert len(sp._query_ios_starred(conn, "1", arch_conn, 2)) == 2
    arch_conn.close()
    conn.close()


def test_query_preserved_starred_and_pinned() -> None:
    assert sp._query_preserved_starred(None, None, None) == []
    assert sp._query_preserved_pinned(None, "1") == []

    pres = sqlite3.connect(":memory:")
    pres.row_factory = sqlite3.Row
    assert sp._query_preserved_starred(pres, None, None) == []
    assert sp._query_preserved_pinned(pres, "1") == []

    pres.executescript("""
        CREATE TABLE preserved_messages (
            msg_id TEXT,
            chat_id TEXT,
            chat_type TEXT,
            timestamp_ms INTEGER,
            text_body TEXT,
            media_type TEXT,
            from_me INTEGER,
            sender TEXT,
            original_path TEXT,
            media_duration INTEGER,
            latitude REAL,
            longitude REAL,
            location_name TEXT,
            is_starred INTEGER,
            is_pinned INTEGER,
            pin_expiry_ts INTEGER
        );
        INSERT INTO preserved_messages VALUES (
            'M1', '15550101', 'contact', 1700000001000, 'Saved photo', 'image',
            0, 'Alice', 'Media/p.jpg', 0, NULL, NULL, '', 1, 1, 0
        );
        INSERT INTO preserved_messages VALUES (
            'M2', '15550101', 'contact', 1700000002000, '3EB0ABCDEF123456', 'text',
            1, '3EB0ABCDEF123456', NULL, 0, NULL, NULL, '', 1, 1, 0
        );
    """)
    starred = sp._query_preserved_starred(pres, "15550101", 5)
    assert len(starred) == 2
    assert starred[1]["media_type"] == "photo"
    assert starred[0]["sender_name"] == "You"

    pinned = sp._query_preserved_pinned(pres, "15550101")
    assert len(pinned) == 2
    assert pinned[0]["text"] == "Pinned message"  # unreadable stanza suppressed
    assert pinned[1]["media_type"] == "photo"
    pres.close()


def test_query_android_pinned_media_types_and_guards() -> None:
    empty = sqlite3.connect(":memory:")
    empty.row_factory = sqlite3.Row
    assert sp._query_android_pinned(empty, "1", "contact", None, {}) == []
    empty.execute("CREATE TABLE message_add_on (_id INTEGER PRIMARY KEY)")
    assert sp._query_android_pinned(empty, "1", "contact", None, {}) == []
    empty.close()

    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.executescript("""
        CREATE TABLE jid (_id INTEGER PRIMARY KEY, user TEXT, server TEXT, raw_string TEXT);
        CREATE TABLE chat (_id INTEGER PRIMARY KEY, jid_row_id INTEGER, subject TEXT);
        CREATE TABLE message (
            _id INTEGER PRIMARY KEY,
            chat_row_id INTEGER,
            from_me INTEGER,
            sender_jid_row_id INTEGER,
            timestamp INTEGER,
            text_data TEXT,
            message_type INTEGER
        );
        CREATE TABLE message_add_on (
            _id INTEGER PRIMARY KEY,
            parent_message_row_id INTEGER,
            message_add_on_type INTEGER
        );
        CREATE TABLE message_add_on_pin_in_chat (
            message_add_on_row_id INTEGER PRIMARY KEY,
            pin_in_chat_state INTEGER
        );

        INSERT INTO jid VALUES (1, '15550101', 's.whatsapp.net', '15550101@s.whatsapp.net');
        INSERT INTO chat VALUES (1, 1, NULL);

        INSERT INTO message VALUES (1, 1, 0, 1, 1700000001000, 'Pinned note', 0);
        INSERT INTO message VALUES (2, 1, 1, 0, 1700000002000, '', 15);
        INSERT INTO message VALUES (3, 1, 0, 1, 1700000003000, 'https://example.com', 7);

        INSERT INTO message_add_on VALUES (10, 1, 79);
        INSERT INTO message_add_on VALUES (11, 2, 79);
        INSERT INTO message_add_on VALUES (12, 3, 79);
        INSERT INTO message_add_on_pin_in_chat VALUES (10, 1);
        INSERT INTO message_add_on_pin_in_chat VALUES (11, 1);
        INSERT INTO message_add_on_pin_in_chat VALUES (12, 1);
    """)
    arch_conn = _make_arch_conn()
    pins = sp._query_android_pinned(conn, "15550101", "contact", arch_conn, {})
    by_id = {p["id"]: p for p in pins}
    assert by_id[1]["sender_name"] == "Alice"
    assert by_id[1]["text"] == "Pinned note"
    assert by_id[2]["media_type"] == "deleted"
    assert by_id[2]["text"] == "You deleted this message"
    assert by_id[3]["media_type"] == "link"
    arch_conn.close()
    conn.close()


def test_query_ios_pinned_ext_protobuf_and_legacy(tmp_path: Path) -> None:
    empty = sqlite3.connect(":memory:")
    empty.row_factory = sqlite3.Row
    assert sp._query_ios_pinned(empty, None, "1", None) == []
    empty.close()

    pin_blob = _pb_bytes(
        31,
        _pb_bytes(2, b"15550101@s.whatsapp.net_3EB0PROTO11_0_15550101@s.whatsapp.net")
        + _pb_bytes(4, _pb_varint(1, 86400) + _pb_varint(2, 1)),
    )
    b64_pin = base64.b64encode(pin_blob).decode("ascii")

    ext_db = tmp_path / "ExtChatDatabase.sqlite"
    ec = sqlite3.connect(str(ext_db))
    ec.executescript("""
        CREATE TABLE thread_id (key_id TEXT PRIMARY KEY, deleted INTEGER);
        CREATE TABLE thread_messages (thread_key_id TEXT, key_id TEXT, chat_jid TEXT);
        INSERT INTO thread_id VALUES ('T1', 0);
        INSERT INTO thread_messages VALUES ('T1', '3EB0EXTPIN22', '15550101@s.whatsapp.net');
    """)
    ec.commit()
    ec.close()

    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.executescript("""
        CREATE TABLE ZWACHATSESSION (
            Z_PK INTEGER PRIMARY KEY,
            ZCONTACTJID TEXT,
            ZLASTMESSAGETEXT TEXT
        );
        CREATE TABLE ZWAMEDIAITEM (
            Z_PK INTEGER PRIMARY KEY,
            ZTITLE TEXT,
            ZMEDIALOCALPATH TEXT,
            ZMOVIEDURATION INTEGER,
            ZLATITUDE REAL,
            ZLONGITUDE REAL,
            ZVCARDNAME TEXT
        );
        CREATE TABLE ZWAMESSAGE (
            Z_PK INTEGER PRIMARY KEY,
            ZCHATSESSION INTEGER,
            ZISFROMME INTEGER,
            ZMESSAGEDATE REAL,
            ZTEXT TEXT,
            ZMESSAGETYPE INTEGER,
            ZPUSHNAME TEXT,
            ZFROMJID TEXT,
            ZPARENTMESSAGE INTEGER,
            ZSTANZAID TEXT,
            ZMEDIAITEM INTEGER
        );
    """)
    conn.execute(
        "INSERT INTO ZWACHATSESSION VALUES (1, '15550101@s.whatsapp.net', ?)",
        (b64_pin,),
    )
    conn.execute(
        "INSERT INTO ZWAMESSAGE VALUES (10, 1, 0, 700000010, 'Proto pinned', 0, 'Alice', '15550101@s.whatsapp.net', NULL, '3EB0PROTO11', NULL)"
    )
    conn.execute(
        "INSERT INTO ZWAMESSAGE VALUES (11, 1, 1, 700000020, 'Ext pinned', 0, NULL, NULL, NULL, '3EB0EXTPIN22', NULL)"
    )
    conn.commit()

    arch_conn = _make_arch_conn()
    pins = sp._query_ios_pinned(conn, ext_db, "1", arch_conn)
    assert [p["id"] for p in pins] == [11, 10]
    assert pins[0]["sender_name"] == "You"
    assert pins[1]["sender_name"] == "Alice"

    # Legacy type 66 pin resolution path (no ZLASTMESSAGETEXT pin)
    conn.execute("UPDATE ZWACHATSESSION SET ZLASTMESSAGETEXT = NULL WHERE Z_PK = 1")
    conn.execute(
        "INSERT INTO ZWAMESSAGE VALUES (20, 1, 0, 700000030, '3EB0PROTO11', 66, NULL, NULL, 10, 'PINANN1', NULL)"
    )
    conn.execute(
        "INSERT INTO ZWAMESSAGE VALUES (21, 1, 0, 700000031, '', 66, NULL, NULL, NULL, 'ALBUM1', 1)"
    )
    conn.execute(
        "INSERT INTO ZWAMESSAGE VALUES (22, 1, 0, 700000032, '3EB0MISSING99', 66, NULL, NULL, NULL, 'PINANN2', NULL)"
    )
    conn.commit()
    legacy_pins = sp._query_ios_pinned(conn, None, "1", arch_conn)
    assert any(p["id"] == 10 for p in legacy_pins)
    assert all(p["id"] != 21 for p in legacy_pins)  # album ignored
    purged = [p for p in legacy_pins if p["id"] == 22]
    assert purged and purged[0]["text"] == "Pinned message"

    arch_conn.close()
    conn.close()


def test_count_chat_starred_android_ios_and_preserved() -> None:
    wa_and = sqlite3.connect(":memory:")
    wa_and.executescript("""
        CREATE TABLE message (_id INTEGER PRIMARY KEY, chat_row_id INTEGER, starred INTEGER);
        INSERT INTO message VALUES (1, 1, 1), (2, 1, 0), (3, 2, 1);
    """)
    wa_ios = sqlite3.connect(":memory:")
    wa_ios.executescript("""
        CREATE TABLE ZWACHATSESSION (Z_PK INTEGER PRIMARY KEY, ZCONTACTJID TEXT);
        CREATE TABLE ZWAMESSAGE (Z_PK INTEGER PRIMARY KEY, ZCHATSESSION INTEGER, ZSTARRED INTEGER);
        INSERT INTO ZWACHATSESSION VALUES (1, '15550101@s.whatsapp.net');
        INSERT INTO ZWAMESSAGE VALUES (1, 1, 1), (2, 1, 1);
    """)
    pres = sqlite3.connect(":memory:")
    pres.executescript("""
        CREATE TABLE preserved_messages (chat_id TEXT, is_starred INTEGER);
        INSERT INTO preserved_messages VALUES ('1', 1), ('2', 1);
    """)

    assert sp._count_chat_starred(wa_and, pres, "android", "1", {}) == 2
    assert sp._count_chat_starred(wa_ios, pres, "ios", "1", {}) == 3

    # Android count with chat + jid tables
    wa_and_jid = sqlite3.connect(":memory:")
    wa_and_jid.executescript("""
        CREATE TABLE jid (_id INTEGER PRIMARY KEY, user TEXT, server TEXT, raw_string TEXT);
        CREATE TABLE chat (_id INTEGER PRIMARY KEY, jid_row_id INTEGER, subject TEXT);
        CREATE TABLE message (_id INTEGER PRIMARY KEY, chat_row_id INTEGER, starred INTEGER);
        INSERT INTO jid VALUES (1, '15550101', 's.whatsapp.net', '15550101@s.whatsapp.net');
        INSERT INTO chat VALUES (10, 1, NULL);
        INSERT INTO message VALUES (1, 10, 1), (2, 10, 1);
    """)
    assert sp._count_chat_starred(wa_and_jid, None, "android", "15550101", {}) == 2
    assert sp._count_chat_starred(wa_and_jid, None, "android", "99", {}) == 0

    wa_and_jid.close()
    wa_and.close()
    wa_ios.close()
    pres.close()


def test_android_and_ios_pinned_all_media_classifications() -> None:
    # Android pinned across photo, video, audio, doc, gif, sticker, vcard, loc, live_loc, poll
    a_conn = sqlite3.connect(":memory:")
    a_conn.row_factory = sqlite3.Row
    a_conn.executescript("""
        CREATE TABLE jid (_id INTEGER PRIMARY KEY, user TEXT, server TEXT, raw_string TEXT);
        CREATE TABLE chat (_id INTEGER PRIMARY KEY, jid_row_id INTEGER, subject TEXT);
        CREATE TABLE message (
            _id INTEGER PRIMARY KEY, chat_row_id INTEGER, from_me INTEGER,
            sender_jid_row_id INTEGER, timestamp INTEGER, text_data TEXT, message_type INTEGER
        );
        CREATE TABLE message_add_on (_id INTEGER PRIMARY KEY, parent_message_row_id INTEGER, message_add_on_type INTEGER);
        CREATE TABLE message_add_on_pin_in_chat (message_add_on_row_id INTEGER PRIMARY KEY, pin_in_chat_state INTEGER);
        CREATE TABLE message_media (message_row_id INTEGER PRIMARY KEY, file_path TEXT, media_duration INTEGER, media_name TEXT);
        INSERT INTO jid VALUES (1, '1203630001', 'g.us', '1203630001@g.us');
        INSERT INTO jid VALUES (2, '15550101', 's.whatsapp.net', '15550101@s.whatsapp.net');
        INSERT INTO chat VALUES (1, 1, 'Grp');
    """)
    expected = [
        (1, 1, "photo"),
        (2, 2, "video"),
        (3, 3, "audio"),
        (4, 9, "document"),
        (5, 13, "gif"),
        (6, 20, "sticker"),
        (7, 4, "vcard"),
        (8, 5, "location"),
        (9, 16, "live_location"),
        (10, 66, "poll"),
    ]
    arch_conn = _make_arch_conn()
    for mid, mtype, exp_mt in expected:
        a_conn.execute("DELETE FROM message_add_on_pin_in_chat")
        a_conn.execute("DELETE FROM message_add_on")
        a_conn.execute("DELETE FROM message")
        a_conn.execute(
            "INSERT INTO message VALUES (?, 1, 0, 2, 1700000001000, 't', ?)",
            (mid, mtype),
        )
        a_conn.execute("INSERT INTO message_add_on VALUES (100, ?, 79)", (mid,))
        a_conn.execute("INSERT INTO message_add_on_pin_in_chat VALUES (100, 1)")
        a_conn.commit()
        pins = sp._query_android_pinned(a_conn, "1", "group", arch_conn, {})
        assert len(pins) == 1
        assert pins[0]["media_type"] == exp_mt
        assert pins[0]["sender_name"] == "Alice"
    a_conn.close()

    # iOS pinned across all media types via legacy type 66 parent resolution
    i_conn = sqlite3.connect(":memory:")
    i_conn.row_factory = sqlite3.Row
    i_conn.executescript("""
        CREATE TABLE ZWACHATSESSION (Z_PK INTEGER PRIMARY KEY, ZCONTACTJID TEXT, ZLASTMESSAGETEXT TEXT);
        CREATE TABLE ZWAMEDIAITEM (Z_PK INTEGER PRIMARY KEY, ZTITLE TEXT, ZMEDIALOCALPATH TEXT, ZMOVIEDURATION INTEGER, ZLATITUDE REAL, ZLONGITUDE REAL, ZVCARDNAME TEXT);
        CREATE TABLE ZWAMESSAGE (
            Z_PK INTEGER PRIMARY KEY, ZCHATSESSION INTEGER, ZISFROMME INTEGER, ZMESSAGEDATE REAL,
            ZTEXT TEXT, ZMESSAGETYPE INTEGER, ZPUSHNAME TEXT, ZFROMJID TEXT,
            ZPARENTMESSAGE INTEGER, ZSTANZAID TEXT, ZMEDIAITEM INTEGER
        );
        INSERT INTO ZWACHATSESSION VALUES (1, '15550101@s.whatsapp.net', NULL);
        INSERT INTO ZWAMEDIAITEM VALUES (1, 'Title', 'Media/file.bin', 3, 1.0, 2.0, 'Card');
    """)
    ios_expected = [
        (1, "photo"),
        (2, "video"),
        (3, "audio"),
        (8, "document"),
        (5, "location"),
        (16, "live_location"),
        (15, "sticker"),
        (4, "vcard"),
        (11, "gif"),
        (46, "poll"),
        (14, "deleted"),
        (7, "link"),
    ]
    for mtype, exp_mt in ios_expected:
        i_conn.execute("DELETE FROM ZWAMESSAGE")
        i_conn.execute(
            "INSERT INTO ZWAMESSAGE VALUES (10, 1, 0, 700000001, 'body', ?, 'Alice', '15550101@s.whatsapp.net', NULL, '3EB0P1', 1)",
            (mtype,),
        )
        i_conn.execute(
            "INSERT INTO ZWAMESSAGE VALUES (20, 1, 0, 700000002, '3EB0P1', 66, NULL, NULL, 10, '3EB0PIN', NULL)"
        )
        i_conn.commit()
        pins = sp._query_ios_pinned(i_conn, None, "1", arch_conn)
        assert len(pins) == 1
        assert pins[0]["media_type"] == exp_mt
    i_conn.close()
    arch_conn.close()
