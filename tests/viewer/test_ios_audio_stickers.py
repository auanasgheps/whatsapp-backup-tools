"""Synthetic tests for iOS audio (sound) stickers across parser, hydration, and preservation."""

from __future__ import annotations

import json
import logging
import sqlite3
from pathlib import Path

from shared.protobuf import extract_ios_sticker_audio
from tests.fixtures.protobuf_factory import build_field
from wab_archiver.preservation.ios_diff import diff_and_extract_ios
from wab_viewer.hydration.rows import _hydrate_sticker_audio
from wab_viewer.preserved import _hydrate_preserved_rows

_ZWACDSTICKERSOUNDASSET_DDL = """
CREATE TABLE ZWACDSTICKERSOUNDASSET (
    Z_PK INTEGER PRIMARY KEY,
    Z_ENT INTEGER,
    Z_OPT INTEGER,
    ZDURATION INTEGER,
    ZFILELENGTH INTEGER,
    ZSTICKER INTEGER,
    ZMIMETYPE VARCHAR,
    ZRELATIVEPATH VARCHAR,
    ZFILEHASH BLOB,
    ZWAVEFORM BLOB
)
"""


def _build_ios_sticker_metadata(
    *,
    include_audio: bool,
    mime: str = "audio/ogg; codecs=opus",
    duration: int = 10,
    file_size: int = 12345,
    sha256: bytes = b"\x11" * 32,
) -> bytes:
    """Build synthetic ZWAMEDIAITEM.ZMETADATA bytes for an iOS sticker."""
    tag32 = build_field(3, 0, 1 if include_audio else 0)
    if include_audio:
        audio = (
            build_field(1, 2, b"https://example.com/synthetic-audio.enc")
            + build_field(2, 2, mime.encode("utf-8"))
            + build_field(3, 2, sha256)
            + build_field(4, 0, file_size)
            + build_field(5, 0, duration)
            + build_field(7, 2, b"\x22" * 32)
            + build_field(8, 2, b"\x33" * 32)
            + build_field(9, 2, b"/v/t62.7114-24/synthetic")
        )
        tag32 += build_field(14, 2, audio)
    return build_field(4, 2, b"/v/t62.15575-24/synthetic-sticker") + build_field(32, 2, tag32)


def test_extract_ios_sticker_audio_with_tag_32_14() -> None:
    """extract_ios_sticker_audio parses Tag 32 -> Tag 14 without exposing CDN URLs or keys."""
    sha = b"\xaa" * 32
    blob = _build_ios_sticker_metadata(
        include_audio=True,
        mime="audio/ogg; codecs=opus",
        duration=7,
        file_size=9876,
        sha256=sha,
    )
    info = extract_ios_sticker_audio(blob)
    assert info == {
        "mime": "audio/ogg; codecs=opus",
        "duration": 7,
        "file_size": 9876,
        "sha256": sha,
    }


def test_extract_ios_sticker_audio_non_audio_and_invalid() -> None:
    """Non-audio stickers (Tag 32 without Tag 14) and empty/None blobs return None."""
    non_audio = _build_ios_sticker_metadata(include_audio=False)
    assert extract_ios_sticker_audio(non_audio) is None
    assert extract_ios_sticker_audio(None) is None
    assert extract_ios_sticker_audio(b"") is None


