#!/usr/bin/env python3
"""
wab_viewer — Browse archived WhatsApp chats via a local Flask web UI.

Usage:
    python -m wab_viewer <output_root> [--port PORT] [--host HOST] [--no-browser] [--rescan] [--verbose]

Dependencies:
    pip install flask waitress
"""

from __future__ import annotations

import argparse
import contextlib
import ipaddress
import logging
import os
import sqlite3
import sys
import threading
import webbrowser
from pathlib import Path

from shared.schema_validator import validate_viewer_schema

try:
    from flask import Flask, Request
    from werkzeug.middleware.proxy_fix import ProxyFix
except ImportError:
    Flask = None
    Request = None
    ProxyFix = None

try:
    import waitress
except ImportError:
    waitress = None

from .auth import PeerAddrMiddleware, register_auth_guard, validate_auth_config
from .context import ViewerContext, get_version
from .db_cache import (
    _detect_source_db,
    _ensure_wa_indexes,
    _ensure_writable,
    _open_cache_db,
    _run_db_maintenance,
    _save_source_stamp,
    _source_changed,
    get_archive_db_path,
    open_and_migrate_archive_db,
)
from .fts import _clear_fts_index
from .preserved import _detect_preserved_db
from .queries.sql_builder import (
    build_viewer_queries,
    detect_schema_capabilities,
)
from .softbank import SoftbankEmojiJSONProvider

# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------


def parse_args():
    p = argparse.ArgumentParser(description="Browse archived WhatsApp chats")
    p.add_argument(
        "output_root", nargs="?", default=None, help="Path to the archive output directory"
    )
    raw_port = os.environ.get("WAB_PORT", "").strip()
    if raw_port:
        try:
            default_port = int(raw_port)
        except ValueError:
            p.error(f"WAB_PORT must be an integer, got: {raw_port!r}")
    else:
        default_port = 5000
    p.add_argument(
        "--port",
        type=int,
        default=default_port,
        help="Port to listen on (default: $WAB_PORT, or 5000)",
    )
    p.add_argument("--host", default="127.0.0.1", help="Host to bind to (default: 127.0.0.1)")
    p.add_argument(
        "--no-browser", action="store_true", help="Do not open the browser automatically"
    )
    p.add_argument(
        "--rescan", action="store_true", help="Force rebuild of the viewer cache and search index"
    )
    p.add_argument(
        "--base-path",
        default=os.environ.get("WAB_BASE_PATH", ""),
        help="URL prefix when served behind a reverse proxy under a sub-path, e.g. /whatsapp "
        "(default: $WAB_BASE_PATH, or the root)",
    )
    raw_trust_proxy = os.environ.get("WAB_TRUST_PROXY", "").strip()
    if raw_trust_proxy:
        try:
            default_trust_proxy = int(raw_trust_proxy)
        except ValueError:
            p.error(f"WAB_TRUST_PROXY must be a non-negative integer, got: {raw_trust_proxy!r}")
        if default_trust_proxy < 0:
            p.error(f"WAB_TRUST_PROXY must be a non-negative integer, got: {raw_trust_proxy!r}")
    else:
        default_trust_proxy = 0
    p.add_argument(
        "--trust-proxy",
        type=int,
        default=default_trust_proxy,
        help="Number of trusted reverse proxies in front of the viewer for X-Forwarded-* headers "
        "(default: $WAB_TRUST_PROXY, or 0 = disabled)",
    )
    p.add_argument(
        "--auth-header",
        default=os.environ.get("WAB_AUTH_HEADER", ""),
        help="Reverse-proxy identity header required on requests, e.g. Remote-User "
        "(default: $WAB_AUTH_HEADER; defaults to Remote-User when --auth-login-url is set)",
    )
    p.add_argument(
        "--auth-login-url",
        default=os.environ.get("WAB_AUTH_LOGIN_URL", ""),
        help="Redirect URL for unauthenticated browser requests (IdP login URL or public proxy "
        "URL; optional {url} placeholder expands to the encoded request URL; default: $WAB_AUTH_LOGIN_URL)",
    )
    p.add_argument(
        "--auth-trusted-proxies",
        default=os.environ.get("WAB_AUTH_TRUSTED_PROXIES", ""),
        help="Comma-separated proxy IP addresses or CIDRs allowed to supply --auth-header, e.g. "
        "127.0.0.1,172.18.0.0/16 (checked against raw TCP peer IP before ProxyFix; "
        "default: $WAB_AUTH_TRUSTED_PROXIES)",
    )
    p.add_argument(
        "-v",
        "--verbose",
        action="store_true",
        help="Enable verbose HTTP request logging (default: error only)",
    )
    p.add_argument(
        "--version", action="version", version=f"WhatsApp Backup Tools - Viewer v{get_version()}"
    )
    args = p.parse_args()
    if not args.output_root:
        p.error("output_root is required")
    if args.trust_proxy < 0:
        p.error(f"--trust-proxy must be a non-negative integer, got: {args.trust_proxy}")
    try:
        validate_auth_config(args.auth_header, args.auth_login_url, args.auth_trusted_proxies)
    except ValueError as exc:
        p.error(str(exc))
    return args


