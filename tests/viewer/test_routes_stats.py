"""Tests for Global and Per-Chat Statistics endpoints and caching."""

from __future__ import annotations

import sqlite3

from tests.conftest import make_android_db, make_archive_db, make_ios_db, seed_android_db
from wab_viewer import main as viewer


def _seed_stats_android_db(tmp_path):
    wa_path = tmp_path / "msgstore.db"
    archive_path = tmp_path / ".wa_media_archiver.db"
    wa_conn = make_android_db(wa_path)
    archive_conn = make_archive_db(archive_path)
    seed_android_db(wa_conn, archive_conn)

    # 1:1 chat (chat_id=10 from seed_android_db) + add 2 more messages across 2 days (>6h apart)
    wa_conn.execute(
        "INSERT INTO message (_id, chat_row_id, from_me, sender_jid_row_id, timestamp, text_data, message_type) "
        "VALUES (3, 10, 1, NULL, 1700086400000, 'Next day hello world', 0)"
    )
    wa_conn.execute(
        "INSERT INTO message (_id, chat_row_id, from_me, sender_jid_row_id, timestamp, text_data, message_type) "
        "VALUES (4, 10, 0, 1, 1700086460000, 'Hi back', 0)"
    )

    # Group chat (chat_id=20)
    wa_conn.execute(
        "INSERT INTO jid (_id, user, raw_string) VALUES (2, '120363000000001', '120363000000001@g.us')"
    )
    wa_conn.execute(
        "INSERT INTO jid (_id, user, raw_string) VALUES (3, '15550100002', '15550100002@s.whatsapp.net')"
    )
    wa_conn.execute(
        "INSERT INTO chat (_id, jid_row_id, subject, hidden, sort_timestamp, display_message_row_id) "
        "VALUES (20, 2, 'Baking Club', 0, 1700086500000, 10)"
    )
    wa_conn.execute(
        "INSERT INTO message (_id, chat_row_id, from_me, sender_jid_row_id, timestamp, text_data, message_type) "
        "VALUES (10, 20, 0, 3, 1700086500000, 'Group msg 1', 0)"
    )
    wa_conn.execute(
        "INSERT INTO message (_id, chat_row_id, from_me, sender_jid_row_id, timestamp, text_data, message_type) "
        "VALUES (11, 20, 1, NULL, 1700086560000, 'Group msg 2', 0)"
    )
    wa_conn.execute("ALTER TABLE message_media ADD COLUMN file_size INTEGER")
    wa_conn.execute(
        "INSERT INTO message_media (message_row_id, file_path, file_size, media_name) "
        "VALUES (11, 'Media/WhatsApp Images/IMG-001.jpg', 2048000, 'IMG-001.jpg')"
    )
    wa_conn.execute("UPDATE message SET message_type = 1 WHERE _id = 11")

    archive_conn.execute(
        "INSERT INTO contacts (number, folder, display_name) VALUES ('15550100002', 'Bob', 'Bob')"
    )
    archive_conn.execute(
        "INSERT INTO groups (chat_row_id, folder, subject) VALUES ('20', 'Baking Club', 'Baking Club')"
    )
    wa_conn.commit()
    archive_conn.commit()
    wa_conn.close()
    archive_conn.close()


