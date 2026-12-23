"""Tests for Phase 4: Communities & Group Hierarchies."""

from __future__ import annotations

import base64

from tests.conftest import make_android_db, make_archive_db, make_ios_db
from tests.fixtures.protobuf_factory import encode_varint
from wab_viewer import main as viewer


def _pb_varint(field_num: int, val: int) -> bytes:
    return encode_varint((field_num << 3) | 0) + encode_varint(val)


def _pb_bytes(field_num: int, payload: bytes) -> bytes:
    return encode_varint((field_num << 3) | 2) + encode_varint(len(payload)) + payload


def _setup_app(tmp_path):
    app = viewer.create_app(tmp_path)
    app.config["TESTING"] = True
    return app.test_client()


def test_android_community_hierarchy_and_unjoined_subgroups(tmp_path):
    db_dir = tmp_path / "Whatsapp Databases"
    db_dir.mkdir(parents=True, exist_ok=True)
    wa_path = db_dir / "msgstore.db"
    archive_path = tmp_path / ".wa_media_archiver.db"

    conn = make_android_db(wa_path)
    conn.execute("ALTER TABLE chat ADD COLUMN group_type INTEGER DEFAULT 0")
    conn.execute(
        "CREATE TABLE message_system (message_row_id INTEGER PRIMARY KEY, action_type INTEGER)"
    )
    conn.execute(
        "CREATE TABLE message_system_with_group_nodes ("
        "message_row_id INTEGER, group_jid_row_id INTEGER, "
        "group_node_type INTEGER, group_subject TEXT, version INTEGER)"
    )
    conn.execute(
        "CREATE TABLE parent_group_participants ("
        "parent_group_jid_row_id INTEGER, user_jid_row_id INTEGER)"
    )

    # JIDs: 100 = Community root, 101 = Announcements, 102 = Joined sub-group,
    #       103 = Unjoined named sub-group, 104 = Unjoined nameless sub-group,
    #       201/202 = Participants
    conn.executemany(
        "INSERT INTO jid (_id, user, raw_string) VALUES (?, ?, ?)",
        [
            (100, "120363000000000100", "120363000000000100@g.us"),
            (101, "120363000000000101", "120363000000000101@g.us"),
            (102, "120363000000000102", "120363000000000102@g.us"),
            (103, "120363000000000103", "120363000000000103@g.us"),
            (104, "120363000000000104", "120363000000000104@g.us"),
            (105, "120363000000000105", "120363000000000105@g.us"),
        ],
    )
    conn.executemany(
        "INSERT INTO jid (_id, user, raw_string) VALUES (?, ?, ?)",
        [
            (201, "15550101", "15550101@s.whatsapp.net"),
            (202, "15550102", "15550102@s.whatsapp.net"),
        ],
    )

    # Chats: 1 = Community root (0 user messages), 2 = Announcements (raw 3), 3 = Joined sub-group (raw 2)
    conn.executemany(
        "INSERT INTO chat (_id, jid_row_id, hidden, subject, sort_timestamp, group_type) "
        "VALUES (?, ?, 0, ?, ?, ?)",
        [
            (1, 100, "Oakwood Hub", 1000, 1),
            (2, 101, "Announcements", 3000, 3),
            (3, 102, "Running Club", 2000, 2),
        ],
    )

    # Community root system messages (description + group nodes)
    conn.executemany(
        "INSERT INTO message (_id, chat_row_id, from_me, key_id, sender_jid_row_id, timestamp, message_type, text_data) "
        "VALUES (?, ?, 0, ?, 0, ?, ?, ?)",
        [
            (10, 1, "K10", 1000, 7, "Official neighborhood community."),
            (11, 1, "K11", 1100, 7, ""),
            (111, 1, "K111", 1150, 7, ""),
            (12, 2, "K12", 1200, 7, ""),
            (13, 2, "K13", 3000, 0, "Street sweeping tomorrow"),
            (14, 3, "K14", 1300, 7, ""),
            (15, 3, "K15", 2000, 0, "Saturday 5K?"),
        ],
    )
    conn.execute("INSERT INTO message_system (message_row_id, action_type) VALUES (10, 27)")
    conn.execute("INSERT INTO message_system (message_row_id, action_type) VALUES (11, 110)")
    conn.execute("INSERT INTO message_system (message_row_id, action_type) VALUES (111, 111)")
    conn.executemany(
        "INSERT INTO message_system_with_group_nodes "
        "(message_row_id, group_jid_row_id, group_node_type, group_subject, version) "
        "VALUES (?, ?, ?, ?, 1)",
        [
            (11, 100, 1, "Oakwood Hub"),
            (11, 101, 2, "Announcements"),
            (11, 102, 2, "Running Club"),
            (11, 103, 2, "Gardening Club"),
            (11, 104, 2, ""),  # Nameless unjoined node must be skipped
            (11, 105, 2, "Removed Club"),
            (111, 105, 2, "Removed Club"),  # Unlinked later via action_type 111
            (12, 100, 1, "Oakwood Hub"),
            (14, 100, 1, "Oakwood Hub"),
        ],
    )
    conn.executemany(
        "INSERT INTO parent_group_participants (parent_group_jid_row_id, user_jid_row_id) "
        "VALUES (?, ?)",
        [(100, 201), (100, 202)],
    )
    conn.commit()
    conn.close()

    arch_conn = make_archive_db(archive_path)
    arch_conn.commit()
    arch_conn.close()

    client = _setup_app(tmp_path)

    chats_resp = client.get("/api/chats")
    assert chats_resp.status_code == 200
    chats = chats_resp.get_json()
    by_name = {c["display_name"]: c for c in chats}

    assert "Oakwood Hub" in by_name
    assert by_name["Oakwood Hub"]["group_type"] == 1
    assert by_name["Oakwood Hub"]["is_joined"] is True
    assert by_name["Oakwood Hub"]["community_member_count"] == 2

    assert by_name["Announcements"]["group_type"] == 2
    assert by_name["Announcements"]["community_id"] == "1"
    assert by_name["Announcements"]["community_name"] == "Oakwood Hub"
    assert by_name["Announcements"]["is_joined"] is True

    assert by_name["Running Club"]["group_type"] == 3
    assert by_name["Running Club"]["community_id"] == "1"
    assert by_name["Running Club"]["is_joined"] is True

    assert "Gardening Club" in by_name
    assert by_name["Gardening Club"]["group_type"] == 3
    assert by_name["Gardening Club"]["community_id"] == "1"
    assert by_name["Gardening Club"]["is_joined"] is False

    # Nameless unjoined node (104) and removed sub-group (105) must not appear
    assert not any("104" in str(c["id"]) for c in chats)
    assert "Removed Club" not in by_name

    info_resp = client.get("/api/chat-info?chat_id=3&chat_type=group")
    assert info_resp.status_code == 200
    info = info_resp.get_json()
    assert info["community"] is not None
    assert info["community"]["id"] == "1"
    assert info["community"]["name"] == "Oakwood Hub"
    assert info["community"]["description"] == "Official neighborhood community."
    siblings = info["community"]["siblings"]
    assert [s["name"] for s in siblings] == ["Announcements", "Running Club", "Gardening Club"]
    assert siblings[0]["group_type"] == 2
    assert siblings[2]["is_joined"] is False