def is_loopback_host(host: str) -> bool:
    """Return True if host refers to a loopback address (localhost, 127.0.0.1, ::1, etc.)."""
    normalized = host.strip().lower()
    if normalized == "localhost":
        return True
    try:
        return ipaddress.ip_address(normalized).is_loopback
    except ValueError:
        return False


def resolve_browser_url(host: str, port: int) -> str:
    """Resolve the URL to open in the local browser.

    Wildcard bind addresses (0.0.0.0 and ::) bind to all network interfaces,
    which modern web browsers reject as non-routable destination addresses.
    They are replaced with loopback 127.0.0.1 for local browser launching.
    Specific hostnames and IP addresses are preserved verbatim.
    """
    browser_host = "127.0.0.1" if host in ("0.0.0.0", "::") else host
    return f"http://{browser_host}:{port}"


# ---------------------------------------------------------------------------
# Flask app
# ---------------------------------------------------------------------------


def normalize_base_path(base_path: str | None) -> str:
    """'/whatsapp/', 'whatsapp' or '/whatsapp' -> '/whatsapp'; '' or '/' -> ''."""
    base_path = (base_path or "").strip().strip("/")
    return f"/{base_path}" if base_path else ""


class BasePathMiddleware:
    """
    Serve the app under a URL prefix: a request for <prefix>/<path> reaches Flask as /<path> with the
    prefix in SCRIPT_NAME, so url_for() and redirects keep it. Requests without the prefix are served
    as they are, as without --base-path.
    """

    def __init__(self, wsgi_app, base_path: str):
        self.wsgi_app = wsgi_app
        self.base_path = base_path

    def __call__(self, environ, start_response):
        path = environ.get("PATH_INFO", "")
        if path == self.base_path or path.startswith(self.base_path + "/"):
            environ["SCRIPT_NAME"] = environ.get("SCRIPT_NAME", "") + self.base_path
            environ["PATH_INFO"] = path[len(self.base_path) :] or "/"
        return self.wsgi_app(environ, start_response)


