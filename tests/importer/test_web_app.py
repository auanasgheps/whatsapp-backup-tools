import pytest
from wab_import.web.app import create_app

pytestmark = pytest.mark.importer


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


BIG = "9" * 23


@pytest.mark.parametrize(
    "path,status",
    [
        (f"/api/conversations/{BIG}/messages", 404),
        (f"/api/conversations/1/around/{BIG}", 404),
        (f"/api/conversations/{BIG}/date/2023-01-01", 404),
        (f"/media/{BIG}", 404),
        (f"/api/conversations/1/messages?before=2023-01-01 10:00|{BIG}", 400),
        (f"/api/search?q=a&conversation={BIG}", 400),
        (f"/api/conversations/1/messages?limit={BIG}", 400),
        ("/api/search?q=a%00b", 400),
    ],
)
def test_huge_ints_and_nul_are_json_4xx(client, path, status):
    r = client.get(path)
    assert r.status_code == status
    assert r.get_json()["error"]


def test_catch_all_generic_json_no_leak(chat_db, monkeypatch, caplog):
    db, conn = chat_db
    conn.commit()
    from wab_import.web import queries

    def boom(*a, **k):
        raise RuntimeError("secret /path text")

    monkeypatch.setattr(queries, "list_conversations", boom)
    app = create_app(db)
    app.config["PROPAGATE_EXCEPTIONS"] = False
    with caplog.at_level("DEBUG"):
        r = app.test_client().get("/api/conversations")
    assert r.status_code == 500 and r.get_json() == {"error": "internal error"}
    assert "secret" not in r.get_data(as_text=True)
    assert "secret" not in caplog.text and "/path" not in caplog.text
    assert "RuntimeError" in caplog.text


@pytest.mark.parametrize(
    "name,prefix",
    [
        ("a.htm", "attachment"),
        ("a.xhtml", "attachment"),
        ("a.js", "attachment"),
        ("noext", "attachment"),
        ("a.png", "inline"),
        ("a.pdf", "inline"),
        ("a.mp3", "inline"),
        ("a.mp4", "inline"),
    ],
)
def test_media_disposition_exact(chat_db, name, prefix):
    db, conn = chat_db
    aid = ok_attachment(conn)
    rel = conn.execute("SELECT rel_path FROM attachment WHERE id=?", (aid,)).fetchone()[0]
    folder = (db.parent / "chats_media" / rel).parent
    (folder / name).write_bytes(b"<script>alert(1)</script>")
    conn.execute("UPDATE attachment SET rel_path=? WHERE id=?", (f"{folder.name}/{name}", aid))
    conn.commit()
    r = create_app(db).test_client().get(f"/media/{aid}")
    cd = r.headers["Content-Disposition"]
    assert (cd == "inline") if prefix == "inline" else cd.startswith("attachment")
    if prefix == "attachment":
        assert not r.headers["Content-Type"].startswith(("text/html", "application/javascript"))


def test_media_range_206(chat_db):
    db, conn = chat_db
    conn.commit()
    r = (
        create_app(db)
        .test_client()
        .get(f"/media/{ok_attachment(conn)}", headers={"Range": "bytes=0-3"})
    )
    assert r.status_code == 206 and r.data == b"\x89PNG"
    assert r.headers["X-Content-Type-Options"] == "nosniff"


def test_non_get_405(client):
    assert client.post("/api/conversations").status_code == 405
    assert client.delete("/media/1").status_code == 405


def test_csp_on_error_responses(client):
    assert "Content-Security-Policy" in client.get("/api/search").headers  # 400
    assert "Content-Security-Policy" in client.get("/nope").headers  # 404


def test_tampered_variants_404(chat_db, tmp_path):
    import os

    db, conn = chat_db
    media = db.parent / "chats_media"
    outside = tmp_path / "outside.png"
    outside.write_bytes(b"x")
    aid = ok_attachment(conn)
    rel = conn.execute("SELECT rel_path FROM attachment WHERE id=?", (aid,)).fetchone()[0]
    link = (media / rel).parent / "link.png"
    os.symlink(outside, link)
    c = create_app(db).test_client()
    for bad in (
        str(outside),
        "../outside.png",
        "../../outside.png",
        f"{link.parent.name}/link.png",
    ):
        conn.execute("UPDATE attachment SET rel_path=? WHERE id=?", (bad, aid))
        conn.commit()
        assert c.get(f"/media/{aid}").status_code == 404, bad


# ---- static front end ----

