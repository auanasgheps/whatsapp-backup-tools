import pytest
from shared.chat_store import init_db
from wab_import.identity import (
    add_identities,
    ensure_account,
    identity_set,
    list_identities,
    normalize_identity,
    remove_identity,
)

pytestmark = pytest.mark.importer


@pytest.fixture
def conn(tmp_path):
    c = init_db(tmp_path / "chats.db")
    yield c
    c.close()


def test_phone_forms_equal():
    assert normalize_identity("+39 333 1234567") == "00393331234567"
    assert normalize_identity("00393331234567") == "00393331234567"
    assert normalize_identity("(0039) 333-123.4567") == "00393331234567"


def test_name_casefold_and_spaces():
    assert normalize_identity("  Anna   ROSSI ") == "anna rossi"
    with pytest.raises(ValueError):
        normalize_identity("   ")


def test_short_digit_strings_are_names():
    assert normalize_identity("12345") == "12345"
    assert normalize_identity("+12 345") == "+12 345"


def test_add_is_additive_and_idempotent(conn):
    acc = ensure_account(conn)
    assert add_identities(conn, acc, ["Dora", "0039 333 1234567"]) == ["dora", "00393331234567"]
    assert add_identities(conn, acc, ["+39 333 1234567", "DORA"]) == []
    assert add_identities(conn, acc, ["Other"]) == ["other"]
    assert identity_set(conn, acc) == {"dora", "00393331234567", "other"}
    assert list_identities(conn, acc) == ["Dora", "0039 333 1234567", "Other"]


def test_remove(conn):
    acc = ensure_account(conn)
    add_identities(conn, acc, ["Dora", "+39 333 1234567"])
    assert remove_identity(conn, acc, "00393331234567") is True
    assert remove_identity(conn, acc, "00393331234567") is False
    assert identity_set(conn, acc) == {"dora"}


def test_ensure_account_is_single(conn):
    assert ensure_account(conn) == ensure_account(conn)
    assert conn.execute("SELECT COUNT(*) FROM account").fetchone()[0] == 1
    assert conn.execute("SELECT COUNT(*) FROM platform").fetchone()[0] == 1


def test_unicode_nfc_nfd_equal(conn):
    nfc, nfd = "Jos\u00e9", "Jose\u0301"
    assert normalize_identity(nfc) == normalize_identity(nfd)
    acc = ensure_account(conn)
    assert add_identities(conn, acc, [nfc]) == ["jos\u00e9"]
    assert add_identities(conn, acc, [nfd]) == []