def create_app(
    output_root: Path,
    rescan: bool = False,
    base_path: str = "",
    trust_proxy: int = 0,
    auth_header: str = "",
    auth_login_url: str = "",
    auth_trusted_proxies: str = "",
):
    if Flask is None or Request is None or ProxyFix is None:
        raise ImportError("Flask is not installed. Run: pip install flask")
    if trust_proxy < 0:
        raise ValueError(f"trust_proxy must be a non-negative integer, got: {trust_proxy}")
    auth_config = validate_auth_config(auth_header, auth_login_url, auth_trusted_proxies)

    from .export_import_jobs import resolve_max_import_zip_bytes

    max_import_zip_bytes = resolve_max_import_zip_bytes()

    class WebViewerRequest(Request):
        """Flask Request allowing larger streamed ZIP imports on import endpoints."""

        @property
        def max_content_length(self) -> int | None:
            if self.path == "/api/web-import/upload":
                return 256 * 1024 * 1024
            if self.path == "/api/export-import/inspect":
                return max_import_zip_bytes
            return super().max_content_length

        @max_content_length.setter
        def max_content_length(self, value: int | None) -> None:
            if Request is not None and Request.max_content_length.fset is not None:
                Request.max_content_length.fset(self, value)

    app = Flask(__name__)
    app.request_class = WebViewerRequest
    app.config["MAX_CONTENT_LENGTH"] = 16 * 1024 * 1024  # 16 MiB upload cap
    base_path = normalize_base_path(base_path)
    app.config["BASE_PATH"] = base_path
    app.config["TRUST_PROXY"] = trust_proxy
    app.config["AUTH_CONFIG"] = auth_config
    if auth_config is not None:
        register_auth_guard(app, auth_config)
    if base_path:
        app.wsgi_app = BasePathMiddleware(app.wsgi_app, base_path)
    if trust_proxy > 0:
        app.wsgi_app = ProxyFix(
            app.wsgi_app,
            x_for=trust_proxy,
            x_proto=trust_proxy,
            x_host=trust_proxy,
            x_port=trust_proxy,
            x_prefix=0,
        )
    if auth_config is not None and auth_config.trusted_proxies:
        # Wrap outermost so raw TCP REMOTE_ADDR is captured before ProxyFix rewrites it.
        app.wsgi_app = PeerAddrMiddleware(app.wsgi_app)

    archive_db_path = get_archive_db_path(output_root)
    source_type, wa_db_path = _detect_source_db(output_root)
    if not wa_db_path:
        raise FileNotFoundError(
            f"WhatsApp database not found in {output_root} "
            "(msgstore.db, ChatStorage.sqlite, or preserved_messages.db)"
        )
    preserved_db_path = _detect_preserved_db(output_root)
    _ensure_writable(archive_db_path)
    _ensure_writable(Path(wa_db_path))
    cache_conn = _open_cache_db(output_root)
    _indexing_state: dict = {}
    _indexing_lock = threading.Lock()
    _bulk_index_state: dict = {"running": False, "indexed_msgs": 0, "total_msgs": 0}

    setattr(app, "_indexing_lock", _indexing_lock)
    setattr(app, "_bulk_index_state", _bulk_index_state)

    schema_alert = None
    source_is_changed = False
    has_prior_stamp = False
    if source_type != "preserved_only":
        with contextlib.closing(sqlite3.connect(str(wa_db_path))) as chk_conn:
            schema_res = validate_viewer_schema(chk_conn.cursor(), source_type, get_version())
            if not schema_res.is_valid:
                print(schema_res.banner)
                schema_alert = {
                    "summary": schema_res.summary,
                    "issue_url": schema_res.issue_url,
                    "platform": source_type,
                    "is_legacy": schema_res.is_legacy,
                }
                source_type = None

    app.config["SCHEMA_ALERT"] = schema_alert
    app.json = SoftbankEmojiJSONProvider(app)

    if source_type is None:
        print(
            "[wab_viewer] Notice: WhatsApp schema incompatibility detected. Chats cannot be loaded."
        )
    elif source_type == "preserved_only":
        print(f"[wab_viewer] Source DB: preserved_only at {wa_db_path}")
        has_prior_stamp = bool(
            cache_conn.execute("SELECT 1 FROM sync_meta WHERE key = 'source_mtime'").fetchone()
        )
        source_is_changed = bool(rescan or _source_changed(cache_conn, wa_db_path))
        if source_is_changed:
            _clear_fts_index(cache_conn)
            cache_conn.execute("VACUUM")
            _save_source_stamp(cache_conn, wa_db_path)
            print("[wab_viewer] FTS cache cleared — imported chats will be indexed on first open")
        else:
            count = cache_conn.execute("SELECT COUNT(*) FROM indexed_chats").fetchone()[0]
            print(f"[wab_viewer] {count} imported chat(s) already indexed")
    else:
        print(f"[wab_viewer] Source DB: {source_type} at {wa_db_path}")

        _ensure_writable(Path(wa_db_path))
        _ensure_wa_indexes(wa_db_path)

        has_prior_stamp = bool(
            cache_conn.execute("SELECT 1 FROM sync_meta WHERE key = 'source_mtime'").fetchone()
        )
        source_is_changed = bool(rescan or _source_changed(cache_conn, wa_db_path))
        if source_is_changed:
            _clear_fts_index(cache_conn)
            cache_conn.execute("VACUUM")
            _save_source_stamp(cache_conn, wa_db_path)
            print("[wab_viewer] FTS cache cleared — chats will be indexed on first open")
        else:
            count = cache_conn.execute("SELECT COUNT(*) FROM indexed_chats").fetchone()[0]
            print(f"[wab_viewer] {count} chat(s) already indexed")

    caps = detect_schema_capabilities(wa_db_path, source_type, output_root)
    queries = build_viewer_queries(caps, source_type)

    _archive_conn, _ = open_and_migrate_archive_db(
        archive_db_path, rescan, source_is_changed, has_prior_stamp
    )
    _run_db_maintenance(cache_conn, _archive_conn)

    ctx = ViewerContext(
        output_root=output_root,
        source_type=source_type,
        wa_db_path=wa_db_path,
        archive_db_path=archive_db_path,
        preserved_db_path=preserved_db_path,
        cache_conn=cache_conn,
        archive_conn=_archive_conn,
        indexing_state=_indexing_state,
        indexing_lock=_indexing_lock,
        bulk_index_state=_bulk_index_state,
        schema_alert=schema_alert,
        caps=caps,
        queries=queries,
    )
    app.extensions["viewer"] = ctx

    @app.teardown_appcontext
    def _close_wa_conn(exc):
        ctx.close_wa_conn(exc)

    from .routes import chats as chats_routes
    from .routes import collections as collections_routes
    from .routes import contacts as contacts_routes
    from .routes import export as export_routes
    from .routes import export_import as export_import_routes
    from .routes import health as health_routes
    from .routes import indexing as indexing_routes
    from .routes import media as media_routes
    from .routes import messages as messages_routes
    from .routes import stats as stats_routes
    from .routes import transcription as transcription_routes
    from .routes import web_import as web_import_routes

    app.register_blueprint(chats_routes.bp)
    app.register_blueprint(collections_routes.bp)
    app.register_blueprint(contacts_routes.bp)
    app.register_blueprint(export_routes.bp)
    app.register_blueprint(export_import_routes.bp)
    app.register_blueprint(health_routes.bp)
    app.register_blueprint(indexing_routes.bp)
    app.register_blueprint(media_routes.bp)
    app.register_blueprint(messages_routes.bp)
    app.register_blueprint(stats_routes.bp)
    app.register_blueprint(transcription_routes.bp)
    app.register_blueprint(web_import_routes.bp)

    from .transcription_scheduler import start_transcription_scheduler

    start_transcription_scheduler(ctx)

    return app


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------


