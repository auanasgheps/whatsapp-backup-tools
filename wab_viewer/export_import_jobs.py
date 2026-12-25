"""Staged upload storage and background job manager for browser export ZIP imports."""

from __future__ import annotations

import atexit
import logging
import os
import re
import shutil
import threading
import time
import uuid
import zipfile
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import IO, TYPE_CHECKING, Any

from wab_archiver import preservation
from wab_archiver.export_importer import (
    VALID_DATE_ORDERS,
    ExportInspectionOptions,
    ImportConfig,
    ZipImportResult,
    import_single_zip,
    inspect_export_zip,
)
from wab_archiver.export_importer.attachments import compile_extra_attached_patterns
from wab_archiver.export_importer.dates import resolve_timezone
from wab_archiver.export_importer.identity import MeMatcher
from wab_archiver.file_utils import set_file_times

from .db_cache import _save_source_stamp
from .fts import _build_fts_chat, rebuild_indexed_fts

if TYPE_CHECKING:
    from .context import ViewerContext

_STAGING_DIR_NAME = ".export_zip_staging"
_STAGING_TTL_SECONDS = 3600
_JOB_TTL_SECONDS = 1800
_MAX_STAGED_UPLOADS = 5
_STREAM_CHUNK_BYTES = 64 * 1024
_UPLOAD_ID_RE = re.compile(r"^[0-9a-f]{32}$")
_IMPORT_LOGGER = logging.getLogger("wab_viewer.export_import")


class ExportImportValidationError(ValueError):
    """Raised when an uploaded ZIP or import configuration is invalid."""


class ExportImportTooLargeError(ValueError):
    """Raised when an uploaded ZIP exceeds WAB_MAX_IMPORT_ZIP_MB."""


class ExportImportBusyError(RuntimeError):
    """Raised when an export ZIP import is already running for this archive."""


def resolve_max_import_zip_bytes() -> int | None:
    """Return optional max upload size in bytes from WAB_MAX_IMPORT_ZIP_MB, or None if unlimited."""
    raw = os.environ.get("WAB_MAX_IMPORT_ZIP_MB", "").strip()
    if not raw:
        return None
    try:
        mb = int(raw)
    except ValueError as exc:
        raise ValueError(
            f"WAB_MAX_IMPORT_ZIP_MB must be a positive integer (MiB), got: {raw!r}"
        ) from exc
    if mb <= 0:
        raise ValueError(f"WAB_MAX_IMPORT_ZIP_MB must be > 0, got: {mb}")
    return mb * 1024 * 1024


def _sanitize_display_filename(raw_name: str | None) -> str:
    """Return a clean basename safe for UI display and iOS chat-title fallback."""
    if not raw_name:
        return "export.zip"
    base = os.path.basename(raw_name.replace("\\", "/")).strip()
    cleaned = "".join(ch for ch in base if ord(ch) >= 32 and ord(ch) != 127).strip()
    if not cleaned:
        return "export.zip"
    if not cleaned.lower().endswith(".zip"):
        cleaned = f"{cleaned}.zip"
    return cleaned[:200]


def _validate_upload_id(upload_id: str) -> str:
    """Validate that upload_id matches our generated 32-hex-char token format."""
    cleaned = (upload_id or "").strip().lower()
    if not _UPLOAD_ID_RE.fullmatch(cleaned):
        raise ExportImportValidationError("Invalid upload_id.")
    return cleaned


@dataclass
class StagedUpload:
    """Metadata for a streamed export ZIP waiting for user confirmation."""

    upload_id: str
    path: Path
    display_filename: str
    size_bytes: int
    created_at: float = field(default_factory=time.time)


@dataclass
class ExportImportJob:
    """Runtime state of a single background export ZIP import job."""

    job_id: str
    upload_id: str
    chat_title: str
    status: str = "queued"  # queued | running | done | error
    phase: str = "preparing"  # preparing | parsing | importing | indexing | done | error
    message: str = "Preparing import…"
    percent: int = 0
    result: dict[str, Any] | None = None
    error: str | None = None
    created_at: float = field(default_factory=time.time)
    finished_at: float | None = None

    def to_dict(self) -> dict[str, Any]:
        """Serialize job status for JSON API polling."""
        return {
            "job_id": self.job_id,
            "status": self.status,
            "phase": self.phase,
            "message": self.message,
            "percent": self.percent,
            "chat_title": self.chat_title,
            "result": self.result,
            "error": self.error,
        }


def _no_interactive_prompt(_prompt: str) -> str:
    return ""


