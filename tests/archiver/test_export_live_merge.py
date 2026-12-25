"""Synthetic tests for Phase 2B live-chat discovery, Strict Prepend Gate, and merging."""

from __future__ import annotations

import logging
import os
import sqlite3
import zipfile
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from unittest.mock import patch

import pytest
from wab_archiver import archive_db, preservation
from wab_archiver import main as archiver_main
from wab_archiver.export_importer import (
    PREPEND_GAP_MS,
    ImportConfig,
    check_strict_prepend_gate,
    import_single_zip,
    load_live_chat_candidates,
    run_import_zip,
)

_APPLE_EPOCH_OFFSET_S = 978_307_200


def _ts_ms(year: int, month: int, day: int, hour: int = 12, minute: int = 0) -> int:
    return int(datetime(year, month, day, hour, minute, tzinfo=UTC).timestamp() * 1000)


def _make_minimal_jpeg() -> bytes:
    return b"\xff\xd8\xff\xe0\x00\x10JFIF\x00\x01\x01\x00\x00\x01\x00\x01\x00\x00\xff\xd9"


def _make_zip(path: Path, files: dict[str, bytes | str]) -> Path:
    with zipfile.ZipFile(path, "w") as zf:
        for name, content in files.items():
            data = content.encode("utf-8") if isinstance(content, str) else content
            zf.writestr(name, data)
    return path


def _make_config(
    output_root: Path,
    *,
    me: list[str] | None = None,
    merge_into: str | None = None,
    no_merge: bool = False,
    interactive: bool = False,
    prompt_fn: Callable[[str], str] | None = None,
) -> ImportConfig:
    return ImportConfig(
        output_root=str(output_root),
        me_values=["Alice"] if me is None else me,
        date_order="dmy",
        chat_title=None,
        force_group=False,
        extra_markers=[],
        extra_attached=[],
        timezone_name="UTC",
        exif_timestamps=False,
        link_duplicates=False,
        dry_run=False,
        set_file_times_fn=lambda p, ts_ms: os.utime(p, (ts_ms / 1000.0, ts_ms / 1000.0)),
        merge_into=merge_into,
        no_merge=no_merge,
        interactive=interactive,
        prompt_fn=(lambda _m: "") if prompt_fn is None else prompt_fn,
    )


def _seed_android_archive(
    archive_dir: Path,
    *,
    contacts: list[tuple[str, str, str]],
    groups: list[tuple[str, str, str]],
    jids: list[tuple[int, str, str, str]],
    chats: list[tuple[int, int, str | None]],
    jid_map_rows: list[tuple[int, int]],
    messages: list[tuple[int, int, int]],
) -> Path:
    db_dir = archive_dir / "Whatsapp Databases"
    db_dir.mkdir(parents=True, exist_ok=True)
    msgstore = db_dir / "msgstore.db"
    with sqlite3.connect(msgstore) as conn:
        conn.executescript(
            """
            CREATE TABLE jid (
                _id INTEGER PRIMARY KEY,
                user TEXT,
                server TEXT,
                raw_string TEXT
            );
            CREATE TABLE jid_map (
                lid_row_id INTEGER PRIMARY KEY,
                jid_row_id INTEGER NOT NULL
            );
            CREATE TABLE chat (
                _id INTEGER PRIMARY KEY,
                jid_row_id INTEGER NOT NULL,
                subject TEXT
            );
            CREATE TABLE message (
                _id INTEGER PRIMARY KEY,
                chat_row_id INTEGER NOT NULL,
                timestamp INTEGER NOT NULL
            );
            """
        )
        conn.executemany("INSERT INTO jid VALUES (?, ?, ?, ?)", jids)
        conn.executemany("INSERT INTO jid_map VALUES (?, ?)", jid_map_rows)
        conn.executemany("INSERT INTO chat VALUES (?, ?, ?)", chats)
        conn.executemany("INSERT INTO message VALUES (?, ?, ?)", messages)
        conn.commit()

    arc_conn = archive_db.open_archive_db(str(archive_dir))
    try:
        arc_conn.executemany(
            "INSERT INTO contacts (number, folder, display_name) VALUES (?, ?, ?)",
            contacts,
        )
        arc_conn.executemany(
            "INSERT INTO groups (chat_row_id, folder, subject) VALUES (?, ?, ?)",
            groups,
        )
        arc_conn.commit()
    finally:
        arc_conn.close()
    return msgstore


