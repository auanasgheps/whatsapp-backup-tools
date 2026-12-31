"""Unit tests for secondary WhatsApp account support across CLI, iOS, and Android."""

from __future__ import annotations

import contextlib
import hashlib
import logging
import os
import sqlite3
import subprocess
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest
import wab_archiver.adb_extractor as adb_ext
import wab_archiver.backup_reader as br
import wab_archiver.cli as cli
import wab_archiver.input_prep as input_prep

_UUID_A = "11111111-1111-4111-8111-111111111111"
_UUID_B = "22222222-2222-4222-8222-222222222222"
_WA_DOMAIN = "AppDomainGroup-group.net.whatsapp.WhatsApp.shared"


def _make_logger() -> logging.Logger:
    logger = logging.getLogger("test_secondary_account")
    logger.handlers.clear()
    logger.addHandler(logging.NullHandler())
    return logger


def _create_sqlite_file(path: Path, marker_table: str) -> bytes:
    conn = sqlite3.connect(str(path))
    conn.execute(f"CREATE TABLE {marker_table} (id INTEGER PRIMARY KEY)")
    conn.commit()
    conn.close()
    return path.read_bytes()


def _build_plaintext_ios_backup(tmp_path: Path, files: dict[str, bytes]) -> Path:
    """Create a synthetic unencrypted iPhone backup with Manifest.db and hashed files."""
    backup_dir = tmp_path / "ios_backup"
    backup_dir.mkdir(parents=True, exist_ok=True)
    manifest_db = backup_dir / "Manifest.db"
    conn = sqlite3.connect(str(manifest_db))
    conn.execute(
        "CREATE TABLE Files ("
        "fileID TEXT PRIMARY KEY, domain TEXT, relativePath TEXT, flags INTEGER, file BLOB)"
    )
    for rel_path, content in files.items():
        file_id = hashlib.sha1(f"{_WA_DOMAIN}-{rel_path}".encode()).hexdigest()
        shard = backup_dir / file_id[:2]
        shard.mkdir(exist_ok=True)
        (shard / file_id).write_bytes(content)
        conn.execute(
            "INSERT INTO Files (fileID, domain, relativePath, flags, file) VALUES (?, ?, ?, 1, NULL)",
            (file_id, _WA_DOMAIN, rel_path),
        )
    conn.commit()
    conn.close()
    return backup_dir


# ---------------------------------------------------------------------------
# CLI & Config validation
# ---------------------------------------------------------------------------


