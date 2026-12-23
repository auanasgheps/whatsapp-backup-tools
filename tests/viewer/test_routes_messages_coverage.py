"""Synthetic coverage tests for wab_viewer.routes.messages endpoints and edge branches."""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path

from tests.conftest import (
    add_android_reaction_tables,
    make_android_db,
    make_archive_db,
    make_ios_db,
    make_preserved_db,
    seed_android_db,
)
from wab_viewer import main as viewer
from wab_viewer.routes import messages as msg_routes


def test_parse_limit_param_fallback() -> None:
    assert msg_routes._parse_limit_param(None, 50, 200) == 50
    assert msg_routes._parse_limit_param("", 50, 200) == 50
    assert msg_routes._parse_limit_param("bad", 50, 200) == 50
    assert msg_routes._parse_limit_param("999", 50, 200) == 200
    assert msg_routes._parse_limit_param("-5", 50, 200) == 1


def test_api_messages_recent_cache_hd_dedup_archive_backfill_and_reactions(tmp_path: Path) -> None:
    wa = make_android_db(tmp_path / "msgstore.db")
    add_android_reaction_tables(wa)
    wa.execute(
        "CREATE TABLE message_association (_id INTEGER PRIMARY KEY, parent_message_row_id INTEGER, child_message_row_id INTEGER, association_type INTEGER)"
    )
    arch = make_archive_db(tmp_path / ".wa_media_archiver.db")
    seed_android_db(wa, arch)

    # Message 20 (SD parent) superseded by HD child 21
    wa.execute(
        "INSERT INTO message (_id, chat_row_id, from_me, timestamp, message_type, key_id) VALUES (20, 10, 0, 1700000020000, 1, 'K20')"
    )
    wa.execute(
        "INSERT INTO message (_id, chat_row_id, from_me, timestamp, message_type, key_id) VALUES (21, 10, 0, 1700000020000, 1, 'K21')"
    )
    wa.execute(
        "INSERT INTO message_media (message_row_id, file_path) VALUES (21, 'Media/Images/hd21.jpg')"
    )
    wa.execute(
        "INSERT INTO message_association (parent_message_row_id, child_message_row_id, association_type) VALUES (20, 21, 12)"
    )

    # Reaction on message 21
    wa.execute(
        "INSERT INTO message_add_on (_id, parent_message_row_id, chat_row_id, from_me, key_id, timestamp, message_add_on_type) VALUES (1, 21, 10, 1, 'RX1', 1700000021000, 56)"
    )
    wa.execute(
        "INSERT INTO message_add_on_reaction (message_add_on_row_id, reaction) VALUES (1, '👍')"
    )

    arch.execute(
        "INSERT INTO files (original_path, md5) VALUES ('Media/Images/hd21.jpg', x'deadbeef')"
    )
    arch.execute(
        "INSERT INTO archive_copies (original_path, archive_path) VALUES ('Media/Images/hd21.jpg', 'Alice/hd21.jpg')"
    )
    arch.execute(
        """
        INSERT INTO recent_messages (chat_id, chat_type, msg_id, timestamp_ms, sender, from_me, archive_path, media_type, text_body, reactions)
        VALUES ('123456789', 'contact', 20, 1700000020000, 'Alice', 0, NULL, 'image', '', NULL),
               ('123456789', 'contact', 21, 1700000020000, 'Alice', 0, NULL, 'image', '', NULL)
        """
    )
    wa.commit()
    arch.commit()
    wa.close()
    arch.close()

    app = viewer.create_app(tmp_path, rescan=False)
    app.config["TESTING"] = True
    with app.test_client() as client:
        # Invalid before/after gracefully ignored, recent_messages still serves
        data = client.get(
            "/api/messages?chat_id=123456789&chat_type=contact&before=abc&after=xyz"
        ).get_json()
        assert [r["msg_id"] for r in data] == [21]
        assert data[0]["archive_path"] == "Alice/hd21.jpg"
        assert data[0]["reactions"] == "👍"

        # Invalid cursor_id -> 400
        assert (
            client.get(
                "/api/messages?chat_id=123456789&chat_type=contact&cursor_id=bad"
            ).status_code
            == 400
        )


