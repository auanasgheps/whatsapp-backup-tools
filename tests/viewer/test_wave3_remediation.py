"""Regression tests for Wave 3 wab_viewer backend remediation items."""

from __future__ import annotations

import base64
import csv
import io
import json
import sqlite3
import time
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import patch

import pytest
from tests.conftest import make_android_db, make_archive_db, make_ios_db, seed_android_db
from tests.fixtures.protobuf_factory import encode_varint
from wab_viewer import contacts_io
from wab_viewer import main as viewer
from wab_viewer.db_cache import open_and_migrate_archive_db


def _pb_varint(field_num: int, val: int) -> bytes:
    return encode_varint((field_num << 3) | 0) + encode_varint(val)


def _pb_bytes(field_num: int, payload: bytes) -> bytes:
    return encode_varint((field_num << 3) | 2) + encode_varint(len(payload)) + payload


def test_thread_safe_cache_and_archive_connections(tmp_path):
    """Concurrent worker threads using get_cache()/get_archive() do not collide on SQLite connections."""
    wa_conn = make_android_db(tmp_path / "msgstore.db")
    arch_conn = make_archive_db(tmp_path / ".wa_media_archiver.db")
    seed_android_db(wa_conn, arch_conn)
    wa_conn.close()
    arch_conn.close()

    app = viewer.create_app(tmp_path, rescan=False)
    app.config["TESTING"] = True
    ctx = app.extensions["viewer"]

    def _worker(idx: int) -> tuple[int, int]:
        with app.app_context():
            cache = ctx.get_cache()
            arch = ctx.get_archive()
            cache.execute(
                "INSERT OR REPLACE INTO user_preferences (key, value) VALUES ('theme', ?)",
                ("dark" if idx % 2 == 0 else "light",),
            )
            cache.commit()
            pref_cnt = cache.execute("SELECT COUNT(*) FROM user_preferences").fetchone()[0]
            contact_cnt = arch.execute("SELECT COUNT(*) FROM contacts").fetchone()[0]
            return pref_cnt, contact_cnt

    with ThreadPoolExecutor(max_workers=6) as pool:
        results = list(pool.map(_worker, range(18)))

    assert all(p >= 3 and c >= 1 for p, c in results)


