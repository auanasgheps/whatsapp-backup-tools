"""SQLite cache transactions, FTS5 synchronization, dedup lookup, and disk path resolution."""

from __future__ import annotations

import sqlite3
import time
from collections.abc import Generator
from contextlib import contextmanager
from pathlib import Path
from typing import TYPE_CHECKING

from ..context import _discover_allowed_media_roots
from ..fts import delete_transcription_fts_entry

if TYPE_CHECKING:
    from ..context import ViewerContext


@contextmanager
def _locked_cache_tx(ctx: ViewerContext, cache_conn: sqlite3.Connection) -> Generator[None]:
    """Serialize write operations under ctx.cache_write_lock with commit/rollback."""
    with ctx.cache_write_lock:
        try:
            yield
            cache_conn.commit()
        except Exception:
            if cache_conn.in_transaction:
                cache_conn.rollback()
            raise


def sync_transcription_fts(
    cache_conn: sqlite3.Connection,
    msg_id: int,
    chat_id: str,
    chat_type: str,
    timestamp_ms: int,
    effective_text: str,
    was_fts_indexed: int,
    old_fts_text: str | None = None,
) -> tuple[int, str | None]:
    """Update a single transcription's FTS5 entry directly without rebuilding the index."""
    new_text = effective_text.strip()
    if was_fts_indexed:
        old_text = (old_fts_text or "").strip()
        if new_text and old_text == new_text:
            exists = cache_conn.execute(
                "SELECT 1 FROM message_index_fts WHERE rowid = ?",
                (msg_id,),
            ).fetchone()
            if exists is not None:
                return 1, new_text
        delete_transcription_fts_entry(cache_conn, msg_id, old_text)

    if not new_text:
        return 0, None
    existing_fts = cache_conn.execute(
        "SELECT 1 FROM message_index_fts WHERE rowid = ?",
        (msg_id,),
    ).fetchone()
    if existing_fts is not None:
        return 0, None
    cache_conn.execute(
        "INSERT OR IGNORE INTO message_index (rowid, chat_id, chat_type, timestamp_ms) "
        "VALUES (?, ?, ?, ?)",
        (msg_id, chat_id, chat_type, timestamp_ms),
    )
    cache_conn.execute(
        "INSERT INTO message_index_fts (rowid, text_body) VALUES (?, ?)",
        (msg_id, new_text),
    )
    return 1, new_text


def resolve_audio_disk_path(
    output_root: Path,
    archive_path: str,
    allowed_roots: list[Path] | None = None,
) -> Path | None:
    """Resolve an archive_path relative to output_root safely, returning Path if it exists."""
    if not archive_path or "\x00" in archive_path:
        return None
    norm = archive_path.replace("\\", "/").lstrip("/")
    parts = [p for p in norm.split("/") if p]
    if not parts or ".." in parts or "." in parts:
        return None
    try:
        candidate = (output_root / norm).resolve()
        roots = (
            allowed_roots
            if allowed_roots is not None
            else _discover_allowed_media_roots(output_root)
        )
        if not any(candidate.is_relative_to(r) for r in roots):
            return None
    except (OSError, ValueError):
        return None
    return candidate if candidate.is_file() else None


def find_dedup_transcription(
    cache_conn: sqlite3.Connection,
    archive_path: str,
    stt_model: str,
    language: str,
) -> sqlite3.Row | None:
    """Find an existing completed transcription matching archive_path + (stt_model, language)."""
    if not archive_path:
        return None
    return cache_conn.execute(
        """
        SELECT raw_text, cleaned_text, raw_words_json, clean_words_json,
               timing_kind, language, stt_model, cleanup_model
        FROM voice_transcriptions
        WHERE archive_path = ?
          AND status = 'done'
          AND COALESCE(stt_model, '') = ?
          AND COALESCE(language, '') = ?
        LIMIT 1
        """,
        (archive_path, stt_model, language),
    ).fetchone()


def save_transcription_row(
    cache_conn: sqlite3.Connection,
    *,
    msg_id: int,
    chat_id: str,
    chat_type: str,
    archive_path: str,
    raw_text: str,
    cleaned_text: str | None,
    raw_words_json: str | None,
    clean_words_json: str | None,
    timing_kind: str,
    language: str,
    stt_model: str,
    cleanup_model: str | None,
    status: str,
    error_msg: str | None,
    fts_indexed: int,
    fts_text: str | None,
) -> None:
    """Persist a voice_transcriptions row inside the caller's transaction."""
    now = int(time.time())
    existing = cache_conn.execute(
        "SELECT created_at FROM voice_transcriptions WHERE msg_id = ? AND chat_id = ? AND chat_type = ?",
        (msg_id, chat_id, chat_type),
    ).fetchone()
    created_at = int(existing["created_at"]) if existing else now
    cache_conn.execute(
        """
        INSERT INTO voice_transcriptions (
            msg_id, chat_id, chat_type, archive_path, raw_text, cleaned_text,
            raw_words_json, clean_words_json, timing_kind, language, stt_model,
            cleanup_model, status, error_msg, fts_indexed, fts_text, created_at, updated_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(msg_id, chat_id, chat_type) DO UPDATE SET
            archive_path = excluded.archive_path,
            raw_text = excluded.raw_text,
            cleaned_text = excluded.cleaned_text,
            raw_words_json = excluded.raw_words_json,
            clean_words_json = excluded.clean_words_json,
            timing_kind = excluded.timing_kind,
            language = excluded.language,
            stt_model = excluded.stt_model,
            cleanup_model = excluded.cleanup_model,
            status = excluded.status,
            error_msg = excluded.error_msg,
            fts_indexed = excluded.fts_indexed,
            fts_text = excluded.fts_text,
            updated_at = excluded.updated_at
        """,
        (
            msg_id,
            chat_id,
            chat_type,
            archive_path,
            raw_text,
            cleaned_text,
            raw_words_json,
            clean_words_json,
            timing_kind,
            language,
            stt_model,
            cleanup_model,
            status,
            error_msg,
            fts_indexed,
            fts_text,
            created_at,
            now,
        ),
    )
