"""Unit and integration tests for Contact Management across archiver, viewer, and sweeper."""

from __future__ import annotations

import io
import sqlite3
from unittest.mock import patch

from wab_archiver import archive_db
from wab_viewer.contacts_io import match_imported_contacts, parse_contact_file
from wab_viewer.main import create_app


def _create_android_msgstore(db_path) -> None:
    conn = sqlite3.connect(str(db_path))
    conn.executescript(
        """
        CREATE TABLE jid (
            _id INTEGER PRIMARY KEY,
            user TEXT NOT NULL,
            server TEXT NOT NULL,
            raw_string TEXT
        );
        CREATE TABLE chat (
            _id INTEGER PRIMARY KEY,
            jid_row_id INTEGER NOT NULL,
            subject TEXT,
            archived INTEGER NOT NULL DEFAULT 0
        );
        CREATE TABLE message (
            _id INTEGER PRIMARY KEY,
            chat_row_id INTEGER NOT NULL,
            from_me INTEGER NOT NULL DEFAULT 0,
            timestamp INTEGER NOT NULL DEFAULT 0,
            message_type INTEGER NOT NULL DEFAULT 0,
            text_data TEXT,
            key_id TEXT
        );
        CREATE TABLE message_system (
            message_row_id INTEGER PRIMARY KEY,
            action_type INTEGER NOT NULL
        );
        INSERT INTO jid (_id, user, server, raw_string) VALUES
            (1, '15550148291', 's.whatsapp.net', '15550148291@s.whatsapp.net'),
            (2, '15550193304', 's.whatsapp.net', '15550193304@s.whatsapp.net'),
            (3, '15550127740', 's.whatsapp.net', '15550127740@s.whatsapp.net');
        INSERT INTO chat (_id, jid_row_id, subject, archived) VALUES
            (10, 1, NULL, 0),
            (11, 2, NULL, 0),
            (12, 3, NULL, 0);
        INSERT INTO message (_id, chat_row_id, from_me, timestamp, message_type, text_data, key_id) VALUES
            (100, 10, 0, 1700000001000, 0, 'Hi from unsaved', 'k1'),
            (101, 11, 0, 1700000002000, 0, 'Second unsaved', 'k2'),
            (102, 12, 0, 1700000003000, 0, 'Hello Carol', 'k3');
        """
    )
    conn.commit()
    conn.close()


def _setup_archive_env(tmp_path):
    output_root = tmp_path / "archive"
    db_dir = output_root / "Whatsapp Databases"
    db_dir.mkdir(parents=True)
    msgstore = db_dir / "msgstore.db"
    _create_android_msgstore(msgstore)

    conn = archive_db.open_archive_db(str(output_root))
    conn.execute(
        "INSERT INTO contacts (number, folder, display_name) VALUES (?, ?, ?)",
        ("15550127740", "Carol D. (0015550127740)", "Carol D."),
    )
    conn.execute(
        "INSERT INTO files (original_path, md5, size) VALUES (?, ?, ?)",
        ("Media/WhatsApp Images/IMG-001.jpg", b"\x01" * 16, 1234),
    )
    conn.execute(
        "INSERT INTO archive_copies (original_path, archive_path, is_hardlink, timestamp_ms) VALUES (?, ?, 0, ?)",
        (
            "Media/WhatsApp Images/IMG-001.jpg",
            "Contacts/Carol D. (0015550127740)/2024/Received/IMG-001.jpg",
            1700000003000,
        ),
    )
    conn.execute(
        """
        INSERT INTO recent_messages (chat_id, chat_type, msg_id, timestamp_ms, sender, from_me, archive_path, text_body)
        VALUES ('15550127740', 'contact', 102, 1700000003000, 'Carol D.', 0, 'Contacts/Carol D. (0015550127740)/2024/Received/IMG-001.jpg', 'Hello')
        """
    )
    conn.commit()
    conn.close()

    media_dir = output_root / "Contacts" / "Carol D. (0015550127740)" / "2024" / "Received"
    media_dir.mkdir(parents=True)
    (media_dir / "IMG-001.jpg").write_bytes(b"fake-img")

    pres_conn = sqlite3.connect(str(output_root / "preserved_messages.db"))
    pres_conn.execute(
        """
        CREATE TABLE preserved_messages (
            chat_id TEXT NOT NULL,
            chat_type TEXT NOT NULL,
            msg_id INTEGER NOT NULL,
            archive_path TEXT
        )
        """
    )
    pres_conn.execute(
        "INSERT INTO preserved_messages VALUES ('15550127740', 'contact', 999, 'Contacts/Carol D. (0015550127740)/2024/Received/IMG-001.jpg')"
    )
    pres_conn.commit()
    pres_conn.close()

    swp_conn = sqlite3.connect(str(output_root / ".wab-sweeper.db"))
    swp_conn.execute(
        "CREATE TABLE adb_sweep_state (sweep_id TEXT, remote_path TEXT, device_serial TEXT, archive_path TEXT)"
    )
    swp_conn.execute(
        "INSERT INTO adb_sweep_state VALUES ('sw1', '/sdcard/WhatsApp/Media/WhatsApp Images/IMG-001.jpg', 'dev1', 'Contacts/Carol D. (0015550127740)/2024/Received/IMG-001.jpg')"
    )
    swp_conn.commit()
    swp_conn.close()

    return output_root