def test_android_virtual_community_root_for_orphaned_subgroup(tmp_path):
    db_dir = tmp_path / "Whatsapp Databases"
    db_dir.mkdir(parents=True, exist_ok=True)
    wa_path = db_dir / "msgstore.db"
    archive_path = tmp_path / ".wa_media_archiver.db"

    conn = make_android_db(wa_path)
    conn.execute("ALTER TABLE chat ADD COLUMN group_type INTEGER DEFAULT 0")
    conn.execute(
        "CREATE TABLE message_system (message_row_id INTEGER PRIMARY KEY, action_type INTEGER)"
    )
    conn.execute(
        "CREATE TABLE message_system_group_with_parent ("
        "message_row_id INTEGER, linked_parent_group_name TEXT)"
    )
    conn.execute(
        "INSERT INTO jid (_id, user, raw_string) "
        "VALUES (10, '120363000000000010', '120363000000000010@g.us')"
    )
    conn.execute(
        "INSERT INTO chat (_id, jid_row_id, hidden, subject, sort_timestamp, group_type) "
        "VALUES (5, 10, 0, 'Design Guild', 4000, 3)"
    )
    conn.execute(
        "INSERT INTO message (_id, chat_row_id, from_me, key_id, sender_jid_row_id, timestamp, message_type, text_data) "
        "VALUES (50, 5, 0, 'K50', 0, 4000, 0, 'Hello guild')"
    )
    conn.execute(
        "INSERT INTO message (_id, chat_row_id, from_me, key_id, sender_jid_row_id, timestamp, message_type, text_data) "
        "VALUES (51, 5, 0, 'K51', 0, 3500, 7, '')"
    )
    conn.execute(
        "INSERT INTO message_system_group_with_parent (message_row_id, linked_parent_group_name) "
        "VALUES (51, 'Product Org')"
    )
    conn.commit()
    conn.close()

    arch_conn = make_archive_db(archive_path)
    arch_conn.commit()
    arch_conn.close()

    client = _setup_app(tmp_path)
    chats = client.get("/api/chats").get_json()
    roots = [c for c in chats if c["group_type"] == 1]
    assert len(roots) == 1
    assert roots[0]["display_name"] == "Product Org"
    assert roots[0]["is_virtual"] is True

    guild = next(c for c in chats if c["display_name"] == "Design Guild")
    assert guild["community_id"] == roots[0]["id"]
    assert guild["community_name"] == "Product Org"