def test_ios_call_history_real_schema_stats(tmp_path):
    """iOS stats query real ZWACDCALLEVENT / ZWAAGGREGATECALLEVENT / ZWACDCALLEVENTPARTICIPANT."""
    db_dir = tmp_path / "Whatsapp Databases"
    db_dir.mkdir(parents=True, exist_ok=True)
    wa_conn = make_ios_db(db_dir / "ChatStorage.sqlite")
    wa_conn.executemany(
        "INSERT INTO ZWACHATSESSION (Z_PK, ZCONTACTJID, ZPARTNERNAME, ZHIDDEN, ZARCHIVED) "
        "VALUES (?, ?, ?, 0, ?)",
        [
            (1, "15550101@s.whatsapp.net", "Alice", 0),
            (2, "15550102@s.whatsapp.net", "Bob", 1),
            (3, "120363000001@g.us", "Team Group", 0),
        ],
    )
    wa_conn.execute(
        "INSERT INTO ZWAMESSAGE (Z_PK, ZCHATSESSION, ZISFROMME, ZMESSAGEDATE, ZTEXT, ZMESSAGETYPE) "
        "VALUES (1, 1, 0, 720000000, 'Hi', 0)"
    )
    wa_conn.commit()
    wa_conn.close()

    make_archive_db(tmp_path / ".wa_media_archiver.db").close()

    call_conn = sqlite3.connect(str(db_dir / "CallHistory.sqlite"))
    call_conn.executescript("""
        CREATE TABLE ZWAAGGREGATECALLEVENT (
            Z_PK INTEGER PRIMARY KEY,
            ZVIDEO INTEGER,
            ZINCOMING INTEGER,
            ZMISSED INTEGER
        );
        CREATE TABLE ZWACDCALLEVENT (
            Z_PK INTEGER PRIMARY KEY,
            Z1CALLEVENTS INTEGER,
            ZDATE REAL,
            ZDURATION INTEGER,
            ZOUTCOME INTEGER,
            ZCALLIDSTRING TEXT,
            ZGROUPJIDSTRING TEXT,
            ZGROUPCALLCREATORUSERJIDSTRING TEXT
        );
        CREATE TABLE ZWACDCALLEVENTPARTICIPANT (
            Z_PK INTEGER PRIMARY KEY,
            Z1PARTICIPANTS INTEGER,
            ZJIDSTRING TEXT,
            ZOUTCOME INTEGER
        );
        -- Call 1: Alice voice answered (90s)
        INSERT INTO ZWAAGGREGATECALLEVENT VALUES (10, 0, 1, 0);
        INSERT INTO ZWACDCALLEVENT VALUES (100, 10, 720000010, 90, 2, 'C1', NULL, NULL);
        INSERT INTO ZWACDCALLEVENTPARTICIPANT VALUES (1, 10, '15550101@s.whatsapp.net', 0);

        -- Call 2: Alice video missed (0s, incoming, ZMISSED=1)
        INSERT INTO ZWAAGGREGATECALLEVENT VALUES (11, 1, 1, 1);
        INSERT INTO ZWACDCALLEVENT VALUES (101, 11, 720000020, 0, 4, 'C2', NULL, NULL);
        INSERT INTO ZWACDCALLEVENTPARTICIPANT VALUES (2, 11, '15550101@s.whatsapp.net', 4);

        -- Call 3: Bob (archived) voice answered (120s)
        INSERT INTO ZWAAGGREGATECALLEVENT VALUES (12, 0, 0, 0);
        INSERT INTO ZWACDCALLEVENT VALUES (102, 12, 720000030, 120, 3, 'C3', NULL, NULL);
        INSERT INTO ZWACDCALLEVENTPARTICIPANT VALUES (3, 12, '15550102@s.whatsapp.net', 0);

        -- Call 4: Team Group video answered (45s) with Alice as participant (must NOT double count in Alice 1:1)
        INSERT INTO ZWAAGGREGATECALLEVENT VALUES (13, 1, 0, 0);
        INSERT INTO ZWACDCALLEVENT VALUES (103, 13, 720000040, 45, 2, 'C4', '120363000001@g.us', '15550101@s.whatsapp.net');
        INSERT INTO ZWACDCALLEVENTPARTICIPANT VALUES (4, 13, '15550101@s.whatsapp.net', 0);
    """)
    call_conn.commit()
    call_conn.close()

    app = viewer.create_app(tmp_path, rescan=False)
    app.config["TESTING"] = True
    with app.test_client() as client:
        ov_all = client.get("/api/global-stats/overview?include_archived=1").get_json()
        assert ov_all["calls"]["available"] is True
        assert ov_all["calls"]["total"] == 4
        assert ov_all["calls"]["voice_count"] == 2
        assert ov_all["calls"]["video_count"] == 2
        assert ov_all["calls"]["missed_count"] == 1
        assert ov_all["calls"]["total_duration_s"] == 255

        ov_active = client.get("/api/global-stats/overview?include_archived=0").get_json()
        assert ov_active["calls"]["total"] == 3
        assert ov_active["calls"]["total_duration_s"] == 135

        alice_ov = client.get("/api/chat-stats/1/overview?chat_type=contact").get_json()
        assert alice_ov["calls"]["total"] == 2
        assert alice_ov["calls"]["voice_count"] == 1
        assert alice_ov["calls"]["video_count"] == 1
        assert alice_ov["calls"]["missed_count"] == 1
        assert alice_ov["calls"]["total_duration_s"] == 90

        grp_ov = client.get("/api/chat-stats/3/overview?chat_type=group").get_json()
        assert grp_ov["calls"]["total"] == 1
        assert grp_ov["calls"]["video_count"] == 1
        assert grp_ov["calls"]["total_duration_s"] == 45


