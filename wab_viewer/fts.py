"""Full-text search (FTS5) indexing workers and chat stream builders."""

from __future__ import annotations

import contextlib
import sqlite3
import threading
import traceback
from pathlib import Path
from typing import TYPE_CHECKING

from shared.db import open_readonly_sqlite

from .db_cache import _ensure_jid_map_resolved, _find_ios_db, get_cache_db_path
from .preserved import _detect_preserved_db
from .protobuf import _parse_ios_poll_blob
from .queries.sql_builder import (
    _ANDROID_HD_DEDUP_CLAUSE,
    _IOS_HD_DEDUP_CLAUSE,
    _check_android_hd_association,
    _check_ios_hd_association,
    _clean_user_sql,
    _resolve_android_chat_filter,
)

if TYPE_CHECKING:
    from .context import ViewerContext


_ANDROID_SYSTEM_TYPES = frozenset({7})
_IOS_SYSTEM_TYPES = frozenset({6, 10})
_ANDROID_DELETED_TYPES = frozenset({15, 64})
_IOS_DELETED_TYPES = frozenset({14})
_ANDROID_MEDIA_TYPES = frozenset({1, 2, 3, 4, 5, 9, 13, 14, 16, 20, 28, 42, 43, 81, 82})
_IOS_MEDIA_TYPES = frozenset({1, 2, 3, 4, 5, 8, 11, 15, 16, 38, 39, 54})


def _is_metadata_stub(text_body: str) -> bool:
    """Return True when system message text is opaque metadata rather than readable text."""
    return (
        "@lid" in text_body
        or text_body.startswith("{")
        or text_body.isdigit()
        or text_body in ("true", "false")
    )


def _index_preserved_rows(
    rows: list[sqlite3.Row],
    cache_conn: sqlite3.Connection,
    on_progress,
) -> None:
    idx_batch = []
    fts_batch = []
    for r in rows:
        rowid = -int(r["rowid"])
        text_body = r["text_body"] or ""
        is_media = bool(r["archive_path"] or r["media_type"] not in ("text", "service"))
        if not text_body and not is_media:
            continue
        idx_batch.append((rowid, r["chat_id"], r["chat_type"], r["timestamp_ms"]))
        if text_body:
            fts_batch.append((rowid, text_body))
    if idx_batch:
        cache_conn.executemany(
            "INSERT OR IGNORE INTO message_index (rowid, chat_id, chat_type, timestamp_ms) VALUES (?, ?, ?, ?)",
            idx_batch,
        )
    if fts_batch:
        cache_conn.executemany(
            "INSERT OR IGNORE INTO message_index_fts (rowid, text_body) VALUES (?, ?)",
            fts_batch,
        )
    if on_progress and idx_batch:
        on_progress(len(idx_batch))


def _fts_preserved_chat(
    pres_conn: sqlite3.Connection,
    cache_conn: sqlite3.Connection,
    chat_id: str,
    chat_type: str,
    on_progress,
) -> None:
    rows = pres_conn.execute(
        """
        SELECT rowid, chat_id, chat_type, timestamp_ms, text_body, media_type, archive_path
        FROM preserved_messages
        WHERE chat_id = ? AND chat_type = ?
        """,
        (chat_id, chat_type),
    ).fetchall()
    _index_preserved_rows(rows, cache_conn, on_progress)