def test_ios_graceful_community_fallback(tmp_path):
    db_dir = tmp_path / "Whatsapp Databases"
    db_dir.mkdir(parents=True, exist_ok=True)
    wa_path = db_dir / "ChatStorage.sqlite"
    archive_path = tmp_path / ".wa_media_archiver.db"

    conn = make_ios_db(wa_path)
    conn.execute("INSERT INTO ZWAGROUPINFO (Z_PK, ZCREATIONDATE) VALUES (1, 700000000.0)")
    conn.execute(
        "INSERT INTO ZWACHATSESSION (Z_PK, ZCONTACTJID, ZPARTNERNAME, ZGROUPINFO, ZHIDDEN) "
        "VALUES (1, '120363000000000001@g.us', 'Book Club', 1, 0)"
    )
    conn.execute(
        "INSERT INTO ZWAMESSAGE (Z_PK, ZCHATSESSION, ZISFROMME, ZMESSAGEDATE, ZMESSAGETYPE, ZTEXT) "
        "VALUES (10, 1, 0, 700000100.0, 0, 'Next book?')"
    )
    conn.commit()
    conn.close()

    arch_conn = make_archive_db(archive_path)
    arch_conn.commit()
    arch_conn.close()

    client = _setup_app(tmp_path)
    chats = client.get("/api/chats").get_json()
    assert len(chats) == 1
    assert chats[0]["group_type"] == 0
    assert chats[0]["community_id"] is None
    assert chats[0]["is_joined"] is True

    info = client.get("/api/chat-info?chat_id=1&chat_type=group").get_json()
    assert info["community"] is None