def test_archive_db_lock_preservation(tmp_path):
    conn = archive_db.open_archive_db(str(tmp_path))
    assert conn.execute("PRAGMA user_version").fetchone()[0] >= 4

    conn.execute(
        "INSERT INTO contacts (number, folder, display_name, is_user_locked) VALUES (?, ?, ?, 1)",
        ("15550127740", "Carol Custom (0015550127740)", "Carol Custom"),
    )
    conn.commit()

    assert archive_db.load_locked_contacts(conn) == {"15550127740"}

    # Device sync attempts to overwrite locked contact -> must be ignored
    archive_db.save_contacts_to_db(
        conn,
        {
            "15550127740": ("Carol Device (0015550127740)", "Carol Device"),
            "15550148291": ("Alice (0015550148291)", "Alice"),
        },
    )
    conn.commit()

    loaded = archive_db.load_contacts_from_db(conn)
    assert loaded["15550127740"] == ("Carol Custom (0015550127740)", "Carol Custom")
    assert loaded["15550148291"] == ("Alice (0015550148291)", "Alice")
    conn.close()


def test_vcf_and_csv_parsing_with_conflicts():
    vcf = (
        b"BEGIN:VCARD\r\n"
        b"VERSION:3.0\r\n"
        b"FN:Alice Carter\r\n"
        b"item1.TEL;type=CELL:+1 555-014-8291\r\n"
        b"END:VCARD\r\n"
        b"BEGIN:VCARD\r\n"
        b"VERSION:3.0\r\n"
        b"N:Miller;Bob;;;\r\n"
        b"TEL:+15550193304\r\n"
        b"END:VCARD\r\n"
        b"BEGIN:VCARD\r\n"
        b"VERSION:3.0\r\n"
        b"FN:Robert Miller\r\n"
        b"TEL:0015550193304\r\n"
        b"END:VCARD\r\n"
    )

    entries = parse_contact_file("contacts.vcf", vcf)
    assert len(entries) == 3

    matched = match_imported_contacts(
        entries,
        [
            {"number": "15550148291", "display_name": "", "folder": None, "is_user_locked": False},
            {"number": "15550193304", "display_name": "", "folder": None, "is_user_locked": False},
        ],
    )
    assert len(matched["unsaved_matches"]) == 1
    assert matched["unsaved_matches"][0]["proposed_name"] == "Alice Carter"
    assert len(matched["conflicts"]) == 1
    assert set(matched["conflicts"][0]["candidate_names"]) == {"Bob Miller", "Robert Miller"}

    csv_data = b"First Name,Last Name,Mobile Phone\nCarol,Dawson,+1 (555) 012-7740\n"
    csv_entries = parse_contact_file("outlook.csv", csv_data)
    assert len(csv_entries) == 1
    assert csv_entries[0].name == "Carol Dawson"
    assert csv_entries[0].digits == "15550127740"


def test_contacts_api_end_to_end(tmp_path):
    output_root = _setup_archive_env(tmp_path)
    app = create_app(output_root=output_root, rescan=False)
    client = app.test_client()

    # 1. List contacts
    res = client.get("/api/contacts")
    assert res.status_code == 200
    data = res.get_json()
    assert data["summary"]["unsaved_1on1"] == 2
    assert data["has_sweeper_db"] is True

    # 2. Empty name rejected (Option A)
    bad = client.post(
        "/api/contacts/preview-update",
        json={"updates": [{"number": "15550127740", "new_display_name": "   "}]},
    )
    assert bad.status_code == 400

    # 3. Preview update
    prev = client.post(
        "/api/contacts/preview-update",
        json={"updates": [{"number": "15550127740", "new_display_name": "Carol Dawson"}]},
    )
    assert prev.status_code == 200
    prev_data = prev.get_json()
    assert prev_data["previews"][0]["affected_archive_copies"] == 1
    assert prev_data["previews"][0]["new_folder"] == "Carol Dawson (0015550127740)"

    # 4. Unconfirmed apply rejected
    unconf = client.post(
        "/api/contacts/apply",
        json={
            "updates": [{"number": "15550127740", "new_display_name": "Carol Dawson"}],
            "confirmed": False,
        },
    )
    assert unconf.status_code == 400

    # 5. Confirmed apply renames folder & aligns all DBs
    ok = client.post(
        "/api/contacts/apply",
        json={
            "updates": [{"number": "15550127740", "new_display_name": "Carol Dawson"}],
            "confirmed": True,
        },
    )
    assert ok.status_code == 200
    assert (
        output_root
        / "Contacts"
        / "Carol Dawson (0015550127740)"
        / "2024"
        / "Received"
        / "IMG-001.jpg"
    ).is_file()
    assert not (output_root / "Contacts" / "Carol D. (0015550127740)").exists()

    pres_conn = sqlite3.connect(str(output_root / "preserved_messages.db"))
    pres_path = pres_conn.execute("SELECT archive_path FROM preserved_messages").fetchone()[0]
    pres_conn.close()
    assert pres_path.startswith("Contacts/Carol Dawson (0015550127740)/")

    swp_conn = sqlite3.connect(str(output_root / ".wab-sweeper.db"))
    swp_path = swp_conn.execute("SELECT archive_path FROM adb_sweep_state").fetchone()[0]
    swp_conn.close()
    assert swp_path.startswith("Contacts/Carol Dawson (0015550127740)/")

    # 6. Unlock contact
    unl = client.post("/api/contacts/unlock", json={"number": "15550127740"})
    assert unl.status_code == 200
    arch_conn = sqlite3.connect(str(output_root / ".wa_media_archiver.db"))
    locked_val = arch_conn.execute(
        "SELECT is_user_locked FROM contacts WHERE number = '15550127740'"
    ).fetchone()[0]
    arch_conn.close()
    assert locked_val == 0

    # 7. Import parse upload
    vcf_bytes = b"BEGIN:VCARD\nVERSION:3.0\nFN:Alice Carter\nTEL:+15550148291\nEND:VCARD\n"
    imp = client.post(
        "/api/contacts/import/parse",
        data={"file": (io.BytesIO(vcf_bytes), "google.vcf")},
        content_type="multipart/form-data",
    )
    assert imp.status_code == 200
    assert imp.get_json()["unsaved_matches"][0]["proposed_name"] == "Alice Carter"