def test_hydrate_sticker_audio_ios_metadata_only(tmp_path: Path) -> None:
    """Metadata-only iOS audio stickers expose has_sticker_audio, duration, and mime."""
    db_path = tmp_path / "ChatStorage.sqlite"
    conn = sqlite3.connect(str(db_path))
    conn.executescript(
        """
        CREATE TABLE ZWAMESSAGE (Z_PK INTEGER PRIMARY KEY, ZMEDIAITEM INTEGER, ZMESSAGETYPE INTEGER);
        CREATE TABLE ZWAMEDIAITEM (Z_PK INTEGER PRIMARY KEY, ZMETADATA BLOB);
        """
    )
    audio_meta = _build_ios_sticker_metadata(include_audio=True, duration=10, sha256=b"\xbb" * 32)
    plain_meta = _build_ios_sticker_metadata(include_audio=False)
    conn.execute("INSERT INTO ZWAMEDIAITEM VALUES (1, ?)", (audio_meta,))
    conn.execute("INSERT INTO ZWAMEDIAITEM VALUES (2, ?)", (plain_meta,))
    conn.execute("INSERT INTO ZWAMESSAGE VALUES (101, 1, 15)")
    conn.execute("INSERT INTO ZWAMESSAGE VALUES (102, 2, 15)")
    conn.commit()

    rows = [
        {"msg_id": 101, "media_type": "sticker"},
        {"msg_id": 102, "media_type": "sticker"},
    ]
    _hydrate_sticker_audio(rows, "ios", conn)
    conn.close()

    assert rows[0]["has_sticker_audio"] == 1
    assert rows[0]["sticker_audio_duration"] == 10
    assert rows[0]["sticker_audio_mime"] == "audio/ogg; codecs=opus"
    assert "sticker_audio_path" not in rows[0]
    assert "has_sticker_audio" not in rows[1]


def test_hydrate_sticker_audio_ios_with_sticker_sqlite(tmp_path: Path) -> None:
    """When Sticker.sqlite has a matching ZWACDSTICKERSOUNDASSET row, sticker_audio_path is populated."""
    cs_path = tmp_path / "ChatStorage.sqlite"
    stk_path = tmp_path / "Sticker.sqlite"
    sha = b"\xcc" * 32

    stk_conn = sqlite3.connect(str(stk_path))
    stk_conn.execute(_ZWACDSTICKERSOUNDASSET_DDL)
    stk_conn.execute(
        """
        INSERT INTO ZWACDSTICKERSOUNDASSET
        (Z_PK, Z_ENT, Z_OPT, ZDURATION, ZFILELENGTH, ZSTICKER, ZMIMETYPE, ZRELATIVEPATH, ZFILEHASH, ZWAVEFORM)
        VALUES (1, 1, 1, 10, 4321, 1, 'audio/ogg; codecs=opus', 'pack/sound.opus', ?, NULL)
        """,
        (sha,),
    )
    stk_conn.commit()
    stk_conn.close()

    conn = sqlite3.connect(str(cs_path))
    conn.executescript(
        """
        CREATE TABLE ZWAMESSAGE (Z_PK INTEGER PRIMARY KEY, ZMEDIAITEM INTEGER, ZMESSAGETYPE INTEGER);
        CREATE TABLE ZWAMEDIAITEM (Z_PK INTEGER PRIMARY KEY, ZMETADATA BLOB);
        """
    )
    conn.execute("ATTACH DATABASE ? AS sticker_db", (str(stk_path),))
    conn.execute(
        "INSERT INTO ZWAMEDIAITEM VALUES (1, ?)",
        (_build_ios_sticker_metadata(include_audio=True, duration=10, sha256=sha),),
    )
    conn.execute("INSERT INTO ZWAMESSAGE VALUES (201, 1, 15)")
    conn.commit()

    rows = [{"msg_id": 201, "media_type": "sticker"}]
    _hydrate_sticker_audio(rows, "ios", conn)
    conn.close()

    assert rows[0]["has_sticker_audio"] == 1
    assert rows[0]["sticker_audio_path"] == "pack/sound.opus"
    assert rows[0]["sticker_audio_duration"] == 10
    assert rows[0]["sticker_audio_mime"] == "audio/ogg; codecs=opus"