def test_ios_stats_zisarchived_support(tmp_path):
    """iOS global stats support ZISARCHIVED when ZARCHIVED is absent."""
    wa_conn = make_ios_db(tmp_path / "ChatStorage.sqlite")
    wa_conn.execute("ALTER TABLE ZWACHATSESSION DROP COLUMN ZARCHIVED")
    wa_conn.execute("ALTER TABLE ZWACHATSESSION ADD COLUMN ZISARCHIVED INTEGER DEFAULT 0")
    wa_conn.executemany(
        "INSERT INTO ZWACHATSESSION (Z_PK, ZCONTACTJID, ZPARTNERNAME, ZHIDDEN, ZISARCHIVED) "
        "VALUES (?, ?, ?, 0, ?)",
        [
            (1, "15550101@s.whatsapp.net", "Active", 0),
            (2, "15550102@s.whatsapp.net", "Archived", 1),
        ],
    )
    wa_conn.executemany(
        "INSERT INTO ZWAMESSAGE (Z_PK, ZCHATSESSION, ZISFROMME, ZMESSAGEDATE, ZTEXT, ZMESSAGETYPE) "
        "VALUES (?, ?, 0, ?, ?, 0)",
        [
            (1, 1, 720000000, "Hello active"),
            (2, 2, 720000010, "Hello archived"),
        ],
    )
    wa_conn.commit()
    wa_conn.close()
    make_archive_db(tmp_path / ".wa_media_archiver.db").close()

    app = viewer.create_app(tmp_path, rescan=False)
    app.config["TESTING"] = True
    with app.test_client() as client:
        all_ov = client.get("/api/global-stats/overview?include_archived=1").get_json()
        assert all_ov["total_chats"] == 2
        assert all_ov["archived_chats"] == 1
        assert all_ov["total_messages"] == 2

        act_ov = client.get("/api/global-stats/overview?include_archived=0").get_json()
        assert act_ov["total_chats"] == 1
        assert act_ov["archived_chats"] == 0
        assert act_ov["total_messages"] == 1


def test_fts5_punctuation_search_never_400(tmp_path):
    """Punctuation-heavy FTS5 queries never return HTTP 400 and match expected messages."""
    wa_conn = make_android_db(tmp_path / "msgstore.db")
    arch_conn = make_archive_db(tmp_path / ".wa_media_archiver.db")
    seed_android_db(wa_conn, arch_conn)
    wa_conn.executemany(
        "INSERT INTO message (_id, chat_row_id, from_me, key_id, timestamp, message_type, text_data) "
        "VALUES (?, 10, 0, ?, ?, 0, ?)",
        [
            (2, "K2", 1700000005000, "Learning C++ and foo-bar today?"),
            (3, "K3", 1700000006000, "Email me at alice@example.com for $100"),
        ],
    )
    wa_conn.commit()
    wa_conn.close()
    arch_conn.close()

    app = viewer.create_app(tmp_path, rescan=False)
    app.config["TESTING"] = True
    with app.test_client() as client:
        client.get("/api/messages?chat_id=123456789&chat_type=contact")
        deadline = time.time() + 5
        while time.time() < deadline:
            if (
                client.get("/api/chat-index-status?chat_id=123456789&chat_type=contact").get_json()[
                    "status"
                ]
                == "done"
            ):
                break
            time.sleep(0.05)

        for q, expected_ids in [
            ("C++", [2]),
            ("foo-bar", [2]),
            ("today?", [2]),
            ("alice@example.com", [3]),
            ("(Learning)", [2]),
            ('"unclosed', []),
            ("***", []),
            ("Learn*", [2]),
            ("baz:qux", []),
            ("$100", [3]),
            ("???", []),
        ]:
            resp = client.get("/api/search", query_string={"q": q})
            assert resp.status_code == 200, f"Failed for {q!r}: {resp.get_data(as_text=True)}"
            got_ids = [r["msg_id"] for r in resp.get_json()["results"]]
            assert got_ids == expected_ids, f"Unexpected results for {q!r}: {got_ids}"


