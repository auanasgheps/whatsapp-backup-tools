"""Audio transcoding and STT HTTP multipart client."""

from __future__ import annotations

import http.client
import json
import mimetypes
import shutil
import subprocess
import sys
import tempfile
import threading
import urllib.error
import urllib.request
import uuid
from collections.abc import Callable
from pathlib import Path
from typing import Any

from ..db_cache import validate_endpoint_url
from .cleanup import is_hallucinated_repetition, strip_hallucinated_tail
from .config import (
    _MAX_HTTP_RESPONSE_BYTES,
    TranscriptionError,
    _format_connection_error,
    _open_no_redirect,
    resolve_stt_endpoint,
)
from .sse import _consume_stt_sse_stream
from .tokens import parse_stt_response

_AUDIO_MIME_TYPES: dict[str, str] = {
    ".opus": "audio/ogg",
    ".ogg": "audio/ogg",
    ".oga": "audio/ogg",
    ".m4a": "audio/mp4",
    ".mp3": "audio/mpeg",
    ".aac": "audio/aac",
    ".wav": "audio/wav",
    ".amr": "audio/amr",
    ".flac": "audio/flac",
    ".webm": "audio/webm",
}

_MAX_CACHED_ENDPOINTS = 256
_WAV_ONLY_ENDPOINTS: set[str] = set()
_WAV_ONLY_LOCK = threading.Lock()
_NON_STREAMING_ENDPOINTS: set[str] = set()
_NON_STREAMING_LOCK = threading.Lock()


def _is_wav_only_endpoint(endpoint: str) -> bool:
    """Return True if endpoint previously rejected non-WAV uploads."""
    with _WAV_ONLY_LOCK:
        return endpoint in _WAV_ONLY_ENDPOINTS


def _mark_wav_only_endpoint(endpoint: str) -> None:
    """Record endpoint as requiring WAV transcoding before upload."""
    with _WAV_ONLY_LOCK:
        if len(_WAV_ONLY_ENDPOINTS) >= _MAX_CACHED_ENDPOINTS:
            _WAV_ONLY_ENDPOINTS.clear()
        _WAV_ONLY_ENDPOINTS.add(endpoint)


def _is_non_streaming_endpoint(endpoint: str) -> bool:
    """Return True if endpoint previously rejected ``stream=true``."""
    with _NON_STREAMING_LOCK:
        return endpoint in _NON_STREAMING_ENDPOINTS


def _mark_non_streaming_endpoint(endpoint: str) -> None:
    """Record endpoint as not supporting SSE streaming."""
    with _NON_STREAMING_LOCK:
        if len(_NON_STREAMING_ENDPOINTS) >= _MAX_CACHED_ENDPOINTS:
            _NON_STREAMING_ENDPOINTS.clear()
        _NON_STREAMING_ENDPOINTS.add(endpoint)


def _build_multipart_body(
    fields: list[tuple[str, str]],
    file_field: str,
    filename: str,
    file_bytes: bytes,
    content_type: str,
) -> tuple[bytes, str]:
    """Encode multipart/form-data request body and Content-Type header."""
    boundary = f"----WABViewerBoundary{uuid.uuid4().hex}"
    parts: list[bytes] = []
    for name, val in fields:
        parts.append(f"--{boundary}\r\n".encode("ascii"))
        parts.append(f'Content-Disposition: form-data; name="{name}"\r\n\r\n'.encode())
        parts.append(val.encode("utf-8"))
        parts.append(b"\r\n")

    safe_name = filename.replace('"', "_")
    parts.append(f"--{boundary}\r\n".encode("ascii"))
    parts.append(
        f'Content-Disposition: form-data; name="{file_field}"; filename="{safe_name}"\r\n'
        f"Content-Type: {content_type}\r\n\r\n".encode()
    )
    parts.append(file_bytes)
    parts.append(f"\r\n--{boundary}--\r\n".encode("ascii"))
    return b"".join(parts), f"multipart/form-data; boundary={boundary}"


def convert_audio_to_wav(audio_path: Path, timeout: int) -> bytes:
    """Transcode a non-WAV audio file to 16 kHz mono 16-bit PCM WAV via ffmpeg."""
    ffmpeg_bin = shutil.which("ffmpeg")
    if not ffmpeg_bin:
        raise TranscriptionError(
            "ffmpeg was not found on PATH; install ffmpeg to convert non-WAV audio for this STT server"
        )
    conv_timeout = max(15, min(timeout, 120))
    kwargs: dict[str, Any] = {
        "capture_output": True,
        "text": True,
        "encoding": "utf-8",
        "errors": "replace",
        "timeout": conv_timeout,
    }
    if sys.platform == "win32":
        kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    with tempfile.TemporaryDirectory(prefix="wab_vt_") as tmp_dir:
        wav_path = Path(tmp_dir) / f"{audio_path.stem}.wav"
        cmd = [
            ffmpeg_bin,
            "-nostdin",
            "-hide_banner",
            "-loglevel",
            "error",
            "-y",
            "-i",
            str(audio_path),
            "-vn",
            "-ar",
            "16000",
            "-ac",
            "1",
            "-c:a",
            "pcm_s16le",
            str(wav_path),
        ]
        try:
            proc = subprocess.run(cmd, **kwargs)
        except subprocess.TimeoutExpired as e:
            raise TranscriptionError(
                f"ffmpeg timed out converting {audio_path.name} to WAV after {conv_timeout}s"
            ) from e
        except OSError as e:
            raise TranscriptionError(f"Failed to run ffmpeg for {audio_path.name}: {e}") from e
        if proc.returncode != 0:
            err_detail = (proc.stderr or "").strip()[:300]
            raise TranscriptionError(
                f"ffmpeg failed converting {audio_path.name} to WAV (exit {proc.returncode})"
                + (f": {err_detail}" if err_detail else "")
            )
        if not wav_path.is_file() or wav_path.stat().st_size <= 44:
            raise TranscriptionError(f"ffmpeg produced an empty WAV file for {audio_path.name}")
        return wav_path.read_bytes()