@pytest.mark.archiver
class TestSecondaryAccountCli:
    def test_default_account_is_primary(self, tmp_path, monkeypatch):
        wa_root = tmp_path / "WhatsApp"
        wa_root.mkdir()
        out = tmp_path / "out"
        monkeypatch.setattr(
            "sys.argv",
            ["wab-archiver", "--wa-root", str(wa_root), "-o", str(out)],
        )
        args = cli.parse_args()
        assert args.account == "primary"

    def test_old_config_without_account_defaults_to_primary(self, tmp_path, monkeypatch):
        wa_root = tmp_path / "WhatsApp"
        wa_root.mkdir()
        out = tmp_path / "out"
        cfg = tmp_path / "old_config.toml"
        cfg.write_text(
            f'output = "{out.as_posix()}"\nwa_root = "{wa_root.as_posix()}"\n',
            encoding="utf-8",
        )
        monkeypatch.setattr("sys.argv", ["wab-archiver", "--config", str(cfg)])
        args = cli.parse_args()
        assert args.account == "primary"

    def test_config_account_secondary_and_cli_override(self, tmp_path, monkeypatch):
        wa_root = tmp_path / "WhatsApp"
        wa_root.mkdir()
        out = tmp_path / "out"
        cfg = tmp_path / "secondary.toml"
        cfg.write_text(
            f'output = "{out.as_posix()}"\nwa_root = "{wa_root.as_posix()}"\naccount = "secondary"\n',
            encoding="utf-8",
        )
        monkeypatch.setattr("sys.argv", ["wab-archiver", "--config", str(cfg)])
        args = cli.parse_args()
        assert args.account == "secondary"

        monkeypatch.setattr(
            "sys.argv", ["wab-archiver", "--config", str(cfg), "--account", _UUID_A]
        )
        args = cli.parse_args()
        assert args.account == _UUID_A

        monkeypatch.setattr(
            "sys.argv", ["wab-archiver", "--config", str(cfg), "--account", "Secondary"]
        )
        args = cli.parse_args()
        assert args.account == "secondary"

    @pytest.mark.parametrize("bad_value", ["../escape", "a/b", r"a\b", "foo..bar"])
    def test_rejects_path_traversal_account_values(self, tmp_path, monkeypatch, bad_value):
        wa_root = tmp_path / "WhatsApp"
        wa_root.mkdir()
        monkeypatch.setattr(
            "sys.argv",
            [
                "wab-archiver",
                "--wa-root",
                str(wa_root),
                "-o",
                str(tmp_path / "out"),
                "--account",
                bad_value,
            ],
        )
        with pytest.raises(SystemExit):
            cli.parse_args()

    def test_rejects_business_with_secondary_account(self, tmp_path, monkeypatch):
        wa_root = tmp_path / "WhatsApp"
        wa_root.mkdir()
        monkeypatch.setattr(
            "sys.argv",
            [
                "wab-archiver",
                "--wa-root",
                str(wa_root),
                "-o",
                str(tmp_path / "out"),
                "--business",
                "--account",
                "secondary",
            ],
        )
        with pytest.raises(SystemExit):
            cli.parse_args()

    def test_rejects_import_zip_with_secondary_account(self, tmp_path, monkeypatch):
        zip_path = tmp_path / "chat.zip"
        zip_path.write_bytes(b"")
        monkeypatch.setattr(
            "sys.argv",
            [
                "wab-archiver",
                "--import-zip",
                str(zip_path),
                "--me",
                "Alice",
                "-o",
                str(tmp_path / "out"),
                "--account",
                "secondary",
            ],
        )
        with pytest.raises(SystemExit):
            cli.parse_args()

    def test_rejects_ios_e2e_with_secondary_account(self, tmp_path, monkeypatch):
        e2e_dir = tmp_path / "e2e"
        e2e_dir.mkdir()
        (e2e_dir / "ChatStorage.sqlite.enc").write_bytes(b"fake")
        monkeypatch.setattr(
            "sys.argv",
            [
                "wab-archiver",
                "--wa-root",
                str(e2e_dir),
                "--e2e-key",
                "0" * 64,
                "-o",
                str(tmp_path / "out"),
                "--account",
                "secondary",
            ],
        )
        with pytest.raises(SystemExit):
            cli.parse_args()


# ---------------------------------------------------------------------------
# iOS backup_reader (plaintext & encrypted)
# ---------------------------------------------------------------------------


