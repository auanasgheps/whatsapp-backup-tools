"""Thumbnail extraction across Android, iOS, preserved DBs, and on-disk media."""

from __future__ import annotations

import base64
import contextlib
import json
from dataclasses import dataclass
from typing import TYPE_CHECKING

from ._thumb_android import resolve_android_thumbnail
from ._thumb_ios import resolve_ios_thumbnail

if TYPE_CHECKING:
    from ...context import ViewerContext


@dataclass(frozen=True, slots=True)
class ThumbnailResult:
    """Resolved thumbnail bytes, MIME type, and optional Cache-Control header."""

    data: bytes
    mimetype: str
    cache_control: str | None = None


def _record_thumb_404(ctx: ViewerContext, msg_id: str | int) -> None:
    """Cache a negative thumbnail lookup to short-circuit repeated 404 probes."""
    cache = getattr(ctx, "thumbnail_404_cache", None)
    if cache is not None:
        lock = getattr(ctx, "cache_dict_lock", None)
        with lock if lock is not None else contextlib.nullcontext():
            if len(cache) > 3000:
                cache.clear()
            cache.add(str(msg_id))
    return None


def resolve_thumbnail(
    ctx: ViewerContext,
    msg_id: str | int,
    prefer_quoted: bool,
) -> ThumbnailResult | None:
    """Resolve thumbnail bytes and MIME type for a message ID, or None if unavailable."""
    cache = getattr(ctx, "thumbnail_404_cache", None)
    if cache is not None:
        lock = getattr(ctx, "cache_dict_lock", None)
        with lock if lock is not None else contextlib.nullcontext():
            is_cached_404 = str(msg_id) in cache
        if is_cached_404:
            return None
    conn = ctx.get_wa()
    int_msg_id: int | None = None
    with contextlib.suppress(ValueError, TypeError):
        int_msg_id = int(msg_id)

    if int_msg_id is not None and int_msg_id < 0:
        pres = ctx.get_preserved()
        if pres is not None:
            pres_cols = {
                r[1] for r in pres.execute("PRAGMA table_info(preserved_messages)").fetchall()
            }
            sm_col = ", service_metadata" if "service_metadata" in pres_cols else ""
            qt_col = ", quoted_thumbnail" if "quoted_thumbnail" in pres_cols else ""
            row = pres.execute(
                f"SELECT stanza_id, archive_path{sm_col}{qt_col} FROM preserved_messages WHERE rowid = ?",
                (-int_msg_id,),
            ).fetchone()
            if row:
                if prefer_quoted and "quoted_thumbnail" in pres_cols and row["quoted_thumbnail"]:
                    return ThumbnailResult(bytes(row["quoted_thumbnail"]), "image/jpeg")
                if "archive_path" in pres_cols and row["archive_path"]:
                    try:
                        root_resolved = ctx.output_root.resolve()
                        cand = (ctx.output_root / row["archive_path"]).resolve()
                        if cand.is_relative_to(root_resolved) and cand.exists():
                            data = cand.read_bytes()
                            if data:
                                mime = "image/jpeg"
                                if cand.suffix.lower() == ".png":
                                    mime = "image/png"
                                elif cand.suffix.lower() == ".webp":
                                    mime = "image/webp"
                                return ThumbnailResult(data, mime)
                    except (OSError, ValueError):
                        pass
                if "service_metadata" in pres_cols and row["service_metadata"]:
                    try:
                        sm = (
                            json.loads(row["service_metadata"])
                            if isinstance(row["service_metadata"], str)
                            else row["service_metadata"]
                        )
                        if isinstance(sm, dict) and "link_preview" in sm:
                            tb_b64 = sm["link_preview"].get("thumbnail_b64")
                            if tb_b64:
                                thumb_data = base64.b64decode(tb_b64)
                                if thumb_data:
                                    return ThumbnailResult(thumb_data, "image/jpeg")
                    except Exception:
                        pass
                if "quoted_thumbnail" in pres_cols and row["quoted_thumbnail"]:
                    return ThumbnailResult(bytes(row["quoted_thumbnail"]), "image/jpeg")
                if row["stanza_id"] and conn is not None:
                    int_msg_id = None
                    msg_id = row["stanza_id"]

    if conn is None:
        return None

    if int_msg_id is None:
        # Stanza / string ID lookup fallback
        if ctx.source_type == "android" and ctx.caps.has_android_key_id:
            row = conn.execute(
                "SELECT _id FROM message WHERE key_id = ? LIMIT 1", (str(msg_id),)
            ).fetchone()
            if row:
                int_msg_id = row[0]
        elif ctx.source_type == "ios":
            row = conn.execute(
                "SELECT Z_PK FROM ZWAMESSAGE WHERE ZSTANZAID = ? LIMIT 1", (str(msg_id),)
            ).fetchone()
            if row:
                int_msg_id = row[0]

    if int_msg_id is None:
        pres = ctx.get_preserved()
        if pres is not None:
            pres_cols = {
                r[1] for r in pres.execute("PRAGMA table_info(preserved_messages)").fetchall()
            }
            if "service_metadata" in pres_cols:
                pres_row = pres.execute(
                    "SELECT service_metadata FROM preserved_messages WHERE stanza_id = ? LIMIT 1",
                    (str(msg_id),),
                ).fetchone()
                if pres_row and pres_row["service_metadata"]:
                    try:
                        sm = (
                            json.loads(pres_row["service_metadata"])
                            if isinstance(pres_row["service_metadata"], str)
                            else pres_row["service_metadata"]
                        )
                        if isinstance(sm, dict) and "link_preview" in sm:
                            tb_b64 = sm["link_preview"].get("thumbnail_b64")
                            if tb_b64:
                                thumb_data = base64.b64decode(tb_b64)
                                if thumb_data:
                                    return ThumbnailResult(thumb_data, "image/jpeg")
                    except Exception:
                        pass
        return _record_thumb_404(ctx, msg_id)

    msg_id_val = int_msg_id

    thumb_bytes = None
    if ctx.source_type == "android":
        thumb_bytes = resolve_android_thumbnail(ctx, conn, msg_id_val)
    elif ctx.source_type == "ios":
        thumb_bytes = resolve_ios_thumbnail(ctx, conn, msg_id_val)

    if not thumb_bytes or len(thumb_bytes) < 16:
        return _record_thumb_404(ctx, msg_id)

    mime = "image/jpeg"
    if thumb_bytes.startswith(b"\x89PNG\r\n\x1a\n"):
        mime = "image/png"
    elif thumb_bytes.startswith(b"RIFF") and b"WEBP" in thumb_bytes[:16]:
        mime = "image/webp"

    return ThumbnailResult(
        thumb_bytes,
        mime,
        cache_control="public, max-age=86400, immutable",
    )