def test_ios_community_hierarchy_and_unjoined_subgroups(tmp_path):
    db_dir = tmp_path / "Whatsapp Databases"
    db_dir.mkdir(parents=True, exist_ok=True)
    wa_path = db_dir / "ChatStorage.sqlite"
    archive_path = tmp_path / ".wa_media_archiver.db"

    conn = make_ios_db(wa_path)
    conn.execute("ALTER TABLE ZWACHATSESSION ADD COLUMN ZSESSIONTYPE INTEGER DEFAULT 0")
    conn.execute("ALTER TABLE ZWAGROUPINFO ADD COLUMN ZPICTUREID TEXT")

    root_jid = "120363000000000100@g.us"
    ann_jid = "120363000000000101@g.us"
    sub_jid = "120363000000000102@g.us"
    unjoined_jid = "120363000000000103@g.us"

    root_lmt = base64.b64encode(
        _pb_bytes(
            10, _pb_bytes(1, ann_jid.encode()) + _pb_bytes(2, b"Announcements") + _pb_varint(4, 1)
        )
        + _pb_bytes(10, _pb_bytes(1, sub_jid.encode()) + _pb_bytes(2, b"Running Club"))
        + _pb_bytes(10, _pb_bytes(1, unjoined_jid.encode()) + _pb_bytes(2, b"Gardening Club"))
        + _pb_bytes(10, _pb_bytes(1, b"120363000000000104@g.us"))  # nameless unjoined
        + _pb_varint(131, 1)
    ).decode("ascii")
    child_lmt = base64.b64encode(
        _pb_bytes(10, _pb_bytes(1, root_jid.encode())) + _pb_varint(131, 2)
    ).decode("ascii")
    pic_blob = "+" + base64.b64encode(_pb_bytes(1, _pb_bytes(3, b"iOS Community Desc"))).decode(
        "ascii"
    )

    conn.executemany(
        "INSERT INTO ZWAGROUPINFO (Z_PK, ZCREATIONDATE, ZPICTUREID) VALUES (?, 700000000.0, ?)",
        [(1, pic_blob), (2, None), (3, None)],
    )
    conn.executemany(
        "INSERT INTO ZWACHATSESSION (Z_PK, ZCONTACTJID, ZPARTNERNAME, ZGROUPINFO, ZHIDDEN, ZSESSIONTYPE, ZLASTMESSAGETEXT) "
        "VALUES (?, ?, ?, ?, 0, ?, ?)",
        [
            (10, root_jid, "Oakwood iOS", 1, 4, root_lmt),
            (11, ann_jid, "Announcements", 2, 1, child_lmt),
            (12, sub_jid, "Running Club", 3, 1, child_lmt),
        ],
    )
    conn.executemany(
        "INSERT INTO ZWAMESSAGE (Z_PK, ZCHATSESSION, ZISFROMME, ZMESSAGEDATE, ZMESSAGETYPE, ZTEXT) "
        "VALUES (?, ?, 0, ?, 0, ?)",
        [
            (100, 11, 700000200.0, "Welcome announcement"),
            (101, 12, 700000100.0, "Saturday run?"),
        ],
    )
    conn.executemany(
        "INSERT INTO ZWAGROUPMEMBER (Z_PK, ZCHATSESSION, ZMEMBERJID, ZISACTIVE) VALUES (?, ?, ?, 1)",
        [
            (1, 10, "15550101@s.whatsapp.net"),
            (2, 11, "15550101@s.whatsapp.net"),
            (3, 11, "15550102@s.whatsapp.net"),
            (4, 12, "15550101@s.whatsapp.net"),
        ],
    )
    conn.commit()
    conn.close()

    arch_conn = make_archive_db(archive_path)
    arch_conn.commit()
    arch_conn.close()

    client = _setup_app(tmp_path)
    chats = client.get("/api/chats").get_json()
    by_name = {c["display_name"]: c for c in chats}

    assert by_name["Oakwood iOS"]["group_type"] == 1
    assert by_name["Oakwood iOS"]["community_member_count"] == 1
    assert by_name["Announcements"]["group_type"] == 2
    assert by_name["Announcements"]["community_id"] == "10"
    assert by_name["Announcements"]["member_count"] == 2
    assert by_name["Running Club"]["group_type"] == 3
    assert by_name["Running Club"]["community_id"] == "10"
    assert by_name["Gardening Club"]["group_type"] == 3
    assert by_name["Gardening Club"]["is_joined"] is False
    assert not any("104" in str(c["id"]) for c in chats)

    info = client.get("/api/chat-info?chat_id=12&chat_type=group").get_json()
    assert info["community"] is not None
    assert info["community"]["name"] == "Oakwood iOS"
    assert info["community"]["description"] == "iOS Community Desc"
    assert [s["name"] for s in info["community"]["siblings"]] == [
        "Announcements",
        "Running Club",
        "Gardening Club",
    ]