def validate_output_root(output_root: Path) -> None:
    hint = (
        "Run 'wab-archiver' first to create an archive, or pass a different path as the argument."
    )

    if not output_root.exists():
        print(f"Error: folder does not exist: {output_root}", file=sys.stderr)
        print(f"Hint:  {hint}", file=sys.stderr)
        sys.exit(1)

    if not output_root.is_dir():
        print(f"Error: path is not a directory: {output_root}", file=sys.stderr)
        print(f"Hint:  {hint}", file=sys.stderr)
        sys.exit(1)

    archive_db = get_archive_db_path(output_root)
    if not archive_db.exists():
        print(f"Error: archive database not found: {archive_db}", file=sys.stderr)
        print(f"Hint:  {hint}", file=sys.stderr)
        sys.exit(1)

    source_type, wa_db_path = _detect_source_db(output_root)
    preserved_db_path = _detect_preserved_db(output_root)
    if not wa_db_path and not preserved_db_path:
        print(f"Error: WhatsApp database not found in {output_root}", file=sys.stderr)
        print(
            "Hint:  Ensure 'msgstore.db' (Android), 'ChatStorage.sqlite' (iOS), or "
            "'preserved_messages.db' is present in the archive (e.g. in 'Whatsapp Databases' subfolder or root).",
            file=sys.stderr,
        )
        sys.exit(1)