class TestStatsRoutes:
    def test_global_stats_tiered_endpoints_and_cache(self, tmp_path):
        _seed_stats_android_db(tmp_path)
        app = viewer.create_app(tmp_path, rescan=False)
        app.config["TESTING"] = True

        with app.test_client() as client:
            ov = client.get("/api/global-stats/overview").get_json()
            assert ov["total_messages"] >= 5
            assert ov["dm_chats"] >= 1
            assert ov["group_chats"] >= 1

            act = client.get("/api/global-stats/activity").get_json()
            assert len(act["yearly"]) >= 1
            assert len(act["top_chats_messages"]) >= 2
            assert len(act["top_chats_span"]) >= 1

            usr = client.get("/api/global-stats/users").get_json()
            assert any(u["name"] == "Bob" for u in usr["most_active_group_users"])
            assert not any(u["canonical_id"] == "__me__" for u in usr["most_active_group_users"])
            assert len(usr["most_active_contacts"]) >= 1

            stg = client.get("/api/global-stats/storage").get_json()
            assert any(
                m["media_type"] == "image" and m["logical_bytes"] == 2048000
                for m in stg["by_media_type"]
            )
            assert len(stg["heaviest_files"]) == 1
            assert stg["heaviest_files"][0]["filename"] == "IMG-001.jpg"
            assert stg["missing_files"] >= 1
            assert stg["expected_bytes"] == 2048000
            assert stg["archived_bytes"] == 0
            dist = stg["media_distribution"]
            assert dist["total_bytes"] == 2048000
            assert dist["total_count"] == 1
            assert dist["chat_count"] == 1
            assert len(dist["by_size"]) == 1
            assert dist["by_size"][0]["bytes"] == 2048000
            assert len(dist["by_count"]) == 1
            assert dist["by_count"][0]["file_count"] == 1

        # Verify stats_cache persisted in .wa_viewer.db
        ctx = app.extensions["viewer"]
        cached_rows = ctx.cache_conn.execute("SELECT cache_key FROM stats_cache").fetchall()
        keys = {r["cache_key"] for r in cached_rows}
        assert "global:overview:arch=1" in keys
        assert "global:storage_v4:arch=1" in keys

    def test_per_chat_stats_direct_and_group(self, tmp_path):
        _seed_stats_android_db(tmp_path)
        app = viewer.create_app(tmp_path, rescan=False)
        app.config["TESTING"] = True

        with app.test_client() as client:
            dm_ov = client.get("/api/chat-stats/10/overview?chat_type=contact").get_json()
            assert dm_ov["total_messages"] >= 3
            assert dm_ov["balance"] is not None
            assert dm_ov["balance"]["you_count"] >= 1
            assert dm_ov["balance"]["them_count"] >= 1

            dm_tl = client.get("/api/chat-stats/10/timeline?chat_type=contact").get_json()
            assert len(dm_tl["monthly"]) >= 1
            assert len(dm_tl["heatmap"]) == 7
            assert len(dm_tl["heatmap"][0]) == 24
            assert dm_tl["longest_streak_days"] >= 2
            assert dm_tl["starters"] is not None

            grp_ov = client.get("/api/chat-stats/20/overview?chat_type=group").get_json()
            assert grp_ov["total_messages"] == 2
            assert any(u["name"] == "Bob" for u in grp_ov["most_active_users"])
            assert grp_ov["participation"]["active_members"] == 2
            assert grp_ov["participation"]["total_members"] == 2

            grp_stg = client.get("/api/chat-stats/20/storage?chat_type=group").get_json()
            assert grp_stg["total_bytes"] == 2048000
            assert grp_stg["expected_bytes"] == 2048000
            assert grp_stg["archived_bytes"] == 0
            assert grp_stg["total_files"] == 1
            assert grp_stg["missing_files"] == 1

    def test_storage_archived_vs_expected_bytes(self, tmp_path):
        _seed_stats_android_db(tmp_path)
        wa_conn = sqlite3.connect(str(tmp_path / "msgstore.db"))
        archive_conn = sqlite3.connect(str(tmp_path / ".wa_media_archiver.db"))
        wa_conn.execute(
            "INSERT INTO message (_id, chat_row_id, from_me, sender_jid_row_id, timestamp, text_data, message_type) "
            "VALUES (12, 20, 1, NULL, 1700086600000, NULL, 3)"
        )
        wa_conn.execute(
            "INSERT INTO message_media (message_row_id, file_path, file_size, media_name) "
            "VALUES (12, 'Media/WhatsApp Video/VID-001.mp4', 5000000, 'VID-001.mp4')"
        )
        archive_conn.execute(
            "INSERT INTO archive_copies (original_path, archive_path) "
            "VALUES ('Media/WhatsApp Video/VID-001.mp4', 'Groups/Baking Club/VID-001.mp4')"
        )
        wa_conn.commit()
        archive_conn.commit()
        wa_conn.close()
        archive_conn.close()

        app = viewer.create_app(tmp_path, rescan=False)
        app.config["TESTING"] = True
        with app.test_client() as client:
            glb = client.get("/api/global-stats/storage").get_json()
            assert glb["archived_bytes"] == 5000000
            assert glb["expected_bytes"] == 7048000
            assert glb["missing_files"] >= 1

            cht = client.get("/api/chat-stats/20/storage?chat_type=group").get_json()
            assert cht["archived_bytes"] == 5000000
            assert cht["expected_bytes"] == 7048000
            assert cht["total_bytes"] == 7048000
            assert cht["missing_files"] == 1

    def test_chat_voice_duration_avg_and_median(self, tmp_path):
        _seed_stats_android_db(tmp_path)
        wa_conn = sqlite3.connect(str(tmp_path / "msgstore.db"))
        wa_conn.execute("ALTER TABLE message_media ADD COLUMN media_duration INTEGER")
        samples = [
            (100, 1, None, 10),
            (101, 1, None, 20),
            (102, 1, None, 90),
            (103, 0, 1, 30),
            (104, 0, 1, 50),
        ]
        for idx, from_me, sender_id, dur in samples:
            wa_conn.execute(
                "INSERT INTO message (_id, chat_row_id, from_me, sender_jid_row_id, timestamp, text_data, message_type) "
                "VALUES (?, 10, ?, ?, ?, NULL, 2)",
                (idx, from_me, sender_id, 1700090000000 + idx * 1000),
            )
            wa_conn.execute(
                "INSERT INTO message_media (message_row_id, file_path, file_size, media_duration) "
                "VALUES (?, ?, 1024, ?)",
                (idx, f"Media/WhatsApp Voice Notes/PTT-{idx}.opus", dur),
            )
        wa_conn.commit()
        wa_conn.close()

        app = viewer.create_app(tmp_path, rescan=False)
        app.config["TESTING"] = True
        with app.test_client() as client:
            ov = client.get("/api/chat-stats/10/overview?chat_type=contact").get_json()
            assert ov["voice_duration_s"] == 200
            assert ov["voice_avg_s"] == 40
            assert ov["voice_median_s"] == 30
            vb = ov["voice_breakdown"]
            assert vb["you"] == {"count": 3, "total_s": 120, "avg_s": 40, "median_s": 20}
            assert vb["them"] == {"count": 2, "total_s": 80, "avg_s": 40, "median_s": 40}

    def test_chat_calls_avg_and_median_duration(self, tmp_path):
        _seed_stats_android_db(tmp_path)
        wa_conn = sqlite3.connect(str(tmp_path / "msgstore.db"))
        wa_conn.execute(
            "CREATE TABLE IF NOT EXISTS call_log "
            "(_id INTEGER PRIMARY KEY, jid_row_id INTEGER, video_call INTEGER, duration INTEGER, call_result INTEGER)"
        )
        rows = [
            (1, 1, 0, 60, 5),
            (2, 1, 0, 120, 5),
            (3, 1, 0, 300, 5),
            (4, 1, 0, 0, 2),
            (5, 1, 1, 180, 5),
            (6, 1, 1, 420, 5),
        ]
        wa_conn.executemany(
            "INSERT INTO call_log (_id, jid_row_id, video_call, duration, call_result) VALUES (?, ?, ?, ?, ?)",
            rows,
        )
        wa_conn.commit()
        wa_conn.close()

        app = viewer.create_app(tmp_path, rescan=False)
        app.config["TESTING"] = True
        with app.test_client() as client:
            c = client.get("/api/chat-stats/10/overview?chat_type=contact").get_json()["calls"]
            assert c["voice_count"] == 4
            assert c["voice_duration_s"] == 480
            assert c["voice_avg_s"] == 160
            assert c["voice_median_s"] == 120
            assert c["video_count"] == 2
            assert c["video_duration_s"] == 600
            assert c["video_avg_s"] == 300
            assert c["video_median_s"] == 300

    def test_ios_stats_endpoints(self, tmp_path):
        wa_path = tmp_path / "ChatStorage.sqlite"
        archive_path = tmp_path / ".wa_media_archiver.db"
        wa_conn = make_ios_db(wa_path)
        archive_conn = make_archive_db(archive_path)

        wa_conn.execute(
            "INSERT INTO ZWACHATSESSION (Z_PK, ZCONTACTJID, ZPARTNERNAME, ZHIDDEN) "
            "VALUES (1, '15550100001@s.whatsapp.net', 'Alice', 0)"
        )
        wa_conn.execute(
            "INSERT INTO ZWAMEDIAITEM (Z_PK, ZMEDIALOCALPATH) VALUES (100, 'Media/photo.jpg')"
        )
        wa_conn.execute(
            "INSERT INTO ZWAMESSAGE (Z_PK, ZCHATSESSION, ZISFROMME, ZMESSAGEDATE, ZMESSAGETYPE, ZTEXT) "
            "VALUES (1, 1, 0, 720000000.0, 0, 'Hello iOS')"
        )
        wa_conn.execute(
            "INSERT INTO ZWAMESSAGE (Z_PK, ZCHATSESSION, ZISFROMME, ZMESSAGEDATE, ZMESSAGETYPE, ZMEDIAITEM, ZTEXT) "
            "VALUES (2, 1, 1, 720090000.0, 1, 100, 'Photo')"
        )
        wa_conn.commit()
        wa_conn.close()
        archive_conn.close()

        app = viewer.create_app(tmp_path, rescan=False)
        app.config["TESTING"] = True
        with app.test_client() as client:
            ov = client.get("/api/global-stats/overview").get_json()
            assert ov["total_messages"] == 2
            act = client.get("/api/global-stats/activity").get_json()
            assert len(act["yearly"]) == 1
            usr = client.get("/api/global-stats/users").get_json()
            assert len(usr["most_active_contacts"]) == 1
            stg = client.get("/api/global-stats/storage").get_json()
            assert len(stg["by_media_type"]) >= 1
            assert stg["media_distribution"]["total_count"] >= 1
            assert stg["media_distribution"]["total_bytes"] == 0
            assert stg["media_distribution"]["by_size"] == []
            assert len(stg["media_distribution"]["by_count"]) >= 1

            c_ov = client.get("/api/chat-stats/1/overview?chat_type=contact").get_json()
            assert c_ov["total_messages"] == 2
            assert c_ov["balance"]["you_count"] == 1
            c_tl = client.get("/api/chat-stats/1/timeline?chat_type=contact").get_json()
            assert c_tl["longest_streak_days"] >= 2
            c_stg = client.get("/api/chat-stats/1/storage?chat_type=contact").get_json()
            assert c_stg["total_files"] == 1

    def test_per_chat_deleted_and_preserved_counts(self, tmp_path):
        import sqlite3

        _seed_stats_android_db(tmp_path)
        wa_conn = sqlite3.connect(str(tmp_path / "msgstore.db"))
        # Add 2 revoked stubs in msgstore.db for chat 10
        wa_conn.execute(
            "INSERT INTO message (_id, chat_row_id, from_me, sender_jid_row_id, timestamp, text_data, message_type) "
            "VALUES (50, 10, 0, 1, 1700086500000, '', 15)"
        )
        wa_conn.execute(
            "INSERT INTO message (_id, chat_row_id, from_me, sender_jid_row_id, timestamp, text_data, message_type) "
            "VALUES (51, 10, 0, 1, 1700086510000, '', 15)"
        )
        wa_conn.commit()
        wa_conn.close()

        p_conn = sqlite3.connect(str(tmp_path / "preserved_messages.db"))
        p_conn.execute(
            """
            CREATE TABLE preserved_messages (
                chat_id TEXT,
                chat_type TEXT,
                preservation_reason TEXT
            )
            """
        )
        # 2 deleted (not in msgstore.db) + 1 revoked_by_sender (already in msgstore.db as type 15)
        p_conn.execute("INSERT INTO preserved_messages VALUES ('10', 'contact', 'deleted')")
        p_conn.execute("INSERT INTO preserved_messages VALUES ('10', 'contact', 'deleted')")
        p_conn.execute(
            "INSERT INTO preserved_messages VALUES ('10', 'contact', 'revoked_by_sender')"
        )
        p_conn.commit()
        p_conn.close()

        app = viewer.create_app(tmp_path, rescan=False)
        app.config["TESTING"] = True
        with app.test_client() as client:
            ov = client.get("/api/chat-stats/10/overview?chat_type=contact").get_json()
            # 2 revoked stubs in DB + 2 non-revoked preserved = 4 deleted total; 3 preserved total
            assert ov["deleted_count"] == 4
            assert ov["preserved_count"] == 3

    def test_largest_groups_community_filtering(self, tmp_path):
        import sqlite3

        _seed_stats_android_db(tmp_path)
        wa_conn = sqlite3.connect(str(tmp_path / "msgstore.db"))
        wa_conn.execute("ALTER TABLE chat ADD COLUMN group_type INTEGER DEFAULT 0")
        wa_conn.execute(
            "CREATE TABLE group_participant_user ("
            "group_jid_row_id INTEGER, user_jid_row_id INTEGER)"
        )
        # Community announcement group (chat_id=30, jid=30) with 3 participants
        wa_conn.execute(
            "INSERT INTO jid (_id, user, raw_string) VALUES (30, '120363000000030', '120363000000030@g.us')"
        )
        wa_conn.execute(
            "INSERT INTO chat (_id, jid_row_id, subject, hidden, group_type, sort_timestamp) "
            "VALUES (30, 30, 'Neighborhood Announcements', 0, 2, 1700086600000)"
        )
        for uid in (1, 3, 31):
            wa_conn.execute(
                "INSERT INTO group_participant_user (group_jid_row_id, user_jid_row_id) VALUES (30, ?)",
                (uid,),
            )
        # Regular group (chat_id=20, jid=2) with 1 participant
        wa_conn.execute(
            "INSERT INTO group_participant_user (group_jid_row_id, user_jid_row_id) VALUES (2, 3)"
        )
        wa_conn.commit()
        wa_conn.close()

        app = viewer.create_app(tmp_path, rescan=False)
        app.config["TESTING"] = True
        with app.test_client() as client:
            act = client.get("/api/global-stats/activity").get_json()
            assert [g["chat_id"] for g in act["largest_groups"]] == ["30", "20"]
            assert act["largest_groups"][0]["is_community"] is True
            assert [g["chat_id"] for g in act["largest_groups_no_communities"]] == ["20"]
            assert act["largest_groups_no_communities"][0]["is_community"] is False

    def test_android_group_participation_excludes_former_members(self, tmp_path):
        _seed_stats_android_db(tmp_path)
        wa_conn = sqlite3.connect(str(tmp_path / "msgstore.db"))
        wa_conn.execute(
            "CREATE TABLE group_participant_user ("
            "group_jid_row_id INTEGER, user_jid_row_id INTEGER)"
        )
        # Current members of group 20 (jid_row_id=2): Bob (jid=3) and silent Alice (jid=1).
        wa_conn.execute(
            "INSERT INTO group_participant_user (group_jid_row_id, user_jid_row_id) VALUES (2, 3)"
        )
        wa_conn.execute(
            "INSERT INTO group_participant_user (group_jid_row_id, user_jid_row_id) VALUES (2, 1)"
        )
        # Former members (jid=40, 41) who sent messages in the past but left the group.
        wa_conn.execute(
            "INSERT INTO jid (_id, user, raw_string) VALUES (40, '15550100040', '15550100040@s.whatsapp.net')"
        )
        wa_conn.execute(
            "INSERT INTO jid (_id, user, raw_string) VALUES (41, '15550100041', '15550100041@s.whatsapp.net')"
        )
        wa_conn.execute(
            "INSERT INTO message (_id, chat_row_id, from_me, sender_jid_row_id, timestamp, text_data, message_type) "
            "VALUES (20, 20, 0, 40, 1700086570000, 'Old msg 1', 0)"
        )
        wa_conn.execute(
            "INSERT INTO message (_id, chat_row_id, from_me, sender_jid_row_id, timestamp, text_data, message_type) "
            "VALUES (21, 20, 0, 41, 1700086580000, 'Old msg 2', 0)"
        )
        wa_conn.commit()
        wa_conn.close()

        app = viewer.create_app(tmp_path, rescan=False)
        app.config["TESTING"] = True
        with app.test_client() as client:
            grp_ov = client.get("/api/chat-stats/20/overview?chat_type=group").get_json()
            # Only 1 of 2 current members (Bob) sent messages; former members must not push active > total.
            assert grp_ov["participation"]["active_members"] == 1
            assert grp_ov["participation"]["total_members"] == 2

            act = client.get("/api/global-stats/activity").get_json()
            grp_entry = next(g for g in act["largest_groups"] if g["chat_id"] == "20")
            assert grp_entry["participant_count"] == 2
            assert grp_entry["active_count"] == 1

    def test_ios_group_participation_excludes_inactive_and_merges_lids(self, tmp_path):
        wa_path = tmp_path / "ChatStorage.sqlite"
        archive_path = tmp_path / ".wa_media_archiver.db"
        wa_conn = make_ios_db(wa_path)
        archive_conn = make_archive_db(archive_path)

        wa_conn.execute(
            "INSERT INTO ZWACHATSESSION (Z_PK, ZCONTACTJID, ZPARTNERNAME, ZGROUPINFO) "
            "VALUES (10, '120363000000010@g.us', 'Book Club', 1)"
        )
        # 2 active members: Alice (Z_PK=1) and Bob (Z_PK=2), plus 2 former members (ZISACTIVE=0).
        wa_conn.execute(
            "INSERT INTO ZWAGROUPMEMBER (Z_PK, ZCHATSESSION, ZMEMBERJID, ZCONTACTNAME, ZISACTIVE) "
            "VALUES (1, 10, '15550100001@s.whatsapp.net', 'Alice', 1)"
        )
        wa_conn.execute(
            "INSERT INTO ZWAGROUPMEMBER (Z_PK, ZCHATSESSION, ZMEMBERJID, ZCONTACTNAME, ZISACTIVE) "
            "VALUES (2, 10, '15550100002@s.whatsapp.net', 'Bob', 1)"
        )
        wa_conn.execute(
            "INSERT INTO ZWAGROUPMEMBER (Z_PK, ZCHATSESSION, ZMEMBERJID, ZCONTACTNAME, ZISACTIVE) "
            "VALUES (3, 10, '15550100003@s.whatsapp.net', 'Former 1', 0)"
        )
        wa_conn.execute(
            "INSERT INTO ZWAGROUPMEMBER (Z_PK, ZCHATSESSION, ZMEMBERJID, ZCONTACTNAME, ZISACTIVE) "
            "VALUES (4, 10, '15550100004@s.whatsapp.net', 'Former 2', 0)"
        )
        # Alice sent messages via both ZGROUPMEMBER=1 and ZFROMJID; Former 1 & 2 also sent messages.
        wa_conn.execute(
            "INSERT INTO ZWAMESSAGE (Z_PK, ZCHATSESSION, ZISFROMME, ZFROMJID, ZGROUPMEMBER, ZMESSAGEDATE, ZTEXT, ZMESSAGETYPE) "
            "VALUES (100, 10, 0, '15550100001@s.whatsapp.net', 1, 700000000, 'Hi', 0)"
        )
        wa_conn.execute(
            "INSERT INTO ZWAMESSAGE (Z_PK, ZCHATSESSION, ZISFROMME, ZFROMJID, ZGROUPMEMBER, ZMESSAGEDATE, ZTEXT, ZMESSAGETYPE) "
            "VALUES (101, 10, 0, '120363000000010@g.us', 1, 700000010, 'Another from Alice', 0)"
        )
        wa_conn.execute(
            "INSERT INTO ZWAMESSAGE (Z_PK, ZCHATSESSION, ZISFROMME, ZFROMJID, ZGROUPMEMBER, ZMESSAGEDATE, ZTEXT, ZMESSAGETYPE) "
            "VALUES (102, 10, 0, '15550100003@s.whatsapp.net', 3, 700000020, 'Bye', 0)"
        )
        wa_conn.execute(
            "INSERT INTO ZWAMESSAGE (Z_PK, ZCHATSESSION, ZISFROMME, ZFROMJID, ZGROUPMEMBER, ZMESSAGEDATE, ZTEXT, ZMESSAGETYPE) "
            "VALUES (103, 10, 0, '15550100004@s.whatsapp.net', 4, 700000030, 'Cya', 0)"
        )
        wa_conn.commit()
        wa_conn.close()
        archive_conn.close()

        app = viewer.create_app(tmp_path, rescan=False)
        app.config["TESTING"] = True
        with app.test_client() as client:
            grp_ov = client.get("/api/chat-stats/10/overview?chat_type=group").get_json()
            # Only Alice (1 of 2 active members) has sent messages; former members excluded.
            assert grp_ov["participation"]["active_members"] == 1
            assert grp_ov["participation"]["total_members"] == 2

            act = client.get("/api/global-stats/activity").get_json()
            assert act["largest_groups"][0]["participant_count"] == 2
            assert act["largest_groups"][0]["active_count"] == 1

    def test_android_group_participation_time_windows(self, tmp_path):
        _seed_stats_android_db(tmp_path)
        wa_conn = sqlite3.connect(str(tmp_path / "msgstore.db"))
        wa_conn.execute(
            "CREATE TABLE group_participant_user ("
            "group_jid_row_id INTEGER, user_jid_row_id INTEGER)"
        )
        # 4 current members: jid=1 (400d ago), jid=3 (120d ago), jid=50 (45d ago), jid=51 (5d ago)
        day_ms = 86400 * 1000
        ref_ms = 1750000000000
        for uid, phone in ((50, "15550100050"), (51, "15550100051")):
            wa_conn.execute(
                "INSERT INTO jid (_id, user, raw_string) VALUES (?, ?, ?)",
                (uid, phone, f"{phone}@s.whatsapp.net"),
            )
        for uid in (1, 3, 50, 51):
            wa_conn.execute(
                "INSERT INTO group_participant_user (group_jid_row_id, user_jid_row_id) VALUES (2, ?)",
                (uid,),
            )
        # Update Bob's message (id=10) to 120 days ago, and add messages for 1 (400d), 50 (45d), 51 (5d)
        wa_conn.execute(
            "UPDATE message SET timestamp = ? WHERE _id = 10",
            (ref_ms - 120 * day_ms,),
        )
        wa_conn.execute(
            "INSERT INTO message (_id, chat_row_id, from_me, sender_jid_row_id, timestamp, text_data, message_type) "
            "VALUES (30, 20, 0, 1, ?, '400d ago', 0)",
            (ref_ms - 400 * day_ms,),
        )
        wa_conn.execute(
            "INSERT INTO message (_id, chat_row_id, from_me, sender_jid_row_id, timestamp, text_data, message_type) "
            "VALUES (31, 20, 0, 50, ?, '45d ago', 0)",
            (ref_ms - 45 * day_ms,),
        )
        wa_conn.execute(
            "INSERT INTO message (_id, chat_row_id, from_me, sender_jid_row_id, timestamp, text_data, message_type) "
            "VALUES (32, 20, 0, 51, ?, '5d ago', 0)",
            (ref_ms,),
        )
        wa_conn.commit()
        wa_conn.close()

        app = viewer.create_app(tmp_path, rescan=False)
        app.config["TESTING"] = True
        with app.test_client() as client:
            part = client.get("/api/chat-stats/20/overview?chat_type=group").get_json()[
                "participation"
            ]
            assert part["total_members"] == 4
            assert part["windows"] == {"all": 4, "12m": 3, "3m": 2, "1m": 1}

    def test_ios_group_participation_time_windows(self, tmp_path):
        wa_path = tmp_path / "ChatStorage.sqlite"
        archive_path = tmp_path / ".wa_media_archiver.db"
        wa_conn = make_ios_db(wa_path)
        archive_conn = make_archive_db(archive_path)

        wa_conn.execute(
            "INSERT INTO ZWACHATSESSION (Z_PK, ZCONTACTJID, ZPARTNERNAME, ZGROUPINFO) "
            "VALUES (10, '120363000000010@g.us', 'Book Club', 1)"
        )
        day_s = 86400
        ref_s = 750000000
        for idx, name in ((1, "Alice"), (2, "Bob"), (3, "Carol"), (4, "Dave")):
            wa_conn.execute(
                "INSERT INTO ZWAGROUPMEMBER (Z_PK, ZCHATSESSION, ZMEMBERJID, ZCONTACTNAME, ZISACTIVE) "
                "VALUES (?, 10, ?, ?, 1)",
                (idx, f"1555010000{idx}@s.whatsapp.net", name),
            )
        offsets = ((1, 400), (2, 120), (3, 45), (4, 0))
        for msg_id, (gm_pk, days_ago) in enumerate(offsets, start=100):
            wa_conn.execute(
                "INSERT INTO ZWAMESSAGE (Z_PK, ZCHATSESSION, ZISFROMME, ZFROMJID, ZGROUPMEMBER, ZMESSAGEDATE, ZTEXT, ZMESSAGETYPE) "
                "VALUES (?, 10, 0, ?, ?, ?, 'msg', 0)",
                (msg_id, f"1555010000{gm_pk}@s.whatsapp.net", gm_pk, ref_s - days_ago * day_s),
            )
        wa_conn.commit()
        wa_conn.close()
        archive_conn.close()

        app = viewer.create_app(tmp_path, rescan=False)
        app.config["TESTING"] = True
        with app.test_client() as client:
            part = client.get("/api/chat-stats/10/overview?chat_type=group").get_json()[
                "participation"
            ]
            assert part["total_members"] == 4
            assert part["windows"] == {"all": 4, "12m": 3, "3m": 2, "1m": 1}

    def test_global_calls_respects_include_archived(self, tmp_path):
        _seed_stats_android_db(tmp_path)
        wa_conn = sqlite3.connect(str(tmp_path / "msgstore.db"))
        wa_conn.execute(
            "CREATE TABLE IF NOT EXISTS call_log "
            "(_id INTEGER PRIMARY KEY, jid_row_id INTEGER, video_call INTEGER, duration INTEGER, call_result INTEGER)"
        )
        wa_conn.execute("ALTER TABLE chat ADD COLUMN archived INTEGER DEFAULT 0")
        # Archived 1:1 chat (jid=60, chat=60)
        wa_conn.execute(
            "INSERT INTO jid (_id, user, raw_string) VALUES (60, '15550100060', '15550100060@s.whatsapp.net')"
        )
        wa_conn.execute(
            "INSERT INTO chat (_id, jid_row_id, subject, hidden, archived, sort_timestamp) "
            "VALUES (60, 60, NULL, 0, 1, 1700086600000)"
        )
        wa_conn.execute(
            "INSERT INTO call_log (_id, jid_row_id, video_call, duration, call_result) VALUES (1, 1, 0, 100, 5)"
        )
        wa_conn.execute(
            "INSERT INTO call_log (_id, jid_row_id, video_call, duration, call_result) VALUES (2, 60, 0, 300, 5)"
        )
        wa_conn.commit()
        wa_conn.close()

        app = viewer.create_app(tmp_path, rescan=False)
        app.config["TESTING"] = True
        with app.test_client() as client:
            ov_all = client.get("/api/global-stats/overview?include_archived=1").get_json()
            assert ov_all["calls"]["total"] == 2
            assert ov_all["calls"]["total_duration_s"] == 400

            ov_active = client.get("/api/global-stats/overview?include_archived=0").get_json()
            assert ov_active["calls"]["total"] == 1
            assert ov_active["calls"]["total_duration_s"] == 100

    def test_words_per_msg_excludes_non_text_and_view_once_media_mix(self, tmp_path):
        _seed_stats_android_db(tmp_path)
        wa_conn = sqlite3.connect(str(tmp_path / "msgstore.db"))
        # Add 2 image/view-once messages with NULL text_data from_me=1 in chat 10
        wa_conn.execute(
            "INSERT INTO message (_id, chat_row_id, from_me, sender_jid_row_id, timestamp, text_data, message_type) "
            "VALUES (70, 10, 1, NULL, 1700086700000, NULL, 1)"
        )
        wa_conn.execute(
            "INSERT INTO message (_id, chat_row_id, from_me, sender_jid_row_id, timestamp, text_data, message_type) "
            "VALUES (71, 10, 1, NULL, 1700086710000, NULL, 42)"
        )
        wa_conn.commit()
        wa_conn.close()

        app = viewer.create_app(tmp_path, rescan=False)
        app.config["TESTING"] = True
        with app.test_client() as client:
            ov = client.get("/api/chat-stats/10/overview?chat_type=contact").get_json()
            # Only 1 text message from_me=1: id=3 ("Next day hello world" = 4 words) -> 4.0 (2 media msgs excluded)
            assert ov["balance"]["you_avg_words"] == 4.0
            assert any(m["media_type"] == "view_once" and m["count"] == 1 for m in ov["media_mix"])

    def test_android_missing_files_normalizes_paths(self, tmp_path):
        _seed_stats_android_db(tmp_path)
        archive_conn = sqlite3.connect(str(tmp_path / ".wa_media_archiver.db"))
        archive_conn.execute(
            "INSERT INTO archive_copies (original_path, archive_path) "
            "VALUES ('WhatsApp/Media/WhatsApp Images/IMG-001.jpg', 'Groups/Baking Club/IMG-001.jpg')"
        )
        archive_conn.commit()
        archive_conn.close()

        app = viewer.create_app(tmp_path, rescan=False)
        app.config["TESTING"] = True
        with app.test_client() as client:
            cht = client.get("/api/chat-stats/20/storage?chat_type=group").get_json()
            assert cht["missing_files"] == 0
            assert cht["archived_bytes"] == 2048000

    def test_global_stats_preserved_unavailable_when_no_db(self, tmp_path):
        _seed_stats_android_db(tmp_path)
        app = viewer.create_app(tmp_path, rescan=False)
        app.config["TESTING"] = True
        with app.test_client() as client:
            res = client.get("/api/global-stats/preserved")
            assert res.status_code == 200
            data = res.get_json()
            assert data == {
                "available": False,
                "total_chats": 0,
                "total_messages": 0,
                "chats": [],
            }

    def test_global_stats_preserved_lists_and_filters_chats(self, tmp_path):
        _seed_stats_android_db(tmp_path)
        pres_conn = sqlite3.connect(str(tmp_path / "preserved_messages.db"))
        pres_conn.execute(
            """
            CREATE TABLE preserved_chats (
                chat_id TEXT NOT NULL,
                chat_type TEXT NOT NULL,
                chat_jid TEXT,
                subject TEXT,
                description TEXT,
                created_ts INTEGER,
                creator_jid TEXT,
                oldest_ts INTEGER,
                newest_ts INTEGER NOT NULL,
                msg_count INTEGER NOT NULL,
                members_json TEXT,
                ephemeral_duration INTEGER NOT NULL DEFAULT 0,
                is_archived INTEGER NOT NULL DEFAULT 0,
                PRIMARY KEY (chat_id, chat_type)
            )
            """
        )
        pres_conn.executemany(
            "INSERT INTO preserved_chats "
            "(chat_id, chat_type, subject, oldest_ts, newest_ts, msg_count, is_archived) "
            "VALUES (?, ?, ?, ?, ?, ?, ?)",
            [
                ("15550100002", "contact", None, 1700000000000, 1700000100000, 5, 0),
                ("20", "group", None, 1700000000000, 1700000200000, 12, 0),
                ("99", "group", "Old Group", 1690000000000, 1690000500000, 20, 1),
                ("15550100099", "contact", None, 1700000000000, 1700000050000, 2, 0),
            ],
        )
        pres_conn.commit()
        pres_conn.close()

        app = viewer.create_app(tmp_path, rescan=False)
        app.config["TESTING"] = True
        with app.test_client() as client:
            all_data = client.get("/api/global-stats/preserved?include_archived=1").get_json()
            assert all_data["available"] is True
            assert all_data["total_chats"] == 4
            assert all_data["total_messages"] == 39
            assert [c["chat_id"] for c in all_data["chats"]] == [
                "99",
                "20",
                "15550100002",
                "15550100099",
            ]
            assert [c["name"] for c in all_data["chats"]] == [
                "Old Group",
                "Baking Club",
                "Bob",
                "+15550100099",
            ]

            active_data = client.get("/api/global-stats/preserved?include_archived=0").get_json()
            assert active_data["available"] is True
            assert active_data["total_chats"] == 3
            assert active_data["total_messages"] == 19
            assert [c["chat_id"] for c in active_data["chats"]] == [
                "20",
                "15550100002",
                "15550100099",
            ]

    def test_global_stats_preserved_live_archived_and_whatsapp_fallback(self, tmp_path):
        _seed_stats_android_db(tmp_path)
        # Mark live group 20 as archived even though preserved_chats.is_archived = 0
        wa_conn = sqlite3.connect(str(tmp_path / "msgstore.db"))
        wa_conn.execute("ALTER TABLE chat ADD COLUMN archived INTEGER DEFAULT 0")
        wa_conn.execute("UPDATE chat SET archived = 1 WHERE _id = 20")
        wa_conn.commit()
        wa_conn.close()

        pres_conn = sqlite3.connect(str(tmp_path / "preserved_messages.db"))
        pres_conn.execute(
            """
            CREATE TABLE preserved_chats (
                chat_id TEXT NOT NULL,
                chat_type TEXT NOT NULL,
                subject TEXT,
                newest_ts INTEGER NOT NULL,
                msg_count INTEGER NOT NULL,
                is_archived INTEGER NOT NULL DEFAULT 0,
                PRIMARY KEY (chat_id, chat_type)
            )
            """
        )
        pres_conn.executemany(
            "INSERT INTO preserved_chats "
            "(chat_id, chat_type, subject, newest_ts, msg_count, is_archived) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            [
                ("20", "group", None, 1700000200000, 12, 0),
                ("0", "contact", None, 1700000100000, 3, 0),
            ],
        )
        pres_conn.commit()
        pres_conn.close()

        app = viewer.create_app(tmp_path, rescan=False)
        app.config["TESTING"] = True
        with app.test_client() as client:
            active_data = client.get("/api/global-stats/preserved?include_archived=0").get_json()
            assert active_data["total_chats"] == 1
            assert active_data["chats"][0]["chat_id"] == "0"
            assert active_data["chats"][0]["name"] == "WhatsApp"

            all_data = client.get("/api/global-stats/preserved?include_archived=1").get_json()
            assert all_data["total_chats"] == 2
            assert all_data["chats"][0]["chat_id"] == "20"
            assert all_data["chats"][0]["is_archived"] is True

    def test_global_stats_preserved_only_mode(self, tmp_path):
        _seed_stats_android_db(tmp_path)
        pres_conn = sqlite3.connect(str(tmp_path / "preserved_messages.db"))
        pres_conn.execute(
            """
            CREATE TABLE preserved_chats (
                chat_id TEXT NOT NULL,
                chat_type TEXT NOT NULL,
                subject TEXT,
                newest_ts INTEGER NOT NULL,
                msg_count INTEGER NOT NULL,
                PRIMARY KEY (chat_id, chat_type)
            )
            """
        )
        pres_conn.execute(
            "INSERT INTO preserved_chats (chat_id, chat_type, subject, newest_ts, msg_count) "
            "VALUES ('55', 'group', 'Deleted Group', 1700000100000, 7)"
        )
        pres_conn.commit()
        pres_conn.close()

        app = viewer.create_app(tmp_path, rescan=False)
        app.config["TESTING"] = True
        app.extensions["viewer"].source_type = None
        with app.test_client() as client:
            res = client.get("/api/global-stats/preserved")
            assert res.status_code == 200
            data = res.get_json()
            assert data["available"] is True
            assert data["total_chats"] == 1
            assert data["chats"][0]["name"] == "Deleted Group"

    def test_media_distribution_returns_all_chats_not_capped_at_20(self, tmp_path):
        _seed_stats_android_db(tmp_path)
        wa_conn = sqlite3.connect(str(tmp_path / "msgstore.db"))
        for i in range(1, 26):
            jid_id = 100 + i
            chat_id = 100 + i
            msg_id = 1000 + i
            phone = f"1555010{i:04d}"
            wa_conn.execute(
                "INSERT INTO jid (_id, user, raw_string) VALUES (?, ?, ?)",
                (jid_id, phone, f"{phone}@s.whatsapp.net"),
            )
            wa_conn.execute(
                "INSERT INTO chat (_id, jid_row_id, subject, hidden, sort_timestamp) "
                "VALUES (?, ?, ?, 0, ?)",
                (chat_id, jid_id, f"Chat {i}", 1700000000000 + i),
            )
            wa_conn.execute(
                "INSERT INTO message (_id, chat_row_id, from_me, sender_jid_row_id, timestamp, text_data, message_type) "
                "VALUES (?, ?, 0, ?, ?, '', 1)",
                (msg_id, chat_id, jid_id, 1700000000000 + i),
            )
            wa_conn.execute(
                "INSERT INTO message_media (message_row_id, file_path, file_size, media_name) "
                "VALUES (?, ?, ?, ?)",
                (msg_id, f"Media/IMG_{i}.jpg", i * 1000, f"IMG_{i}.jpg"),
            )
        wa_conn.commit()
        wa_conn.close()

        app = viewer.create_app(tmp_path, rescan=False)
        app.config["TESTING"] = True
        with app.test_client() as client:
            stg = client.get("/api/global-stats/storage").get_json()
            dist = stg["media_distribution"]
            assert dist["chat_count"] >= 25
            assert len(dist["by_size"]) >= 25
            assert len(dist["by_count"]) >= 25
            assert len(stg["heaviest_chats"]) == 10


