"""Flask app for the read-only web viewer over the neutral chat DB."""

import datetime
import ipaddress
import logging
import mimetypes
import secrets
import sqlite3
from pathlib import Path

from flask import Flask, g, jsonify, render_template, request, send_file
from werkzeug.exceptions import HTTPException, RequestEntityTooLarge

from . import queries
from .imports import ImportBusy, ImportInputError, ImportManager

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


_LOCAL_ONLY = "import is only allowed from this machine"
_DATE_ORDERS = {"auto": None, "dmy": "dmy", "mdy": "mdy", "ymd": "ymd"}


def _is_loopback(addr: str | None) -> bool:
    if not addr or "%" in addr:  # scoped addresses are never a plain loopback peer
        return False
    try:
        ip = ipaddress.ip_address(addr)
    except ValueError:
        return False
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
        ip = ip.ipv4_mapped
    return ip.is_loopback


def create_app(
    db_path: Path,
    allowed_hosts=(),
    allow_remote_import: bool = False,
    max_upload_mb: int = 512,
) -> Flask:
    allowed = {_hostname(h) for h in allowed_hosts if h}
    db_path = Path(db_path)
    try:
        queries.open_readonly(db_path).close()  # fail fast on a bad path / non-chat DB
    except sqlite3.Error as exc:
        raise ValueError(f"{db_path} is not a readable chat database") from exc
    media_root = db_path.parent / "chats_media"
    logging.getLogger("werkzeug").setLevel(logging.ERROR)  # no query strings / search text in logs

    app = Flask(__name__)
    max_upload = max_upload_mb * 1024 * 1024
    app.config["MAX_CONTENT_LENGTH"] = max_upload + 1024 * 1024  # multipart framing slack
    importer = ImportManager(db_path, max_upload)
    import_token = secrets.token_urlsafe(32)

    def peer_allowed() -> bool:
        return allow_remote_import or _is_loopback(request.remote_addr)

    def require_peer() -> None:
        if not peer_allowed():
            raise ApiError(_LOCAL_ONLY, 403)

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

    @app.errorhandler(RequestEntityTooLarge)
    def too_large(_exc):
        return _error("upload too large", 413)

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

    @app.get("/api/import/status")
    def api_import_status():
        if not peer_allowed():
            return jsonify(
                {
                    "enabled": False,
                    "reason": _LOCAL_ONLY,
                    "token": None,
                    "identities": [],
                    "running": False,
                }
            )
        return jsonify(
            {
                "enabled": True,
                "reason": None,
                "token": import_token,
                "identities": importer.identities(),
                "running": importer.job()["state"] in ("running", "needs_input"),
            }
        )

    @app.get("/api/import/job")
    def api_import_job():
        require_peer()
        return jsonify(importer.job())

    def require_import_auth() -> None:
        require_peer()
        origin = request.headers.get("Origin")
        if origin is not None and origin.rstrip("/") != request.host_url.rstrip("/"):
            raise ApiError("forbidden origin", 403)
        sent = request.headers.get("X-Import-Token", "")
        if not secrets.compare_digest(sent.encode(), import_token.encode()):
            raise ApiError("invalid import token", 403)

    @app.post("/api/import/identity")
    def api_import_identity():
        require_import_auth()
        body = request.get_json(silent=True)
        if not isinstance(body, dict):
            raise ApiError("invalid request", 400)
        action, sender = body.get("action"), body.get("sender")
        if not isinstance(action, str) or not (sender is None or isinstance(sender, str)):
            raise ApiError("invalid request", 400)
        try:
            importer.answer(action, sender)
        except ImportInputError as exc:
            raise ApiError(str(exc), 400)
        return jsonify({"ok": True})

    @app.post("/api/import")
    def api_import():
        require_import_auth()
        order = request.form.get("date_order", "auto")
        if order not in _DATE_ORDERS:
            raise ApiError("invalid date order", 400)
        files = [(f.filename or "", f.stream) for f in request.files.getlist("files")]
        try:
            job_id = importer.start(files, request.form.getlist("me"), _DATE_ORDERS[order])
        except ImportBusy as exc:
            raise ApiError(str(exc), 409)
        except ImportInputError as exc:
            raise ApiError(str(exc), 400)
        return jsonify({"job": job_id}), 202

    return app