def _stream_fts_rows(
    cursor,
    cache_conn: sqlite3.Connection,
    chunk_size: int = 2000,
    on_progress=None,
    source_type: str = "ios",
):
    if source_type == "android":
        system_types = _ANDROID_SYSTEM_TYPES
        deleted_types = _ANDROID_DELETED_TYPES
        media_types = _ANDROID_MEDIA_TYPES
        poll_type = 66
    else:
        system_types = _IOS_SYSTEM_TYPES
        deleted_types = _IOS_DELETED_TYPES
        media_types = _IOS_MEDIA_TYPES
        poll_type = 46

    idx_sql = """
        INSERT OR IGNORE INTO message_index (rowid, chat_id, chat_type, timestamp_ms)
        VALUES (?, ?, ?, ?)
    """
    fts_sql = """
        INSERT OR IGNORE INTO message_index_fts (rowid, text_body)
        VALUES (?, ?)
    """
    idx_batch = []
    fts_batch = []
    for row in cursor:
        text_body = row["text_body"] or ""
        msg_type = row["message_type"]
        if msg_type in deleted_types:
            continue
        if msg_type in system_types and _is_metadata_stub(text_body):
            continue
        if source_type != "android" and msg_type == 46:
            receipt = row["poll_receipt_info"] if "poll_receipt_info" in row.keys() else None
            if receipt:
                parsed_poll = _parse_ios_poll_blob(bytes(receipt))
                if parsed_poll:
                    opts_text = " ".join(parsed_poll["options"])
                    q = parsed_poll.get("question") or text_body
                    text_body = f"{q} {opts_text}".strip()
        is_media = (
            msg_type is not None
            and msg_type != 0
            and msg_type != poll_type
            and (row["media_file"] is not None or msg_type in media_types)
        )
        if not text_body and not is_media:
            continue
        idx_batch.append((row["rowid"], row["chat_id"], row["chat_type"], row["timestamp_ms"]))
        if text_body:
            fts_batch.append((row["rowid"], text_body))
        if len(idx_batch) >= chunk_size:
            cache_conn.executemany(idx_sql, idx_batch)
            if fts_batch:
                cache_conn.executemany(fts_sql, fts_batch)
            if on_progress:
                on_progress(len(idx_batch))
            idx_batch.clear()
            fts_batch.clear()
    if idx_batch:
        cache_conn.executemany(idx_sql, idx_batch)
        if fts_batch:
            cache_conn.executemany(fts_sql, fts_batch)
        if on_progress:
            on_progress(len(idx_batch))


def effective_transcription_text(raw_text: str | None, cleaned_text: str | None) -> str:
    """Return the normalized transcript text indexed into FTS5 (raw + distinct summary)."""
    raw = (raw_text or "").strip()
    clean = (cleaned_text or "").strip()
    if raw and clean and clean != raw:
        return f"{raw}\n{clean}"
    return raw or clean


def resolve_old_transcription_fts_text(row: sqlite3.Row | None) -> str | None:
    """Return the previously indexed FTS5 text for a voice_transcriptions row."""
    if row is None:
        return None
    if row["fts_text"] is not None:
        return str(row["fts_text"]).strip()
    return effective_transcription_text(row["raw_text"], row["cleaned_text"])


def delete_transcription_fts_entry(
    cache_conn: sqlite3.Connection,
    msg_id: int,
    old_text: str | None,
) -> None:
    """Remove a single transcription's text from contentless FTS5 without rebuilding."""
    text = (old_text or "").strip()
    if not text:
        return
    exists = cache_conn.execute(
        "SELECT 1 FROM message_index_fts WHERE rowid = ?",
        (msg_id,),
    ).fetchone()
    if exists is None:
        return
    cache_conn.execute(
        "INSERT INTO message_index_fts(message_index_fts, rowid, text_body) VALUES('delete', ?, ?)",
        (msg_id, text),
    )


def _clear_fts_index(cache_conn: sqlite3.Connection):
    cache_conn.execute("DELETE FROM message_index")
    cache_conn.execute("DROP TABLE IF EXISTS message_index_fts")
    cache_conn.execute(
        "CREATE VIRTUAL TABLE IF NOT EXISTS message_index_fts USING fts5(\n"
        "    text_body,\n"
        "    content=''\n"
        ")"
    )
    cache_conn.execute("DELETE FROM indexed_chats")
    try:
        cache_conn.execute("UPDATE voice_transcriptions SET fts_indexed = 0, fts_text = NULL")
    except sqlite3.OperationalError:
        pass
    cache_conn.execute("DELETE FROM sync_meta WHERE key = 'fts_needs_rebuild'")
    cache_conn.commit()