class TestGlobalStatsSectionPrefs:
    def test_global_stats_hidden_persists_sorted_unique_ids(self, tmp_path):
        _seed_stats_android_db(tmp_path)
        app = viewer.create_app(tmp_path, rescan=False)
        app.config["TESTING"] = True
        with app.test_client() as client:
            res = client.post(
                "/api/preferences",
                json={"key": "global_stats_hidden", "value": "yearly, kpi_calls, yearly, "},
            )
            assert res.status_code == 200
            prefs = client.get("/api/preferences").get_json()
            assert prefs["global_stats_hidden"] == "kpi_calls,yearly"

            res_clear = client.post(
                "/api/preferences",
                json={"key": "global_stats_hidden", "value": ""},
            )
            assert res_clear.status_code == 200
            prefs_after = client.get("/api/preferences").get_json()
            assert prefs_after["global_stats_hidden"] == ""

    def test_global_stats_hidden_rejects_unknown_section_id(self, tmp_path):
        _seed_stats_android_db(tmp_path)
        app = viewer.create_app(tmp_path, rescan=False)
        app.config["TESTING"] = True
        with app.test_client() as client:
            res = client.post(
                "/api/preferences",
                json={"key": "global_stats_hidden", "value": "kpi_calls,not_a_real_card"},
            )
            assert res.status_code == 400
            assert "not_a_real_card" in res.get_json()["error"]

    def test_global_stats_hidden_normalizes_commas_and_rejects_non_string(self, tmp_path):
        _seed_stats_android_db(tmp_path)
        app = viewer.create_app(tmp_path, rescan=False)
        app.config["TESTING"] = True
        with app.test_client() as client:
            res_commas = client.post(
                "/api/preferences",
                json={"key": "global_stats_hidden", "value": " , , "},
            )
            assert res_commas.status_code == 200
            assert client.get("/api/preferences").get_json()["global_stats_hidden"] == ""

            res_list = client.post(
                "/api/preferences",
                json={"key": "global_stats_hidden", "value": ["kpi_calls"]},
            )
            assert res_list.status_code == 400

    def test_global_stats_section_ids_match_frontend_js(self):
        import re
        from pathlib import Path

        from wab_viewer.db_cache import GLOBAL_STATS_SECTION_IDS

        stats_js = (
            Path(__file__).resolve().parents[2]
            / "wab_viewer"
            / "chat_viewer"
            / "js"
            / "32a_stats_shared.js"
        ).read_text(encoding="utf-8")
        block = re.search(
            r"const\s+GLOBAL_STATS_SECTIONS\s*=\s*\[(?P<body>.*?)\];",
            stats_js,
            re.DOTALL,
        )
        assert block is not None, "GLOBAL_STATS_SECTIONS array not found in 32a_stats_shared.js"
        js_ids = set(re.findall(r"id:\s*'([a-z0-9_]+)'", block.group("body")))
        assert js_ids == set(GLOBAL_STATS_SECTION_IDS)
