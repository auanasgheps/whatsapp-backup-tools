"""Statistics endpoints for Global and Per-Chat dashboards with tiered caching."""

from __future__ import annotations

import json
import sqlite3
import threading
import time
from collections.abc import Callable
from typing import Any

from flask import Blueprint, jsonify, request

from ..context import ViewerContext, get_viewer_context
from ..queries.stats import (
    query_chat_overview,
    query_chat_storage,
    query_chat_timeline,
    query_global_activity,
    query_global_overview,
    query_global_preserved,
    query_global_storage,
    query_global_users,
)
from ..queries.stats.preserved_only import (
    query_po_chat_overview,
    query_po_chat_storage,
    query_po_chat_timeline,
    query_po_global_activity,
    query_po_global_overview,
    query_po_global_storage,
    query_po_global_users,
)

bp = Blueprint("stats", __name__)

_PER_CHAT_LRU_LIMIT = 90


def _read_global_cache(
    ctx: ViewerContext, cache_key: str, fingerprint: str
) -> dict[str, Any] | None:
    mem_key = ("global", cache_key, fingerprint)
    with ctx.stats_cache_lock:
        if mem_key in ctx.stats_lru_cache:
            return ctx.stats_lru_cache[mem_key]
        try:
            row = (
                ctx.get_cache()
                .execute(
                    "SELECT payload_json FROM stats_cache WHERE cache_key = ? AND fingerprint = ?",
                    (cache_key, fingerprint),
                )
                .fetchone()
            )
        except sqlite3.OperationalError:
            return None
        if row is None:
            return None
        payload = json.loads(row["payload_json"])
        ctx.stats_lru_cache[mem_key] = payload
        return payload


def _write_global_cache(
    ctx: ViewerContext, cache_key: str, fingerprint: str, payload: dict[str, Any]
) -> None:
    mem_key = ("global", cache_key, fingerprint)
    encoded = json.dumps(payload, separators=(",", ":"))
    now_ts = int(time.time())
    with ctx.stats_cache_lock:
        ctx.stats_lru_cache[mem_key] = payload
        with ctx.cache_write_lock:
            try:
                cache = ctx.get_cache()
                cache.execute(
                    """
                    INSERT INTO stats_cache (cache_key, fingerprint, payload_json, updated_at)
                    VALUES (?, ?, ?, ?)
                    ON CONFLICT(cache_key) DO UPDATE SET
                        fingerprint = excluded.fingerprint,
                        payload_json = excluded.payload_json,
                        updated_at = excluded.updated_at
                    """,
                    (cache_key, fingerprint, encoded, now_ts),
                )
                cache.commit()
            except sqlite3.OperationalError:
                pass


def _compute_global_cached(
    ctx: ViewerContext,
    widget_name: str,
    include_archived: bool,
    compute_fn: Callable[[ViewerContext, Any, bool], dict[str, Any]],
) -> dict[str, Any]:
    fingerprint = ctx.get_source_fingerprint()
    cache_key = f"global:{widget_name}:arch={int(include_archived)}"
    cached = _read_global_cache(ctx, cache_key, fingerprint)
    if cached is not None:
        return cached

    inflight_key = (cache_key, fingerprint)
    leader = False
    with ctx.stats_inflight_lock:
        entry: dict[str, Any] | None = ctx.stats_inflight.get(inflight_key)
        if entry is None:
            entry = {"event": threading.Event(), "result": None, "error": None}
            ctx.stats_inflight[inflight_key] = entry
            leader = True

    if not leader:
        entry["event"].wait()
        if entry["error"] is not None:
            raise entry["error"]
        res = entry["result"]
        if res is None:
            raise RuntimeError("Stats computation produced no result")
        return res

    try:
        conn = ctx.get_wa()
        if conn is None and ctx.source_type != "preserved_only":
            raise RuntimeError("No WhatsApp database loaded")
        result = compute_fn(ctx, conn, include_archived)
        _write_global_cache(ctx, cache_key, fingerprint, result)
        entry["result"] = result
        return result
    except Exception as exc:
        entry["error"] = exc
        raise
    finally:
        with ctx.stats_inflight_lock:
            ctx.stats_inflight.pop(inflight_key, None)
        entry["event"].set()


