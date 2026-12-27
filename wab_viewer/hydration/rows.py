"""Row normalization, transcriptions, link previews, live photos, and recent-messages backfill."""

from __future__ import annotations

import contextlib
import json
import os
import re
import sqlite3
from collections.abc import Callable
from pathlib import Path
from typing import Any

from shared.protobuf import extract_ios_sticker_audio

from ..protobuf import _extract_ios_link_description


def _hydrate_transcriptions(
    rows: list[dict[str, Any]],
    cache_conn: sqlite3.Connection | None,
    chat_id: str | None,
    chat_type: str | None,
) -> None:
    """Attach saved voice_transcriptions payloads onto audio/voice message dicts."""
    if not rows or cache_conn is None:
        return
    audio_mids: list[int] = []
    for r in rows:
        if r.get("media_type") == "audio" and r.get("msg_id") is not None:
            try:
                audio_mids.append(int(r["msg_id"]))
            except (ValueError, TypeError):
                continue
    if not audio_mids:
        return

    unique_mids = list(dict.fromkeys(audio_mids))
    vt_rows: list[sqlite3.Row] = []
    try:
        for idx in range(0, len(unique_mids), 500):
            chunk = unique_mids[idx : idx + 500]
            placeholders = ",".join("?" * len(chunk))
            vt_rows.extend(
                cache_conn.execute(
                    f"""
                    SELECT msg_id, chat_id, chat_type, raw_text, cleaned_text,
                           raw_words_json, clean_words_json, timing_kind, language,
                           stt_model, cleanup_model, status, error_msg
                    FROM voice_transcriptions
                    WHERE msg_id IN ({placeholders})
                    """,
                    chunk,
                ).fetchall()
            )
    except sqlite3.OperationalError:
        return

    if not vt_rows:
        return

    by_key: dict[tuple[int, str, str], dict[str, Any]] = {}
    by_mid: dict[int, dict[str, Any]] = {}
    for vr in vt_rows:
        raw_words: list = []
        clean_words: list = []
        if vr["raw_words_json"]:
            try:
                raw_words = json.loads(vr["raw_words_json"])
            except json.JSONDecodeError:
                raw_words = []
        if vr["clean_words_json"]:
            try:
                clean_words = json.loads(vr["clean_words_json"])
            except json.JSONDecodeError:
                clean_words = []
        payload = {
            "raw_text": vr["raw_text"],
            "cleaned_text": vr["cleaned_text"],
            "raw_words": raw_words,
            "clean_words": clean_words,
            "timing_kind": vr["timing_kind"],
            "language": vr["language"],
            "stt_model": vr["stt_model"],
            "cleanup_model": vr["cleanup_model"],
            "status": vr["status"],
            "error_msg": vr["error_msg"],
        }
        mid_i = int(vr["msg_id"])
        by_key[(mid_i, str(vr["chat_id"]), str(vr["chat_type"]))] = payload
        by_mid.setdefault(mid_i, payload)

    for r in rows:
        if r.get("media_type") != "audio" or r.get("msg_id") is None:
            continue
        try:
            mid_i = int(r["msg_id"])
        except (ValueError, TypeError):
            continue
        r_cid = str(r.get("chat_id") or chat_id or "")
        r_ctype = str(r.get("chat_type") or chat_type or "")
        payload = by_key.get((mid_i, r_cid, r_ctype))
        if payload is None and not r_cid:
            payload = by_mid.get(mid_i)
        if payload is not None:
            r["transcription"] = payload


def _normalize_message_rows(rows: list) -> list[dict]:
    """Ensure message rows are JSON-serializable dictionaries and unpack waveform BLOBs."""
    result = []
    for r in rows:
        d = dict(r)
        d.pop("_raw_metadata", None)
        raw_wave = d.pop("audio_waveform", None)
        if raw_wave is None:
            raw_wave = d.get("waveform")
        if isinstance(raw_wave, (bytes, bytearray)):
            d["waveform"] = list(raw_wave)
        elif isinstance(raw_wave, list):
            d["waveform"] = raw_wave
        elif "waveform" in d or "audio_waveform" in d:
            d["waveform"] = None
        else:
            d["waveform"] = None
        result.append(d)
    return result