def main():
    if sys.platform == "win32":
        for stream in (sys.stdout, sys.stderr):
            reconfigure = getattr(stream, "reconfigure", None)
            if callable(reconfigure):
                with contextlib.suppress(Exception):
                    reconfigure(encoding="utf-8", errors="replace")
    args = parse_args()
    if waitress is None:
        raise ImportError("Waitress is not installed. Run: pip install waitress")
    print(f"=== WhatsApp Backup Tools - Viewer v{get_version()} ===")
    raw_path = args.output_root
    output_root = Path(raw_path).expanduser().resolve()

    validate_output_root(output_root)

    log_level = logging.INFO if args.verbose else logging.ERROR
    logging.getLogger("waitress").setLevel(log_level)

    print(f"[wab_viewer] Opening archive: {output_root}")

    base_path = normalize_base_path(getattr(args, "base_path", ""))
    auth_header = getattr(args, "auth_header", "")
    auth_login_url = getattr(args, "auth_login_url", "")
    auth_trusted_proxies = getattr(args, "auth_trusted_proxies", "")
    app = create_app(
        output_root,
        rescan=args.rescan,
        base_path=base_path,
        trust_proxy=args.trust_proxy,
        auth_header=auth_header,
        auth_login_url=auth_login_url,
        auth_trusted_proxies=auth_trusted_proxies,
    )
    auth_config = app.config.get("AUTH_CONFIG")

    if auth_config is not None:
        redirect_desc = auth_config.login_url or "none (401)"
        trusted_desc = (
            ", ".join(str(net) for net in auth_config.trusted_proxies)
            if auth_config.trusted_proxies
            else "any (unrestricted)"
        )
        print(
            f"[wab_viewer] External auth guard enabled "
            f"(header: {auth_config.header}, login redirect: {redirect_desc}, "
            f"trusted proxies: {trusted_desc})"
        )
        if "{url}" in auth_config.login_url and args.trust_proxy == 0:
            print(
                "[wab_viewer] Note: --auth-login-url contains {url} while --trust-proxy is 0. "
                "Set --trust-proxy 1 (WAB_TRUST_PROXY=1) behind a reverse proxy so {url} uses "
                "the public https:// host."
            )
    elif not is_loopback_host(args.host) and args.trust_proxy == 0:
        print(
            f"[wab_viewer] Note: Listening on {args.host} with no built-in authentication. "
            "Place it behind a reverse proxy (with forward auth and --trust-proxy 1) "
            "or a VPN when exposed beyond localhost."
        )

    url = f"http://{args.host}:{args.port}{base_path}"
    print(f"[wab_viewer] Starting server at {url}")
    print("[wab_viewer] Press Ctrl+C to stop")

    if not args.no_browser:
        browser_url = resolve_browser_url(args.host, args.port) + base_path
        webbrowser.open(browser_url)
    waitress.serve(app, host=args.host, port=args.port, threads=16, ident=None)


if __name__ == "__main__":
    main()