def test_stats_fingerprint_wal_and_contacts_generation(tmp_path):
    """get_source_fingerprint() tracks WAL changes and contacts_generation invalidation."""
    wa_conn = make_android_db(tmp_path / "msgstore.db")
    arch_conn = make_archive_db(tmp_path / ".wa_media_archiver.db")
    seed_android_db(wa_conn, arch_conn)
    wa_conn.close()
    arch_conn.close()

    app = viewer.create_app(tmp_path, rescan=False)
    ctx = app.extensions["viewer"]
    fp1 = ctx.get_source_fingerprint()
    ctx.invalidate_contacts_cache()
    fp2 = ctx.get_source_fingerprint()
    assert fp1 != fp2

    wal_path = tmp_path / "msgstore.db-wal"
    wal_path.write_bytes(b"12345678")
    fp3 = ctx.get_source_fingerprint()
    assert fp3 != fp2


def test_recent_messages_persists_forwarded_flags_and_v9_migration(tmp_path):
    """open_and_migrate_archive_db bumps v8->v9 and recent_messages preserves forwarded flags."""
    wa_dir = tmp_path / "Whatsapp Databases"
    wa_dir.mkdir(parents=True, exist_ok=True)
    wa_path = wa_dir / "msgstore.db"
    arch_path = tmp_path / ".wa_media_archiver.db"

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
    wa_conn.execute(
        "INSERT INTO message (_id, chat_row_id, from_me, key_id, sender_jid_row_id, timestamp, message_type, text_data, origination_flags) "
        "VALUES (10, 1, 0, 'K10', 0, 1000, 0, 'Normal', 0)"
    )
    wa_conn.execute(
        "INSERT INTO message (_id, chat_row_id, from_me, key_id, sender_jid_row_id, timestamp, message_type, text_data, origination_flags) "
        "VALUES (11, 1, 0, 'K11', 0, 2000, 0, 'Freq Fwd', 1)"
    )
    wa_conn.execute("INSERT INTO message_forwarded VALUES (11, 127, 0)")
    wa_conn.commit()
    wa_conn.close()

    arch_conn = make_archive_db(arch_path)
    arch_conn.execute("PRAGMA user_version = 8")
    arch_conn.execute(
        "INSERT INTO contacts (number, display_name, folder) VALUES ('15550101', 'Alice', 'Alice (+15550101)')"
    )
    arch_conn.commit()
    arch_conn.close()

    migrated, _cleared = open_and_migrate_archive_db(arch_path, False, False, False)
    try:
        assert migrated.execute("PRAGMA user_version").fetchone()[0] == 11
        cols = {r[1] for r in migrated.execute("PRAGMA table_info(recent_messages)").fetchall()}
        assert {"is_forwarded", "is_frequently_forwarded"} <= cols
    finally:
        migrated.close()

    app = viewer.create_app(tmp_path, rescan=False)
    app.config["TESTING"] = True
    with app.test_client() as client:
        # First call hits live WA DB and spawns background backfill into recent_messages
        resp1 = client.get("/api/messages?chat_id=15550101&chat_type=contact&limit=50")
        assert resp1.status_code == 200

        deadline = time.time() + 5
        while time.time() < deadline:
            with sqlite3.connect(str(arch_path)) as ac:
                cnt = ac.execute("SELECT COUNT(*) FROM recent_messages").fetchone()[0]
                if cnt >= 2:
                    break
            time.sleep(0.05)

        # Second call serves directly from recent_messages
        resp2 = client.get("/api/messages?chat_id=15550101&chat_type=contact&limit=50")
        assert resp2.status_code == 200
        by_id = {m["msg_id"]: m for m in resp2.get_json()}
        assert by_id[10]["is_forwarded"] == 0
        assert by_id[10]["is_frequently_forwarded"] == 0
        assert by_id[11]["is_forwarded"] == 1
        assert by_id[11]["is_frequently_forwarded"] == 1


