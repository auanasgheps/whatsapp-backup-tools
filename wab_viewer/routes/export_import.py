"""Browser drag-and-drop WhatsApp export ZIP inspection and import API routes."""

from __future__ import annotations

from typing import Any

from flask import Blueprint, current_app, jsonify, request

from ..context import get_viewer_context
from ..export_import_jobs import (
    ExportImportBusyError,
    ExportImportJobManager,
    ExportImportTooLargeError,
    ExportImportValidationError,
    build_import_config,
    resolve_max_import_zip_bytes,
)

bp = Blueprint("export_import", __name__)


def _get_manager() -> ExportImportJobManager:
    mgr = current_app.extensions.get("export_import_jobs")
    if mgr is None:
        ctx = get_viewer_context()
        mgr = ExportImportJobManager(ctx.output_root)
        current_app.extensions["export_import_jobs"] = mgr
    return mgr


def _clean_optional_str(value: Any) -> str | None:
    if value is None:
        return None
    text = str(value).strip()
    return text or None


def _clean_str_list(value: Any) -> list[str]:
    if value is None:
        return []
    if isinstance(value, str):
        return [line.strip() for line in value.splitlines() if line.strip()]
    if isinstance(value, list):
        return [str(item).strip() for item in value if str(item).strip()]
    return []


@bp.route("/api/export-import/inspect", methods=["POST"])
def api_export_import_inspect():
    """Upload (streamed to disk) or re-inspect a staged WhatsApp export ZIP read-only."""
    mgr = _get_manager()

    if request.is_json:
        body = request.get_json(silent=True) or {}
        upload_id = str(body.get("upload_id") or "").strip()
        try:
            payload = mgr.inspect_staged(
                upload_id=upload_id,
                date_order=_clean_optional_str(body.get("date_order")),
                chat_title=_clean_optional_str(body.get("chat_title")),
                force_group=bool(body.get("force_group", False)),
                timezone_name=_clean_optional_str(body.get("timezone")),
                extra_markers=_clean_str_list(body.get("extra_markers")),
                extra_attached=_clean_str_list(body.get("extra_attached")),
                target_chat_id=_clean_optional_str(body.get("target_chat_id")),
                chat_type_override=_clean_optional_str(body.get("chat_type")),
            )
        except ExportImportValidationError as exc:
            return jsonify({"error": str(exc)}), 400
        return jsonify(payload)

    try:
        max_bytes = resolve_max_import_zip_bytes()
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 500

    if request.content_type and request.content_type.startswith("multipart/form-data"):
        uploaded = request.files.get("file")
        if uploaded is None:
            return jsonify({"error": "No ZIP file provided."}), 400
        stream = uploaded.stream
        raw_filename = uploaded.filename
        params = request.form
    else:
        stream = request.stream
        raw_filename = request.headers.get("X-Upload-Filename") or request.args.get("filename")
        params = request.args

    timezone_name = _clean_optional_str(params.get("timezone"))
    extra_markers = _clean_str_list(params.get("extra_markers"))
    extra_attached = _clean_str_list(params.get("extra_attached"))
    date_order = _clean_optional_str(params.get("date_order"))
    chat_title = _clean_optional_str(params.get("chat_title"))
    force_group = params.get("force_group", "").lower() in ("1", "true", "yes")
    target_chat_id = _clean_optional_str(params.get("target_chat_id"))
    chat_type_override = _clean_optional_str(params.get("chat_type"))

    try:
        staged = mgr.spool_upload(stream, raw_filename, max_bytes)
        payload = mgr.inspect_staged(
            upload_id=staged.upload_id,
            date_order=date_order,
            chat_title=chat_title,
            force_group=force_group,
            timezone_name=timezone_name,
            extra_markers=extra_markers,
            extra_attached=extra_attached,
            target_chat_id=target_chat_id,
            chat_type_override=chat_type_override,
        )
    except ExportImportTooLargeError as exc:
        return jsonify({"error": str(exc)}), 413
    except ExportImportValidationError as exc:
        return jsonify({"error": str(exc)}), 400
    return jsonify(payload)


@bp.route("/api/export-import/start", methods=["POST"])
def api_export_import_start():
    """Start an atomic background import job for a previously inspected ZIP upload."""
    ctx = get_viewer_context()
    mgr = _get_manager()
    body = request.get_json(silent=True) or {}

    upload_id = str(body.get("upload_id") or "").strip()
    me_values = _clean_str_list(body.get("me"))
    if not me_values:
        return jsonify({"error": "Please select at least one sender as you."}), 400

    date_order = _clean_optional_str(body.get("date_order"))
    chat_title = _clean_optional_str(body.get("chat_title"))
    force_group = bool(body.get("force_group", False))
    chat_type_override = _clean_optional_str(body.get("chat_type"))
    timezone_name = _clean_optional_str(body.get("timezone"))
    extra_markers = _clean_str_list(body.get("extra_markers"))
    extra_attached = _clean_str_list(body.get("extra_attached"))
    exif_timestamps = bool(body.get("exif_timestamps", False))
    link_duplicates = bool(body.get("link_duplicates", False))
    merge_into = _clean_optional_str(body.get("merge_into"))
    if merge_into is not None and body.get("no_merge") is True:
        return jsonify({"error": "Cannot combine merge_into with no_merge=true."}), 400
    no_merge = bool(body.get("no_merge", merge_into is None))

    config = build_import_config(
        output_root=ctx.output_root,
        me_values=me_values,
        date_order=date_order,
        chat_title=chat_title,
        force_group=force_group,
        extra_markers=extra_markers,
        extra_attached=extra_attached,
        timezone_name=timezone_name,
        exif_timestamps=exif_timestamps,
        link_duplicates=link_duplicates,
        merge_into=merge_into,
        no_merge=no_merge,
        chat_type_override=chat_type_override,
    )
    try:
        job = mgr.start_import(ctx, upload_id, config, chat_title or "")
    except ExportImportBusyError as exc:
        return jsonify({"error": str(exc)}), 409
    except ExportImportValidationError as exc:
        return jsonify({"error": str(exc)}), 400
    return jsonify(job.to_dict()), 202


@bp.route("/api/export-import/status/<job_id>")
def api_export_import_status(job_id: str):
    """Poll status and progress for an export ZIP import background job."""
    mgr = _get_manager()
    job = mgr.get_job(job_id)
    if job is None:
        return jsonify({"error": "Import job not found."}), 404
    return jsonify(job.to_dict())


@bp.route("/api/export-import/staging/<upload_id>", methods=["DELETE"])
def api_export_import_delete_staging(upload_id: str):
    """Delete a staged ZIP file when the user cancels the import dialog."""
    mgr = _get_manager()
    try:
        deleted = mgr.delete_staged(upload_id)
    except ExportImportValidationError as exc:
        return jsonify({"error": str(exc)}), 400
    return jsonify({"ok": True, "deleted": deleted})
