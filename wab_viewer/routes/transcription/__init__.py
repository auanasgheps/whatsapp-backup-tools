"""Voice message transcription, LLM cleanup, and per-chat preferences routes."""

from __future__ import annotations

from . import batch, prefs, single, tasks
from ._common import (
    _collect_uncleaned_chat_items,
    _delete_transcriptions_where,
    _fetch_chat_voice_notes,
    _format_vt_payload,
    _lookup_single_audio_msg,
    _parse_json_body,
    _same_endpoint_origin,
    bp,
)
from .batch import (
    api_transcribe_cancel,
    api_transcribe_chat,
    api_transcribe_chat_cleanup,
    api_transcribe_pause,
    api_transcribe_progress,
    api_transcribe_resume,
)
from .prefs import (
    api_transcribe_chat_prefs_get,
    api_transcribe_chat_prefs_post,
    api_transcribe_test,
)
from .single import (
    api_transcribe_chat_clear,
    api_transcribe_cleanup,
    api_transcribe_clear_all,
    api_transcribe_delete,
    api_transcribe_message,
)
from .tasks import (
    _run_retry_failed_worker,
    api_transcribe_run_scheduled,
    api_transcribe_task_retry,
    api_transcribe_tasks_clear,
    api_transcribe_tasks_list,
    api_transcribe_tasks_retry_failed,
)

__all__ = [
    "_collect_uncleaned_chat_items",
    "_delete_transcriptions_where",
    "_fetch_chat_voice_notes",
    "_format_vt_payload",
    "_lookup_single_audio_msg",
    "_parse_json_body",
    "_run_retry_failed_worker",
    "_same_endpoint_origin",
    "api_transcribe_cancel",
    "api_transcribe_chat",
    "api_transcribe_chat_cleanup",
    "api_transcribe_chat_clear",
    "api_transcribe_chat_prefs_get",
    "api_transcribe_chat_prefs_post",
    "api_transcribe_cleanup",
    "api_transcribe_clear_all",
    "api_transcribe_delete",
    "api_transcribe_message",
    "api_transcribe_pause",
    "api_transcribe_progress",
    "api_transcribe_resume",
    "api_transcribe_run_scheduled",
    "api_transcribe_task_retry",
    "api_transcribe_tasks_clear",
    "api_transcribe_tasks_list",
    "api_transcribe_tasks_retry_failed",
    "api_transcribe_test",
    "batch",
    "bp",
    "prefs",
    "single",
    "tasks",
]