@pytest.mark.archiver
class TestIosSecondaryBackupReader:
    def test_extract_plaintext_secondary_auto_discovers_and_strips_prefix(self, tmp_path):
        primary_db = _create_sqlite_file(tmp_path / "pri.sqlite", "primary_marker")
        secondary_db = _create_sqlite_file(tmp_path / "sec.sqlite", "secondary_marker")
        secondary_ext = _create_sqlite_file(tmp_path / "ext.sqlite", "ext_secondary")
        secondary_contacts = _create_sqlite_file(tmp_path / "cnt.sqlite", "ZWAADDRESSBOOKCONTACT")

        backup_dir = _build_plaintext_ios_backup(
            tmp_path,
            {
                "ChatStorage.sqlite": primary_db,
                "Message/Media/15550100@s.whatsapp.net/img.jpg": b"primary-photo",
                f"data/{_UUID_A}/ChatStorage.sqlite": secondary_db,
                f"data/{_UUID_A}/ContactsV2.sqlite": secondary_contacts,
                f"data/{_UUID_A}/ExtChatDB/ExtChatDatabase.sqlite": secondary_ext,
                f"data/{_UUID_A}/Message/Media/15550101@s.whatsapp.net/img.jpg": b"secondary-photo",
            },
        )
        out_dir = tmp_path / "out_secondary"
        logger = _make_logger()

        manifest_map, msgstore_path, contacts_path = br.extract_plaintext(
            str(backup_dir), str(out_dir), None, False, logger, account="secondary"
        )

        # Verify secondary ChatStorage was extracted (not primary)
        with contextlib.closing(sqlite3.connect(msgstore_path)) as conn:
            tables = {
                r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")
            }
        assert "secondary_marker" in tables
        assert "primary_marker" not in tables

        # Verify auxiliary DB extracted from secondary prefix
        ext_out = out_dir / "Whatsapp Databases" / "ExtChatDatabase.sqlite"
        assert ext_out.is_file()
        assert contacts_path is not None and os.path.isfile(contacts_path)

        # Verify manifest_map keys are stripped of data/<UUID>/ and do not leak primary media
        assert "Message/Media/15550101@s.whatsapp.net/img.jpg" in manifest_map
        assert "Message/Media/15550100@s.whatsapp.net/img.jpg" not in manifest_map
        assert (
            Path(manifest_map["Message/Media/15550101@s.whatsapp.net/img.jpg"]).read_bytes()
            == b"secondary-photo"
        )

    def test_extract_plaintext_explicit_uuid_case_insensitive(self, tmp_path):
        secondary_db = _create_sqlite_file(tmp_path / "sec.sqlite", "secondary_marker")
        upper_uuid = "AAAAAAAA-BBBB-4CCC-8DDD-EEEEEEEEEEEE"
        backup_dir = _build_plaintext_ios_backup(
            tmp_path, {f"data/{upper_uuid}/ChatStorage.sqlite": secondary_db}
        )
        _, msgstore_path, _ = br.extract_plaintext(
            str(backup_dir),
            str(tmp_path / "out"),
            None,
            False,
            _make_logger(),
            account=upper_uuid.lower(),
        )
        assert os.path.isfile(msgstore_path)

    def test_extract_plaintext_secondary_missing_fails_loudly(self, tmp_path):
        primary_db = _create_sqlite_file(tmp_path / "pri.sqlite", "primary_marker")
        backup_dir = _build_plaintext_ios_backup(tmp_path, {"ChatStorage.sqlite": primary_db})
        with pytest.raises(SystemExit):
            br.extract_plaintext(
                str(backup_dir),
                str(tmp_path / "out"),
                None,
                False,
                _make_logger(),
                account="secondary",
            )

    def test_extract_plaintext_multiple_secondaries_requires_explicit_uuid(self, tmp_path):
        db_a = _create_sqlite_file(tmp_path / "a.sqlite", "a_marker")
        db_b = _create_sqlite_file(tmp_path / "b.sqlite", "b_marker")
        backup_dir = _build_plaintext_ios_backup(
            tmp_path,
            {
                f"data/{_UUID_A}/ChatStorage.sqlite": db_a,
                f"data/{_UUID_B}/ChatStorage.sqlite": db_b,
            },
        )
        with pytest.raises(SystemExit):
            br.extract_plaintext(
                str(backup_dir),
                str(tmp_path / "out"),
                None,
                False,
                _make_logger(),
                account="secondary",
            )

        # Explicit UUID disambiguates cleanly
        _, msgstore_b, _ = br.extract_plaintext(
            str(backup_dir), str(tmp_path / "out_b"), None, False, _make_logger(), account=_UUID_B
        )
        with contextlib.closing(sqlite3.connect(msgstore_b)) as conn:
            tables = {
                r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")
            }
        assert "b_marker" in tables

    def test_extract_encrypted_secondary_prefixes_db_and_media(self, tmp_path):
        sec_db_bytes = _create_sqlite_file(tmp_path / "sec_enc.sqlite", "enc_secondary")
        extracted_rel_paths: list[str] = []

        fake_backup = MagicMock()

        @contextlib.contextmanager
        def _fake_cursor():
            conn = sqlite3.connect(":memory:")
            conn.execute("CREATE TABLE Files (domain TEXT, relativePath TEXT, flags INTEGER)")
            conn.execute(
                "INSERT INTO Files VALUES (?, ?, 1)",
                (_WA_DOMAIN, f"data/{_UUID_A}/ChatStorage.sqlite"),
            )
            cur = conn.cursor()
            try:
                yield cur
            finally:
                cur.close()
                conn.close()

        fake_backup.manifest_db_cursor.side_effect = _fake_cursor

        def _fake_extract(*, relative_path, domain_like, output_filename):
            extracted_rel_paths.append(relative_path)
            if relative_path == f"data/{_UUID_A}/ChatStorage.sqlite":
                Path(output_filename).write_bytes(sec_db_bytes)
                return
            if relative_path == f"data/{_UUID_A}/Message/Media/chat/pic.jpg":
                Path(output_filename).write_bytes(b"decrypted-secondary-pic")
                return
            raise FileNotFoundError(relative_path)

        fake_backup.extract_file.side_effect = _fake_extract

        with patch.object(br, "_unlock_encrypted_backup", return_value=fake_backup):
            msgstore_path, _, media_resolver = br.extract_encrypted(
                str(tmp_path),
                "secret",
                str(tmp_path / "out_enc"),
                None,
                False,
                _make_logger(),
                account="secondary",
            )

        assert os.path.isfile(msgstore_path)
        assert f"data/{_UUID_A}/ChatStorage.sqlite" in extracted_rel_paths
        assert f"data/{_UUID_A}/ContactsV2.sqlite" in extracted_rel_paths
        assert f"data/{_UUID_A}/ExtChatDB/ExtChatDatabase.sqlite" in extracted_rel_paths

        resolved_media = media_resolver("Message/Media/chat/pic.jpg")
        assert resolved_media is not None
        assert Path(resolved_media).read_bytes() == b"decrypted-secondary-pic"
        assert f"data/{_UUID_A}/Message/Media/chat/pic.jpg" in extracted_rel_paths


