import sqlite3

import pytest
from shared import chat_store

pytestmark = pytest.mark.importer

EXPECTED = {
    "schema_version", "platform", "account", "identity", "contact", "conversation",
    "conversation_member", "message", "attachment", "import_run",
}  # fmt: skip


def _tables(conn):
    rows = conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
    return {r[0] for r in rows if not r[0].startswith("sqlite_")}


def _conv(conn, title="c"):
    conn.execute("INSERT OR IGNORE INTO platform(name) VALUES ('whatsapp_export')")
    pid = conn.execute("SELECT id FROM platform").fetchone()[0]
    conn.execute("INSERT OR IGNORE INTO account(platform_id, label) VALUES (?, 'me')", (pid,))
    aid = conn.execute("SELECT id FROM account").fetchone()[0]
    cur = conn.execute(
        "INSERT INTO conversation(platform_id, account_id, title, title_key, is_group)"
        " VALUES (?, ?, ?, ?, 0)",
        (pid, aid, title, title.lower()),
    )
    return cur.lastrowid


def _msg(conn, conv, key, kind="text"):
    cur = conn.execute(
        "INSERT INTO message(conversation_id, kind, sent_at, dedup_key) VALUES (?, ?, ?, ?)",
        (conv, kind, "2024-01-01T10:00:00", key),
    )
    return cur.lastrowid


def test_init_creates_all_tables(tmp_path):
    conn = chat_store.init_db(tmp_path / "c.db")
    assert _tables(conn) == EXPECTED
    assert conn.execute("SELECT version FROM schema_version").fetchone()[0] == 1


def test_init_refuses_existing_without_force(tmp_path):
    chat_store.init_db(tmp_path / "c.db").close()
    with pytest.raises(FileExistsError):
        chat_store.init_db(tmp_path / "c.db")


def test_force_recreates(tmp_path):
    conn = chat_store.init_db(tmp_path / "c.db")
    _conv(conn)
    conn.commit()
    conn.close()
    conn = chat_store.init_db(tmp_path / "c.db", force=True)
    assert conn.execute("SELECT COUNT(*) FROM conversation").fetchone()[0] == 0


def test_open_missing(tmp_path):
    with pytest.raises(FileNotFoundError):
        chat_store.open_db(tmp_path / "nope.db")


def test_open_rejects_wrong_version(tmp_path):
    conn = chat_store.init_db(tmp_path / "c.db")
    conn.execute("UPDATE schema_version SET version = 99")
    conn.commit()
    conn.close()
    with pytest.raises(ValueError):
        chat_store.open_db(tmp_path / "c.db")


def test_open_sets_row_factory_and_fk(tmp_path):
    chat_store.init_db(tmp_path / "c.db").close()
    conn = chat_store.open_db(tmp_path / "c.db")
    assert conn.row_factory is sqlite3.Row
    assert conn.execute("PRAGMA foreign_keys").fetchone()[0] == 1


def test_dedup_key_unique_per_conversation(tmp_path):
    conn = chat_store.init_db(tmp_path / "c.db")
    c1, c2 = _conv(conn, "a"), _conv(conn, "b")
    _msg(conn, c1, "k")
    with pytest.raises(sqlite3.IntegrityError):
        _msg(conn, c1, "k")
    _msg(conn, c2, "k")


def test_conversation_title_unique_per_account(tmp_path):
    conn = chat_store.init_db(tmp_path / "c.db")
    _conv(conn, "a")
    with pytest.raises(sqlite3.IntegrityError):
        _conv(conn, "A")


def test_message_kind_check(tmp_path):
    conn = chat_store.init_db(tmp_path / "c.db")
    c = _conv(conn)
    with pytest.raises(sqlite3.IntegrityError):
        _msg(conn, c, "k", kind="bogus")


def test_attachment_status_check(tmp_path):
    conn = chat_store.init_db(tmp_path / "c.db")
    m = _msg(conn, _conv(conn), "k", kind="attachment")
    conn.execute("INSERT INTO attachment(message_id, kind, status) VALUES (?, 'image', 'ok')", (m,))
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute(
            "INSERT INTO attachment(message_id, kind, status) VALUES (?, 'image', 'bad')", (m,)
        )


def test_import_run_status_check(tmp_path):
    conn = chat_store.init_db(tmp_path / "c.db")
    conn.execute("INSERT INTO import_run(zips, status) VALUES ('/a.zip', 'ok')")
    conn.execute("INSERT INTO import_run(zips, status, error) VALUES ('/b.zip', 'failed', 'x')")
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute("INSERT INTO import_run(zips, status) VALUES ('/c.zip', 'bogus')")
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute("INSERT INTO import_run(zips) VALUES ('/d.zip')")


def test_account_self_contact_column(tmp_path):
    conn = chat_store.init_db(tmp_path / "c.db")
    cols = {r[1] for r in conn.execute("PRAGMA table_info(account)")}
    assert "self_contact_id" in cols