def test_contacts_apply_rollback_on_permission_error(tmp_path):
    output_root = _setup_archive_env(tmp_path)
    app = create_app(output_root=output_root, rescan=False)
    client = app.test_client()

    with patch("wab_viewer.routes.contacts.os.rename", side_effect=PermissionError("File in use")):
        res = client.post(
            "/api/contacts/apply",
            json={
                "updates": [{"number": "15550127740", "new_display_name": "Carol Dawson"}],
                "confirmed": True,
            },
        )
    assert res.status_code == 409

    # DB must remain unchanged
    arch_conn = sqlite3.connect(str(output_root / ".wa_media_archiver.db"))
    row = arch_conn.execute(
        "SELECT display_name, is_user_locked FROM contacts WHERE number = '15550127740'"
    ).fetchone()
    arch_conn.close()
    assert row == ("Carol D.", 0)


def test_contacts_totals_exclude_hidden_service_only_and_duplicate_lids_android(tmp_path):
    output_root = tmp_path / "archive_android"
    db_dir = output_root / "Whatsapp Databases"
    db_dir.mkdir(parents=True)

    conn = sqlite3.connect(str(db_dir / "msgstore.db"))
    conn.executescript(
        """
        CREATE TABLE jid (
            _id INTEGER PRIMARY KEY,
            user TEXT NOT NULL,
            server TEXT NOT NULL,
            raw_string TEXT
        );
        CREATE TABLE jid_map (
            lid_row_id INTEGER PRIMARY KEY,
            jid_row_id INTEGER NOT NULL
        );
        CREATE TABLE chat (
            _id INTEGER PRIMARY KEY,
            jid_row_id INTEGER NOT NULL,
            subject TEXT,
            archived INTEGER NOT NULL DEFAULT 0,
            hidden INTEGER NOT NULL DEFAULT 0
        );
        CREATE TABLE message (
            _id INTEGER PRIMARY KEY,
            chat_row_id INTEGER NOT NULL,
            from_me INTEGER NOT NULL DEFAULT 0,
            timestamp INTEGER NOT NULL DEFAULT 0,
            message_type INTEGER NOT NULL DEFAULT 0,
            text_data TEXT,
            key_id TEXT
        );
        CREATE TABLE message_system (
            message_row_id INTEGER PRIMARY KEY,
            action_type INTEGER NOT NULL
        );
        INSERT INTO jid (_id, user, server, raw_string) VALUES
            (1, '15550100001', 's.whatsapp.net', '15550100001@s.whatsapp.net'),
            (2, '15550100002', 's.whatsapp.net', '15550100002@s.whatsapp.net'),
            (3, '15550100003', 's.whatsapp.net', '15550100003@s.whatsapp.net'),
            (4, '15550100004', 's.whatsapp.net', '15550100004@s.whatsapp.net'),
            (5, '0', 's.whatsapp.net', '0@s.whatsapp.net'),
            (6, '999000111222333', 'lid', '999000111222333@lid'),
            (7, '15550100005', 's.whatsapp.net', '15550100005@s.whatsapp.net');
        INSERT INTO jid_map (lid_row_id, jid_row_id) VALUES (6, 7);
        INSERT INTO chat (_id, jid_row_id, subject, archived, hidden) VALUES
            (10, 1, NULL, 0, 0),  -- real unsaved 1:1
            (11, 2, NULL, 0, 1),  -- hidden chat -> must be excluded
            (12, 3, NULL, 0, 0),  -- only system message (type 7) -> must be excluded
            (13, 4, NULL, 0, 0),  -- empty chat (0 messages, not archived) -> must be excluded
            (14, 5, NULL, 0, 0),  -- official WhatsApp 0@s.whatsapp.net -> must be excluded
            (15, 6, NULL, 0, 0);  -- @lid chat mapped to 15550100005 -> real unsaved 1:1
        INSERT INTO message (_id, chat_row_id, from_me, timestamp, message_type, text_data, key_id) VALUES
            (100, 10, 0, 1700000001000, 0, 'Real message', 'k1'),
            (101, 11, 0, 1700000002000, 0, 'Hidden chat message', 'k2'),
            (102, 12, 0, 1700000003000, 7, '', 'k3'),
            (103, 14, 0, 1700000004000, 0, 'Welcome to WhatsApp', 'k4'),
            (104, 15, 0, 1700000005000, 0, 'LID 1:1 message', 'k5');
        """
    )
    conn.commit()
    conn.close()

    arch_conn = archive_db.open_archive_db(str(output_root))
    arch_conn.execute(
        "INSERT INTO contacts (number, folder, display_name) VALUES (?, ?, ?)",
        ("15550100006", "Alice (0015550100006)", "Alice"),
    )
    # Redundant local-format alias (without country code) alongside E.164 entry -> collapsed
    arch_conn.execute(
        "INSERT INTO contacts (number, folder, display_name) VALUES (?, ?, ?)",
        ("5550100006", "Alice (005550100006)", "Alice"),
    )
    arch_conn.execute(
        "INSERT INTO contacts (number, folder, display_name) VALUES (?, ?, ?)",
        ("15550100004", "Unknown (0015550100004)", ""),
    )
    arch_conn.commit()
    arch_conn.close()

    app = create_app(output_root=output_root, rescan=False)
    client = app.test_client()
    res = client.get("/api/contacts")
    assert res.status_code == 200
    summary = res.get_json()["summary"]
    # 15550100001 (unsaved 1:1), 15550100005 (unsaved @lid 1:1), 15550100006 (saved), 15550100004 (unnamed, no active chat)
    assert summary["unsaved_1on1"] == 2
    assert summary["saved"] == 1
    assert summary["total"] == 4


