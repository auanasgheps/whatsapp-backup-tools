"""Endpoint connection testing and per-chat voice transcription preferences routes."""

from __future__ import annotations

from flask import jsonify, request

from ...context import get_viewer_context
from ...db_cache import MASKED_SECRET_PLACEHOLDER, VALID_PREF_VALUES
from ...transcriber import (
    get_chat_vt_prefs,
    get_vt_config,
    is_summarizable_transcript,
    parse_replacement_rules,
    resolve_audio_disk_path,
    test_endpoint_connection,
)
from ...transcription_scheduler import is_within_schedule_window
from ._common import (
    _fetch_chat_voice_notes,
    _parse_json_body,
    _same_endpoint_origin,
    bp,
)


@bp.route("/api/transcribe/test", methods=["POST"])
def api_transcribe_test():
    """Test connectivity and model availability for a configured STT or LLM endpoint."""
    ctx = get_viewer_context()
    data, err_resp = _parse_json_body()
    if err_resp is not None or data is None:
        return err_resp
    kind = str(data.get("kind") or "stt").strip().lower()
    url = str(data.get("url") or "").strip()
    api_key = str(data.get("api_key") or "").strip()
    if api_key == MASKED_SECRET_PLACEHOLDER:
        pref_key = "vt_stt_api_key" if kind == "stt" else "vt_llm_api_key"
        url_pref_key = "vt_stt_url" if kind == "stt" else "vt_llm_url"
        cache = ctx.get_cache()
        saved_url_row = cache.execute(
            "SELECT value FROM user_preferences WHERE key = ?", (url_pref_key,)
        ).fetchone()
        saved_url = str(saved_url_row["value"] or "") if saved_url_row else ""
        if not _same_endpoint_origin(url, saved_url):
            return (
                jsonify(
                    {
                        "ok": False,
                        "error": "Please re-enter your API key when testing a different server URL",
                    }
                ),
                400,
            )
        row = cache.execute(
            "SELECT value FROM user_preferences WHERE key = ?", (pref_key,)
        ).fetchone()
        api_key = str(row["value"] or "") if row else ""
    model = str(data.get("model") or "").strip()
    result = test_endpoint_connection(kind, url, api_key, model)
    status_code = 200 if result.get("ok") else 400
    return jsonify(result), status_code


@bp.route("/api/transcribe/chat-prefs", methods=["GET"])
def api_transcribe_chat_prefs_get():
    """Return per-chat transcription preferences, voice-note counts, and schedule info."""
    ctx = get_viewer_context()
    chat_id = str(request.args.get("chat_id") or "").strip()
    chat_type = str(request.args.get("chat_type") or "").strip()
    if not chat_id or not chat_type:
        return jsonify({"error": "chat_id and chat_type are required"}), 400

    cache = ctx.get_cache()
    prefs = get_chat_vt_prefs(cache, chat_id, chat_type)
    cfg = get_vt_config(cache)
    all_items = _fetch_chat_voice_notes(ctx, chat_id, chat_type)

    vt_rows = cache.execute(
        "SELECT msg_id, status, raw_text, cleaned_text FROM voice_transcriptions "
        "WHERE chat_id = ? AND chat_type = ?",
        (chat_id, chat_type),
    ).fetchall()
    done_ids = {int(r["msg_id"]) for r in vt_rows if r["status"] == "done"}
    failed_ids = {int(r["msg_id"]) for r in vt_rows if r["status"] == "error"}
    uncleaned_count = sum(
        1
        for r in vt_rows
        if r["status"] == "done"
        and is_summarizable_transcript(r["raw_text"] or "")
        and not (r["cleaned_text"] or "").strip()
    )

    done_count = 0
    pending_count = 0
    failed_count = 0
    missing_count = 0
    for it in all_items:
        mid = int(it["msg_id"])
        if mid in done_ids:
            done_count += 1
        elif (
            resolve_audio_disk_path(ctx.output_root, it["archive_path"], ctx.allowed_media_roots)
            is not None
        ):
            pending_count += 1
            if mid in failed_ids:
                failed_count += 1
        else:
            missing_count += 1

    archived_count = done_count + pending_count

    return jsonify(
        {
            "auto_cleanup": prefs["auto_cleanup"],
            "auto_transcribe": prefs["auto_transcribe"],
            "language": prefs["language"] or "",
            "prompt": prefs["prompt"] or "",
            "replacements": prefs["replacements"] or "",
            "summary": {
                "total": len(all_items),
                "archived": archived_count,
                "done": done_count,
                "pending": pending_count,
                "failed": failed_count,
                "missing": missing_count,
                "uncleaned": uncleaned_count,
            },
            "schedule": {
                "enabled": cfg["schedule_enabled"],
                "start": cfg["schedule_start"],
                "end": cfg["schedule_end"],
                "days": cfg["schedule_days"],
                "in_window": is_within_schedule_window(cfg),
            },
        }
    )


