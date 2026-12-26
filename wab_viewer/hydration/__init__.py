"""Message hydration, service-event formatting, reaction caching, and iOS receipts."""

from __future__ import annotations

from ._mention_resolvers import (
    _is_masked_lid_name,
    _load_android_contact_chats,
    _load_ios_contact_chats,
    _resolve_android_mention_tokens,
    _resolve_ios_mention_jids,
    _split_jid_parts,
    _table_exists,
)
from .mentions import _MENTION_TOKEN_RE, _hydrate_mentions
from .polls import _hydrate_poll_rows
from .quotes import _hydrate_quoted_rows
from .reactions import (
    _ios_reactions,
    _resolve_and_cache_reactions,
    _strip_none_reactions,
)
from .receipts import (
    _ios_read_without_timestamp,
    _merge_receipt_timestamps,
    _parse_ios_receipt_blob,
    _parse_ios_receipt_device_rows,
)
from .rows import (
    _backfill_recent_messages,
    _hydrate_link_preview_rows,
    _hydrate_live_photos,
    _hydrate_sticker_audio,
    _hydrate_transcriptions,
    _media_type_from_path,
    _normalize_message_rows,
)
from .service_rows import (
    _build_android_service_row,
    _build_ios_service_row,
    _format_android_service_row,
    _format_ios_service_row,
    _format_service_rows,
    _hydrate_android_service_participants,
    _resolve_ios_jid,
)

__all__ = [
    "_MENTION_TOKEN_RE",
    "_backfill_recent_messages",
    "_build_android_service_row",
    "_build_ios_service_row",
    "_format_android_service_row",
    "_format_ios_service_row",
    "_format_service_rows",
    "_hydrate_android_service_participants",
    "_hydrate_link_preview_rows",
    "_hydrate_live_photos",
    "_hydrate_mentions",
    "_hydrate_poll_rows",
    "_hydrate_quoted_rows",
    "_hydrate_sticker_audio",
    "_hydrate_transcriptions",
    "_ios_reactions",
    "_ios_read_without_timestamp",
    "_is_masked_lid_name",
    "_load_android_contact_chats",
    "_load_ios_contact_chats",
    "_media_type_from_path",
    "_merge_receipt_timestamps",
    "_normalize_message_rows",
    "_parse_ios_receipt_blob",
    "_parse_ios_receipt_device_rows",
    "_resolve_and_cache_reactions",
    "_resolve_android_mention_tokens",
    "_resolve_ios_jid",
    "_resolve_ios_mention_jids",
    "_split_jid_parts",
    "_strip_none_reactions",
    "_table_exists",
]
