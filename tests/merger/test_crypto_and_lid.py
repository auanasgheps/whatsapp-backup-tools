"""Unit tests for crypto key resolution, unpack validation, and post-restore LID migration.

Tests resolve_e2e_key and migrate_restored_backup_to_lid across split chats,
account_jid_row_id linking, and companion device sender re-pointing with synthetic data.
"""

from __future__ import annotations

import logging
import os
import sqlite3
import zipfile
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest
from wab_archiver import merger as increment_merger

logger = logging.getLogger(__name__)


class TestKeyResolution:
    """Tests for resolve_e2e_key across various key file formats."""

    @pytest.fixture(autouse=True)
    def mock_key_factory(self):
        class MockKeyFactory:
            @staticmethod
            def new(candidate):
                if isinstance(candidate, str) and os.path.isfile(candidate):
                    try:
                        data = Path(candidate).read_bytes()
                        if len(data) == 32:
                            return "MOCK_KEY_32"
                    except OSError:
                        pass
                if isinstance(candidate, (bytes, str)) and len(candidate) in (32, 64):
                    return f"MOCK_KEY_{len(candidate)}"
                return None

        mock_module = MagicMock()
        mock_module.KeyFactory = MockKeyFactory
        with patch.dict(
            "sys.modules",
            {
                "wa_crypt_tools": MagicMock(),
                "wa_crypt_tools.lib": MagicMock(),
                "wa_crypt_tools.lib.key": MagicMock(),
                "wa_crypt_tools.lib.key.keyfactory": mock_module,
            },
        ):
            yield

    def test_resolve_key_from_binary_file(self, tmp_path) -> None:
        key_bytes = b"\x01\x23\x45\x67" * 8  # 32 bytes
        key_file = tmp_path / "msgstore.key"
        key_file.write_bytes(key_bytes)

        resolved = increment_merger.resolve_e2e_key(str(key_file), logger)
        assert resolved == "MOCK_KEY_32"

    def test_resolve_key_from_hex_text_file(self, tmp_path) -> None:
        hex_str = "0123456789abcdef" * 4  # 64 hex chars = 32 bytes
        key_file = tmp_path / "key.txt"
        key_file.write_text(f"  \n{hex_str}\n  ", encoding="utf-8")

        resolved = increment_merger.resolve_e2e_key(str(key_file), logger)
        assert resolved == "MOCK_KEY_64"

    def test_resolve_key_invalid_lengths_raise_or_return_none(self, tmp_path) -> None:
        # 16 bytes is invalid for WhatsApp 256-bit AES GCM key
        short_file = tmp_path / "short.key"
        short_file.write_bytes(b"\x00" * 16)
        with pytest.raises(ValueError, match="Could not load decryption key"):
            increment_merger.resolve_e2e_key(str(short_file), logger)

        # Invalid hex characters or short string
        bad_hex_file = tmp_path / "bad_hex.txt"
        bad_hex_file.write_text("ZZZZ", encoding="utf-8")
        with pytest.raises(ValueError, match="Could not load decryption key"):
            increment_merger.resolve_e2e_key(str(bad_hex_file), logger)

        # Non-existent file
        with pytest.raises(ValueError, match="Could not load decryption key"):
            increment_merger.resolve_e2e_key(str(tmp_path / "non_existent.key"), logger)


