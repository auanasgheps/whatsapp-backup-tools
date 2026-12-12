"""Tests for Phase 2 message timeline forwarded and frequently forwarded tags."""

from __future__ import annotations

import sqlite3

from tests.conftest import make_android_db, make_archive_db, make_ios_db
from wab_viewer import main as viewer
from wab_viewer.preserved import _query_preserved_messages


def test_android_forwarded_and_frequently_forwarded_flags(tmp_path):
    db_dir = tmp_path / "Whatsapp Databases"
    db_dir.mkdir(parents=True, exist_ok=True)
    wa_path = db_dir / "msgstore.db"
    archive_path = tmp_path / ".wa_media_archiver.db"

    wa_conn = make_android_db(wa_path)
    wa_conn.execute("ALTER TABLE message ADD COLUMN origination_flags INTEGER")
    wa_conn.execute(
        "CREATE TABLE message_forwarded ("
        "message_row_id INTEGER PRIMARY KEY, forward_score INTEGER, forward_origin INTEGER)"
    )

    wa_conn.execute(
        "INSERT INTO jid (_id, user, raw_string) VALUES (1, '15550101', '15550101@s.whatsapp.net')"
    )
    wa_conn.execute(
        "INSERT INTO chat (_id, jid_row_id, hidden, sort_timestamp) VALUES (1, 1, 0, 5000)"
    )

    # 10: normal message (origination_flags = 0)
    wa_conn.execute(
        "INSERT INTO message (_id, chat_row_id, from_me, key_id, sender_jid_row_id, timestamp, message_type, text_data, origination_flags) "
        "VALUES (10, 1, 0, 'K1', 0, 1000, 0, 'Normal', 0)"
    )
    # 11: non-forwarding origination bits (e.g. 2 or 32768) must NOT be treated as forwarded
    wa_conn.execute(
        "INSERT INTO message (_id, chat_row_id, from_me, key_id, sender_jid_row_id, timestamp, message_type, text_data, origination_flags) "
        "VALUES (11, 1, 0, 'K2', 0, 2000, 0, 'Other flag', 32770)"
    )
    # 12: forwarded once (bit 0 set + forward_score = 1)
    wa_conn.execute(
        "INSERT INTO message (_id, chat_row_id, from_me, key_id, sender_jid_row_id, timestamp, message_type, text_data, origination_flags) "
        "VALUES (12, 1, 0, 'K3', 0, 3000, 0, 'Fwd once', 1)"
    )
    wa_conn.execute("INSERT INTO message_forwarded VALUES (12, 1, 0)")
    # 13: frequently forwarded (bit 0 set + forward_score = 127)
    wa_conn.execute(
        "INSERT INTO message (_id, chat_row_id, from_me, key_id, sender_jid_row_id, timestamp, message_type, text_data, origination_flags) "
        "VALUES (13, 1, 1, 'K4', 0, 4000, 0, 'Fwd many', 32769)"
    )
    wa_conn.execute("INSERT INTO message_forwarded VALUES (13, 127, 0)")
    # 14: legacy forwarded via origination_flags bit 0 without message_forwarded row
    wa_conn.execute(
        "INSERT INTO message (_id, chat_row_id, from_me, key_id, sender_jid_row_id, timestamp, message_type, text_data, origination_flags) "
        "VALUES (14, 1, 0, 'K5', 0, 5000, 0, 'Fwd legacy', 1)"
    )
    wa_conn.commit()
    wa_conn.close()

    arch_conn = make_archive_db(archive_path)
    arch_conn.execute(
        "INSERT INTO contacts (number, display_name, folder) VALUES ('15550101', 'Alice', 'Alice (+15550101)')"
    )
    arch_conn.commit()
    arch_conn.close()

    app = viewer.create_app(tmp_path, rescan=False)
    app.config["TESTING"] = True
    with app.test_client() as client:
        resp = client.get("/api/messages?chat_id=15550101&chat_type=contact&limit=50")
    assert resp.status_code == 200
    by_id = {m["msg_id"]: m for m in resp.get_json()}

    assert by_id[10]["is_forwarded"] == 0
    assert by_id[10]["is_frequently_forwarded"] == 0

    assert by_id[11]["is_forwarded"] == 0
    assert by_id[11]["is_frequently_forwarded"] == 0

    assert by_id[12]["is_forwarded"] == 1
    assert by_id[12]["is_frequently_forwarded"] == 0

    assert by_id[13]["is_forwarded"] == 1
    assert by_id[13]["is_frequently_forwarded"] == 1

    assert by_id[14]["is_forwarded"] == 1
    assert by_id[14]["is_frequently_forwarded"] == 0


