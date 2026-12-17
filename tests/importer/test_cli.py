import sqlite3

import pytest
from wab_import.main import main

pytestmark = pytest.mark.importer


def line(t, who, text, d="13/05/2023"):
    return f"{d}, {t} - {who}: {text}\n"


CHAT = (
    line("10:00", "Anna", "hi")
    + line("10:01", "Dora", "yo")
    + line("10:02", "Anna", "IMG-1.jpg (file attached)")
)


@pytest.fixture
def db(tmp_path):
    return str(tmp_path / "chats.db")


def test_init_then_add_then_summary(db, make_zip, capsys):
    z = make_zip({"_chat.txt": CHAT, "IMG-1.jpg": b"x"}, "WhatsApp Chat with Anna.zip")
    assert main(["init", "--db", db]) == 0
    assert main(["add", str(z), "--me", "Dora", "--db", db]) == 0
    out = capsys.readouterr().out
    assert "OK WhatsApp Chat with Anna.zip: 3 added, 0 skipped" in out
    assert main(["summary", "--db", db]) == 0
    out = capsys.readouterr().out
    assert "Anna" in out and "direct" in out and "3 messages" in out
    assert "1 ok" in out and "0 omitted" in out and "0 missing" in out
    assert "2023-05-13" in out
    # re-run is idempotent
    assert main(["add", str(z), "--db", db]) == 0
    assert "0 added, 3 skipped" in capsys.readouterr().out


def test_summary_empty(db, capsys):
    main(["init", "--db", db])
    capsys.readouterr()
    assert main(["summary", "--db", db]) == 0
    assert "no conversations" in capsys.readouterr().out.lower()


def test_archive_root_default_and_missing_location(tmp_path, capsys):
    assert main(["init", "--archive-root", str(tmp_path)]) == 0
    assert (tmp_path / "chats.db").exists()
    assert main(["summary"]) == 2
    err = capsys.readouterr().err
    assert "--db" in err and "--archive-root" in err


def test_add_requires_me_first_time(db, make_zip, capsys):
    z = make_zip({"_chat.txt": CHAT})
    main(["init", "--db", db])
    assert main(["add", str(z), "--db", db]) == 2
    assert "--me" in capsys.readouterr().err


def test_add_missing_db(db, make_zip, capsys):
    z = make_zip({"_chat.txt": CHAT})
    assert main(["add", str(z), "--me", "Dora", "--db", db]) == 2
    assert "init" in capsys.readouterr().err


def test_add_exit_code_on_failed_zip(db, make_zip, capsys):
    good = make_zip({"_chat.txt": CHAT}, "WhatsApp Chat with Good.zip")
    bad = make_zip({"_chat.txt": "random text\n"}, "WhatsApp Chat with Bad.zip")
    main(["init", "--db", db])
    assert main(["add", str(bad), str(good), "--me", "Dora", "--db", db]) == 1
    out = capsys.readouterr().out
    assert "FAILED WhatsApp Chat with Bad.zip:" in out
    assert "OK WhatsApp Chat with Good.zip" in out


def test_me_add_list_remove(db, capsys):
    main(["init", "--db", db])
    assert main(["me", "add", "Dora", "--db", db]) == 0
    assert main(["me", "add", "+39 333 1111111", "--db", db]) == 0
    capsys.readouterr()
    assert main(["me", "list", "--db", db]) == 0
    out = capsys.readouterr().out
    assert "Dora" in out and "+39 333 1111111" in out
    assert main(["me", "remove", "dora", "--db", db]) == 0
    capsys.readouterr()
    main(["me", "list", "--db", db])
    assert "Dora" not in capsys.readouterr().out
    assert main(["me", "remove", "nobody", "--db", db]) == 1


def test_init_refuses_existing(db, capsys):
    assert main(["init", "--db", db]) == 0
    assert main(["init", "--db", db]) == 2
    assert "exists" in capsys.readouterr().err


def test_init_force_needs_confirmation(db, monkeypatch, capsys):
    main(["init", "--db", db])
    monkeypatch.setattr("sys.stdin", type("S", (), {"isatty": lambda s: False})())
    assert main(["init", "--db", db, "--force"]) == 2
    assert main(["init", "--db", db, "--force", "--yes"]) == 0
    monkeypatch.setattr("sys.stdin", type("S", (), {"isatty": lambda s: True})())
    monkeypatch.setattr("builtins.input", lambda *_: "n")
    assert main(["init", "--db", db, "--force"]) == 1
    monkeypatch.setattr("builtins.input", lambda *_: "y")
    assert main(["init", "--db", db, "--force"]) == 0


def test_date_order_flag_resolves_ambiguous_zip(db, make_zip, capsys):
    z = make_zip({"_chat.txt": "01/02/2023, 10:00 - Anna: x\n"})
    main(["init", "--db", db])
    assert main(["add", str(z), "--me", "Dora", "--db", db]) == 1
    assert main(["add", str(z), "--me", "Dora", "--date-order", "mdy", "--db", db]) == 0
    conn = sqlite3.connect(db)
    assert conn.execute("SELECT sent_at FROM message").fetchone()[0].startswith("2023-01-02")


@pytest.mark.parametrize("template", ["nope", "{name}"])
def test_extra_attached_invalid_template(db, make_zip, capsys, template):
    z = make_zip({"_chat.txt": CHAT})
    main(["init", "--db", db])
    assert main(["add", str(z), "--me", "Dora", "--extra-attached", template, "--db", db]) == 2
