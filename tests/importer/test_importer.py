import pytest
from shared.chat_store import init_db
from wab_import.identity import add_identities, ensure_account
from wab_import.importer import conversation_title, import_zip, import_zips

pytestmark = pytest.mark.importer


@pytest.fixture
def env(tmp_path):
    conn = init_db(tmp_path / "chats.db")
    acc = ensure_account(conn)
    add_identities(conn, acc, ["Dora", "+39 333 1111111"])
    return conn, acc, tmp_path / "media"


def q(conn, sql, *a):
    return conn.execute(sql, a).fetchall()


def line(t, who, text, d="13/05/2023"):
    return f"{d}, {t} - {who}: {text}\n"


BASIC = (
    "13/05/2023, 10:00 - Messages are end-to-end encrypted.\n"
    + line("10:00", "Anna", "hi")
    + line("10:01", "Dora", "hello\nsecond line")
    + line("10:02", "Anna", "IMG-1.jpg (file attached)")
    + line("10:03", "Anna", "bye")
)


def test_import_basic(env, make_zip):
    conn, acc, media = env
    z = make_zip({"_chat.txt": BASIC, "IMG-1.jpg": b"abc"}, "WhatsApp Chat with Anna.zip")
    r = import_zip(conn, acc, z, media)
    assert (r.ok, r.messages_added, r.messages_skipped, r.attachments_copied) == (True, 5, 0, 1)
    assert q(conn, "SELECT title, is_group FROM conversation")[0][:] == ("Anna", 0)
    kinds = [r[0] for r in q(conn, "SELECT kind FROM message ORDER BY id")]
    assert kinds == ["system", "text", "text", "attachment", "text"]
    assert len(q(conn, "SELECT 1 FROM contact")) == 2
    assert q(conn, "SELECT status FROM attachment")[0][0] == "ok"
    assert len(q(conn, "SELECT 1 FROM import_run")) == 1


def test_me_identities_map_to_one_self_contact(env, make_zip):
    conn, acc, media = env
    chat = line("10:00", "+39 333 1111111", "a") + line("10:01", "Dora", "b")
    chat += line("10:02", "Anna", "c")
    import_zip(conn, acc, make_zip({"_chat.txt": chat}), media)
    ids = {r[0] for r in q(conn, "SELECT sender_contact_id FROM message ORDER BY id")}
    assert len(ids) == 2
    assert len(q(conn, "SELECT 1 FROM contact")) == 2


def test_reimport_same_zip_adds_nothing(env, make_zip):
    conn, acc, media = env
    z = make_zip({"_chat.txt": BASIC, "IMG-1.jpg": b"abc"})
    import_zip(conn, acc, z, media)
    r = import_zip(conn, acc, z, media)
    assert (r.ok, r.messages_added, r.messages_skipped) == (True, 0, 5)
    assert len(q(conn, "SELECT 1 FROM message")) == 5
    assert len(q(conn, "SELECT 1 FROM attachment")) == 1


def test_overlapping_export_adds_only_new(env, make_zip):
    conn, acc, media = env
    a = line("10:00", "Anna", "one") + line("10:01", "Bob", "two")
    b = a + line("10:02", "Anna", "three") + line("10:03", "Bob", "four")
    import_zip(conn, acc, make_zip({"_chat.txt": a}, "WhatsApp Chat with X.zip"), media)
    r = import_zip(conn, acc, make_zip({"_chat.txt": b}, "WhatsApp Chat with X (2).zip"), media)
    assert r.messages_added == 2


def test_minute_vs_second_precision_dedupes(env, make_zip):
    conn, acc, media = env
    a = "13/05/2023, 10:00 - Anna: one\n13/05/2023, 10:01 - Bob: two\n"
    b = "13/05/2023, 10:00:23 - Anna: one\n13/05/2023, 10:01:05 - Bob: two\n"
    import_zip(conn, acc, make_zip({"_chat.txt": a}, "WhatsApp Chat with X.zip"), media)
    r = import_zip(conn, acc, make_zip({"_chat.txt": b}, "WhatsApp Chat with X (2).zip"), media)
    assert r.messages_added == 0
    assert len(q(conn, "SELECT 1 FROM message")) == 2


def test_same_minute_identical_messages_both_kept(env, make_zip):
    conn, acc, media = env
    a = line("10:00", "Anna", "ok") + line("10:00", "Anna", "ok")
    r = import_zip(conn, acc, make_zip({"_chat.txt": a}, "WhatsApp Chat with X.zip"), media)
    assert r.messages_added == 2
    b = a + line("10:05", "Bob", "later")
    r = import_zip(conn, acc, make_zip({"_chat.txt": b}, "WhatsApp Chat with X (2).zip"), media)
    assert r.messages_added == 1
    assert len(q(conn, "SELECT 1 FROM message WHERE text = 'ok'")) == 2


def test_omitted_upgraded_by_later_export(env, make_zip):
    conn, acc, media = env
    a = line("10:00", "Anna", "<Media omitted>")
    b = line("10:00", "Anna", "IMG-1.jpg (file attached)")
    import_zip(conn, acc, make_zip({"_chat.txt": a}, "WhatsApp Chat with X.zip"), media)
    assert q(conn, "SELECT status FROM attachment")[0][0] == "omitted"
    r = import_zip(
        conn,
        acc,
        make_zip({"_chat.txt": b, "IMG-1.jpg": b"xyz"}, "WhatsApp Chat with X (2).zip"),
        media,
    )
    assert r.messages_added == 0 and r.attachments_copied == 1
    rows = q(conn, "SELECT status, rel_path, size, sha256 FROM attachment")
    assert len(rows) == 1 and rows[0][0] == "ok" and rows[0][2] == 3 and rows[0][3]
    assert (media / rows[0][1]).read_bytes() == b"xyz"


