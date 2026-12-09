"""Tests for preservation engine v4 additions (forwarded, broadcast, album, quoted thumb, view-once state, chat metadata)."""

from __future__ import annotations

import base64
import logging
import sqlite3
from pathlib import Path

from wab_archiver import archive_db, preservation
from wab_viewer import main as viewer_main
from wab_viewer import preserved as viewer_preserved

_LOGGER = logging.getLogger("test_preservation_v4")


def _encode_varint(value: int) -> bytes:
    out = bytearray()
    v = int(value)
    while True:
        b = v & 0x7F
        v >>= 7
        if v:
            out.append(b | 0x80)
        else:
            out.append(b)
            break
    return bytes(out)


def _pb_varint(field_num: int, val: int) -> bytes:
    return _encode_varint((field_num << 3) | 0) + _encode_varint(val)


def _pb_bytes(field_num: int, payload: bytes) -> bytes:
    return _encode_varint((field_num << 3) | 2) + _encode_varint(len(payload)) + payload


def _create_android_msgstore(db_path: Path, populate_old: bool) -> None:
    conn = sqlite3.connect(db_path)
    conn.executescript(
        """
        CREATE TABLE jid (
            _id INTEGER PRIMARY KEY,
            user TEXT,
            server TEXT,
            raw_string TEXT
        );
        CREATE TABLE chat (
            _id INTEGER PRIMARY KEY,
            jid_row_id INTEGER NOT NULL,
            hidden INTEGER DEFAULT 0,
            subject TEXT,
            created_timestamp INTEGER,
            ephemeral_expiration INTEGER DEFAULT 0,
            archived INTEGER DEFAULT 0
        );
        CREATE TABLE message (
            _id INTEGER PRIMARY KEY,
            chat_row_id INTEGER NOT NULL,
            from_me INTEGER NOT NULL,
            key_id TEXT NOT NULL,
            sender_jid_row_id INTEGER,
            timestamp INTEGER,
            message_type INTEGER,
            text_data TEXT,
            origination_flags INTEGER DEFAULT 0,
            broadcast INTEGER DEFAULT 0,
            starred INTEGER DEFAULT 0
        );
        CREATE TABLE message_forwarded (
            message_row_id INTEGER PRIMARY KEY,
            forward_score INTEGER DEFAULT 0
        );
        CREATE TABLE message_quoted (
            message_row_id INTEGER PRIMARY KEY,
            key_id TEXT,
            text_data TEXT,
            timestamp INTEGER,
            from_me INTEGER DEFAULT 0,
            sender_jid_row_id INTEGER,
            message_type INTEGER DEFAULT 0
        );
        CREATE TABLE message_quoted_media (
            message_row_id INTEGER PRIMARY KEY,
            thumbnail BLOB
        );
        CREATE TABLE message_view_once_media (
            message_row_id INTEGER PRIMARY KEY,
            state INTEGER NOT NULL
        );
        CREATE TABLE message_association (
            parent_message_row_id INTEGER NOT NULL,
            child_message_row_id INTEGER NOT NULL,
            association_type INTEGER NOT NULL
        );
        CREATE TABLE message_media (
            message_row_id INTEGER PRIMARY KEY,
            file_path TEXT,
            media_name TEXT
        );
        """
    )
    conn.execute(
        "INSERT INTO jid VALUES (1, '15550101', 's.whatsapp.net', '15550101@s.whatsapp.net')"
    )
    conn.execute(
        "INSERT INTO jid VALUES (2, '15550102', 's.whatsapp.net', '15550102@s.whatsapp.net')"
    )
    conn.execute("INSERT INTO chat VALUES (1, 1, 0, NULL, 1000, 604800, 1)")
    conn.execute("INSERT INTO chat VALUES (2, 2, 0, NULL, 1000, 0, 0)")

    if populate_old:
        # 10: Forwarded via message_forwarded (score 1) + quoted thumbnail
        conn.execute(
            "INSERT INTO message VALUES (10, 1, 0, 'K_FWD', 0, 10000, 0, 'Forwarded hi', 0, 0, 0)"
        )
        conn.execute("INSERT INTO message_forwarded VALUES (10, 1)")
        conn.execute("INSERT INTO message_quoted VALUES (10, 'K_ORIG', 'Orig pic', 9000, 1, 0, 1)")
        conn.execute(
            "INSERT INTO message_quoted_media VALUES (10, ?)", (b"\xff\xd8\xff\xe0QTHUMB\xff\xd9",)
        )

        # 11: Frequently forwarded (score 127) + broadcast + revoked in new_db
        conn.execute(
            "INSERT INTO message VALUES (11, 1, 1, 'K_REV_FF', 0, 11000, 0, 'Secret fwd', 1, 1, 0)"
        )
        conn.execute("INSERT INTO message_forwarded VALUES (11, 127)")

        # 12: Album parent + 13: Album child
        conn.execute(
            "INSERT INTO message VALUES (12, 1, 1, 'K_ALBUM_P', 0, 12000, 1, 'Album cap', 0, 0, 0)"
        )
        conn.execute("INSERT INTO message VALUES (13, 1, 1, 'K_ALBUM_C', 0, 12001, 1, '', 0, 0, 0)")
        conn.execute(
            "INSERT INTO message_media VALUES (13, 'Media/WhatsApp Images/a.jpg', 'a.jpg')"
        )
        conn.execute("INSERT INTO message_association VALUES (12, 13, 13)")

        # 14: View-once opened (state=2)
        conn.execute("INSERT INTO message VALUES (14, 1, 0, 'K_VO', 0, 13000, 42, '', 0, 0, 0)")
        conn.execute("INSERT INTO message_view_once_media VALUES (14, 2)")

        # Account match anchor present in both
        conn.execute(
            "INSERT INTO message VALUES (15, 2, 0, 'K_KEEP', 0, 14000, 0, 'Still here', 0, 0, 0)"
        )
    else:
        # new_db: 10, 13, 14 deleted; 11 revoked (type 15); 15 kept
        conn.execute(
            "INSERT INTO message VALUES (11, 1, 1, 'K_REV_FF', 0, 11000, 15, NULL, 0, 0, 0)"
        )
        conn.execute(
            "INSERT INTO message VALUES (15, 2, 0, 'K_KEEP', 0, 14000, 0, 'Still here', 0, 0, 0)"
        )

    conn.commit()
    conn.close()