def _hydrate_link_preview_rows(rows: list[dict], source_type: str) -> None:
    """Hydrate link preview fields across Android and iOS rows."""
    if not rows:
        return
    for row in rows:
        raw_meta = row.pop("_raw_metadata", None)
        if source_type == "ios" and raw_meta and not row.get("link_desc"):
            if (
                row.get("media_type") == "link"
                or row.get("raw_msg_type") == 7
                or row.get("link_url")
                or row.get("link_title")
            ):
                desc = _extract_ios_link_description(raw_meta)
                if desc:
                    row["link_desc"] = desc
        if (
            source_type == "ios"
            and raw_meta
            and row.get("media_type") == "link"
            and not row.get("has_thumbnail")
            and b"\xff\xd8\xff" in raw_meta
        ):
            row["has_thumbnail"] = 1
        if not row.get("link_url") and (row.get("link_title") or row.get("media_type") == "link"):
            m = re.search(r"(?:https?://|www\.)[^\s<>\"']+", row.get("text_body") or "")
            if m:
                extracted_url = m.group(0).rstrip(".,;:!?)'\"")
                if extracted_url.startswith("www."):
                    extracted_url = "https://" + extracted_url
                row["link_url"] = extracted_url


def _hydrate_live_photos(
    rows: list[dict],
    source_type: str,
    wa_conn: sqlite3.Connection | None,
) -> None:
    """Hydrate Live Photo (iOS) and Motion Photo (Android) pairings."""
    if not rows or wa_conn is None:
        return

    if source_type == "android":
        mids = [r["msg_id"] for r in rows if r.get("msg_id")]
        if not mids:
            return
        ph = ",".join("?" * len(mids))
        try:
            try:
                p_rows = wa_conn.execute(
                    f"""
                    SELECT ma.parent_message_row_id, mm.file_path, ac.archive_path
                    FROM message_association ma
                    LEFT JOIN message_media mm ON mm.message_row_id = ma.child_message_row_id
                    LEFT JOIN arch.archive_copies ac ON ac.original_path = mm.file_path
                    WHERE ma.association_type = 11
                      AND ma.parent_message_row_id IN ({ph})
                    """,
                    mids,
                ).fetchall()
            except sqlite3.OperationalError:
                p_rows = wa_conn.execute(
                    f"""
                    SELECT ma.parent_message_row_id, mm.file_path, NULL AS archive_path
                    FROM message_association ma
                    LEFT JOIN message_media mm ON mm.message_row_id = ma.child_message_row_id
                    WHERE ma.association_type = 11
                      AND ma.parent_message_row_id IN ({ph})
                    """,
                    mids,
                ).fetchall()

            parent_live_map = {}
            for pr in p_rows:
                path = pr[2] or pr[1]
                if path:
                    parent_live_map[pr[0]] = path

            c_rows = wa_conn.execute(
                f"""
                SELECT child_message_row_id
                FROM message_association
                WHERE association_type = 11
                  AND child_message_row_id IN ({ph})
                """,
                mids,
            ).fetchall()
            child_ids = {cr[0] for cr in c_rows}

            for r in rows:
                mid = r.get("msg_id")
                if mid in parent_live_map:
                    r["is_live_photo"] = 1
                    r["live_photo_path"] = parent_live_map[mid]
                if mid in child_ids:
                    r["is_live_photo_video"] = 1
        except sqlite3.OperationalError:
            pass

    elif source_type == "ios":
        stanzas = [r["stanza_id"] for r in rows if r.get("stanza_id")]
        if not stanzas:
            return
        ph = ",".join("?" * len(stanzas))
        try:
            try:
                p_rows = wa_conn.execute(
                    f"""
                    SELECT mpa.parent_stanza_id, mi.ZMEDIALOCALPATH, ac.archive_path
                    FROM ext.message_parent_association mpa
                    JOIN ZWAMESSAGE m_c ON m_c.ZSTANZAID = mpa.stanza_id
                    LEFT JOIN ZWAMEDIAITEM mi ON mi.Z_PK = m_c.ZMEDIAITEM
                    LEFT JOIN arch.archive_copies ac ON ac.original_path = 'Message/' || mi.ZMEDIALOCALPATH
                    WHERE mpa.type = 12
                      AND mpa.parent_stanza_id IN ({ph})
                    """,
                    stanzas,
                ).fetchall()
            except sqlite3.OperationalError:
                p_rows = wa_conn.execute(
                    f"""
                    SELECT mpa.parent_stanza_id, mi.ZMEDIALOCALPATH, NULL AS archive_path
                    FROM ext.message_parent_association mpa
                    JOIN ZWAMESSAGE m_c ON m_c.ZSTANZAID = mpa.stanza_id
                    LEFT JOIN ZWAMEDIAITEM mi ON mi.Z_PK = m_c.ZMEDIAITEM
                    WHERE mpa.type = 12
                      AND mpa.parent_stanza_id IN ({ph})
                    """,
                    stanzas,
                ).fetchall()

            parent_live_map = {}
            for pr in p_rows:
                path = pr[2] or (("Message/" + pr[1]) if pr[1] else None)
                if path:
                    parent_live_map[pr[0]] = path

            c_rows = wa_conn.execute(
                f"""
                SELECT stanza_id
                FROM ext.message_parent_association
                WHERE type = 12
                  AND stanza_id IN ({ph})
                """,
                stanzas,
            ).fetchall()
            child_stanzas = {cr[0] for cr in c_rows}

            for r in rows:
                sid = r.get("stanza_id")
                if sid in parent_live_map:
                    r["is_live_photo"] = 1
                    r["live_photo_path"] = parent_live_map[sid]
                if sid in child_stanzas:
                    r["is_live_photo_video"] = 1
        except sqlite3.OperationalError:
            pass


