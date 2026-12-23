"""Single-message transcription and Stage 2 AI summary orchestrators."""

from __future__ import annotations

import json
import sqlite3
import time
from collections.abc import Callable
from typing import TYPE_CHECKING, Any

from ..fts import effective_transcription_text, resolve_old_transcription_fts_text
from .cleanup import (
    _apply_rules_or_raise,
    _load_effective_replacement_rules,
    align_cleaned_words,
    call_llm_cleanup,
    is_summarizable_transcript,
)
from .config import TranscriptionError, get_chat_vt_prefs, get_vt_config
from .store import (
    _locked_cache_tx,
    find_dedup_transcription,
    resolve_audio_disk_path,
    save_transcription_row,
    sync_transcription_fts,
)
from .stt_client import call_stt_api

if TYPE_CHECKING:
    from ..context import ViewerContext


def _transcribe_single_core(
    ctx: ViewerContext,
    cache_conn: sqlite3.Connection,
    *,
    msg_id: int,
    chat_id: str,
    chat_type: str,
    archive_path: str,
    timestamp_ms: int,
    overwrite: bool,
    stream: bool,
    on_stage1_text: Callable[[str], None] | None,
    on_stage2_start: Callable[[], None] | None,
) -> dict[str, Any]:
    """Transcribe a single message and return the persisted row dict."""
    cfg = get_vt_config(cache_conn)
    if not cfg["enabled"]:
        raise TranscriptionError("Voice transcription is disabled in Settings")
    if not cfg["stt_url"]:
        raise TranscriptionError("STT Server URL is not configured in Settings")

    existing = cache_conn.execute(
        "SELECT * FROM voice_transcriptions WHERE msg_id = ? AND chat_id = ? AND chat_type = ?",
        (msg_id, chat_id, chat_type),
    ).fetchone()
    if existing and existing["status"] == "done" and not overwrite:
        return dict(existing)

    chat_prefs = get_chat_vt_prefs(cache_conn, chat_id, chat_type)
    eff_lang = chat_prefs["language"] or cfg["language"] or "auto"
    eff_prompt = chat_prefs["prompt"] or cfg["prompt"] or ""
    eff_model = cfg["stt_model"] or "whisper-1"
    eff_rules = _load_effective_replacement_rules(cfg, chat_prefs)

    disk_path = resolve_audio_disk_path(ctx.output_root, archive_path, ctx.allowed_media_roots)
    if disk_path is None:
        raise TranscriptionError("Audio file is missing on disk")

    dedup = (
        None
        if (overwrite or chat_prefs["replacements"])
        else find_dedup_transcription(cache_conn, archive_path, eff_model, eff_lang)
    )
    words: list[dict[str, Any]] = []
    if dedup is not None:
        raw_text = dedup["raw_text"]
        raw_words_json = dedup["raw_words_json"]
        timing_kind = dedup["timing_kind"]
        cleaned_text = dedup["cleaned_text"]
        clean_words_json = dedup["clean_words_json"]
        cleanup_model = dedup["cleanup_model"]
        if raw_words_json:
            try:
                words = json.loads(raw_words_json)
            except json.JSONDecodeError:
                words = []
        if raw_text and eff_rules:
            replaced = _apply_rules_or_raise(raw_text, eff_rules)
            if replaced != raw_text:
                raw_text = replaced
                if timing_kind in ("word", "segment") and words:
                    words = align_cleaned_words(words, raw_text)
                    raw_words_json = json.dumps(words, ensure_ascii=False, separators=(",", ":"))
                cleaned_text = None
                clean_words_json = None
                cleanup_model = None
    else:
        stt_kwargs: dict[str, Any] = {"convert_wav": cfg["convert_wav"]}
        if stream and cfg["stream_enabled"]:
            stt_kwargs["stream"] = True
            stt_kwargs["on_text_chunk"] = on_stage1_text
        raw_text, words, timing_kind = call_stt_api(
            disk_path,
            cfg["stt_url"],
            cfg["stt_api_key"],
            eff_model,
            eff_lang,
            eff_prompt,
            cfg["timeout"],
            **stt_kwargs,
        )
        if raw_text and eff_rules:
            replaced = _apply_rules_or_raise(raw_text, eff_rules)
            if replaced != raw_text:
                raw_text = replaced
                if timing_kind in ("word", "segment") and words:
                    words = align_cleaned_words(words, raw_text)
        raw_words_json = json.dumps(words, ensure_ascii=False, separators=(",", ":"))
        cleaned_text = None
        clean_words_json = None
        cleanup_model = None

    if (
        raw_text
        and not cleaned_text
        and is_summarizable_transcript(raw_text)
        and cfg["cleanup_enabled"]
        and chat_prefs["auto_cleanup"]
        and cfg["llm_url"]
        and cfg["llm_model"]
    ):
        if on_stage2_start is not None:
            on_stage2_start()
        try:
            cleaned_text = call_llm_cleanup(
                raw_text,
                cfg["llm_url"],
                cfg["llm_api_key"],
                cfg["llm_model"],
                cfg["timeout"],
                raw_words=words,
            )
            if cleaned_text and eff_rules:
                cleaned_text = _apply_rules_or_raise(cleaned_text, eff_rules)
            clean_words_json = "[]"
            cleanup_model = cfg["llm_model"]
        except TranscriptionError:
            cleaned_text = None
            clean_words_json = None
            cleanup_model = None

    effective_text = effective_transcription_text(raw_text, cleaned_text)
    with _locked_cache_tx(ctx, cache_conn):
        cur_row = cache_conn.execute(
            "SELECT fts_indexed, fts_text, raw_text, cleaned_text FROM voice_transcriptions "
            "WHERE msg_id = ? AND chat_id = ? AND chat_type = ?",
            (msg_id, chat_id, chat_type),
        ).fetchone()
        was_fts = int(cur_row["fts_indexed"]) if cur_row else 0
        old_fts_text = resolve_old_transcription_fts_text(cur_row)
        new_fts, new_fts_text = sync_transcription_fts(
            cache_conn,
            msg_id,
            chat_id,
            chat_type,
            timestamp_ms,
            effective_text,
            was_fts,
            old_fts_text,
        )
        save_transcription_row(
            cache_conn,
            msg_id=msg_id,
            chat_id=chat_id,
            chat_type=chat_type,
            archive_path=archive_path,
            raw_text=raw_text,
            cleaned_text=cleaned_text,
            raw_words_json=raw_words_json,
            clean_words_json=clean_words_json,
            timing_kind=timing_kind,
            language=eff_lang,
            stt_model=eff_model,
            cleanup_model=cleanup_model,
            status="done",
            error_msg=None,
            fts_indexed=new_fts,
            fts_text=new_fts_text,
        )

    row = cache_conn.execute(
        "SELECT * FROM voice_transcriptions WHERE msg_id = ? AND chat_id = ? AND chat_type = ?",
        (msg_id, chat_id, chat_type),
    ).fetchone()
    return dict(row) if row else {}