def test_api_messages_at_validation_and_lookup_branches(tmp_path: Path) -> None:
    wa = make_android_db(tmp_path / "msgstore.db")
    arch = make_archive_db(tmp_path / ".wa_media_archiver.db")
    seed_android_db(wa, arch)
    wa.execute(
        "INSERT INTO message (_id, chat_row_id, from_me, timestamp, text_data, message_type, key_id) VALUES (5, 10, 0, 1700000005000, 'Target', 0, 'K5')"
    )
    wa.commit()
    wa.close()
    arch.close()

    pres = make_preserved_db(tmp_path / "preserved_messages.db")
    pres.execute(
        """
        INSERT INTO preserved_messages (
            stanza_id, msg_id, chat_id, chat_type, from_me, sender, timestamp_ms,
            media_type, text_body, preserved_at, preservation_reason, source_platform
        ) VALUES ('P_AT_1', 1, '123456789', 'contact', 0, 'Alice', 1700000009000, 'text', 'Deleted target', '2026-12-16T00:00:00Z', 'deleted', 'android')
        """
    )
    pres.commit()
    pres.close()

    app = viewer.create_app(tmp_path, rescan=False)
    app.config["TESTING"] = True
    with app.test_client() as client:
        assert client.get("/api/messages/at?msg_id=notint").status_code == 400
        assert client.get("/api/messages/at?ts=notint").status_code == 400
        assert client.get("/api/messages/at").status_code == 400

        # Resolve ts/chat from positive Android msg_id
        r_pos = client.get("/api/messages/at?msg_id=5")
        assert r_pos.status_code == 200
        assert any(m["msg_id"] == 5 for m in r_pos.get_json())

        # Resolve ts/chat from negative preserved msg_id
        r_neg = client.get("/api/messages/at?msg_id=-1")
        assert r_neg.status_code == 200
        assert any(m["text_body"] == "Deleted target" for m in r_neg.get_json())


def test_receipts_reactions_and_polls_edge_branches_android(tmp_path: Path) -> None:
    wa = make_android_db(tmp_path / "msgstore.db")
    wa.execute("ALTER TABLE message ADD COLUMN status INTEGER DEFAULT 0")
    wa.execute(
        "INSERT INTO jid (_id, user, raw_string) VALUES (1, '15550101', '15550101@s.whatsapp.net')"
    )
    wa.execute("INSERT INTO chat (_id, jid_row_id, hidden) VALUES (1, 1, 0)")
    wa.execute(
        "INSERT INTO message (_id, chat_row_id, from_me, timestamp, text_data, message_type, key_id, status) VALUES (1, 1, 1, 1700000001000, 'Sent', 0, 'K1', 6)"
    )
    wa.commit()
    wa.close()
    make_archive_db(tmp_path / ".wa_media_archiver.db").close()

    pres = make_preserved_db(tmp_path / "preserved_messages.db")
    poll_json = json.dumps(
        {
            "question": "Lunch?",
            "selectable_options_count": 0,
            "options": [{"id": 1, "name": "Pizza", "vote_count": 2}],
        }
    )
    pres.execute(
        """
        INSERT INTO preserved_messages (
            stanza_id, msg_id, chat_id, chat_type, from_me, sender, timestamp_ms,
            media_type, text_body, reactions, poll_data, preserved_at, preservation_reason, source_platform
        ) VALUES ('PR_1', 1, '15550101', 'contact', 0, 'Alice', 1700000002000, 'poll', 'Lunch?', '👍,❤️', ?, '2026-12-16T00:00:00Z', 'deleted', 'android')
        """,
        (poll_json,),
    )
    pres.commit()
    pres.close()

    app = viewer.create_app(tmp_path, rescan=False)
    app.config["TESTING"] = True
    with app.test_client() as client:
        # Missing receipt_user table -> available: False
        assert client.get("/api/message_receipts/1").get_json()["available"] is False

        # Add receipt_user table + device-suffixed JIDs to test fallback & dedup merge
        conn = sqlite3.connect(str(tmp_path / "msgstore.db"))
        conn.executescript("""
            CREATE TABLE receipt_user (
                _id INTEGER PRIMARY KEY,
                message_row_id INTEGER,
                receipt_user_jid_row_id INTEGER,
                receipt_timestamp INTEGER,
                read_timestamp INTEGER,
                played_timestamp INTEGER
            );
            INSERT INTO jid (_id, user, raw_string) VALUES (2, '15550102:1', '15550102:1@s.whatsapp.net');
            INSERT INTO jid (_id, user, raw_string) VALUES (3, '15550102:2', '15550102:2@s.whatsapp.net');
            INSERT INTO receipt_user VALUES (1, 2, 2, 1000, NULL, NULL);
            INSERT INTO receipt_user VALUES (2, 2, 3, 900, 2000, NULL);
            INSERT INTO message (_id, chat_row_id, from_me, timestamp, text_data, message_type, key_id, status) VALUES (2, 1, 1, 1700000002000, 'Multi', 0, 'K2', 13);
        """)
        conn.commit()
        conn.close()

        # Fallback status=6 (played) when no receipt_user rows exist for msg 1
        r_fb = client.get("/api/message_receipts/1").get_json()
        assert r_fb["available"] is True
        assert r_fb["played_ts"] == 1700000001000

        # Merged device-suffixed receipt_user rows for msg 2
        r_m = client.get("/api/message_receipts/2").get_json()
        assert r_m["available"] is True
        assert len(r_m["members"]) == 1
        assert r_m["read_ts"] == 2000

        # Reaction details invalid ID -> 400; negative preserved ID -> reactors
        assert client.get("/api/reaction_details/abc").status_code == 400
        rx_pres = client.get("/api/reaction_details/-1").get_json()
        assert rx_pres["available"] is True
        assert rx_pres["total"] == 2

        # Poll details invalid ID -> 400; negative preserved ID -> parsed poll; missing table -> False
        assert client.get("/api/poll_details/abc").status_code == 400
        p_pres = client.get("/api/poll_details/-1").get_json()
        assert p_pres["available"] is True
        assert p_pres["question"] == "Lunch?"
        assert p_pres["multiple_answers"] is True
        assert client.get("/api/poll_details/1").get_json()["available"] is False