def test_contacts_totals_exclude_hidden_service_only_and_duplicate_lids_ios(tmp_path):
    output_root = tmp_path / "archive_ios"
    db_dir = output_root / "Whatsapp Databases"
    db_dir.mkdir(parents=True)

    conn = sqlite3.connect(str(db_dir / "ChatStorage.sqlite"))
    conn.executescript(
        """
        CREATE TABLE ZWACHATSESSION (
            Z_PK INTEGER PRIMARY KEY,
            ZCONTACTJID TEXT,
            ZCONTACTIDENTIFIER TEXT,
            ZPARTNERNAME TEXT,
            ZSESSIONTYPE INTEGER DEFAULT 0,
            ZHIDDEN INTEGER DEFAULT 0,
            ZARCHIVED INTEGER DEFAULT 0,
            ZGROUPINFO INTEGER,
            ZLASTMESSAGEDATE REAL
        );
        CREATE TABLE ZWAMESSAGE (
            Z_PK INTEGER PRIMARY KEY,
            ZCHATSESSION INTEGER,
            ZISFROMME INTEGER DEFAULT 0,
            ZMESSAGEDATE REAL,
            ZMESSAGETYPE INTEGER DEFAULT 0,
            ZTEXT TEXT,
            ZSTANZAID TEXT
        );
        INSERT INTO ZWACHATSESSION (Z_PK, ZCONTACTJID, ZCONTACTIDENTIFIER, ZSESSIONTYPE, ZHIDDEN, ZARCHIVED, ZGROUPINFO) VALUES
            (1, '15550100001@s.whatsapp.net', NULL, 0, 0, 0, NULL),  -- real unsaved 1:1
            (2, '15550100002@s.whatsapp.net', NULL, 0, 1, 0, NULL),  -- hidden -> excluded
            (3, '15550100003@s.whatsapp.net', NULL, 0, 0, 0, NULL),  -- only ZMESSAGETYPE=6 -> excluded
            (4, '15550100004@s.whatsapp.net', NULL, 0, 0, 0, NULL),  -- 0 messages, not archived -> excluded
            (5, '0@s.whatsapp.net', NULL, 0, 0, 0, NULL),            -- official WhatsApp -> excluded
            (6, '888000111222333@lid', '15550100005@s.whatsapp.net', 0, 0, 0, NULL); -- @lid with identifier -> real unsaved 1:1
        INSERT INTO ZWAMESSAGE (Z_PK, ZCHATSESSION, ZISFROMME, ZMESSAGEDATE, ZMESSAGETYPE, ZTEXT, ZSTANZAID) VALUES
            (100, 1, 0, 700000001.0, 0, 'Hi iOS', 's1'),
            (101, 2, 0, 700000002.0, 0, 'Hidden iOS', 's2'),
            (102, 3, 0, 700000003.0, 6, '', 's3'),
            (103, 5, 0, 700000004.0, 0, 'WhatsApp notice', 's4'),
            (104, 6, 0, 700000005.0, 0, 'LID iOS', 's5');
        """
    )
    conn.commit()
    conn.close()

    cv_conn = sqlite3.connect(str(db_dir / "ContactsV2.sqlite"))
    cv_conn.executescript(
        """
        CREATE TABLE ZWAADDRESSBOOKCONTACT (
            Z_PK INTEGER PRIMARY KEY,
            ZWHATSAPPID TEXT,
            ZLID TEXT,
            ZFULLNAME TEXT
        );
        INSERT INTO ZWAADDRESSBOOKCONTACT (Z_PK, ZWHATSAPPID, ZLID, ZFULLNAME) VALUES
            (1, '15550100006@s.whatsapp.net', '777000111222333@lid', 'Bob');
        """
    )
    cv_conn.commit()
    cv_conn.close()

    arch_conn = archive_db.open_archive_db(str(output_root))
    # Simulate load_ios_contacts saving both phone number and ZLID for Bob
    arch_conn.execute(
        "INSERT INTO contacts (number, folder, display_name) VALUES (?, ?, ?)",
        ("15550100006", "Bob (0015550100006)", "Bob"),
    )
    arch_conn.execute(
        "INSERT INTO contacts (number, folder, display_name) VALUES (?, ?, ?)",
        ("777000111222333", "Bob (00777000111222333)", "Bob"),
    )
    arch_conn.commit()
    arch_conn.close()

    app = create_app(output_root=output_root, rescan=False)
    client = app.test_client()
    res = client.get("/api/contacts")
    assert res.status_code == 200
    summary = res.get_json()["summary"]
    assert summary["unsaved_1on1"] == 2
    assert summary["saved"] == 1
    assert summary["total"] == 3
    by_num = {c["number"]: c for c in res.get_json()["contacts"]}
    assert by_num["15550100001"]["chat_id"] == "1"
    assert by_num["15550100005"]["chat_id"] == "6"