def _post_stt_multipart(
    endpoint: str,
    api_key: str,
    model: str,
    language: str,
    prompt: str,
    timeout: int,
    upload_name: str,
    file_bytes: bytes,
    ctype: str,
    *,
    stream: bool,
    on_text_chunk: Callable[[str], None] | None,
) -> dict[str, Any]:
    """POST multipart audio payload to /v1/audio/transcriptions and return parsed payload dict."""
    fields: list[tuple[str, str]] = [
        ("model", model.strip() or "whisper-1"),
        ("response_format", "verbose_json"),
        ("timestamp_granularities[]", "word"),
        ("timestamp_granularities[]", "segment"),
        ("vad_filter", "true"),
    ]
    if stream:
        fields.append(("stream", "true"))
    if language and language != "auto":
        fields.append(("language", language))
    if prompt:
        fields.append(("prompt", prompt))

    body, content_type = _build_multipart_body(fields, "file", upload_name, file_bytes, ctype)
    headers = {
        "Content-Type": content_type,
        "Content-Length": str(len(body)),
        "Accept": "text/event-stream, application/json" if stream else "application/json",
    }
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"

    req = urllib.request.Request(endpoint, data=body, headers=headers, method="POST")
    with _open_no_redirect(req, timeout) as resp:
        resp_headers = getattr(resp, "headers", None)
        ctype_hdr = str(resp_headers.get("Content-Type") or "").lower() if resp_headers else ""
        if stream and "text/event-stream" in ctype_hdr:
            return _consume_stt_sse_stream(resp, on_text_chunk)
        resp_body = resp.read(_MAX_HTTP_RESPONSE_BYTES).decode("utf-8", errors="replace")

    try:
        payload = json.loads(resp_body)
    except json.JSONDecodeError as e:
        raise TranscriptionError(f"Invalid JSON from STT server: {e}") from e
    if not isinstance(payload, dict):
        raise TranscriptionError("Unexpected non-object JSON response from STT server")
    return payload