def test_contacts_apply_preserved_db_in_whatsapp_databases_and_error_cases(tmp_path):
    """contacts.py updates preserved_messages.db in Whatsapp Databases/, rejects [null], invalidates on downstream error, and handles csv.Error."""
    wa_dir = tmp_path / "Whatsapp Databases"
    wa_dir.mkdir(parents=True, exist_ok=True)
    wa_conn = make_android_db(wa_dir / "msgstore.db")
    wa_conn.execute(
        "INSERT INTO jid (_id, user, raw_string) VALUES (1, '15550101', '15550101@s.whatsapp.net')"
    )
    wa_conn.execute(
        "INSERT INTO chat (_id, jid_row_id, hidden, sort_timestamp) VALUES (1, 1, 0, 1000)"
    )
    wa_conn.commit()
    wa_conn.close()

    arch_conn = make_archive_db(tmp_path / ".wa_media_archiver.db")
    arch_conn.execute(
        "INSERT INTO contacts (number, folder, display_name) VALUES ('15550101', '15550101', '')"
    )
    arch_conn.commit()
    arch_conn.close()

    (tmp_path / "Contacts" / "15550101").mkdir(parents=True, exist_ok=True)
    pres_path = wa_dir / "preserved_messages.db"
    pres_conn = sqlite3.connect(str(pres_path))
    pres_conn.execute(
        "CREATE TABLE preserved_messages (msg_id INTEGER PRIMARY KEY, chat_id TEXT, chat_type TEXT, "
        "timestamp_ms INTEGER, sender TEXT, from_me INTEGER, text_body TEXT, media_type TEXT, archive_path TEXT)"
    )
    pres_conn.execute(
        "INSERT INTO preserved_messages VALUES (1, '15550101', 'contact', 1000, 'Unknown', 0, 'hi', 'image', 'Contacts/15550101/IMG.jpg')"
    )
    pres_conn.commit()
    pres_conn.close()

    app = viewer.create_app(tmp_path, rescan=False)
    app.config["TESTING"] = True
    ctx = app.extensions["viewer"]

    with app.test_client() as client:
        # Reject [null] cleanly with HTTP 400
        r_null1 = client.post("/api/contacts/preview-update", json={"updates": [None]})
        assert r_null1.status_code == 400
        r_null2 = client.post("/api/contacts/apply", json={"confirmed": True, "updates": [None]})
        assert r_null2.status_code == 400

        # Malformed CSV (exceeds field_size_limit -> csv.Error) returns HTTP 400 instead of 500
        oversized_csv = b"Name,Phone\nAlice," + (b"1" * 128) + b"\n"
        prev_csv_limit = csv.field_size_limit(64)
        try:
            with patch.object(contacts_io, "_CSV_FIELD_SIZE_LIMIT", 64):
                with pytest.raises(ValueError, match="Invalid CSV file"):
                    contacts_io.parse_csv(oversized_csv)

                r_csv = client.post(
                    "/api/contacts/import/parse",
                    data={"file": (io.BytesIO(oversized_csv), "bad.csv")},
                    content_type="multipart/form-data",
                )
                assert r_csv.status_code == 400
        finally:
            csv.field_size_limit(prev_csv_limit)

        # Apply rename updates preserved_messages.db inside Whatsapp Databases/
        r_apply = client.post(
            "/api/contacts/apply",
            json={
                "confirmed": True,
                "updates": [{"number": "15550101", "new_display_name": "Alice"}],
            },
        )
        assert r_apply.status_code == 200
        with sqlite3.connect(str(pres_path)) as pc:
            ap = pc.execute(
                "SELECT archive_path FROM preserved_messages WHERE msg_id = 1"
            ).fetchone()[0]
        assert ap.startswith("Contacts/Alice")

        # Simulate downstream error after archive_conn.commit(): contacts cache must still invalidate
        gen_before = ctx.contacts_generation
        fake_pres = type(
            "FailConn",
            (),
            {
                "execute": lambda *a, **kw: None,
                "commit": lambda *a, **kw: (_ for _ in ()).throw(
                    sqlite3.OperationalError("disk full")
                ),
                "rollback": lambda *a, **kw: None,
                "close": lambda *a, **kw: None,
            },
        )()
        with patch(
            "wab_viewer.routes.contacts._open_optional_rw_db", side_effect=[fake_pres, None]
        ):
            r_err = client.post(
                "/api/contacts/apply",
                json={
                    "confirmed": True,
                    "updates": [{"number": "15550101", "new_display_name": "Alice Two"}],
                },
            )
        assert r_err.status_code == 500
        assert ctx.contacts_generation > gen_before