def test_preserved_metadata_only_sticker_audio() -> None:
    """Preserved iOS audio stickers without a local file path still expose has_sticker_audio."""
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.execute(
        """
        CREATE TABLE preserved_messages (
            stanza_id TEXT,
            media_type TEXT,
            service_metadata TEXT
        )
        """
    )
    conn.execute(
        "INSERT INTO preserved_messages VALUES (?, ?, ?)",
        (
            "SYNTHETIC_STANZA_1",
            "sticker",
            json.dumps({"sticker_audio": {"mime": "audio/ogg; codecs=opus", "duration": 6}}),
        ),
    )
    raw = conn.execute("SELECT rowid, * FROM preserved_messages").fetchall()
    conn.close()

    hydrated = _hydrate_preserved_rows(raw)
    assert hydrated[0]["has_sticker_audio"] == 1
    assert hydrated[0]["sticker_audio_duration"] == 6
    assert hydrated[0]["sticker_audio_mime"] == "audio/ogg; codecs=opus"
    assert "sticker_audio_path" not in hydrated[0]


def test_hydrate_sticker_audio_ios_prefers_archive_copy_and_skips_negative_ids(
    tmp_path: Path,
) -> None:
    """arch.archive_copies overrides ZRELATIVEPATH and negative preserved msg_ids are skipped."""
    cs_path = tmp_path / "ChatStorage.sqlite"
    stk_path = tmp_path / "Sticker.sqlite"
    arch_path = tmp_path / "archive.db"
    sha = b"\xdd" * 32

    stk_conn = sqlite3.connect(str(stk_path))
    stk_conn.execute(_ZWACDSTICKERSOUNDASSET_DDL)
    stk_conn.execute(
        """
        INSERT INTO ZWACDSTICKERSOUNDASSET
        (Z_PK, Z_ENT, Z_OPT, ZDURATION, ZFILELENGTH, ZSTICKER, ZMIMETYPE, ZRELATIVEPATH, ZFILEHASH, ZWAVEFORM)
        VALUES (1, 1, 1, 8, 2048, 1, 'audio/ogg; codecs=opus', 'pack/sound.opus', ?, NULL)
        """,
        (sha,),
    )
    stk_conn.commit()
    stk_conn.close()

    arch_conn = sqlite3.connect(str(arch_path))
    arch_conn.execute("CREATE TABLE archive_copies (original_path TEXT, archive_path TEXT)")
    arch_conn.execute(
        "INSERT INTO archive_copies VALUES ('pack/sound.opus', 'Contacts/Alice/2026/sound.opus')"
    )
    arch_conn.commit()
    arch_conn.close()

    conn = sqlite3.connect(str(cs_path))
    conn.executescript(
        """
        CREATE TABLE ZWAMESSAGE (Z_PK INTEGER PRIMARY KEY, ZMEDIAITEM INTEGER, ZMESSAGETYPE INTEGER);
        CREATE TABLE ZWAMEDIAITEM (Z_PK INTEGER PRIMARY KEY, ZMETADATA BLOB);
        """
    )
    conn.execute("ATTACH DATABASE ? AS sticker_db", (str(stk_path),))
    conn.execute("ATTACH DATABASE ? AS arch", (str(arch_path),))
    conn.execute(
        "INSERT INTO ZWAMEDIAITEM VALUES (1, ?)",
        (_build_ios_sticker_metadata(include_audio=True, duration=8, sha256=sha),),
    )
    conn.execute("INSERT INTO ZWAMESSAGE VALUES (301, 1, 15)")
    conn.commit()

    rows = [
        {"msg_id": 301, "media_type": "sticker"},
        {"msg_id": -301, "media_type": "sticker"},
    ]
    _hydrate_sticker_audio(rows, "ios", conn)
    conn.close()

    assert rows[0]["has_sticker_audio"] == 1
    assert rows[0]["sticker_audio_path"] == "Contacts/Alice/2026/sound.opus"
    assert "has_sticker_audio" not in rows[1]


