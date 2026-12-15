"""Per-chat static export API endpoints."""

from __future__ import annotations

from flask import Blueprint, jsonify, request, send_file

from ..context import get_viewer_context
from ..export import ExportOptions, estimate_chat_export

bp = Blueprint("export", __name__)


def _parse_optional_ms(raw: object) -> int | None:
    """Parse an optional Unix-ms integer parameter."""
    if raw is None or raw == "":
        return None
    try:
        return int(float(str(raw)))
    except (ValueError, TypeError):
        return None


@bp.route("/api/export/estimate")
def api_export_estimate():
    """Return message count, media count/bytes, video count/bytes, and word estimate."""
    ctx = get_viewer_context()
    chat_id = (request.args.get("chat_id") or "").strip()
    chat_type = (request.args.get("chat_type") or "").strip()
    if not chat_id:
        return jsonify({"error": "chat_id is required"}), 400
    start_ms = _parse_optional_ms(request.args.get("start_ms"))
    end_ms = _parse_optional_ms(request.args.get("end_ms"))
    result = estimate_chat_export(ctx, chat_id, chat_type, start_ms, end_ms)
    return jsonify(result)


@bp.route("/api/export/start", methods=["POST"])
def api_export_start():
    """Start a background per-chat export job."""
    ctx = get_viewer_context()
    data = request.get_json(silent=True) or {}
    chat_id = str(data.get("chat_id") or "").strip()
    chat_type = str(data.get("chat_type") or "").strip()
    export_format = str(data.get("format") or "md").strip().lower()
    if not chat_id:
        return jsonify({"error": "chat_id is required"}), 400
    if export_format not in ("md", "html"):
        return jsonify({"error": f"Unsupported export format: {export_format}"}), 400

    include_media = bool(data.get("include_media", False)) if export_format == "html" else False
    include_videos = bool(data.get("include_videos", True)) if include_media else False
    start_ms = _parse_optional_ms(data.get("start_ms"))
    end_ms = _parse_optional_ms(data.get("end_ms"))

    options = ExportOptions(
        chat_id=chat_id,
        chat_type=chat_type,
        export_format=export_format,
        include_media=include_media,
        include_videos=include_videos,
        start_ms=start_ms,
        end_ms=end_ms,
    )
    job = ctx.export_jobs.start_job(ctx, options)
    return jsonify({"job_id": job.job_id, "filename": job.filename})


@bp.route("/api/export/status/<job_id>")
def api_export_status(job_id: str):
    """Return current progress and status for an export job."""
    ctx = get_viewer_context()
    job = ctx.export_jobs.get_job(job_id)
    if job is None:
        return jsonify({"error": "Export job not found"}), 404
    return jsonify(job.to_dict())


@bp.route("/api/export/download/<job_id>")
def api_export_download(job_id: str):
    """Stream the completed export file as an attachment."""
    ctx = get_viewer_context()
    job = ctx.export_jobs.get_job(job_id)
    if job is None:
        return jsonify({"error": "Export job not found"}), 404
    if job.status != "ready" or job.file_path is None or not job.file_path.is_file():
        return jsonify({"error": "Export file is not ready"}), 409

    if job.filename.endswith(".zip"):
        mimetype = "application/zip"
    elif job.filename.endswith(".html"):
        mimetype = "text/html; charset=utf-8"
    else:
        mimetype = "text/markdown; charset=utf-8"

    return send_file(
        job.file_path,
        mimetype=mimetype,
        as_attachment=True,
        download_name=job.filename,
    )


@bp.route("/api/export/cancel/<job_id>", methods=["POST"])
def api_export_cancel(job_id: str):
    """Request cancellation of a running export job."""
    ctx = get_viewer_context()
    ok = ctx.export_jobs.cancel_job(job_id)
    if not ok:
        return jsonify({"error": "Export job not found"}), 404
    return jsonify({"cancelled": True})