def test_android_unnamed_announcement_and_general_chat_normalization(tmp_path):
    """Android raw group_type=3 (NULL subject) maps to canonical 2 inheriting root name; 6 maps to 3."""
    db_dir = tmp_path / "Whatsapp Databases"
    db_dir.mkdir(parents=True, exist_ok=True)
    wa_path = db_dir / "msgstore.db"
    archive_path = tmp_path / ".wa_media_archiver.db"

    conn = make_android_db(wa_path)
    conn.execute("ALTER TABLE chat ADD COLUMN group_type INTEGER DEFAULT 0")
    conn.execute("ALTER TABLE jid ADD COLUMN server TEXT")
    conn.execute(
        "CREATE TABLE message_system (message_row_id INTEGER PRIMARY KEY, action_type INTEGER)"
    )
    conn.execute(
        "CREATE TABLE message_system_with_group_nodes ("
        "message_row_id INTEGER, group_jid_row_id INTEGER, "
        "group_node_type INTEGER, group_subject TEXT, version INTEGER)"
    )
    conn.executemany(
        "INSERT INTO jid (_id, user, server, raw_string) VALUES (?, ?, 'g.us', ?)",
        [
            (300, "120363000000000300", "120363000000000300@g.us"),
            (301, "120363000000000301", "120363000000000301@g.us"),
            (302, "120363000000000302", "120363000000000302@g.us"),
        ],
    )
    conn.executemany(
        "INSERT INTO chat (_id, jid_row_id, hidden, subject, sort_timestamp, group_type) "
        "VALUES (?, ?, 0, ?, ?, ?)",
        [
            (30, 300, "Community Test!", 1000, 1),
            (31, 301, None, 2000, 3),
            (32, 302, "General", 3000, 6),
        ],
    )
    conn.executemany(
        "INSERT INTO message (_id, chat_row_id, from_me, key_id, sender_jid_row_id, timestamp, message_type, text_data) "
        "VALUES (?, ?, 1, ?, 0, ?, ?, ?)",
        [
            (300, 30, "K300", 1000, 7, ""),
            (301, 31, "K301", 2000, 0, "Hello world!"),
            (302, 32, "K302", 3000, 0, "Welcome"),
        ],
    )
    conn.execute("INSERT INTO message_system (message_row_id, action_type) VALUES (300, 110)")
    conn.executemany(
        "INSERT INTO message_system_with_group_nodes "
        "(message_row_id, group_jid_row_id, group_node_type, group_subject, version) "
        "VALUES (?, ?, ?, ?, 0)",
        [
            (300, 301, 2, "Community Test!"),
            (300, 302, 2, "General"),
        ],
    )
    conn.commit()
    conn.close()

    arch_conn = make_archive_db(archive_path)
    arch_conn.commit()
    arch_conn.close()

    client = _setup_app(tmp_path)
    chats = client.get("/api/chats").get_json()
    by_id = {c["id"]: c for c in chats}

    assert by_id["30"]["group_type"] == 1
    assert by_id["31"]["group_type"] == 2
    assert by_id["31"]["display_name"] == "Community Test!"
    assert by_id["31"]["community_id"] == "30"
    assert by_id["32"]["group_type"] == 3
    assert by_id["32"]["display_name"] == "General"
    assert by_id["32"]["community_id"] == "30"