def test_ios_pushname_strict_separation_and_hint(tmp_path):
    """Unlocked non-addressbook iOS contacts with stale push names classify as unsaved with push_name."""
    output_root = tmp_path / "archive"
    db_dir = output_root / "Whatsapp Databases"
    db_dir.mkdir(parents=True)

    conn = sqlite3.connect(str(db_dir / "ChatStorage.sqlite"))
    conn.executescript(
        """
        CREATE TABLE ZWACHATSESSION (
            Z_PK INTEGER PRIMARY KEY,
            ZCONTACTJID TEXT,
            ZCONTACTIDENTIFIER TEXT,
            ZPARTNERNAME TEXT,
            ZSESSIONTYPE INTEGER,
            ZHIDDEN INTEGER,
            ZARCHIVED INTEGER,
            ZGROUPINFO INTEGER,
            ZLASTMESSAGEDATE REAL
        );
        CREATE TABLE ZWAMESSAGE (
            Z_PK INTEGER PRIMARY KEY,
            ZCHATSESSION INTEGER,
            ZISFROMME INTEGER,
            ZMESSAGEDATE REAL,
            ZMESSAGETYPE INTEGER,
            ZTEXT TEXT,
            ZSTANZAID TEXT
        );
        CREATE TABLE ZWAPROFILEPUSHNAME (
            Z_PK INTEGER PRIMARY KEY,
            ZJID TEXT,
            ZPUSHNAME TEXT
        );
        INSERT INTO ZWACHATSESSION (Z_PK, ZCONTACTJID, ZPARTNERNAME, ZSESSIONTYPE, ZHIDDEN, ZARCHIVED, ZGROUPINFO, ZLASTMESSAGEDATE) VALUES
            (1, '15550100001@s.whatsapp.net', 'Alice', 0, 0, 0, NULL, 700000001.0),
            (2, '15550100002@s.whatsapp.net', 'Pushy Pete', 0, 0, 0, NULL, 700000002.0),
            (3, '15550100003@s.whatsapp.net', 'Custom Carol', 0, 0, 0, NULL, 700000003.0);
        INSERT INTO ZWAMESSAGE (Z_PK, ZCHATSESSION, ZISFROMME, ZMESSAGEDATE, ZMESSAGETYPE, ZTEXT, ZSTANZAID) VALUES
            (100, 1, 0, 700000001.0, 0, 'Hi Alice', 's1'),
            (101, 2, 0, 700000002.0, 0, 'Hi Pete', 's2'),
            (102, 3, 0, 700000003.0, 0, 'Hi Carol', 's3');
        INSERT INTO ZWAPROFILEPUSHNAME (Z_PK, ZJID, ZPUSHNAME) VALUES
            (1, '15550100001@s.whatsapp.net', 'Alice Push'),
            (2, '15550100002@s.whatsapp.net', 'Pushy Pete');
        """
    )
    conn.commit()
    conn.close()

    cv_conn = sqlite3.connect(str(db_dir / "ContactsV2.sqlite"))
    cv_conn.executescript(
        """
        CREATE TABLE ZWAADDRESSBOOKCONTACT (
            Z_PK INTEGER PRIMARY KEY,
            ZWHATSAPPID TEXT,
            ZLID TEXT,
            ZFULLNAME TEXT
        );
        INSERT INTO ZWAADDRESSBOOKCONTACT (Z_PK, ZWHATSAPPID, ZLID, ZFULLNAME) VALUES
            (1, '15550100001@s.whatsapp.net', NULL, 'Alice');
        """
    )
    cv_conn.commit()
    cv_conn.close()

    arch_conn = archive_db.open_archive_db(str(output_root))
    arch_conn.execute(
        "INSERT INTO contacts (number, folder, display_name, is_user_locked) VALUES (?, ?, ?, ?)",
        ("15550100001", "Alice (0015550100001)", "Alice", 0),
    )
    arch_conn.execute(
        "INSERT INTO contacts (number, folder, display_name, is_user_locked) VALUES (?, ?, ?, ?)",
        ("15550100002", "Pushy Pete (0015550100002)", "Pushy Pete", 0),
    )
    arch_conn.execute(
        "INSERT INTO contacts (number, folder, display_name, is_user_locked) VALUES (?, ?, ?, ?)",
        ("15550100003", "Custom Carol (0015550100003)", "Custom Carol", 1),
    )
    arch_conn.commit()
    arch_conn.close()

    app = create_app(output_root=output_root, rescan=False)
    client = app.test_client()
    res = client.get("/api/contacts")
    assert res.status_code == 200
    data = res.get_json()
    assert data["summary"]["saved"] == 2
    assert data["summary"]["unsaved_1on1"] == 1
    assert data["summary"]["locked"] == 1

    by_num = {c["number"]: c for c in data["contacts"]}
    assert by_num["15550100001"]["display_name"] == "Alice"
    assert by_num["15550100002"]["display_name"] == ""
    assert by_num["15550100002"]["push_name"] == "Pushy Pete"
    assert by_num["15550100003"]["display_name"] == "Custom Carol"
    assert by_num["15550100003"]["is_user_locked"] is True


