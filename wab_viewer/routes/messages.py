"""Paginated message window, jump-to-message, receipt, reaction, and poll detail endpoints."""

from __future__ import annotations

from flask import Blueprint, jsonify, request

from ..context import get_viewer_context
from ..queries.messages import (
    InvalidMessageQueryError,
    _ios_apple_bound,  # noqa: F401
    _parse_cursor_id,
    _parse_limit_param,
    get_message_receipts,
    get_messages_at,
    get_messages_window,
    get_poll_details,
    get_reaction_details,
)

bp = Blueprint("messages", __name__)


@bp.route("/api/messages")
def api_messages():
    """Return a paginated window of messages for a chat."""
    ctx = get_viewer_context()
    chat_id = request.args.get("chat_id", "")
    chat_type = request.args.get("chat_type", "")
    before = request.args.get("before")
    after = request.args.get("after")
    inclusive = request.args.get("inclusive") in ("1", "true")
    limit = _parse_limit_param(request.args.get("limit"), 50, 200)
    try:
        cursor_id = _parse_cursor_id(request.args.get("cursor_id"))
    except InvalidMessageQueryError as exc:
        return jsonify({"error": str(exc)}), 400
    return jsonify(
        get_messages_window(ctx, chat_id, chat_type, before, after, inclusive, limit, cursor_id)
    )


@bp.route("/api/messages/at")
def api_messages_at():
    """Return a window of messages centered around a target timestamp or message ID."""
    ctx = get_viewer_context()
    chat_id = request.args.get("chat_id", "")
    chat_type = request.args.get("chat_type", "")
    ts_raw = request.args.get("ts")
    msg_id_raw = request.args.get("msg_id")
    limit = _parse_limit_param(request.args.get("limit"), 50, 200)
    try:
        rows = get_messages_at(ctx, chat_id, chat_type, ts_raw, msg_id_raw, limit)
    except InvalidMessageQueryError as exc:
        return jsonify({"error": str(exc)}), 400
    return jsonify(rows)


@bp.route("/api/message_receipts/<int:message_id>")
def api_message_receipts(message_id):
    """Return delivery, read, and played receipts for a message."""
    ctx = get_viewer_context()
    return jsonify(get_message_receipts(ctx, message_id))


@bp.route("/api/reaction_details/<message_id>")
def api_reaction_details(message_id):
    """Return reactor details and emoji reactions for a message."""
    ctx = get_viewer_context()
    try:
        mid = int(message_id)
    except (ValueError, TypeError):
        return jsonify({"available": False}), 400
    return jsonify(get_reaction_details(ctx, mid))


@bp.route("/api/poll_details/<message_id>")
def api_poll_details(message_id):
    """Return poll options, vote totals, and voters for a poll message."""
    ctx = get_viewer_context()
    try:
        mid = int(message_id)
    except (ValueError, TypeError):
        return jsonify({"available": False}), 400
    return jsonify(get_poll_details(ctx, mid))