# ---------------------------------------------------------------------------
# Android ADB & Local --wa-root resolution
# ---------------------------------------------------------------------------


@pytest.mark.archiver
class TestAndroidSecondaryAccount:
    def test_resolve_remote_account_root_primary(self):
        root = adb_ext.resolve_remote_account_root(False, "primary", _make_logger())
        assert root == adb_ext._WA_ANDROID_ROOT

    def test_resolve_remote_account_root_secondary_single_ignores_files(self):
        fake_res = subprocess.CompletedProcess(
            args=[], returncode=0, stdout=b".nomedia\nmetadata.json\n1/\n", stderr=b""
        )
        with patch.object(adb_ext, "_run_adb", return_value=fake_res):
            root = adb_ext.resolve_remote_account_root(False, "secondary", _make_logger())
        assert root == f"{adb_ext._WA_ANDROID_ROOT}/accounts/1"

    def test_resolve_remote_account_root_secondary_missing_fails(self):
        fake_res = subprocess.CompletedProcess(args=[], returncode=0, stdout=b"", stderr=b"")
        with patch.object(adb_ext, "_run_adb", return_value=fake_res):
            with pytest.raises(SystemExit):
                adb_ext.resolve_remote_account_root(False, "secondary", _make_logger())

    def test_resolve_remote_account_root_multiple_requires_explicit_id(self):
        fake_res = subprocess.CompletedProcess(
            args=[], returncode=0, stdout=b"1/\n2/\n", stderr=b""
        )
        with patch.object(adb_ext, "_run_adb", return_value=fake_res):
            with pytest.raises(SystemExit):
                adb_ext.resolve_remote_account_root(False, "secondary", _make_logger())
            root = adb_ext.resolve_remote_account_root(False, "2", _make_logger())
        assert root == f"{adb_ext._WA_ANDROID_ROOT}/accounts/2"

    def test_enumerate_remote_backup_files_uses_remote_root(self):
        sec_root = f"{adb_ext._WA_ANDROID_ROOT}/accounts/1"
        fake_res = subprocess.CompletedProcess(
            args=[], returncode=0, stdout=b"msgstore.db.crypt15\n", stderr=b""
        )
        with patch.object(adb_ext, "_run_adb", return_value=fake_res) as mock_run:
            base, incs = adb_ext.enumerate_remote_backup_files(
                False, _make_logger(), remote_root=sec_root
            )
        assert base == f"{sec_root}/Databases/msgstore.db.crypt15"
        assert incs == []
        assert f"{sec_root}/Databases" in mock_run.call_args[0][0][-1]

    def test_resolve_local_wa_roots_android(self, tmp_path):
        wa_root = tmp_path / "WhatsApp"
        (wa_root / "accounts" / "1" / "Databases").mkdir(parents=True)
        (wa_root / "accounts" / "1" / "Media").mkdir(parents=True)

        resolved = input_prep._resolve_local_wa_roots_for_account(
            [str(wa_root)], "secondary", _make_logger()
        )
        assert resolved == [str(wa_root / "accounts" / "1")]

    def test_resolve_local_wa_roots_ios_pre_extracted(self, tmp_path):
        wa_root = tmp_path / "AppDomainGroup"
        sec_dir = wa_root / "data" / _UUID_A
        sec_dir.mkdir(parents=True)
        (sec_dir / "ChatStorage.sqlite").write_bytes(b"")

        resolved = input_prep._resolve_local_wa_roots_for_account(
            [str(wa_root)], "secondary", _make_logger()
        )
        assert resolved == [str(sec_dir)]

        resolved_explicit = input_prep._resolve_local_wa_roots_for_account(
            [str(wa_root)], _UUID_A.lower(), _make_logger()
        )
        assert resolved_explicit == [str(sec_dir)]

    def test_resolve_local_wa_roots_missing_fails(self, tmp_path):
        wa_root = tmp_path / "WhatsApp"
        (wa_root / "Media").mkdir(parents=True)
        with pytest.raises(SystemExit):
            input_prep._resolve_local_wa_roots_for_account(
                [str(wa_root)], "secondary", _make_logger()
            )