def test_android_v4_preservation_and_viewer_api(tmp_path: Path) -> None:
    out_root = tmp_path / "archive"
    wa_dir = out_root / "Whatsapp Databases"
    wa_dir.mkdir(parents=True)
    arch_db = out_root / ".wa_media_archiver.db"
    with archive_db.open_archive_db(str(out_root)) as aconn:
        aconn.execute(
            "INSERT INTO contacts (number, display_name, folder) VALUES ('15550101', 'Alice', 'Alice')"
        )
        aconn.commit()

    old_db = wa_dir / "msgstore.db.old"
    new_db = wa_dir / "msgstore.db"
    _create_android_msgstore(old_db, populate_old=True)
    _create_android_msgstore(new_db, populate_old=False)

    res = preservation.preserve_deleted_messages(
        str(old_db), str(new_db), str(out_root), str(arch_db), "android", _LOGGER
    )
    assert res.messages == 5

    with preservation.open_preservation_db(str(out_root)) as pconn:
        by_stanza = {
            r["stanza_id"]: dict(r)
            for r in pconn.execute("SELECT * FROM preserved_messages").fetchall()
        }
        assert by_stanza["K_FWD"]["is_forwarded"] == 1
        assert by_stanza["K_FWD"]["is_frequently_forwarded"] == 0
        assert by_stanza["K_FWD"]["quoted_thumbnail"] == b"\xff\xd8\xff\xe0QTHUMB\xff\xd9"

        assert by_stanza["K_REV_FF"]["preservation_reason"] == "revoked_by_sender"
        assert by_stanza["K_REV_FF"]["is_forwarded"] == 1
        assert by_stanza["K_REV_FF"]["is_frequently_forwarded"] == 1
        assert by_stanza["K_REV_FF"]["is_broadcast"] == 1

        assert by_stanza["K_ALBUM_C"]["album_id"] == "K_ALBUM_P"
        assert by_stanza["K_VO"]["is_view_once"] == 1
        assert by_stanza["K_VO"]["view_once_state"] == 2

        chat_row = pconn.execute(
            "SELECT ephemeral_duration, is_archived FROM preserved_chats WHERE chat_id = '15550101'"
        ).fetchone()
        assert chat_row["ephemeral_duration"] == 604800
        assert chat_row["is_archived"] == 1

        # Verify viewer query pops raw quoted_thumbnail and sets quoted_has_thumb
        msgs = viewer_preserved._query_preserved_messages(
            pconn, "15550101", "contact", None, None, False, False, 50
        )
        msg_map = {m["stanza_id"]: m for m in msgs}
        assert "quoted_thumbnail" not in msg_map["K_FWD"]
        assert msg_map["K_FWD"]["quoted_has_thumb"] == 1
        assert msg_map["K_VO"]["view_once_state"] == 2

        # Verify /api/thumbnail/<neg_id>?quoted=1 serves quoted_thumbnail
        app = viewer_main.create_app(output_root=out_root)
        client = app.test_client()
        neg_id = msg_map["K_FWD"]["msg_id"]
        resp = client.get(f"/api/thumbnail/{neg_id}?quoted=1")
        assert resp.status_code == 200
        assert resp.data == b"\xff\xd8\xff\xe0QTHUMB\xff\xd9"