def _hydrate_sticker_audio_android(
    rows: list[dict],
    sticker_mids: list[int],
    wa_conn: sqlite3.Connection,
) -> None:
    """Hydrate Android audio sticker companion tracks from sticker_audio_media."""
    ph = ",".join("?" * len(sticker_mids))
    try:
        try:
            sa_rows = wa_conn.execute(
                f"""
                SELECT sam.message_row_id, sam.file_path, ac.archive_path,
                       sam.duration_seconds, sam.mimetype
                FROM sticker_audio_media sam
                LEFT JOIN arch.archive_copies ac ON ac.original_path = sam.file_path
                WHERE sam.message_row_id IN ({ph})
                """,
                sticker_mids,
            ).fetchall()
        except sqlite3.OperationalError:
            sa_rows = wa_conn.execute(
                f"""
                SELECT sam.message_row_id, sam.file_path, NULL AS archive_path,
                       sam.duration_seconds, sam.mimetype
                FROM sticker_audio_media sam
                WHERE sam.message_row_id IN ({ph})
                """,
                sticker_mids,
            ).fetchall()

        audio_map: dict[int, tuple[str | None, int, str]] = {}
        for sr in sa_rows:
            path = sr[2] or sr[1] or None
            audio_map[sr[0]] = (path, int(sr[3] or 0), sr[4] or "audio/ogg; codecs=opus")

        for r in rows:
            mid = r.get("msg_id")
            if mid in audio_map:
                path, duration, mime = audio_map[mid]
                r["has_sticker_audio"] = 1
                if path:
                    r["sticker_audio_path"] = path
                if duration > 0:
                    r["sticker_audio_duration"] = duration
                r["sticker_audio_mime"] = mime
    except sqlite3.OperationalError:
        pass