def _seed_ios_archive(
    archive_dir: Path,
    *,
    contacts: list[tuple[str, str, str]],
    groups: list[tuple[str, str, str]],
    sessions: list[tuple[int, str, str | None, str | None, int | None, int]],
    messages: list[tuple[int, int, float]],
) -> Path:
    db_dir = archive_dir / "Whatsapp Databases"
    db_dir.mkdir(parents=True, exist_ok=True)
    cs_db = db_dir / "ChatStorage.sqlite"
    with sqlite3.connect(cs_db) as conn:
        conn.executescript(
            """
            CREATE TABLE ZWACHATSESSION (
                Z_PK INTEGER PRIMARY KEY,
                ZCONTACTJID TEXT,
                ZCONTACTIDENTIFIER TEXT,
                ZPARTNERNAME TEXT,
                ZGROUPINFO INTEGER,
                ZSESSIONTYPE INTEGER
            );
            CREATE TABLE ZWAMESSAGE (
                Z_PK INTEGER PRIMARY KEY,
                ZCHATSESSION INTEGER NOT NULL,
                ZMESSAGEDATE REAL
            );
            """
        )
        conn.executemany("INSERT INTO ZWACHATSESSION VALUES (?, ?, ?, ?, ?, ?)", sessions)
        conn.executemany("INSERT INTO ZWAMESSAGE VALUES (?, ?, ?)", messages)
        conn.commit()

    arc_conn = archive_db.open_archive_db(str(archive_dir))
    try:
        arc_conn.executemany(
            "INSERT INTO contacts (number, folder, display_name) VALUES (?, ?, ?)",
            contacts,
        )
        arc_conn.executemany(
            "INSERT INTO groups (chat_row_id, folder, subject) VALUES (?, ?, ?)",
            groups,
        )
        arc_conn.commit()
    finally:
        arc_conn.close()
    return cs_db


def test_android_clean_prepend_prompt_and_silent_reimport(tmp_path: Path) -> None:
    logger = logging.getLogger("test_export_live_merge")
    archive_dir = tmp_path / "archive"
    # Live chat spans both @s.whatsapp.net (row 1, Feb 2025) and @lid (row 2, Jan 2025)
    _seed_android_archive(
        archive_dir,
        contacts=[("15550100", "Bob (0015550100)", "Bob")],
        groups=[],
        jids=[
            (1, "15550100", "s.whatsapp.net", "15550100@s.whatsapp.net"),
            (2, "999000111", "lid", "999000111@lid"),
        ],
        chats=[(1, 1, None), (2, 2, None)],
        jid_map_rows=[(2, 1)],
        messages=[
            (1, 1, _ts_ms(2025, 2, 10)),
            (2, 2, _ts_ms(2025, 1, 10)),
        ],
    )

    cands = load_live_chat_candidates(str(archive_dir))
    assert len(cands) == 1
    assert cands[0].chat_id == "15550100"
    assert cands[0].chat_jid == "15550100@s.whatsapp.net"
    assert cands[0].folder_root == "Contacts/Bob (0015550100)"
    # Global min must reflect the earlier @lid thread
    assert cands[0].live_min_ts == _ts_ms(2025, 1, 10)
    assert cands[0].live_max_ts == _ts_ms(2025, 2, 10)
    assert cands[0].live_msg_count == 2

    z_wo = _make_zip(
        tmp_path / "wo.zip",
        {
            "WhatsApp Chat with Bob.txt": (
                "10/12/2024, 09:00 - Alice: Old hello\n10/12/2024, 09:05 - Bob: <Media omitted>\n"
            )
        },
    )
    z_wi = _make_zip(
        tmp_path / "wi.zip",
        {
            "WhatsApp Chat with Bob.txt": (
                "10/12/2024, 09:00 - Alice: Old hello\n"
                "10/12/2024, 09:05 - Bob: IMG-20241210-WA0001.jpg (file attached)\n"
            ),
            "IMG-20241210-WA0001.jpg": _make_minimal_jpeg(),
        },
    )

    # First interactive import prompts [y/N]; user confirms "y"
    prompts: list[str] = []

    def _confirm_yes(msg: str) -> str:
        prompts.append(msg)
        return "y"

    r1 = import_single_zip(
        str(z_wo), _make_config(archive_dir, interactive=True, prompt_fn=_confirm_yes), logger
    )
    assert len(prompts) == 1
    assert "Merge into this chat? [y/N]:" in prompts[0]
    assert r1.merged_into_live is True
    assert r1.chat_id == "15550100"
    assert r1.messages_inserted == 2

    # Second import (with-media) skips prompt silently because chat_id already holds matching export: stanza_ids
    def _should_not_prompt(_msg: str) -> str:
        raise AssertionError("Prompt should be skipped on matching re-import!")

    r2 = import_single_zip(
        str(z_wi),
        _make_config(archive_dir, interactive=True, prompt_fn=_should_not_prompt),
        logger,
    )
    assert r2.merged_into_live is True
    assert r2.chat_id == "15550100"
    assert r2.messages_inserted == 0
    assert r2.messages_upgraded == 1

    pres_path = preservation.get_preserved_db_path(str(archive_dir))
    with sqlite3.connect(pres_path) as conn:
        conn.row_factory = sqlite3.Row
        rows = [
            dict(r) for r in conn.execute("SELECT * FROM preserved_messages ORDER BY timestamp_ms")
        ]
        chat_row = conn.execute("SELECT * FROM preserved_chats").fetchone()
    assert len(rows) == 2
    assert rows[1]["chat_id"] == "15550100"
    assert rows[1]["chat_jid"] == "15550100@s.whatsapp.net"
    assert rows[1]["archive_path"] == (
        "Contacts/Bob (0015550100)/2024/Received/IMG-20241210-WA0001.jpg"
    )
    assert chat_row["chat_id"] == "15550100"
    assert chat_row["chat_jid"] == "15550100@s.whatsapp.net"
    assert chat_row["msg_count"] == 2


