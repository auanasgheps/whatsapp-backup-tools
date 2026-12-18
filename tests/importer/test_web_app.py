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
_JS = ["app.js", "ui.js", "import.js"]


def _shipped_texts():
    out = {f"static/{n}": (_WEB / "static" / n).read_text() for n in _JS}
    out["static/app.css"] = (_WEB / "static" / "app.css").read_text()
    out["templates/index.html"] = (_WEB / "templates" / "index.html").read_text()
    return out


def test_static_assets_served(client):
    for name, ctype in [
        ("app.js", "javascript"),
        ("ui.js", "javascript"),
        ("import.js", "javascript"),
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


# ---- import routes -------------------------------------------------------------------------

import io  # noqa: E402
import threading  # noqa: E402
import time  # noqa: E402

LOCAL = {"REMOTE_ADDR": "127.0.0.1"}
REMOTE = {"REMOTE_ADDR": "192.168.1.50"}
IMPORT_CHAT = "20/06/2023, 10:00 - Zed: hello\n20/06/2023, 10:01 - Yara: hi\n"


@pytest.fixture
def imp(chat_db):
    db, conn = chat_db
    conn.commit()

    def build(**kw):
        app = create_app(db, **kw)
        return app, db

    return build


def _token(app, environ=LOCAL):
    return app.test_client().get("/api/import/status", environ_base=environ).get_json()["token"]


def _post(app, token, *, environ=LOCAL, headers=None, files=None, me=("Dora",), order="auto"):
    if files is None:
        files = [("files", (io.BytesIO(_zip_bytes()), "WhatsApp Chat with Yara.zip"))]
    data = {"me": list(me), "date_order": order}
    for field, (stream, name) in files:
        data.setdefault(field, []).append((stream, name))
    h = dict(headers or {})
    if token is not None:
        h["X-Import-Token"] = token
    return app.test_client().post(
        "/api/import",
        data=data,
        headers=h,
        environ_base=environ,
        content_type="multipart/form-data",
    )


def _zip_bytes(chat=IMPORT_CHAT):
    import zipfile

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("_chat.txt", chat)
    return buf.getvalue()


def _wait_done(app, environ=LOCAL, timeout=15):
    c = app.test_client()
    end = time.time() + timeout
    while time.time() < end:
        job = c.get("/api/import/job", environ_base=environ).get_json()
        if job["state"] == "done":
            return job
        time.sleep(0.05)
    raise AssertionError("job did not finish")


def _tmp_empty(db):
    d = db.parent / ".import-tmp"
    return not d.exists() or not any(d.iterdir())


def test_status_loopback_returns_token_and_identities(imp):
    app, _ = imp()
    body = app.test_client().get("/api/import/status", environ_base=LOCAL).get_json()
    assert body["enabled"] is True and body["token"] and body["running"] is False
    assert "Dora" in body["identities"]


@pytest.mark.parametrize("addr", ["10.0.0.5", "::1%x", "", "fe80::1"])
def test_status_remote_has_no_token_and_is_disabled(imp, addr):
    app, _ = imp()
    body = (
        app.test_client().get("/api/import/status", environ_base={"REMOTE_ADDR": addr}).get_json()
    )
    assert body["enabled"] is False and body["token"] is None and body["identities"] == []
    assert body["reason"] == "import is only allowed from this machine"


def test_status_ipv6_loopback_and_mapped_are_allowed(imp):
    app, _ = imp()
    for addr in ("::1", "::ffff:127.0.0.1"):
        body = app.test_client().get("/api/import/status", environ_base={"REMOTE_ADDR": addr})
        assert body.get_json()["enabled"] is True


def test_post_remote_without_flag_is_403(imp):
    app, db = imp()
    r = _post(app, _token(app), environ=REMOTE)
    assert r.status_code == 403
    assert r.get_json() == {"error": "import is only allowed from this machine"}
    assert _tmp_empty(db)


def test_post_remote_with_flag_works(imp):
    app, _ = imp(allow_remote_import=True)
    token = _token(app, REMOTE)
    assert token
    r = _post(app, token, environ=REMOTE)
    assert r.status_code == 202
    assert _wait_done(app, REMOTE)["results"][0]["ok"]


@pytest.mark.parametrize("token", [None, "wrong", ""])
def test_post_without_or_with_wrong_token_is_403(imp, token):
    app, db = imp()
    assert _post(app, token).status_code == 403
    assert _tmp_empty(db)


def test_post_foreign_origin_is_403(imp):
    app, db = imp()
    r = _post(app, _token(app), headers={"Origin": "http://evil.example"})
    assert r.status_code == 403
    assert _tmp_empty(db)


def test_post_same_origin_ok(imp):
    app, _ = imp()
    r = _post(app, _token(app), headers={"Origin": "http://localhost"})
    assert r.status_code == 202
    _wait_done(app)


def test_post_imports_then_conversations_visible(imp):
    app, db = imp()
    assert _post(app, _token(app)).status_code == 202
    job = _wait_done(app)
    assert job["results"][0]["added"] > 0
    titles = [
        c["title"] for c in app.test_client().get("/api/conversations").get_json()["conversations"]
    ]
    assert "Yara" in titles
    assert _tmp_empty(db)


def test_post_twice_second_is_409_while_running(imp, monkeypatch):
    from wab_import.web import imports

    gate = threading.Event()
    real = imports.import_zip
    monkeypatch.setattr(imports, "import_zip", lambda *a, **k: (gate.wait(10), real(*a, **k))[1])
    app, _ = imp()
    token = _token(app)
    assert _post(app, token).status_code == 202
    r = _post(app, token)
    assert r.status_code == 409 and r.get_json() == {"error": "an import is already running"}
    gate.set()
    _wait_done(app)


def test_post_non_zip_400(imp):
    app, db = imp()
    r = _post(app, _token(app), files=[("files", (io.BytesIO(b"x"), "notes.txt"))])
    assert r.status_code == 400 and "zip" in r.get_json()["error"]
    assert _tmp_empty(db)


def test_post_oversize_413(imp):
    app, db = imp(max_upload_mb=1)
    big = io.BytesIO(b"\0" * (2 * 1024 * 1024))
    r = _post(app, _token(app), files=[("files", (big, "big.zip"))])
    assert r.status_code == 413 and r.get_json() == {"error": "upload too large"}
    assert _tmp_empty(db)


def test_post_no_files_400(imp):
    app, _ = imp()
    assert _post(app, _token(app), files=[]).status_code == 400


def test_post_requires_identity_400(tmp_path):
    from shared.chat_store import init_db

    db = tmp_path / "e" / "chats.db"
    db.parent.mkdir()
    init_db(db).close()
    app = create_app(db)
    r = _post(app, _token(app), me=())
    assert r.status_code == 400
    assert _tmp_empty(db)


def test_job_endpoint_403_for_remote(imp):
    app, _ = imp()
    assert app.test_client().get("/api/import/job", environ_base=REMOTE).status_code == 403


def test_invalid_host_still_400_on_import_routes(imp):
    app, _ = imp()
    c = app.test_client()
    for path in ("/api/import/status", "/api/import/job"):
        assert c.get(path, headers={"Host": "evil.example"}, environ_base=LOCAL).status_code == 400
    r = c.post("/api/import", headers={"Host": "evil.example"}, environ_base=LOCAL)
    assert r.status_code == 400


def test_import_tmp_empty_after_failures(imp):
    app, db = imp()
    token = _token(app)
    _post(app, token, files=[("files", (io.BytesIO(b"junk"), "bad.zip"))])
    job = _wait_done(app)
    assert job["results"][0]["ok"] is False
    assert _tmp_empty(db)


def test_get_on_post_route_405(imp):
    app, _ = imp()
    assert app.test_client().get("/api/import", environ_base=LOCAL).status_code == 405


def test_error_bodies_contain_no_server_paths(imp):
    app, db = imp()
    token = _token(app)
    _post(app, token, files=[("files", (io.BytesIO(b"junk"), "../../bad.zip"))])
    job = _wait_done(app)
    assert str(db.parent) not in str(job)
    r = _post(app, token, files=[("files", (io.BytesIO(b"x"), "n.txt"))])
    assert str(db.parent) not in r.get_data(as_text=True)


def test_index_has_import_panel_markup(client):
    html = client.get("/").get_data(as_text=True)
    assert 'id="import-panel"' in html
    assert re.search(r'<input[^>]*type="file"[^>]*accept="\.zip"', html) or re.search(
        r'<input[^>]*accept="\.zip"[^>]*type="file"', html
    )
    select = html.split('id="import-order"')[1].split("</select>")[0]
    for value in ("auto", "dmy", "mdy", "ymd"):
        assert f'value="{value}"' in select
    assert re.search(r'<button[^>]*id="import-open"[^>]*aria-label=', html)


def test_js_import_uses_token_header_and_no_innerhtml():
    js = (_WEB / "static" / "import.js").read_text()
    assert "X-Import-Token" in js and "/api/import" in js
    assert "S.importReq" in js or "importReq" in js
    for bad in ("innerHTML", "outerHTML", "insertAdjacentHTML", "document.write", "eval("):
        assert bad not in js
    assert len((_WEB / "static" / "app.js").read_text().splitlines()) < 600


def test_css_has_import_panel_rules():
    css = (_WEB / "static" / "app.css").read_text()
    for needle in ("#import-panel", ".drop", ".drop.over", "import-"):
        assert needle in css
    assert "focus-visible" in css
