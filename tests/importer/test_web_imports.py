import io
import threading

import pytest
from shared.chat_store import init_db
from wab_import.web.imports import ImportBusy, ImportInputError, ImportManager

pytestmark = pytest.mark.importer

CHAT = (
    "14/05/2023, 10:00 - Anna: hello\n"
    "14/05/2023, 10:01 - Bob: hi there\n"
    "14/05/2023, 10:02 - Anna: how are you\n"
)


@pytest.fixture
def db(tmp_path):
    path = tmp_path / "data" / "chats.db"
    path.parent.mkdir()
    init_db(path).close()
    return path


@pytest.fixture
def mgr(db):
    return ImportManager(db, 1024 * 1024)


@pytest.fixture
def zip_bytes(make_zip):
    def build(chat=CHAT, name="WhatsApp Chat with Bob.zip"):
        return make_zip({"_chat.txt": chat}, name).read_bytes()

    return build


def tmp_files(db):
    return list((db.parent / ".import-tmp").iterdir())


def test_start_imports_zip_and_reports_counts(mgr, db, zip_bytes):
    mgr.start([("a.zip", io.BytesIO(zip_bytes()))], ["Anna"], None)
    mgr.wait(10)
    job = mgr.job()
    assert job["state"] == "done"
    assert len(job["results"]) == 1
    r = job["results"][0]
    assert r["name"] == "a.zip" and r["ok"] and r["added"] == 3 and r["error"] is None
    assert tmp_files(db) == []


def test_second_upload_of_same_zip_adds_zero(mgr, zip_bytes):
    for _ in range(2):
        mgr.start([("a.zip", io.BytesIO(zip_bytes()))], ["Anna"], None)
        mgr.wait(10)
    r = mgr.job()["results"][0]
    assert r["ok"] and r["added"] == 0 and r["skipped"] == 3


def test_failing_zip_does_not_stop_next(mgr, db, zip_bytes):
    mgr.start(
        [("bad.zip", io.BytesIO(b"not a zip at all")), ("good.zip", io.BytesIO(zip_bytes()))],
        ["Anna"],
        None,
    )
    mgr.wait(10)
    results = mgr.job()["results"]
    assert [r["ok"] for r in results] == [False, True]
    assert results[0]["error"]
    assert tmp_files(db) == []


def test_busy_raises(mgr, zip_bytes, monkeypatch):
    gate = threading.Event()
    from wab_import.web import imports

    real = imports.import_zip

    def slow(*a, **kw):
        gate.wait(10)
        return real(*a, **kw)

    monkeypatch.setattr(imports, "import_zip", slow)
    mgr.start([("a.zip", io.BytesIO(zip_bytes()))], ["Anna"], None)
    assert mgr.job()["state"] == "running"
    with pytest.raises(ImportBusy):
        mgr.start([("b.zip", io.BytesIO(zip_bytes()))], ["Anna"], None)
    gate.set()
    mgr.wait(10)
    assert mgr.job()["state"] == "done"


@pytest.mark.parametrize(
    "files",
    [
        [],
        [("a.txt", io.BytesIO(b"x"))],
        [("ok.zip", io.BytesIO(b"PK")), ("e.zip", io.BytesIO(b""))],
        [("big.zip", io.BytesIO(b"x" * (1024 * 1024 + 1)))],
    ],
    ids=["none", "not-zip-name", "empty", "oversize"],
)
def test_rejects_non_zip_name_empty_and_oversize(mgr, db, files):
    with pytest.raises(ImportInputError):
        mgr.start(files, ["Anna"], None)
    assert tmp_files(db) == []
    assert mgr.job()["state"] == "idle"


def test_requires_identity(mgr, db, zip_bytes):
    with pytest.raises(ImportInputError):
        mgr.start([("a.zip", io.BytesIO(zip_bytes()))], [], None)
    assert tmp_files(db) == []


def test_stored_identity_is_enough(mgr, db, zip_bytes):
    mgr.start([("a.zip", io.BytesIO(zip_bytes()))], ["Anna"], None)
    mgr.wait(10)
    assert mgr.identities() == ["Anna"]
    mgr.start([("a.zip", io.BytesIO(zip_bytes()))], [], None)
    mgr.wait(10)
    assert mgr.job()["results"][0]["ok"]