def test_ios_v4_preservation_with_and_without_ext(tmp_path: Path) -> None:
    out_root = tmp_path / "ios_archive"
    wa_dir = out_root / "Whatsapp Databases"
    wa_dir.mkdir(parents=True)
    with archive_db.open_archive_db(str(out_root)):
        pass
    arch_db = out_root / ".wa_media_archiver.db"

    old_db = wa_dir / "ChatStorage.sqlite.old"
    new_db = wa_dir / "ChatStorage.sqlite"

    lmt_bytes = _pb_varint(2, 86400)
    lmt_b64 = base64.b64encode(lmt_bytes).decode("ascii")
    zmeta_bytes = _pb_bytes(19, b"hdr" + b"\xff\xd8\xff\xe0IOSTHUMB\xff\xd9")

    for dbp, is_old in ((old_db, True), (new_db, False)):
        c = sqlite3.connect(dbp)
        c.executescript(
            """
            CREATE TABLE ZWACHATSESSION (
                Z_PK INTEGER PRIMARY KEY,
                ZCONTACTJID TEXT,
                ZPARTNERNAME TEXT,
                ZGROUPINFO INTEGER,
                ZARCHIVED INTEGER DEFAULT 0,
                ZLASTMESSAGETEXT TEXT
            );
            CREATE TABLE ZWAMESSAGE (
                Z_PK INTEGER PRIMARY KEY,
                ZCHATSESSION INTEGER,
                ZMEDIAITEM INTEGER,
                ZISFROMME INTEGER,
                ZMESSAGETYPE INTEGER,
                ZMESSAGEDATE REAL,
                ZFROMJID TEXT,
                ZTOJID TEXT,
                ZTEXT TEXT,
                ZSTANZAID TEXT,
                ZPUSHNAME TEXT,
                ZSTARRED INTEGER DEFAULT 0,
                ZFLAGS INTEGER DEFAULT 0
            );
            CREATE TABLE ZWAMEDIAITEM (
                Z_PK INTEGER PRIMARY KEY,
                ZMESSAGE INTEGER,
                ZMEDIALOCALPATH TEXT,
                ZTITLE TEXT,
                ZMETADATA BLOB
            );
            """
        )
        c.execute(
            "INSERT INTO ZWACHATSESSION VALUES (1, '15550109@s.whatsapp.net', 'Bob', NULL, 1, ?)",
            (lmt_b64,),
        )
        if is_old:
            c.execute(
                "INSERT INTO ZWAMESSAGE VALUES (1, 1, 1, 0, 0, 700000000.0, '15550109@s.whatsapp.net', '15550109@broadcast', 'Fwd bcast', 'S_IOS_1', 'Bob', 0, 16777218)"
            )
            c.execute(
                "INSERT INTO ZWAMEDIAITEM VALUES (1, 1, NULL, NULL, ?)",
                (zmeta_bytes,),
            )
            c.execute(
                "INSERT INTO ZWAMESSAGE VALUES (2, 1, 2, 0, 38, 700000010.0, '15550109@s.whatsapp.net', 'me', '', 'S_IOS_VO', 'Bob', 0, 0)"
            )
            c.execute("INSERT INTO ZWAMEDIAITEM VALUES (2, 2, NULL, NULL, NULL)")
        else:
            c.execute(
                "INSERT INTO ZWAMESSAGE VALUES (3, 1, NULL, 1, 0, 700000020.0, 'me', '15550109@s.whatsapp.net', 'Live', 'S_IOS_LIVE', NULL, 0, 0)"
            )
        c.commit()
        c.close()

    # Without ExtChatDatabase.sqlite: album_id should be NULL
    rows_no_ext = preservation.diff_and_extract_ios(str(old_db), str(new_db), str(arch_db), _LOGGER)
    by_s = {r["stanza_id"]: r for r in rows_no_ext}
    assert by_s["S_IOS_1"]["is_forwarded"] == 1
    assert by_s["S_IOS_1"]["is_broadcast"] == 1
    assert by_s["S_IOS_1"]["album_id"] is None
    assert by_s["S_IOS_1"]["_chat_ephemeral_duration"] == 86400
    assert by_s["S_IOS_1"]["_chat_is_archived"] == 1
    assert by_s["S_IOS_VO"]["is_view_once"] == 1
    assert by_s["S_IOS_VO"]["view_once_state"] == 2

    # With ExtChatDatabase.sqlite next to old_db: album_id should resolve
    ext_db = wa_dir / "ExtChatDatabase.sqlite"
    ec = sqlite3.connect(ext_db)
    ec.execute(
        "CREATE TABLE message_parent_association (stanza_id TEXT, parent_stanza_id TEXT, type INTEGER)"
    )
    ec.execute("INSERT INTO message_parent_association VALUES ('S_IOS_1', 'S_IOS_ALBUM', 1)")
    ec.commit()
    ec.close()

    rows_with_ext = preservation.diff_and_extract_ios(
        str(old_db), str(new_db), str(arch_db), _LOGGER
    )
    by_s_ext = {r["stanza_id"]: r for r in rows_with_ext}
    assert by_s_ext["S_IOS_1"]["album_id"] == "S_IOS_ALBUM"


