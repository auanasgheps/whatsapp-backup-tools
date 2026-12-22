"""Background FTS5 indexing and user preference routes."""

from __future__ import annotations

import threading

from flask import Blueprint, Response, jsonify, request

from ..context import get_viewer_context
from ..db_cache import (
    FREEFORM_PREF_KEYS,
    GLOBAL_STATS_SECTION_IDS,
    MASKED_SECRET_PLACEHOLDER,
    SECRET_PREF_KEYS,
    URL_PREF_KEYS,
    VALID_PREF_VALUES,
    get_cache_db_path,
    validate_endpoint_url,
)
from ..fts import _clear_fts_index, bg_index_all, clear_pending_fts_queue
from ..locales_loader import SUPPORTED_LANGUAGES, load_locale

bp = Blueprint("indexing", __name__)


@bp.route("/api/index-status")
def api_index_status():
    ctx = get_viewer_context()
    cache = ctx.get_cache()
    indexed = cache.execute("SELECT COUNT(*) FROM message_index").fetchone()[0]
    return jsonify({"indexed": indexed})


@bp.route("/api/chat-index-status")
def api_chat_index_status():
    ctx = get_viewer_context()
    chat_id = request.args.get("chat_id", "")
    chat_type = request.args.get("chat_type", "")
    key = (chat_id, chat_type)
    with ctx.indexing_lock:
        if (
            ctx.get_cache()
            .execute("SELECT 1 FROM indexed_chats WHERE chat_id = ? AND chat_type = ?", key)
            .fetchone()
        ):
            return jsonify({"status": "done"})
        state = ctx.indexing_state.get(key, "idle")
        if state == "done":
            ctx.indexing_state.pop(key, None)
            state = "idle"
    return jsonify({"status": state})


@bp.route("/api/index/source-size")
def api_index_source_size():
    ctx = get_viewer_context()
    row = (
        ctx.get_cache().execute("SELECT value FROM sync_meta WHERE key = 'source_size'").fetchone()
    )
    size = int(row["value"]) if row and row["value"] else 0
    return jsonify({"bytes": size})


@bp.route("/api/index/progress")
def api_index_progress():
    ctx = get_viewer_context()
    with ctx.indexing_lock:
        state = dict(ctx.bulk_index_state)
    return jsonify(state)


@bp.route("/api/index/all", methods=["POST"])
def api_index_all():
    ctx = get_viewer_context()
    if ctx.source_type is None:
        return jsonify({"error": "no source database"}), 400
    with ctx.indexing_lock:
        if ctx.bulk_index_state["running"]:
            return jsonify({"error": "already running"})
        ctx.bulk_index_state["running"] = True
        ctx.bulk_index_state["indexed_msgs"] = 0
        ctx.bulk_index_state["total_msgs"] = 0
    threading.Thread(target=bg_index_all, args=(ctx,), daemon=True).start()
    return jsonify({"ok": True})


@bp.route("/api/index/clear", methods=["POST"])
def api_index_clear():
    ctx = get_viewer_context()
    with ctx.indexing_lock:
        if ctx.bulk_index_state["running"]:
            return jsonify({"error": "indexing in progress"}), 409
    clear_pending_fts_queue(ctx.indexing_lock, ctx.indexing_state)
    with ctx.cache_write_lock:
        cache = ctx.get_cache()
        _clear_fts_index(cache)
        cache.commit()
        cache.execute("VACUUM")
    return jsonify({"ok": True})


@bp.route("/api/index/optimize", methods=["POST"])
def api_index_optimize():
    ctx = get_viewer_context()
    with ctx.indexing_lock:
        if ctx.bulk_index_state["running"]:
            return jsonify({"error": "indexing in progress"}), 409
    cache_path = get_cache_db_path(ctx.output_root)
    wal_path = cache_path.with_name(cache_path.name + "-wal")

    def _calc_size():
        sz = cache_path.stat().st_size if cache_path.exists() else 0
        if wal_path.exists():
            sz += wal_path.stat().st_size
        return sz

    with ctx.cache_write_lock:
        size_before = _calc_size()
        c = ctx.get_cache()
        c.execute("INSERT INTO message_index_fts(message_index_fts) VALUES('optimize')")
        c.commit()
        c.execute("VACUUM")
        c.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        c.execute("PRAGMA optimize")
        size_after = _calc_size()
    return jsonify(
        {
            "ok": True,
            "size_before": size_before,
            "size_after": size_after,
            "reclaimed": max(0, size_before - size_after),
        }
    )