class TestPostRestoreLidMigration:
    """Tests for migrate_restored_backup_to_lid Step A, B, C, D."""

    def _setup_migration_db(self, db_path) -> sqlite3.Connection:
        conn = sqlite3.connect(db_path)
        conn.executescript("""
            CREATE TABLE jid (
                _id INTEGER PRIMARY KEY AUTOINCREMENT,
                user TEXT NOT NULL,
                server TEXT NOT NULL,
                agent INTEGER DEFAULT 0,
                device INTEGER DEFAULT 0,
                type INTEGER DEFAULT 0,
                raw_string TEXT
            );

            CREATE TABLE jid_map (
                _id INTEGER PRIMARY KEY AUTOINCREMENT,
                jid_row_id INTEGER NOT NULL,
                lid_row_id INTEGER NOT NULL
            );

            CREATE TABLE chat (
                _id INTEGER PRIMARY KEY AUTOINCREMENT,
                jid_row_id INTEGER NOT NULL,
                hidden INTEGER DEFAULT 0,
                account_jid_row_id INTEGER DEFAULT 0,
                subject TEXT,
                created_timestamp INTEGER DEFAULT 0,
                sort_timestamp INTEGER DEFAULT 0,
                last_message_row_id INTEGER,
                display_message_row_id INTEGER
            );

            CREATE TABLE message (
                _id INTEGER PRIMARY KEY AUTOINCREMENT,
                chat_row_id INTEGER NOT NULL,
                from_me INTEGER NOT NULL,
                key_id TEXT NOT NULL,
                sender_jid_row_id INTEGER,
                timestamp INTEGER,
                message_type INTEGER DEFAULT 0,
                text_data TEXT
            );

            CREATE TABLE message_quoted (
                message_row_id INTEGER PRIMARY KEY,
                chat_row_id INTEGER NOT NULL,
                parent_message_chat_row_id INTEGER NOT NULL,
                from_me INTEGER NOT NULL,
                sender_jid_row_id INTEGER,
                key_id TEXT NOT NULL,
                timestamp INTEGER,
                message_type INTEGER,
                text_data TEXT
            );

            CREATE TABLE receipt_user (
                _id INTEGER PRIMARY KEY AUTOINCREMENT,
                message_row_id INTEGER NOT NULL,
                receipt_user_jid_row_id INTEGER NOT NULL,
                receipt_timestamp INTEGER,
                read_timestamp INTEGER,
                played_timestamp INTEGER
            );

            CREATE TABLE message_add_on (
                _id INTEGER PRIMARY KEY AUTOINCREMENT,
                message_row_id INTEGER NOT NULL,
                chat_row_id INTEGER NOT NULL,
                from_me INTEGER NOT NULL,
                sender_jid_row_id INTEGER,
                key_id TEXT NOT NULL
            );
        """)
        return conn

    def test_step_a_links_account_jid_row_id(self, tmp_path) -> None:
        conn = self._setup_migration_db(tmp_path / "test_step_a.db")
        cur = conn.cursor()

        # Insert phone JID and LID JID
        cur.execute(
            "INSERT INTO jid (user, server, raw_string) VALUES ('5550100', 's.whatsapp.net', '5550100@s.whatsapp.net')"
        )
        phone_jid_id = cur.lastrowid
        cur.execute(
            "INSERT INTO jid (user, server, raw_string) VALUES ('9990100', 'lid', '9990100@lid')"
        )
        lid_jid_id = cur.lastrowid

        # Insert mapping
        cur.execute(
            "INSERT INTO jid_map (jid_row_id, lid_row_id) VALUES (?, ?)", (phone_jid_id, lid_jid_id)
        )

        # Insert chat with account_jid_row_id = 0
        cur.execute(
            "INSERT INTO chat (jid_row_id, account_jid_row_id) VALUES (?, 0)", (phone_jid_id,)
        )
        chat_id = cur.lastrowid
        conn.commit()

        increment_merger.migrate_restored_backup_to_lid(conn, logger)
        conn.commit()

        updated_chat = cur.execute(
            "SELECT account_jid_row_id FROM chat WHERE _id = ?", (chat_id,)
        ).fetchone()
        assert updated_chat[0] == lid_jid_id
        conn.close()

    def test_step_b_consolidates_split_phone_and_lid_chats(self, tmp_path) -> None:
        conn = self._setup_migration_db(tmp_path / "test_step_b.db")
        cur = conn.cursor()

        cur.execute(
            "INSERT INTO jid (user, server, raw_string) VALUES ('5550100', 's.whatsapp.net', '5550100@s.whatsapp.net')"
        )
        phone_jid_id = cur.lastrowid
        cur.execute(
            "INSERT INTO jid (user, server, raw_string) VALUES ('9990100', 'lid', '9990100@lid')"
        )
        lid_jid_id = cur.lastrowid

        cur.execute(
            "INSERT INTO jid_map (jid_row_id, lid_row_id) VALUES (?, ?)", (phone_jid_id, lid_jid_id)
        )

        cur.execute(
            "INSERT INTO chat (jid_row_id, sort_timestamp) VALUES (?, 1000)", (phone_jid_id,)
        )
        phone_chat_id = cur.lastrowid

        cur.execute("INSERT INTO chat (jid_row_id, sort_timestamp) VALUES (?, 2000)", (lid_jid_id,))
        lid_chat_id = cur.lastrowid

        # Put a message in the LID chat
        cur.execute(
            "INSERT INTO message (chat_row_id, from_me, key_id, text_data, timestamp) VALUES (?, 0, 'SPLIT_MSG_1', 'Hello in LID chat', 2000)",
            (lid_chat_id,),
        )
        msg_id = cur.lastrowid
        conn.commit()

        increment_merger.migrate_restored_backup_to_lid(conn, logger)
        conn.commit()

        # The message should be repointed to phone_chat_id
        msg_row = cur.execute("SELECT chat_row_id FROM message WHERE _id = ?", (msg_id,)).fetchone()
        assert msg_row[0] == phone_chat_id

        # The duplicate LID chat should be hidden
        lid_chat_row = cur.execute(
            "SELECT hidden FROM chat WHERE _id = ?", (lid_chat_id,)
        ).fetchone()
        assert lid_chat_row[0] == 1
        conn.close()

    def test_step_d_repoints_companion_senders_to_canonical_primary_jid(self, tmp_path) -> None:
        conn = self._setup_migration_db(tmp_path / "test_step_d.db")
        cur = conn.cursor()

        # Primary JID (device = 0)
        cur.execute(
            "INSERT INTO jid (user, server, device, raw_string) VALUES ('5550999', 's.whatsapp.net', 0, '5550999@s.whatsapp.net')"
        )
        pri_jid_id = cur.lastrowid

        # Companion JID (device = 1)
        cur.execute(
            "INSERT INTO jid (user, server, device, raw_string) VALUES ('5550999', 's.whatsapp.net', 1, '5550999.1:0@s.whatsapp.net')"
        )
        comp_jid_id = cur.lastrowid

        cur.execute("INSERT INTO chat (jid_row_id) VALUES (?)", (pri_jid_id,))
        chat_id = cur.lastrowid

        # Message with companion sender_jid_row_id
        cur.execute(
            "INSERT INTO message (chat_row_id, from_me, key_id, sender_jid_row_id, text_data, timestamp) "
            "VALUES (?, 0, 'COMP_MSG_1', ?, 'Sent from desktop companion', 1729000100)",
            (chat_id, comp_jid_id),
        )
        msg_id = cur.lastrowid

        # Add-on with companion sender
        cur.execute(
            "INSERT INTO message_add_on (message_row_id, chat_row_id, from_me, sender_jid_row_id, key_id) "
            "VALUES (?, ?, 0, ?, 'ADDON_COMP_1')",
            (msg_id, chat_id, comp_jid_id),
        )

        # Receipt with companion user
        cur.execute(
            "INSERT INTO receipt_user (message_row_id, receipt_user_jid_row_id, read_timestamp) VALUES (?, ?, 1729000200)",
            (msg_id, comp_jid_id),
        )
        conn.commit()

        increment_merger.migrate_restored_backup_to_lid(conn, logger)
        conn.commit()

        # Message sender should now be primary JID
        msg_res = cur.execute(
            "SELECT sender_jid_row_id FROM message WHERE _id = ?", (msg_id,)
        ).fetchone()
        assert msg_res[0] == pri_jid_id

        # Add-on sender should now be primary JID
        ao_res = cur.execute(
            "SELECT sender_jid_row_id FROM message_add_on WHERE message_row_id = ?", (msg_id,)
        ).fetchone()
        assert ao_res[0] == pri_jid_id

        # Receipt user should now be primary JID
        rcpt_res = cur.execute(
            "SELECT receipt_user_jid_row_id FROM receipt_user WHERE message_row_id = ?", (msg_id,)
        ).fetchone()
        assert rcpt_res[0] == pri_jid_id

        conn.close()

    def test_migrate_restored_backup_to_lid_consolidates_split_chats(self) -> None:
        """Verify Step B consolidates messages from shadow LID chat into primary phone chat."""
        conn = sqlite3.connect(":memory:")
        cur = conn.cursor()
        cur.executescript("""
            CREATE TABLE jid (_id INTEGER PRIMARY KEY, user TEXT NOT NULL, server TEXT NOT NULL, device INTEGER DEFAULT 0, raw_string TEXT);
            CREATE TABLE jid_map (lid_row_id INTEGER PRIMARY KEY, jid_row_id INTEGER NOT NULL);
            CREATE TABLE chat (_id INTEGER PRIMARY KEY AUTOINCREMENT, jid_row_id INTEGER NOT NULL, account_jid_row_id INTEGER, hidden INTEGER DEFAULT 0);
            CREATE TABLE message (_id INTEGER PRIMARY KEY AUTOINCREMENT, chat_row_id INTEGER NOT NULL, text_data TEXT);
            CREATE TABLE message_media (_id INTEGER PRIMARY KEY AUTOINCREMENT, message_row_id INTEGER, chat_row_id INTEGER NOT NULL);
            CREATE TABLE message_quoted (_id INTEGER PRIMARY KEY AUTOINCREMENT, chat_row_id INTEGER NOT NULL, parent_message_chat_row_id INTEGER NOT NULL);
        """)

        cur.execute(
            "INSERT INTO jid VALUES (1, '5550100', 's.whatsapp.net', 0, '5550100@s.whatsapp.net')"
        )
        cur.execute("INSERT INTO jid VALUES (2, '9990100', 'lid', 0, '9990100@lid')")
        cur.execute("INSERT INTO jid_map VALUES (2, 1)")

        cur.execute("INSERT INTO chat (_id, jid_row_id, account_jid_row_id) VALUES (100, 1, NULL)")
        cur.execute("INSERT INTO chat (_id, jid_row_id, account_jid_row_id) VALUES (200, 2, NULL)")

        cur.execute(
            "INSERT INTO message (chat_row_id, text_data) VALUES (100, 'Message in phone chat')"
        )
        cur.execute(
            "INSERT INTO message (chat_row_id, text_data) VALUES (200, 'Message in LID shadow chat')"
        )
        lid_msg_id = cur.lastrowid
        cur.execute(
            "INSERT INTO message_media (message_row_id, chat_row_id) VALUES (?, 200)", (lid_msg_id,)
        )
        cur.execute(
            "INSERT INTO message_quoted (chat_row_id, parent_message_chat_row_id) VALUES (200, 200)"
        )
        conn.commit()

        increment_merger.migrate_restored_backup_to_lid(conn, logger)
        conn.commit()

        assert cur.execute("SELECT hidden FROM chat WHERE _id = 200").fetchone()[0] == 1
        assert cur.execute("SELECT hidden FROM chat WHERE _id = 100").fetchone()[0] == 0
        c100 = cur.execute("SELECT account_jid_row_id FROM chat WHERE _id = 100").fetchone()
        assert c100 is not None
        assert c100[0] == 2

        msg_chats = [r[0] for r in cur.execute("SELECT chat_row_id FROM message").fetchall()]
        assert msg_chats == [100, 100]
        media_chat = cur.execute("SELECT chat_row_id FROM message_media").fetchone()[0]
        assert media_chat == 100
        q_chats = cur.execute(
            "SELECT chat_row_id, parent_message_chat_row_id FROM message_quoted"
        ).fetchone()
        assert q_chats == (100, 100)
        conn.close()

    def test_step_a_and_b_respect_unique_account_jid_row_id(self) -> None:
        """Verify Step A and Step B never raise IntegrityError on UNIQUE(chat.account_jid_row_id)."""
        conn = sqlite3.connect(":memory:")
        cur = conn.cursor()
        cur.executescript("""
            CREATE TABLE jid (_id INTEGER PRIMARY KEY, user TEXT NOT NULL, server TEXT NOT NULL, device INTEGER DEFAULT 0, raw_string TEXT);
            CREATE TABLE jid_map (lid_row_id INTEGER PRIMARY KEY, jid_row_id INTEGER NOT NULL);
            CREATE TABLE chat (_id INTEGER PRIMARY KEY AUTOINCREMENT, jid_row_id INTEGER NOT NULL, account_jid_row_id INTEGER, hidden INTEGER DEFAULT 0);
            CREATE UNIQUE INDEX chat_account_jid_row_id_index ON chat (account_jid_row_id);
            CREATE TABLE message (_id INTEGER PRIMARY KEY AUTOINCREMENT, chat_row_id INTEGER NOT NULL, text_data TEXT);
        """)

        cur.execute(
            "INSERT INTO jid VALUES (1, '5550101', 's.whatsapp.net', 0, '5550101@s.whatsapp.net')"
        )
        cur.execute("INSERT INTO jid VALUES (2, '9990101', 'lid', 0, '9990101@lid')")
        cur.execute(
            "INSERT INTO jid VALUES (3, '5550102', 's.whatsapp.net', 0, '5550102@s.whatsapp.net')"
        )
        cur.execute("INSERT INTO jid VALUES (4, '9990102', 'lid', 0, '9990102@lid')")
        cur.execute("INSERT INTO jid_map VALUES (2, 1)")
        cur.execute("INSERT INTO jid_map VALUES (4, 3)")

        # Case 1: shadow LID chat 200 already holds account_jid_row_id = 2
        cur.execute("INSERT INTO chat (_id, jid_row_id, account_jid_row_id) VALUES (100, 1, NULL)")
        cur.execute("INSERT INTO chat (_id, jid_row_id, account_jid_row_id) VALUES (200, 2, 2)")
        cur.execute("INSERT INTO message (chat_row_id, text_data) VALUES (200, 'From shadow LID')")

        # Case 2: unrelated chat 400 (different jid_row_id) already holds account_jid_row_id = 4
        cur.execute(
            "INSERT INTO jid VALUES (5, '5550105', 's.whatsapp.net', 0, '5550105@s.whatsapp.net')"
        )
        cur.execute("INSERT INTO chat (_id, jid_row_id, account_jid_row_id) VALUES (300, 3, NULL)")
        cur.execute("INSERT INTO chat (_id, jid_row_id, account_jid_row_id) VALUES (350, 4, NULL)")
        cur.execute("INSERT INTO chat (_id, jid_row_id, account_jid_row_id) VALUES (400, 5, 4)")
        cur.execute(
            "INSERT INTO message (chat_row_id, text_data) VALUES (350, 'From split LID 350')"
        )
        conn.commit()

        increment_merger.migrate_restored_backup_to_lid(conn, logger)
        conn.commit()

        # Case 1 transferred ownership cleanly from shadow chat 200 to phone chat 100
        assert cur.execute("SELECT account_jid_row_id FROM chat WHERE _id = 100").fetchone()[0] == 2
        assert (
            cur.execute("SELECT account_jid_row_id FROM chat WHERE _id = 200").fetchone()[0] is None
        )
        assert cur.execute("SELECT hidden FROM chat WHERE _id = 200").fetchone()[0] == 1
        assert (
            cur.execute(
                "SELECT chat_row_id FROM message WHERE text_data = 'From shadow LID'"
            ).fetchone()[0]
            == 100
        )

        # Case 2 consolidated messages without stealing account_jid_row_id from chat 400
        assert (
            cur.execute("SELECT account_jid_row_id FROM chat WHERE _id = 300").fetchone()[0] is None
        )
        assert cur.execute("SELECT account_jid_row_id FROM chat WHERE _id = 400").fetchone()[0] == 4
        assert (
            cur.execute(
                "SELECT chat_row_id FROM message WHERE text_data = 'From split LID 350'"
            ).fetchone()[0]
            == 300
        )
        conn.close()

    def test_step_a_multi_lid_jid_map_falls_back_to_unclaimed_lid(self) -> None:
        """When a phone jid has multiple jid_map LIDs and the first is already claimed, pick the unclaimed one."""
        conn = sqlite3.connect(":memory:")
        cur = conn.cursor()
        cur.executescript("""
            CREATE TABLE jid (_id INTEGER PRIMARY KEY, user TEXT NOT NULL, server TEXT NOT NULL, device INTEGER DEFAULT 0, raw_string TEXT);
            CREATE TABLE jid_map (lid_row_id INTEGER PRIMARY KEY, jid_row_id INTEGER NOT NULL);
            CREATE TABLE chat (_id INTEGER PRIMARY KEY AUTOINCREMENT, jid_row_id INTEGER NOT NULL, account_jid_row_id INTEGER, hidden INTEGER DEFAULT 0);
            CREATE UNIQUE INDEX chat_account_jid_row_id_index ON chat (account_jid_row_id);
            CREATE TABLE message (_id INTEGER PRIMARY KEY AUTOINCREMENT, chat_row_id INTEGER NOT NULL, text_data TEXT);
        """)

        cur.executemany(
            "INSERT INTO jid VALUES (?, ?, ?, 0, ?)",
            [
                (1, "15550101001", "s.whatsapp.net", "15550101001@s.whatsapp.net"),
                (2, "15550101002", "s.whatsapp.net", "15550101002@s.whatsapp.net"),
                (10, "9990101001", "lid", "9990101001@lid"),
                (11, "9990101002", "lid", "9990101002@lid"),
            ],
        )
        # Phone jid 1 maps to both lid 10 (already claimed by chat 50) and lid 11 (unclaimed)
        cur.executemany("INSERT INTO jid_map VALUES (?, ?)", [(10, 1), (11, 1)])
        cur.execute("INSERT INTO chat (_id, jid_row_id, account_jid_row_id) VALUES (50, 2, 10)")
        cur.execute("INSERT INTO chat (_id, jid_row_id, account_jid_row_id) VALUES (60, 1, NULL)")
        conn.commit()

        increment_merger.migrate_restored_backup_to_lid(conn, logger)
        conn.commit()

        assert cur.execute("SELECT account_jid_row_id FROM chat WHERE _id = 50").fetchone()[0] == 10
        assert cur.execute("SELECT account_jid_row_id FROM chat WHERE _id = 60").fetchone()[0] == 11
        conn.close()