def _fts_android_chat(
    wa_conn: sqlite3.Connection,
    cache_conn: sqlite3.Connection,
    chat_id: str,
    chat_type: str,
    on_progress,
    hd_clause: str,
):
    _ensure_jid_map_resolved(wa_conn, None)
    chat_pred, chat_params = _resolve_android_chat_filter(wa_conn, chat_id, chat_type, {})
    has_poll_opt = wa_conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='message_poll_option'"
    ).fetchone()
    poll_opt_sql = (
        " || ' ' || COALESCE((SELECT GROUP_CONCAT(option_name, ' ') FROM message_poll_option WHERE message_row_id = m._id), '')"
        if has_poll_opt
        else ""
    )

    has_loc = bool(
        wa_conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='message_location'"
        ).fetchone()
    )
    loc_join = "LEFT JOIN message_location ml ON ml.message_row_id = m._id" if has_loc else ""
    loc_text = (
        "WHEN m.message_type IN (5, 16) THEN COALESCE("
        "NULLIF(m.text_data, ''), "
        "NULLIF(TRIM(COALESCE(ml.place_name, '') || ' ' || COALESCE(ml.place_address, '')), ''), "
        "ml.place_name, "
        "ml.place_address)"
        if has_loc
        else ""
    )

    cursor = wa_conn.execute(
        f"""
        SELECT
            m._id                                                    AS rowid,
            ?                                                        AS chat_id,
            ?                                                        AS chat_type,
            COALESCE(m.timestamp, 0)                                AS timestamp_ms,
            COALESCE(
                CASE WHEN m.message_type = 66 THEN m.text_data {poll_opt_sql}
                     {loc_text}
                     ELSE m.text_data
                END,
                ''
            )                                                        AS text_body,
            m.message_type,
            mm.file_path                                            AS media_file
        FROM message m
        LEFT JOIN message_media mm ON mm.message_row_id = m._id
        {loc_join}
        WHERE {chat_pred}
        {hd_clause}
        ORDER BY m.timestamp ASC
    """,
        [chat_id, chat_type] + chat_params,
    )
    _stream_fts_rows(cursor, cache_conn, on_progress=on_progress, source_type="android")


def _fts_ios_chat(
    wa_conn: sqlite3.Connection,
    cache_conn: sqlite3.Connection,
    chat_id: str,
    on_progress,
    hd_clause: str,
):
    mi_cols = {row[1] for row in wa_conn.execute("PRAGMA table_info(ZWAMEDIAITEM)").fetchall()}
    vcard_name_col = "mi.ZVCARDNAME" if "ZVCARDNAME" in mi_cols else "NULL"
    has_msg_info = wa_conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='ZWAMESSAGEINFO'"
    ).fetchone()
    msg_info_join = (
        "LEFT JOIN ZWAMESSAGEINFO mi_info ON mi_info.ZMESSAGE = m.Z_PK" if has_msg_info else ""
    )
    poll_receipt_col = (
        "mi_info.ZRECEIPTINFO AS poll_receipt_info,"
        if has_msg_info
        else "NULL AS poll_receipt_info,"
    )
    sql = f"""
        SELECT
            m.Z_PK                                                      AS rowid,
            CAST(m.ZCHATSESSION AS TEXT)                               AS chat_id,
            CASE WHEN cs.ZGROUPINFO IS NOT NULL THEN 'group'
                 ELSE 'contact' END                                     AS chat_type,
            CAST((m.ZMESSAGEDATE + 978307200) * 1000 AS INTEGER)       AS timestamp_ms,
            COALESCE(
                CASE WHEN m.ZMESSAGETYPE = 4 THEN {vcard_name_col}
                     WHEN m.ZMESSAGETYPE IN (5, 16) THEN COALESCE(NULLIF(mi.ZTITLE, '') || ' ' || NULLIF(m.ZTEXT, ''), mi.ZTITLE, m.ZTEXT)
                     ELSE m.ZTEXT
                END,
                ''
            ) AS text_body,
            {poll_receipt_col}
            m.ZMESSAGETYPE                                              AS message_type,
            mi.ZMEDIALOCALPATH                                          AS media_file
        FROM ZWAMESSAGE m
        LEFT JOIN ZWACHATSESSION cs ON cs.Z_PK = m.ZCHATSESSION
        LEFT JOIN ZWAMEDIAITEM mi ON mi.Z_PK = m.ZMEDIAITEM
        {msg_info_join}
        WHERE CAST(m.ZCHATSESSION AS TEXT) = ?
          {hd_clause}
        ORDER BY m.ZMESSAGEDATE ASC
    """
    cursor = wa_conn.execute(sql, (chat_id,))
    _stream_fts_rows(cursor, cache_conn, on_progress=on_progress, source_type="ios")


