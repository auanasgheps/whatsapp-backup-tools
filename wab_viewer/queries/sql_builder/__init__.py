"""SQL expression helpers, schema capability probing, and viewer query builders."""

from __future__ import annotations

from typing import TYPE_CHECKING

from ._common import (
    _APPLE_EPOCH_OFFSET,
    _MEDIA_TYPE_EXPR,
    _SUPPORTED_ANDROID_SYSTEM_ACTIONS,
    _android_chat_filter,
    _android_original_path_variants,
    _build_android_archive_copies_join,
    _build_android_archive_path_subquery,
    _build_ios_archive_path_subquery,
    _clean_user_sql,
    _ios_chat_filter,
    _resolve_android_chat_filter,
    _resolve_android_chat_row_ids,
    android_is_group_pred,
    ios_apple_lower_bound,
    ios_apple_upper_bound,
)
from ._dialects import (
    _ANDROID_FILTER,
    _ANDROID_FILTER_TS,
    _ANDROID_HD_DEDUP_CLAUSE,
    _ANDROID_IS_DOCUMENT_UNDOWNLOADED,
    _ANDROID_IS_LINK,
    _ANDROID_IS_MEDIA,
    _ANDROID_JID_MAP,
    _ANDROID_SELECT,
    _ANDROID_STAT_SELECT,
    _ANDROID_TS,
    _BASE_IOS_FILTER,
    _BASE_IOS_FILTER_TS,
    _DEFAULT_ANDROID_FILTER,
    _DEFAULT_IOS_IS_LINK,
    _DEFAULT_IOS_SELECT,
    _IOS_CHAT_ID,
    _IOS_CHAT_TYPE,
    _IOS_FILTER,
    _IOS_FILTER_TS,
    _IOS_HD_DEDUP_CLAUSE,
    _IOS_IS_DOCUMENT_UNDOWNLOADED,
    _IOS_IS_LINK,
    _IOS_IS_MEDIA,
    _IOS_SELECT,
    _IOS_SENDER_JID,
    _IOS_SENDER_RAW,
    _IOS_TS,
)
from .android import AndroidQueryBundle, build_android_queries
from .capabilities import (
    _check_android_hd_association,
    _check_ios_hd_association,
    detect_schema_capabilities,
)
from .ios import IosQueryBundle, build_ios_queries

if TYPE_CHECKING:
    from ...context import QuerySet, SchemaCapabilities


def build_viewer_queries(caps: SchemaCapabilities, source_type: str | None) -> QuerySet:
    """Construct per-app SQL query templates from detected capabilities without mutating globals."""
    from ...context import QuerySet

    ios = build_ios_queries(caps, source_type)
    android = build_android_queries(caps)

    return QuerySet(
        android_select=android.android_select,
        android_stat_select=android.android_stat_select,
        android_stat_aggregate_select=android.android_stat_aggregate_select,
        android_filter=android.android_filter,
        android_filter_ts=android.android_filter_ts,
        android_ts=_ANDROID_TS,
        android_is_media=_ANDROID_IS_MEDIA,
        android_is_link=_ANDROID_IS_LINK,
        android_is_document_undownloaded=_ANDROID_IS_DOCUMENT_UNDOWNLOADED,
        android_gif_cond=android.android_gif_cond,
        ios_select=ios.ios_select,
        ios_filter=ios.ios_filter,
        ios_filter_ts=ios.ios_filter_ts,
        ios_ts=_IOS_TS,
        ios_is_media=_IOS_IS_MEDIA,
        ios_is_link=ios.ios_is_link,
        ios_is_document_undownloaded=_IOS_IS_DOCUMENT_UNDOWNLOADED,
        android_media_id_select=android.android_media_id_select,
        ios_media_id_select=ios.ios_media_id_select,
        ios_stat_aggregate_select=ios.ios_stat_aggregate_select,
        android_emd_join=android.android_emd_join,
        android_archive_copies_join=android.android_archive_copies_join,
    )


__all__ = [
    "AndroidQueryBundle",
    "IosQueryBundle",
    "_ANDROID_FILTER",
    "_ANDROID_FILTER_TS",
    "_ANDROID_HD_DEDUP_CLAUSE",
    "_ANDROID_IS_DOCUMENT_UNDOWNLOADED",
    "_ANDROID_IS_LINK",
    "_ANDROID_IS_MEDIA",
    "_ANDROID_JID_MAP",
    "_ANDROID_SELECT",
    "_ANDROID_STAT_SELECT",
    "_ANDROID_TS",
    "_APPLE_EPOCH_OFFSET",
    "_BASE_IOS_FILTER",
    "_BASE_IOS_FILTER_TS",
    "_DEFAULT_ANDROID_FILTER",
    "_DEFAULT_IOS_IS_LINK",
    "_DEFAULT_IOS_SELECT",
    "_IOS_CHAT_ID",
    "_IOS_CHAT_TYPE",
    "_IOS_FILTER",
    "_IOS_FILTER_TS",
    "_IOS_HD_DEDUP_CLAUSE",
    "_IOS_IS_DOCUMENT_UNDOWNLOADED",
    "_IOS_IS_LINK",
    "_IOS_IS_MEDIA",
    "_IOS_SELECT",
    "_IOS_SENDER_JID",
    "_IOS_SENDER_RAW",
    "_IOS_TS",
    "_MEDIA_TYPE_EXPR",
    "_SUPPORTED_ANDROID_SYSTEM_ACTIONS",
    "_android_chat_filter",
    "_android_original_path_variants",
    "_build_android_archive_copies_join",
    "_build_android_archive_path_subquery",
    "_build_ios_archive_path_subquery",
    "_check_android_hd_association",
    "_check_ios_hd_association",
    "_clean_user_sql",
    "_ios_chat_filter",
    "_resolve_android_chat_filter",
    "_resolve_android_chat_row_ids",
    "android_is_group_pred",
    "build_android_queries",
    "build_ios_queries",
    "build_viewer_queries",
    "detect_schema_capabilities",
    "ios_apple_lower_bound",
    "ios_apple_upper_bound",
]
