"""Message preservation subpackage for retaining deleted and revoked WhatsApp history."""

from __future__ import annotations

from ._common import (
    NEW_V2_CHAT_COLUMNS,
    NEW_V2_MESSAGE_COLUMNS,
    NEW_V2_RUN_COLUMNS,
    NEW_V3_MESSAGE_COLUMNS,
    NEW_V4_CHAT_COLUMNS,
    NEW_V4_MESSAGE_COLUMNS,
    PRESERVED_DB_NAME,
    PRESERVED_SCHEMA,
    PRESERVED_SCHEMA_INDEXES,
    PRESERVED_SCHEMA_TABLES,
    PreservationResult,
    check_preserved_db_health,
    get_preserved_db_path,
    open_preservation_db,
    verify_account_match,
)
from ._common import (
    _has_preserved_content as _has_preserved_content,
)
from ._common import (
    _is_masked_lid_display as _is_masked_lid_display,
)
from ._common import (
    _load_archive_contacts_map as _load_archive_contacts_map,
)
from .android_diff import (
    _ensure_android_diff_indexes as _ensure_android_diff_indexes,
)
from .android_diff import (
    diff_and_extract_android,
)
from .android_enrichment import _hydrate_android_polls as _hydrate_android_polls
from .calls_diff import (
    diff_and_extract_android_calls,
    diff_and_extract_ios_calls,
    extract_incremental_android_calls,
)
from .hydration import (
    _extract_zmetadata_mentions as _extract_zmetadata_mentions,
)
from .hydration import (
    _resolve_ios_thumbnail_bytes as _resolve_ios_thumbnail_bytes,
)
from .hydration import (
    hydrate_android_link_previews,
    hydrate_android_mentions_for_preservation,
    hydrate_ios_link_previews,
    hydrate_ios_mentions_for_preservation,
)
from .incremental import (
    IncrementalPreservationBatch,
    extract_incremental_messages,
    flush_incremental_preservation,
    preserve_incremental_deletions,
)
from .ios_diff import (
    _ensure_ios_diff_indexes as _ensure_ios_diff_indexes,
)
from .ios_diff import (
    diff_and_extract_ios,
)
from .ios_protobuf import (
    _extract_ios_last_msg_meta as _extract_ios_last_msg_meta,
)
from .ios_protobuf import (
    _extract_ios_quoted_thumb as _extract_ios_quoted_thumb,
)
from .ios_protobuf import (
    _parse_ios_receipt_poll as _parse_ios_receipt_poll,
)
from .ios_protobuf import (
    _parse_ios_receipt_reactions as _parse_ios_receipt_reactions,
)
from .ios_protobuf import (
    _read_protobuf_varint as _read_protobuf_varint,
)
from .storage import (
    preserve_deleted_messages,
    record_preserved_calls,
    record_preserved_messages,
)

__all__ = [
    "IncrementalPreservationBatch",
    "NEW_V2_CHAT_COLUMNS",
    "NEW_V2_MESSAGE_COLUMNS",
    "NEW_V2_RUN_COLUMNS",
    "NEW_V3_MESSAGE_COLUMNS",
    "NEW_V4_CHAT_COLUMNS",
    "NEW_V4_MESSAGE_COLUMNS",
    "PRESERVED_DB_NAME",
    "PRESERVED_SCHEMA",
    "PRESERVED_SCHEMA_INDEXES",
    "PRESERVED_SCHEMA_TABLES",
    "PreservationResult",
    "check_preserved_db_health",
    "diff_and_extract_android",
    "diff_and_extract_android_calls",
    "diff_and_extract_ios",
    "diff_and_extract_ios_calls",
    "extract_incremental_android_calls",
    "extract_incremental_messages",
    "flush_incremental_preservation",
    "get_preserved_db_path",
    "hydrate_android_link_previews",
    "hydrate_android_mentions_for_preservation",
    "hydrate_ios_link_previews",
    "hydrate_ios_mentions_for_preservation",
    "open_preservation_db",
    "preserve_deleted_messages",
    "preserve_incremental_deletions",
    "record_preserved_calls",
    "record_preserved_messages",
    "verify_account_match",
]