def test_ios_messages_at_receipts_and_missing_tables(tmp_path: Path) -> None:
    from tests.fixtures.protobuf_factory import build_ios_poll_blob

    ios = make_ios_db(tmp_path / "ChatStorage.sqlite")
    ios.execute("ALTER TABLE ZWAMESSAGE ADD COLUMN ZMESSAGEINFO INTEGER")
    ios.execute(
        "CREATE TABLE ZWAMESSAGEINFO (Z_PK INTEGER PRIMARY KEY, ZMESSAGE INTEGER, ZRECEIPTINFO BLOB)"
    )
    ios.execute(
        "INSERT INTO ZWACHATSESSION (Z_PK, ZCONTACTJID, ZPARTNERNAME) VALUES (7, '15550101@s.whatsapp.net', 'Alice')"
    )
    ios.execute(
        "INSERT INTO ZWACHATSESSION (Z_PK, ZCONTACTJID, ZPARTNERNAME) VALUES (8, '900000501@lid', 'BobLid')"
    )
    ios.execute(
        "INSERT INTO ZWAMESSAGE (Z_PK, ZCHATSESSION, ZISFROMME, ZMESSAGEDATE, ZSTANZAID, ZMESSAGETYPE, ZTEXT, ZFROMJID) VALUES (10, 7, 1, 700000000.0, 'IOS_S10', 0, 'Hi iOS', '15550199@s.whatsapp.net')"
    )

    poll_blob = build_ios_poll_blob(
        question="Dinner?",
        options=["Pasta", "Sushi"],
        selectable_count=0,
        votes=[
            {"option_indices": [0], "client_ts": 1700000001000, "voter_jid": "You"},
            {
                "option_indices": [1],
                "server_ts": 1700000002000,
                "voter_jid": "15550101@s.whatsapp.net",
            },
            {"option_indices": [0, 1], "server_ts": 1700000003000, "voter_jid": "900000501@lid"},
            {"option_indices": [1], "client_ts": 1700000004000, "voter_jid": "15550102"},
        ],
    )
    ios.execute(
        "INSERT INTO ZWAMESSAGEINFO (Z_PK, ZMESSAGE, ZRECEIPTINFO) VALUES (1, 11, ?)", (poll_blob,)
    )
    ios.execute(
        "INSERT INTO ZWAMESSAGE (Z_PK, ZCHATSESSION, ZISFROMME, ZMESSAGEDATE, ZSTANZAID, ZMESSAGETYPE, ZTEXT, ZMESSAGEINFO) VALUES (11, 7, 1, 700000001.0, 'IOS_P11', 46, 'Dinner?', 1)"
    )
    ios.commit()
    ios.close()
    make_archive_db(tmp_path / ".wa_media_archiver.db").close()

    app = viewer.create_app(tmp_path, rescan=False)
    app.config["TESTING"] = True
    with app.test_client() as client:
        r_at = client.get("/api/messages/at?msg_id=10")
        assert r_at.status_code == 200
        assert any(m["msg_id"] == 10 for m in r_at.get_json())

        assert client.get("/api/message_receipts/999").get_json()["available"] is False
        assert client.get("/api/reaction_details/10").get_json()["available"] is False
        assert client.get("/api/poll_details/10").get_json()["available"] is False

        poll = client.get("/api/poll_details/11").get_json()
        assert poll["available"] is True
        assert poll["question"] == "Dinner?"
        assert poll["total_voters"] == 4
        voter_names = {v["name"] for opt in poll["options"] for v in opt["voters"]}
        assert "You" in voter_names
        assert "Alice" in voter_names
        assert "BobLid" in voter_names
        assert "+15550102" in voter_names