def test_strict_prepend_gate_overlap_newer_and_non_interactive_fallback(tmp_path: Path) -> None:
    logger = logging.getLogger("test_export_live_merge")
    archive_dir = tmp_path / "archive"
    _seed_android_archive(
        archive_dir,
        contacts=[("15550100", "Bob (0015550100)", "Bob")],
        groups=[],
        jids=[(1, "15550100", "s.whatsapp.net", "15550100@s.whatsapp.net")],
        chats=[(1, 1, None)],
        jid_map_rows=[],
        messages=[
            (1, 1, _ts_ms(2025, 1, 10, 12, 0)),
            (2, 1, _ts_ms(2025, 2, 10, 12, 0)),
        ],
    )
    cand = load_live_chat_candidates(str(archive_dir))[0]

    # Boundary checks
    assert check_strict_prepend_gate(cand.live_min_ts - PREPEND_GAP_MS - 1, cand)[0] is True
    assert check_strict_prepend_gate(cand.live_min_ts - PREPEND_GAP_MS, cand)[0] is False
    ok_newer, msg_newer = check_strict_prepend_gate(cand.live_max_ts + 1000, cand)
    assert ok_newer is False and "Newer exports are never merged" in msg_newer

    # Overlapping export falls back to standalone export:bob automatically; explicit --merge-into fails loudly
    z_overlap = _make_zip(
        tmp_path / "overlap.zip",
        {"WhatsApp Chat with Bob.txt": "09/01/2025, 18:00 - Alice: Too close\n"},
    )
    r_auto = import_single_zip(str(z_overlap), _make_config(archive_dir, interactive=True), logger)
    assert r_auto.merged_into_live is False
    assert r_auto.chat_id == "export:bob"

    with pytest.raises(ValueError, match="overlapping or within 24 hours"):
        import_single_zip(str(z_overlap), _make_config(archive_dir, merge_into="15550100"), logger)

    # Disjoint older export in non-interactive mode stays standalone; default Enter ("") stays standalone; --no-merge stays standalone
    z_old = _make_zip(
        tmp_path / "old.zip",
        {"WhatsApp Chat with Bob.txt": "01/12/2024, 10:00 - Alice: Way older\n"},
    )
    r_nonint = import_single_zip(str(z_old), _make_config(archive_dir, interactive=False), logger)
    assert r_nonint.merged_into_live is False
    assert r_nonint.chat_id == "export:bob"

    r_declined = import_single_zip(
        str(z_old),
        _make_config(archive_dir, interactive=True, prompt_fn=lambda _m: ""),
        logger,
    )
    assert r_declined.merged_into_live is False
    assert r_declined.chat_id == "export:bob"

    r_nomerge = import_single_zip(
        str(z_old), _make_config(archive_dir, interactive=True, no_merge=True), logger
    )
    assert r_nomerge.merged_into_live is False
    assert r_nomerge.chat_id == "export:bob"

    # Explicit --merge-into succeeds for disjoint older export
    r_explicit = import_single_zip(
        str(z_old), _make_config(archive_dir, merge_into="15550100"), logger
    )
    assert r_explicit.merged_into_live is True
    assert r_explicit.chat_id == "15550100"