def test_missing_media_recorded(env, make_zip):
    conn, acc, media = env
    z = make_zip({"_chat.txt": line("10:00", "Anna", "IMG-9.jpg (file attached)")})
    assert import_zip(conn, acc, z, media).ok
    assert q(conn, "SELECT status, rel_path FROM attachment")[0][:] == ("missing", None)


def test_unsafe_attachment_name_is_missing(env, make_zip):
    conn, acc, media = env
    z = make_zip({"_chat.txt": line("10:00", "Anna", "../../evil.jpg (file attached)")})
    assert import_zip(conn, acc, z, media).ok
    assert q(conn, "SELECT status FROM attachment")[0][0] == "missing"


def test_media_name_collision_across_chats(env, make_zip):
    conn, acc, media = env
    c = line("10:00", "Anna", "IMG-0001.jpg (file attached)")
    z1 = make_zip({"_chat.txt": c, "IMG-0001.jpg": b"one"}, "WhatsApp Chat with A.zip")
    z2 = make_zip({"_chat.txt": c, "IMG-0001.jpg": b"two"}, "WhatsApp Chat with B.zip")
    assert import_zip(conn, acc, z1, media).ok and import_zip(conn, acc, z2, media).ok
    paths = [r[0] for r in q(conn, "SELECT rel_path FROM attachment")]
    assert len(set(paths)) == 2
    assert sorted((media / p).read_bytes() for p in paths) == [b"one", b"two"]


def test_same_name_different_content_in_one_chat_and_identical_reused(env, make_zip):
    conn, acc, media = env
    c1 = line("10:00", "Anna", "IMG-1.jpg (file attached)")
    c2 = line("10:05", "Anna", "IMG-1.jpg (file attached)")
    import_zip(
        conn,
        acc,
        make_zip({"_chat.txt": c1, "IMG-1.jpg": b"one"}, "WhatsApp Chat with X.zip"),
        media,
    )
    import_zip(
        conn,
        acc,
        make_zip({"_chat.txt": c2, "IMG-1.jpg": b"two"}, "WhatsApp Chat with X.zip"),
        media,
    )
    # identical content, different message: reuse the file
    c3 = line("10:09", "Anna", "IMG-1.jpg (file attached)")
    import_zip(
        conn,
        acc,
        make_zip({"_chat.txt": c3, "IMG-1.jpg": b"two"}, "WhatsApp Chat with X.zip"),
        media,
    )
    files = list((media / "1").iterdir())
    assert len(files) == 2
    assert any(f.name.startswith("IMG-1-") for f in files)


def test_group_detection(env, make_zip):
    conn, acc, media = env
    chat = line("10:00", "A", "x") + line("10:01", "B", "y") + line("10:02", "C", "z")
    import_zip(conn, acc, make_zip({"_chat.txt": chat}, "WhatsApp Chat with Team.zip"), media)
    pair = line("10:00", "A", "x") + line("10:01", "Dora", "y")
    import_zip(conn, acc, make_zip({"_chat.txt": pair}, "WhatsApp Chat with P.zip"), media)
    rows = dict(q(conn, "SELECT title, is_group FROM conversation"))
    assert rows == {"Team": 1, "P": 0}


def test_ambiguous_zip_fails_others_import(env, make_zip):
    conn, acc, media = env
    bad = make_zip({"_chat.txt": "01/02/2023, 10:00 - A: x\n"}, "WhatsApp Chat with Bad.zip")
    good = make_zip({"_chat.txt": line("10:00", "A", "x")}, "WhatsApp Chat with Good.zip")
    res = import_zips(conn, acc, [bad, good], media)
    assert [r.ok for r in res] == [False, True]
    assert res[0].error
    assert [r[0] for r in q(conn, "SELECT title FROM conversation")] == ["Good"]
    assert len(q(conn, "SELECT 1 FROM message")) == 1
    assert len(q(conn, "SELECT 1 FROM import_run")) == 2


def test_empty_chat_refused(env, make_zip):
    conn, acc, media = env
    r = import_zip(conn, acc, make_zip({"_chat.txt": "just some random text\n"}), media)
    assert not r.ok and "no" in r.error.lower() and "header" in r.error.lower()
    assert q(conn, "SELECT 1 FROM conversation") == []


def test_bad_zip_and_missing_chat_fail(env, make_zip, tmp_path):
    conn, acc, media = env
    junk = tmp_path / "junk.zip"
    junk.write_bytes(b"not a zip")
    assert not import_zip(conn, acc, junk, media).ok
    assert not import_zip(conn, acc, make_zip({"a.bin": b"x"}, "n.zip"), media).ok


@pytest.mark.parametrize(
    "name, title",
    [
        ("WhatsApp Chat with Anna.zip", "Anna"),
        ("WhatsApp Chat - Anna Rossi.zip", "Anna Rossi"),
        ("WhatsApp Chat con Anna.zip", "Anna"),
        ("WhatsApp-Chat mit Anna.zip", "Anna"),
        ("WhatsApp Chat with Anna (2).zip", "Anna"),
        ("whatever.zip", "whatever"),
    ],
)
def test_title_prefix_variants(name, title):
    from pathlib import Path

    assert conversation_title(Path("/x") / name) == title