def _compute_chat_cached(
    ctx: ViewerContext,
    chat_id: str,
    chat_type: str,
    widget_name: str,
    compute_fn: Callable[[ViewerContext, Any, str, str], dict[str, Any]],
) -> dict[str, Any]:
    fingerprint = ctx.get_source_fingerprint()
    lru_key = (f"chat:{chat_id}:{chat_type}", widget_name, fingerprint)
    with ctx.stats_cache_lock:
        if lru_key in ctx.stats_lru_cache:
            val = ctx.stats_lru_cache.pop(lru_key)
            ctx.stats_lru_cache[lru_key] = val
            return val

    conn = ctx.get_wa()
    if conn is None and ctx.source_type != "preserved_only":
        raise RuntimeError("No WhatsApp database loaded")
    result = compute_fn(ctx, conn, chat_id, chat_type)

    with ctx.stats_cache_lock:
        ctx.stats_lru_cache[lru_key] = result
        while len(ctx.stats_lru_cache) > _PER_CHAT_LRU_LIMIT:
            oldest_key = next(iter(ctx.stats_lru_cache))
            ctx.stats_lru_cache.pop(oldest_key, None)
    return result


def _parse_include_archived() -> bool:
    return request.args.get("include_archived", "1") != "0"


@bp.route("/api/global-stats/overview")
def api_global_stats_overview():
    ctx = get_viewer_context()
    if ctx.source_type is None:
        return jsonify({"error": "No database loaded"}), 503
    fn = query_po_global_overview if ctx.source_type == "preserved_only" else query_global_overview
    data = _compute_global_cached(ctx, "overview", _parse_include_archived(), fn)
    return jsonify(data)


@bp.route("/api/global-stats/activity")
def api_global_stats_activity():
    ctx = get_viewer_context()
    if ctx.source_type is None:
        return jsonify({"error": "No database loaded"}), 503
    fn = query_po_global_activity if ctx.source_type == "preserved_only" else query_global_activity
    data = _compute_global_cached(ctx, "activity", _parse_include_archived(), fn)
    return jsonify(data)


@bp.route("/api/global-stats/users")
def api_global_stats_users():
    ctx = get_viewer_context()
    if ctx.source_type is None:
        return jsonify({"error": "No database loaded"}), 503
    fn = query_po_global_users if ctx.source_type == "preserved_only" else query_global_users
    data = _compute_global_cached(ctx, "users", _parse_include_archived(), fn)
    return jsonify(data)


@bp.route("/api/global-stats/storage")
def api_global_stats_storage():
    ctx = get_viewer_context()
    if ctx.source_type is None:
        return jsonify({"error": "No database loaded"}), 503
    fn = query_po_global_storage if ctx.source_type == "preserved_only" else query_global_storage
    data = _compute_global_cached(ctx, "storage_v4", _parse_include_archived(), fn)
    return jsonify(data)


@bp.route("/api/global-stats/preserved")
def api_global_stats_preserved():
    ctx = get_viewer_context()
    if ctx.source_type is None:
        if ctx.preserved_db_path is None:
            return jsonify({"error": "No database loaded"}), 503
        return jsonify(query_global_preserved(ctx, None, _parse_include_archived()))
    data = _compute_global_cached(
        ctx, "preserved_v2", _parse_include_archived(), query_global_preserved
    )
    return jsonify(data)


@bp.route("/api/chat-stats/<path:chat_id>/overview")
def api_chat_stats_overview(chat_id: str):
    ctx = get_viewer_context()
    if ctx.source_type is None:
        return jsonify({"error": "No database loaded"}), 503
    chat_type = request.args.get("chat_type", "contact")
    fn = query_po_chat_overview if ctx.source_type == "preserved_only" else query_chat_overview
    data = _compute_chat_cached(ctx, chat_id, chat_type, "overview", fn)
    return jsonify(data)


@bp.route("/api/chat-stats/<path:chat_id>/timeline")
def api_chat_stats_timeline(chat_id: str):
    ctx = get_viewer_context()
    if ctx.source_type is None:
        return jsonify({"error": "No database loaded"}), 503
    chat_type = request.args.get("chat_type", "contact")
    fn = query_po_chat_timeline if ctx.source_type == "preserved_only" else query_chat_timeline
    data = _compute_chat_cached(ctx, chat_id, chat_type, "timeline", fn)
    return jsonify(data)


@bp.route("/api/chat-stats/<path:chat_id>/storage")
def api_chat_stats_storage(chat_id: str):
    ctx = get_viewer_context()
    if ctx.source_type is None:
        return jsonify({"error": "No database loaded"}), 503
    chat_type = request.args.get("chat_type", "contact")
    fn = query_po_chat_storage if ctx.source_type == "preserved_only" else query_chat_storage
    data = _compute_chat_cached(ctx, chat_id, chat_type, "storage", fn)
    return jsonify(data)
