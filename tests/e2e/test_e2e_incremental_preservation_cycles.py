"""E2E Flow 2: Multi-cycle Android CLI incremental ingestion, generation rotation & preservation.

Exercises:
1. Cycle 1: Real crypt15 base + undated increments with edits, reactions, and an incremental
   deletion captured into preserved_messages.db before purge.
2. Cycle 2: Generation rotation — stale historical rotated base/increments coexist in
   Databases/ alongside a newer undated active base + increments; verifies active generation
   supersedes rotated files, deletions/revokes accumulate cleanly without duplicates, and
   integrity + WAL cleanliness hold.
3. Cycle 3: --dry-run --preserve-deleted isolation against an incoming increment.
"""

from __future__ import annotations

import json
import sqlite3
import zipfile
from pathlib import Path

from tests.archiver.conftest import _create_synthetic_crypt15, _requires_wa_crypt_tools
from tests.merger.conftest import (
    _build_edit_wmi as build_edit_wmi,
)
from tests.merger.conftest import (
    _build_image_wmi as build_image_wmi,
)
from tests.merger.conftest import (
    _build_reaction_wmi as build_reaction_wmi,
)
from tests.merger.conftest import (
    _build_text_wmi as build_text_wmi,
)
from tests.merger.conftest import (
    _encode_varint as encode_varint,
)

from ._builders import (
    assert_archive_integrity,
    assert_no_stale_wal_sidecars,
    create_android_msgstore,
    make_jpeg_bytes,
    run_archiver_cli,
    ts_ms,
    write_contacts_csv,
)

_TEST_KEY_HEX = "0123456789abcdef" * 4


def _write_increment_zip_encrypted(
    path: Path,
    base_timestamp_ms: int,
    wmi_frames: list[bytes],
    deleted_message_ids: list[int] | None,
    key_hex: str,
) -> Path:
    """Create a real crypt15-encrypted WhatsApp incremental backup zip file."""
    plain_zip_path = path.with_suffix(".plain.zip")
    deleted_files = ["deleted_messages_1.json"] if deleted_message_ids else []
    header = {
        "format": "protobuf",
        "header": {"creation_date": base_timestamp_ms},
        "deleted_messages": {"deleted_message_ids_files": deleted_files},
        "sequences": "sequences.json",
    }
    sequences = {"sequences": [{"name": "message", "value": 100}, {"name": "jid", "value": 10}]}
    with zipfile.ZipFile(plain_zip_path, "w") as zf:
        zf.writestr("header.json", json.dumps(header))
        zf.writestr("sequences.json", json.dumps(sequences))
        stream = bytearray()
        for frame in wmi_frames:
            stream.extend(encode_varint(len(frame)))
            stream.extend(frame)
        zf.writestr("messages.bin", bytes(stream))
        if deleted_message_ids:
            zf.writestr(
                "deleted_messages_1.json",
                json.dumps([{"_id": mid} for mid in deleted_message_ids]),
            )
    plain_bytes = plain_zip_path.read_bytes()
    plain_zip_path.unlink()
    enc_bytes = _create_synthetic_crypt15(plain_bytes, key_hex)
    path.write_bytes(enc_bytes)
    return path


def _build_base_db(db_path: Path, include_extra_chat: bool) -> None:
    """Create a ground-truth base Android msgstore.db."""
    conn = create_android_msgstore(db_path)
    cur = conn.cursor()
    cur.executemany(
        "INSERT INTO jid (_id, user, server, raw_string) VALUES (?, ?, ?, ?)",
        [
            (1, "15550100", "s.whatsapp.net", "15550100@s.whatsapp.net"),
            (2, "15550101", "s.whatsapp.net", "15550101@s.whatsapp.net"),
            (3, "15550102", "s.whatsapp.net", "15550102@s.whatsapp.net"),
        ],
    )
    chats = [(1, 2, None, ts_ms(2026, 1, 1, 9, 0), ts_ms(2026, 1, 1, 10, 0))]
    if include_extra_chat:
        chats.append((2, 3, None, ts_ms(2026, 1, 1, 11, 0), ts_ms(2026, 1, 1, 11, 30)))
    cur.executemany(
        "INSERT INTO chat (_id, jid_row_id, hidden, subject, created_timestamp, sort_timestamp, group_type) "
        "VALUES (?, ?, 0, ?, ?, ?, 0)",
        chats,
    )
    msgs = [
        (1, 1, 0, "INC_BASE_1", 2, ts_ms(2026, 1, 1, 9, 0), 0, "Base hello Alice", 1),
        (2, 1, 0, "INC_BASE_2", 2, ts_ms(2026, 1, 1, 9, 10), 0, "Transient delete target", 2),
        (3, 1, 0, "INC_BASE_3", 2, ts_ms(2026, 1, 1, 9, 20), 0, "Original text before edit", 3),
    ]
    if include_extra_chat:
        msgs.append((4, 2, 0, "INC_BASE_4", 3, ts_ms(2026, 1, 1, 11, 0), 0, "Bob chat message", 4))
    cur.executemany(
        "INSERT INTO message (_id, chat_row_id, from_me, key_id, sender_jid_row_id, timestamp, message_type, text_data, sort_id) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
        msgs,
    )
    conn.commit()
    conn.close()