def _fts_voice_transcriptions_chat(
    cache_conn: sqlite3.Connection,
    chat_id: str,
    chat_type: str,
) -> None:
    """Re-index saved voice_transcriptions for a chat into message_index_fts."""
    has_vt = cache_conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='voice_transcriptions'"
    ).fetchone()
    if not has_vt:
        return
    # Acquire write lock before reading so concurrent transcript deletes/updates
    # cannot commit between SELECT and INSERT into contentless FTS5.
    started_tx = False
    if not cache_conn.in_transaction:
        cache_conn.execute("BEGIN IMMEDIATE")
        started_tx = True
    try:
        rows = cache_conn.execute(
            """
            SELECT msg_id, raw_text, cleaned_text
            FROM voice_transcriptions
            WHERE chat_id = ? AND chat_type = ? AND status = 'done' AND fts_indexed = 0
            """,
            (chat_id, chat_type),
        ).fetchall()
        for r in rows:
            eff_text = effective_transcription_text(r["raw_text"], r["cleaned_text"])
            if not eff_text:
                continue
            mid = int(r["msg_id"])
            existing_fts = cache_conn.execute(
                "SELECT 1 FROM message_index_fts WHERE rowid = ?",
                (mid,),
            ).fetchone()
            if existing_fts is not None:
                continue
            cache_conn.execute(
                "INSERT OR IGNORE INTO message_index (rowid, chat_id, chat_type, timestamp_ms) VALUES (?, ?, ?, 0)",
                (mid, chat_id, chat_type),
            )
            cache_conn.execute(
                "INSERT INTO message_index_fts (rowid, text_body) VALUES (?, ?)",
                (mid, eff_text),
            )
            cache_conn.execute(
                "UPDATE voice_transcriptions SET fts_indexed = 1, fts_text = ? "
                "WHERE msg_id = ? AND chat_id = ? AND chat_type = ?",
                (eff_text, mid, chat_id, chat_type),
            )
    except Exception:
        if started_tx and cache_conn.in_transaction:
            cache_conn.rollback()
        raise


def _build_fts_chat(
    cache_conn: sqlite3.Connection,
    source_type: str,
    wa_db_path: str,
    chat_id: str,
    chat_type: str,
    on_progress=None,
):
    pres_path = None
    if wa_db_path:
        pres_path = _detect_preserved_db(Path(wa_db_path).parent)
        if not pres_path:
            pres_path = _detect_preserved_db(Path(wa_db_path).parent.parent)

    pres_rows: list[sqlite3.Row] = []
    if pres_path and pres_path.exists():
        try:
            with contextlib.closing(open_readonly_sqlite(pres_path)) as p_conn:
                p_conn.row_factory = sqlite3.Row
                pres_rows = p_conn.execute(
                    """
                    SELECT rowid, chat_id, chat_type, timestamp_ms, text_body, media_type, archive_path
                    FROM preserved_messages
                    WHERE chat_id = ? AND chat_type = ?
                    """,
                    (chat_id, chat_type),
                ).fetchall()
        except (sqlite3.Error, OSError):
            pres_rows = []

    if not cache_conn.in_transaction:
        cache_conn.execute("BEGIN IMMEDIATE")
    try:
        if wa_db_path and source_type in ("android", "ios"):
            with contextlib.closing(sqlite3.connect(wa_db_path)) as wa_conn:
                wa_conn.row_factory = sqlite3.Row
                if source_type == "android":
                    has_android_hd = _check_android_hd_association(wa_conn)
                    hd_clause = _ANDROID_HD_DEDUP_CLAUSE if has_android_hd else ""
                    _fts_android_chat(
                        wa_conn, cache_conn, chat_id, chat_type, on_progress, hd_clause
                    )
                else:
                    ext_db = _find_ios_db(wa_db_path, "ExtChatDatabase.sqlite", None)
                    if not ext_db:
                        ext_db = _find_ios_db(wa_db_path, "ExtChatDB/ExtChatDatabase.sqlite", None)
                    has_ios_hd = _check_ios_hd_association(wa_db_path, ext_db)
                    hd_clause = _IOS_HD_DEDUP_CLAUSE if has_ios_hd else ""
                    if has_ios_hd and ext_db:
                        try:
                            wa_conn.execute("ATTACH DATABASE ? AS ext", (str(ext_db),))
                        except sqlite3.OperationalError:
                            hd_clause = ""
                    _fts_ios_chat(wa_conn, cache_conn, chat_id, on_progress, hd_clause)

        if pres_rows:
            _index_preserved_rows(pres_rows, cache_conn, on_progress)

        _fts_voice_transcriptions_chat(cache_conn, chat_id, chat_type)
        cache_conn.execute(
            "INSERT OR IGNORE INTO indexed_chats (chat_id, chat_type) VALUES (?, ?)",
            (chat_id, chat_type),
        )
        cache_conn.commit()
    except Exception:
        if cache_conn.in_transaction:
            cache_conn.rollback()
        raise