def build_import_config(
    output_root: Path,
    me_values: list[str],
    date_order: str | None,
    chat_title: str | None,
    force_group: bool,
    extra_markers: list[str],
    extra_attached: list[str],
    timezone_name: str | None,
    exif_timestamps: bool,
    link_duplicates: bool,
    merge_into: str | None,
    no_merge: bool,
    chat_type_override: str | None = None,
) -> ImportConfig:
    """Build an explicit non-interactive ImportConfig for browser ZIP imports."""
    return ImportConfig(
        output_root=str(output_root),
        me_values=me_values,
        date_order=date_order,
        chat_title=chat_title,
        force_group=force_group,
        extra_markers=extra_markers,
        extra_attached=extra_attached,
        timezone_name=timezone_name,
        exif_timestamps=exif_timestamps,
        link_duplicates=link_duplicates,
        dry_run=False,
        set_file_times_fn=set_file_times,
        merge_into=merge_into,
        no_merge=no_merge,
        interactive=False,
        prompt_fn=_no_interactive_prompt,
        chat_type_override=chat_type_override,
    )


def _serialize_import_result(res: ZipImportResult, indexed: bool) -> dict[str, Any]:
    """Convert ZipImportResult into a JSON-serializable summary payload."""
    return {
        "chat_id": res.chat_id,
        "chat_type": res.chat_type,
        "chat_title": res.chat_title,
        "platform": res.platform,
        "date_order": res.date_order,
        "messages_inserted": res.messages_inserted,
        "messages_upgraded": res.messages_upgraded,
        "messages_skipped": res.messages_skipped,
        "media_copied": res.media_copied,
        "media_reused": res.media_reused,
        "media_missing": res.media_missing,
        "merged_into_live": res.merged_into_live,
        "fts_indexed": indexed,
    }


def _auto_index_imported_chat(
    ctx: ViewerContext,
    chat_id: str,
    chat_type: str,
    logger: logging.Logger,
) -> bool:
    """Update FTS5 search index for the imported or merged chat without duplicating postings."""
    if ctx.source_type is None or ctx.wa_db_path is None:
        return False
    try:
        cache_conn = ctx.get_cache()
        with ctx.cache_write_lock:
            already_indexed = (
                cache_conn.execute(
                    "SELECT 1 FROM indexed_chats WHERE chat_id = ? AND chat_type = ?",
                    (chat_id, chat_type),
                ).fetchone()
                is not None
            )
        if already_indexed:
            rebuild_indexed_fts(ctx, (chat_id, chat_type))
        else:
            with ctx.cache_write_lock:
                _build_fts_chat(
                    cache_conn,
                    ctx.source_type,
                    ctx.wa_db_path,
                    chat_id,
                    chat_type,
                )
        if ctx.source_type == "preserved_only":
            with ctx.cache_write_lock:
                _save_source_stamp(cache_conn, ctx.wa_db_path)
        return True
    except Exception as exc:
        logger.warning(f"FTS auto-indexing failed for imported chat {chat_id}: {exc}")
        return False


class _JobProgressLogHandler(logging.Handler):
    """Lightweight logging handler translating importer milestones into job state updates."""

    def __init__(self, job: ExportImportJob, lock: threading.Lock) -> None:
        super().__init__(level=logging.INFO)
        self._job = job
        self._lock = lock

    def emit(self, record: logging.LogRecord) -> None:
        msg = record.getMessage()
        with self._lock:
            if "Importing" in msg and self._job.phase in ("preparing", "parsing"):
                self._job.phase = "importing"
                self._job.percent = max(self._job.percent, 35)
                self._job.message = "Writing messages and media…"


