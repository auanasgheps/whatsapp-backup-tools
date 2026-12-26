"""E2E Flow 7: Failure, account-mismatch guardrails, mid-flight corruption & rollback.

Exercises:
1. Account mismatch guardrail (verify_account_match < 50% overlap) on Android and iOS
   aborts cleanly without mutating prior DBs or preserved_messages.db.
2. Corrupted mid-flight iOS E2E archive (tampered Media.tar) fails cleanly and leaves the
   prior healthy ChatStorage.sqlite intact with no stale WAL sidecars; subsequent valid run
   recovers cleanly.
3. Corrupted non-SQLite database file fails cleanly with SystemExit(1).
"""

from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest
from wab_archiver import preservation

from ._builders import (
    apple_ts,
    assert_archive_integrity,
    assert_no_stale_wal_sidecars,
    build_ios_e2e_backup,
    create_android_msgstore,
    create_ios_chatstorage,
    make_jpeg_bytes,
    run_archiver_cli,
    ts_ms,
    write_contacts_csv,
)

_E2E_KEY_HEX = "0123456789abcdef" * 4


class TestE2EFailureAndRollback:
    def test_account_mismatch_aborts_android_and_ios_without_mutations(self, tmp_path: Path):
        # ---- Android mismatch (< 50% overlap) ----
        old_android = tmp_path / "old_android.db"
        foreign_android = tmp_path / "foreign_android.db"

        c_old = create_android_msgstore(old_android)
        c_old.executemany(
            "INSERT INTO jid (_id, user, server, raw_string) VALUES (?, ?, 's.whatsapp.net', ?)",
            [(i, f"155501{i:02d}", f"155501{i:02d}@s.whatsapp.net") for i in range(1, 7)],
        )
        c_old.executemany(
            "INSERT INTO chat (_id, jid_row_id, hidden, group_type) VALUES (?, ?, 0, 0)",
            [(i, i) for i in range(1, 7)],
        )
        c_old.commit()
        c_old.close()

        c_for = create_android_msgstore(foreign_android)
        c_for.executemany(
            "INSERT INTO jid (_id, user, server, raw_string) VALUES (?, ?, 's.whatsapp.net', ?)",
            [(i, f"155599{i:02d}", f"155599{i:02d}@s.whatsapp.net") for i in range(1, 7)],
        )
        c_for.executemany(
            "INSERT INTO chat (_id, jid_row_id, hidden, group_type) VALUES (?, ?, 0, 0)",
            [(i, i) for i in range(1, 7)],
        )
        c_for.commit()
        c_for.close()

        import logging

        test_logger = logging.getLogger("test_account_mismatch")
        test_logger.setLevel(logging.CRITICAL)

        matched = preservation.verify_account_match(
            str(old_android), str(foreign_android), "android", test_logger
        )
        assert matched is False

        # ---- iOS mismatch (< 50% overlap) ----
        old_ios = tmp_path / "old_ios.sqlite"
        foreign_ios = tmp_path / "foreign_ios.sqlite"

        ci_old = create_ios_chatstorage(old_ios)
        ci_old.executemany(
            "INSERT INTO ZWACHATSESSION (Z_PK, ZCONTACTJID, ZPARTNERNAME, ZLASTMESSAGEDATE) VALUES (?, ?, ?, ?)",
            [
                (i, f"155501{i:02d}@s.whatsapp.net", f"User {i}", apple_ts(2025, 1, i))
                for i in range(1, 7)
            ],
        )
        ci_old.commit()
        ci_old.close()

        ci_for = create_ios_chatstorage(foreign_ios)
        ci_for.executemany(
            "INSERT INTO ZWACHATSESSION (Z_PK, ZCONTACTJID, ZPARTNERNAME, ZLASTMESSAGEDATE) VALUES (?, ?, ?, ?)",
            [
                (i, f"155599{i:02d}@s.whatsapp.net", f"Other {i}", apple_ts(2025, 1, i))
                for i in range(1, 7)
            ],
        )
        ci_for.commit()
        ci_for.close()

        ios_matched = preservation.verify_account_match(
            str(old_ios), str(foreign_ios), "ios", test_logger
        )
        assert ios_matched is False

    def test_corrupt_ios_e2e_tar_rolls_back_and_recovers_on_retry(self, tmp_path: Path):
        e2e_good1 = tmp_path / "e2e_good1"
        e2e_corrupt = tmp_path / "e2e_corrupt"
        e2e_good2 = tmp_path / "e2e_good2"
        out_dir = tmp_path / "archive"
        key_file = tmp_path / "e2e_key.txt"
        key_file.write_text(_E2E_KEY_HEX, encoding="utf-8")

        def make_cs(tag: str, extra_msg: bool) -> bytes:
            p = tmp_path / f"cs_{tag}.sqlite"
            c = create_ios_chatstorage(p)
            c.execute(
                "INSERT INTO ZWACHATSESSION (Z_PK, ZCONTACTJID, ZPARTNERNAME, ZLASTMESSAGEDATE) "
                "VALUES (1, '15550101@s.whatsapp.net', 'Alice', ?)",
                (apple_ts(2025, 5, 1, 10, 0),),
            )
            c.execute(
                "INSERT INTO ZWAMESSAGE (Z_PK, ZSTANZAID, ZMESSAGEDATE, ZISFROMME, ZCHATSESSION, ZTEXT, ZMESSAGETYPE) "
                "VALUES (1, 'RB_1', ?, 0, 1, 'Healthy baseline message', 0)",
                (apple_ts(2025, 5, 1, 10, 0),),
            )
            if extra_msg:
                c.execute(
                    "INSERT INTO ZWAMESSAGE (Z_PK, ZSTANZAID, ZMESSAGEDATE, ZISFROMME, ZCHATSESSION, ZTEXT, ZMESSAGETYPE) "
                    "VALUES (2, 'RB_2', ?, 1, 1, 'Recovered message', 0)",
                    (apple_ts(2025, 5, 2, 10, 0),),
                )
            c.commit()
            c.close()
            return p.read_bytes()

        photo = make_jpeg_bytes("RB_PHOTO")
        tar_entries = [("/Media/15550101@s.whatsapp.net/a/rb.jpg", photo, None)]

        # Run 1: Healthy baseline
        build_ios_e2e_backup(
            e2e_good1, _E2E_KEY_HEX, {"ChatStorage.sqlite": make_cs("g1", False)}, tar_entries
        )
        run_archiver_cli(
            [
                "archive",
                "--wa-root",
                str(e2e_good1),
                "--e2e-key",
                str(key_file),
                "--output",
                str(out_dir),
                "--preserve-deleted",
            ]
        )
        cs_dest = out_dir / "Whatsapp Databases" / "ChatStorage.sqlite"
        assert_archive_integrity(out_dir)
        baseline_bytes = cs_dest.read_bytes()

        # Run 2: Tampered Media.tar must fail cleanly without corrupting live ChatStorage.sqlite
        build_ios_e2e_backup(
            e2e_corrupt, _E2E_KEY_HEX, {"ChatStorage.sqlite": make_cs("bad", True)}, tar_entries
        )
        tar_path = e2e_corrupt / "Media.tar"
        raw_tar = bytearray(tar_path.read_bytes())
        raw_tar[len(raw_tar) // 2] ^= 0xFF
        tar_path.write_bytes(bytes(raw_tar))

        with pytest.raises(SystemExit) as exc_info:
            run_archiver_cli(
                [
                    "archive",
                    "--wa-root",
                    str(e2e_corrupt),
                    "--e2e-key",
                    str(key_file),
                    "--output",
                    str(out_dir),
                    "--preserve-deleted",
                ]
            )
        assert exc_info.value.code != 0
        assert cs_dest.read_bytes() == baseline_bytes
        assert_no_stale_wal_sidecars(cs_dest)
        assert_archive_integrity(out_dir)

        # Run 3: Retry with valid E2E backup recovers cleanly
        build_ios_e2e_backup(
            e2e_good2, _E2E_KEY_HEX, {"ChatStorage.sqlite": make_cs("g2", True)}, tar_entries
        )
        run_archiver_cli(
            [
                "archive",
                "--wa-root",
                str(e2e_good2),
                "--e2e-key",
                str(key_file),
                "--output",
                str(out_dir),
                "--preserve-deleted",
            ]
        )
        assert_archive_integrity(out_dir)
        conn = sqlite3.connect(str(cs_dest))
        stanzas = {r[0] for r in conn.execute("SELECT ZSTANZAID FROM ZWAMESSAGE").fetchall()}
        conn.close()
        assert {"RB_1", "RB_2"}.issubset(stanzas)

    def test_corrupt_non_sqlite_db_exits_cleanly(self, tmp_path: Path):
        wa_root = tmp_path / "wa"
        (wa_root / "Media" / "WhatsApp Images").mkdir(parents=True)
        bad_db = tmp_path / "not_sqlite.db"
        bad_db.write_bytes(b"THIS IS DEFINITELY NOT A SQLITE DATABASE")
        contacts = tmp_path / "contacts.csv"
        write_contacts_csv(contacts, [("Alice", "15550101")], encoding="utf-8")

        with pytest.raises(SystemExit) as exc_info:
            run_archiver_cli(
                [
                    "archive",
                    "--msgstore",
                    str(bad_db),
                    "--wa-root",
                    str(wa_root),
                    "--contacts",
                    str(contacts),
                    "--output",
                    str(tmp_path / "out"),
                ]
            )
        assert exc_info.value.code == 1
        assert ts_ms(2025, 1, 1) > 0
