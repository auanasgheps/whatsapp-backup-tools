from pathlib import Path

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
    assert q(conn, "SELECT is_group FROM conversation")[0][0] == 0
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
    assert q(conn, "SELECT is_group FROM conversation")[0][0] == 0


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
        ("WhatsApp Chat with Anna (12).zip", "Anna"),
        ("whatsapp chat WITH Anna.zip", "Anna"),
        ("WhatsApp-Chat with Anna.zip", "Anna"),
        ("WhatsApp Chat mit Anna.zip", "Anna"),
        ("WhatsApp Chat con Ana.zip", "Ana"),
        ("WhatsApp Chat avec Anne.zip", "Anne"),
        ("WhatsApp-chat met Anna.zip", "Anna"),
        ("WhatsApp Chat com Ana (3).zip", "Ana"),
        ("WhatsApp-Chat - Anna.zip", "Anna"),
        ("whatever.zip", "whatever"),
    ],
)
def test_title_prefix_variants(name, title):
    from pathlib import Path

    assert conversation_title(Path("/x") / name) == title


def _corrupt(path):
    import zipfile

    with zipfile.ZipFile(path) as zf:
        off = zf.infolist()[0].header_offset
    raw = bytearray(path.read_bytes())
    name_len = int.from_bytes(raw[off + 26 : off + 28], "little")
    extra_len = int.from_bytes(raw[off + 28 : off + 30], "little")
    start = off + 30 + name_len + extra_len
    for i in range(start, start + 8):
        raw[i] ^= 0xFF
    path.write_bytes(bytes(raw))


