"""Shared synthetic builders and integrity verifiers for E2E ingestion tests.

All generated databases, protobuf payloads, media files, ZIP exports, and encrypted
backup packages are 100% synthetic (fictional personas, +1-555-01XX numbers,
@example.com domains) and enforce real WhatsApp NOT NULL/PK constraints.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import plistlib
import sqlite3
import struct
import zipfile
from collections.abc import Sequence
from datetime import UTC, datetime
from pathlib import Path
from unittest.mock import patch

import lzfse
from cryptography.hazmat.primitives import padding
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
from wab_archiver import ios_e2e_reader
from wab_archiver import main as archiver_main

APPLE_EPOCH_OFFSET_S = 978_307_200


# ---------------------------------------------------------------------------
# Timestamp helpers
# ---------------------------------------------------------------------------


def ts_ms(year: int, month: int, day: int, hour: int = 12, minute: int = 0) -> int:
    """Return Unix epoch timestamp in milliseconds (UTC)."""
    return int(datetime(year, month, day, hour, minute, tzinfo=UTC).timestamp() * 1000)


def apple_ts(year: int, month: int, day: int, hour: int = 12, minute: int = 0) -> float:
    """Return CoreData / Apple epoch timestamp in seconds (UTC)."""
    return datetime(year, month, day, hour, minute, tzinfo=UTC).timestamp() - APPLE_EPOCH_OFFSET_S


# ---------------------------------------------------------------------------
# Synthetic media byte generators (valid format headers, deterministic MD5)
# ---------------------------------------------------------------------------


def make_jpeg_bytes(identifier: str) -> bytes:
    """Return a minimal valid JPEG stream with a deterministic unique payload."""
    payload = f"SYNTHETIC_JPEG_{identifier}".encode()
    return (
        b"\xff\xd8\xff\xe0\x00\x10JFIF\x00\x01\x01\x00\x00\x01\x00\x01\x00\x00"
        + payload
        + b"\xff\xd9"
    )


def make_mp4_bytes(identifier: str) -> bytes:
    """Return a minimal valid MP4 stream header with a deterministic unique payload."""
    payload = f"SYNTHETIC_MP4_{identifier}".encode()
    return b"\x00\x00\x00\x18ftypmp42\x00\x00\x00\x00isommp42" + payload


def make_pdf_bytes(identifier: str) -> bytes:
    """Return a minimal valid PDF stream with a deterministic unique payload."""
    payload = f"SYNTHETIC_PDF_{identifier}".encode()
    return b"%PDF-1.4\n1 0 obj\n<<>>\nendobj\n" + payload + b"\n%%EOF"


def make_opus_bytes(identifier: str) -> bytes:
    """Return a minimal valid Ogg Opus stream header with a deterministic unique payload."""
    payload = f"SYNTHETIC_OPUS_{identifier}".encode()
    return b"OggS\x00\x02\x00\x00\x00\x00\x00\x00\x00\x00" + payload


def make_vcard(full_name: str, phone: str, email: str) -> str:
    """Return a synthetic vCard 3.0 payload."""
    return (
        "BEGIN:VCARD\n"
        "VERSION:3.0\n"
        f"FN:{full_name}\n"
        f"TEL;TYPE=CELL:{phone}\n"
        f"EMAIL:{email}\n"
        "END:VCARD\n"
    )


# ---------------------------------------------------------------------------
# Ground-truth Android msgstore.db builder
# ---------------------------------------------------------------------------

ANDROID_SCHEMA_SQL = """
CREATE TABLE jid (
    _id INTEGER PRIMARY KEY AUTOINCREMENT,
    user TEXT NOT NULL,
    server TEXT NOT NULL,
    agent INTEGER,
    type INTEGER,
    raw_string TEXT,
    device INTEGER
);

CREATE TABLE jid_map (
    lid_row_id INTEGER PRIMARY KEY NOT NULL,
    jid_row_id INTEGER NOT NULL,
    sort_id INTEGER
);

CREATE TABLE lid_display_name (
    lid_row_id INTEGER PRIMARY KEY NOT NULL,
    display_name TEXT NOT NULL,
    username TEXT
);