def _ensure_chat_indexed(
    cache_conn: sqlite3.Connection,
    source_type: str,
    wa_db_path: str,
    chat_id: str,
    chat_type: str,
    cache_write_lock: threading.Lock | None = None,
):
    write_guard = cache_write_lock if cache_write_lock is not None else contextlib.nullcontext()
    with write_guard:
        row = cache_conn.execute(
            "SELECT 1 FROM indexed_chats WHERE chat_id = ? AND chat_type = ?",
            (chat_id, chat_type),
        ).fetchone()
        if row is None:
            _build_fts_chat(cache_conn, source_type, wa_db_path, chat_id, chat_type)


_INDEX_QUEUES: dict[int, list[tuple[str, str, str, str, str]]] = {}
_INDEX_WORKERS: set[int] = set()
_INDEX_WRITE_LOCKS: dict[int, threading.Lock] = {}


def clear_pending_fts_queue(indexing_lock: threading.Lock, indexing_state: dict) -> None:
    """Drop queued per-chat background FTS tasks and reset non-running state."""
    lock_id = id(indexing_lock)
    with indexing_lock:
        queue = _INDEX_QUEUES.get(lock_id)
        if queue is not None:
            queue.clear()
        if lock_id not in _INDEX_WORKERS:
            _INDEX_WRITE_LOCKS.pop(lock_id, None)
        indexing_state.clear()


def _maybe_start_indexing(
    chat_id: str,
    chat_type: str,
    cache_conn,
    source_type: str,
    wa_db_path: str,
    output_root: Path,
    indexing_state: dict,
    indexing_lock,
    cache_write_lock: threading.Lock | None,
):
    """Queue a chat for background FTS5 indexing if not already indexed."""
    key = (chat_id, chat_type)
    already = cache_conn.execute(
        "SELECT 1 FROM indexed_chats WHERE chat_id = ? AND chat_type = ?", key
    ).fetchone()
    if already:
        return
    lock_id = id(indexing_lock)
    cache_db_path = str(get_cache_db_path(output_root))
    with indexing_lock:
        if cache_write_lock is not None:
            _INDEX_WRITE_LOCKS[lock_id] = cache_write_lock
        if key in indexing_state:
            return
        indexing_state[key] = "indexing"
        queue = _INDEX_QUEUES.setdefault(lock_id, [])
        queue.append((cache_db_path, source_type, wa_db_path, chat_id, chat_type))
        if lock_id in _INDEX_WORKERS:
            return
        _INDEX_WORKERS.add(lock_id)
    threading.Thread(
        target=_bg_index_worker,
        args=(lock_id, indexing_state, indexing_lock),
        daemon=True,
    ).start()