class TestArchiveDecryptionAndUnpack:
    """Tests for decrypt_increment_archive and unpack_increment_archive."""

    def test_decrypt_increment_archive_success(self, tmp_path) -> None:
        enc_file = tmp_path / "msgstore-increment-1.crypt15"
        enc_file.write_bytes(b"SYNTHETIC_ENCRYPTED_HEADER_AND_PAYLOAD")

        dest_zip = tmp_path / "out.zip"

        mock_db_obj = MagicMock()
        mock_db_obj.decrypt.return_value = b"PK\x03\x04\x00\x00synthetic_zip_content"

        mock_db_factory = MagicMock()
        mock_db_factory.from_file.return_value = mock_db_obj

        mock_key = MagicMock()

        with patch.dict(
            "sys.modules",
            {
                "wa_crypt_tools": MagicMock(),
                "wa_crypt_tools.lib": MagicMock(),
                "wa_crypt_tools.lib.db": MagicMock(),
                "wa_crypt_tools.lib.db.dbfactory": MagicMock(DatabaseFactory=mock_db_factory),
            },
        ):
            res_path = increment_merger.decrypt_increment_archive(
                str(enc_file), mock_key, str(dest_zip), logger
            )

        assert res_path == str(dest_zip)
        assert os.path.isfile(dest_zip)
        assert Path(dest_zip).read_bytes().startswith(b"PK\x03\x04")

    def test_decrypt_increment_archive_corrupt_header_raises(self, tmp_path) -> None:
        enc_file = tmp_path / "corrupt.crypt15"
        enc_file.write_bytes(b"BAD_HEADER")
        dest_zip = tmp_path / "out.zip"

        mock_db_factory = MagicMock()
        mock_db_factory.from_file.return_value = None

        with patch.dict(
            "sys.modules",
            {
                "wa_crypt_tools": MagicMock(),
                "wa_crypt_tools.lib": MagicMock(),
                "wa_crypt_tools.lib.db": MagicMock(),
                "wa_crypt_tools.lib.db.dbfactory": MagicMock(DatabaseFactory=mock_db_factory),
            },
        ):
            with pytest.raises(ValueError, match="Failed to parse encrypted database header"):
                increment_merger.decrypt_increment_archive(
                    str(enc_file), MagicMock(), str(dest_zip), logger
                )

    def test_decrypt_increment_archive_bad_zip_magic_raises(self, tmp_path) -> None:
        enc_file = tmp_path / "bad_magic.crypt15"
        enc_file.write_bytes(b"PAYLOAD")
        dest_zip = tmp_path / "out.zip"

        mock_db_obj = MagicMock()
        mock_db_obj.decrypt.return_value = b"NOT_A_ZIP_MAGIC"

        mock_db_factory = MagicMock()
        mock_db_factory.from_file.return_value = mock_db_obj

        with patch.dict(
            "sys.modules",
            {
                "wa_crypt_tools": MagicMock(),
                "wa_crypt_tools.lib": MagicMock(),
                "wa_crypt_tools.lib.db": MagicMock(),
                "wa_crypt_tools.lib.db.dbfactory": MagicMock(DatabaseFactory=mock_db_factory),
            },
        ):
            with pytest.raises(ValueError, match="is not a valid ZIP archive"):
                increment_merger.decrypt_increment_archive(
                    str(enc_file), MagicMock(), str(dest_zip), logger
                )

    def test_unpack_increment_archive_unencrypted_zip(self, tmp_path) -> None:
        zip_file = tmp_path / "unencrypted.zip"
        dest_dir = tmp_path / "unpacked"

        with zipfile.ZipFile(str(zip_file), "w") as z:
            z.writestr("messages.bin", b"SYNTHETIC_MESSAGES_BIN")

        out = increment_merger.unpack_increment_archive(str(zip_file), None, str(dest_dir), logger)
        assert out == str(dest_dir)
        assert (dest_dir / "messages.bin").read_bytes() == b"SYNTHETIC_MESSAGES_BIN"

    def test_unpack_increment_archive_encrypted_flow(self, tmp_path) -> None:
        enc_file = tmp_path / "encrypted.crypt15"
        enc_file.write_bytes(b"ENCRYPTED_BYTES")
        dest_dir = tmp_path / "unpacked_enc"

        def fake_decrypt(encrypted_path, e2e_key, dest_zip_path, _log):
            with zipfile.ZipFile(dest_zip_path, "w") as z:
                z.writestr("test_file.txt", b"Extracted content")
            return dest_zip_path

        with patch(
            "wab_archiver.merger.archive_io.decrypt_increment_archive", side_effect=fake_decrypt
        ):
            out = increment_merger.unpack_increment_archive(
                str(enc_file), "FAKE_KEY", str(dest_dir), logger
            )

        assert out == str(dest_dir)
        assert (dest_dir / "test_file.txt").read_bytes() == b"Extracted content"
        # Temp zip file must be cleaned up
        assert not (dest_dir / "_temp_increment.zip").exists()


