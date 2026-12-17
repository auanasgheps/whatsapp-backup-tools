import sqlite3

import pytest
from wab_import.web import queries as Q

pytestmark = pytest.mark.importer


def conv_id(conn, title):
    return conn.execute("SELECT id FROM conversation WHERE title = ?", (title,)).fetchone()[0]


def all_ids(conn, cid):
    rows = conn.execute(
        "SELECT id FROM message WHERE conversation_id=? ORDER BY sent_at, id", (cid,)
    )
    return [r[0] for r in rows]


def test_list_conversations_order_and_snippet(chat_db):
    _, conn = chat_db
    convs = Q.list_conversations(conn)
    assert [c["title"] for c in convs] == ["Quiet Room", "Weekend Crew", "Anna"]
    by = {c["title"]: c for c in convs}
    assert by["Weekend Crew"]["is_group"] is True and by["Anna"]["is_group"] is False
    assert (
        by["Weekend Crew"]["snippet"]
        == "📎 " + conn.execute("SELECT kind FROM attachment WHERE status='omitted'").fetchone()[0]
    )
    assert by["Anna"]["snippet"] == "message 129"
    assert by["Anna"]["message_count"] == 132
    assert by["Quiet Room"]["snippet"] == "" and by["Quiet Room"]["message_count"] == 1
    assert by["Anna"]["platform"] == "whatsapp_export"


def test_list_conversations_long_snippet_and_empty_conversation(chat_db):
    _, conn = chat_db
    cid = conv_id(conn, "Anna")
    conn.execute(
        "INSERT INTO message(conversation_id, sender_contact_id, kind, text, sent_at, dedup_key)"
        " VALUES (?, NULL, 'text', ?, '2030-01-01T00:00:00', 'k1')",
        (cid, "word " * 50 + "\nsecond"),
    )
    conn.execute(
        "INSERT INTO conversation(platform_id, account_id, title, title_key)"
        " SELECT platform_id, account_id, 'Empty', 'empty' FROM conversation LIMIT 1"
    )
    by = {c["title"]: c for c in Q.list_conversations(conn)}
    assert len(by["Anna"]["snippet"]) <= 80 and by["Anna"]["snippet"].endswith("…")
    assert "\n" not in by["Anna"]["snippet"]
    assert by["Empty"]["snippet"] == "" and by["Empty"]["message_count"] == 0


def test_list_conversations_filter_escapes_wildcards(chat_db):
    _, conn = chat_db
    assert [c["title"] for c in Q.list_conversations(conn, "week")] == ["Weekend Crew"]
    assert Q.list_conversations(conn, "%") == []
    assert Q.list_conversations(conn, "_nna") == []


def test_paging_no_gaps_or_duplicates_with_identical_timestamps(chat_db):
    _, conn = chat_db
    cid = conv_id(conn, "Anna")
    expected = all_ids(conn, cid)
    rows = conn.execute(
        "SELECT id, sent_at FROM message WHERE conversation_id=?", (cid,)
    ).fetchall()
    times = {r[0]: r[1] for r in rows}
    boundary = expected[-51], expected[-50]
    assert times[boundary[0]] == times[boundary[1]]  # page boundary splits equal timestamps
    got, before = [], None
    while True:
        page = Q.messages_page(conn, cid, before=before, limit=50)
        msgs = page["messages"]
        got = [m["id"] for m in msgs] + got
        if not page["has_more"]:
            break
        before = (msgs[0]["sent_at"], msgs[0]["id"])
    assert got == expected


def test_messages_page_marks_self_and_attachments(chat_db):
    _, conn = chat_db
    cid = conv_id(conn, "Weekend Crew")
    page = Q.messages_page(conn, cid)
    assert page["has_more"] is False
    msgs = page["messages"]
    assert msgs[0]["kind"] == "system" and msgs[0]["sender"] is None
    dora = next(m for m in msgs if m["text"] == "welcome")
    assert dora["sender"]["is_self"] is True and dora["sender"]["name"] == "You"
    bob = next(m for m in msgs if m["sender"] and m["sender"]["name"] == "Bob" and m["attachments"])
    assert bob["sender"]["is_self"] is False
    att = bob["attachments"][0]
    assert att["status"] == "ok" and att["name"].endswith("pic.png") and att["size"] > 0
    omitted = msgs[-1]["attachments"][0]
    assert omitted["status"] == "omitted" and omitted["name"] is None


def test_system_only_conversation_pages(chat_db):
    _, conn = chat_db
    page = Q.messages_page(conn, conv_id(conn, "Quiet Room"))
    assert page["has_more"] is False and len(page["messages"]) == 1
    assert page["messages"][0]["kind"] == "system"


def test_empty_conversation_pages(chat_db):
    _, conn = chat_db
    conn.execute(
        "INSERT INTO conversation(platform_id, account_id, title, title_key)"
        " SELECT platform_id, account_id, 'Empty', 'empty' FROM conversation LIMIT 1"
    )
    cid = conv_id(conn, "Empty")
    assert Q.messages_page(conn, cid) == {"messages": [], "has_more": False}
    assert Q.messages_around(conn, cid, 1)["messages"] == []