def test_ambiguous_android_matches_and_cli_constraints(tmp_path: Path) -> None:
    logger = logging.getLogger("test_export_live_merge")
    archive_dir = tmp_path / "archive"
    _seed_android_archive(
        archive_dir,
        contacts=[
            ("15550101", "Bob (0015550101)", "Bob"),
            ("15550102", "Bob (0015550102)", "Bob"),
        ],
        groups=[],
        jids=[
            (1, "15550101", "s.whatsapp.net", "15550101@s.whatsapp.net"),
            (2, "15550102", "s.whatsapp.net", "15550102@s.whatsapp.net"),
        ],
        chats=[(1, 1, None), (2, 2, None)],
        jid_map_rows=[],
        messages=[
            (1, 1, _ts_ms(2025, 2, 1)),
            (2, 2, _ts_ms(2025, 2, 1)),
        ],
    )
    z_bob = _make_zip(
        tmp_path / "bob.zip",
        {"WhatsApp Chat with Bob.txt": "01/01/2025, 09:00 - Alice: Hi Bob\n"},
    )
    r_ambig = import_single_zip(
        str(z_bob),
        _make_config(archive_dir, interactive=True, prompt_fn=lambda _m: "y"),
        logger,
    )
    assert r_ambig.merged_into_live is False
    assert r_ambig.chat_id == "export:bob"

    r_chosen = import_single_zip(
        str(z_bob), _make_config(archive_dir, merge_into="15550102"), logger
    )
    assert r_chosen.merged_into_live is True
    assert r_chosen.chat_id == "15550102"

    # Mutual exclusivity in CLI args
    with patch(
        "sys.argv",
        [
            "wab-archiver",
            "--import-zip",
            str(z_bob),
            "--me",
            "Alice",
            "--merge-into",
            "15550102",
            "--no-merge",
            "-o",
            str(archive_dir),
        ],
    ):
        with pytest.raises(SystemExit) as exc:
            archiver_main.parse_args()
        assert exc.value.code == 2

    # Multiple ZIPs reject --merge-into
    z2 = _make_zip(
        tmp_path / "bob2.zip",
        {"WhatsApp Chat with Bob.txt": "02/01/2025, 09:00 - Alice: Hi again\n"},
    )
    with pytest.raises(ValueError, match="--merge-into can only be used"):
        run_import_zip(
            [str(z_bob), str(z2)],
            _make_config(archive_dir, merge_into="15550102"),
            logger,
        )


def test_ios_live_chat_merge_contact_and_group(tmp_path: Path) -> None:
    logger = logging.getLogger("test_export_live_merge")
    archive_dir = tmp_path / "ios_archive"
    live_dt_s = datetime(2025, 3, 1, 12, 0, tzinfo=UTC).timestamp() - _APPLE_EPOCH_OFFSET_S
    _seed_ios_archive(
        archive_dir,
        contacts=[("15550199", "Bob (0015550199)", "Bob")],
        groups=[("9", "Weekend Crew", "Weekend Crew")],
        sessions=[
            (7, "15550199@s.whatsapp.net", "15550199@s.whatsapp.net", "Bob", None, 0),
            (9, "120363000@g.us", None, "Weekend Crew", 99, 1),
        ],
        messages=[
            (1, 7, live_dt_s),
            (2, 9, live_dt_s),
        ],
    )

    z_contact = _make_zip(
        tmp_path / "contact.zip",
        {"_chat.txt": "[01/02/2025, 09:00:00] Alice: Hi\n[01/02/2025, 09:01:00] Bob: Hey\n"},
    )
    r_con = import_single_zip(
        str(z_contact),
        _make_config(archive_dir, interactive=True, prompt_fn=lambda _m: "y"),
        logger,
    )
    assert r_con.merged_into_live is True
    assert r_con.chat_id == "7"
    assert r_con.chat_type == "contact"

    z_group = _make_zip(
        tmp_path / "WhatsApp Chat - Weekend Crew.zip",
        {
            "_chat.txt": (
                "[01/02/2025, 09:00:00] Alice: Hey crew\n"
                "[01/02/2025, 09:01:00] Bob: Hello\n"
                "[01/02/2025, 09:02:00] Charlie: <attached: photo.jpg>\n"
            ),
            "photo.jpg": _make_minimal_jpeg(),
        },
    )
    r_grp = import_single_zip(
        str(z_group),
        _make_config(archive_dir, interactive=True, prompt_fn=lambda _m: "y"),
        logger,
    )
    assert r_grp.merged_into_live is True
    assert r_grp.chat_id == "9"
    assert r_grp.chat_type == "group"

    pres_path = preservation.get_preserved_db_path(str(archive_dir))
    with sqlite3.connect(pres_path) as conn:
        arc_path = conn.execute(
            "SELECT archive_path FROM preserved_messages WHERE chat_id = '9' AND media_type = 'image'"
        ).fetchone()[0]
    assert arc_path == "Groups/Weekend Crew/2025/Received/photo.jpg"