CREATE TABLE chat (
    _id INTEGER PRIMARY KEY AUTOINCREMENT,
    jid_row_id INTEGER UNIQUE,
    hidden INTEGER DEFAULT 0,
    subject TEXT,
    created_timestamp INTEGER,
    display_message_row_id INTEGER,
    last_message_row_id INTEGER,
    last_read_message_row_id INTEGER,
    sort_timestamp INTEGER,
    account_jid_row_id INTEGER,
    group_type INTEGER NOT NULL DEFAULT 0,
    archived INTEGER DEFAULT 0,
    ephemeral_expiration INTEGER DEFAULT 0
);

CREATE TABLE message (
    _id INTEGER PRIMARY KEY AUTOINCREMENT,
    chat_row_id INTEGER NOT NULL,
    from_me INTEGER NOT NULL,
    key_id TEXT NOT NULL,
    sender_jid_row_id INTEGER,
    status INTEGER DEFAULT 0,
    timestamp INTEGER NOT NULL,
    message_type INTEGER NOT NULL,
    text_data TEXT,
    starred INTEGER DEFAULT 0,
    sort_id INTEGER NOT NULL DEFAULT 0,
    lookup_tables INTEGER DEFAULT 0
);

CREATE TABLE message_media (
    _id INTEGER PRIMARY KEY AUTOINCREMENT,
    message_row_id INTEGER NOT NULL,
    chat_row_id INTEGER NOT NULL,
    file_path TEXT,
    file_size INTEGER,
    media_name TEXT,
    message_url TEXT,
    mime_type TEXT,
    file_hash TEXT,
    width INTEGER DEFAULT 0,
    height INTEGER DEFAULT 0,
    media_duration INTEGER DEFAULT 0,
    transferred INTEGER DEFAULT 1
);

CREATE TABLE message_text (
    message_row_id INTEGER PRIMARY KEY,
    description TEXT,
    page_title TEXT,
    url TEXT,
    preview_type INTEGER
);

CREATE TABLE message_quoted (
    message_row_id INTEGER PRIMARY KEY AUTOINCREMENT,
    chat_row_id INTEGER NOT NULL,
    parent_message_chat_row_id INTEGER NOT NULL,
    from_me INTEGER NOT NULL,
    sender_jid_row_id INTEGER,
    key_id TEXT NOT NULL,
    timestamp INTEGER,
    message_type INTEGER,
    text_data TEXT
);

CREATE TABLE message_add_on (
    _id INTEGER PRIMARY KEY AUTOINCREMENT,
    chat_row_id INTEGER,
    from_me INTEGER NOT NULL,
    key_id TEXT NOT NULL,
    sender_jid_row_id INTEGER,
    parent_message_row_id INTEGER NOT NULL,
    timestamp INTEGER NOT NULL,
    status INTEGER DEFAULT 0,
    message_add_on_type INTEGER NOT NULL
);

CREATE TABLE message_add_on_reaction (
    message_add_on_row_id INTEGER PRIMARY KEY,
    reaction TEXT,
    sender_timestamp INTEGER
);

CREATE TABLE message_add_on_pin_in_chat (
    message_add_on_row_id INTEGER PRIMARY KEY,
    pin_in_chat_state INTEGER NOT NULL DEFAULT 0,
    sender_timestamp INTEGER
);

CREATE TABLE message_edit_info (
    message_row_id INTEGER PRIMARY KEY,
    original_key_id TEXT NOT NULL,
    edited_timestamp INTEGER NOT NULL,
    sender_timestamp INTEGER NOT NULL
);

CREATE TABLE message_forwarded (
    message_row_id INTEGER PRIMARY KEY,
    forward_score INTEGER DEFAULT 0
);

CREATE TABLE message_association (
    child_message_row_id INTEGER NOT NULL,
    parent_message_row_id INTEGER NOT NULL,
    association_type INTEGER NOT NULL
);

CREATE TABLE message_vcard (
    message_row_id INTEGER NOT NULL,
    vcard TEXT
);

CREATE TABLE message_system_number_change (
    message_row_id INTEGER PRIMARY KEY,
    old_jid_row_id INTEGER,
    new_jid_row_id INTEGER
);