def _bg_index_worker(lock_id: int, state: dict, lock: threading.Lock):
    """Drain queued FTS chat indexing tasks one at a time, prioritizing the latest chat."""
    try:
        while True:
            with lock:
                queue = _INDEX_QUEUES.get(lock_id)
                if not queue:
                    _INDEX_QUEUES.pop(lock_id, None)
                    _INDEX_WORKERS.discard(lock_id)
                    _INDEX_WRITE_LOCKS.pop(lock_id, None)
                    return
                task = queue.pop()
                write_lock = _INDEX_WRITE_LOCKS.get(lock_id)
            cache_db_path, source_type, wa_db_path, chat_id, chat_type = task
            _bg_index_chat(
                cache_db_path, source_type, wa_db_path, chat_id, chat_type, state, lock, write_lock
            )
    except BaseException:
        with lock:
            _INDEX_QUEUES.pop(lock_id, None)
            _INDEX_WORKERS.discard(lock_id)
            _INDEX_WRITE_LOCKS.pop(lock_id, None)
        raise


def _bg_index_chat(
    cache_db_path: str,
    source_type: str,
    wa_db_path: str,
    chat_id: str,
    chat_type: str,
    state: dict,
    lock: threading.Lock,
    cache_write_lock: threading.Lock | None,
):
    """Build FTS5 rows for one queued chat on a dedicated thread-local connection."""
    from contextlib import nullcontext

    write_guard = cache_write_lock if cache_write_lock is not None else nullcontext()
    try:
        cache_conn = sqlite3.connect(cache_db_path)
        try:
            cache_conn.execute("PRAGMA busy_timeout = 5000")
            cache_conn.execute("PRAGMA journal_mode = WAL")
            cache_conn.execute("PRAGMA synchronous = NORMAL")
            cache_conn.row_factory = sqlite3.Row
            with write_guard:
                already = cache_conn.execute(
                    "SELECT 1 FROM indexed_chats WHERE chat_id = ? AND chat_type = ?",
                    (chat_id, chat_type),
                ).fetchone()
                if not already:
                    _build_fts_chat(cache_conn, source_type, wa_db_path, chat_id, chat_type)
        finally:
            cache_conn.close()
    except Exception:
        print(f"[wab_viewer] Background indexing error for {chat_id}:\n{traceback.format_exc()}")
    finally:
        with lock:
            state[(chat_id, chat_type)] = "done"