def transcribe_single_message(
    ctx: ViewerContext,
    cache_conn: sqlite3.Connection,
    *,
    msg_id: int,
    chat_id: str,
    chat_type: str,
    archive_path: str,
    timestamp_ms: int,
    overwrite: bool = False,
    stream: bool = False,
    on_stage1_text: Callable[[str], None] | None = None,
    on_stage2_start: Callable[[], None] | None = None,
) -> dict[str, Any]:
    """Transcribe a single message (Stage 1 STT + optional per-chat auto-summary)."""
    return _transcribe_single_core(
        ctx,
        cache_conn,
        msg_id=msg_id,
        chat_id=chat_id,
        chat_type=chat_type,
        archive_path=archive_path,
        timestamp_ms=timestamp_ms,
        overwrite=overwrite,
        stream=stream,
        on_stage1_text=on_stage1_text,
        on_stage2_start=on_stage2_start,
    )


def _cleanup_single_core(
    ctx: ViewerContext,
    cache_conn: sqlite3.Connection,
    *,
    msg_id: int,
    chat_id: str,
    chat_type: str,
    timestamp_ms: int,
) -> dict[str, Any]:
    """Run Stage 2 AI summary on a single message and return the persisted row dict."""
    cfg = get_vt_config(cache_conn)
    if not cfg["cleanup_enabled"]:
        raise TranscriptionError("AI summary is disabled in Settings")
    if not cfg["llm_url"] or not cfg["llm_model"]:
        raise TranscriptionError("Summary LLM URL and model must be configured in Settings")

    existing = cache_conn.execute(
        "SELECT * FROM voice_transcriptions WHERE msg_id = ? AND chat_id = ? AND chat_type = ?",
        (msg_id, chat_id, chat_type),
    ).fetchone()
    if existing is None or existing["status"] != "done":
        raise TranscriptionError("No completed transcription found for this message")
    raw_text = existing["raw_text"] or ""
    if not raw_text.strip():
        raise TranscriptionError("Transcript is empty (no speech detected)")
    if not is_summarizable_transcript(raw_text):
        raise TranscriptionError("Transcript is too short to summarize")

    raw_words: list[dict[str, Any]] = []
    if existing["raw_words_json"]:
        try:
            raw_words = json.loads(existing["raw_words_json"])
        except json.JSONDecodeError:
            raw_words = []

    chat_prefs = get_chat_vt_prefs(cache_conn, chat_id, chat_type)
    eff_rules = _load_effective_replacement_rules(cfg, chat_prefs)

    cleaned_text = call_llm_cleanup(
        raw_text,
        cfg["llm_url"],
        cfg["llm_api_key"],
        cfg["llm_model"],
        cfg["timeout"],
        raw_words=raw_words,
    )
    if cleaned_text and eff_rules:
        cleaned_text = _apply_rules_or_raise(cleaned_text, eff_rules)
    clean_words_json = "[]"

    effective_text = effective_transcription_text(raw_text, cleaned_text)
    with _locked_cache_tx(ctx, cache_conn):
        cur_row = cache_conn.execute(
            "SELECT fts_indexed, fts_text, raw_text, cleaned_text FROM voice_transcriptions "
            "WHERE msg_id = ? AND chat_id = ? AND chat_type = ?",
            (msg_id, chat_id, chat_type),
        ).fetchone()
        if cur_row is None:
            raise TranscriptionError("Transcription was deleted while summarizing")
        was_fts = int(cur_row["fts_indexed"])
        old_fts_text = resolve_old_transcription_fts_text(cur_row)
        new_fts, new_fts_text = sync_transcription_fts(
            cache_conn,
            msg_id,
            chat_id,
            chat_type,
            timestamp_ms,
            effective_text,
            was_fts,
            old_fts_text,
        )
        cache_conn.execute(
            """
            UPDATE voice_transcriptions
            SET cleaned_text = ?, clean_words_json = ?, cleanup_model = ?,
                fts_indexed = ?, fts_text = ?, updated_at = ?
            WHERE msg_id = ? AND chat_id = ? AND chat_type = ?
            """,
            (
                cleaned_text,
                clean_words_json,
                cfg["llm_model"],
                new_fts,
                new_fts_text,
                int(time.time()),
                msg_id,
                chat_id,
                chat_type,
            ),
        )

    row = cache_conn.execute(
        "SELECT * FROM voice_transcriptions WHERE msg_id = ? AND chat_id = ? AND chat_type = ?",
        (msg_id, chat_id, chat_type),
    ).fetchone()
    return dict(row) if row else {}


def cleanup_single_message(
    ctx: ViewerContext,
    cache_conn: sqlite3.Connection,
    *,
    msg_id: int,
    chat_id: str,
    chat_type: str,
    timestamp_ms: int,
) -> dict[str, Any]:
    """Run Stage 2 AI summary on an existing voice transcription."""
    return _cleanup_single_core(
        ctx,
        cache_conn,
        msg_id=msg_id,
        chat_id=chat_id,
        chat_type=chat_type,
        timestamp_ms=timestamp_ms,
    )