def test_resolve_e2e_key_edge_cases(tmp_path):
    """Verify resolve_e2e_key handles valid 64-hex strings, missing files, and invalid lengths."""
    hex_key = "ab" * 32
    key_obj = increment_merger.resolve_e2e_key(hex_key, logger)
    assert hex_key in repr(key_obj)

    missing_path = str(tmp_path / "nonexistent.key")
    with pytest.raises((FileNotFoundError, ValueError, RuntimeError, OSError)):
        increment_merger.resolve_e2e_key(missing_path, logger)

    bad_hex = "not_a_valid_key"
    with pytest.raises((FileNotFoundError, ValueError, RuntimeError, OSError)):
        increment_merger.resolve_e2e_key(bad_hex, logger)


def test_decrypt_increment_archive_corrupted_raises(tmp_path):
    """Verify decrypt_increment_archive raises explicitly on malformed crypt15 payload."""
    enc_path = tmp_path / "corrupt.crypt15"
    enc_path.write_bytes(b"NOT_A_VALID_CRYPT15_ARCHIVE")
    out_zip = tmp_path / "out.zip"
    with pytest.raises(Exception):
        increment_merger.decrypt_increment_archive(
            str(enc_path), b"\x11" * 32, str(out_zip), logger
        )


def test_migrate_restored_backup_to_lid_without_jid_map_is_noop(tmp_path):
    """Verify migrate_restored_backup_to_lid returns cleanly when jid_map table does not exist."""
    db_path = tmp_path / "no_jid_map.db"
    conn = sqlite3.connect(str(db_path))
    conn.execute(
        "CREATE TABLE jid (_id INTEGER PRIMARY KEY, user TEXT NOT NULL, server TEXT NOT NULL)"
    )
    conn.execute("CREATE TABLE chat (_id INTEGER PRIMARY KEY, jid_row_id INTEGER)")
    conn.commit()
    increment_merger.migrate_restored_backup_to_lid(conn, logger)
    conn.close()