def bg_index_all(ctx: ViewerContext) -> None:
    """Index every eligible chat in the background for bulk FTS5 initialization."""
    deferred_rebuild = False
    try:
        if ctx.wa_db_path is None or ctx.source_type is None:
            return
        if ctx.source_type == "preserved_only":
            with contextlib.closing(open_readonly_sqlite(ctx.wa_db_path)) as p_conn:
                p_conn.row_factory = sqlite3.Row
                chat_rows = p_conn.execute(
                    "SELECT chat_id AS id, chat_type AS type FROM preserved_chats"
                ).fetchall()
                total = p_conn.execute("SELECT COUNT(*) FROM preserved_messages").fetchone()[0]
        else:
            with contextlib.closing(sqlite3.connect(ctx.wa_db_path)) as wa_conn_bulk:
                wa_conn_bulk.row_factory = sqlite3.Row
                if ctx.source_type == "android":
                    _ensure_jid_map_resolved(wa_conn_bulk, None)
                    bulk_jid_cols = {
                        r["name"] if isinstance(r, sqlite3.Row) else r[1]
                        for r in wa_conn_bulk.execute("PRAGMA table_info(jid)").fetchall()
                    }
                    has_b_server = "server" in bulk_jid_cols
                    has_b_raw = "raw_string" in bulk_jid_cols
                    from .queries.sql_builder import android_is_group_pred

                    bulk_is_group = android_is_group_pred(has_b_server, has_b_raw, "c", "j")

                    chat_rows = wa_conn_bulk.execute(f"""
                        SELECT
                            CASE WHEN ({bulk_is_group}) THEN CAST(c._id AS TEXT)
                                 ELSE COALESCE(
                                     {_clean_user_sql("j_real.user")},
                                     {_clean_user_sql("j.user")},
                                     CAST(c._id AS TEXT)
                                 )
                            END AS id,
                            CASE WHEN ({bulk_is_group}) THEN 'group' ELSE 'contact' END AS type
                        FROM chat c
                        LEFT JOIN _jid_map_resolved jm_c ON jm_c.lid_row_id = c.jid_row_id
                        LEFT JOIN jid j_real ON j_real._id = jm_c.jid_row_id
                        LEFT JOIN jid j ON j._id = c.jid_row_id
                        WHERE (
                            ({bulk_is_group} AND (c.hidden = 0 OR c.hidden IS NULL OR EXISTS (SELECT 1 FROM message m WHERE m.chat_row_id = c._id AND m.message_type NOT IN (7, 90))))
                            OR
                            (NOT ({bulk_is_group}) AND (
                                EXISTS (
                                    SELECT 1 FROM message m
                                    WHERE m.chat_row_id = c._id
                                      AND m.message_type NOT IN (25, 67, 74, 79, 90)
                                      AND (
                                          (m.text_data IS NOT NULL AND m.text_data != '' AND (m.message_type IS NULL OR m.message_type = 0 OR m.message_type IN (5, 16)))
                                          OR (m.message_type IN (1, 2, 3, 4, 5, 9, 13, 14, 15, 16, 20, 28, 42, 43, 64, 66, 82))
                                      )
                                )
                            ))
                        )
                    """).fetchall()
                    total = wa_conn_bulk.execute("SELECT COUNT(*) FROM message").fetchone()[0]
                else:
                    chat_rows = wa_conn_bulk.execute("""
                        SELECT CAST(cs.Z_PK AS TEXT) AS id,
                               CASE WHEN cs.ZGROUPINFO IS NOT NULL THEN 'group' ELSE 'contact' END AS type
                        FROM ZWACHATSESSION cs
                        WHERE cs.ZHIDDEN = 0
                          AND (
                              cs.ZGROUPINFO IS NOT NULL
                              OR EXISTS (
                                  SELECT 1 FROM ZWAMESSAGE msg_real
                                  WHERE msg_real.ZCHATSESSION = cs.Z_PK
                                    AND (msg_real.ZMESSAGETYPE NOT IN (6, 10) OR msg_real.ZMESSAGETYPE IS NULL)
                              )
                          )
                    """).fetchall()
                    total = wa_conn_bulk.execute("SELECT COUNT(*) FROM ZWAMESSAGE").fetchone()[0]

        with ctx.indexing_lock:
            ctx.bulk_index_state["total_msgs"] = total
            ctx.bulk_index_state["indexed_msgs"] = 0

        cache_bulk = sqlite3.connect(str(get_cache_db_path(ctx.output_root)))
        try:
            cache_bulk.execute("PRAGMA busy_timeout = 5000")
            cache_bulk.execute("PRAGMA journal_mode = WAL")
            cache_bulk.execute("PRAGMA synchronous = NORMAL")
            cache_bulk.row_factory = sqlite3.Row

            def _on_progress(n):
                with ctx.indexing_lock:
                    ctx.bulk_index_state["indexed_msgs"] += n

            for row in chat_rows:
                with ctx.cache_write_lock:
                    already = cache_bulk.execute(
                        "SELECT 1 FROM indexed_chats WHERE chat_id = ? AND chat_type = ?",
                        (row["id"], row["type"]),
                    ).fetchone()
                    if not already:
                        _build_fts_chat(
                            cache_bulk,
                            ctx.source_type,
                            ctx.wa_db_path,
                            row["id"],
                            row["type"],
                            on_progress=_on_progress,
                        )

            with ctx.cache_write_lock:
                cache_bulk.execute(
                    "INSERT INTO message_index_fts(message_index_fts) VALUES('optimize')"
                )
                cache_bulk.execute("PRAGMA optimize")
                cache_bulk.execute("PRAGMA wal_checkpoint(PASSIVE)")
                cache_bulk.commit()
                needs_row = cache_bulk.execute(
                    "SELECT value FROM sync_meta WHERE key = 'fts_needs_rebuild'"
                ).fetchone()
                deferred_rebuild = bool(needs_row and needs_row["value"] == "1")
                # Clear running while holding cache_write_lock (cache_write_lock ->
                # indexing_lock order) so rebuild_indexed_fts cannot set
                # fts_needs_rebuild after we read it.
                with ctx.indexing_lock:
                    ctx.bulk_index_state["running"] = False
                    ctx.bulk_index_state["indexed_msgs"] = ctx.bulk_index_state["total_msgs"]
        finally:
            cache_bulk.close()
    except Exception:
        deferred_rebuild = False
        print(f"[wab_viewer] Bulk index error:\n{traceback.format_exc()}")
    finally:
        with ctx.indexing_lock:
            ctx.bulk_index_state["running"] = False
            ctx.bulk_index_state["indexed_msgs"] = ctx.bulk_index_state["total_msgs"]
    if deferred_rebuild:
        rebuild_indexed_fts(ctx, None)