def test_messages_around_contains_anchor_and_neighbours(chat_db):
    _, conn = chat_db
    cid = conv_id(conn, "Anna")
    ids = all_ids(conn, cid)
    anchor = ids[60]
    r = Q.messages_around(conn, cid, anchor, before=5, after=7)
    assert r["anchor_id"] == anchor
    assert [m["id"] for m in r["messages"]] == ids[55:68]
    assert r["has_more"] is True
    edge = Q.messages_around(conn, cid, ids[0], before=5, after=2)
    assert edge["has_more"] is False and [m["id"] for m in edge["messages"]] == ids[:3]
    assert Q.messages_around(conn, cid, 10**9)["anchor_id"] is None


def test_first_message_on_date(chat_db):
    _, conn = chat_db
    cid = conv_id(conn, "Anna")
    ids = all_ids(conn, cid)
    assert Q.first_message_on(conn, cid, "2023-05-13") == ids[0]
    assert Q.first_message_on(conn, cid, "2023-05-14") == ids[1]
    assert Q.first_message_on(conn, cid, "2099-01-01") is None


@pytest.mark.parametrize(
    "needle,expected",
    [
        ("100%", "it was 100% sure"),
        ("a_b", "file a_b here"),
        ('"x"', 'she said "x" twice'),
        ("🙂", "nice 🙂 done"),
    ],
)
def test_search_literal_percent_underscore_quote_emoji(chat_db, needle, expected):
    _, conn = chat_db
    res = Q.search(conn, needle)
    assert [r["snippet"] for r in res] == [expected]
    assert res[0]["conversation_title"] == "Anna"


def test_search_wildcards_are_literal(chat_db):
    _, conn = chat_db
    assert [r["snippet"] for r in Q.search(conn, "%")] == ["it was 100% sure"]
    assert [r["snippet"] for r in Q.search(conn, "_")] == ["file a_b here"]
    assert Q.search(conn, "a_b c") == [] and Q.search(conn, "\\") == []
    assert Q.search(conn, "   ") == [] and Q.search(conn, "") == []


def test_search_scoped_to_conversation(chat_db):
    _, conn = chat_db
    crew, anna = conv_id(conn, "Weekend Crew"), conv_id(conn, "Anna")
    assert len(Q.search(conn, "hello", crew)) == 1
    assert Q.search(conn, "hello", anna) == []
    res = Q.search(conn, "message 12", anna, limit=3)
    assert len(res) == 3 and res == sorted(
        res, key=lambda r: (r["sent_at"], r["message_id"]), reverse=True
    )
    mine = Q.search(conn, "welcome")[0]
    assert mine["sender_name"] == "You"


def test_search_query_capped(chat_db):
    _, conn = chat_db
    assert Q.search(conn, "message 1" + "x" * 5000) == []
    assert len(Q.search(conn, "message", limit=10_000)) == 100
    long_text = "a" * 300 + "NEEDLE" + "b" * 300
    cid = conv_id(conn, "Anna")
    conn.execute(
        "INSERT INTO message(conversation_id, kind, text, sent_at, dedup_key)"
        " VALUES (?, 'text', ?, '2030-01-01T00:00:00', 'k2')",
        (cid, long_text),
    )
    snip = Q.search(conn, "needle")[0]["snippet"]
    assert len(snip) <= 120 and "NEEDLE" in snip


def test_attachment_path_ok(chat_db):
    db, conn = chat_db
    aid = conn.execute("SELECT id FROM attachment WHERE status='ok'").fetchone()[0]
    p = Q.attachment_path(conn, aid, db.parent / "chats_media")
    assert p is not None and p.is_file() and p.read_bytes()[:4] == b"\x89PNG"
    assert Q.attachment_path(conn, 10**9, db.parent / "chats_media") is None


def test_attachment_path_tampered_rel_path_rejected(chat_db, tmp_path):
    db, conn = chat_db
    media = db.parent / "chats_media"
    (tmp_path / "x").write_text("secret")
    aid = conn.execute("SELECT id FROM attachment WHERE status='ok'").fetchone()[0]
    for bad in ("../../x", "../x", str(tmp_path / "x"), "/etc/passwd"):
        conn.execute("UPDATE attachment SET rel_path=? WHERE id=?", (bad, aid))
        assert Q.attachment_path(conn, aid, media) is None


def test_attachment_path_omitted_is_none(chat_db):
    db, conn = chat_db
    aid = conn.execute("SELECT id FROM attachment WHERE status='omitted'").fetchone()[0]
    assert Q.attachment_path(conn, aid, db.parent / "chats_media") is None
    conn.execute("UPDATE attachment SET rel_path='1/nope.png', status='ok' WHERE id=?", (aid,))
    assert Q.attachment_path(conn, aid, db.parent / "chats_media") is None  # not a file


def test_open_readonly_rejects_writes(chat_db):
    db, conn = chat_db
    conn.commit()
    ro = Q.open_readonly(db)
    assert ro.execute("SELECT COUNT(*) FROM message").fetchone()[0] > 0
    with pytest.raises(sqlite3.OperationalError):
        ro.execute("INSERT INTO platform(name) VALUES ('x')")
    ro.close()
    with pytest.raises(FileNotFoundError):
        Q.open_readonly(db.parent / "missing.db")
    bad = db.parent / "bad.db"
    bad.write_bytes(b"not a db at all" * 10)
    with pytest.raises(ValueError):
        Q.open_readonly(bad)