@bp.route("/api/transcribe/chat-prefs", methods=["POST"])
def api_transcribe_chat_prefs_post():
    """Update per-chat transcription preferences and validate replacement rules."""
    ctx = get_viewer_context()
    data, err_resp = _parse_json_body()
    if err_resp is not None or data is None:
        return err_resp
    chat_id = str(data.get("chat_id") or "").strip()
    chat_type = str(data.get("chat_type") or "").strip()
    if not chat_id or not chat_type:
        return jsonify({"error": "chat_id and chat_type are required"}), 400
    if chat_type not in ("contact", "group"):
        return jsonify({"error": "chat_type must be 'contact' or 'group'"}), 400

    cache = ctx.get_cache()
    existing = get_chat_vt_prefs(cache, chat_id, chat_type)

    auto_cleanup = (
        (1 if data.get("auto_cleanup") else 0)
        if "auto_cleanup" in data
        else (1 if existing["auto_cleanup"] else 0)
    )
    auto_transcribe = (
        (1 if data.get("auto_transcribe") else 0)
        if "auto_transcribe" in data
        else (1 if existing["auto_transcribe"] else 0)
    )
    if "language" in data:
        raw_language = data.get("language")
        if raw_language is not None and not isinstance(raw_language, str):
            return jsonify({"error": "language must be a string"}), 400
        language = (raw_language or "").strip() or None
        if language is not None and language not in VALID_PREF_VALUES["vt_language"]:
            return jsonify({"error": f"Invalid language: {language}"}), 400
    else:
        language = existing["language"]
    if "prompt" in data:
        raw_prompt = data.get("prompt")
        if raw_prompt is not None and not isinstance(raw_prompt, str):
            return jsonify({"error": "prompt must be a string"}), 400
        prompt = (raw_prompt or "").strip() or None
    else:
        prompt = existing["prompt"]
    if "replacements" in data:
        raw_replacements = data.get("replacements")
        if raw_replacements is not None and not isinstance(raw_replacements, str):
            return jsonify({"error": "replacements must be a string"}), 400
        replacements = (raw_replacements or "").strip() or None
        if replacements is not None:
            try:
                parse_replacement_rules(replacements)
            except ValueError as e:
                return jsonify({"error": str(e)}), 400
    else:
        replacements = existing["replacements"]

    with ctx.cache_write_lock:
        cache = ctx.get_cache()
        cache.execute(
            """
            INSERT INTO chat_transcription_prefs (
                chat_id, chat_type, auto_cleanup, auto_transcribe, language, prompt, replacements
            )
            VALUES (?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(chat_id, chat_type) DO UPDATE SET
                auto_cleanup = excluded.auto_cleanup,
                auto_transcribe = excluded.auto_transcribe,
                language = excluded.language,
                prompt = excluded.prompt,
                replacements = excluded.replacements
            """,
            (chat_id, chat_type, auto_cleanup, auto_transcribe, language, prompt, replacements),
        )
        cache.commit()

    if auto_transcribe:
        ctx.vt_scheduler_wakeup.set()
    return jsonify({"ok": True})