def test_ios_diff_preserves_sticker_audio_metadata(tmp_path: Path) -> None:
    """diff_and_extract_ios records Tag 32.14 metadata into service_metadata['sticker_audio']."""
    old_db = tmp_path / "old_ChatStorage.sqlite"
    cur_db = tmp_path / "cur_ChatStorage.sqlite"
    arch_db = tmp_path / ".wa_media_archiver.db"

    ddl = """
        CREATE TABLE ZWACHATSESSION (
            Z_PK INTEGER PRIMARY KEY,
            ZCONTACTJID TEXT,
            ZPARTNERNAME TEXT,
            ZGROUPINFO INTEGER,
            ZLASTMESSAGETEXT TEXT
        );
        CREATE TABLE ZWAMESSAGE (
            Z_PK INTEGER PRIMARY KEY,
            ZCHATSESSION INTEGER,
            ZSTANZAID TEXT,
            ZFROMJID TEXT,
            ZPUSHNAME TEXT,
            ZISFROMME INTEGER,
            ZMESSAGEDATE REAL,
            ZMESSAGETYPE INTEGER,
            ZTEXT TEXT,
            ZMEDIAITEM INTEGER,
            ZPARENTMESSAGE INTEGER,
            ZSTARRED INTEGER,
            ZGROUPEVENTTYPE INTEGER,
            ZFLAGS INTEGER
        );
        CREATE TABLE ZWAMEDIAITEM (
            Z_PK INTEGER PRIMARY KEY,
            ZMEDIALOCALPATH TEXT,
            ZVCARDNAME TEXT,
            ZVCARDSTRING TEXT,
            ZTITLE TEXT,
            ZMOVIEDURATION INTEGER,
            ZFILESIZE INTEGER,
            ZLATITUDE REAL,
            ZLONGITUDE REAL,
            ZMEDIAURL TEXT,
            ZMETADATA BLOB
        );
    """

    old_conn = sqlite3.connect(str(old_db))
    old_conn.executescript(ddl)
    old_conn.execute(
        "INSERT INTO ZWACHATSESSION VALUES (1, '15550101@s.whatsapp.net', 'Alice', NULL, NULL)"
    )
    old_conn.execute(
        "INSERT INTO ZWAMEDIAITEM VALUES (10, 'Media/15550101@s.whatsapp.net/s.webp', NULL, 'image/webp', NULL, 0, 1234, 0, 0, NULL, ?)",
        (_build_ios_sticker_metadata(include_audio=True, duration=9, sha256=b"\xee" * 32),),
    )
    old_conn.execute(
        "INSERT INTO ZWAMESSAGE VALUES (100, 1, 'STANZA_STK_1', '15550101@s.whatsapp.net', 'Alice', 0, 800000000, 15, NULL, 10, NULL, 0, 0, 0)"
    )
    old_conn.commit()
    old_conn.close()

    cur_conn = sqlite3.connect(str(cur_db))
    cur_conn.executescript(ddl)
    cur_conn.execute(
        "INSERT INTO ZWACHATSESSION VALUES (1, '15550101@s.whatsapp.net', 'Alice', NULL, NULL)"
    )
    cur_conn.commit()
    cur_conn.close()

    arch_conn = sqlite3.connect(str(arch_db))
    arch_conn.execute("CREATE TABLE archive_copies (original_path TEXT, archive_path TEXT)")
    arch_conn.execute("CREATE TABLE contacts (number TEXT, display_name TEXT, folder TEXT)")
    arch_conn.commit()
    arch_conn.close()

    extracted = diff_and_extract_ios(
        old_db_path=str(old_db),
        new_db_path=str(cur_db),
        archive_db_path=str(arch_db),
        logger=logging.getLogger("test_ios_audio_stickers"),
    )
    assert len(extracted) == 1
    meta = json.loads(extracted[0]["service_metadata"])
    assert meta["sticker_audio"] == {
        "mime": "audio/ogg; codecs=opus",
        "duration": 9,
    }