def test_ios_hidden_community_root_and_storage_member_attribution(tmp_path):
    """Hidden iOS Community roots appear in /api/chats and group storage attributes ZWAGROUPMEMBER senders."""
    wa_conn = make_ios_db(tmp_path / "ChatStorage.sqlite")
    wa_conn.execute("ALTER TABLE ZWACHATSESSION ADD COLUMN ZSESSIONTYPE INTEGER DEFAULT 0")

    root_jid = "120363000000000200@g.us"
    sub_jid = "120363000000000201@g.us"
    root_lmt = base64.b64encode(
        _pb_bytes(10, _pb_bytes(1, sub_jid.encode()) + _pb_bytes(2, b"Subgroup"))
        + _pb_varint(131, 1)
    ).decode("ascii")
    child_lmt = base64.b64encode(
        _pb_bytes(10, _pb_bytes(1, root_jid.encode())) + _pb_varint(131, 2)
    ).decode("ascii")

    wa_conn.executemany(
        "INSERT INTO ZWAGROUPINFO (Z_PK, ZCREATIONDATE) VALUES (?, 700000000.0)", [(1,), (2,)]
    )
    wa_conn.executemany(
        "INSERT INTO ZWACHATSESSION (Z_PK, ZCONTACTJID, ZPARTNERNAME, ZGROUPINFO, ZHIDDEN, ZSESSIONTYPE, ZLASTMESSAGETEXT) "
        "VALUES (?, ?, ?, ?, ?, ?, ?)",
        [
            (10, root_jid, "Hidden Community", 1, 1, 4, root_lmt),
            (11, sub_jid, "Subgroup", 2, 0, 1, child_lmt),
        ],
    )
    wa_conn.execute(
        "INSERT INTO ZWAGROUPMEMBER (Z_PK, ZCHATSESSION, ZMEMBERJID, ZCONTACTNAME, ZISACTIVE) "
        "VALUES (1, 11, '15550101@s.whatsapp.net', 'Alice', 1)"
    )
    wa_conn.execute("ALTER TABLE ZWAMEDIAITEM ADD COLUMN ZFILESIZE INTEGER DEFAULT 0")
    wa_conn.execute(
        "INSERT INTO ZWAMEDIAITEM (Z_PK, ZMEDIALOCALPATH, ZFILESIZE) VALUES (1, 'Media/IMG.jpg', 50000)"
    )
    wa_conn.execute(
        "INSERT INTO ZWAMESSAGE (Z_PK, ZCHATSESSION, ZISFROMME, ZFROMJID, ZGROUPMEMBER, ZMEDIAITEM, ZMESSAGEDATE, ZMESSAGETYPE) "
        "VALUES (1, 11, 0, ?, 1, 1, 720000000, 1)",
        (sub_jid,),
    )
    wa_conn.commit()
    wa_conn.close()

    arch_conn = make_archive_db(tmp_path / ".wa_media_archiver.db")
    arch_conn.execute(
        "INSERT INTO contacts (number, folder, display_name) VALUES ('15550101', 'Alice', 'Alice')"
    )
    arch_conn.commit()
    arch_conn.close()

    app = viewer.create_app(tmp_path, rescan=False)
    app.config["TESTING"] = True
    with app.test_client() as client:
        chats = client.get("/api/chats").get_json()
        by_id = {c["id"]: c for c in chats}
        assert "10" in by_id
        assert by_id["10"]["group_type"] == 1
        assert by_id["11"]["community_id"] == "10"

        stg = client.get("/api/chat-stats/11/storage?chat_type=group").get_json()
        assert len(stg["top_contributors"]) == 1
        assert stg["top_contributors"][0]["name"] == "Alice"
        assert stg["top_contributors"][0]["bytes"] == 50000