def test_ios_address_book_fallback_with_lid_sqlite(tmp_path):
    """When ContactsV2.sqlite is absent, viewer resolves names from AddressBook.sqlitedb + LID.sqlite."""
    output_root = tmp_path / "archive"
    db_dir = output_root / "Whatsapp Databases"
    db_dir.mkdir(parents=True)

    conn = sqlite3.connect(str(db_dir / "ChatStorage.sqlite"))
    conn.executescript(
        """
        CREATE TABLE ZWACHATSESSION (
            Z_PK INTEGER PRIMARY KEY,
            ZCONTACTJID TEXT,
            ZPARTNERNAME TEXT,
            ZGROUPINFO INTEGER,
            ZLASTMESSAGEDATE REAL,
            ZUNREADCOUNT INTEGER DEFAULT 0,
            ZHIDDEN INTEGER DEFAULT 0,
            ZARCHIVED INTEGER DEFAULT 0
        );
        CREATE TABLE ZWAMESSAGE (
            Z_PK INTEGER PRIMARY KEY,
            ZCHATSESSION INTEGER,
            ZTEXT TEXT,
            ZMESSAGEDATE REAL,
            ZISFROMME INTEGER,
            ZFROMJID TEXT,
            ZTOJID TEXT,
            ZMESSAGETYPE INTEGER DEFAULT 0,
            ZGROUPEVENTTYPE INTEGER DEFAULT 0,
            ZSTANZAID TEXT,
            ZMEDIAITEM INTEGER,
            ZGROUPMEMBER INTEGER
        );
        CREATE TABLE ZWAMEDIAITEM (
            Z_PK INTEGER PRIMARY KEY,
            ZMESSAGE INTEGER,
            ZMEDIALOCALPATH TEXT,
            ZTITLE TEXT,
            ZMETADATA BLOB
        );
        CREATE TABLE ZWAGROUPINFO (
            Z_PK INTEGER PRIMARY KEY,
            ZCHATSESSION INTEGER
        );
        CREATE TABLE ZWAGROUPMEMBER (
            Z_PK INTEGER PRIMARY KEY,
            ZCHATSESSION INTEGER,
            ZMEMBERJID TEXT,
            ZISACTIVE INTEGER DEFAULT 1
        );
        INSERT INTO ZWACHATSESSION (Z_PK, ZCONTACTJID, ZPARTNERNAME, ZLASTMESSAGEDATE) VALUES
            (1, '15550100001@s.whatsapp.net', NULL, 700000000.0),
            (2, '777000111222333@lid', NULL, 700000001.0);
        INSERT INTO ZWAMESSAGE (Z_PK, ZCHATSESSION, ZTEXT, ZMESSAGEDATE, ZISFROMME, ZSTANZAID) VALUES
            (1, 1, 'Hello', 700000000.0, 0, 's1'),
            (2, 2, 'Hi via LID', 700000001.0, 0, 's2');
        """
    )
    conn.commit()
    conn.close()

    lid_conn = sqlite3.connect(str(db_dir / "LID.sqlite"))
    lid_conn.executescript(
        """
        CREATE TABLE ZWAZACCOUNT (ZIDENTIFIER TEXT, ZPHONENUMBER TEXT);
        INSERT INTO ZWAZACCOUNT VALUES ('777000111222333@lid', '+1-555-010-0002');
        """
    )
    lid_conn.commit()
    lid_conn.close()

    ab_conn = sqlite3.connect(str(db_dir / "AddressBook.sqlitedb"))
    ab_conn.executescript(
        """
        CREATE TABLE ABPerson (
            ROWID INTEGER PRIMARY KEY,
            First TEXT,
            Middle TEXT,
            Last TEXT,
            Prefix TEXT,
            Suffix TEXT,
            Organization TEXT,
            DisplayName TEXT,
            CompositeNameFallback TEXT,
            PersonLink INTEGER DEFAULT -1
        );
        CREATE TABLE ABMultiValue (
            UID INTEGER PRIMARY KEY,
            record_id INTEGER,
            property INTEGER,
            value TEXT
        );
        INSERT INTO ABPerson (ROWID, First, Last) VALUES
            (1, 'Alice', 'AddressBook'),
            (2, 'Bob', 'LidResolved');
        INSERT INTO ABMultiValue (UID, record_id, property, value) VALUES
            (10, 1, 3, '15550100001'),
            (11, 2, 3, '+1 (555) 010-0002');
        """
    )
    ab_conn.commit()
    ab_conn.close()

    arch_conn = archive_db.open_archive_db(str(output_root))
    arch_conn.close()

    app = create_app(output_root=output_root, rescan=False)
    client = app.test_client()
    res = client.get("/api/chats")
    assert res.status_code == 200
    chats = {str(c["id"]): c["display_name"] for c in res.get_json()}
    assert chats["1"] == "Alice AddressBook"
    assert chats["2"] == "Bob LidResolved"