CREATE TABLE group_participant_user (
    _id INTEGER PRIMARY KEY AUTOINCREMENT,
    group_jid_row_id INTEGER NOT NULL,
    user_jid_row_id INTEGER NOT NULL,
    rank INTEGER,
    pending INTEGER,
    add_timestamp INTEGER
);

CREATE TABLE call_log (
    _id INTEGER PRIMARY KEY AUTOINCREMENT,
    call_id TEXT NOT NULL,
    jid_row_id INTEGER NOT NULL,
    from_me INTEGER NOT NULL,
    timestamp INTEGER NOT NULL,
    video_call INTEGER DEFAULT 0,
    duration INTEGER DEFAULT 0,
    call_result INTEGER DEFAULT 0,
    bytes_transferred INTEGER DEFAULT 0,
    group_jid_row_id INTEGER
);

CREATE TABLE receipt_user (
    _id INTEGER PRIMARY KEY AUTOINCREMENT,
    message_row_id INTEGER NOT NULL,
    receipt_user_jid_row_id INTEGER NOT NULL,
    receipt_timestamp INTEGER,
    read_timestamp INTEGER,
    played_timestamp INTEGER
);

CREATE TABLE props (
    _id INTEGER PRIMARY KEY AUTOINCREMENT,
    key TEXT UNIQUE NOT NULL,
    value TEXT
);

CREATE INDEX message_chat_row_id_index ON message (chat_row_id, timestamp);
CREATE INDEX message_key_id_index ON message (key_id);
CREATE INDEX message_media_message_row_id_index ON message_media (message_row_id);
CREATE INDEX message_add_on_parent_message_row_id_index ON message_add_on (parent_message_row_id);
CREATE INDEX receipt_user_message_row_id_index ON receipt_user (message_row_id);
CREATE INDEX group_participant_user_group_jid_row_id_index ON group_participant_user (group_jid_row_id);
"""


def create_android_msgstore(db_path: Path) -> sqlite3.Connection:
    """Create a fresh ground-truth Android msgstore.db and return its open connection."""
    db_path.parent.mkdir(parents=True, exist_ok=True)
    if db_path.exists():
        db_path.unlink()
    conn = sqlite3.connect(str(db_path))
    conn.executescript(ANDROID_SCHEMA_SQL)
    conn.commit()
    return conn


def write_contacts_csv(path: Path, contacts: Sequence[tuple[str, str]], encoding: str) -> Path:
    """Write a name,phone contacts file using the specified encoding."""
    path.parent.mkdir(parents=True, exist_ok=True)
    lines = ["name,phone"] + [f"{name},{phone}" for name, phone in contacts]
    path.write_text("\n".join(lines) + "\n", encoding=encoding)
    return path


# ---------------------------------------------------------------------------
# Ground-truth iOS SQLite builders
# ---------------------------------------------------------------------------

IOS_CHATSTORAGE_SCHEMA_SQL = """
CREATE TABLE ZWACHATSESSION (
    Z_PK INTEGER PRIMARY KEY,
    ZCONTACTJID TEXT NOT NULL,
    ZGROUPINFO INTEGER,
    ZPARTNERNAME TEXT,
    ZCONTACTABID INTEGER,
    ZLASTMESSAGEDATE REAL,
    ZLASTMESSAGETEXT TEXT,
    ZARCHIVED INTEGER DEFAULT 0,
    ZEPHEMERALDURATION INTEGER DEFAULT 0
);

CREATE TABLE ZWAGROUPINFO (
    Z_PK INTEGER PRIMARY KEY,
    ZCHATSESSION INTEGER,
    ZCREATORJID TEXT,
    ZCREATIONDATE REAL,
    ZSUBJECTTIMESTAMP REAL,
    ZTEXT TEXT
);

CREATE TABLE ZWAGROUPMEMBER (
    Z_PK INTEGER PRIMARY KEY,
    ZCHATSESSION INTEGER,
    ZMEMBERJID TEXT NOT NULL,
    ZISADMIN INTEGER DEFAULT 0,
    ZISACTIVE INTEGER DEFAULT 1
);

