"""Neutral chat database schema (platform-independent) used by wab-import."""

import sqlite3
from pathlib import Path

SCHEMA_VERSION = 1

_SCHEMA = """
CREATE TABLE schema_version (version INTEGER NOT NULL);

CREATE TABLE platform (
    id INTEGER PRIMARY KEY,
    name TEXT NOT NULL UNIQUE
);

CREATE TABLE account (
    id INTEGER PRIMARY KEY,
    platform_id INTEGER NOT NULL UNIQUE REFERENCES platform(id),
    label TEXT,
    -- the single "me" contact; NULL until the first import that sees one of my identities
    self_contact_id INTEGER REFERENCES contact(id)
);

CREATE TABLE identity (
    id INTEGER PRIMARY KEY,
    account_id INTEGER NOT NULL REFERENCES account(id),
    normalized TEXT NOT NULL,
    raw TEXT NOT NULL,
    UNIQUE (account_id, normalized)
);

CREATE TABLE contact (
    id INTEGER PRIMARY KEY,
    platform_id INTEGER NOT NULL REFERENCES platform(id),
    display_name TEXT,
    phone TEXT,
    raw_sender TEXT NOT NULL,
    UNIQUE (platform_id, raw_sender)
);

CREATE TABLE conversation (
    id INTEGER PRIMARY KEY,
    platform_id INTEGER NOT NULL REFERENCES platform(id),
    account_id INTEGER NOT NULL REFERENCES account(id),
    title TEXT NOT NULL,
    title_key TEXT NOT NULL,
    is_group INTEGER NOT NULL DEFAULT 0,
    source_zip TEXT,
    first_sent_at TEXT,
    last_sent_at TEXT,
    UNIQUE (account_id, title_key)
);

CREATE TABLE conversation_member (
    conversation_id INTEGER NOT NULL REFERENCES conversation(id),
    contact_id INTEGER NOT NULL REFERENCES contact(id),
    PRIMARY KEY (conversation_id, contact_id)
);

CREATE TABLE message (
    id INTEGER PRIMARY KEY,
    conversation_id INTEGER NOT NULL REFERENCES conversation(id),
    sender_contact_id INTEGER REFERENCES contact(id),
    kind TEXT NOT NULL CHECK (kind IN ('text', 'system', 'attachment')),
    text TEXT,
    sent_at TEXT NOT NULL,
    raw_header TEXT,
    dedup_key TEXT NOT NULL,
    source_zip TEXT,
    UNIQUE (conversation_id, dedup_key)
);
CREATE INDEX idx_message_conv_time ON message(conversation_id, sent_at);

CREATE TABLE attachment (
    id INTEGER PRIMARY KEY,
    message_id INTEGER NOT NULL REFERENCES message(id),
    -- relative to the chats_media/ folder next to the DB: "<conversation id>/<file name>"
    rel_path TEXT,
    kind TEXT NOT NULL,
    status TEXT NOT NULL CHECK (status IN ('ok', 'omitted', 'missing')),
    size INTEGER,
    sha256 TEXT
);
CREATE INDEX idx_attachment_message ON attachment(message_id);
CREATE INDEX idx_attachment_sha ON attachment(sha256);

CREATE TABLE import_run (
    id INTEGER PRIMARY KEY,
    zips TEXT NOT NULL,  -- resolved absolute path of the zip
    status TEXT NOT NULL CHECK (status IN ('ok', 'failed')),
    error TEXT,
    messages_added INTEGER NOT NULL DEFAULT 0,
    messages_skipped INTEGER NOT NULL DEFAULT 0,
    attachments_added INTEGER NOT NULL DEFAULT 0,
    ran_at TEXT NOT NULL DEFAULT (datetime('now'))
);
"""


def _connect(path: Path) -> sqlite3.Connection:
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys=ON")
    return conn


def init_db(path: Path, *, force: bool = False) -> sqlite3.Connection:
    """Create a fresh DB at ``path``; refuse to overwrite unless ``force``."""
    path = Path(path)
    if path.exists():
        if not force:
            raise FileExistsError(str(path))
        path.unlink()
    conn = _connect(path)
    conn.executescript(_SCHEMA)
    conn.execute("INSERT INTO schema_version(version) VALUES (?)", (SCHEMA_VERSION,))
    conn.commit()
    return conn


def open_db(path: Path) -> sqlite3.Connection:
    """Open an existing DB, checking its schema version."""
    path = Path(path)
    if not path.exists():
        raise FileNotFoundError(str(path))
    conn = _connect(path)
    try:
        row = conn.execute("SELECT version FROM schema_version").fetchone()
    except sqlite3.DatabaseError as exc:
        conn.close()
        raise ValueError(f"{path} is not a chat database: {exc}") from exc
    if row is None or row[0] != SCHEMA_VERSION:
        conn.close()
        found = None if row is None else row[0]
        raise ValueError(f"unsupported schema version {found}, expected {SCHEMA_VERSION}")
    return conn
