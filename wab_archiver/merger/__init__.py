"""Android incremental backup merger subpackage (crypt14/15 delta replay engine)."""

from __future__ import annotations

from shared.protobuf import parse_varint, parse_wire_fields

from .add_ons import (
    PendingAddOn,
    ReactionRecord,
    apply_embedded_reactions,
    apply_location_record,
    apply_pin_in_chat,
    apply_protocol_record,
    apply_reaction_record,
    get_reaction_add_on_type,
)
from .archive_io import (
    decrypt_increment_archive,
    filter_active_increments,
    find_increment_files,
    resolve_e2e_key,
    unpack_increment_archive,
    validate_increment_sequence,
)
from .deletions import (
    CLOCK_SKEW_TOLERANCE_MS,
    DeletionAuditRecord,
    apply_message_deletions,
    verify_message_deletion_candidates,
)
from .entities import apply_entity_deletions, apply_entity_modifications
from .jid_chat import (
    find_message_row_id,
    get_table_columns,
    resolve_or_create_chat,
    resolve_or_create_jid,
)
from .lid_migration import migrate_restored_backup_to_lid
from .message_replay import apply_messages_bin
from .polls import (
    apply_embedded_poll_votes,
    apply_poll_creation,
    apply_poll_vote,
    decrypt_poll_vote_payload,
)
from .runner import apply_increment_folder, apply_sequences, merge_increments
from .wmi_context import (
    PROTO_STUB_TO_ANDROID_ACTION,
    PROTO_TO_ANDROID_STATUS,
    extract_context_info,
    is_valid_jid_string,
    parse_message_key,
    sanitize_jid_string,
    unwrap_message_container,
)
from .wmi_decoder import (
    decode_wmi,
    extract_messages_from_proto_frame,
    read_delimited_messages_bin,
)

__all__ = [
    "CLOCK_SKEW_TOLERANCE_MS",
    "DeletionAuditRecord",
    "PROTO_STUB_TO_ANDROID_ACTION",
    "PROTO_TO_ANDROID_STATUS",
    "PendingAddOn",
    "ReactionRecord",
    "apply_embedded_poll_votes",
    "apply_embedded_reactions",
    "apply_entity_deletions",
    "apply_entity_modifications",
    "apply_increment_folder",
    "apply_location_record",
    "apply_message_deletions",
    "apply_messages_bin",
    "apply_pin_in_chat",
    "apply_poll_creation",
    "apply_poll_vote",
    "apply_protocol_record",
    "apply_reaction_record",
    "apply_sequences",
    "decode_wmi",
    "decrypt_increment_archive",
    "decrypt_poll_vote_payload",
    "extract_context_info",
    "extract_messages_from_proto_frame",
    "filter_active_increments",
    "find_increment_files",
    "find_message_row_id",
    "get_reaction_add_on_type",
    "get_table_columns",
    "is_valid_jid_string",
    "merge_increments",
    "migrate_restored_backup_to_lid",
    "parse_message_key",
    "parse_varint",
    "parse_wire_fields",
    "read_delimited_messages_bin",
    "resolve_e2e_key",
    "resolve_or_create_chat",
    "resolve_or_create_jid",
    "sanitize_jid_string",
    "unpack_increment_archive",
    "unwrap_message_container",
    "validate_increment_sequence",
    "verify_message_deletion_candidates",
]