def test_ios_forwarded_flags(tmp_path):
    db_dir = tmp_path / "Whatsapp Databases"
    db_dir.mkdir(parents=True, exist_ok=True)
    wa_path = db_dir / "ChatStorage.sqlite"
    archive_path = tmp_path / ".wa_media_archiver.db"

    wa_conn = make_ios_db(wa_path)
    wa_conn.execute("ALTER TABLE ZWAMESSAGE ADD COLUMN ZFLAGS INTEGER")
    wa_conn.execute(
        "INSERT INTO ZWACHATSESSION (Z_PK, ZCONTACTJID, ZPARTNERNAME, ZHIDDEN, ZLASTMESSAGEDATE) "
        "VALUES (1, '15550102@s.whatsapp.net', 'Bob', 0, 700000000)"
    )
    # 1: normal (ZFLAGS = 16777216)
    wa_conn.execute(
        "INSERT INTO ZWAMESSAGE (Z_PK, ZCHATSESSION, ZISFROMME, ZMESSAGETYPE, ZMESSAGEDATE, ZFROMJID, ZTEXT, ZSTANZAID, ZFLAGS) "
        "VALUES (1, 1, 0, 0, 700000000, '15550102@s.whatsapp.net', 'Normal', 'S1', 16777216)"
    )
    # 2: non-forwarding bit 4 (ZFLAGS = 4)
    wa_conn.execute(
        "INSERT INTO ZWAMESSAGE (Z_PK, ZCHATSESSION, ZISFROMME, ZMESSAGETYPE, ZMESSAGEDATE, ZFROMJID, ZTEXT, ZSTANZAID, ZFLAGS) "
        "VALUES (2, 1, 0, 0, 700000010, '15550102@s.whatsapp.net', 'Other flag', 'S2', 4)"
    )
    # 3: forwarded (ZFLAGS = 16777218 = 16777216 | 2)
    wa_conn.execute(
        "INSERT INTO ZWAMESSAGE (Z_PK, ZCHATSESSION, ZISFROMME, ZMESSAGETYPE, ZMESSAGEDATE, ZFROMJID, ZTEXT, ZSTANZAID, ZFLAGS) "
        "VALUES (3, 1, 0, 0, 700000020, '15550102@s.whatsapp.net', 'Forwarded', 'S3', 16777218)"
    )
    wa_conn.commit()
    wa_conn.close()

    arch_conn = make_archive_db(archive_path)
    arch_conn.execute(
        "INSERT INTO contacts (number, display_name, folder) VALUES ('15550102', 'Bob', 'Bob (+15550102)')"
    )
    arch_conn.commit()
    arch_conn.close()

    app = viewer.create_app(tmp_path, rescan=False)
    app.config["TESTING"] = True
    with app.test_client() as client:
        resp = client.get("/api/messages?chat_id=1&chat_type=contact&limit=50")
    assert resp.status_code == 200
    by_id = {m["msg_id"]: m for m in resp.get_json()}

    assert by_id[1]["is_forwarded"] == 0
    assert by_id[2]["is_forwarded"] == 0
    assert by_id[3]["is_forwarded"] == 1
    assert by_id[3]["is_frequently_forwarded"] == 0


def test_preserved_messages_forwarded_defaults(tmp_path):
    pres_path = tmp_path / "preserved_messages.db"
    conn = sqlite3.connect(str(pres_path))
    conn.row_factory = sqlite3.Row
    conn.execute(
        """
        CREATE TABLE preserved_messages (
            chat_id TEXT,
            chat_type TEXT,
            timestamp_ms INTEGER,
            sender TEXT,
            from_me INTEGER,
            media_type TEXT,
            text_body TEXT,
            is_view_once INTEGER,
            is_edited INTEGER,
            is_starred INTEGER,
            is_pinned INTEGER
        )
        """
    )
    conn.execute(
        "INSERT INTO preserved_messages VALUES ('15550101', 'contact', 1000, 'Alice', 0, 'text', 'Old msg', 0, 0, 0, 0)"
    )
    conn.commit()

    rows = _query_preserved_messages(conn, "15550101", "contact", None, None, False, False, 50)
    conn.close()
    assert len(rows) == 1
    assert rows[0]["is_forwarded"] == 0
    assert rows[0]["is_frequently_forwarded"] == 0