def test_display_name_is_basename_only(mgr, zip_bytes):
    mgr.start([("../../x\x00\n.zip", io.BytesIO(zip_bytes()))], ["Anna"], None)
    mgr.wait(10)
    assert mgr.job()["results"][0]["name"] == "x.zip"
    long = "n" * 300 + ".zip"
    mgr.start([(long, io.BytesIO(zip_bytes()))], ["Anna"], None)
    mgr.wait(10)
    assert len(mgr.job()["results"][0]["name"]) == 120


def test_error_text_has_no_temp_path(mgr, db, monkeypatch):
    from wab_import.importer import ZipResult
    from wab_import.web import imports

    def fake(conn, acc, path, media, **kw):
        return ZipResult(path, False, error=f"cannot open {path}")

    monkeypatch.setattr(imports, "import_zip", fake)
    mgr.start([("a.zip", io.BytesIO(b"PK"))], ["Anna"], None)
    mgr.wait(10)
    err = mgr.job()["results"][0]["error"]
    assert str(db.parent) not in err and ".import-tmp" not in err


def test_stale_temp_files_removed_at_init(db):
    tmp = db.parent / ".import-tmp"
    tmp.mkdir()
    (tmp / "old.zip").write_bytes(b"x")
    (tmp / "abc").mkdir()
    (tmp / "abc" / "x.zip").write_bytes(b"x")
    ImportManager(db, 1024)
    assert list(tmp.iterdir()) == []


def test_bad_date_order_rejected(mgr, db, zip_bytes):
    with pytest.raises(ImportInputError):
        mgr.start([("a.zip", io.BytesIO(zip_bytes()))], ["Anna"], "xyz")
    assert tmp_files(db) == []


def _wait_for_state(mgr, state, timeout=10):
    import time

    end = time.time() + timeout
    while time.time() < end:
        if mgr.job()["state"] == state:
            return
        time.sleep(0.01)
    raise AssertionError(f"state never became {state}: {mgr.job()}")


def test_unmatched_identity_asks_then_adds_identity(mgr, db, zip_bytes):
    mgr.start([("a.zip", io.BytesIO(zip_bytes()))], ["Nobody"], None)
    _wait_for_state(mgr, "needs_input")
    assert mgr.job()["pending"] == {"name": "a.zip", "senders": ["Anna", "Bob"]}
    mgr.answer("me", "Bob")
    mgr.wait(10)
    job = mgr.job()
    assert job["state"] == "done" and job["pending"] is None
    assert job["results"][0]["ok"] and job["results"][0]["added"] == 3
    assert "Bob" in mgr.identities()
    assert tmp_files(db) == []


def test_unmatched_identity_none_and_skip(mgr, db, zip_bytes):
    mgr.start([("a.zip", io.BytesIO(zip_bytes()))], ["Nobody"], None)
    _wait_for_state(mgr, "needs_input")
    mgr.answer("none")
    mgr.wait(10)
    assert mgr.job()["results"][0]["ok"] and "Bob" not in mgr.identities()

    mgr.start([("b.zip", io.BytesIO(zip_bytes(name="WhatsApp Chat with Cy.zip")))], [], None)
    _wait_for_state(mgr, "needs_input")
    mgr.answer("skip")
    mgr.wait(10)
    r = mgr.job()["results"][0]
    assert not r["ok"] and "skipped" in r["error"]


def test_answer_validation(mgr, zip_bytes):
    with pytest.raises(ImportInputError):
        mgr.answer("skip")
    mgr.start([("a.zip", io.BytesIO(zip_bytes()))], ["Nobody"], None)
    _wait_for_state(mgr, "needs_input")
    with pytest.raises(ImportInputError):
        mgr.answer("me", "Mallory")
    with pytest.raises(ImportBusy):
        mgr.start([("c.zip", io.BytesIO(zip_bytes()))], ["Anna"], None)
    mgr.answer("skip")
    mgr.wait(10)