import re
from pathlib import Path

import wab_import.web as _web

_WEB = Path(_web.__file__).parent
_JS = ["app.js", "ui.js"]


def _shipped_texts():
    out = {f"static/{n}": (_WEB / "static" / n).read_text() for n in _JS}
    out["static/app.css"] = (_WEB / "static" / "app.css").read_text()
    out["templates/index.html"] = (_WEB / "templates" / "index.html").read_text()
    return out


def test_static_assets_served(client):
    for name, ctype in [
        ("app.js", "javascript"),
        ("ui.js", "javascript"),
        ("app.css", "text/css"),
    ]:
        r = client.get(f"/static/{name}")
        assert r.status_code == 200 and ctype in r.content_type
        assert len(r.data) > 100


def test_index_references_assets(client):
    html = client.get("/").get_data(as_text=True)
    assert 'href="/static/app.css"' in html
    for n in _JS:
        assert re.search(rf'<script[^>]*\bsrc="/static/{n}"[^>]*\bdefer\b', html) or re.search(
            rf'<script[^>]*\bdefer\b[^>]*\bsrc="/static/{n}"', html
        )


def test_js_never_assigns_data_to_innerhtml():
    for name in _JS:
        js = (_WEB / "static" / name).read_text()
        assert not re.search(r"\.(innerHTML|outerHTML)\s*(\+?=)", js)
        assert "insertAdjacentHTML" not in js


def test_shipped_assets_respect_csp():
    for name, text in _shipped_texts().items():
        for bad in [
            "innerHTML",
            "outerHTML",
            "insertAdjacentHTML",
            "document.write",
            "eval(",
            "new Function",
            'setAttribute("style"',
            "setAttribute('style'",
            "http://",
            "https://",
        ]:
            assert bad not in text, (name, bad)
        if name.endswith((".js", ".html")):
            assert not re.search(r"\bstyle\s*=", text), name
    html = _shipped_texts()["templates/index.html"]
    assert not re.search(r"<script(?![^>]*\bsrc=)", html)
    assert "<style" not in html


def test_js_uses_request_tokens_not_a_loading_lock():
    js = (_WEB / "static" / "app.js").read_text()
    assert "S.loading" not in js
    assert "++S.req" in js and "tok !== S.req" in js


def test_js_paging_is_generation_guarded():
    js = (_WEB / "static" / "app.js").read_text()
    for fn in ("loadOlder", "loadNewer"):
        body = js.split(f"async function {fn}")[1].split("async function")[0]
        assert "gen !== S.gen" in body and "S.conv.id !== cid" in body, fn
    assert "S.searchReq" in js and "stok !== S.searchReq" in js


@pytest.mark.parametrize("path", ["/", "/api/conversations", "/media/1", "/static/app.js"])
def test_bad_host_rejected(client, path):
    r = client.get(path, headers={"Host": "evil.example"})
    assert r.status_code == 400 and r.get_json() == {"error": "invalid host"}
    assert "evil" not in r.get_data(as_text=True)
    assert r.headers["X-Content-Type-Options"] == "nosniff"


@pytest.mark.parametrize(
    "host", ["127.0.0.1:8080", "localhost", "LOCALHOST:1", "[::1]:8080", "192.168.1.5"]
)
def test_good_hosts_allowed(client, host):
    assert client.get("/api/conversations", headers={"Host": host}).status_code == 200


def test_allowlisted_host(chat_db):
    db, conn = chat_db
    conn.commit()
    c = create_app(db, allowed_hosts=["MyBox.lan"]).test_client()
    assert c.get("/api/conversations", headers={"Host": "mybox.lan:80"}).status_code == 200
    assert c.get("/api/conversations", headers={"Host": "other.lan"}).status_code == 400


@pytest.mark.parametrize("name", ["a.js", "a.css"])
def test_attachment_downloads_are_octet_stream(chat_db, name):
    db, conn = chat_db
    aid = ok_attachment(conn)
    rel = conn.execute("SELECT rel_path FROM attachment WHERE id=?", (aid,)).fetchone()[0]
    folder = (db.parent / "chats_media" / rel).parent
    (folder / name).write_text("x")
    conn.execute("UPDATE attachment SET rel_path=? WHERE id=?", (f"{folder.name}/{name}", aid))
    conn.commit()
    r = create_app(db).test_client().get(f"/media/{aid}")
    assert r.headers["Content-Type"].startswith("application/octet-stream")
    assert r.headers["Content-Disposition"].startswith("attachment")