def test_android_migrated_number_resolves_in_viewer_and_contacts_api(tmp_path):
    from wab_viewer.db_cache import _ensure_jid_map_resolved, load_android_number_change_map
    from wab_viewer.queries.calls import _get_contacts_lookup

    output_root = tmp_path / "archive"
    output_root.mkdir()

    msgstore_conn = sqlite3.connect(str(output_root / "msgstore.db"))
    msgstore_conn.executescript(
        """
        CREATE TABLE jid (
            _id INTEGER PRIMARY KEY,
            user TEXT,
            server TEXT,
            raw_string TEXT
        );
        CREATE TABLE chat (
            _id INTEGER PRIMARY KEY,
            jid_row_id INTEGER,
            subject TEXT,
            hidden INTEGER DEFAULT 0,
            sort_timestamp INTEGER DEFAULT 0,
            last_message_row_id INTEGER
        );
        CREATE TABLE message (
            _id INTEGER PRIMARY KEY,
            chat_row_id INTEGER,
            from_me INTEGER,
            timestamp INTEGER,
            text_data TEXT,
            message_type INTEGER DEFAULT 0,
            sender_jid_row_id INTEGER
        );
        CREATE TABLE message_system_number_change (
            message_row_id INTEGER PRIMARY KEY,
            old_jid_row_id INTEGER,
            new_jid_row_id INTEGER
        );
        -- Transitive chain: A (15550100001) -> B (15550100002) -> C (15550100003)
        INSERT INTO jid VALUES
            (1, '15550100001', 's.whatsapp.net', '15550100001@s.whatsapp.net'),
            (2, '15550100002', 's.whatsapp.net', '15550100002@s.whatsapp.net'),
            (3, '15550100003', 's.whatsapp.net', '15550100003@s.whatsapp.net');
        INSERT INTO chat VALUES
            (10, 1, NULL, 0, 1700000001000, 100),
            (11, 3, NULL, 0, 1700000002000, 101);
        INSERT INTO message VALUES
            (100, 10, 0, 1700000001000, 'Old number chat', 0, 1),
            (101, 11, 0, 1700000002000, 'New number chat', 0, 3);
        INSERT INTO message_system_number_change VALUES
            (200, 1, 2),
            (201, 2, 3);
        """
    )
    msgstore_conn.commit()

    arch_conn = archive_db.open_archive_db(str(output_root))
    arch_conn.execute(
        "INSERT INTO contacts (number, folder, display_name) VALUES (?, ?, ?)",
        ("15550100003", "Alice Carter (0015550100003)", "Alice Carter"),
    )
    arch_conn.commit()

    # 1. Helper resolves transitive chain A -> C and B -> C
    chain = load_android_number_change_map(msgstore_conn)
    assert chain == {"15550100001": "15550100003", "15550100002": "15550100003"}

    # 2. _contacts_resolved propagates canonical contact to old numbers
    _ensure_jid_map_resolved(msgstore_conn, arch_conn)
    resolved = dict(
        msgstore_conn.execute(
            "SELECT clean_number, display_name FROM _contacts_resolved"
        ).fetchall()
    )
    assert resolved["15550100001"] == "Alice Carter"
    assert resolved["15550100002"] == "Alice Carter"
    assert resolved["15550100003"] == "Alice Carter"

    # 3. Call/starred lookup resolves migrated numbers
    lookup = _get_contacts_lookup(arch_conn, msgstore_conn)
    assert lookup["15550100001"] == "Alice Carter"
    assert lookup["15550100002"] == "Alice Carter"
    assert lookup["15550100003"] == "Alice Carter"

    msgstore_conn.close()
    arch_conn.close()

    # 4. /api/contacts surfaces display_name for old migrated chat instead of Unknown
    app = create_app(output_root=output_root, rescan=False)
    client = app.test_client()
    res = client.get("/api/contacts")
    assert res.status_code == 200
    by_num = {c["number"]: c for c in res.get_json()["contacts"]}
    assert by_num["15550100001"]["display_name"] == "Alice Carter"
    assert by_num["15550100003"]["display_name"] == "Alice Carter"


def test_android_migrated_siblings_and_empty_name_propagation(tmp_path):
    """Sibling old numbers and empty display_name rows inherit the named family member."""
    from wab_viewer.db_cache import _ensure_jid_map_resolved, load_android_number_change_map
    from wab_viewer.queries.calls import _get_contacts_lookup

    output_root = tmp_path / "archive"
    output_root.mkdir()
    msgstore_path = output_root / "msgstore.db"
    msgstore_conn = sqlite3.connect(str(msgstore_path))
    msgstore_conn.executescript(
        """
        CREATE TABLE jid (
            _id INTEGER PRIMARY KEY,
            user TEXT,
            server TEXT,
            raw_string TEXT
        );
        CREATE TABLE chat (
            _id INTEGER PRIMARY KEY,
            jid_row_id INTEGER,
            subject TEXT,
            hidden INTEGER DEFAULT 0,
            sort_timestamp INTEGER DEFAULT 0,
            last_message_row_id INTEGER
        );
        CREATE TABLE message (
            _id INTEGER PRIMARY KEY,
            chat_row_id INTEGER,
            from_me INTEGER,
            timestamp INTEGER,
            text_data TEXT,
            message_type INTEGER DEFAULT 0,
            sender_jid_row_id INTEGER
        );
        CREATE TABLE message_system_number_change (
            message_row_id INTEGER PRIMARY KEY,
            old_jid_row_id INTEGER,
            new_jid_row_id INTEGER
        );
        -- Sibling old numbers: A -> C, B -> C; only A is named, B has empty name, C is missing
        -- Plus a non-phone LID row sharing the same table
        INSERT INTO jid VALUES
            (1, '15550100011', 's.whatsapp.net', '15550100011@s.whatsapp.net'),
            (2, '15550100012', 's.whatsapp.net', '15550100012@s.whatsapp.net'),
            (3, '15550100013', 's.whatsapp.net', '15550100013@s.whatsapp.net'),
            (4, '99990100011', 'lid', '99990100011@lid');
        INSERT INTO chat VALUES
            (10, 1, NULL, 0, 1700000001000, 100),
            (11, 2, NULL, 0, 1700000002000, 101),
            (12, 3, NULL, 0, 1700000003000, 102);
        INSERT INTO message VALUES
            (100, 10, 0, 1700000001000, 'Old A', 0, 1),
            (101, 11, 0, 1700000002000, 'Old B', 0, 2),
            (102, 12, 0, 1700000003000, 'New C', 0, 3);
        INSERT INTO message_system_number_change VALUES
            (200, 1, 3),
            (201, 2, 3),
            (202, 4, 3);
        """
    )
    msgstore_conn.commit()

    arch_conn = archive_db.open_archive_db(str(output_root))
    arch_conn.execute(
        "INSERT INTO contacts (number, folder, display_name) VALUES (?, ?, ?)",
        ("15550100011", "Bob Stone (0015550100011)", "Bob Stone"),
    )
    arch_conn.execute(
        "INSERT INTO contacts (number, folder, display_name) VALUES (?, ?, ?)",
        ("15550100012", "0015550100012", ""),
    )
    arch_conn.commit()

    chain = load_android_number_change_map(msgstore_conn)
    assert chain == {"15550100011": "15550100013", "15550100012": "15550100013"}
    assert "99990100011" not in chain

    _ensure_jid_map_resolved(msgstore_conn, arch_conn)
    resolved = dict(
        msgstore_conn.execute(
            "SELECT clean_number, display_name FROM _contacts_resolved"
        ).fetchall()
    )
    assert resolved["15550100011"] == "Bob Stone"
    assert resolved["15550100012"] == "Bob Stone"
    assert resolved["15550100013"] == "Bob Stone"

    lookup = _get_contacts_lookup(arch_conn, msgstore_conn)
    assert lookup["15550100011"] == "Bob Stone"
    assert lookup["15550100012"] == "Bob Stone"
    assert lookup["15550100013"] == "Bob Stone"

    msgstore_conn.close()
    arch_conn.close()

    app = create_app(output_root=output_root, rescan=False)
    client = app.test_client()
    res = client.get("/api/contacts")
    assert res.status_code == 200
    by_num = {c["number"]: c for c in res.get_json()["contacts"]}
    assert by_num["15550100011"]["display_name"] == "Bob Stone"
    assert by_num["15550100012"]["display_name"] == "Bob Stone"
    assert by_num["15550100013"]["display_name"] == "Bob Stone"