class ExportImportJobManager:
    """Manages staged ZIP uploads and single-flight background export ZIP import jobs."""

    def __init__(self, output_root: Path, max_staged_uploads: int = _MAX_STAGED_UPLOADS) -> None:
        self._output_root = output_root
        self._staging_dir = output_root / "Whatsapp Databases" / _STAGING_DIR_NAME
        self._max_staged_uploads = max(1, int(max_staged_uploads))
        self._lock = threading.Lock()
        self._staged: dict[str, StagedUpload] = {}
        self._jobs: dict[str, ExportImportJob] = {}
        self._active_job_id: str | None = None
        atexit.register(self.cleanup_all)

    def _is_upload_in_use_locked(self, upload_id: str) -> bool:
        return any(
            j.upload_id == upload_id and j.status in ("queued", "running")
            for j in self._jobs.values()
        )

    def _evict_excess_staged_locked(self, reserve_slots: int) -> None:
        """Evict oldest unclaimed staged uploads so disk usage stays bounded."""
        unclaimed = sorted(
            (item for uid, item in self._staged.items() if not self._is_upload_in_use_locked(uid)),
            key=lambda item: item.created_at,
        )
        max_keep = max(0, self._max_staged_uploads - reserve_slots)
        while len(unclaimed) > max_keep:
            oldest = unclaimed.pop(0)
            self._staged.pop(oldest.upload_id, None)
            oldest.path.unlink(missing_ok=True)

    def _prune_expired_locked(self) -> None:
        """Remove expired staged uploads and finished job records (caller holds _lock)."""
        now = time.time()
        expired_uploads = [
            uid
            for uid, item in self._staged.items()
            if (now - item.created_at) > _STAGING_TTL_SECONDS
            and not any(
                j.upload_id == uid and j.status in ("queued", "running")
                for j in self._jobs.values()
            )
        ]
        for uid in expired_uploads:
            item = self._staged.pop(uid)
            item.path.unlink(missing_ok=True)

        expired_jobs = [
            jid
            for jid, job in self._jobs.items()
            if job.finished_at is not None and (now - job.finished_at) > _JOB_TTL_SECONDS
        ]
        for jid in expired_jobs:
            self._jobs.pop(jid, None)

    def spool_upload(
        self,
        stream: IO[bytes],
        raw_filename: str | None,
        max_bytes: int | None,
    ) -> StagedUpload:
        """Stream an incoming ZIP upload directly to disk inside the staging directory."""
        display_filename = _sanitize_display_filename(raw_filename)
        upload_id = uuid.uuid4().hex
        self._staging_dir.mkdir(parents=True, exist_ok=True)
        dest_path = self._staging_dir / f"{upload_id}.zip"

        total_bytes = 0
        try:
            with open(dest_path, "wb") as out_f:
                while True:
                    chunk = stream.read(_STREAM_CHUNK_BYTES)
                    if not chunk:
                        break
                    total_bytes += len(chunk)
                    if max_bytes is not None and total_bytes > max_bytes:
                        limit_mb = max_bytes // (1024 * 1024)
                        raise ExportImportTooLargeError(
                            f"Uploaded ZIP exceeds WAB_MAX_IMPORT_ZIP_MB limit ({limit_mb} MiB)."
                        )
                    out_f.write(chunk)
        except Exception:
            dest_path.unlink(missing_ok=True)
            raise

        if total_bytes == 0:
            dest_path.unlink(missing_ok=True)
            raise ExportImportValidationError("Uploaded file is empty.")

        staged = StagedUpload(
            upload_id=upload_id,
            path=dest_path,
            display_filename=display_filename,
            size_bytes=total_bytes,
        )
        with self._lock:
            self._prune_expired_locked()
            self._evict_excess_staged_locked(reserve_slots=1)
            self._staged[upload_id] = staged
        return staged

    def inspect_staged(
        self,
        upload_id: str,
        date_order: str | None,
        chat_title: str | None,
        force_group: bool,
        timezone_name: str | None,
        extra_markers: list[str],
        extra_attached: list[str],
        target_chat_id: str | None,
        chat_type_override: str | None = None,
    ) -> dict[str, Any]:
        """Inspect a previously staged ZIP without writing to any archive database."""
        uid = _validate_upload_id(upload_id)
        with self._lock:
            self._prune_expired_locked()
            staged = self._staged.get(uid)
        if staged is None or not staged.path.is_file():
            raise ExportImportValidationError(
                "Staged upload not found or expired. Please upload the ZIP file again."
            )

        options = ExportInspectionOptions(
            output_root=str(self._output_root),
            display_filename=staged.display_filename,
            date_order=date_order,
            chat_title=chat_title,
            force_group=force_group,
            timezone_name=timezone_name,
            extra_markers=extra_markers,
            extra_attached=extra_attached,
            target_chat_id=target_chat_id,
            chat_type_override=chat_type_override,
        )
        try:
            payload = inspect_export_zip(str(staged.path), options)
        except zipfile.BadZipFile as exc:
            self.delete_staged(uid)
            raise ExportImportValidationError(
                f"Invalid or corrupted ZIP archive: {staged.display_filename}"
            ) from exc
        except ValueError as exc:
            raise ExportImportValidationError(str(exc)) from exc

        payload["upload_id"] = uid
        payload["zip_size_bytes"] = staged.size_bytes
        return payload

    def delete_staged(self, upload_id: str) -> bool:
        """Delete a staged upload file immediately if no active job is using it."""
        uid = _validate_upload_id(upload_id)
        with self._lock:
            if any(
                j.upload_id == uid and j.status in ("queued", "running")
                for j in self._jobs.values()
            ):
                return False
            staged = self._staged.pop(uid, None)
        if staged is None:
            return False
        staged.path.unlink(missing_ok=True)
        return True

    def start_import(
        self,
        ctx: ViewerContext,
        upload_id: str,
        config: ImportConfig,
        chat_title_hint: str,
    ) -> ExportImportJob:
        """Validate config synchronously and start a background import job for a staged ZIP."""
        uid = _validate_upload_id(upload_id)
        try:
            if config.date_order is not None and config.date_order not in VALID_DATE_ORDERS:
                raise ValueError(
                    f"Invalid date_order {config.date_order!r}; choose from {', '.join(VALID_DATE_ORDERS)}"
                )
            if config.chat_type_override is not None and config.chat_type_override not in (
                "contact",
                "group",
            ):
                raise ValueError(
                    f"Invalid chat_type {config.chat_type_override!r}; expected 'contact' or 'group'."
                )
            resolve_timezone(config.timezone_name)
            compile_extra_attached_patterns(config.extra_attached)
            MeMatcher(config.me_values)
        except ValueError as exc:
            raise ExportImportValidationError(str(exc)) from exc

        with self._lock:
            self._prune_expired_locked()
            if self._active_job_id is not None:
                active = self._jobs.get(self._active_job_id)
                if active is not None and active.status in ("queued", "running"):
                    raise ExportImportBusyError(
                        "Another chat export import is already running. Please wait for it to finish."
                    )
            staged = self._staged.get(uid)
            if staged is None or not staged.path.is_file():
                raise ExportImportValidationError(
                    "Staged upload not found or expired. Please upload the ZIP file again."
                )

            job_id = uuid.uuid4().hex
            job = ExportImportJob(
                job_id=job_id,
                upload_id=uid,
                chat_title=chat_title_hint or staged.display_filename,
            )
            self._jobs[job_id] = job
            self._active_job_id = job_id

        worker = threading.Thread(
            target=self._run_job,
            args=(ctx, job, staged, config),
            daemon=True,
            name=f"wab-export-import-{job_id[:8]}",
        )
        worker.start()
        return job

    def get_job(self, job_id: str) -> ExportImportJob | None:
        """Return a job by ID if present."""
        with self._lock:
            self._prune_expired_locked()
            return self._jobs.get(job_id)

    def _run_job(
        self,
        ctx: ViewerContext,
        job: ExportImportJob,
        staged: StagedUpload,
        config: ImportConfig,
    ) -> None:
        logger = _IMPORT_LOGGER

        def _on_progress(phase: str, current: int, total: int) -> None:
            with self._lock:
                if phase == "importing":
                    job.phase = "importing"
                    ratio = (current / total) if total > 0 else 1.0
                    pct = 15 + int(round(70.0 * min(1.0, max(0.0, ratio))))
                    job.percent = max(job.percent, min(84, pct))
                    job.message = "Writing messages and media…"

        run_config = replace(config, progress_cb=_on_progress)

        with self._lock:
            job.status = "running"
            job.phase = "parsing"
            job.percent = 15
            job.message = "Parsing chat export…"

        try:
            res = import_single_zip(str(staged.path), run_config, logger)

            # Expose newly created preserved_messages.db to live archives immediately
            if ctx.preserved_db_path is None:
                pres_path = Path(preservation.get_preserved_db_path(str(ctx.output_root)))
                if pres_path.is_file():
                    ctx.preserved_db_path = pres_path

            ctx.invalidate_contacts_cache()

            with self._lock:
                job.phase = "indexing"
                job.percent = 85
                job.message = "Updating search index…"
                job.chat_title = res.chat_title

            indexed = _auto_index_imported_chat(ctx, res.chat_id, res.chat_type, logger)

            with self._lock:
                job.status = "done"
                job.phase = "done"
                job.percent = 100
                job.message = "Import complete."
                job.result = _serialize_import_result(res, indexed)
                job.finished_at = time.time()
                if self._active_job_id == job.job_id:
                    self._active_job_id = None
        except Exception as exc:
            with self._lock:
                job.status = "error"
                job.phase = "error"
                job.percent = 100
                job.message = "Import failed."
                job.error = str(exc)
                job.finished_at = time.time()
                if self._active_job_id == job.job_id:
                    self._active_job_id = None
        finally:
            ctx.close_thread_conns()
            with self._lock:
                self._staged.pop(staged.upload_id, None)
            staged.path.unlink(missing_ok=True)
            self._remove_staging_dir_if_empty()

    def _remove_staging_dir_if_empty(self) -> None:
        try:
            if self._staging_dir.is_dir() and not any(self._staging_dir.iterdir()):
                self._staging_dir.rmdir()
        except OSError:
            pass

    def cleanup_all(self) -> None:
        """Delete any leftover staged ZIP files on interpreter shutdown."""
        with self._lock:
            self._staged.clear()
        if self._staging_dir.is_dir():
            shutil.rmtree(self._staging_dir, ignore_errors=True)