def _lookup_ios_sticker_sound_paths(
    sha256_list: list[bytes],
    wa_conn: sqlite3.Connection,
) -> dict[bytes, tuple[str, int, str]]:
    """Look up on-disk sound sticker assets in attached sticker_db.ZWACDSTICKERSOUNDASSET."""
    if not sha256_list:
        return {}
    unique_hashes = list(dict.fromkeys(sha256_list))
    ph = ",".join("?" * len(unique_hashes))
    try:
        try:
            asset_rows = wa_conn.execute(
                f"""
                SELECT sa.ZFILEHASH, sa.ZRELATIVEPATH, ac.archive_path,
                       sa.ZDURATION, sa.ZMIMETYPE
                FROM sticker_db.ZWACDSTICKERSOUNDASSET sa
                LEFT JOIN arch.archive_copies ac ON ac.original_path = sa.ZRELATIVEPATH
                WHERE sa.ZFILEHASH IN ({ph})
                  AND sa.ZRELATIVEPATH IS NOT NULL
                  AND sa.ZRELATIVEPATH != ''
                """,
                unique_hashes,
            ).fetchall()
        except sqlite3.OperationalError:
            asset_rows = wa_conn.execute(
                f"""
                SELECT sa.ZFILEHASH, sa.ZRELATIVEPATH, NULL AS archive_path,
                       sa.ZDURATION, sa.ZMIMETYPE
                FROM sticker_db.ZWACDSTICKERSOUNDASSET sa
                WHERE sa.ZFILEHASH IN ({ph})
                  AND sa.ZRELATIVEPATH IS NOT NULL
                  AND sa.ZRELATIVEPATH != ''
                """,
                unique_hashes,
            ).fetchall()
    except sqlite3.OperationalError:
        return {}

    out: dict[bytes, tuple[str, int, str]] = {}
    for file_hash, rel_path, arch_path, dur, mime in asset_rows:
        path = arch_path or rel_path
        if isinstance(file_hash, (bytes, bytearray)) and path:
            out[bytes(file_hash)] = (
                str(path),
                int(dur or 0),
                str(mime or "audio/ogg; codecs=opus"),
            )
    return out


def _hydrate_sticker_audio_ios(
    rows: list[dict],
    sticker_mids: list[int],
    wa_conn: sqlite3.Connection,
) -> None:
    """Hydrate iOS sound sticker metadata from ZMETADATA Tag 32.14 and optional Sticker.sqlite."""
    ph = ",".join("?" * len(sticker_mids))
    try:
        meta_rows = wa_conn.execute(
            f"""
            SELECT m.Z_PK, mi.ZMETADATA
            FROM ZWAMESSAGE m
            JOIN ZWAMEDIAITEM mi ON mi.Z_PK = m.ZMEDIAITEM
            WHERE m.Z_PK IN ({ph})
              AND mi.ZMETADATA IS NOT NULL
            """,
            sticker_mids,
        ).fetchall()
    except sqlite3.OperationalError:
        return

    parsed_by_mid: dict[int, dict[str, object]] = {}
    sha_list: list[bytes] = []
    for mid, raw_meta in meta_rows:
        info = extract_ios_sticker_audio(raw_meta)
        if info is None:
            continue
        parsed_by_mid[int(mid)] = info
        sha = info.get("sha256")
        if isinstance(sha, bytes):
            sha_list.append(sha)

    if not parsed_by_mid:
        return

    asset_by_sha = _lookup_ios_sticker_sound_paths(sha_list, wa_conn)
    for r in rows:
        mid = r.get("msg_id")
        if mid not in parsed_by_mid:
            continue
        info = parsed_by_mid[mid]
        r["has_sticker_audio"] = 1
        dur = info.get("duration")
        if isinstance(dur, int) and dur > 0:
            r["sticker_audio_duration"] = dur
        r["sticker_audio_mime"] = str(info.get("mime") or "audio/ogg; codecs=opus")
        sha = info.get("sha256")
        if isinstance(sha, bytes) and sha in asset_by_sha:
            path, asset_dur, asset_mime = asset_by_sha[sha]
            r["sticker_audio_path"] = path
            if "sticker_audio_duration" not in r and asset_dur > 0:
                r["sticker_audio_duration"] = asset_dur
            if not r.get("sticker_audio_mime") and asset_mime:
                r["sticker_audio_mime"] = asset_mime


