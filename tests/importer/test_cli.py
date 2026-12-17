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


# --- serve -------------------------------------------------------------------


@pytest.fixture
def served(db, monkeypatch):
    """An initialised DB; run_server and create_app are recorded instead of serving."""
    import wab_import.main as m

    assert main(["init", "--db", db]) == 0
    calls = {}
    monkeypatch.setattr(m, "run_server", lambda app, host, port: calls.update(host=host, port=port))
    real = m.create_app

    def spy(path):
        calls["db"] = path
        return real(path)

    monkeypatch.setattr(m, "create_app", spy)
    return calls


def test_serve_missing_db_exits_2(db, capsys):
    assert main(["serve", "--db", db]) == 2
    assert "init" in capsys.readouterr().err


def test_serve_invalid_db_exits_2(tmp_path, capsys):
    bad = tmp_path / "bad.db"
    bad.write_text("not sqlite")
    assert main(["serve", "--db", str(bad)]) == 2
    err = capsys.readouterr().err
    assert "Traceback" not in err and "init" in err and err.count("\n") == 1
    assert main(["serve", "--db", str(tmp_path)]) == 2
    assert "Traceback" not in capsys.readouterr().err


def test_serve_loopback_no_warning(db, served, capsys):
    assert main(["serve", "--db", db]) == 0
    cap = capsys.readouterr()
    assert "WARNING" not in cap.err
    assert "http://127.0.0.1:8080" in cap.out
    assert served["host"] == "127.0.0.1" and served["port"] == 8080
    assert str(served["db"]) == db


@pytest.mark.parametrize("host", ["localhost", "::1"])
def test_serve_other_loopbacks_no_warning(db, served, capsys, host):
    assert main(["serve", "--db", db, "--host", host, "--port", "9000"]) == 0
    cap = capsys.readouterr()
    assert "WARNING" not in cap.err
    assert (f"http://[{host}]:9000" if ":" in host else f"http://{host}:9000") in cap.out


def test_serve_nonloopback_warns(db, served, capsys):
    assert main(["serve", "--db", db, "--host", "0.0.0.0", "--port", "9001"]) == 0
    cap = capsys.readouterr()
    assert (
        "WARNING: serving on 0.0.0.0 without authentication; anyone on this network "
        "can read your chats" in cap.err
    )
    assert "http://<this-pc-ip>:9001" in cap.out
    assert served["host"] == "0.0.0.0"


def test_serve_specific_host_url(db, served, capsys):
    assert main(["serve", "--db", db, "--host", "192.168.1.5"]) == 0
    cap = capsys.readouterr()
    assert "WARNING: serving on 192.168.1.5" in cap.err
    assert "http://192.168.1.5:8080" in cap.out


def test_serve_archive_root(tmp_path, served, capsys):
    root = tmp_path / "root"
    assert main(["init", "--archive-root", str(root)]) == 0
    assert main(["serve", "--archive-root", str(root)]) == 0
    assert served["db"] == root / "chats.db"


@pytest.mark.parametrize("port", ["0", "65536", "-1", "abc"])
def test_serve_rejects_bad_port(db, port, capsys):
    with pytest.raises(SystemExit) as exc:
        main(["serve", "--db", db, "--port", port])
    assert exc.value.code == 2


def test_serve_keyboard_interrupt_is_quiet(db, served, monkeypatch, capsys):
    import wab_import.main as m

    def boom(app, host, port):
        raise KeyboardInterrupt

    monkeypatch.setattr(m, "run_server", boom)
    assert main(["serve", "--db", db]) == 0
    assert "Traceback" not in capsys.readouterr().err


def test_serve_port_in_use_exits_1(db, served, monkeypatch, capsys):
    import wab_import.main as m

    def boom(app, host, port):
        raise OSError(98, "Address already in use")

    monkeypatch.setattr(m, "run_server", boom)
    assert main(["serve", "--db", db]) == 1
    err = capsys.readouterr().err
    assert "8080" in err and "Traceback" not in err


def test_run_server_disables_debug_and_reloader():
    import wab_import.main as m

    seen = {}

    class App:
        def run(self, **kw):
            seen.update(kw)

    m.run_server(App(), "127.0.0.1", 8080)
    assert seen == {"host": "127.0.0.1", "port": 8080, "threaded": True}


def test_package_data_declares_web_assets():
    import tomllib
    from pathlib import Path

    data = tomllib.loads(Path(__file__).parents[2].joinpath("pyproject.toml").read_text())
    entry = data["tool"]["setuptools"]["package-data"]["wab_import.web"]
    assert "static/*" in entry
    assert "templates/*.html" in entry or "templates/*" in entry