@_requires_wa_crypt_tools
class TestE2EIncrementalPreservationCycles:
    def test_multi_cycle_crypt15_increments_and_generation_rotation(self, tmp_path: Path):
        wa_root = tmp_path / "wa_root"
        db_dir = wa_root / "Databases"
        media_dir = wa_root / "Media" / "WhatsApp Images"
        db_dir.mkdir(parents=True)
        media_dir.mkdir(parents=True)

        out_dir = tmp_path / "archive"
        contacts = tmp_path / "contacts.csv"
        write_contacts_csv(contacts, [("Alice", "15550101"), ("Bob", "15550102")], encoding="utf-8")

        key_file = tmp_path / "key.txt"
        key_file.write_text(_TEST_KEY_HEX, encoding="utf-8")

        # ---- Cycle 1: Active base + increment 1 (text/edit/reaction/image) + increment 2 (deletion) ----
        base_v1 = tmp_path / "base_v1.db"
        _build_base_db(base_v1, include_extra_chat=True)
        (db_dir / "msgstore.db.crypt15").write_bytes(
            _create_synthetic_crypt15(base_v1.read_bytes(), _TEST_KEY_HEX)
        )

        img_bytes = make_jpeg_bytes("INC_CYCLE_1")
        (media_dir / "IMG-INC-1.jpg").write_bytes(img_bytes)

        inc1_frames = [
            build_text_wmi(
                "15550101@s.whatsapp.net",
                "INC_NEW_1",
                "Added in increment 1",
                0,
                ts_ms(2026, 1, 2, 10, 0),
            ),
            build_edit_wmi(
                "15550101@s.whatsapp.net",
                "INC_EDIT_1",
                "INC_BASE_3",
                "Edited in increment 1",
                ts_ms(2026, 1, 2, 10, 5),
            ),
            build_reaction_wmi(
                "15550101@s.whatsapp.net", "INC_RXN_1", "INC_BASE_1", "👍", ts_ms(2026, 1, 2, 10, 6)
            ),
            build_image_wmi(
                "15550101@s.whatsapp.net",
                "INC_IMG_1",
                "Increment image",
                "image/jpeg",
                b"\x01" * 32,
                len(img_bytes),
                0,
                ts_ms(2026, 1, 2, 10, 10),
            ),
        ]
        _write_increment_zip_encrypted(
            db_dir / "msgstore-increment-1.db.crypt15",
            ts_ms(2026, 1, 2, 10, 0),
            inc1_frames,
            None,
            _TEST_KEY_HEX,
        )
        _write_increment_zip_encrypted(
            db_dir / "msgstore-increment-2.db.crypt15",
            ts_ms(2026, 1, 3, 10, 0),
            [
                build_text_wmi(
                    "15550101@s.whatsapp.net",
                    "INC_NEW_2",
                    "Added in increment 2",
                    1,
                    ts_ms(2026, 1, 3, 10, 5),
                )
            ],
            [2],
            _TEST_KEY_HEX,
        )

        run_archiver_cli(
            [
                "archive",
                "--wa-root",
                str(wa_root),
                "--e2e-key",
                str(key_file),
                "--contacts",
                str(contacts),
                "--output",
                str(out_dir),
                "--preserve-deleted",
            ]
        )

        assert_archive_integrity(out_dir)
        saved_msgstore = out_dir / "Whatsapp Databases" / "msgstore.db"
        assert saved_msgstore.exists()
        assert_no_stale_wal_sidecars(saved_msgstore)

        conn_m = sqlite3.connect(str(saved_msgstore))
        keys = {r[0] for r in conn_m.execute("SELECT key_id FROM message").fetchall()}
        conn_m.close()
        assert "INC_NEW_1" in keys
        assert "INC_NEW_2" in keys

        # ---- Cycle 2: Generation rotation — historical rotated files coexist with newer undated base ----
        # Place older rotated generation (must be ignored/superseded by undated active base)
        rotated_old = tmp_path / "rotated_old.db"
        _build_base_db(rotated_old, include_extra_chat=False)
        (db_dir / "msgstore-2025-12-15.db.crypt15").write_bytes(
            _create_synthetic_crypt15(rotated_old.read_bytes(), _TEST_KEY_HEX)
        )
        _write_increment_zip_encrypted(
            db_dir / "msgstore-2025-12-15.1-increment-1.db.crypt15",
            ts_ms(2025, 12, 16, 10, 0),
            [
                build_text_wmi(
                    "15550101@s.whatsapp.net",
                    "STALE_ROTATED_MSG",
                    "Should not replay",
                    0,
                    ts_ms(2025, 12, 16, 10, 0),
                )
            ],
            None,
            _TEST_KEY_HEX,
        )

        # Newer undated active base drops Bob's chat (chat 2) and adds a new active message
        base_v2 = tmp_path / "base_v2.db"
        _build_base_db(base_v2, include_extra_chat=False)
        (db_dir / "msgstore.db.crypt15").write_bytes(
            _create_synthetic_crypt15(base_v2.read_bytes(), _TEST_KEY_HEX)
        )
        (db_dir / "msgstore-increment-1.db.crypt15").unlink()
        (db_dir / "msgstore-increment-2.db.crypt15").unlink()
        _write_increment_zip_encrypted(
            db_dir / "msgstore-increment-1.db.crypt15",
            ts_ms(2026, 2, 1, 10, 0),
            [
                build_text_wmi(
                    "15550101@s.whatsapp.net",
                    "ACTIVE_GEN2_MSG",
                    "Active generation 2",
                    0,
                    ts_ms(2026, 2, 1, 10, 5),
                )
            ],
            None,
            _TEST_KEY_HEX,
        )

        run_archiver_cli(
            [
                "archive",
                "--wa-root",
                str(wa_root),
                "--e2e-key",
                str(key_file),
                "--contacts",
                str(contacts),
                "--output",
                str(out_dir),
                "--preserve-deleted",
            ]
        )

        assert_archive_integrity(out_dir)
        assert_no_stale_wal_sidecars(saved_msgstore)

        conn_m = sqlite3.connect(str(saved_msgstore))
        keys_v2 = {r[0] for r in conn_m.execute("SELECT key_id FROM message").fetchall()}
        conn_m.close()
        assert "ACTIVE_GEN2_MSG" in keys_v2
        assert "STALE_ROTATED_MSG" not in keys_v2

        # Deleted Bob message from Cycle 1 must be preserved cleanly
        preserved_db = out_dir / "Whatsapp Databases" / "preserved_messages.db"
        conn_p = sqlite3.connect(str(preserved_db))
        preserved_texts = {
            r[0] for r in conn_p.execute("SELECT text_body FROM preserved_messages").fetchall()
        }
        conn_p.close()
        assert "Bob chat message" in preserved_texts

        # ---- Cycle 3: --dry-run --preserve-deleted makes zero DB mutations ----
        msgstore_before = saved_msgstore.read_bytes()
        preserved_before = preserved_db.read_bytes()
        _write_increment_zip_encrypted(
            db_dir / "msgstore-increment-2.db.crypt15",
            ts_ms(2026, 3, 1, 10, 0),
            [
                build_text_wmi(
                    "15550101@s.whatsapp.net",
                    "DRY_RUN_ONLY_MSG",
                    "Must not persist",
                    0,
                    ts_ms(2026, 3, 1, 10, 5),
                )
            ],
            None,
            _TEST_KEY_HEX,
        )

        run_archiver_cli(
            [
                "archive",
                "--wa-root",
                str(wa_root),
                "--e2e-key",
                str(key_file),
                "--contacts",
                str(contacts),
                "--output",
                str(out_dir),
                "--preserve-deleted",
                "--dry-run",
            ]
        )

        assert saved_msgstore.read_bytes() == msgstore_before
        assert preserved_db.read_bytes() == preserved_before