def _hydrate_sticker_audio(
    rows: list[dict],
    source_type: str,
    wa_conn: sqlite3.Connection | None,
) -> None:
    """Hydrate audio sticker companion tracks/metadata for Android and iOS rows."""
    if not rows or wa_conn is None or source_type not in ("android", "ios"):
        return

    sticker_mids = [
        r["msg_id"]
        for r in rows
        if isinstance(r.get("msg_id"), int) and r["msg_id"] > 0 and r.get("media_type") == "sticker"
    ]
    if not sticker_mids:
        return

    if source_type == "android":
        _hydrate_sticker_audio_android(rows, sticker_mids, wa_conn)
    else:
        _hydrate_sticker_audio_ios(rows, sticker_mids, wa_conn)


def _backfill_recent_messages(
    archive_target: sqlite3.Connection | Path,
    rows: list,
    archive_lock: Any = None,
) -> None:
    if not rows or not archive_target:
        return
    # Only cache live messages, never synthetic preserved or call-event entries
    rows = [
        r
        for r in rows
        if not r.get("is_preserved")
        and r.get("media_type") != "call"
        and isinstance(r.get("msg_id"), int)
        and r["msg_id"] > 0
    ]
    if not rows:
        return
    conn = None
    should_close = False
    with archive_lock if archive_lock is not None else contextlib.nullcontext():
        try:
            if isinstance(archive_target, (str, Path)):
                p = Path(archive_target)
                if not p.exists():
                    return
                conn = sqlite3.connect(str(p), timeout=10.0)
                conn.row_factory = sqlite3.Row
                should_close = True
            else:
                conn = archive_target
            has_recent = bool(
                conn.execute(
                    "SELECT 1 FROM sqlite_master WHERE type='table' AND name='recent_messages'"
                ).fetchone()
            )
            if not has_recent:
                return
            cur_cols = {r[1] for r in conn.execute("PRAGMA table_info(recent_messages)").fetchall()}
            keys = rows[0].keys()
            col_specs: list[tuple[str, Callable[[dict[str, Any]], Any]]] = [
                ("chat_id", lambda r: r["chat_id"]),
                ("chat_type", lambda r: r["chat_type"]),
                ("msg_id", lambda r: r["msg_id"]),
            ]
            if "stanza_id" in cur_cols:
                col_specs.append(("stanza_id", lambda r: r.get("stanza_id")))
            col_specs.extend(
                [
                    ("timestamp_ms", lambda r: r["timestamp_ms"]),
                    ("sender", lambda r: r["sender"]),
                    ("from_me", lambda r: r["from_me"]),
                    (
                        "archive_path",
                        lambda r: r["archive_path"] if "archive_path" in keys else None,
                    ),
                    ("media_type", lambda r: r["media_type"]),
                    ("media_name", lambda r: r["media_name"] if "media_name" in keys else None),
                    ("text_body", lambda r: r["text_body"]),
                    ("quoted_text", lambda r: r["quoted_text"] if "quoted_text" in keys else None),
                    (
                        "quoted_sender",
                        lambda r: r["quoted_sender"] if "quoted_sender" in keys else None,
                    ),
                    ("quoted_ts", lambda r: r["quoted_ts"] if "quoted_ts" in keys else None),
                ]
            )
            has_qmid = "quoted_msg_id" in cur_cols
            has_lp = "link_title" in cur_cols and "has_thumbnail" in cur_cols
            if has_qmid or has_lp:
                col_specs.append(
                    (
                        "quoted_msg_id",
                        lambda r: r["quoted_msg_id"] if "quoted_msg_id" in keys else None,
                    )
                )
                if "quoted_has_thumb" in cur_cols:
                    col_specs.append(
                        ("quoted_has_thumb", lambda r: r.get("quoted_has_thumb", 0) or 0)
                    )
            col_specs.extend(
                [
                    ("reactions", lambda r: r["reactions"] if "reactions" in keys else None),
                    ("is_edited", lambda r: r["is_edited"] if "is_edited" in keys else 0),
                    ("edited_ts", lambda r: r["edited_ts"] if "edited_ts" in keys else None),
                    ("is_view_once", lambda r: r["is_view_once"] if "is_view_once" in keys else 0),
                ]
            )
            if has_lp:
                col_specs.extend(
                    [
                        ("link_title", lambda r: r["link_title"] if "link_title" in keys else None),
                        ("link_desc", lambda r: r["link_desc"] if "link_desc" in keys else None),
                        ("link_url", lambda r: r["link_url"] if "link_url" in keys else None),
                        (
                            "link_preview_type",
                            lambda r: r["link_preview_type"] if "link_preview_type" in keys else 0,
                        ),
                        (
                            "has_thumbnail",
                            lambda r: r["has_thumbnail"] if "has_thumbnail" in keys else 0,
                        ),
                    ]
                )
            if "is_starred" in cur_cols and "is_pinned" in cur_cols:
                col_specs.extend(
                    [
                        ("is_starred", lambda r: r["is_starred"] if "is_starred" in keys else 0),
                        ("is_pinned", lambda r: r["is_pinned"] if "is_pinned" in keys else 0),
                    ]
                )
            if "is_forwarded" in cur_cols:
                col_specs.append(
                    (
                        "is_forwarded",
                        lambda r: int(r["is_forwarded"] or 0) if "is_forwarded" in keys else 0,
                    )
                )
            if "is_frequently_forwarded" in cur_cols:
                col_specs.append(
                    (
                        "is_frequently_forwarded",
                        lambda r: (
                            int(r["is_frequently_forwarded"] or 0)
                            if "is_frequently_forwarded" in keys
                            else 0
                        ),
                    )
                )
            if "mentions" in cur_cols:
                col_specs.append(
                    (
                        "mentions",
                        lambda r: (
                            json.dumps(r["mentions"], ensure_ascii=False)
                            if r.get("mentions")
                            else None
                        ),
                    )
                )
            if "waveform" in cur_cols:
                col_specs.append(
                    (
                        "waveform",
                        lambda r: (
                            bytes(r["audio_waveform"])
                            if isinstance(r.get("audio_waveform"), (bytes, bytearray, list))
                            else (
                                bytes(r["waveform"])
                                if isinstance(r.get("waveform"), (bytes, bytearray, list))
                                else None
                            )
                        ),
                    )
                )
            insert_cols = [c for c, _ in col_specs]
            update_cols = [c for c in insert_cols if c not in ("chat_id", "chat_type", "msg_id")]
            placeholders = ", ".join("?" for _ in insert_cols)
            updates = ", ".join(f"{c} = excluded.{c}" for c in update_cols)
            sql = (
                f"INSERT INTO recent_messages ({', '.join(insert_cols)}) "
                f"VALUES ({placeholders}) "
                f"ON CONFLICT(chat_id, chat_type, msg_id) DO UPDATE SET {updates}"
            )
            params = [tuple(fn(r) for _, fn in col_specs) for r in rows]
            with conn:
                conn.executemany(sql, params)
        finally:
            if should_close and conn is not None:
                try:
                    conn.close()
                except Exception:
                    pass


def _media_type_from_path(path: str) -> str:
    if path is None:
        return "text"
    p = path.lower()
    if p.endswith(".vcf"):
        return "vcard"
    if (
        "sticker" in p
        or "stickers" in p
        or (os.path.basename(p).startswith("stk-") and (p.endswith(".webp") or p.endswith(".was")))
        or p.endswith(".webp")
        or p.endswith(".was")
    ):
        return "sticker"
    fname = os.path.basename(p)
    if (
        p.endswith(".gif")
        or "/animated gifs/" in p
        or "whatsapp animated gifs" in p
        or fname.startswith("gif-")
    ):
        return "gif"
    ext = os.path.splitext(p)[1]
    if ext in (".jpg", ".jpeg", ".png", ".heic", ".heif"):
        return "image"
    if ext in (".mp4", ".mov", ".avi", ".mkv", ".3gp"):
        return "video"
    if ext in (".mp3", ".ogg", ".aac", ".opus", ".m4a"):
        return "audio"
    return "document"