CREATE TABLE ZWAMEDIAITEM (
    Z_PK INTEGER PRIMARY KEY,
    ZMEDIALOCALPATH TEXT,
    ZMEDIAURL TEXT,
    ZTITLE TEXT,
    ZFILESIZE INTEGER DEFAULT 0,
    ZMOVIEDURATION INTEGER DEFAULT 0,
    ZVCARDNAME TEXT,
    ZVCARDSTRING TEXT,
    ZMETADATA BLOB
);

CREATE TABLE ZWAMESSAGE (
    Z_PK INTEGER PRIMARY KEY,
    ZSTANZAID TEXT NOT NULL,
    ZMESSAGEDATE REAL NOT NULL,
    ZISFROMME INTEGER NOT NULL,
    ZCHATSESSION INTEGER NOT NULL,
    ZMEDIAITEM INTEGER,
    ZGROUPMEMBER INTEGER,
    ZFROMJID TEXT,
    ZTOJID TEXT,
    ZPUSHNAME TEXT,
    ZTEXT TEXT,
    ZMESSAGETYPE INTEGER NOT NULL DEFAULT 0,
    ZFLAGS INTEGER DEFAULT 0,
    ZGROUPEVENTTYPE INTEGER DEFAULT 0,
    ZPARENTMESSAGE INTEGER,
    ZSTARRED INTEGER DEFAULT 0,
    ZRECEIPTINFO BLOB
);

CREATE TABLE ZWAPROFILEPUSHNAME (
    Z_PK INTEGER PRIMARY KEY,
    ZJID TEXT NOT NULL,
    ZPUSHNAME TEXT
);