def test_stats_ptv_view_once_and_android_missed_calls(tmp_path):
    """PTV/view-once media types and Android missed call rules align across stats endpoints."""
    wa_conn = make_android_db(tmp_path / "msgstore.db")
    arch_conn = make_archive_db(tmp_path / ".wa_media_archiver.db")
    seed_android_db(wa_conn, arch_conn)
    wa_conn.execute(
        "CREATE TABLE IF NOT EXISTS call_log "
        "(_id INTEGER PRIMARY KEY, jid_row_id INTEGER, from_me INTEGER, video_call INTEGER, duration INTEGER, call_result INTEGER)"
    )
    # PTV (28) and view-once image (42)
    wa_conn.executemany(
        "INSERT INTO message (_id, chat_row_id, from_me, key_id, timestamp, message_type) VALUES (?, 10, 0, ?, ?, ?)",
        [(20, "K20", 1700000010000, 28), (21, "K21", 1700000020000, 42)],
    )
    wa_conn.execute("ALTER TABLE message_media ADD COLUMN file_size INTEGER DEFAULT 0")
    wa_conn.executemany(
        "INSERT INTO message_media (message_row_id, file_path, file_size, media_name) VALUES (?, ?, ?, ?)",
        [(20, "Media/PTV.mp4", 3000, "PTV.mp4"), (21, "Media/VO.jpg", 1500, "VO.jpg")],
    )
    # Calls: 1 missed (from_me=0, dur=0, res=5), 1 outgoing unanswered (from_me=1, dur=0, res=2 -> NOT missed), 1 answered (from_me=0, dur=15, res=2 -> NOT missed)
    wa_conn.executemany(
        "INSERT INTO call_log (_id, jid_row_id, from_me, video_call, duration, call_result) VALUES (?, 1, ?, 0, ?, ?)",
        [(1, 0, 0, 5), (2, 1, 0, 2), (3, 0, 15, 2)],
    )
    wa_conn.commit()
    wa_conn.close()
    arch_conn.close()

    app = viewer.create_app(tmp_path, rescan=False)
    app.config["TESTING"] = True
    with app.test_client() as client:
        ov = client.get("/api/global-stats/overview").get_json()
        assert ov["media_files"] == 2
        assert ov["calls"]["total"] == 3
        assert ov["calls"]["missed_count"] == 1

        stg = client.get("/api/global-stats/storage").get_json()
        types = {m["media_type"]: m for m in stg["by_media_type"]}
        assert types["video"]["count"] == 1
        assert types["view_once"]["count"] == 1

        c_stg = client.get("/api/chat-stats/123456789/storage?chat_type=contact").get_json()
        c_types = {m["media_type"]: m for m in c_stg["by_media_type"]}
        assert c_types["video"]["count"] == 1
        assert c_types["view_once"]["count"] == 1