@bp.route("/api/preferences", methods=["GET"])
def api_preferences_get():
    ctx = get_viewer_context()
    rows = ctx.get_cache().execute("SELECT key, value FROM user_preferences").fetchall()
    prefs = {}
    for r in rows:
        k = r["key"]
        v = r["value"]
        if k in SECRET_PREF_KEYS and v:
            prefs[k] = MASKED_SECRET_PLACEHOLDER
        else:
            prefs[k] = v
    return jsonify(prefs)


@bp.route("/api/preferences", methods=["POST"])
def api_preferences_post():
    ctx = get_viewer_context()
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        return jsonify({"error": "JSON request body required"}), 400
    key = data.get("key", "")
    value = data.get("value", "")
    if key in VALID_PREF_VALUES:
        if value not in VALID_PREF_VALUES[key]:
            return jsonify({"error": f"invalid value for {key}"}), 400
    elif key in FREEFORM_PREF_KEYS:
        if not isinstance(value, str):
            value = str(value) if value is not None else ""
        value = value.strip()
        if key in URL_PREF_KEYS:
            err = validate_endpoint_url(value)
            if err:
                return jsonify({"error": err}), 400
        elif key == "vt_timeout" and value:
            try:
                t_val = int(value)
                if t_val < 5 or t_val > 3600:
                    return jsonify({"error": "vt_timeout must be between 5 and 3600"}), 400
                value = str(t_val)
            except ValueError:
                return jsonify({"error": "vt_timeout must be an integer"}), 400
        elif key in ("vt_schedule_start", "vt_schedule_end") and value:
            parts = value.split(":")
            if len(parts) != 2 or not all(p.isdigit() for p in parts):
                return jsonify({"error": f"{key} must be in HH:MM format"}), 400
            hh, mm = int(parts[0]), int(parts[1])
            if not (0 <= hh <= 23 and 0 <= mm <= 59):
                return jsonify({"error": f"{key} must be a valid 24-hour time (00:00-23:59)"}), 400
            value = f"{hh:02d}:{mm:02d}"
        elif key == "global_stats_hidden":
            if value:
                raw_ids = [p.strip() for p in value.split(",") if p.strip()]
                invalid_ids = [p for p in raw_ids if p not in GLOBAL_STATS_SECTION_IDS]
                if invalid_ids:
                    return jsonify(
                        {
                            "error": (
                                "global_stats_hidden contains unknown section ID(s): "
                                + ", ".join(sorted(set(invalid_ids)))
                            )
                        }
                    ), 400
                value = ",".join(sorted(set(raw_ids)))
        elif key == "vt_schedule_days":
            if value:
                raw_days = [p.strip() for p in value.split(",") if p.strip()]
                parsed_days: list[int] = []
                for p in raw_days:
                    if not p.isdigit() or not (0 <= int(p) <= 6):
                        return jsonify(
                            {"error": "vt_schedule_days must be comma-separated digits 0-6"}
                        ), 400
                    d_int = int(p)
                    if d_int not in parsed_days:
                        parsed_days.append(d_int)
                parsed_days.sort()
                value = ",".join(str(d) for d in parsed_days)
        elif key in SECRET_PREF_KEYS and value == MASKED_SECRET_PLACEHOLDER:
            return jsonify({"ok": True})
        elif key == "vt_replacements" and value:
            from ..transcriber import parse_replacement_rules

            try:
                parse_replacement_rules(value)
            except ValueError as e:
                return jsonify({"error": str(e)}), 400
    else:
        return jsonify({"error": "unknown preference key"}), 400

    with ctx.cache_write_lock:
        cache = ctx.get_cache()
        cache.execute(
            "INSERT OR REPLACE INTO user_preferences (key, value) VALUES (?, ?)",
            (key, value),
        )
        cache.commit()
    if key in (
        "vt_enabled",
        "vt_stt_url",
        "vt_schedule_enabled",
        "vt_schedule_start",
        "vt_schedule_end",
        "vt_schedule_days",
    ):
        ctx.vt_scheduler_wakeup.set()
    return jsonify({"ok": True})


@bp.route("/api/locales/<lang_code>", methods=["GET"])
def api_locale_get(lang_code: str):
    """Serve a UTF-8 locale dictionary JSON file by language code."""
    import json

    base = (lang_code or "").split("-")[0].lower()
    if base not in SUPPORTED_LANGUAGES:
        return jsonify({"error": f"unsupported language: {lang_code}"}), 404
    data = load_locale(base)
    return Response(
        json.dumps(data, ensure_ascii=False),
        mimetype="application/json; charset=utf-8",
    )
