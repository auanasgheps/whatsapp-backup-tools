"""Flask app for the read-only web viewer over the neutral chat DB."""

import datetime
import ipaddress
import logging
import mimetypes
import sqlite3
from pathlib import Path

from flask import Flask, g, jsonify, render_template, request, send_file
from werkzeug.exceptions import HTTPException

from . import queries

_CSP = (
    "default-src 'self'; img-src 'self' data:; media-src 'self'; object-src 'none'; "
    "base-uri 'none'; frame-ancestors 'none'"
)
_UNSAFE_INLINE = {"image/svg+xml", "text/html", "application/xhtml+xml", "text/xml"}


MAX_ID = 2**63 - 1


class ApiError(Exception):
    def __init__(self, message: str, status: int):
        self.message, self.status = message, status


def _error(message: str, status: int):
    return jsonify({"error": message}), status


def _int_arg(name: str, default: int | None = None) -> int | None:
    raw = request.args.get(name)
    if raw is None:
        return default
    try:
        value = int(raw.strip())
    except ValueError:
        raise ApiError(f"invalid {name}", 400)
    if abs(value) > MAX_ID:
        raise ApiError(f"invalid {name}", 400)
    return value


def _parse_before(raw: str | None) -> tuple[str, int] | None:
    if raw is None:
        return None
    sent_at, sep, mid = raw.rpartition("|")
    if not sep or not sent_at:
        raise ApiError("invalid before", 400)
    try:
        value = int(mid)
    except ValueError:
        raise ApiError("invalid before", 400)
    if abs(value) > MAX_ID:
        raise ApiError("invalid before", 400)
    return sent_at, value


def _hostname(host: str) -> str:
    host = host.strip().lower()
    if host.startswith("["):
        return host[1:].split("]", 1)[0]
    if host.count(":") == 1:
        host = host.split(":", 1)[0]
    return host


def _host_allowed(host: str, allowed: set[str]) -> bool:
    name = _hostname(host)
    if name in allowed or name == "localhost":
        return True
    try:
        ipaddress.ip_address(name)
    except ValueError:
        return False
    return True


def create_app(db_path: Path, allowed_hosts=()) -> Flask:
    allowed = {_hostname(h) for h in allowed_hosts if h}
    db_path = Path(db_path)
    try:
        queries.open_readonly(db_path).close()  # fail fast on a bad path / non-chat DB
    except sqlite3.Error as exc:
        raise ValueError(f"{db_path} is not a readable chat database") from exc
    media_root = db_path.parent / "chats_media"
    logging.getLogger("werkzeug").setLevel(logging.ERROR)  # no query strings / search text in logs

    app = Flask(__name__)

    def db() -> sqlite3.Connection:
        if "db" not in g:
            try:
                g.db = queries.open_readonly(db_path)
            except (OSError, ValueError, sqlite3.Error):
                raise ApiError("database unavailable", 500)
        return g.db

    def require_conversation(cid: int) -> None:
        if db().execute("SELECT 1 FROM conversation WHERE id = ?", (cid,)).fetchone() is None:
            raise ApiError("not found", 404)

    @app.teardown_appcontext
    def close_db(_exc):
        conn = g.pop("db", None)
        if conn is not None:
            conn.close()

    @app.before_request
    def check_host():  # defeats DNS rebinding: only IP literals, localhost and allowlisted names
        if not _host_allowed(request.host, allowed):
            raise ApiError("invalid host", 400)

    @app.before_request
    def reject_huge_ids():
        if any(isinstance(v, int) and v > MAX_ID for v in (request.view_args or {}).values()):
            raise ApiError("not found", 404)

    @app.errorhandler(Exception)
    def unexpected(exc):
        if isinstance(exc, HTTPException):
            return exc
        app.logger.error("unhandled %s", type(exc).__name__)  # never log message text or paths
        return _error("internal error", 500)

    @app.errorhandler(ApiError)
    def api_error(exc):
        return _error(exc.message, exc.status)

    @app.errorhandler(sqlite3.Error)
    def db_error(_exc):
        return _error("database unavailable", 500)

    @app.after_request
    def security_headers(resp):
        resp.headers["X-Content-Type-Options"] = "nosniff"
        resp.headers["Referrer-Policy"] = "no-referrer"
        if resp.mimetype in ("text/html", "application/json"):
            resp.headers["Content-Security-Policy"] = _CSP
        return resp

    @app.get("/")
    def index():
        return render_template("index.html")

    @app.get("/api/conversations")
    def api_conversations():
        return jsonify({"conversations": queries.list_conversations(db(), request.args.get("q"))})

    @app.get("/api/conversations/<int:cid>/messages")
    def api_messages(cid: int):
        before = _parse_before(request.args.get("before"))
        limit = _int_arg("limit", 50)
        require_conversation(cid)
        return jsonify(queries.messages_page(db(), cid, before, limit))

    @app.get("/api/conversations/<int:cid>/around/<int:mid>")
    def api_around(cid: int, mid: int):
        require_conversation(cid)
        return jsonify(queries.messages_around(db(), cid, mid))

    @app.get("/api/conversations/<int:cid>/date/<date>")
    def api_date(cid: int, date: str):
        try:
            day = datetime.date.fromisoformat(date)
        except ValueError:
            return _error("invalid date", 400)
        if day.isoformat() != date:
            return _error("invalid date", 400)
        require_conversation(cid)
        return jsonify({"message_id": queries.first_message_on(db(), cid, date)})

    @app.get("/api/search")
    def api_search():
        q = (request.args.get("q") or "").strip()
        if not q or "\x00" in q:
            return _error("q is required", 400)
        conversation = _int_arg("conversation")
        limit = _int_arg("limit", 50)
        return jsonify({"results": queries.search(db(), q, conversation, limit)})

    @app.get("/media/<int:attachment_id>")
    def media(attachment_id: int):
        path = queries.attachment_path(db(), attachment_id, media_root)
        if path is None:
            return _error("not found", 404)
        ctype = mimetypes.guess_type(path.name)[0] or "application/octet-stream"
        inline = ctype.split("/")[0] in ("image", "audio", "video") or ctype == "application/pdf"
        if ctype in _UNSAFE_INLINE:
            ctype, inline = "application/octet-stream", False
        resp = send_file(
            path,
            mimetype=ctype if inline else "application/octet-stream",
            conditional=True,
            as_attachment=not inline,
            download_name=path.name,
        )
        if inline:
            resp.headers["Content-Disposition"] = "inline"
        resp.headers["Cache-Control"] = "private, max-age=3600"
        return resp

    return app