def test_media_range_thumbnail_traversal_and_query_param_guards(tmp_path):
    """HTTP Range suffix/416, api_thumbnail path traversal, and invalid/negative integer params."""
    wa_conn = make_ios_db(tmp_path / "ChatStorage.sqlite")
    wa_conn.execute(
        "INSERT INTO ZWACHATSESSION (Z_PK, ZCONTACTJID, ZPARTNERNAME, ZHIDDEN) "
        "VALUES (1, '15550101@s.whatsapp.net', 'Alice', 0)"
    )
    wa_conn.execute("ALTER TABLE ZWAMEDIAITEM ADD COLUMN ZTHUMBNAILLOCALPATH TEXT")
    wa_conn.execute(
        "INSERT INTO ZWAMEDIAITEM (Z_PK, ZTHUMBNAILLOCALPATH) VALUES (1, '../../outside_secret.txt')"
    )
    wa_conn.execute(
        "INSERT INTO ZWAMESSAGE (Z_PK, ZCHATSESSION, ZISFROMME, ZMEDIAITEM, ZMESSAGEDATE, ZTEXT, ZMESSAGETYPE) "
        "VALUES (1, 1, 0, 1, 720000000, 'Hi', 1)"
    )
    wa_conn.commit()
    wa_conn.close()
    make_archive_db(tmp_path / ".wa_media_archiver.db").close()

    outside = tmp_path.parent / "outside_secret.txt"
    outside.write_bytes(b"SECRET")
    try:
        (tmp_path / "sample.bin").write_bytes(b"0123456789abcdef")
        (tmp_path / "empty.bin").write_bytes(b"")

        app = viewer.create_app(tmp_path, rescan=False)
        app.config["TESTING"] = True
        with app.test_client() as client:
            # Suffix range
            r_suf = client.get("/media/sample.bin", headers={"Range": "bytes=-4"})
            assert r_suf.status_code == 206
            assert r_suf.data == b"cdef"
            assert r_suf.headers["Content-Range"] == "bytes 12-15/16"

            # Clamped end
            r_clamp = client.get("/media/sample.bin", headers={"Range": "bytes=12-999"})
            assert r_clamp.status_code == 206
            assert r_clamp.data == b"cdef"
            assert r_clamp.headers["Content-Range"] == "bytes 12-15/16"

            # Out-of-range / invalid / empty file -> 416
            assert (
                client.get("/media/sample.bin", headers={"Range": "bytes=99-100"}).status_code
                == 416
            )
            assert client.get("/media/sample.bin", headers={"Range": "bytes=-"}).status_code == 416
            assert client.get("/media/empty.bin", headers={"Range": "bytes=0-0"}).status_code == 416

            # api_thumbnail must never read outside output_root
            r_thumb = client.get("/api/thumbnail/1")
            assert r_thumb.status_code == 404

            # Invalid/negative integer query params must not raise 500 or return unbounded rows
            assert (
                client.get("/api/media?chat_id=1&chat_type=contact&before=abc").status_code == 200
            )
            assert (
                client.get(
                    "/api/media/links?chat_id=1&chat_type=contact&before=abc&limit=-5"
                ).status_code
                == 200
            )
            assert (
                client.get("/api/messages?chat_id=1&chat_type=contact&limit=abc").status_code == 200
            )
            assert (
                client.get("/api/messages?chat_id=1&chat_type=contact&limit=-5").status_code == 200
            )
            assert (
                client.get(
                    "/api/messages/at?chat_id=1&chat_type=contact&ts=1700000000000&limit=-5"
                ).status_code
                == 200
            )
    finally:
        outside.unlink(missing_ok=True)


def test_ios_max_date_guard_and_business_badge_from_event(tmp_path):
    """iOS MAX date ignores <= 0 timestamps and /api/chats detects business badge from group event."""
    wa_conn = make_ios_db(tmp_path / "ChatStorage.sqlite")
    wa_conn.execute(
        "INSERT INTO ZWACHATSESSION (Z_PK, ZCONTACTJID, ZPARTNERNAME, ZHIDDEN) "
        "VALUES (1, '15550109@s.whatsapp.net', 'Biz Account', 0)"
    )
    # Messages with ZMESSAGEDATE <= 0 (must be ignored by MIN/MAX) and a business event
    wa_conn.execute(
        "INSERT INTO ZWAMESSAGE (Z_PK, ZCHATSESSION, ZISFROMME, ZMESSAGEDATE, ZTEXT, ZMESSAGETYPE, ZGROUPEVENTTYPE) "
        "VALUES (1, 1, 0, 0, ?, 6, 38)",
        (json.dumps({"verified_biz_name": "Acme Corp"}),),
    )
    wa_conn.execute(
        "INSERT INTO ZWAMESSAGE (Z_PK, ZCHATSESSION, ZISFROMME, ZMESSAGEDATE, ZTEXT, ZMESSAGETYPE) "
        "VALUES (2, 1, 0, -1, 'Hello', 0)"
    )
    wa_conn.commit()
    wa_conn.close()
    make_archive_db(tmp_path / ".wa_media_archiver.db").close()

    app = viewer.create_app(tmp_path, rescan=False)
    app.config["TESTING"] = True
    with app.test_client() as client:
        chats = client.get("/api/chats").get_json()
        assert len(chats) == 1
        assert chats[0]["is_business"] is True
        assert chats[0]["business_name"] == "Acme Corp"

        glb = client.get("/api/global-stats/overview").get_json()
        assert glb["min_ts_ms"] is None
        assert glb["max_ts_ms"] is None

        cht = client.get("/api/chat-stats/1/overview?chat_type=contact").get_json()
        assert cht["first_ts_ms"] is None
        assert cht["last_ts_ms"] is None
