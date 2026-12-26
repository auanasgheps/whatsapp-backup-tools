"""Media gallery, links, documents, category counts, and thumbnail resolution queries."""

from __future__ import annotations

from ._common import (
    _NON_GALLERY_TYPES,
    _parse_optional_int,
    _parse_optional_limit,
    _select_preferred_archive_row,
)
from .counts import get_chat_media_count
from .gallery import get_chat_media
from .links_docs import get_chat_documents, get_chat_links
from .thumbnails import ThumbnailResult, resolve_thumbnail

__all__ = [
    "ThumbnailResult",
    "_NON_GALLERY_TYPES",
    "_parse_optional_int",
    "_parse_optional_limit",
    "_select_preferred_archive_row",
    "get_chat_documents",
    "get_chat_links",
    "get_chat_media",
    "get_chat_media_count",
    "resolve_thumbnail",
]