def test_preserve_incremental_deletions_v4_fields_and_full_poll_hydration(tmp_path: Path) -> None:
    import json

    out_root = tmp_path / "inc_archive"
    out_root.mkdir(parents=True)
    with archive_db.open_archive_db(str(out_root)):
        pass

    msg_db = tmp_path / "staging_msgstore.db"
    _create_android_msgstore(msg_db, populate_old=True)
    with sqlite3.connect(msg_db) as conn:
        conn.executescript(
            """
            CREATE TABLE audio_data (message_row_id INTEGER PRIMARY KEY, waveform BLOB);
            CREATE TABLE message_poll (message_row_id INTEGER PRIMARY KEY, selectable_options_count INTEGER);
            CREATE TABLE message_poll_option (_id INTEGER PRIMARY KEY, message_row_id INTEGER, option_name TEXT, vote_total INTEGER);
            CREATE TABLE message_add_on (_id INTEGER PRIMARY KEY, parent_message_row_id INTEGER, message_add_on_type INTEGER);
            CREATE TABLE message_add_on_poll_vote_selected_option (message_add_on_row_id INTEGER, message_poll_option_id INTEGER);

            INSERT INTO message VALUES (20, 1, 0, 'K_AUD', 0, 15000, 2, '', 0, 0, 0);
            INSERT INTO audio_data VALUES (20, X'01020304');

            INSERT INTO message VALUES (21, 1, 1, 'K_POLL', 0, 16000, 66, 'Lunch?', 0, 0, 0);
            INSERT INTO message_poll VALUES (21, 2);
            INSERT INTO message_poll_option VALUES (1, 21, 'Pizza', 1), (2, 21, 'Sushi', 0);
            INSERT INTO message_add_on VALUES (501, 21, 67), (502, 21, 67);
            INSERT INTO message_add_on_poll_vote_selected_option VALUES (501, 1), (502, 1), (502, 2);
            """
        )
        conn.commit()

        count = preservation.preserve_incremental_deletions(
            conn, [10, 11, 13, 14, 20, 21], str(out_root), _LOGGER
        )
    assert count == 6

    with preservation.open_preservation_db(str(out_root)) as pconn:
        by_stanza = {
            r["stanza_id"]: dict(r)
            for r in pconn.execute("SELECT * FROM preserved_messages").fetchall()
        }
        assert by_stanza["K_FWD"]["is_forwarded"] == 1
        assert by_stanza["K_FWD"]["quoted_thumbnail"] == b"\xff\xd8\xff\xe0QTHUMB\xff\xd9"
        assert by_stanza["K_REV_FF"]["is_frequently_forwarded"] == 1
        assert by_stanza["K_REV_FF"]["is_broadcast"] == 1
        assert by_stanza["K_ALBUM_C"]["album_id"] == "K_ALBUM_P"
        assert by_stanza["K_VO"]["view_once_state"] == 2
        assert by_stanza["K_AUD"]["waveform"] == b"\x01\x02\x03\x04"

        poll_payload = json.loads(by_stanza["K_POLL"]["poll_data"])
        assert poll_payload["selectable_options_count"] == 2
        assert poll_payload["total_votes"] == 3
        assert poll_payload["options"] == [
            {"name": "Pizza", "votes": 2},
            {"name": "Sushi", "votes": 1},
        ]


