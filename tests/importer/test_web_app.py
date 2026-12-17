import pytest
from wab_import.web.app import create_app


@pytest.fixture
def client(chat_db):
    db, conn = chat_db
    conn.commit()
    return create_app(db).test_client()


def cid(client, title):
    convs = client.get("/api/conversations").get_json()["conversations"]
    return next(c["id"] for c in convs if c["title"] == title)


def ok_attachment(conn):
    return conn.execute("SELECT id FROM attachment WHERE status='ok'").fetchone()[0]


def test_conversations_json_shape(client):
    r = client.get("/api/conversations")
    assert r.status_code == 200
    convs = r.get_json()["conversations"]
    assert {"id", "title", "platform", "is_group", "message_count", "snippet"} <= set(convs[0])
    assert client.get("/api/conversations?q=weekend").get_json()["conversations"][0]["is_group"]


def test_messages_before_cursor_roundtrip(client):
    c = cid(client, "Anna")
    p1 = client.get(f"/api/conversations/{c}/messages?limit=50").get_json()
    first = p1["messages"][0]
    assert p1["has_more"]
    p2 = client.get(
        f"/api/conversations/{c}/messages?limit=50&before={first['sent_at']}|{first['id']}"
    ).get_json()
    ids1 = {m["id"] for m in p1["messages"]}
    assert p2["messages"] and not ids1 & {m["id"] for m in p2["messages"]}


@pytest.mark.parametrize(
    "qs", ["limit=abc", "limit=1.5", "before=nopipe", "before=x|abc", "before=|"]
)
def test_messages_bad_params_400(client, qs):
    c = cid(client, "Anna")
    r = client.get(f"/api/conversations/{c}/messages?{qs}")
    assert r.status_code == 400 and "error" in r.get_json()


def test_messages_limit_clamped_to_200(client):
    c = cid(client, "Anna")
    r = client.get(f"/api/conversations/{c}/messages?limit=100000").get_json()
    assert len(r["messages"]) <= 200


def test_messages_unknown_conversation_404(client):
    r = client.get("/api/conversations/999999/messages")
    assert r.status_code == 404 and r.get_json() == {"error": "not found"}
    assert client.get("/api/conversations/999999/around/1").status_code == 404


def test_around_and_date_endpoints(client):
    c = cid(client, "Anna")
    mid = client.get(f"/api/conversations/{c}/date/2023-05-14").get_json()["message_id"]
    assert mid is not None
    r = client.get(f"/api/conversations/{c}/around/{mid}").get_json()
    assert r["anchor_id"] == mid
    assert client.get(f"/api/conversations/{c}/date/2099-01-01").get_json() == {"message_id": None}


def test_date_invalid_400(client):
    c = cid(client, "Anna")
    for bad in ("2023-13-01", "garbage", "2023-5-1x"):
        assert client.get(f"/api/conversations/{c}/date/{bad}").status_code == 400


def test_search_endpoint_and_empty_query_400(client):
    r = client.get("/api/search?q=100%25 sure")
    assert r.status_code == 200 and len(r.get_json()["results"]) == 1
    assert client.get("/api/search?q=").status_code == 400
    assert client.get("/api/search?q=%20%20").status_code == 400
    assert client.get("/api/search").status_code == 400
    assert client.get("/api/search?q=a&conversation=x").status_code == 400
    c = cid(client, "Weekend Crew")
    assert client.get(f"/api/search?q=hello&conversation={c}").get_json()["results"]
    assert client.get("/api/search?q=hello&limit=zz").status_code == 400


def test_media_serves_ok_attachment_with_nosniff(chat_db):
    db, conn = chat_db
    conn.commit()
    r = create_app(db).test_client().get(f"/media/{ok_attachment(conn)}")
    assert r.status_code == 200 and r.data[:4] == b"\x89PNG"
    assert r.headers["Content-Type"].startswith("image/png")
    assert r.headers["Content-Disposition"].startswith("inline")
    assert r.headers["X-Content-Type-Options"] == "nosniff"
    assert r.headers["Cache-Control"] == "private, max-age=3600"