_SYNC_REBUILD_CHAT_LIMIT = 10


def rebuild_indexed_fts(
    ctx: ViewerContext,
    priority_chat: tuple[str, str] | None = None,
) -> None:
    """Immediately rebuild FTS5 for indexed chats after transcription updates or deletions.

    If <= 10 chats are indexed, rebuilds all synchronously. Otherwise rebuilds
    ``priority_chat`` synchronously first and enqueues remaining chats in the background.
    Defers via ``fts_needs_rebuild`` if a bulk indexing pass is currently active.
    """
    if ctx.wa_db_path is None or ctx.source_type is None:
        return
    with ctx.cache_write_lock:
        cache_conn = ctx.get_cache()
        with ctx.indexing_lock:
            deferred = bool(ctx.bulk_index_state.get("running"))
        if deferred:
            cache_conn.execute(
                "INSERT OR REPLACE INTO sync_meta (key, value) VALUES ('fts_needs_rebuild', '1')"
            )
            cache_conn.commit()
            return

        prev_rows = cache_conn.execute("SELECT chat_id, chat_type FROM indexed_chats").fetchall()
        prev_chats = [(str(r["chat_id"]), str(r["chat_type"])) for r in prev_rows]
        if not prev_chats:
            cache_conn.execute("DELETE FROM sync_meta WHERE key = 'fts_needs_rebuild'")
            cache_conn.commit()
            return
        if priority_chat and priority_chat in prev_chats:
            prev_chats = [priority_chat] + [c for c in prev_chats if c != priority_chat]

        # Drain queued background tasks before clearing so stale jobs cannot
        # insert duplicate rowid postings into the freshly cleared FTS5 table.
        lock_id = id(ctx.indexing_lock)
        with ctx.indexing_lock:
            queue = _INDEX_QUEUES.get(lock_id)
            if queue is not None:
                queue.clear()
            for chat_key in prev_chats:
                ctx.indexing_state.pop(chat_key, None)

        _clear_fts_index(cache_conn)

        if len(prev_chats) <= _SYNC_REBUILD_CHAT_LIMIT:
            for cid, ctype in prev_chats:
                _build_fts_chat(cache_conn, ctx.source_type, ctx.wa_db_path, cid, ctype)
            return

        remaining = prev_chats
        if priority_chat and priority_chat in prev_chats:
            _build_fts_chat(
                cache_conn,
                ctx.source_type,
                ctx.wa_db_path,
                priority_chat[0],
                priority_chat[1],
            )
            remaining = [c for c in prev_chats if c != priority_chat]

    # Enqueue in reverse order because _bg_index_worker pops from the tail of the list
    cache_conn = ctx.get_cache()
    for cid, ctype in reversed(remaining):
        _maybe_start_indexing(
            cid,
            ctype,
            cache_conn,
            ctx.source_type,
            ctx.wa_db_path,
            ctx.output_root,
            ctx.indexing_state,
            ctx.indexing_lock,
            ctx.cache_write_lock,
        )