def test_android_unnamed_announcement_with_participants_inherits_community_name(tmp_path):
    """An unnamed Announcement Channel with participants must inherit its community name, not member names."""
    wa_path = tmp_path / "msgstore.db"
    archive_path = tmp_path / ".wa_media_archiver.db"
    conn = make_android_db(wa_path)
    conn.execute("ALTER TABLE jid ADD COLUMN server TEXT")
    conn.execute("ALTER TABLE chat ADD COLUMN group_type INTEGER DEFAULT 0")
    conn.execute(
        "CREATE TABLE subgroup_info (subgroup_raw_jid TEXT, subject TEXT, subject_ts INTEGER)"
    )
    conn.execute(
        "CREATE TABLE parent_group_participants ("
        "parent_group_jid_row_id INTEGER, user_jid_row_id INTEGER)"
    )
    conn.execute(
        "CREATE TABLE group_participant_user ("
        "group_jid_row_id INTEGER NOT NULL, user_jid_row_id INTEGER NOT NULL, rank INTEGER)"
    )
    conn.execute(
        "CREATE TABLE message_system (message_row_id INTEGER PRIMARY KEY, action_type INTEGER)"
    )
    conn.execute(
        "CREATE TABLE message_system_with_group_nodes ("
        "message_row_id INTEGER, group_jid_row_id INTEGER, "
        "group_node_type INTEGER, group_subject TEXT, version INTEGER)"
    )
    conn.executemany(
        "INSERT INTO jid (_id, user, server, raw_string) VALUES (?, ?, ?, ?)",
        [
            (400, "120363000000000400", "g.us", "120363000000000400@g.us"),
            (401, "120363000000000401", "g.us", "120363000000000401@g.us"),
            (410, "15550100410", "s.whatsapp.net", "15550100410@s.whatsapp.net"),
            (411, "15550100411", "s.whatsapp.net", "15550100411@s.whatsapp.net"),
        ],
    )
    conn.executemany(
        "INSERT INTO chat (_id, jid_row_id, hidden, subject, sort_timestamp, group_type) "
        "VALUES (?, ?, 0, ?, ?, ?)",
        [
            (40, 400, "Neighborhood Hub", 1000, 1),
            (41, 401, None, 2000, 3),  # raw 3 -> canonical 2 (Announcement Channel), subject NULL
        ],
    )
    conn.executemany(
        "INSERT INTO message (_id, chat_row_id, from_me, key_id, sender_jid_row_id, timestamp, message_type, text_data) "
        "VALUES (?, ?, 1, ?, 0, ?, ?, ?)",
        [
            (400, 40, "K400", 1000, 7, ""),
            (401, 41, "K401", 2000, 0, "Welcome announcement"),
        ],
    )
    conn.execute("INSERT INTO message_system (message_row_id, action_type) VALUES (400, 110)")
    conn.execute(
        "INSERT INTO message_system_with_group_nodes "
        "(message_row_id, group_jid_row_id, group_node_type, group_subject, version) "
        "VALUES (400, 401, 2, NULL, 0)"
    )
    conn.executemany(
        "INSERT INTO group_participant_user (group_jid_row_id, user_jid_row_id, rank) VALUES (?, ?, 0)",
        [(401, 410), (401, 411)],
    )
    conn.commit()
    conn.close()

    arch_conn = make_archive_db(archive_path)
    arch_conn.executemany(
        "INSERT INTO contacts (number, folder, display_name) VALUES (?, ?, ?)",
        [("15550100410", "Alice", "Alice"), ("15550100411", "Bob", "Bob")],
    )
    arch_conn.commit()
    arch_conn.close()

    client = _setup_app(tmp_path)
    chats = client.get("/api/chats").get_json()
    by_id = {c["id"]: c for c in chats}

    assert by_id["41"]["group_type"] == 2
    assert by_id["41"]["community_id"] == "40"
    assert by_id["41"]["display_name"] == "Neighborhood Hub"