def call_stt_api(
    audio_path: Path,
    stt_url: str,
    api_key: str,
    model: str,
    language: str,
    prompt: str,
    timeout: int,
    *,
    convert_wav: str = "auto",
    stream: bool = False,
    on_text_chunk: Callable[[str], None] | None = None,
) -> tuple[str, list[dict[str, Any]], str]:
    """Send audio file to OpenAI-compatible /v1/audio/transcriptions endpoint."""
    err = validate_endpoint_url(stt_url)
    if err:
        raise TranscriptionError(err)
    endpoint = resolve_stt_endpoint(stt_url)
    if not audio_path.is_file():
        raise TranscriptionError(f"Audio file not found: {audio_path}")

    ext = audio_path.suffix.lower()
    mode = convert_wav if convert_wav in ("off", "auto", "always") else "auto"
    should_preconvert = ext != ".wav" and (
        mode == "always" or (mode == "auto" and _is_wav_only_endpoint(endpoint))
    )

    if should_preconvert:
        file_bytes = convert_audio_to_wav(audio_path, timeout)
        upload_name = f"{audio_path.stem}.wav"
        ctype = "audio/wav"
        converted = True
    else:
        try:
            file_bytes = audio_path.read_bytes()
        except OSError as e:
            raise TranscriptionError(f"Could not read audio file {audio_path.name}: {e}") from e
        if not file_bytes:
            raise TranscriptionError("Audio file is empty (0 bytes)")
        upload_name = audio_path.name
        ctype = _AUDIO_MIME_TYPES.get(ext)
        if not ctype:
            ctype, _ = mimetypes.guess_type(str(audio_path))
        if not ctype:
            ctype = "application/octet-stream"
        converted = False

    use_stream = bool(stream) and not _is_non_streaming_endpoint(endpoint)

    def _read_http_err_detail(err_exc: urllib.error.HTTPError) -> str:
        try:
            return err_exc.read(65536).decode("utf-8", errors="replace")[:300]
        except Exception:
            return ""

    payload: dict[str, Any] = {}
    try:
        payload = _post_stt_multipart(
            endpoint,
            api_key,
            model,
            language,
            prompt,
            timeout,
            upload_name,
            file_bytes,
            ctype,
            stream=use_stream,
            on_text_chunk=on_text_chunk,
        )
    except urllib.error.HTTPError as e:
        detail = _read_http_err_detail(e)
        can_wav_retry = (
            e.code in (400, 415)
            and mode == "auto"
            and not converted
            and ext != ".wav"
            and bool(shutil.which("ffmpeg"))
        )
        # If the server explicitly rejected `stream`, retry without stream before transcoding.
        if (
            use_stream
            and e.code in (400, 422)
            and ("stream" in detail.lower() or not can_wav_retry)
        ):
            try:
                payload = _post_stt_multipart(
                    endpoint,
                    api_key,
                    model,
                    language,
                    prompt,
                    timeout,
                    upload_name,
                    file_bytes,
                    ctype,
                    stream=False,
                    on_text_chunk=None,
                )
            except urllib.error.HTTPError as retry_err:
                e = retry_err
                detail = _read_http_err_detail(retry_err)
                can_wav_retry = (
                    e.code in (400, 415)
                    and mode == "auto"
                    and not converted
                    and ext != ".wav"
                    and bool(shutil.which("ffmpeg"))
                )
            except (
                urllib.error.URLError,
                http.client.HTTPException,
                OSError,
                TimeoutError,
            ) as retry_conn_err:
                raise TranscriptionError(
                    _format_connection_error(endpoint, retry_conn_err), is_connection_error=True
                ) from retry_conn_err
            else:
                _mark_non_streaming_endpoint(endpoint)
                e = None
                can_wav_retry = False

        if e is not None and can_wav_retry:
            wav_bytes = convert_audio_to_wav(audio_path, timeout)
            wav_name = f"{audio_path.stem}.wav"
            try:
                payload = _post_stt_multipart(
                    endpoint,
                    api_key,
                    model,
                    language,
                    prompt,
                    timeout,
                    wav_name,
                    wav_bytes,
                    "audio/wav",
                    stream=use_stream,
                    on_text_chunk=on_text_chunk,
                )
            except urllib.error.HTTPError as retry_err:
                e = retry_err
                detail = _read_http_err_detail(retry_err)
                if use_stream and retry_err.code in (400, 422):
                    try:
                        payload = _post_stt_multipart(
                            endpoint,
                            api_key,
                            model,
                            language,
                            prompt,
                            timeout,
                            wav_name,
                            wav_bytes,
                            "audio/wav",
                            stream=False,
                            on_text_chunk=None,
                        )
                    except urllib.error.HTTPError as retry2_err:
                        e = retry2_err
                        detail = _read_http_err_detail(retry2_err)
                    except (
                        urllib.error.URLError,
                        http.client.HTTPException,
                        OSError,
                        TimeoutError,
                    ) as retry2_conn_err:
                        raise TranscriptionError(
                            _format_connection_error(endpoint, retry2_conn_err),
                            is_connection_error=True,
                        ) from retry2_conn_err
                    else:
                        _mark_non_streaming_endpoint(endpoint)
                        _mark_wav_only_endpoint(endpoint)
                        e = None
            except (
                urllib.error.URLError,
                http.client.HTTPException,
                OSError,
                TimeoutError,
            ) as retry_conn_err:
                raise TranscriptionError(
                    _format_connection_error(endpoint, retry_conn_err), is_connection_error=True
                ) from retry_conn_err
            else:
                _mark_wav_only_endpoint(endpoint)
                e = None
        if e is not None:
            if e.code in (400, 415):
                opus_hint = ""
                if ext in (".opus", ".ogg", ".oga"):
                    if shutil.which("ffmpeg"):
                        opus_hint = " For .opus/.ogg voice notes, use Speaches or whisper.cpp built with WHISPER_FFMPEG=ON."
                    else:
                        opus_hint = (
                            " Install ffmpeg on PATH for automatic WAV conversion, or use Speaches"
                            " or whisper.cpp built with WHISPER_FFMPEG=ON."
                        )
                raise TranscriptionError(
                    f"STT server rejected {audio_path.suffix} audio (HTTP {e.code}): {detail}.{opus_hint}"
                ) from e
            is_conn = e.code >= 500 or e.code in (401, 403, 404)
            raise TranscriptionError(
                f"STT server returned HTTP {e.code}: {detail}",
                is_connection_error=is_conn,
            ) from e
    except (urllib.error.URLError, http.client.HTTPException, OSError, TimeoutError) as e:
        raise TranscriptionError(
            _format_connection_error(endpoint, e), is_connection_error=True
        ) from e

    raw_text, words, timing_kind = parse_stt_response(payload)
    if raw_text:
        trimmed = strip_hallucinated_tail(raw_text)
        if trimmed != raw_text:
            raw_text = trimmed
            if timing_kind == "word":
                words = words[: len(trimmed.split())]
        if is_hallucinated_repetition(raw_text):
            raise TranscriptionError(
                "STT server produced a repetition loop "
                "(try a larger model or set the chat language explicitly)"
            )
    return raw_text, words, timing_kind
