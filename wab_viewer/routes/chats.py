"""Chat list, chat detail metadata, and per-chat media size endpoints."""

from __future__ import annotations

from flask import Blueprint, jsonify, request

from ..context import get_viewer_context
from ..queries.chats import (
    get_chat_info,
    get_chat_media_size,
    get_common_groups,
    list_chats,
)

bp = Blueprint("chats", __name__)


@bp.route("/api/chats")
def api_chats():
    """Return all chats with previews, metadata, and community enrichment."""
    ctx = get_viewer_context()
    return jsonify(list_chats(ctx))


@bp.route("/api/chat-info")
@bp.route("/api/chat_info")
def api_chat_info():
    """Return message counts, contact/group metadata, and call counts for one chat."""
    ctx = get_viewer_context()
    chat_id = request.args.get("chat_id", "")
    chat_type = request.args.get("chat_type", "")
    return jsonify(get_chat_info(ctx, chat_id, chat_type))


@bp.route("/api/chat-info/common-groups")
def api_chat_info_common_groups():
    """Return group chats shared with a given 1-to-1 contact."""
    ctx = get_viewer_context()
    chat_id = (request.args.get("chat_id", "") or "").strip()
    return jsonify({"groups": get_common_groups(ctx, chat_id)})


@bp.route("/api/chat-info/media-size")
def api_chat_info_media_size():
    """Return total archived media size in bytes for a chat."""
    ctx = get_viewer_context()
    chat_id = request.args.get("chat_id", "")
    chat_type = request.args.get("chat_type", "")
    return jsonify({"bytes": get_chat_media_size(ctx, chat_id, chat_type)})
