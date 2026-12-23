"""WhatsApp Web enrichment ZIP upload, status, clear, and avatar serving routes."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from flask import Blueprint, Response, jsonify, request, send_file

from ..context import get_viewer_context
from ..web_enrichment import (
    AVATAR_MIME_BY_EXT,
    ImportStorageError,
    UploadValidationError,
    _read_status_payload,
    build_avatar_index_payload,
    clear_web_import,
    import_web_bundle,
    resolve_avatar_file,
)

bp = Blueprint("web_import", __name__)


@bp.route("/api/web-import/status")
def api_web_import_status():
    """Return current WhatsApp Web enrichment import status and counts."""
    ctx = get_viewer_context()
    return jsonify(_read_status_payload(ctx))


@bp.route("/api/web-import/avatar-index")
def api_web_import_avatar_index():
    """Return compact map of entity keys and phone numbers with cached avatars."""
    ctx = get_viewer_context()
    return jsonify(build_avatar_index_payload(ctx))


@bp.route("/api/web-import/upload", methods=["POST"])
def api_web_import_upload():
    """Stream, validate, atomically merge, and index an exported WhatsApp Web zip bundle."""
    ctx = get_viewer_context()
    src = (
        request.files["file"].stream
        if (request.files and "file" in request.files)
        else request.stream
    )
    try:
        status = import_web_bundle(ctx, src)
    except UploadValidationError as exc:
        return jsonify({"error": str(exc)}), 400
    except ImportStorageError as exc:
        return jsonify({"error": str(exc)}), 500
    return jsonify(status)


@bp.route("/api/web-import", methods=["DELETE"])
def api_web_import_clear():
    """Delete all imported WhatsApp Web enrichment rows, sync metadata, and avatar files."""
    ctx = get_viewer_context()
    clear_web_import(ctx)
    return jsonify({"ok": True})


def _serve_avatar_file(file_path: Path | None) -> Response | tuple[Any, int]:
    """Send avatar file with exact MIME type and immutable/ETag headers."""
    if file_path is None:
        return jsonify({"error": "avatar not found"}), 404
    ext = file_path.suffix.lstrip(".").lower()
    mime = AVATAR_MIME_BY_EXT.get(ext, "application/octet-stream")
    resp = send_file(file_path, mimetype=mime, conditional=True)
    resp.headers["ETag"] = f'"{file_path.name}"'
    if request.args.get("v"):
        resp.headers["Cache-Control"] = "public, max-age=31536000, immutable"
    else:
        resp.headers["Cache-Control"] = "no-cache"
    return resp


@bp.route("/api/avatar/phone/<digits>")
def api_avatar_by_phone(digits: str):
    """Serve cached avatar image matching a phone number or @lid alias."""
    ctx = get_viewer_context()
    path = resolve_avatar_file(ctx, "contact", "", digits)
    return _serve_avatar_file(path)


@bp.route("/api/avatar/<chat_type>/<path:chat_id>")
def api_avatar(chat_type: str, chat_id: str):
    """Serve cached avatar image for a contact chat_id, @lid, or group ID/@g.us JID."""
    if chat_type not in ("contact", "group"):
        return jsonify({"error": "invalid chat_type"}), 400
    ctx = get_viewer_context()
    explicit_phone = (request.args.get("phone") or "").strip() or None
    path = resolve_avatar_file(ctx, chat_type, chat_id, explicit_phone)
    return _serve_avatar_file(path)