def test_corrupt_deflate_member_skipped_others_import(env, make_zip, tmp_path):
    import zipfile

    conn, acc, media = env
    chat = "".join(line(f"10:{i:02d}", "Anna", f"message number {i} " * 5) for i in range(30))
    g1 = make_zip({"_chat.txt": line("10:00", "A", "x")}, "WhatsApp Chat with G1.zip")
    bad = tmp_path / "WhatsApp Chat with Bad.zip"
    with zipfile.ZipFile(bad, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("_chat.txt", chat)
    _corrupt(bad)
    g2 = make_zip({"_chat.txt": line("10:00", "A", "y")}, "WhatsApp Chat with G2.zip")
    res = import_zips(conn, acc, [g1, bad, g2], media)
    assert [r.ok for r in res] == [True, False, True]
    assert res[1].error
    assert sorted(r[0] for r in q(conn, "SELECT title FROM conversation")) == ["G1", "G2"]
    assert len(q(conn, "SELECT 1 FROM import_run")) == 3


def test_encrypted_member_fails_cleanly(env, tmp_path):
    import zipfile

    conn, acc, media = env
    z = tmp_path / "enc.zip"
    with zipfile.ZipFile(z, "w") as zf:
        zf.writestr("_chat.txt", line("10:00", "A", "x"))
    raw = bytearray(z.read_bytes())
    for sig, off in ((b"PK\x03\x04", 6), (b"PK\x01\x02", 8)):
        raw[raw.index(sig) + off] |= 1  # set the "encrypted" flag
    z.write_bytes(bytes(raw))
    r = import_zip(conn, acc, z, media)
    assert not r.ok and r.error
    assert q(conn, "SELECT 1 FROM message") == []


def test_extra_attached_template_end_to_end(env, make_zip):
    conn, acc, media = env
    z = make_zip({"_chat.txt": line("10:00", "Anna", "<adjunto: IMG-5.jpg>"), "IMG-5.jpg": b"q"})
    r = import_zip(conn, acc, z, media, extra_attached=["<adjunto: {name}>"])
    assert r.ok and r.attachments_copied == 1
    assert q(conn, "SELECT status FROM attachment")[0][0] == "ok"


def test_import_zips_forwards_extra_attached(env, make_zip):
    conn, acc, media = env
    z = make_zip({"_chat.txt": line("10:00", "Anna", "<adjunto: IMG-5.jpg>"), "IMG-5.jpg": b"q"})
    (r,) = import_zips(conn, acc, [z], media, extra_attached=["<adjunto: {name}>"])
    assert r.ok and r.attachments_copied == 1


def test_import_run_status_error_and_absolute_path(env, make_zip, tmp_path, monkeypatch):
    conn, acc, media = env
    good = make_zip({"_chat.txt": line("10:00", "A", "x")}, "WhatsApp Chat with Good.zip")
    bad = make_zip({"_chat.txt": "01/02/2023, 10:00 - A: x\n"}, "WhatsApp Chat with Bad.zip")
    monkeypatch.chdir(tmp_path)
    import_zips(conn, acc, [Path(good.name), Path(bad.name)], media)
    rows = q(conn, "SELECT zips, status, error, messages_added FROM import_run ORDER BY id")
    assert [(r["status"], r["messages_added"]) for r in rows] == [("ok", 1), ("failed", 0)]
    assert rows[0]["error"] is None
    assert rows[1]["error"] and "date-order" in rows[1]["error"]
    assert rows[0]["zips"] == str(good.resolve()) and Path(rows[1]["zips"]).is_absolute()


def test_my_changed_sender_string_does_not_duplicate(env, make_zip):
    conn, acc, media = env
    add_identities(conn, acc, ["+39 333 123 4567"])
    a = line("10:00", "Anna", "hi") + line("10:01", "Dora", "ciao") + line("10:01", "Dora", "ok")
    b = (
        line("10:00", "Anna", "hi")
        + line("10:01", "+39 333 123 4567", "ciao")
        + line("10:01", "+39 333 123 4567", "ok")
        + line("10:02", "Anna", "new")
    )
    import_zip(conn, acc, make_zip({"_chat.txt": a}, "WhatsApp Chat with Anna.zip"), media)
    r = import_zip(conn, acc, make_zip({"_chat.txt": b}, "WhatsApp Chat with Anna (2).zip"), media)
    assert (r.messages_added, r.messages_skipped) == (1, 3)
    assert len(q(conn, "SELECT 1 FROM message")) == 4


def test_literal_me_sender_is_not_self(env, make_zip):
    conn, acc, media = env
    chat = line("10:00", "<me>", "i am not you") + line("10:01", "Dora", "hello")
    import_zip(conn, acc, make_zip({"_chat.txt": chat}), media)
    self_id = q(conn, "SELECT self_contact_id FROM account WHERE id = ?", acc)[0][0]
    assert self_id is not None
    senders = [r[0] for r in q(conn, "SELECT sender_contact_id FROM message ORDER BY id")]
    assert senders[1] == self_id and senders[0] != self_id
    assert q(conn, "SELECT raw_sender FROM contact WHERE id = ?", senders[0])[0][0] == "<me>"


def test_windows_illegal_attachment_name_stored_sanitised(env, make_zip):
    conn, acc, media = env
    name = 'IMG:1?*"<x>|.jpg'
    z = make_zip({"_chat.txt": line("10:00", "Anna", f"{name} (file attached)"), name: b"img"})
    r = import_zip(conn, acc, z, media)
    assert r.ok and r.attachments_copied == 1
    rel = q(conn, "SELECT rel_path FROM attachment")[0][0]
    assert rel == "1/IMG_1____x__.jpg"
    assert (media / rel).read_bytes() == b"img"


def test_caption_kept_on_attachment_message(env, make_zip):
    conn, acc, media = env
    z = make_zip(
        {"_chat.txt": line("10:00", "Anna", "IMG-1.jpg (file attached)\nlook"), "IMG-1.jpg": b"a"}
    )
    import_zip(conn, acc, z, media)
    assert q(conn, "SELECT kind, text FROM message")[0][:] == ("attachment", "look")
    assert q(conn, "SELECT status FROM attachment")[0][0] == "ok"


def _ios(t, who, text):
    return f"[13/05/2023, {t}] {who}: {text}\n"


def test_ios_group_name_system_line_creates_no_contact(env, make_zip):
    conn, acc, media = env
    chat = _ios("10:00:01", "Family", '\u200eAnna created group "Family"') + _ios(
        "10:01:00", "Anna", "hi"
    )
    z = make_zip({"_chat.txt": chat}, "WhatsApp Chat - Family.zip")
    import_zip(conn, acc, z, media)
    kind, contact = q(conn, "SELECT kind, sender_contact_id FROM message ORDER BY id")[0]
    assert (kind, contact) == ("system", None)
    assert q(conn, "SELECT 1 FROM contact WHERE display_name = 'Family'") == []


def test_ios_system_line_with_real_author_keeps_contact(env, make_zip):
    conn, acc, media = env
    chat = _ios("10:00:01", "Anna", "\u200eAnna changed the subject") + _ios("10:01:00", "Bob", "x")
    import_zip(conn, acc, make_zip({"_chat.txt": chat}, "WhatsApp Chat - Family.zip"), media)
    kind, name = q(
        conn,
        "SELECT m.kind, c.display_name FROM message m JOIN contact c"
        " ON c.id = m.sender_contact_id ORDER BY m.id",
    )[0]
    assert (kind, name) == ("system", "Anna")


def test_system_lines_do_not_make_a_chat_a_group(env, make_zip):
    conn, acc, media = env
    chat = (
        _ios("10:00:00", "Anna", "\u200eAnna added Bob")
        + _ios("10:00:01", "Bob", "\u200eBob joined")
        + _ios("10:00:02", "Cy", "\u200eCy joined")
        + _ios("10:01:00", "Anna", "hi")
        + _ios("10:02:00", "Dora", "yo")
    )
    import_zip(conn, acc, make_zip({"_chat.txt": chat}, "WhatsApp Chat - Pair.zip"), media)
    assert q(conn, "SELECT is_group FROM conversation")[0][0] == 0


def test_reimport_with_ios_system_lines_adds_nothing(env, make_zip):
    conn, acc, media = env
    chat = (
        _ios("10:00:01", "Family", '\u200eAnna created group "Family"')
        + _ios("10:00:02", "Anna", "\u200eAnna changed the subject")
        + _ios("10:01:00", "Anna", "hi")
    )
    z = make_zip({"_chat.txt": chat}, "WhatsApp Chat - Family.zip")
    assert import_zip(conn, acc, z, media).messages_added == 3
    r = import_zip(conn, acc, z, media)
    assert (r.messages_added, r.messages_skipped) == (0, 3)


def test_readd_zip_after_me_add_adds_nothing(env, make_zip):
    conn, acc, media = env
    b = (
        line("10:00", "Anna", "hi")
        + line("10:01", "+39 333 123 4567", "ciao")
        + line("10:01", "+39 333 123 4567", "ciao")
    )
    z = make_zip({"_chat.txt": b}, "WhatsApp Chat with Anna.zip")
    assert import_zip(conn, acc, z, media).messages_added == 3
    add_identities(conn, acc, ["+39 333 123 4567"])
    r = import_zip(conn, acc, z, media)
    assert (r.messages_added, r.messages_skipped) == (0, 3)
    assert len(q(conn, "SELECT 1 FROM message")) == 3


def test_readd_after_me_add_still_upgrades_omitted(env, make_zip):
    conn, acc, media = env
    a = line("10:00", "+39 333 123 4567", "<Media omitted>")
    b = line("10:00", "+39 333 123 4567", "IMG-1.jpg (file attached)")
    import_zip(conn, acc, make_zip({"_chat.txt": a}, "WhatsApp Chat with X.zip"), media)
    add_identities(conn, acc, ["+39 333 123 4567"])
    r = import_zip(
        conn,
        acc,
        make_zip({"_chat.txt": b, "IMG-1.jpg": b"xyz"}, "WhatsApp Chat with X (2).zip"),
        media,
    )
    assert r.messages_added == 0 and r.attachments_copied == 1
    assert [r[0] for r in q(conn, "SELECT status FROM attachment")] == ["ok"]


def test_me_name_change_between_overlapping_exports_no_duplicates(env, make_zip):
    conn, acc, media = env
    a = line("10:00", "Dora", "hi") + line("10:01", "Anna", "yo")
    b = line("10:00", "+39 333 1111111", "hi") + line("10:01", "Anna", "yo")
    import_zip(conn, acc, make_zip({"_chat.txt": a}, "WhatsApp Chat with Anna.zip"), media)
    r = import_zip(conn, acc, make_zip({"_chat.txt": b}, "WhatsApp Chat with Anna (2).zip"), media)
    assert r.messages_added == 0
    assert len(q(conn, "SELECT 1 FROM message")) == 2


def test_identical_same_minute_messages_survive_both_variants(env, make_zip):
    conn, acc, media = env
    a = line("10:00", "+39 333 123 4567", "ok") + line("10:00", "+39 333 123 4567", "ok")
    z = make_zip({"_chat.txt": a}, "WhatsApp Chat with Anna.zip")
    assert import_zip(conn, acc, z, media).messages_added == 2
    add_identities(conn, acc, ["+39 333 123 4567"])
    b = a + line("10:00", "+39 333 123 4567", "ok")
    r = import_zip(conn, acc, make_zip({"_chat.txt": b}, "WhatsApp Chat with Anna (2).zip"), media)
    assert r.messages_added == 1
    assert len(q(conn, "SELECT 1 FROM message WHERE text = 'ok'")) == 3


@pytest.mark.parametrize("plus_first", [True, False])
def test_readd_mixed_identities_same_minute_adds_nothing(env, make_zip, plus_first):
    conn, acc, media = env
    p = line("10:00", "+39 333 123 4567", "ok")
    j = line("10:00", "Dora", "ok")
    body = p + j if plus_first else j + p
    z = make_zip({"_chat.txt": body}, "WhatsApp Chat with Anna.zip")
    assert import_zip(conn, acc, z, media).messages_added == 2
    add_identities(conn, acc, ["+39 333 123 4567"])
    r = import_zip(conn, acc, z, media)
    assert r.messages_added == 0
    assert len(q(conn, "SELECT 1 FROM message")) == 2


@pytest.mark.parametrize("plus_first", [True, False])
def test_readd_mixed_identities_with_new_message_adds_one(env, make_zip, plus_first):
    conn, acc, media = env
    p = line("10:00", "+39 333 123 4567", "ok")
    j = line("10:00", "Dora", "ok")
    body = p + j if plus_first else j + p
    import_zip(conn, acc, make_zip({"_chat.txt": body}, "WhatsApp Chat with Anna.zip"), media)
    add_identities(conn, acc, ["+39 333 123 4567"])
    b = body + line("10:01", "Anna", "new")
    r = import_zip(conn, acc, make_zip({"_chat.txt": b}, "WhatsApp Chat with Anna (2).zip"), media)
    assert r.messages_added == 1
    assert len(q(conn, "SELECT 1 FROM message")) == 3


def test_require_identity_reports_senders_and_writes_nothing(env, make_zip):
    conn, acc, media = env
    z = make_zip({"_chat.txt": line("10:00", "Anna", "hi") + line("10:01", "Bob", "yo")})
    r = import_zip(conn, acc, z, media, require_identity=True)
    assert not r.ok and r.needs_identity == ("Anna", "Bob")
    assert q(conn, "SELECT COUNT(*) FROM message")[0][0] == 0
    assert q(conn, "SELECT COUNT(*) FROM conversation")[0][0] == 0
    assert q(conn, "SELECT COUNT(*) FROM import_run")[0][0] == 0
    ok = import_zip(conn, acc, z, media, require_identity=False)
    assert ok.ok and ok.messages_added == 2


def test_reattribute_me_moves_old_messages(env, make_zip):
    from wab_import.importer import reattribute_me

    conn, acc, media = env
    z = make_zip({"_chat.txt": line("10:00", "Anna", "hi") + line("10:01", "Bob", "yo")})
    import_zip(conn, acc, z, media)
    add_identities(conn, acc, ["Anna"])
    assert reattribute_me(conn, acc) == 1
    names = q(
        conn,
        "SELECT c.display_name FROM message m JOIN contact c ON c.id = m.sender_contact_id"
        " ORDER BY m.sent_at",
    )
    assert [n[0] for n in names] == ["Me", "Bob"]
    assert q(conn, "SELECT COUNT(*) FROM contact WHERE raw_sender = 'Anna'")[0][0] == 0
    assert import_zip(conn, acc, z, media).messages_added == 0
