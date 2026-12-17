"""Background export job manager with progress tracking, cancellation, and cleanup."""

from __future__ import annotations

import atexit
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
_MAX_CONCURRENT_JOBS = 2
_SAFE_FILENAME_RE = re.compile(r"[^\w\s.-]+", re.UNICODE)


class ExportBusyError(RuntimeError):
    """Raised when the concurrent export job limit has been reached."""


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
        atexit.register(self.cleanup_all)

    def _cleanup_expired_locked(self) -> None:
        """Evict finished export jobs older than _JOB_TTL_SECONDS (caller holds _lock)."""
        now = time.time()
        expired_ids = [
            jid
            for jid, job in self._jobs.items()
            if job.finished_at is not None and (now - job.finished_at) > _JOB_TTL_SECONDS
        ]
        for jid in expired_ids:
            job = self._jobs.pop(jid)
            if job.temp_dir and job.temp_dir.exists():
                shutil.rmtree(job.temp_dir, ignore_errors=True)

    def start_job(self, ctx: ViewerContext, options: ExportOptions) -> ExportJob:
        """Create and start a background export job."""
        with self._lock:
            self._cleanup_expired_locked()
            active = sum(1 for j in self._jobs.values() if j.status in ("queued", "running"))
            if active >= _MAX_CONCURRENT_JOBS:
                raise ExportBusyError(
                    "Too many concurrent export jobs. Please wait for an active export to finish."
                )
            job_id = uuid.uuid4().hex[:12]
            tmp_dir = Path(tempfile.mkdtemp(prefix=f"wab_export_{job_id}_"))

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
            if cancelled_late and job.temp_dir and job.temp_dir.exists():
                shutil.rmtree(job.temp_dir, ignore_errors=True)
        except InterruptedError:
            with self._lock:
                job.status = "cancelled"
                job.phase = "cancelled"
                job.finished_at = time.time()
            if job.temp_dir and job.temp_dir.exists():
                shutil.rmtree(job.temp_dir, ignore_errors=True)
        except Exception as exc:
            with self._lock:
                job.status = "error"
                job.phase = "error"
                job.error = str(exc)
                job.finished_at = time.time()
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
            jobs = list(self._jobs.values())
            self._jobs.clear()
        for job in jobs:
            if job.temp_dir and job.temp_dir.exists():
                shutil.rmtree(job.temp_dir, ignore_errors=True)