CREATE TABLE ZWAMESSAGEDATAITEM (
    Z_PK INTEGER PRIMARY KEY,
    ZMESSAGE INTEGER NOT NULL,
    ZTITLE TEXT,
    ZSUMMARY TEXT,
    ZCONTENT1 TEXT,
    ZCONTENT2 TEXT,
    ZTYPE INTEGER DEFAULT 0
);
"""


def create_ios_chatstorage(db_path: Path) -> sqlite3.Connection:
    """Create a fresh ground-truth iOS ChatStorage.sqlite and return its open connection."""
    db_path.parent.mkdir(parents=True, exist_ok=True)
    if db_path.exists():
        db_path.unlink()
    conn = sqlite3.connect(str(db_path))
    conn.executescript(IOS_CHATSTORAGE_SCHEMA_SQL)
    conn.commit()
    return conn


def create_ios_extchat_db(db_path: Path) -> sqlite3.Connection:
    """Create a synthetic ExtChatDatabase.sqlite with message_parent_association."""
    db_path.parent.mkdir(parents=True, exist_ok=True)
    if db_path.exists():
        db_path.unlink()
    conn = sqlite3.connect(str(db_path))
    conn.execute(
        """
        CREATE TABLE message_parent_association (
            Z_PK INTEGER PRIMARY KEY,
            message_id INTEGER,
            parent_message_id INTEGER,
            association_type INTEGER
        )
        """
    )
    conn.commit()
    return conn


def create_ios_callhistory_db(db_path: Path) -> sqlite3.Connection:
    """Create a synthetic CallHistory.sqlite matching real iOS ZWACDCALLEVENT tables."""
    db_path.parent.mkdir(parents=True, exist_ok=True)
    if db_path.exists():
        db_path.unlink()
    conn = sqlite3.connect(str(db_path))
    conn.executescript(
        """
        CREATE TABLE ZWAAGGREGATECALLEVENT (
            Z_PK INTEGER PRIMARY KEY,
            ZVIDEO INTEGER DEFAULT 0,
            ZINCOMING INTEGER DEFAULT 0
        );
        CREATE TABLE ZWACDCALLEVENT (
            Z_PK INTEGER PRIMARY KEY,
            ZCALLIDSTRING TEXT NOT NULL,
            ZGROUPJIDSTRING TEXT,
            ZDATE REAL,
            ZDURATION REAL,
            ZOUTCOME INTEGER,
            ZBYTESRECEIVED INTEGER DEFAULT 0,
            ZBYTESSENT INTEGER DEFAULT 0,
            ZAGGREGATECALLEVENT INTEGER
        );
        CREATE TABLE ZWACDCALLEVENTPARTICIPANT (
            Z_PK INTEGER PRIMARY KEY,
            ZCALLEVENT INTEGER NOT NULL,
            ZJIDSTRING TEXT NOT NULL
        );
        """
    )
    conn.commit()
    return conn


def create_ios_contactsv2_db(db_path: Path, contacts: Sequence[tuple[str, str]]) -> Path:
    """Create a synthetic ContactsV2.sqlite populated with (jid, full_name) pairs."""
    db_path.parent.mkdir(parents=True, exist_ok=True)
    if db_path.exists():
        db_path.unlink()
    conn = sqlite3.connect(str(db_path))
    conn.execute(
        """
        CREATE TABLE ZWAADDRESSBOOKCONTACT (
            Z_PK INTEGER PRIMARY KEY,
            ZWHATSAPPID TEXT,
            ZFULLNAME TEXT,
            ZHIGHLIGHTEDNAME TEXT,
            ZPHONENUMBER TEXT
        )
        """
    )
    for idx, (jid, name) in enumerate(contacts, start=1):
        phone = jid.split("@", 1)[0]
        conn.execute(
            "INSERT INTO ZWAADDRESSBOOKCONTACT VALUES (?, ?, ?, ?, ?)",
            (idx, jid, name, name, f"+{phone}"),
        )
    conn.commit()
    conn.close()
    return db_path


def create_ios_addressbook_db(db_path: Path, contacts: Sequence[tuple[str, str, str]]) -> Path:
    """Create a synthetic AddressBook.sqlitedb with (first, last, phone) rows."""
    db_path.parent.mkdir(parents=True, exist_ok=True)
    if db_path.exists():
        db_path.unlink()
    conn = sqlite3.connect(str(db_path))
    conn.executescript(
        """
        CREATE TABLE ABPerson (
            ROWID INTEGER PRIMARY KEY,
            First TEXT,
            Middle TEXT,
            Last TEXT,
            Organization TEXT
        );
        CREATE TABLE ABMultiValue (
            UID INTEGER PRIMARY KEY,
            record_id INTEGER NOT NULL,
            property INTEGER NOT NULL,
            identifier INTEGER,
            label INTEGER,
            value TEXT
        );
        """
    )
    for idx, (first, last, phone) in enumerate(contacts, start=1):
        conn.execute(
            "INSERT INTO ABPerson (ROWID, First, Last, Organization) VALUES (?, ?, ?, NULL)",
            (idx, first, last),
        )
        conn.execute(
            "INSERT INTO ABMultiValue (UID, record_id, property, identifier, label, value) "
            "VALUES (?, ?, 3, 0, NULL, ?)",
            (idx, idx, phone),
        )
    conn.commit()
    conn.close()
    return db_path


def create_ios_lid_db(db_path: Path, mappings: Sequence[tuple[str, str]]) -> Path:
    """Create a synthetic LID.sqlite mapping (lid_jid, phone_number)."""
    db_path.parent.mkdir(parents=True, exist_ok=True)
    if db_path.exists():
        db_path.unlink()
    conn = sqlite3.connect(str(db_path))
    conn.execute("CREATE TABLE ZWAZACCOUNT (ZIDENTIFIER TEXT, ZPHONENUMBER TEXT)")
    conn.executemany("INSERT INTO ZWAZACCOUNT (ZIDENTIFIER, ZPHONENUMBER) VALUES (?, ?)", mappings)
    conn.commit()
    conn.close()
    return db_path


# ---------------------------------------------------------------------------
# iOS E2E iCloud (.enc + .tar) packager
# ---------------------------------------------------------------------------


def encrypt_e2e_standalone(plaintext: bytes, backup_key: bytes, compress: bool) -> bytes:
    """Encrypt a standalone SQLite database into WhatsApp iOS E2E .enc format."""
    zero32 = b"\x00" * 32
    file_key = ios_e2e_reader.wa_hkdf(backup_key, zero32, b"file", 32)
    auth_key = ios_e2e_reader.wa_hkdf(backup_key, zero32, b"file-verify", 32)

    if compress:
        comp = lzfse.compress(plaintext)  # ty: ignore[missing-attribute]
        body = (
            b"pbze"
            + struct.pack(">Q", 1048576)
            + struct.pack(">QQ", len(plaintext), len(comp))
            + comp
        )
        flags = 0x83
    else:
        body = plaintext
        flags = 0x03

    iv = b"\x11" * 16
    padder = padding.PKCS7(128).padder()
    padded = padder.update(body) + padder.finalize()
    cipher = Cipher(algorithms.AES(file_key), modes.CBC(iv))
    enc = cipher.encryptor()
    ct = enc.update(padded) + enc.finalize()
    header_and_ct = bytes([flags, 1]) + iv + ct
    tag = hmac.new(auth_key, header_and_ct, hashlib.sha256).digest()
    return header_and_ct + tag


def _make_tar_header(name: str, size: int) -> bytearray:
    hdr = bytearray(512)
    name_b = name.encode("ascii")
    hdr[: len(name_b)] = name_b
    hdr[100:108] = b"0000644\x00"
    hdr[108:116] = b"0000000\x00"
    hdr[116:124] = b"0000000\x00"
    hdr[124:136] = f"{size:011o}\x00".encode("ascii")
    hdr[136:148] = b"00000000000\x00"
    hdr[148:156] = b"        "
    hdr[156:157] = b"W"
    hdr[257:263] = b"ustar\x00"
    hdr[263:265] = b"00"
    chk = sum(hdr)
    hdr[148:156] = f"{chk:06o}\x00 ".encode("ascii")
    return hdr


def build_e2e_tar(
    entries: Sequence[tuple[str, bytes | None, str | None]], backup_key: bytes
) -> bytes:
    """Build an encrypted WhatsApp iOS E2E Media.tar archive."""
    tar_root_key = ios_e2e_reader.wa_hkdf(backup_key, b"\x00" * 32, b"tar", 32)
    out = bytearray()
    headers = bytearray()
    for idx, (rel_path, content, link_target) in enumerate(entries):
        salt = bytes([(idx % 250) + 1]) * 32
        salt_name = base64.urlsafe_b64encode(salt).decode("ascii")
        derived = ios_e2e_reader.wa_hkdf(tar_root_key, salt, b"\x00", 80)
        aes_key, mac_key, iv = derived[:32], derived[32:64], derived[64:80]

        path_b = rel_path.encode("utf-8")
        if link_target is None:
            assert content is not None
            rec = (
                bytes([1, 0])
                + struct.pack(">Q", 1700000000000)
                + bytes([len(path_b)])
                + path_b
                + struct.pack(">Q", len(content))
                + content
            )
        else:
            rec = (
                bytes([1, 1])
                + struct.pack(">Q", 1700000000000)
                + bytes([len(path_b)])
                + path_b
                + link_target.encode("utf-8")
            )

        padder = padding.PKCS7(128).padder()
        padded = padder.update(rec) + padder.finalize()
        cipher = Cipher(algorithms.AES(aes_key), modes.CBC(iv))
        enc = cipher.encryptor()
        ct = enc.update(padded) + enc.finalize()
        tag = hmac.new(mac_key, iv + ct, hashlib.sha256).digest()
        payload = ct + tag

        hdr = _make_tar_header(salt_name, len(payload))
        headers.extend(hdr)
        out.extend(hdr)
        out.extend(payload)
        pad_len = (-len(payload)) % 512
        out.extend(b"\x00" * pad_len)

    out.extend(b"\x00" * 1024)
    trailer_tag = hmac.new(tar_root_key, bytes(headers), hashlib.sha256).digest()
    out.append(1)
    out.extend(trailer_tag)
    return bytes(out)


def build_ios_e2e_backup(
    e2e_dir: Path,
    key_hex: str,
    encrypted_dbs: dict[str, bytes],
    tar_entries: Sequence[tuple[str, bytes | None, str | None]],
) -> None:
    """Populate a synthetic iOS E2E iCloud backup directory with .enc, Media.tar, plist, and inventory."""
    e2e_dir.mkdir(parents=True, exist_ok=True)
    backup_key = bytes.fromhex(key_hex)

    e_map: dict[str, int] = {}
    for filename, raw_bytes in encrypted_dbs.items():
        enc_bytes = encrypt_e2e_standalone(raw_bytes, backup_key, compress=True)
        out_name = filename if filename.endswith(".enc") else f"{filename}.enc"
        (e2e_dir / out_name).write_bytes(enc_bytes)
        e_map[out_name[:2]] = len(enc_bytes)

    if tar_entries:
        media_tar = build_e2e_tar(tar_entries, backup_key)
        (e2e_dir / "Media.tar").write_bytes(media_tar)
        e_map["Me"] = len(media_tar)

    plist_data = {
        "Version": 7,
        "Date": "2026-12-06T00:00:00Z",
        "E": e_map,
        "S": 999999999,
    }
    (e2e_dir / "Backup.plist").write_bytes(plistlib.dumps(plist_data))

    inv_files = []
    for p in sorted(e2e_dir.iterdir()):
        inv_files.append(
            {
                "name": p.name,
                "size": p.stat().st_size,
                "sha256": hashlib.sha256(p.read_bytes()).hexdigest(),
            }
        )
    (e2e_dir / "collection_inventory.json").write_text(
        json.dumps({"format_version": 1, "files": inv_files}),
        encoding="utf-8",
    )


# ---------------------------------------------------------------------------
# Export ZIP builder
# ---------------------------------------------------------------------------


def build_export_zip(
    zip_path: Path,
    chat_filename: str,
    chat_lines: Sequence[str],
    attachments: dict[str, bytes],
) -> Path:
    """Create a synthetic WhatsApp 'Export chat' ZIP file with transcript and attachments."""
    zip_path.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(zip_path, "w") as zf:
        zf.writestr(chat_filename, "\n".join(chat_lines) + "\n")
        for name, data in attachments.items():
            zf.writestr(name, data)
    return zip_path


# ---------------------------------------------------------------------------
# CLI runner, Viewer client & integrity verifiers
# ---------------------------------------------------------------------------


def run_archiver_cli(argv: Sequence[str]) -> None:
    """Invoke wab_archiver.main.main() with the given CLI arguments."""
    with patch("sys.argv", ["wab-archiver", *argv]):
        archiver_main.main()


def make_viewer_client(archive_dir: Path):
    """Create a Flask test client mounted on the given archive directory."""
    from wab_viewer.main import create_app

    app = create_app(archive_dir, rescan=True, base_path="")
    app.config["TESTING"] = True
    return app.test_client()


def assert_sqlite_integrity(db_path: Path) -> None:
    """Assert that a SQLite database passes PRAGMA integrity_check."""
    assert db_path.exists(), f"Expected SQLite DB at {db_path}"
    conn = sqlite3.connect(str(db_path))
    try:
        rows = conn.execute("PRAGMA integrity_check").fetchall()
    finally:
        conn.close()
    assert rows == [("ok",)], f"Integrity check failed for {db_path}: {rows}"


def assert_no_stale_wal_sidecars(db_path: Path) -> None:
    """Assert that no orphaned -wal, -shm, or -journal sidecar files remain."""
    for suffix in ("-wal", "-shm", "-journal"):
        sidecar = Path(f"{db_path}{suffix}")
        assert not sidecar.exists(), f"Unexpected stale SQLite sidecar: {sidecar}"


def assert_archive_integrity(archive_dir: Path) -> None:
    """Run integrity checks across all known archive, preservation, and snapshot DBs."""
    arc_db = archive_dir / ".wa_media_archiver.db"
    if arc_db.exists():
        assert_sqlite_integrity(arc_db)

    wa_dbs = archive_dir / "Whatsapp Databases"
    if wa_dbs.exists():
        for name in ("preserved_messages.db", "msgstore.db", "ChatStorage.sqlite"):
            candidate = wa_dbs / name
            if candidate.exists():
                assert_sqlite_integrity(candidate)