class TestContactsIoAuditFixes:
    """Regression tests for vCard/CSV parsing and suffix matching hardening."""

    def test_vcf_qp_soft_breaks_before_rfc_folding(self) -> None:
        vcf = (
            b"BEGIN:VCARD\r\n"
            b"VERSION:2.1\r\n"
            b"FN;CHARSET=UTF-8;ENCODING=QUOTED-PRINTABLE:Al=\r\n"
            b" ice=20=\r\n"
            b"=C3=A9\r\n"
            b"TEL:+15550101234\r\n"
            b"END:VCARD\r\n"
        )
        entries = parse_contact_file("contacts.vcf", vcf)
        assert len(entries) == 1
        assert entries[0].name == "Al ice é"
        assert entries[0].digits == "15550101234"

    def test_vcf_utf16_and_cp1252_decoding(self) -> None:
        vcf_text = "BEGIN:VCARD\r\nVERSION:3.0\r\nFN:José Café\r\nTEL:+15550102222\r\nEND:VCARD\r\n"
        entries_u16 = parse_contact_file("contacts.vcf", vcf_text.encode("utf-16"))
        assert len(entries_u16) == 1
        assert entries_u16[0].name == "José Café"

        entries_cp1252 = parse_contact_file("contacts.vcf", vcf_text.encode("cp1252"))
        assert len(entries_cp1252) == 1
        assert entries_cp1252[0].name == "José Café"

    def test_vcf_n_unescaped_semicolon_split_and_tel_uri_strip(self) -> None:
        vcf = (
            b"BEGIN:VCARD\r\n"
            b"VERSION:3.0\r\n"
            rb"N:Doe\;Jr;John;Mid\\Name"
            b"\r\n"
            b"TEL:tel:+1-555-010-9999;ext=42;phone-context=+1\r\n"
            b"END:VCARD\r\n"
        )
        entries = parse_contact_file("contacts.vcf", vcf)
        assert len(entries) == 1
        assert entries[0].name == r"John Mid\Name Doe;Jr"
        assert entries[0].digits == "15550109999"

    def test_csv_preserves_duplicate_phone_headers_and_large_fields(self) -> None:
        big_note = "x" * (200 * 1024)
        csv_data = (
            f"Name,Phone,Phone,Notes\r\nAlice,+15550101111,+15550102222,{big_note}\r\n"
        ).encode()
        entries = parse_contact_file("contacts.csv", csv_data)
        assert [e.digits for e in entries] == ["15550101111", "15550102222"]

    def test_suffix_match_rejects_conflicting_country_prefixes(self) -> None:
        archive = [{"number": "442079460958", "display_name": "", "folder": "UK"}]
        uk_entry = parse_contact_file(
            "uk.vcf", b"BEGIN:VCARD\nFN:UK Contact\nTEL:02079460958\nEND:VCARD\n"
        )
        us_entry = parse_contact_file(
            "us.vcf", b"BEGIN:VCARD\nFN:US Contact\nTEL:+12079460958\nEND:VCARD\n"
        )

        uk_result = match_imported_contacts(uk_entry, archive)
        assert len(uk_result["unsaved_matches"]) == 1

        us_result = match_imported_contacts(us_entry, archive)
        assert us_result["unsaved_matches"] == []
        assert us_result["unmatched_count"] == 1