def test_message_association_legacy_columns_do_not_crash_preservation(tmp_path: Path) -> None:
    out_root = tmp_path / "legacy_assoc"
    out_root.mkdir(parents=True)
    with archive_db.open_archive_db(str(out_root)):
        pass

    msg_db = tmp_path / "legacy_msgstore.db"
    with sqlite3.connect(msg_db) as conn:
        conn.executescript(
            """
            CREATE TABLE jid (_id INTEGER PRIMARY KEY, user TEXT, server TEXT, raw_string TEXT);
            CREATE TABLE chat (_id INTEGER PRIMARY KEY, jid_row_id INTEGER NOT NULL, subject TEXT);
            CREATE TABLE message (
                _id INTEGER PRIMARY KEY, chat_row_id INTEGER NOT NULL, from_me INTEGER NOT NULL,
                key_id TEXT NOT NULL, sender_jid_row_id INTEGER, timestamp INTEGER,
                message_type INTEGER, text_data TEXT
            );
            CREATE TABLE message_association (message_row_id INTEGER, parent_message_row_id INTEGER);
            INSERT INTO jid VALUES (1, '15550101', 's.whatsapp.net', '15550101@s.whatsapp.net');
            INSERT INTO chat VALUES (1, 1, NULL);
            INSERT INTO message VALUES (1, 1, 0, 'K_LEG', 0, 1000, 0, 'Legacy assoc');
            """
        )
        conn.commit()
        count = preservation.preserve_incremental_deletions(conn, [1], str(out_root), _LOGGER)
    assert count == 1


def test_diff_and_extract_ios_calls_requires_distinct_existing_dbs_and_supports_old_suffix(
    tmp_path: Path,
) -> None:
    import contextlib

    arch_db = tmp_path / "arch.db"
    with contextlib.closing(sqlite3.connect(arch_db)) as ac:
        ac.execute("CREATE TABLE contacts (number TEXT PRIMARY KEY, display_name TEXT)")
        ac.commit()

    # Same directory without .old suffix -> same file -> []
    same_dir = tmp_path / "same"
    same_dir.mkdir()
    chat_a = same_dir / "ChatStorage.sqlite"
    chat_b = same_dir / "ChatStorage2.sqlite"
    chat_a.touch()
    chat_b.touch()
    with contextlib.closing(sqlite3.connect(same_dir / "CallHistory.sqlite")) as cc:
        cc.executescript(
            """
            CREATE TABLE ZWACDCALLEVENT (Z_PK INTEGER PRIMARY KEY, ZCALLIDSTRING TEXT, ZDATE REAL, ZDURATION REAL);
            INSERT INTO ZWACDCALLEVENT VALUES (1, 'call_same', 700000000.0, 10.0);
            """
        )
        cc.commit()
    assert (
        preservation.diff_and_extract_ios_calls(str(chat_a), str(chat_b), str(arch_db), _LOGGER)
        == []
    )

    # With .old rotation in same directory -> distinct files -> extracts deleted call
    with contextlib.closing(sqlite3.connect(same_dir / "CallHistory.sqlite.old")) as oc:
        oc.executescript(
            """
            CREATE TABLE ZWACDCALLEVENT (Z_PK INTEGER PRIMARY KEY, ZCALLIDSTRING TEXT, ZDATE REAL, ZDURATION REAL);
            INSERT INTO ZWACDCALLEVENT VALUES (1, 'call_deleted', 700000000.0, 42.0);
            """
        )
        oc.commit()
    chat_old = same_dir / "ChatStorage.sqlite.old"
    chat_old.touch()
    calls = preservation.diff_and_extract_ios_calls(
        str(chat_old), str(chat_a), str(arch_db), _LOGGER
    )
    assert [c["call_id"] for c in calls] == ["call_deleted"]

    # Missing new CallHistory.sqlite -> []
    (same_dir / "CallHistory.sqlite").unlink()
    assert (
        preservation.diff_and_extract_ios_calls(str(chat_old), str(chat_a), str(arch_db), _LOGGER)
        == []
    )
