"""Background export job manager with progress tracking, cancellation, and cleanup."""

from __future__ import annotations

import atexit
import os
import re
import shutil
import tempfile
import threading
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any

from .fetcher import ExportOptions, get_export_chat_meta
from .html_exporter import export_chat_html
from .markdown import export_chat_markdown

if TYPE_CHECKING:
    from ..context import ViewerContext

_JOB_TTL_SECONDS = 1800
_REAPER_RETRY_SECONDS = 30.0
_MAX_CONCURRENT_JOBS = 2
_SAFE_FILENAME_RE = re.compile(r"[^\w\s.-]+", re.UNICODE)


class ExportBusyError(RuntimeError):
    """Raised when the concurrent export job limit has been reached."""


def _resolve_export_temp_root() -> Path | None:
    """Return configured export staging root from WAB_EXPORT_TMP_DIR, or None for system temp."""
    raw = os.environ.get("WAB_EXPORT_TMP_DIR", "").strip()
    if not raw:
        return None
    root = Path(raw).expanduser().resolve()
    root.mkdir(parents=True, exist_ok=True)
    return root


def _sanitize_filename_part(name: str) -> str:
    """Sanitize a chat title for use in a download filename."""
    cleaned = _SAFE_FILENAME_RE.sub("", name).strip()
    cleaned = re.sub(r"\s+", "_", cleaned)
    return cleaned[:64] or "chat"


@dataclass
class ExportJob:
    """State of a single background export job."""

    job_id: str
    options: ExportOptions
    status: str = "queued"  # queued | running | ready | cancelled | error
    phase: str = "preparing"
    current: int = 0
    total: int = 0
    filename: str = ""
    file_path: Path | None = None
    temp_dir: Path | None = None
    size_bytes: int = 0
    error: str | None = None
    cancel_requested: bool = False
    active_downloads: int = 0
    created_at: float = field(default_factory=time.time)
    finished_at: float | None = None

    def to_dict(self) -> dict[str, Any]:
        """Serialize job status for JSON API responses."""
        return {
            "job_id": self.job_id,
            "status": self.status,
            "phase": self.phase,
            "current": self.current,
            "total": self.total,
            "filename": self.filename,
            "size_bytes": self.size_bytes,
            "error": self.error,
        }