def test_media_unknown_id_404(client):
    r = client.get("/media/999999")
    assert r.status_code == 404 and "error" in r.get_json()


def test_media_omitted_404(chat_db):
    db, conn = chat_db
    conn.commit()
    aid = conn.execute("SELECT id FROM attachment WHERE status='omitted'").fetchone()[0]
    assert create_app(db).test_client().get(f"/media/{aid}").status_code == 404


def test_media_tampered_rel_path_404(chat_db, tmp_path):
    db, conn = chat_db
    (tmp_path / "x").write_text("secret")
    aid = ok_attachment(conn)
    conn.execute("UPDATE attachment SET rel_path='../../x' WHERE id=?", (aid,))
    conn.commit()
    assert create_app(db).test_client().get(f"/media/{aid}").status_code == 404


@pytest.mark.parametrize(
    "name,disp",
    [
        ("a.svg", "attachment"),
        ("a.html", "attachment"),
        ("a.txt", "attachment"),
        ("a.pdf", "inline"),
        ("a.mp3", "inline"),
        ("a.mp4", "inline"),
    ],
)
def test_media_dangerous_types_forced_attachment(chat_db, name, disp):
    db, conn = chat_db
    aid = ok_attachment(conn)
    rel = conn.execute("SELECT rel_path FROM attachment WHERE id=?", (aid,)).fetchone()[0]
    folder = (db.parent / "chats_media" / rel).parent
    (folder / name).write_text("<script>alert(1)</script>")
    conn.execute("UPDATE attachment SET rel_path=? WHERE id=?", (f"{folder.name}/{name}", aid))
    conn.commit()
    r = create_app(db).test_client().get(f"/media/{aid}")
    assert r.status_code == 200
    assert r.headers["Content-Disposition"].startswith(disp)
    if name.endswith((".svg", ".html")):
        assert r.headers["Content-Type"].startswith("application/octet-stream")
    assert r.headers["X-Content-Type-Options"] == "nosniff"


def test_html_in_message_text_is_json_not_markup(chat_db):
    db, conn = chat_db
    c = conn.execute("SELECT id FROM conversation WHERE title='Anna'").fetchone()[0]
    conn.execute(
        "INSERT INTO message(conversation_id, kind, text, sent_at, dedup_key)"
        " VALUES (?, 'text', '<img src=x onerror=alert(1)>', '2030-01-01T00:00:00', 'kx')",
        (c,),
    )
    conn.commit()
    r = create_app(db).test_client().get(f"/api/conversations/{c}/messages?limit=1")
    assert r.headers["Content-Type"].startswith("application/json")
    assert r.get_json()["messages"][0]["text"] == "<img src=x onerror=alert(1)>"


def test_index_served_with_security_headers(client):
    r = client.get("/")
    assert r.status_code == 200 and b'id="app"' in r.data
    assert b"<script>" not in r.data and b"<style" not in r.data
    assert "default-src 'self'" in r.headers["Content-Security-Policy"]
    assert r.headers["Referrer-Policy"] == "no-referrer"
    assert r.headers["X-Content-Type-Options"] == "nosniff"
    assert client.get("/static/app.js").status_code == 200
    assert client.get("/static/app.css").status_code == 200


def test_create_app_rejects_bad_db(tmp_path):
    with pytest.raises(FileNotFoundError):
        create_app(tmp_path / "nope.db")
    with pytest.raises(Exception) as ei:
        create_app(tmp_path)
    assert isinstance(ei.value, (ValueError, OSError))
    junk = tmp_path / "j.db"
    junk.write_bytes(b"junk" * 50)
    with pytest.raises(ValueError):
        create_app(junk)


def test_request_db_failure_is_generic_500(chat_db):
    db, conn = chat_db
    conn.commit()
    app = create_app(db)
    db.rename(db.with_name("gone.db"))
    r = app.test_client().get("/api/conversations")
    assert r.status_code == 500 and r.get_json() == {"error": "database unavailable"}