class ExportJobManager:
    """Manages background per-chat export jobs and temporary output files."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._jobs: dict[str, ExportJob] = {}
        self._reaper_timer: threading.Timer | None = None
        atexit.register(self.cleanup_all)

    def _schedule_reaper_locked(self) -> None:
        """Schedule a single daemon timer for the next finished job expiry (caller holds _lock)."""
        if self._reaper_timer is not None:
            self._reaper_timer.cancel()
            self._reaper_timer = None

        now = time.time()
        next_delay: float | None = None
        for job in self._jobs.values():
            if job.finished_at is None:
                continue
            remaining = (job.finished_at + _JOB_TTL_SECONDS) - now
            delay = _REAPER_RETRY_SECONDS if remaining <= 0 else remaining + 0.5
            if next_delay is None or delay < next_delay:
                next_delay = delay

        if next_delay is not None:
            timer = threading.Timer(next_delay, self._reaper_tick)
            timer.daemon = True
            timer.name = "wab-export-reaper"
            timer.start()
            self._reaper_timer = timer

    def _reaper_tick(self) -> None:
        """Background timer callback that reaps expired export artifacts."""
        with self._lock:
            self._reaper_timer = None
            self._cleanup_expired_locked()
            self._schedule_reaper_locked()

    def _cleanup_expired_locked(self) -> None:
        """Evict finished export jobs older than _JOB_TTL_SECONDS (caller holds _lock)."""
        now = time.time()
        expired_ids = [
            jid
            for jid, job in self._jobs.items()
            if job.finished_at is not None
            and job.active_downloads <= 0
            and (now - job.finished_at) > _JOB_TTL_SECONDS
        ]
        for jid in expired_ids:
            job = self._jobs[jid]
            if job.temp_dir and job.temp_dir.exists():
                try:
                    shutil.rmtree(job.temp_dir)
                except OSError:
                    # Keep entry so a later sweep retries once open handles close (e.g. Windows).
                    continue
            self._jobs.pop(jid, None)

    def start_job(self, ctx: ViewerContext, options: ExportOptions) -> ExportJob:
        """Create and start a background export job."""
        temp_root = _resolve_export_temp_root()
        with self._lock:
            self._cleanup_expired_locked()
            active = sum(1 for j in self._jobs.values() if j.status in ("queued", "running"))
            if active >= _MAX_CONCURRENT_JOBS:
                raise ExportBusyError(
                    "Too many concurrent export jobs. Please wait for an active export to finish."
                )
            job_id = uuid.uuid4().hex[:12]
            tmp_dir = Path(
                tempfile.mkdtemp(
                    prefix=f"wab_export_{job_id}_",
                    dir=str(temp_root) if temp_root is not None else None,
                )
            )

            meta = get_export_chat_meta(ctx, options.chat_id, options.chat_type)
            safe_title = _sanitize_filename_part(meta["title"])
            date_stamp = time.strftime("%Y-%m-%d")
            if options.export_format == "md":
                ext = ".md"
            elif options.include_media:
                ext = ".zip"
            else:
                ext = ".html"
            filename = f"WhatsApp_{safe_title}_{date_stamp}{ext}"
            dest_path = tmp_dir / filename

            job = ExportJob(
                job_id=job_id,
                options=options,
                status="running",
                phase="exporting",
                filename=filename,
                file_path=dest_path,
                temp_dir=tmp_dir,
            )
            self._jobs[job_id] = job

        thread = threading.Thread(
            target=self._run_job,
            args=(ctx, job),
            daemon=True,
            name=f"wab-export-{job_id}",
        )
        thread.start()
        return job

    def _run_job(self, ctx: ViewerContext, job: ExportJob) -> None:
        """Execute a background chat export job and update status/cleanup."""

        def _progress(cur: int, tot: int) -> None:
            with self._lock:
                job.current = cur
                if tot > 0:
                    job.total = tot

        def _is_cancelled() -> bool:
            with self._lock:
                return job.cancel_requested

        try:
            assert job.file_path is not None
            if job.options.export_format == "md":
                res = export_chat_markdown(
                    ctx,
                    job.options,
                    job.file_path,
                    progress_cb=_progress,
                    cancel_check=_is_cancelled,
                )
            else:
                res = export_chat_html(
                    ctx,
                    job.options,
                    job.file_path,
                    progress_cb=_progress,
                    cancel_check=_is_cancelled,
                )
            cancelled_late = False
            with self._lock:
                if job.cancel_requested:
                    job.status = "cancelled"
                    job.phase = "cancelled"
                    job.finished_at = job.finished_at or time.time()
                    cancelled_late = True
                else:
                    job.status = "ready"
                    job.phase = "ready"
                    job.size_bytes = int(res.get("size_bytes") or 0)
                    job.finished_at = time.time()
                self._schedule_reaper_locked()
            if cancelled_late and job.temp_dir and job.temp_dir.exists():
                shutil.rmtree(job.temp_dir, ignore_errors=True)
        except InterruptedError:
            with self._lock:
                job.status = "cancelled"
                job.phase = "cancelled"
                job.finished_at = time.time()
                self._schedule_reaper_locked()
            if job.temp_dir and job.temp_dir.exists():
                shutil.rmtree(job.temp_dir, ignore_errors=True)
        except Exception as exc:
            with self._lock:
                job.status = "error"
                job.phase = "error"
                job.error = str(exc)
                job.finished_at = time.time()
                self._schedule_reaper_locked()
            if job.temp_dir and job.temp_dir.exists():
                shutil.rmtree(job.temp_dir, ignore_errors=True)
        finally:
            ctx.close_thread_conns()

    def get_job(self, job_id: str) -> ExportJob | None:
        """Return job by ID, or None if unknown."""
        with self._lock:
            self._cleanup_expired_locked()
            return self._jobs.get(job_id)

    def get_job_snapshot(self, job_id: str) -> dict[str, Any] | None:
        """Return a thread-safe serialized snapshot of a job under lock."""
        with self._lock:
            self._cleanup_expired_locked()
            job = self._jobs.get(job_id)
            if job is None:
                return None
            snap = job.to_dict()
            snap["file_path"] = job.file_path
            return snap

    def get_download_info(self, job_id: str) -> tuple[str, Path | None, str] | None:
        """Return `(status, file_path, filename)` under lock for safe download checks."""
        with self._lock:
            self._cleanup_expired_locked()
            job = self._jobs.get(job_id)
            if job is None:
                return None
            return job.status, job.file_path, job.filename

    def acquire_download(self, job_id: str) -> tuple[str, Path | None, str] | None:
        """Acquire a download lease on a ready job so TTL expiry cannot delete it mid-stream."""
        with self._lock:
            self._cleanup_expired_locked()
            job = self._jobs.get(job_id)
            if job is None:
                return None
            if job.status == "ready" and job.file_path is not None and job.file_path.is_file():
                job.active_downloads += 1
            return job.status, job.file_path, job.filename

    def release_download(self, job_id: str) -> None:
        """Release a download lease and reap the job if its TTL has already elapsed."""
        with self._lock:
            job = self._jobs.get(job_id)
            if job is not None and job.active_downloads > 0:
                job.active_downloads -= 1
            self._cleanup_expired_locked()
            self._schedule_reaper_locked()

    def cancel_job(self, job_id: str) -> bool:
        """Request cancellation of a running job."""
        with self._lock:
            self._cleanup_expired_locked()
            job = self._jobs.get(job_id)
            if job is None:
                return False
            job.cancel_requested = True
            if job.status in ("queued", "running"):
                job.status = "cancelled"
                job.phase = "cancelled"
                job.finished_at = time.time()
            return True

    def cleanup_job(self, job_id: str) -> None:
        """Remove job temp files and entry after download."""
        with self._lock:
            job = self._jobs.pop(job_id, None)
        if job and job.temp_dir and job.temp_dir.exists():
            shutil.rmtree(job.temp_dir, ignore_errors=True)

    def cleanup_expired(self) -> None:
        """Clean up expired jobs."""
        with self._lock:
            self._cleanup_expired_locked()

    def cleanup_all(self) -> None:
        """Remove all remaining export temp directories on process shutdown."""
        with self._lock:
            if self._reaper_timer is not None:
                self._reaper_timer.cancel()
                self._reaper_timer = None
            jobs = list(self._jobs.values())
            self._jobs.clear()
        for job in jobs:
            if job.temp_dir and job.temp_dir.exists():
                shutil.rmtree(job.temp_dir, ignore_errors=True)
